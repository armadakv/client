"""Response types of the Armada client."""

from __future__ import annotations

import enum
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from google.protobuf import json_format

from ._proto import armada_pb2, mvcc_pb2

__all__ = [
    "CreateTableResponse",
    "DeleteResponse",
    "DeleteTableResponse",
    "Event",
    "EventType",
    "GetResponse",
    "KeyValue",
    "ListTablesResponse",
    "Member",
    "MemberListResponse",
    "PutResponse",
    "ResponseHeader",
    "ResponseOp",
    "StatusResponse",
    "TableInfo",
    "TableStatus",
    "TxnResponse",
    "WatchResponse",
]


@dataclass(frozen=True, slots=True)
class ResponseHeader:
    """Metadata the server attaches to a response; all zero when the server sent none."""

    shard_id: int = 0
    replica_id: int = 0
    revision: int = 0
    raft_term: int = 0
    raft_leader_id: int = 0

    @classmethod
    def _from_proto(cls, header: armada_pb2.ResponseHeader) -> ResponseHeader:
        return cls(
            header.shard_id,
            header.replica_id,
            header.revision,
            header.raft_term,
            header.raft_leader_id,
        )


@dataclass(frozen=True, slots=True)
class KeyValue:
    """A key-value pair with the revisions it was created and last modified at."""

    key: bytes
    value: bytes = b""
    create_revision: int = 0
    mod_revision: int = 0

    @classmethod
    def _from_proto(cls, kv: mvcc_pb2.KeyValue) -> KeyValue:
        return cls(kv.key, kv.value, kv.create_revision, kv.mod_revision)


def _kvs(kvs: Sequence[mvcc_pb2.KeyValue]) -> list[KeyValue]:
    return [KeyValue._from_proto(kv) for kv in kvs]


@dataclass(frozen=True, slots=True)
class GetResponse:
    """Result of a get, or of one chunk of an iterate."""

    header: ResponseHeader = field(default_factory=ResponseHeader)
    #: The matched key-value pairs; empty when only the count was requested.
    kvs: list[KeyValue] = field(default_factory=list)
    #: Whether the range holds more keys than were returned (for example because of ``limit``).
    more: bool = False
    #: The number of keys within the range, when requested with ``count_only``.
    count: int = 0

    @classmethod
    def _from_proto(cls, resp: armada_pb2.RangeResponse | mvcc_pb2.ResponseOp.Range) -> GetResponse:
        header = (
            ResponseHeader._from_proto(resp.header)
            if isinstance(resp, armada_pb2.RangeResponse)
            else ResponseHeader()
        )
        return cls(header, _kvs(resp.kvs), resp.more, resp.count)


@dataclass(frozen=True, slots=True)
class PutResponse:
    header: ResponseHeader = field(default_factory=ResponseHeader)
    #: The previous key-value pair, when requested with ``prev_kv`` and the key existed.
    prev_kv: KeyValue | None = None

    @classmethod
    def _from_proto(cls, resp: armada_pb2.PutResponse | mvcc_pb2.ResponseOp.Put) -> PutResponse:
        header = (
            ResponseHeader._from_proto(resp.header)
            if isinstance(resp, armada_pb2.PutResponse)
            else ResponseHeader()
        )
        prev = KeyValue._from_proto(resp.prev_kv) if resp.HasField("prev_kv") else None
        return cls(header, prev)


@dataclass(frozen=True, slots=True)
class DeleteResponse:
    header: ResponseHeader = field(default_factory=ResponseHeader)
    #: The number of deleted keys. It is only filled in when the request sets ``count`` or
    #: ``prev_kv``; otherwise it is 0 even when keys were deleted.
    deleted: int = 0
    #: The deleted key-value pairs, when requested with ``prev_kv``.
    prev_kvs: list[KeyValue] = field(default_factory=list)

    @classmethod
    def _from_proto(
        cls, resp: armada_pb2.DeleteRangeResponse | mvcc_pb2.ResponseOp.DeleteRange
    ) -> DeleteResponse:
        header = (
            ResponseHeader._from_proto(resp.header)
            if isinstance(resp, armada_pb2.DeleteRangeResponse)
            else ResponseHeader()
        )
        return cls(header, resp.deleted, _kvs(resp.prev_kvs))


#: The response of one operation of a transaction.
ResponseOp = GetResponse | PutResponse | DeleteResponse


def _response_op(op: mvcc_pb2.ResponseOp) -> ResponseOp:
    kind = op.WhichOneof("response")
    if kind == "response_range":
        return GetResponse._from_proto(op.response_range)
    if kind == "response_put":
        return PutResponse._from_proto(op.response_put)
    if kind == "response_delete_range":
        return DeleteResponse._from_proto(op.response_delete_range)
    raise ValueError("armadakv: unknown response op type")


@dataclass(frozen=True, slots=True)
class TxnResponse:
    header: ResponseHeader = field(default_factory=ResponseHeader)
    #: Whether the compares held, so the ``then`` operations ran (``else`` otherwise).
    succeeded: bool = False
    #: One response per operation of the branch that ran, in order.
    responses: list[ResponseOp] = field(default_factory=list)

    @classmethod
    def _from_proto(cls, resp: armada_pb2.TxnResponse) -> TxnResponse:
        return cls(
            ResponseHeader._from_proto(resp.header),
            resp.succeeded,
            [_response_op(op) for op in resp.responses],
        )


class EventType(enum.IntEnum):
    PUT = mvcc_pb2.Event.PUT
    DELETE = mvcc_pb2.Event.DELETE


@dataclass(frozen=True, slots=True)
class Event:
    """A change of a key."""

    type: EventType
    #: The key-value pair after the event; for a DELETE it holds the key and revisions only.
    kv: KeyValue
    #: The pair before the event, when requested with ``prev_kv`` and still available.
    prev_kv: KeyValue | None = None

    @property
    def is_create(self) -> bool:
        """Whether the event creates the key."""
        return self.type == EventType.PUT and self.kv.create_revision == self.kv.mod_revision

    @property
    def is_modify(self) -> bool:
        """Whether the event updates an existing key."""
        return self.type == EventType.PUT and self.kv.create_revision != self.kv.mod_revision

    @classmethod
    def _from_proto(cls, ev: mvcc_pb2.Event) -> Event:
        return cls(
            EventType(ev.type),
            KeyValue._from_proto(ev.kv),
            KeyValue._from_proto(ev.prev_kv) if ev.HasField("prev_kv") else None,
        )


@dataclass(frozen=True, slots=True)
class WatchResponse:
    """The events of one or more complete revisions, or none for a progress notification."""

    header: ResponseHeader = field(default_factory=ResponseHeader)
    events: list[Event] = field(default_factory=list)

    @property
    def is_progress_notify(self) -> bool:
        """Whether this is a progress notification: every event up to ``header.revision`` has
        been delivered."""
        return not self.events


@dataclass(frozen=True, slots=True)
class Member:
    id: str
    name: str
    peer_urls: list[str] = field(default_factory=list)
    client_urls: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class MemberListResponse:
    cluster: str
    members: list[Member] = field(default_factory=list)

    @classmethod
    def _from_proto(cls, resp: armada_pb2.MemberListResponse) -> MemberListResponse:
        return cls(
            resp.cluster,
            [Member(m.id, m.name, list(m.peerURLs), list(m.clientURLs)) for m in resp.members],
        )


@dataclass(frozen=True, slots=True)
class TableStatus:
    leader: str
    raft_index: int
    raft_term: int
    raft_applied_index: int


@dataclass(frozen=True, slots=True)
class StatusResponse:
    #: The member ID of the responding member.
    id: str
    #: The semver version of the responding member.
    version: str
    info: str
    tables: dict[str, TableStatus] = field(default_factory=dict)
    #: Alarm and health information.
    errors: list[str] = field(default_factory=list)
    #: The member configuration.
    config: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def _from_proto(cls, resp: armada_pb2.StatusResponse) -> StatusResponse:
        return cls(
            resp.id,
            resp.version,
            resp.info,
            {
                name: TableStatus(t.leader, t.raftIndex, t.raftTerm, t.raftAppliedIndex)
                for name, t in resp.tables.items()
            },
            list(resp.errors),
            json_format.MessageToDict(resp.config),
        )


@dataclass(frozen=True, slots=True)
class CreateTableResponse:
    id: str


@dataclass(frozen=True, slots=True)
class DeleteTableResponse:
    pass


@dataclass(frozen=True, slots=True)
class TableInfo:
    id: str
    name: str
    config: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ListTablesResponse:
    tables: list[TableInfo] = field(default_factory=list)

    @classmethod
    def _from_proto(cls, resp: armada_pb2.ListTablesResponse) -> ListTablesResponse:
        return cls(
            [TableInfo(t.id, t.name, json_format.MessageToDict(t.config)) for t in resp.tables]
        )
