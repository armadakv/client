"""Key-value operations."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from typing import TYPE_CHECKING, Any, Protocol

import grpc
import grpc.aio

from ._proto import armada_pb2_grpc
from ._transport import Transport, _Conn, retired_error
from .models import (
    DeleteResponse,
    GetResponse,
    PutResponse,
    TxnResponse,
)
from .ops import (
    Bytes,
    Cmp,
    DeleteOptions,
    Op,
    ReadOptions,
    WatchOptions,
)

if TYPE_CHECKING:
    import sys

    if sys.version_info >= (3, 11):
        from typing import Unpack
    else:
        from typing_extensions import Unpack

    from .models import WatchResponse

__all__ = ["OpResult", "Table", "Txn"]

#: What :meth:`~armadakv.Client.do` returns: the response of the operation, or for an iterate
#: the async iterator of its chunks.
OpResult = GetResponse | PutResponse | DeleteResponse | TxnResponse | AsyncIterator[GetResponse]


class KVMixin:
    """Range, put, delete, transaction and iterate calls; mixed into :class:`~armadakv.Client`."""

    _transport: Transport

    async def do(self, table: str, op: Op, *, timeout: float | None = None) -> OpResult:
        """Apply a single :class:`~armadakv.Op` without a transaction.

        Useful for operations built ahead of time; ``get``, ``put`` and friends cover the
        common cases. An iterate op returns the async iterator of its chunks.

        Raises:
            ReadRevisionUnsupportedError: a read (or a read inside a transaction) sets a
                revision.
            grpc.aio.AioRpcError: the call failed.
        """
        op._check_read_revision()
        tr = self._transport
        if op.is_get:
            resp = await tr.unary(
                armada_pb2_grpc.KVStub,
                "Range",
                op._to_range_request(table),
                repeatable=True,
                timeout=timeout,
            )
            return GetResponse._from_proto(resp)
        if op.is_iterate:
            return self._iterate(table, op, timeout)
        if op.is_put:
            resp = await tr.unary(
                armada_pb2_grpc.KVStub,
                "Put",
                op._to_put_request(table),
                repeatable=False,
                timeout=timeout,
            )
            return PutResponse._from_proto(resp)
        if op.is_delete:
            resp = await tr.unary(
                armada_pb2_grpc.KVStub,
                "DeleteRange",
                op._to_delete_request(table),
                repeatable=False,
                timeout=timeout,
            )
            return DeleteResponse._from_proto(resp)
        resp = await tr.unary(
            armada_pb2_grpc.KVStub,
            "Txn",
            op._to_txn_request(table),
            repeatable=False,
            timeout=timeout,
        )
        return TxnResponse._from_proto(resp)

    async def put(
        self,
        table: str,
        key: Bytes,
        value: Bytes,
        *,
        prev_kv: bool = False,
        timeout: float | None = None,
    ) -> PutResponse:
        """Put a key-value pair; with ``prev_kv`` the response carries the previous pair."""
        resp = await self.do(table, Op.put(key, value, prev_kv=prev_kv), timeout=timeout)
        assert isinstance(resp, PutResponse)
        return resp

    async def get(
        self,
        table: str,
        key: Bytes = b"",
        *,
        timeout: float | None = None,
        **options: Unpack[ReadOptions],
    ) -> GetResponse:
        """Read a key, or a range of keys (see :class:`~armadakv.ReadOptions`).

        A single response is limited to about 4 MiB; ``more`` is set when the range holds
        more keys, and :meth:`iterate` streams larger ranges. Always reads the latest
        revision.

        Raises:
            ReadRevisionUnsupportedError: ``revision`` is non-zero.
        """
        resp = await self.do(table, Op.get(key, **options), timeout=timeout)
        assert isinstance(resp, GetResponse)
        return resp

    def iterate(
        self,
        table: str,
        key: Bytes = b"",
        *,
        timeout: float | None = None,
        **options: Unpack[ReadOptions],
    ) -> AsyncGenerator[GetResponse, None]:
        """Stream a range of keys in chunks; use it for results larger than 4 MiB.

        The options are those of :meth:`get`. The request is sent on the first iteration. The
        stream ends at its first error, which is raised once. Close the iterator
        (``contextlib.aclosing``) when leaving it early.

        Raises:
            ReadRevisionUnsupportedError: ``revision`` is non-zero (raised right away).
        """
        op = Op.iterate(key, **options)
        op._check_read_revision()
        return self._iterate(table, op, timeout)

    async def _iterate(
        self, table: str, op: Op, timeout: float | None
    ) -> AsyncGenerator[GetResponse, None]:
        tr = self._transport
        request = op._to_range_request(table)
        loop = asyncio.get_running_loop()
        started = loop.time()
        deadline = None if timeout is None else started + timeout
        retries = 0
        while True:
            conn: _Conn | None = None
            call: Any = None
            remaining = None if deadline is None else max(deadline - loop.time(), 0.0)
            received = False
            try:
                conn = await tr.acquire(remaining)
                remaining = None if deadline is None else max(deadline - loop.time(), 0.0)
                call = armada_pb2_grpc.KVStub(conn.channel).IterateRange(
                    request, metadata=tr.metadata(conn), **tr.call_kwargs(remaining)
                )
                async for resp in call:
                    received = True
                    yield GetResponse._from_proto(resp)
                return
            except asyncio.CancelledError as cancel:
                if conn is None or not tr.cancelled_by_retirement(conn):
                    raise
                err = retired_error()
                err.__cause__ = cancel
            except grpc.aio.AioRpcError as rpc_err:
                err = rpc_err
            finally:
                if call is not None:
                    call.cancel()
            # Only a stream that failed before delivering anything is safe to start again.
            if received or err.code() != grpc.StatusCode.UNAVAILABLE:
                raise err
            delay = tr.retry_delay(retries)
            if not tr.may_retry(retries, started, deadline, delay):
                raise err
            await asyncio.sleep(delay)
            retries += 1

    async def delete(
        self,
        table: str,
        key: Bytes,
        *,
        timeout: float | None = None,
        **options: Unpack[DeleteOptions],
    ) -> DeleteResponse:
        """Delete a key, or a range of keys (see :class:`~armadakv.DeleteOptions`).

        ``deleted`` is only filled in with ``count=True`` or ``prev_kv=True``.
        """
        resp = await self.do(table, Op.delete(key, **options), timeout=timeout)
        assert isinstance(resp, DeleteResponse)
        return resp

    def txn(self, table: str, *, timeout: float | None = None) -> Txn:
        """Start a transaction on ``table``::

        resp = await (
            client.txn("t")
            .if_(Cmp.create_revision("lock").eq(0))
            .then(Op.put("lock", "me"))
            .else_(Op.get("lock"))
            .commit()
        )
        """
        return Txn(self, table, timeout)

    def table(self, name: str) -> Table:
        """A view of the client scoped to one table."""
        return Table(self, name)


class Txn:
    """A transaction under construction; see :meth:`armadakv.Client.txn`.

    ``if_``, ``then`` and ``else_`` may each be called once, in that order.
    """

    def __init__(self, client: _TxnClient, table: str, timeout: float | None = None) -> None:
        self._client = client
        self._table = table
        self._timeout = timeout
        self._cmps: list[Cmp] = []
        self._then: list[Op] = []
        self._else: list[Op] = []
        self._called: set[str] = set()

    def _call(self, name: str, *later: str) -> None:
        if name in self._called:
            raise RuntimeError(f"cannot call {name} twice")
        for other in later:
            if other in self._called:
                raise RuntimeError(f"cannot call {name} after {other}")
        self._called.add(name)

    def if_(self, *cmps: Cmp) -> Txn:
        """The compares; the ``then`` operations run if they all hold, else the ``else_`` ones."""
        self._call("if_", "then", "else_")
        self._cmps.extend(cmps)
        return self

    def then(self, *ops: Op) -> Txn:
        """The operations to run if every compare holds."""
        self._call("then", "else_")
        self._then.extend(ops)
        return self

    def else_(self, *ops: Op) -> Txn:
        """The operations to run if a compare does not hold."""
        self._call("else_")
        self._else.extend(ops)
        return self

    async def commit(self) -> TxnResponse:
        """Send the transaction. Transactions are not retried."""
        resp = await self._client.do(
            self._table, Op.txn(self._cmps, self._then, self._else), timeout=self._timeout
        )
        assert isinstance(resp, TxnResponse)
        return resp


class _TxnClient(Protocol):
    """What a transaction needs of the client."""

    async def do(self, table: str, op: Op, *, timeout: float | None = None) -> OpResult: ...


class Table:
    """The client scoped to one table; obtain it with :meth:`armadakv.Client.table`."""

    def __init__(self, client: Any, name: str) -> None:
        self._client = client
        self.name = name

    def __repr__(self) -> str:
        return f"Table({self.name!r})"

    async def put(
        self, key: Bytes, value: Bytes, *, prev_kv: bool = False, timeout: float | None = None
    ) -> PutResponse:
        """See :meth:`armadakv.Client.put`."""
        resp: PutResponse = await self._client.put(
            self.name, key, value, prev_kv=prev_kv, timeout=timeout
        )
        return resp

    async def get(
        self, key: Bytes = b"", *, timeout: float | None = None, **options: Unpack[ReadOptions]
    ) -> GetResponse:
        """See :meth:`armadakv.Client.get`."""
        resp: GetResponse = await self._client.get(self.name, key, timeout=timeout, **options)
        return resp

    def iterate(
        self, key: Bytes = b"", *, timeout: float | None = None, **options: Unpack[ReadOptions]
    ) -> AsyncGenerator[GetResponse, None]:
        """See :meth:`armadakv.Client.iterate`."""
        it: AsyncGenerator[GetResponse, None] = self._client.iterate(
            self.name, key, timeout=timeout, **options
        )
        return it

    async def delete(
        self, key: Bytes, *, timeout: float | None = None, **options: Unpack[DeleteOptions]
    ) -> DeleteResponse:
        """See :meth:`armadakv.Client.delete`."""
        resp: DeleteResponse = await self._client.delete(self.name, key, timeout=timeout, **options)
        return resp

    def txn(self, *, timeout: float | None = None) -> Txn:
        """See :meth:`armadakv.Client.txn`."""
        txn: Txn = self._client.txn(self.name, timeout=timeout)
        return txn

    def watch(
        self, key: Bytes = b"", **options: Unpack[WatchOptions]
    ) -> AsyncGenerator[WatchResponse, None]:
        """See :meth:`armadakv.Client.watch`."""
        it: AsyncGenerator[WatchResponse, None] = self._client.watch(self.name, key, **options)
        return it
