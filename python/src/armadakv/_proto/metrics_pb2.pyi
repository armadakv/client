from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from typing import ClassVar as _ClassVar, Optional as _Optional

DESCRIPTOR: _descriptor.FileDescriptor

class MetricsRequest(_message.Message):
    __slots__ = ("format",)
    FORMAT_FIELD_NUMBER: _ClassVar[int]
    format: str
    def __init__(self, format: _Optional[str] = ...) -> None: ...

class MetricsResponse(_message.Message):
    __slots__ = ("metrics_data", "timestamp")
    METRICS_DATA_FIELD_NUMBER: _ClassVar[int]
    TIMESTAMP_FIELD_NUMBER: _ClassVar[int]
    metrics_data: str
    timestamp: int
    def __init__(self, metrics_data: _Optional[str] = ..., timestamp: _Optional[int] = ...) -> None: ...
