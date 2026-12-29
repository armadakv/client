from . import replication_pb2 as _replication_pb2
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from typing import ClassVar as _ClassVar, Mapping as _Mapping, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class BackupRequest(_message.Message):
    __slots__ = ("table",)
    TABLE_FIELD_NUMBER: _ClassVar[int]
    table: bytes
    def __init__(self, table: _Optional[bytes] = ...) -> None: ...

class RestoreMessage(_message.Message):
    __slots__ = ("info", "chunk")
    INFO_FIELD_NUMBER: _ClassVar[int]
    CHUNK_FIELD_NUMBER: _ClassVar[int]
    info: RestoreInfo
    chunk: _replication_pb2.SnapshotChunk
    def __init__(self, info: _Optional[_Union[RestoreInfo, _Mapping]] = ..., chunk: _Optional[_Union[_replication_pb2.SnapshotChunk, _Mapping]] = ...) -> None: ...

class RestoreInfo(_message.Message):
    __slots__ = ("table", "format")
    TABLE_FIELD_NUMBER: _ClassVar[int]
    FORMAT_FIELD_NUMBER: _ClassVar[int]
    table: bytes
    format: str
    def __init__(self, table: _Optional[bytes] = ..., format: _Optional[str] = ...) -> None: ...

class RestoreResponse(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class ResetRequest(_message.Message):
    __slots__ = ("table", "reset_all")
    TABLE_FIELD_NUMBER: _ClassVar[int]
    RESET_ALL_FIELD_NUMBER: _ClassVar[int]
    table: bytes
    reset_all: bool
    def __init__(self, table: _Optional[bytes] = ..., reset_all: bool = ...) -> None: ...

class ResetResponse(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...
