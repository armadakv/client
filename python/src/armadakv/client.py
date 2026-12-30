"""The Armada client."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Sequence
from types import TracebackType
from typing import Any

from ._admin import ClusterMixin, TablesMixin
from ._kv import KVMixin
from ._transport import Transport
from ._watch import WatchMixin
from .config import RetryConfig, TLSConfig
from .errors import OldClusterError

__all__ = ["Client", "connect"]

logger = logging.getLogger("armadakv")

# The first server version with the API the SDK needs.
_MIN_MAJOR, _MIN_MINOR = 0, 5


class Client(KVMixin, WatchMixin, ClusterMixin, TablesMixin):
    """An Armada client session.

    Use it as an async context manager, or create it with :func:`connect` and call
    :meth:`close`::

        async with armadakv.Client("http://127.0.0.1:8443") as client:
            await client.put("my-table", "key", "value")
            resp = await client.table("my-table").get("key")

    A client multiplexes one gRPC channel per endpoint and rotates over them. All operations
    are coroutines (iterate and watch return async iterators) that take an optional ``timeout``
    in seconds.

    Endpoints may be ``http://host:port`` (plaintext), ``https://host:port`` (TLS), a bare
    ``host:port`` (TLS only when ``tls`` is given), ``unix:path`` / ``unixs:path`` or any other
    gRPC target. A ``token`` is sent as ``authorization: Bearer <token>`` with every RPC, and
    only over TLS: constructing a client whose connection would be plaintext raises
    :class:`~armadakv.TokenRequiresTLSError`.

    Args:
        endpoints: one endpoint or a list of them.
        token: the bearer token (required by the Tables API of a server started with
            ``--tables.token``).
        tls: TLS settings; without them ``https://`` endpoints verify against the system roots.
        retry: how reads are retried, see :class:`~armadakv.RetryConfig`.
        auto_sync_interval: when positive, replace the endpoints by the cluster membership every
            this many seconds (see :meth:`sync`).
        reject_old_cluster: make :func:`connect` fail with :class:`~armadakv.OldClusterError`
            when an endpoint runs a server older than the SDK supports.
        wait_for_ready: make calls wait for a connection instead of failing at once with
            ``UNAVAILABLE`` while the endpoint is down; combine with ``timeout``.
        max_send_message_size: bytes, default 2 MiB.
        max_receive_message_size: bytes, default unlimited.
        keepalive_time: seconds between keepalive pings, off by default.
        keepalive_timeout: seconds to wait for a ping acknowledgement.
        keepalive_permit_without_stream: also ping while no call is active.
        channel_options: extra gRPC channel arguments.

    Raises:
        NoAvailableEndpointsError: no endpoint was given.
        TokenRequiresTLSError: a token is set but an endpoint would not use TLS.
        ValueError: inconsistent options.
    """

    def __init__(
        self,
        endpoints: str | Sequence[str],
        *,
        token: str | None = None,
        tls: TLSConfig | None = None,
        retry: RetryConfig = RetryConfig.DEFAULT,
        auto_sync_interval: float = 0,
        reject_old_cluster: bool = False,
        wait_for_ready: bool = False,
        max_send_message_size: int | None = None,
        max_receive_message_size: int | None = None,
        keepalive_time: float | None = None,
        keepalive_timeout: float | None = None,
        keepalive_permit_without_stream: bool = False,
        channel_options: Sequence[tuple[str, Any]] = (),
    ) -> None:
        eps = [endpoints] if isinstance(endpoints, str) else list(endpoints)
        self._transport = Transport(
            eps,
            token=token,
            tls=tls,
            retry=retry,
            wait_for_ready=wait_for_ready,
            max_send_message_size=max_send_message_size,
            max_receive_message_size=max_receive_message_size,
            keepalive_time=keepalive_time,
            keepalive_timeout=keepalive_timeout,
            keepalive_permit_without_stream=keepalive_permit_without_stream,
            channel_options=channel_options,
        )
        self._auto_sync_interval = auto_sync_interval
        self._reject_old_cluster = reject_old_cluster
        self._started = False

    @property
    def endpoints(self) -> list[str]:
        """The endpoints the client currently uses."""
        return self._transport.endpoints

    def set_endpoints(self, *endpoints: str) -> None:
        """Replace the client's endpoints."""
        self._transport.set_endpoints(endpoints)

    async def start(self, *, initial_connection_timeout: float | None = None) -> Client:
        """Start the background work (auto sync) and, with ``initial_connection_timeout``, wait
        for a connection. Called by ``async with`` and :func:`connect`; idempotent.

        Raises:
            RuntimeError: the client is closed.
        """
        if self._transport.closed:
            raise RuntimeError("armadakv: client is closed")
        if not self._started:
            self._started = True
            if self._auto_sync_interval > 0:
                self._transport.spawn(self._auto_sync())
        if initial_connection_timeout:
            await self._transport.wait_ready(initial_connection_timeout)
        if self._reject_old_cluster:
            await self._check_version(initial_connection_timeout)
        return self

    async def close(self) -> None:
        """Close the client's connections; in-flight calls fail."""
        await self._transport.close()

    async def __aenter__(self) -> Client:
        try:
            return await self.start()
        except BaseException:
            with contextlib.suppress(Exception):
                await self.close()
            raise

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def _auto_sync(self) -> None:
        while True:
            await asyncio.sleep(self._auto_sync_interval)
            try:
                await self.sync(timeout=5)
            except Exception as err:
                logger.info("auto sync endpoints failed: %s", err)

    async def _check_version(self, timeout: float | None) -> None:
        for endpoint in self.endpoints:
            resp = await self.status(endpoint, timeout=timeout)
            parts = resp.version.split(".")
            major = minor = 0
            if len(parts) >= 2:
                major, minor = int(parts[0]), int(parts[1])
            if (major, minor) < (_MIN_MAJOR, _MIN_MINOR):
                await self.close()
                raise OldClusterError


async def connect(
    endpoints: str | Sequence[str],
    *,
    initial_connection_timeout: float | None = 30,
    **options: Any,
) -> Client:
    """Create a :class:`Client` and wait until a connection is ready.

    Without a ``initial_connection_timeout`` (pass ``None``) it returns at once and the client
    connects in the background. ``options`` are those of :class:`Client`.

    Raises:
        TimeoutError: no connection became ready in time.
    """
    client = Client(endpoints, **options)
    try:
        await client.start(initial_connection_timeout=initial_connection_timeout)
    except BaseException:
        with contextlib.suppress(Exception):
            await client.close()
        raise
    return client
