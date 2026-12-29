from . import mvcc_pb2 as _mvcc_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from typing import ClassVar as _ClassVar, Iterable as _Iterable, Mapping as _Mapping, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class ReplicateError(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    USE_SNAPSHOT: _ClassVar[ReplicateError]
    LEADER_BEHIND: _ClassVar[ReplicateError]
USE_SNAPSHOT: ReplicateError
LEADER_BEHIND: ReplicateError

class MetadataRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class MetadataResponse(_message.Message):
    __slots__ = ("tables",)
    TABLES_FIELD_NUMBER: _ClassVar[int]
    tables: _containers.RepeatedCompositeFieldContainer[Table]
    def __init__(self, tables: _Optional[_Iterable[_Union[Table, _Mapping]]] = ...) -> None: ...

class Table(_message.Message):
    __slots__ = ("name", "type", "cluster_id")
    class Type(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        REPLICATED: _ClassVar[Table.Type]
        LOCAL: _ClassVar[Table.Type]
    REPLICATED: Table.Type
    LOCAL: Table.Type
    NAME_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    CLUSTER_ID_FIELD_NUMBER: _ClassVar[int]
    name: str
    type: Table.Type
    cluster_id: int
    def __init__(self, name: _Optional[str] = ..., type: _Optional[_Union[Table.Type, str]] = ..., cluster_id: _Optional[int] = ...) -> None: ...

class SnapshotRequest(_message.Message):
    __slots__ = ("table", "incremental", "leader_index", "cluster_id")
    TABLE_FIELD_NUMBER: _ClassVar[int]
    INCREMENTAL_FIELD_NUMBER: _ClassVar[int]
    LEADER_INDEX_FIELD_NUMBER: _ClassVar[int]
    CLUSTER_ID_FIELD_NUMBER: _ClassVar[int]
    table: bytes
    incremental: bool
    leader_index: int
    cluster_id: int
    def __init__(self, table: _Optional[bytes] = ..., incremental: bool = ..., leader_index: _Optional[int] = ..., cluster_id: _Optional[int] = ...) -> None: ...

class SnapshotChunk(_message.Message):
    __slots__ = ("data", "len", "index")
    DATA_FIELD_NUMBER: _ClassVar[int]
    LEN_FIELD_NUMBER: _ClassVar[int]
    INDEX_FIELD_NUMBER: _ClassVar[int]
    data: bytes
    len: int
    index: int
    def __init__(self, data: _Optional[bytes] = ..., len: _Optional[int] = ..., index: _Optional[int] = ...) -> None: ...

class SnapshotQueryRequest(_message.Message):
    __slots__ = ("table", "follower_index", "cluster_id")
    TABLE_FIELD_NUMBER: _ClassVar[int]
    FOLLOWER_INDEX_FIELD_NUMBER: _ClassVar[int]
    CLUSTER_ID_FIELD_NUMBER: _ClassVar[int]
    table: str
    follower_index: int
    cluster_id: int
    def __init__(self, table: _Optional[str] = ..., follower_index: _Optional[int] = ..., cluster_id: _Optional[int] = ...) -> None: ...

class SnapshotQueryResponse(_message.Message):
    __slots__ = ("type", "base_index", "tip_index", "object_key", "sha256", "size_bytes")
    class SnapshotType(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        NONE: _ClassVar[SnapshotQueryResponse.SnapshotType]
        FULL: _ClassVar[SnapshotQueryResponse.SnapshotType]
        INCREMENTAL: _ClassVar[SnapshotQueryResponse.SnapshotType]
    NONE: SnapshotQueryResponse.SnapshotType
    FULL: SnapshotQueryResponse.SnapshotType
    INCREMENTAL: SnapshotQueryResponse.SnapshotType
    TYPE_FIELD_NUMBER: _ClassVar[int]
    BASE_INDEX_FIELD_NUMBER: _ClassVar[int]
    TIP_INDEX_FIELD_NUMBER: _ClassVar[int]
    OBJECT_KEY_FIELD_NUMBER: _ClassVar[int]
    SHA256_FIELD_NUMBER: _ClassVar[int]
    SIZE_BYTES_FIELD_NUMBER: _ClassVar[int]
    type: SnapshotQueryResponse.SnapshotType
    base_index: int
    tip_index: int
    object_key: str
    sha256: bytes
    size_bytes: int
    def __init__(self, type: _Optional[_Union[SnapshotQueryResponse.SnapshotType, str]] = ..., base_index: _Optional[int] = ..., tip_index: _Optional[int] = ..., object_key: _Optional[str] = ..., sha256: _Optional[bytes] = ..., size_bytes: _Optional[int] = ...) -> None: ...

class ReplicateRequest(_message.Message):
    __slots__ = ("table", "leader_index", "cluster_id")
    TABLE_FIELD_NUMBER: _ClassVar[int]
    LEADER_INDEX_FIELD_NUMBER: _ClassVar[int]
    CLUSTER_ID_FIELD_NUMBER: _ClassVar[int]
    table: bytes
    leader_index: int
    cluster_id: int
    def __init__(self, table: _Optional[bytes] = ..., leader_index: _Optional[int] = ..., cluster_id: _Optional[int] = ...) -> None: ...

class ReplicateResponse(_message.Message):
    __slots__ = ("commands_response", "error_response", "leader_index")
    COMMANDS_RESPONSE_FIELD_NUMBER: _ClassVar[int]
    ERROR_RESPONSE_FIELD_NUMBER: _ClassVar[int]
    LEADER_INDEX_FIELD_NUMBER: _ClassVar[int]
    commands_response: ReplicateCommandsResponse
    error_response: ReplicateErrResponse
    leader_index: int
    def __init__(self, commands_response: _Optional[_Union[ReplicateCommandsResponse, _Mapping]] = ..., error_response: _Optional[_Union[ReplicateErrResponse, _Mapping]] = ..., leader_index: _Optional[int] = ...) -> None: ...

class ReplicateCommandsResponse(_message.Message):
    __slots__ = ("commands",)
    COMMANDS_FIELD_NUMBER: _ClassVar[int]
    commands: _containers.RepeatedCompositeFieldContainer[ReplicateCommand]
    def __init__(self, commands: _Optional[_Iterable[_Union[ReplicateCommand, _Mapping]]] = ...) -> None: ...

class ReplicateCommand(_message.Message):
    __slots__ = ("leader_index", "command")
    LEADER_INDEX_FIELD_NUMBER: _ClassVar[int]
    COMMAND_FIELD_NUMBER: _ClassVar[int]
    leader_index: int
    command: _mvcc_pb2.Command
    def __init__(self, leader_index: _Optional[int] = ..., command: _Optional[_Union[_mvcc_pb2.Command, _Mapping]] = ...) -> None: ...

class ReplicateErrResponse(_message.Message):
    __slots__ = ("error",)
    ERROR_FIELD_NUMBER: _ClassVar[int]
    error: ReplicateError
    def __init__(self, error: _Optional[_Union[ReplicateError, str]] = ...) -> None: ...
