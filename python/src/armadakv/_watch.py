"""Watches."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
from collections.abc import AsyncGenerator, Callable
from typing import TYPE_CHECKING

import grpc
import grpc.aio

from ._proto import armada_pb2, armada_pb2_grpc
from ._transport import Transport, _Conn
from .errors import CompactedError, WatchCanceledError
from .models import Event, ResponseHeader, WatchResponse
from .ops import Bytes, WatchSpec

if TYPE_CHECKING:
    import sys

    if sys.version_info >= (3, 11):
        from typing import Unpack
    else:
        from typing_extensions import Unpack

    from ._proto import mvcc_pb2
    from .ops import WatchOptions

__all__ = ["WatchMixin", "watch_backoff"]

logger = logging.getLogger("armadakv")

_BACKOFF_MIN = 0.05
_BACKOFF_MAX = 5.0


def watch_backoff(attempt: int) -> float:
    """The delay before resuming a failed watch stream: 50 ms doubling up to 5 s, with jitter."""
    delay = min(_BACKOFF_MIN * (2 ** min(attempt, 7)), _BACKOFF_MAX)
    return delay * (1 + 0.1 * (random.random() * 2 - 1))


def _revision_after(resp: armada_pb2.WatchResponse) -> int:
    return int(resp.header.revision) + 1


class _Stream:
    """The progress of one watch stream, read by the resume loop."""

    __slots__ = ("conn", "progressed")

    def __init__(self) -> None:
        self.conn: _Conn | None = None
        self.progressed = False


class WatchMixin:
    """Watch calls; mixed into :class:`~armadakv.Client`."""

    _transport: Transport
    #: The delay before resuming a stream after ``attempt`` consecutive failures; replaceable
    #: in tests.
    _watch_backoff: Callable[[int], float] = staticmethod(watch_backoff)

    def watch(
        self, table: str, key: Bytes = b"", **options: Unpack[WatchOptions]
    ) -> AsyncGenerator[WatchResponse, None]:
        """Watch a key, or a range of keys, of a table.

        Without ``start_revision`` only changes after the watch is created are delivered;
        ``start_revision=rev`` replays from ``rev``. See :class:`~armadakv.WatchOptions`.

        Every :class:`~armadakv.WatchResponse` holds the events of one or more *complete*
        revisions (the SDK reassembles fragments), or none for a progress notification. The
        watch resumes transparently on a new stream after ``UNAVAILABLE`` or a lost connection,
        without duplicating or skipping events.

        The iterator ends with an exception when the watch fails: :class:`~armadakv.CompactedError`
        when ``start_revision`` was compacted, :class:`~armadakv.WatchCanceledError` when the
        server cancels or refuses the watch (for example for an unknown table), or the
        :class:`grpc.aio.AioRpcError` of a failure that is not transient. Cancel the watch by
        closing the iterator (``contextlib.aclosing``) or cancelling the consuming task.

        Raises:
            ValueError: invalid options (raised right away).
        """
        spec = WatchSpec.build(key, **options)
        return self._watch(spec.to_create_request(table))

    async def _watch(
        self, req: armada_pb2.WatchCreateRequest
    ) -> AsyncGenerator[WatchResponse, None]:
        attempt = 0
        while True:
            stream = _Stream()
            err: grpc.aio.AioRpcError | None = None
            try:
                async with contextlib.aclosing(self._watch_stream(req, stream)) as responses:
                    async for resp in responses:
                        yield resp
            except grpc.aio.AioRpcError as e:
                if e.code() != grpc.StatusCode.UNAVAILABLE:
                    raise
                err = e
            except asyncio.CancelledError:
                if stream.conn is None or not self._transport.cancelled_by_retirement(stream.conn):
                    raise
            if stream.progressed:
                attempt = 0
            logger.debug(
                "watch stream failed, resuming from revision %d: %s", req.start_revision, err
            )
            await asyncio.sleep(self._watch_backoff(attempt))
            attempt += 1

    async def _watch_stream(
        self, req: armada_pb2.WatchCreateRequest, stream: _Stream
    ) -> AsyncGenerator[WatchResponse, None]:
        """Run one stream and advance ``req.start_revision`` past every complete revision
        delivered. Returns when the stream ends cleanly and raises when it fails or the watch
        is canceled."""
        tr = self._transport
        conn = await tr.acquire()
        stream.conn = conn
        call = armada_pb2_grpc.WatchStub(conn.channel).Watch(
            metadata=tr.metadata(conn), **tr.call_kwargs(None)
        )
        try:
            # A write to a dead stream fails: reading reports its status.
            with contextlib.suppress(
                asyncio.InvalidStateError, grpc.aio.UsageError, grpc.aio.AioRpcError
            ):
                await call.write(armada_pb2.WatchRequest(create_request=req))
            pending: list[mvcc_pb2.Event] = []
            async for resp in call:
                if resp.canceled:
                    if resp.compact_revision > 0:
                        raise CompactedError(resp.compact_revision, resp.cancel_reason)
                    raise WatchCanceledError(resp.cancel_reason)
                if resp.created:
                    if req.start_revision == 0:
                        req.start_revision = _revision_after(resp)
                        stream.progressed = True
                    continue
                if resp.fragment:
                    pending.extend(resp.events)
                    continue
                events = [*pending, *resp.events]
                pending = []
                if not events:
                    req.start_revision = max(req.start_revision, _revision_after(resp))
                else:
                    req.start_revision = events[-1].kv.mod_revision + 1
                stream.progressed = True
                yield WatchResponse(
                    ResponseHeader._from_proto(resp.header), [Event._from_proto(e) for e in events]
                )
        finally:
            with contextlib.suppress(Exception):
                call.cancel()
