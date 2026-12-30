"""Asyncio client for the Armada key-value store.

    async with armadakv.Client("http://127.0.0.1:8443") as client:
        await client.put("my-table", "key", "value")
        resp = await client.get("my-table", "key")

See :class:`Client` for connecting, :class:`Op` and :class:`Cmp` for transactions and
:meth:`Client.watch` for watching changes.
"""

from ._kv import OpResult, Table, Txn
from ._version import __version__
from .client import Client, connect
from .config import RetryConfig, TLSConfig
from .errors import (
    ArmadaError,
    CompactedError,
    NoAvailableEndpointsError,
    OldClusterError,
    ReadRevisionUnsupportedError,
    TokenRequiresTLSError,
    WatchCanceledError,
    WatchError,
)
from .models import (
    CreateTableResponse,
    DeleteResponse,
    DeleteTableResponse,
    Event,
    EventType,
    GetResponse,
    KeyValue,
    ListTablesResponse,
    Member,
    MemberListResponse,
    PutResponse,
    ResponseHeader,
    ResponseOp,
    StatusResponse,
    TableInfo,
    TableStatus,
    TxnResponse,
    WatchResponse,
)
from .ops import Bytes, Cmp, DeleteOptions, Op, ReadOptions, WatchOptions, prefix_range_end

__all__ = [
    "ArmadaError",
    "Bytes",
    "Client",
    "Cmp",
    "CompactedError",
    "CreateTableResponse",
    "DeleteOptions",
    "DeleteResponse",
    "DeleteTableResponse",
    "Event",
    "EventType",
    "GetResponse",
    "KeyValue",
    "ListTablesResponse",
    "Member",
    "MemberListResponse",
    "NoAvailableEndpointsError",
    "OldClusterError",
    "Op",
    "OpResult",
    "PutResponse",
    "ReadOptions",
    "ReadRevisionUnsupportedError",
    "ResponseHeader",
    "ResponseOp",
    "RetryConfig",
    "StatusResponse",
    "TLSConfig",
    "Table",
    "TableInfo",
    "TableStatus",
    "TokenRequiresTLSError",
    "Txn",
    "TxnResponse",
    "WatchCanceledError",
    "WatchError",
    "WatchOptions",
    "WatchResponse",
    "__version__",
    "connect",
    "prefix_range_end",
]
