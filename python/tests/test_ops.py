"""Request building: compares, ranges and operation validation (go/op_test.go)."""

from __future__ import annotations

from typing import Any

import pytest

from armadakv import Cmp, Op, prefix_range_end
from armadakv._proto import mvcc_pb2
from armadakv.ops import WatchSpec

C = mvcc_pb2.Compare


def compare(**fields: Any) -> mvcc_pb2.Compare:
    return C(**fields)


@pytest.mark.parametrize(
    ("name", "cmp", "want"),
    [
        (
            "value equal",
            Cmp.value("k").eq("v"),
            compare(key=b"k", target=C.VALUE, result=C.EQUAL, value=b"v"),
        ),
        ("value existence check", Cmp.value("k"), compare(key=b"k", target=C.VALUE)),
        (
            "value existence check over prefix",
            Cmp.value("pref/").with_prefix(),
            compare(key=b"pref/", range_end=b"pref0", target=C.VALUE),
        ),
        (
            "create revision absent",
            Cmp.create_revision("k").eq(0),
            compare(key=b"k", target=C.CREATE, result=C.EQUAL, create_revision=0),
        ),
        (
            "create revision exists",
            Cmp.create_revision("k").gt(0),
            compare(key=b"k", target=C.CREATE, result=C.GREATER, create_revision=0),
        ),
        (
            "mod revision equal",
            Cmp.mod_revision("k").eq(42),
            compare(key=b"k", target=C.MOD, result=C.EQUAL, mod_revision=42),
        ),
        (
            "mod revision not equal",
            Cmp.mod_revision("k").compare("!=", 7),
            compare(key=b"k", target=C.MOD, result=C.NOT_EQUAL, mod_revision=7),
        ),
        (
            "mod revision less over range",
            Cmp.mod_revision("a").lt(10).with_range("c"),
            compare(key=b"a", range_end=b"c", target=C.MOD, result=C.LESS, mod_revision=10),
        ),
        (
            "create revision over prefix",
            Cmp.create_revision("pref/").with_prefix().lt(5),
            compare(
                key=b"pref/", range_end=b"pref0", target=C.CREATE, result=C.LESS, create_revision=5
            ),
        ),
        (
            "bytes operand",
            Cmp.value(b"\xff").ne(b"\x00"),
            compare(key=b"\xff", target=C.VALUE, result=C.NOT_EQUAL, value=b"\x00"),
        ),
    ],
)
def test_compare_request_building(name: str, cmp: Cmp, want: mvcc_pb2.Compare) -> None:
    got = Op.txn([cmp])._to_txn_request("table").compare
    assert len(got) == 1
    assert got[0] == want, name


def test_revision_zero_still_sets_the_target_union() -> None:
    got = Cmp.mod_revision("k").eq(0)._to_proto()
    assert got.WhichOneof("target_union") == "mod_revision"
    assert Cmp.value("k")._to_proto().WhichOneof("target_union") is None


@pytest.mark.parametrize(
    ("name", "build", "error"),
    [
        ("unknown operator", lambda: Cmp.mod_revision("k").compare(">=", 1), ValueError),
        ("revision operand string", lambda: Cmp.mod_revision("k").eq("1"), TypeError),
        ("revision operand bool", lambda: Cmp.create_revision("k").eq(True), TypeError),
        ("revision operand float", lambda: Cmp.create_revision("k").eq(1.5), TypeError),
        ("value operand int", lambda: Cmp.value("k").eq(1), TypeError),
        ("key type", lambda: Cmp.value(1), TypeError),  # type: ignore[arg-type]
    ],
)
def test_compare_rejects_bad_input(name: str, build: Any, error: type[Exception]) -> None:
    with pytest.raises(error):
        build()


def test_compare_is_immutable() -> None:
    base = Cmp.mod_revision("k")
    derived = base.eq(1).with_prefix()
    assert base.operator is None
    assert base.range_end == b""
    assert derived is not base


@pytest.mark.parametrize(
    ("prefix", "end"),
    [
        (b"foo", b"fop"),
        ("pref/", b"pref0"),
        (b"a\xff", b"b"),
        (b"\xff\xff", b"\x00"),
        (b"", b"\x00"),
    ],
)
def test_prefix_range_end(prefix: str | bytes, end: bytes) -> None:
    assert prefix_range_end(prefix) == end


def test_range_selectors() -> None:
    assert (Op.get("k").key, Op.get("k").range_end) == (b"k", b"")
    assert Op.get("a", range_end="c").range_end == b"c"
    assert Op.get("pref/", prefix=True).range_end == b"pref0"
    assert Op.get(prefix=True).key == b"\x00"  # the whole table
    assert Op.get(prefix=True).range_end == b"\x00"
    assert Op.get("k", from_key=True).range_end == b"\x00"
    assert (Op.get(from_key=True).key, Op.get(from_key=True).range_end) == (b"\x00", b"\x00")
    assert Op.delete("pref/", prefix=True).range_end == b"pref0"


@pytest.mark.parametrize(
    "kwargs", [{"prefix": True, "from_key": True}, {"prefix": True, "range_end": "z"}]
)
def test_conflicting_range_selectors(kwargs: dict[str, Any]) -> None:
    for build in (Op.get, Op.iterate, Op.delete, WatchSpec.build):
        with pytest.raises(ValueError, match="mutually exclusive"):
            build("k", **kwargs)


def test_range_request_mapping() -> None:
    req = Op.get(
        "a",
        range_end="z",
        limit=3,
        serializable=True,
        keys_only=True,
        count_only=True,
        min_mod_revision=1,
        max_mod_revision=2,
        min_create_revision=3,
        max_create_revision=4,
    )._to_range_request("t")
    assert (req.table, req.key, req.range_end, req.limit) == (b"t", b"a", b"z", 3)
    assert not req.linearizable
    assert req.keys_only
    assert req.count_only
    assert (
        req.min_mod_revision,
        req.max_mod_revision,
        req.min_create_revision,
        req.max_create_revision,
    ) == (1, 2, 3, 4)
    assert Op.get("a")._to_range_request("t").linearizable


def test_delete_request_mapping() -> None:
    req = Op.delete("a", prev_kv=True, count=True)._to_delete_request("t")
    assert (req.key, req.prev_kv, req.count) == (b"a", True, True)
    plain = Op.delete("a")._to_delete_request("t")
    assert (plain.prev_kv, plain.count) == (False, False)


def test_txn_request_mapping_and_write_detection() -> None:
    txn = Op.txn(
        [Cmp.value("k")],
        then=[Op.put("a", "1", prev_kv=True), Op.delete("b", count=True)],
        otherwise=[Op.get("c", prefix=True, limit=2)],
    )
    req = txn._to_txn_request("t")
    assert req.table == b"t"
    assert [op.WhichOneof("request") for op in req.success] == [
        "request_put",
        "request_delete_range",
    ]
    assert req.success[0].request_put.prev_kv
    assert req.success[1].request_delete_range.count
    assert req.failure[0].request_range.range_end == b"d"
    assert req.failure[0].request_range.limit == 2
    assert txn.is_write
    assert not Op.txn([], then=[Op.get("a")]).is_write
    assert Op.put("a", "b").is_write
    assert not Op.get("a").is_write


def test_txn_rejects_unsupported_ops() -> None:
    with pytest.raises(ValueError, match="unsupported transaction op"):
        Op.txn([], then=[Op.iterate("a")])
    with pytest.raises(ValueError, match="unsupported transaction op"):
        Op.txn([], then=[Op.txn([])])


def test_watch_create_request() -> None:
    req = WatchSpec.build(
        "pref/",
        prefix=True,
        start_revision=5,
        prev_kv=True,
        progress_notify=True,
        filter_put=True,
        filter_delete=True,
    ).to_create_request("t")
    assert (req.table, req.key, req.range_end, req.start_revision) == (
        b"t",
        b"pref/",
        b"pref0",
        5,
    )
    assert req.prev_kv
    assert req.progress_notify
    assert req.fragment
    assert list(req.filters) == [req.NOPUT, req.NODELETE]
    with pytest.raises(ValueError, match="negative start revision"):
        WatchSpec.build("k", start_revision=-1)
