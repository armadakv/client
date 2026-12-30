"""Connection management: channels per endpoint, round robin, retries and call metadata."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

import grpc
import grpc.aio

from ._endpoint import Credentials, Endpoint, translate_endpoint
from ._pin import Pin, check_target, fetch_pin
from ._version import __version__
from .config import RetryConfig, TLSConfig
from .errors import NoAvailableEndpointsError, TokenRequiresTLSError

__all__ = ["Transport"]

logger = logging.getLogger("armadakv")

_T = TypeVar("_T")

#: The client API version header, as sent by the other SDKs.
VERSION_METADATA_KEY = "client-api-version"
AUTHORIZATION_METADATA_KEY = "authorization"

_JITTER = 0.10
#: Client-side request send limit; stays below the server-side limit.
DEFAULT_MAX_SEND_MESSAGE_SIZE = 2 * 1024 * 1024
#: Range responses can exceed request limits, so receiving is unbounded by default.
DEFAULT_MAX_RECEIVE_MESSAGE_SIZE = -1
#: How long calls in flight on a channel that was dropped from the endpoints may finish.
RETIRED_GRACE = 5.0
#: How soon a certificate to pin is fetched again after a failure, doubling up to the maximum.
_PIN_RETRY = 0.1
_PIN_RETRY_MAX = 1.0


def retired_error() -> grpc.aio.AioRpcError:
    return _unavailable("endpoint was removed while the call was in flight")


def _rpc_error(code: grpc.StatusCode, details: str) -> grpc.aio.AioRpcError:
    return grpc.aio.AioRpcError(
        code, grpc.aio.Metadata(), grpc.aio.Metadata(), details=details, debug_error_string=None
    )


def _unavailable(details: str) -> grpc.aio.AioRpcError:
    return _rpc_error(grpc.StatusCode.UNAVAILABLE, details)


def _retrieve(task: asyncio.Task[Any]) -> None:
    """Mark a task's exception as retrieved, for tasks whose waiters may all have left."""
    if not task.cancelled():
        task.exception()


def _cancel_requests() -> int:
    """How often the current task was asked to cancel (always 0 before Python 3.11)."""
    task = asyncio.current_task()
    return task.cancelling() if task is not None and hasattr(task, "cancelling") else 0


def _jitter(seconds: float) -> float:
    return seconds * (1 + _JITTER * (random.random() * 2 - 1))


@dataclass(slots=True, eq=False)
class _Conn:
    endpoint: str
    channel: grpc.aio.Channel
    secure: bool
    retired: bool = False
    #: Set right before the channel of a retired connection is closed with calls still on it.
    forced: bool = False


class Transport:
    """Owns the channels of a client.

    One channel is created lazily per endpoint; calls rotate over the endpoints round robin, and
    a retried read moves on to the next one.
    """

    def __init__(
        self,
        endpoints: Sequence[str],
        *,
        token: str | None = None,
        tls: TLSConfig | None = None,
        retry: RetryConfig = RetryConfig.DEFAULT,
        wait_for_ready: bool = False,
        max_send_message_size: int | None = None,
        max_receive_message_size: int | None = None,
        keepalive_time: float | None = None,
        keepalive_timeout: float | None = None,
        keepalive_permit_without_stream: bool = False,
        channel_options: Sequence[tuple[str, Any]] = (),
    ) -> None:
        self._token = token or None
        self._tls = tls
        self._retry = retry
        self._wait_for_ready = wait_for_ready
        self._creds: grpc.ChannelCredentials | None = None
        self._skip_verify = tls is not None and tls.insecure_skip_verify
        if tls is not None and not self._skip_verify:
            self._creds = grpc.ssl_channel_credentials(
                root_certificates=tls.root_certificates,
                private_key=tls.private_key,
                certificate_chain=tls.certificate_chain,
            )

        send = max_send_message_size or DEFAULT_MAX_SEND_MESSAGE_SIZE
        recv = max_receive_message_size or DEFAULT_MAX_RECEIVE_MESSAGE_SIZE
        if recv > 0 and send > recv:
            raise ValueError(
                f"gRPC message recv limit ({recv} bytes) must be greater than "
                f"send limit ({send} bytes)"
            )
        options: list[tuple[str, Any]] = [
            ("grpc.max_send_message_length", send),
            ("grpc.max_receive_message_length", recv),
        ]
        if keepalive_time is not None and keepalive_time > 0:
            options.append(("grpc.keepalive_time_ms", int(keepalive_time * 1000)))
            if keepalive_timeout is not None:
                options.append(("grpc.keepalive_timeout_ms", int(keepalive_timeout * 1000)))
            options.append(
                ("grpc.keepalive_permit_without_calls", int(keepalive_permit_without_stream))
            )
        options.extend(channel_options)
        self._options = options

        self._endpoints: list[str] = []
        self._conns: dict[str, _Conn] = {}
        self._next = 0
        self._closed = False
        self._background: set[asyncio.Task[Any]] = set()
        self._retired: list[_Conn] = []
        self._closers: set[asyncio.Task[Any]] = set()
        self._dialed: set[_Conn] = set()
        self._pins: dict[str, asyncio.Task[Pin]] = {}
        self.set_endpoints(endpoints)

    # -- endpoints --------------------------------------------------------------------------

    @property
    def endpoints(self) -> list[str]:
        return list(self._endpoints)

    def set_endpoints(self, endpoints: Sequence[str]) -> None:
        """Replace the endpoints. Raises without changing anything when there is none or a
        token would be sent over an insecure connection."""
        eps = [ep for ep in endpoints if ep]
        if not eps:
            raise NoAvailableEndpointsError
        for ep in eps:
            self._check_endpoint(ep)
        self._endpoints = eps
        for ep in [ep for ep in self._conns if ep not in eps]:
            self._discard(self._conns.pop(ep))
        for ep in [ep for ep in self._pins if ep not in eps]:
            del self._pins[ep]

    def _check_endpoint(self, endpoint: str) -> None:
        ep = translate_endpoint(endpoint)
        secure = self._is_secure(ep)
        if self._token and not secure:
            raise TokenRequiresTLSError(endpoint)
        if self._skip_verify and secure:
            check_target(ep)

    def _is_secure(self, endpoint: Endpoint) -> bool:
        if endpoint.credentials is Credentials.DROP:
            return False
        if endpoint.credentials is Credentials.REQUIRE:
            return True
        return self._tls is not None

    def _discard(self, conn: _Conn) -> None:
        conn.retired = True
        self._retired.append(conn)
        try:
            task = asyncio.get_running_loop().create_task(self._close_retired(conn))
        except RuntimeError:  # no running loop: close() or garbage collection takes care of it
            return
        self._closers.add(task)
        task.add_done_callback(self._closers.discard)

    async def _close_retired(self, conn: _Conn) -> None:
        await asyncio.sleep(RETIRED_GRACE)
        conn.forced = True
        with contextlib.suppress(Exception):
            await conn.channel.close(None)
        with contextlib.suppress(ValueError):
            self._retired.remove(conn)

    @property
    def closed(self) -> bool:
        return self._closed

    def cancelled_by_retirement(self, conn: _Conn) -> bool:
        """Whether a ``CancelledError`` from a call on ``conn`` comes from closing the channel
        of a dropped endpoint, and not from the caller cancelling its task.

        The channel is only closed under calls once its grace period is over, which sets
        ``conn.forced``; a cancellation before that is the caller's, on every Python version."""
        return conn.forced and not self._closed and _cancel_requests() == 0

    def _needs_pin(self, endpoint: str) -> bool:
        return self._skip_verify and self._is_secure(translate_endpoint(endpoint))

    async def _fetch_pin(self, endpoint: str, timeout: float | None) -> Pin:
        tls = self._tls
        identity = (
            (tls.certificate_chain, tls.private_key)
            if tls is not None and tls.certificate_chain is not None and tls.private_key is not None
            else None
        )
        try:
            return await fetch_pin(translate_endpoint(endpoint), timeout, identity)
        except (OSError, ValueError, asyncio.TimeoutError) as err:  # ssl.SSLError is an OSError
            reason = str(err) or type(err).__name__
            raise _unavailable(
                f"cannot fetch the server certificate of {endpoint}: {reason}"
            ) from err

    async def _wait_pin(
        self, fetch: asyncio.Task[Pin], endpoint: str, timeout: float | None
    ) -> Pin:
        """Wait for a certificate fetch within ``timeout``, without canceling the fetch."""
        try:
            return await asyncio.wait_for(asyncio.shield(fetch), timeout)
        except asyncio.TimeoutError:
            raise _rpc_error(
                grpc.StatusCode.DEADLINE_EXCEEDED,
                f"deadline exceeded while fetching the server certificate of {endpoint}",
            ) from None
        except asyncio.CancelledError:
            if fetch.cancelled() and _cancel_requests() == 0:  # cancelled by close()
                raise RuntimeError("armadakv: client is closed") from None
            raise

    async def _pin(self, endpoint: str, timeout: float | None) -> Pin:
        """The pinned certificate of a configured endpoint.

        Concurrent calls share one fetch, which runs under its own limit; each call waits for it
        within its own timeout.
        """
        fetch = self._pins.get(endpoint)
        if fetch is None:
            fetch = self._pins[endpoint] = self.spawn(self._fetch_pin(endpoint, None))
            fetch.add_done_callback(_retrieve)
        try:
            return await self._wait_pin(fetch, endpoint, timeout)
        except grpc.aio.AioRpcError:
            failed = fetch.done() and not fetch.cancelled() and fetch.exception() is not None
            if failed and self._pins.get(endpoint) is fetch:
                del self._pins[endpoint]  # fetch again on the next call
            raise

    def _connect(self, endpoint: str, pin: Pin | None = None) -> _Conn:
        ep = translate_endpoint(endpoint)
        secure = self._is_secure(ep)
        options = list(self._options)
        server_name = self._tls.server_name if self._tls and self._tls.server_name else None
        if server_name is None and ep.target.startswith("unix"):
            server_name = ep.server_name
        if pin is not None:
            server_name = pin.name
        if secure and server_name:
            options.append(("grpc.ssl_target_name_override", server_name))
        if secure:
            if pin is not None:
                assert self._tls is not None
                creds = grpc.ssl_channel_credentials(
                    root_certificates=pin.root,
                    private_key=self._tls.private_key,
                    certificate_chain=self._tls.certificate_chain,
                )
            else:
                creds = self._creds or grpc.ssl_channel_credentials()
            channel = grpc.aio.secure_channel(ep.target, creds, options=options)
        else:
            channel = grpc.aio.insecure_channel(ep.target, options=options)
        return _Conn(endpoint, channel, secure)

    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError("armadakv: client is closed")

    async def acquire(self, timeout: float | None = None) -> _Conn:
        """The connection of the next endpoint, round robin.

        With ``wait_for_ready``, a certificate to pin that cannot be fetched yet is fetched again
        until ``timeout``, as a channel waits for its endpoint.

        Raises:
            grpc.aio.AioRpcError: ``UNAVAILABLE`` when the certificate to pin cannot be fetched,
                ``DEADLINE_EXCEEDED`` when ``timeout`` passes first.
        """
        self._check_open()
        eps = self._endpoints
        endpoint = eps[self._next % len(eps)]
        self._next += 1
        if not self._wait_for_ready:
            return await self._conn_for(endpoint, timeout)
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        delay = _PIN_RETRY
        while True:
            remaining = None if deadline is None else max(deadline - loop.time(), 0.0)
            try:
                return await self._conn_for(endpoint, remaining)
            except grpc.aio.AioRpcError as err:
                if err.code() != grpc.StatusCode.UNAVAILABLE:
                    raise
            wait = delay if deadline is None else min(delay, max(deadline - loop.time(), 0.0))
            await asyncio.sleep(wait)
            delay = min(delay * 2, _PIN_RETRY_MAX)

    async def _conn_for(self, endpoint: str, timeout: float | None) -> _Conn:
        conn = self._conns.get(endpoint)
        if conn is not None:
            return conn
        pin = await self._pin(endpoint, timeout) if self._needs_pin(endpoint) else None
        self._check_open()
        conn = self._conns.get(endpoint)
        if conn is None:
            conn = self._connect(endpoint, pin)
            if endpoint in self._endpoints:
                self._conns[endpoint] = conn
            else:  # dropped from the endpoints while its certificate was fetched
                self._discard(conn)
        return conn

    async def dial(self, endpoint: str, timeout: float | None = None) -> _Conn:
        """A separate connection to one endpoint; the caller hands it to :meth:`release`."""
        self._check_open()
        self._check_endpoint(endpoint)
        pin = None
        if self._needs_pin(endpoint) and endpoint in self._endpoints:
            pin = await self._pin(endpoint, timeout)  # the certificate pinned for this endpoint
        elif self._needs_pin(endpoint):
            fetch = self.spawn(self._fetch_pin(endpoint, timeout))
            fetch.add_done_callback(_retrieve)
            try:
                pin = await self._wait_pin(fetch, endpoint, timeout)
            finally:
                fetch.cancel()
        self._check_open()
        conn = self._connect(endpoint, pin)
        self._dialed.add(conn)
        return conn

    async def release(self, conn: _Conn) -> None:
        """Close a connection made by :meth:`dial`."""
        self._dialed.discard(conn)
        with contextlib.suppress(Exception):
            await conn.channel.close(None)

    # -- calls ------------------------------------------------------------------------------

    def metadata(self, conn: _Conn) -> list[tuple[str, str]]:
        """The call metadata. The token only goes out over a secure connection."""
        md = [(VERSION_METADATA_KEY, __version__)]
        if self._token:
            if not conn.secure:
                raise TokenRequiresTLSError(conn.endpoint)
            md.append((AUTHORIZATION_METADATA_KEY, f"Bearer {self._token}"))
        return md

    def call_kwargs(self, timeout: float | None) -> dict[str, Any]:
        return {"timeout": timeout, "wait_for_ready": self._wait_for_ready}

    def retry_delay(self, retries: int) -> float:
        """The delay before retry number ``retries`` + 1."""
        cfg = self._retry
        return _jitter(min(cfg.max_delay, cfg.delay * (2**retries)))

    def may_retry(self, retries: int, started: float, deadline: float | None, delay: float) -> bool:
        """Whether another retry fits the retry config and the call's deadline."""
        cfg = self._retry
        if retries >= cfg.max_attempts:
            return False
        now = asyncio.get_running_loop().time()
        if cfg.max_duration is not None and now + delay - started > cfg.max_duration:
            return False
        return deadline is None or now + delay < deadline

    async def unary(
        self,
        stub_factory: Callable[[grpc.aio.Channel], Any],
        method: str,
        request: Any,
        *,
        repeatable: bool,
        timeout: float | None = None,
    ) -> Any:
        """Call a unary RPC.

        A ``repeatable`` call (a read) is retried on ``UNAVAILABLE``, on the next endpoint.
        """
        loop = asyncio.get_running_loop()
        started = loop.time()
        deadline = None if timeout is None else started + timeout
        retries = 0
        while True:
            conn: _Conn | None = None
            remaining = None if deadline is None else max(deadline - loop.time(), 0.0)
            try:
                conn = await self.acquire(remaining)
                remaining = None if deadline is None else max(deadline - loop.time(), 0.0)
                rpc = getattr(stub_factory(conn.channel), method)
                return await rpc(
                    request, metadata=self.metadata(conn), **self.call_kwargs(remaining)
                )
            except asyncio.CancelledError as cancel:
                if conn is None or not self.cancelled_by_retirement(conn):
                    raise
                err = retired_error()
                err.__cause__ = cancel
            except grpc.aio.AioRpcError as rpc_err:
                err = rpc_err
            if not repeatable or err.code() != grpc.StatusCode.UNAVAILABLE:
                raise err
            delay = self.retry_delay(retries)
            if not self.may_retry(retries, started, deadline, delay):
                raise err
            logger.warning(
                "retrying %s on another endpoint after %s: %s (attempt %d)",
                method,
                conn.endpoint if conn is not None else "a connection failure",
                err.details(),
                retries + 1,
            )
            await asyncio.sleep(delay)
            retries += 1

    # -- lifecycle --------------------------------------------------------------------------

    async def wait_ready(self, timeout: float) -> None:
        """Wait until one endpoint's connection is ready.

        Raises:
            TimeoutError: no connection became ready within ``timeout`` seconds.
        """
        self._check_open()
        last: dict[str, str] = {}

        async def ready(endpoint: str) -> None:
            while True:
                try:
                    conn = await self._conn_for(endpoint, None)
                except grpc.aio.AioRpcError as err:  # the certificate to pin is not there yet
                    last[endpoint] = err.details() or ""
                    await asyncio.sleep(_PIN_RETRY)
                    continue
                await conn.channel.channel_ready()
                return

        endpoints = list(self._endpoints)
        ready_tasks = [asyncio.ensure_future(ready(ep)) for ep in endpoints]
        try:
            done, _ = await asyncio.wait(
                ready_tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:

                def state(endpoint: str) -> str:
                    conn = self._conns.get(endpoint)
                    if conn is not None:
                        return conn.channel.get_state().name
                    return last.get(endpoint, "connecting")

                states = ", ".join(f"{ep}: {state(ep)}" for ep in endpoints)
                raise TimeoutError(
                    f"armadakv: connection did not become ready within {timeout}s "
                    f"(last state: {states})"
                )
            # A readiness task that ended with an error, e.g. because close() canceled its
            # certificate fetch, is not a ready connection.
            self._check_open()
            failed = [t.exception() for t in done if t.cancelled() or t.exception() is not None]
            if len(failed) == len(done) and (err := next(iter(failed))) is not None:
                raise err
        finally:
            for task in ready_tasks:
                task.cancel()
            await asyncio.gather(*ready_tasks, return_exceptions=True)

    def spawn(self, coro: Any) -> asyncio.Task[Any]:
        """Run a background task owned by the transport; cancelled on close."""
        if self._closed:
            coro.close()
            raise RuntimeError("armadakv: client is closed")
        task = asyncio.get_running_loop().create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        tasks = [*self._background, *self._closers]
        self._pins = {}
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        conns = [*self._conns.values(), *self._retired, *self._dialed]
        self._conns, self._retired, self._dialed = {}, [], set()
        for conn in conns:
            with contextlib.suppress(Exception):
                await conn.channel.close(None)
