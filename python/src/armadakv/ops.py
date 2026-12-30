"""Operations and transaction compares.

An :class:`Op` describes one operation (get, iterate, put, delete, or a transaction) so it can be
built ahead of time, passed to :meth:`armadakv.Client.do` or used inside a transaction. Builders
validate their arguments and raise :class:`ValueError` for combinations the server cannot honour.
"""

from __future__ import annotations

import enum
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import TypedDict

from ._proto import armada_pb2, mvcc_pb2
from .errors import ReadRevisionUnsupportedError

__all__ = [
    "Bytes",
    "Cmp",
    "DeleteOptions",
    "Op",
    "ReadOptions",
    "WatchOptions",
    "WatchSpec",
    "prefix_range_end",
]

#: Keys and values accept ``str`` (UTF-8 encoded) or raw ``bytes``.
Bytes = str | bytes

_NO_PREFIX_END = b"\x00"


class ReadOptions(TypedDict, total=False):
    """Keyword arguments of the range reads (get and iterate).

    The range is selected by at most one of ``range_end`` (the half-open range
    ``[key, range_end)``), ``prefix`` (every key starting with ``key``) and ``from_key`` (every
    key greater than or equal to ``key``); with ``from_key`` and an empty key the whole table is
    read. Keys come back in key order.
    """

    range_end: Bytes
    prefix: bool
    from_key: bool
    #: Bound the number of returned keys; 0 means no limit.
    limit: int
    #: Allow a stale read for lower latency; reads are linearizable by default.
    serializable: bool
    #: Return only the keys.
    keys_only: bool
    #: Return only the count of keys.
    count_only: bool
    #: Only keys whose modification revision is at least this; live keys only (deleted keys are
    #: not reported). With the highest mod revision seen so far, ``min_mod_revision=watermark+1``
    #: fetches only what changed since. 0 means no bound; every bound is inclusive.
    min_mod_revision: int
    #: Only keys whose modification revision is at most this.
    max_mod_revision: int
    #: Only keys whose creation revision is at least this.
    min_create_revision: int
    #: Only keys whose creation revision is at most this.
    max_create_revision: int
    #: Always rejected when non-zero: the server only reads the latest revision.
    revision: int


class DeleteOptions(TypedDict, total=False):
    """Keyword arguments of a delete; ``range_end``, ``prefix`` and ``from_key`` as in
    :class:`ReadOptions`."""

    range_end: Bytes
    prefix: bool
    from_key: bool
    #: Return the deleted pairs (and ``deleted``).
    prev_kv: bool
    #: Fill in ``deleted``. Without ``count`` or ``prev_kv`` the server does not count the deleted
    #: keys and ``deleted`` is 0 even when keys were deleted.
    count: bool


class WatchOptions(TypedDict, total=False):
    """Keyword arguments of a watch; ``range_end``, ``prefix`` and ``from_key`` as in
    :class:`ReadOptions`."""

    range_end: Bytes
    prefix: bool
    from_key: bool
    #: Replay changes from this revision onwards; by default only changes after the watch is
    #: created are delivered.
    start_revision: int
    #: Include the previous pair of each event, when still available.
    prev_kv: bool
    #: Also receive periodic progress notifications while there are no events.
    progress_notify: bool
    #: Discard PUT events.
    filter_put: bool
    #: Discard DELETE events.
    filter_delete: bool


def _b(value: Bytes) -> bytes:
    if isinstance(value, str):
        return value.encode()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    raise TypeError(f"expected str or bytes, got {type(value).__name__}")


def prefix_range_end(prefix: Bytes) -> bytes:
    """Return the range end of ``prefix``: ``get(p, prefix=True)`` equals
    ``get(p, range_end=prefix_range_end(p))``.

    When no next prefix exists (all bytes ``0xff``) the range runs to the end of the keyspace
    (``b"\\x00"``).
    """
    end = bytearray(_b(prefix))
    for i in range(len(end) - 1, -1, -1):
        if end[i] < 0xFF:
            end[i] += 1
            return bytes(end[: i + 1])
    return _NO_PREFIX_END


def _range(
    key: bytes, range_end: Bytes | None, prefix: bool, from_key: bool
) -> tuple[bytes, bytes]:
    """Resolve the range selectors of a request into ``(key, range_end)``."""
    if sum((range_end is not None, prefix, from_key)) > 1:
        raise ValueError("range_end, prefix and from_key are mutually exclusive, choose one")
    if prefix:
        if not key:
            return b"\x00", b"\x00"
        return key, prefix_range_end(key)
    if from_key:
        return key or b"\x00", b"\x00"
    if range_end is not None:
        return key, _b(range_end)
    return key, b""


class _OpType(enum.Enum):
    RANGE = "range"
    ITERATE = "iterate"
    PUT = "put"
    DELETE = "delete"
    TXN = "txn"


_OPERATORS: dict[str, mvcc_pb2.Compare.CompareResult] = {
    "=": mvcc_pb2.Compare.EQUAL,
    "==": mvcc_pb2.Compare.EQUAL,
    "!=": mvcc_pb2.Compare.NOT_EQUAL,
    ">": mvcc_pb2.Compare.GREATER,
    "<": mvcc_pb2.Compare.LESS,
}


@dataclass(frozen=True, slots=True)
class Cmp:
    """A transaction predicate.

    Start from :meth:`value`, :meth:`create_revision` or :meth:`mod_revision`, then set the
    operator and operand with :meth:`eq`, :meth:`ne`, :meth:`gt` or :meth:`lt` (or
    :meth:`compare`). The stored field of the key (or of every live key of the range, see
    :meth:`with_range` and :meth:`with_prefix`) is the left-hand side::

        Cmp.create_revision("lock").eq(0)          # insert if absent
        Cmp.mod_revision("k").eq(kv.mod_revision)  # compare-and-swap
        Cmp.value("state").eq("open")

    A missing key has creation and modification revision 0, so ``create_revision(k).eq(0)``
    holds only when the key does not exist and ``.gt(0)`` only when it does. A value compare
    never holds for a missing key. A range compare holds only if it holds for every live key in
    the range; on an empty range a revision compare is evaluated once against revision 0, and a
    value compare or existence check fails.

    A bare :meth:`value` without an operator is an existence check: it holds when the key (or,
    with a range, at least one key of the range) exists.

    Instances are immutable; every method returns a new one.
    """

    key: bytes
    target: mvcc_pb2.Compare.CompareTarget
    range_end: bytes = b""
    operator: mvcc_pb2.Compare.CompareResult | None = None
    operand: bytes | int | None = None

    @classmethod
    def value(cls, key: Bytes) -> Cmp:
        """Compare the value of ``key``; without an operator, check that the key exists."""
        return cls(_b(key), mvcc_pb2.Compare.VALUE)

    @classmethod
    def create_revision(cls, key: Bytes) -> Cmp:
        """Compare the revision at which the current incarnation of ``key`` was created."""
        return cls(_b(key), mvcc_pb2.Compare.CREATE)

    @classmethod
    def mod_revision(cls, key: Bytes) -> Cmp:
        """Compare the revision of the last write to ``key``."""
        return cls(_b(key), mvcc_pb2.Compare.MOD)

    def compare(self, operator: str, operand: Bytes | int) -> Cmp:
        """Set the operator (``"="``, ``"!="``, ``">"`` or ``"<"``) and the right-hand operand.

        The operand is ``str`` or ``bytes`` for value compares and an ``int`` revision for
        create and mod revision compares.

        Raises:
            ValueError: unknown operator.
            TypeError: operand of the wrong type.
        """
        result = _OPERATORS.get(operator)
        if result is None:
            raise ValueError(f"unknown compare operator {operator!r}; use =, !=, > or <")
        if self.target == mvcc_pb2.Compare.VALUE:
            if not isinstance(operand, (str, bytes, bytearray, memoryview)):
                raise TypeError("a value compare needs a str or bytes operand")
            return replace(self, operator=result, operand=_b(operand))
        if isinstance(operand, bool) or not isinstance(operand, int):
            raise TypeError("a revision compare needs an int operand")
        return replace(self, operator=result, operand=operand)

    def eq(self, operand: Bytes | int) -> Cmp:
        return self.compare("=", operand)

    def ne(self, operand: Bytes | int) -> Cmp:
        return self.compare("!=", operand)

    def gt(self, operand: Bytes | int) -> Cmp:
        return self.compare(">", operand)

    def lt(self, operand: Bytes | int) -> Cmp:
        return self.compare("<", operand)

    def with_range(self, range_end: Bytes) -> Cmp:
        """Scan the range ``[key, range_end)`` instead of the single key."""
        return replace(self, range_end=_b(range_end))

    def with_prefix(self) -> Cmp:
        """Scan every key prefixed by the key."""
        return replace(self, range_end=prefix_range_end(self.key))

    def _to_proto(self) -> mvcc_pb2.Compare:
        cmp = mvcc_pb2.Compare(key=self.key, range_end=self.range_end, target=self.target)
        if self.operator is None or self.operand is None:
            return cmp  # existence check: target VALUE, result EQUAL, no target_union
        cmp.result = self.operator
        if isinstance(self.operand, bytes):
            cmp.value = self.operand
        elif self.target == mvcc_pb2.Compare.CREATE:
            cmp.create_revision = self.operand
        else:
            cmp.mod_revision = self.operand
        return cmp


@dataclass(frozen=True, slots=True)
class Op:
    """One operation. Build it with :meth:`get`, :meth:`iterate`, :meth:`put`, :meth:`delete` or
    :meth:`txn`."""

    type: _OpType
    key: bytes = b""
    range_end: bytes = b""
    value: bytes = b""
    limit: int = 0
    serializable: bool = False
    keys_only: bool = False
    count_only: bool = False
    min_mod_revision: int = 0
    max_mod_revision: int = 0
    min_create_revision: int = 0
    max_create_revision: int = 0
    revision: int = 0
    prev_kv: bool = False
    count: bool = False
    cmps: tuple[Cmp, ...] = ()
    then_ops: tuple[Op, ...] = ()
    else_ops: tuple[Op, ...] = ()

    # -- builders ---------------------------------------------------------------------------

    @classmethod
    def get(
        cls,
        key: Bytes = b"",
        *,
        range_end: Bytes | None = None,
        prefix: bool = False,
        from_key: bool = False,
        limit: int = 0,
        serializable: bool = False,
        keys_only: bool = False,
        count_only: bool = False,
        min_mod_revision: int = 0,
        max_mod_revision: int = 0,
        min_create_revision: int = 0,
        max_create_revision: int = 0,
        revision: int = 0,
    ) -> Op:
        """A range read; see :meth:`armadakv.Client.get` for the arguments."""
        key_b, end = _range(_b(key), range_end, prefix, from_key)
        return cls(
            _OpType.RANGE,
            key=key_b,
            range_end=end,
            limit=limit,
            serializable=serializable,
            keys_only=keys_only,
            count_only=count_only,
            min_mod_revision=min_mod_revision,
            max_mod_revision=max_mod_revision,
            min_create_revision=min_create_revision,
            max_create_revision=max_create_revision,
            revision=revision,
        )

    @classmethod
    def iterate(
        cls,
        key: Bytes = b"",
        *,
        range_end: Bytes | None = None,
        prefix: bool = False,
        from_key: bool = False,
        limit: int = 0,
        serializable: bool = False,
        keys_only: bool = False,
        count_only: bool = False,
        min_mod_revision: int = 0,
        max_mod_revision: int = 0,
        min_create_revision: int = 0,
        max_create_revision: int = 0,
        revision: int = 0,
    ) -> Op:
        """A streaming range read; see :meth:`armadakv.Client.iterate`."""
        key_b, end = _range(_b(key), range_end, prefix, from_key)
        return cls(
            _OpType.ITERATE,
            key=key_b,
            range_end=end,
            limit=limit,
            serializable=serializable,
            keys_only=keys_only,
            count_only=count_only,
            min_mod_revision=min_mod_revision,
            max_mod_revision=max_mod_revision,
            min_create_revision=min_create_revision,
            max_create_revision=max_create_revision,
            revision=revision,
        )

    @classmethod
    def put(cls, key: Bytes, value: Bytes, *, prev_kv: bool = False) -> Op:
        """A put; ``prev_kv`` returns the previous pair."""
        return cls(_OpType.PUT, key=_b(key), value=_b(value), prev_kv=prev_kv)

    @classmethod
    def delete(
        cls,
        key: Bytes,
        *,
        range_end: Bytes | None = None,
        prefix: bool = False,
        from_key: bool = False,
        prev_kv: bool = False,
        count: bool = False,
    ) -> Op:
        """A delete of a key or range; see :meth:`armadakv.Client.delete`."""
        key_b, end = _range(_b(key), range_end, prefix, from_key)
        return cls(_OpType.DELETE, key=key_b, range_end=end, prev_kv=prev_kv, count=count)

    @classmethod
    def txn(
        cls,
        compare: Sequence[Cmp] = (),
        then: Sequence[Op] = (),
        otherwise: Sequence[Op] = (),
    ) -> Op:
        """A transaction: run ``then`` if every compare holds, ``otherwise`` if not.

        Only gets, puts and deletes may be nested.
        """
        for op in (*then, *otherwise):
            if op.type in (_OpType.ITERATE, _OpType.TXN):
                raise ValueError(f"unsupported transaction op type {op.type.value}")
        return cls(
            _OpType.TXN, cmps=tuple(compare), then_ops=tuple(then), else_ops=tuple(otherwise)
        )

    # -- inspection -------------------------------------------------------------------------

    @property
    def is_get(self) -> bool:
        return self.type is _OpType.RANGE

    @property
    def is_iterate(self) -> bool:
        return self.type is _OpType.ITERATE

    @property
    def is_put(self) -> bool:
        return self.type is _OpType.PUT

    @property
    def is_delete(self) -> bool:
        return self.type is _OpType.DELETE

    @property
    def is_txn(self) -> bool:
        return self.type is _OpType.TXN

    @property
    def is_write(self) -> bool:
        """Whether the operation (or a branch of the transaction) writes."""
        if self.type is _OpType.TXN:
            return any(op.is_write for op in (*self.then_ops, *self.else_ops))
        return self.type in (_OpType.PUT, _OpType.DELETE)

    # -- wire mapping -----------------------------------------------------------------------

    def _check_read_revision(self) -> None:
        """Reject a read revision: the server reads only the latest revision, so honouring it
        silently would return the wrong data."""
        if self.type in (_OpType.RANGE, _OpType.ITERATE):
            if self.revision != 0:
                raise ReadRevisionUnsupportedError
        elif self.type is _OpType.TXN:
            for op in (*self.then_ops, *self.else_ops):
                op._check_read_revision()

    def _to_range_request(self, table: str) -> armada_pb2.RangeRequest:
        return armada_pb2.RangeRequest(
            table=table.encode(),
            key=self.key,
            range_end=self.range_end,
            limit=self.limit,
            keys_only=self.keys_only,
            count_only=self.count_only,
            min_mod_revision=self.min_mod_revision,
            max_mod_revision=self.max_mod_revision,
            min_create_revision=self.min_create_revision,
            max_create_revision=self.max_create_revision,
            linearizable=not self.serializable,
        )

    def _to_put_request(self, table: str) -> armada_pb2.PutRequest:
        return armada_pb2.PutRequest(
            table=table.encode(), key=self.key, value=self.value, prev_kv=self.prev_kv
        )

    def _to_delete_request(self, table: str) -> armada_pb2.DeleteRangeRequest:
        return armada_pb2.DeleteRangeRequest(
            table=table.encode(),
            key=self.key,
            range_end=self.range_end,
            prev_kv=self.prev_kv,
            count=self.count,
        )

    def _to_txn_request(self, table: str) -> armada_pb2.TxnRequest:
        return armada_pb2.TxnRequest(
            table=table.encode(),
            compare=[c._to_proto() for c in self.cmps],
            success=[op._to_request_op() for op in self.then_ops],
            failure=[op._to_request_op() for op in self.else_ops],
        )

    def _to_request_op(self) -> mvcc_pb2.RequestOp:
        if self.type is _OpType.RANGE:
            return mvcc_pb2.RequestOp(
                request_range=mvcc_pb2.RequestOp.Range(
                    key=self.key,
                    range_end=self.range_end,
                    limit=self.limit,
                    keys_only=self.keys_only,
                    count_only=self.count_only,
                    min_mod_revision=self.min_mod_revision,
                    max_mod_revision=self.max_mod_revision,
                    min_create_revision=self.min_create_revision,
                    max_create_revision=self.max_create_revision,
                )
            )
        if self.type is _OpType.PUT:
            return mvcc_pb2.RequestOp(
                request_put=mvcc_pb2.RequestOp.Put(
                    key=self.key, value=self.value, prev_kv=self.prev_kv
                )
            )
        if self.type is _OpType.DELETE:
            return mvcc_pb2.RequestOp(
                request_delete_range=mvcc_pb2.RequestOp.DeleteRange(
                    key=self.key,
                    range_end=self.range_end,
                    prev_kv=self.prev_kv,
                    count=self.count,
                )
            )
        raise ValueError(f"unsupported transaction op type {self.type.value}")


@dataclass(frozen=True, slots=True)
class WatchSpec:
    """The arguments of a watch, validated and resolved; see :meth:`armadakv.Client.watch`."""

    key: bytes
    range_end: bytes
    start_revision: int
    prev_kv: bool
    progress_notify: bool
    filter_put: bool
    filter_delete: bool

    @classmethod
    def build(
        cls,
        key: Bytes,
        *,
        range_end: Bytes | None = None,
        prefix: bool = False,
        from_key: bool = False,
        start_revision: int = 0,
        prev_kv: bool = False,
        progress_notify: bool = False,
        filter_put: bool = False,
        filter_delete: bool = False,
    ) -> WatchSpec:
        if start_revision < 0:
            raise ValueError("negative start revision in watch")
        key_b, end = _range(_b(key), range_end, prefix, from_key)
        return cls(key_b, end, start_revision, prev_kv, progress_notify, filter_put, filter_delete)

    def to_create_request(self, table: str) -> armada_pb2.WatchCreateRequest:
        req = armada_pb2.WatchCreateRequest(
            table=table.encode(),
            key=self.key,
            range_end=self.range_end,
            start_revision=self.start_revision,
            progress_notify=self.progress_notify,
            prev_kv=self.prev_kv,
            fragment=True,
        )
        if self.filter_put:
            req.filters.append(armada_pb2.WatchCreateRequest.NOPUT)
        if self.filter_delete:
            req.filters.append(armada_pb2.WatchCreateRequest.NODELETE)
        return req
