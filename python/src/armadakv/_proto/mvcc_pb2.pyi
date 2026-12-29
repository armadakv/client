from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from typing import ClassVar as _ClassVar, Iterable as _Iterable, Mapping as _Mapping, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class Command(_message.Message):
    __slots__ = ("table", "type", "kv", "leader_index", "batch", "txn", "range_end", "prev_kvs", "sequence", "count", "gc_horizon")
    class CommandType(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        PUT: _ClassVar[Command.CommandType]
        DELETE: _ClassVar[Command.CommandType]
        DUMMY: _ClassVar[Command.CommandType]
        PUT_BATCH: _ClassVar[Command.CommandType]
        DELETE_BATCH: _ClassVar[Command.CommandType]
        TXN: _ClassVar[Command.CommandType]
        SEQUENCE: _ClassVar[Command.CommandType]
        GC: _ClassVar[Command.CommandType]
    PUT: Command.CommandType
    DELETE: Command.CommandType
    DUMMY: Command.CommandType
    PUT_BATCH: Command.CommandType
    DELETE_BATCH: Command.CommandType
    TXN: Command.CommandType
    SEQUENCE: Command.CommandType
    GC: Command.CommandType
    TABLE_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    KV_FIELD_NUMBER: _ClassVar[int]
    LEADER_INDEX_FIELD_NUMBER: _ClassVar[int]
    BATCH_FIELD_NUMBER: _ClassVar[int]
    TXN_FIELD_NUMBER: _ClassVar[int]
    RANGE_END_FIELD_NUMBER: _ClassVar[int]
    PREV_KVS_FIELD_NUMBER: _ClassVar[int]
    SEQUENCE_FIELD_NUMBER: _ClassVar[int]
    COUNT_FIELD_NUMBER: _ClassVar[int]
    GC_HORIZON_FIELD_NUMBER: _ClassVar[int]
    table: bytes
    type: Command.CommandType
    kv: KeyValue
    leader_index: int
    batch: _containers.RepeatedCompositeFieldContainer[KeyValue]
    txn: Txn
    range_end: bytes
    prev_kvs: bool
    sequence: _containers.RepeatedCompositeFieldContainer[Command]
    count: bool
    gc_horizon: int
    def __init__(self, table: _Optional[bytes] = ..., type: _Optional[_Union[Command.CommandType, str]] = ..., kv: _Optional[_Union[KeyValue, _Mapping]] = ..., leader_index: _Optional[int] = ..., batch: _Optional[_Iterable[_Union[KeyValue, _Mapping]]] = ..., txn: _Optional[_Union[Txn, _Mapping]] = ..., range_end: _Optional[bytes] = ..., prev_kvs: bool = ..., sequence: _Optional[_Iterable[_Union[Command, _Mapping]]] = ..., count: bool = ..., gc_horizon: _Optional[int] = ...) -> None: ...

class CommandResult(_message.Message):
    __slots__ = ("responses", "revision")
    RESPONSES_FIELD_NUMBER: _ClassVar[int]
    REVISION_FIELD_NUMBER: _ClassVar[int]
    responses: _containers.RepeatedCompositeFieldContainer[ResponseOp]
    revision: int
    def __init__(self, responses: _Optional[_Iterable[_Union[ResponseOp, _Mapping]]] = ..., revision: _Optional[int] = ...) -> None: ...

class Txn(_message.Message):
    __slots__ = ("compare", "success", "failure")
    COMPARE_FIELD_NUMBER: _ClassVar[int]
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    FAILURE_FIELD_NUMBER: _ClassVar[int]
    compare: _containers.RepeatedCompositeFieldContainer[Compare]
    success: _containers.RepeatedCompositeFieldContainer[RequestOp]
    failure: _containers.RepeatedCompositeFieldContainer[RequestOp]
    def __init__(self, compare: _Optional[_Iterable[_Union[Compare, _Mapping]]] = ..., success: _Optional[_Iterable[_Union[RequestOp, _Mapping]]] = ..., failure: _Optional[_Iterable[_Union[RequestOp, _Mapping]]] = ...) -> None: ...

class RequestOp(_message.Message):
    __slots__ = ("request_range", "request_put", "request_delete_range")
    class Range(_message.Message):
        __slots__ = ("key", "range_end", "limit", "keys_only", "count_only", "min_create_revision", "max_create_revision", "min_mod_revision", "max_mod_revision")
        KEY_FIELD_NUMBER: _ClassVar[int]
        RANGE_END_FIELD_NUMBER: _ClassVar[int]
        LIMIT_FIELD_NUMBER: _ClassVar[int]
        KEYS_ONLY_FIELD_NUMBER: _ClassVar[int]
        COUNT_ONLY_FIELD_NUMBER: _ClassVar[int]
        MIN_CREATE_REVISION_FIELD_NUMBER: _ClassVar[int]
        MAX_CREATE_REVISION_FIELD_NUMBER: _ClassVar[int]
        MIN_MOD_REVISION_FIELD_NUMBER: _ClassVar[int]
        MAX_MOD_REVISION_FIELD_NUMBER: _ClassVar[int]
        key: bytes
        range_end: bytes
        limit: int
        keys_only: bool
        count_only: bool
        min_create_revision: int
        max_create_revision: int
        min_mod_revision: int
        max_mod_revision: int
        def __init__(self, key: _Optional[bytes] = ..., range_end: _Optional[bytes] = ..., limit: _Optional[int] = ..., keys_only: bool = ..., count_only: bool = ..., min_create_revision: _Optional[int] = ..., max_create_revision: _Optional[int] = ..., min_mod_revision: _Optional[int] = ..., max_mod_revision: _Optional[int] = ...) -> None: ...
    class Put(_message.Message):
        __slots__ = ("key", "value", "prev_kv")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        PREV_KV_FIELD_NUMBER: _ClassVar[int]
        key: bytes
        value: bytes
        prev_kv: bool
        def __init__(self, key: _Optional[bytes] = ..., value: _Optional[bytes] = ..., prev_kv: bool = ...) -> None: ...
    class DeleteRange(_message.Message):
        __slots__ = ("key", "range_end", "prev_kv", "count")
        KEY_FIELD_NUMBER: _ClassVar[int]
        RANGE_END_FIELD_NUMBER: _ClassVar[int]
        PREV_KV_FIELD_NUMBER: _ClassVar[int]
        COUNT_FIELD_NUMBER: _ClassVar[int]
        key: bytes
        range_end: bytes
        prev_kv: bool
        count: bool
        def __init__(self, key: _Optional[bytes] = ..., range_end: _Optional[bytes] = ..., prev_kv: bool = ..., count: bool = ...) -> None: ...
    REQUEST_RANGE_FIELD_NUMBER: _ClassVar[int]
    REQUEST_PUT_FIELD_NUMBER: _ClassVar[int]
    REQUEST_DELETE_RANGE_FIELD_NUMBER: _ClassVar[int]
    request_range: RequestOp.Range
    request_put: RequestOp.Put
    request_delete_range: RequestOp.DeleteRange
    def __init__(self, request_range: _Optional[_Union[RequestOp.Range, _Mapping]] = ..., request_put: _Optional[_Union[RequestOp.Put, _Mapping]] = ..., request_delete_range: _Optional[_Union[RequestOp.DeleteRange, _Mapping]] = ...) -> None: ...

class ResponseOp(_message.Message):
    __slots__ = ("response_range", "response_put", "response_delete_range")
    class Range(_message.Message):
        __slots__ = ("kvs", "more", "count")
        KVS_FIELD_NUMBER: _ClassVar[int]
        MORE_FIELD_NUMBER: _ClassVar[int]
        COUNT_FIELD_NUMBER: _ClassVar[int]
        kvs: _containers.RepeatedCompositeFieldContainer[KeyValue]
        more: bool
        count: int
        def __init__(self, kvs: _Optional[_Iterable[_Union[KeyValue, _Mapping]]] = ..., more: bool = ..., count: _Optional[int] = ...) -> None: ...
    class Put(_message.Message):
        __slots__ = ("prev_kv",)
        PREV_KV_FIELD_NUMBER: _ClassVar[int]
        prev_kv: KeyValue
        def __init__(self, prev_kv: _Optional[_Union[KeyValue, _Mapping]] = ...) -> None: ...
    class DeleteRange(_message.Message):
        __slots__ = ("deleted", "prev_kvs")
        DELETED_FIELD_NUMBER: _ClassVar[int]
        PREV_KVS_FIELD_NUMBER: _ClassVar[int]
        deleted: int
        prev_kvs: _containers.RepeatedCompositeFieldContainer[KeyValue]
        def __init__(self, deleted: _Optional[int] = ..., prev_kvs: _Optional[_Iterable[_Union[KeyValue, _Mapping]]] = ...) -> None: ...
    RESPONSE_RANGE_FIELD_NUMBER: _ClassVar[int]
    RESPONSE_PUT_FIELD_NUMBER: _ClassVar[int]
    RESPONSE_DELETE_RANGE_FIELD_NUMBER: _ClassVar[int]
    response_range: ResponseOp.Range
    response_put: ResponseOp.Put
    response_delete_range: ResponseOp.DeleteRange
    def __init__(self, response_range: _Optional[_Union[ResponseOp.Range, _Mapping]] = ..., response_put: _Optional[_Union[ResponseOp.Put, _Mapping]] = ..., response_delete_range: _Optional[_Union[ResponseOp.DeleteRange, _Mapping]] = ...) -> None: ...

class Compare(_message.Message):
    __slots__ = ("result", "target", "key", "value", "create_revision", "mod_revision", "range_end")
    class CompareResult(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        EQUAL: _ClassVar[Compare.CompareResult]
        GREATER: _ClassVar[Compare.CompareResult]
        LESS: _ClassVar[Compare.CompareResult]
        NOT_EQUAL: _ClassVar[Compare.CompareResult]
    EQUAL: Compare.CompareResult
    GREATER: Compare.CompareResult
    LESS: Compare.CompareResult
    NOT_EQUAL: Compare.CompareResult
    class CompareTarget(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        VALUE: _ClassVar[Compare.CompareTarget]
        CREATE: _ClassVar[Compare.CompareTarget]
        MOD: _ClassVar[Compare.CompareTarget]
    VALUE: Compare.CompareTarget
    CREATE: Compare.CompareTarget
    MOD: Compare.CompareTarget
    RESULT_FIELD_NUMBER: _ClassVar[int]
    TARGET_FIELD_NUMBER: _ClassVar[int]
    KEY_FIELD_NUMBER: _ClassVar[int]
    VALUE_FIELD_NUMBER: _ClassVar[int]
    CREATE_REVISION_FIELD_NUMBER: _ClassVar[int]
    MOD_REVISION_FIELD_NUMBER: _ClassVar[int]
    RANGE_END_FIELD_NUMBER: _ClassVar[int]
    result: Compare.CompareResult
    target: Compare.CompareTarget
    key: bytes
    value: bytes
    create_revision: int
    mod_revision: int
    range_end: bytes
    def __init__(self, result: _Optional[_Union[Compare.CompareResult, str]] = ..., target: _Optional[_Union[Compare.CompareTarget, str]] = ..., key: _Optional[bytes] = ..., value: _Optional[bytes] = ..., create_revision: _Optional[int] = ..., mod_revision: _Optional[int] = ..., range_end: _Optional[bytes] = ...) -> None: ...

class KeyValue(_message.Message):
    __slots__ = ("key", "create_revision", "mod_revision", "value")
    KEY_FIELD_NUMBER: _ClassVar[int]
    CREATE_REVISION_FIELD_NUMBER: _ClassVar[int]
    MOD_REVISION_FIELD_NUMBER: _ClassVar[int]
    VALUE_FIELD_NUMBER: _ClassVar[int]
    key: bytes
    create_revision: int
    mod_revision: int
    value: bytes
    def __init__(self, key: _Optional[bytes] = ..., create_revision: _Optional[int] = ..., mod_revision: _Optional[int] = ..., value: _Optional[bytes] = ...) -> None: ...

class Event(_message.Message):
    __slots__ = ("type", "kv", "prev_kv")
    class EventType(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        PUT: _ClassVar[Event.EventType]
        DELETE: _ClassVar[Event.EventType]
    PUT: Event.EventType
    DELETE: Event.EventType
    TYPE_FIELD_NUMBER: _ClassVar[int]
    KV_FIELD_NUMBER: _ClassVar[int]
    PREV_KV_FIELD_NUMBER: _ClassVar[int]
    type: Event.EventType
    kv: KeyValue
    prev_kv: KeyValue
    def __init__(self, type: _Optional[_Union[Event.EventType, str]] = ..., kv: _Optional[_Union[KeyValue, _Mapping]] = ..., prev_kv: _Optional[_Union[KeyValue, _Mapping]] = ...) -> None: ...
