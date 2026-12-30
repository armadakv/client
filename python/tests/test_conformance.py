"""The shared core conformance scenarios (conformance/fixtures/core-sdk.json), run against an
in-process fake server. Mirrors go/core_conformance_test.go."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Any

import grpc
import grpc.aio
import pytest
from fakes import Fail, FakeCluster, FakeKV, FakeServer, FakeWatch, WatchScript

from armadakv import (
    Client,
    Cmp,
    CompactedError,
    EventType,
    GetResponse,
    Op,
    PutResponse,
    WatchCanceledError,
    WatchResponse,
)
from armadakv._proto import armada_pb2, mvcc_pb2

StartServer = Callable[..., Awaitable[FakeServer]]
MakeClient = Callable[..., Client]

TIMEOUT = 10


# -- fixture -> proto ---------------------------------------------------------------------


def kv_proto(d: dict[str, Any]) -> mvcc_pb2.KeyValue:
    return mvcc_pb2.KeyValue(
        key=d.get("key", "").encode(),
        value=d.get("value", "").encode(),
        create_revision=d.get("createRevision", 0),
        mod_revision=d.get("modRevision", 0),
    )


def header(d: dict[str, Any] | None) -> armada_pb2.ResponseHeader:
    return armada_pb2.ResponseHeader(revision=(d or {}).get("revision", 0))


def range_response(d: dict[str, Any]) -> armada_pb2.RangeResponse:
    return armada_pb2.RangeResponse(
        header=header(d.get("header")),
        kvs=[kv_proto(kv) for kv in d.get("kvs", [])],
        count=d.get("count", 0),
        more=d.get("more", False),
    )


def read_options(options: dict[str, Any]) -> dict[str, Any]:
    """The fixture's range options as keyword arguments."""
    kwargs: dict[str, Any] = {}
    if options.get("rangeEnd"):
        kwargs["range_end"] = options["rangeEnd"]
    for src, dst in (
        ("prefix", "prefix"),
        ("serializable", "serializable"),
        ("keysOnly", "keys_only"),
        ("countOnly", "count_only"),
        ("limit", "limit"),
        ("minModRevision", "min_mod_revision"),
        ("maxModRevision", "max_mod_revision"),
        ("minCreateRevision", "min_create_revision"),
        ("maxCreateRevision", "max_create_revision"),
    ):
        if options.get(src):
            kwargs[dst] = options[src]
    return kwargs


def assert_range_request(
    req: armada_pb2.RangeRequest, table: str, key: str, expected: dict[str, Any]
) -> None:
    assert req.table == table.encode()
    assert req.key == key.encode()
    assert req.range_end == expected["rangeEnd"].encode()
    assert req.limit == expected["limit"]
    assert req.linearizable == expected["linearizable"]
    assert req.keys_only == expected["keysOnly"]
    assert req.count_only == expected["countOnly"]
    assert req.min_mod_revision == expected.get("minModRevision", 0)
    assert req.max_mod_revision == expected.get("maxModRevision", 0)
    assert req.min_create_revision == expected.get("minCreateRevision", 0)
    assert req.max_create_revision == expected.get("maxCreateRevision", 0)


def assert_kvs(got: list[Any], want: list[dict[str, Any]]) -> None:
    assert [(kv.key, kv.value) for kv in got] == [
        (w["key"].encode(), w.get("value", "").encode()) for w in want
    ]


# -- KV scenarios -------------------------------------------------------------------------


async def _client_for(
    start_server: StartServer, make_client: MakeClient, **fakes: Any
) -> tuple[FakeServer, Client]:
    server = await start_server(**fakes)
    return server, make_client(server.url)


async def test_get_default(
    core_fixture: dict[str, Any], start_server: StartServer, make_client: MakeClient
) -> None:
    s = core_fixture["getDefault"]
    server, client = await _client_for(
        start_server, make_client, kv=FakeKV(range_response(s["response"]))
    )

    resp = await client.get(s["table"], s["key"], **read_options(s.get("options", {})))

    (req,) = server.kv.requests("Range")
    assert_range_request(req, s["table"], s["key"], s["expectedRequest"])
    assert resp.header.revision == s["response"]["header"]["revision"]
    assert_kvs(resp.kvs, s["response"]["kvs"])
    assert resp.count == s["response"]["count"]


@pytest.mark.parametrize("name", ["getPrefixKeysOnly", "getCountOnlyRange", "getRevisionFilters"])
async def test_get_options(
    name: str, core_fixture: dict[str, Any], start_server: StartServer, make_client: MakeClient
) -> None:
    s = core_fixture[name]
    server, client = await _client_for(
        start_server, make_client, kv=FakeKV(range_response(s["response"]))
    )

    resp = await client.get(s["table"], s["key"], **read_options(s["options"]))

    (req,) = server.kv.requests("Range")
    assert_range_request(req, s["table"], s["key"], s["expectedRequest"])
    assert resp.count == s["response"]["count"]
    assert resp.more == s["response"].get("more", False)
    assert_kvs(resp.kvs, s["response"]["kvs"])


@pytest.mark.parametrize("name", ["iteratePrefix", "iterateRevisionFilters"])
async def test_iterate(
    name: str, core_fixture: dict[str, Any], start_server: StartServer, make_client: MakeClient
) -> None:
    s = core_fixture[name]
    chunks = [range_response(c) for c in s["responseChunks"]]
    server, client = await _client_for(start_server, make_client, kv=FakeKV(chunks))

    got: list[GetResponse] = [
        r async for r in client.iterate(s["table"], s["key"], **read_options(s["options"]))
    ]

    (req,) = server.kv.requests("IterateRange")
    assert_range_request(req, s["table"], s["key"], s["expectedRequest"])
    assert len(got) == len(s["responseChunks"])
    for chunk, want in zip(got, s["responseChunks"], strict=True):
        assert_kvs(chunk.kvs, want["kvs"])
        assert chunk.header.revision == want["header"]["revision"]


async def test_put_prev_kv(
    core_fixture: dict[str, Any], start_server: StartServer, make_client: MakeClient
) -> None:
    s = core_fixture["putPrevKV"]
    r = s["response"]
    server, client = await _client_for(
        start_server,
        make_client,
        kv=FakeKV(
            armada_pb2.PutResponse(header=header(r["header"]), prev_kv=kv_proto(r["prevKv"]))
        ),
    )

    resp = await client.put(s["table"], s["key"], s["value"], prev_kv=s["options"]["prevKV"])

    (req,) = server.kv.requests("Put")
    assert (req.table, req.key, req.value) == (
        s["table"].encode(),
        s["key"].encode(),
        s["value"].encode(),
    )
    assert req.prev_kv == s["expectedRequest"]["prevKV"]
    assert resp.header.revision == r["header"]["revision"]
    assert resp.prev_kv is not None
    assert (resp.prev_kv.key, resp.prev_kv.value) == (
        r["prevKv"]["key"].encode(),
        r["prevKv"]["value"].encode(),
    )


@pytest.mark.parametrize("name", ["deletePrefixPrevKV", "deleteRange"])
async def test_delete(
    name: str, core_fixture: dict[str, Any], start_server: StartServer, make_client: MakeClient
) -> None:
    s = core_fixture[name]
    r = s["response"]
    server, client = await _client_for(
        start_server,
        make_client,
        kv=FakeKV(
            armada_pb2.DeleteRangeResponse(
                header=header(r["header"]),
                deleted=r["deleted"],
                prev_kvs=[kv_proto(kv) for kv in r["prevKvs"]],
            )
        ),
    )
    options = s["options"]
    kwargs: dict[str, Any] = {"prefix": options.get("prefix", False)}
    if options.get("rangeEnd"):
        kwargs["range_end"] = options["rangeEnd"]
    kwargs["prev_kv"] = options.get("prevKV", False)

    resp = await client.delete(s["table"], s["key"], **kwargs)

    (req,) = server.kv.requests("DeleteRange")
    assert (req.table, req.key) == (s["table"].encode(), s["key"].encode())
    assert req.range_end == s["expectedRequest"]["rangeEnd"].encode()
    assert req.prev_kv == s["expectedRequest"]["prevKV"]
    assert resp.deleted == r["deleted"]
    assert_kvs(resp.prev_kvs, r["prevKvs"])


def _txn_op(spec: dict[str, Any]) -> Op:
    if spec["type"] == "put":
        return Op.put(spec["key"], spec["value"], prev_kv=spec.get("prevKV", False))
    if spec["type"] == "delete":
        return Op.delete(spec["key"], prev_kv=spec.get("prevKV", False))
    return Op.get(spec["key"])


def _txn_response(s: dict[str, Any]) -> armada_pb2.TxnResponse:
    ops = []
    for r in s["response"]["responses"]:
        if r["type"] == "put":
            put = mvcc_pb2.ResponseOp.Put()
            if "prevKv" in r:
                put.prev_kv.CopyFrom(kv_proto(r["prevKv"]))
            ops.append(mvcc_pb2.ResponseOp(response_put=put))
        elif r["type"] == "delete":
            ops.append(
                mvcc_pb2.ResponseOp(
                    response_delete_range=mvcc_pb2.ResponseOp.DeleteRange(
                        deleted=r["deleted"], prev_kvs=[kv_proto(kv) for kv in r["prevKvs"]]
                    )
                )
            )
        else:
            ops.append(mvcc_pb2.ResponseOp(response_range=mvcc_pb2.ResponseOp.Range()))
    return armada_pb2.TxnResponse(
        header=header(s["response"]["header"]),
        succeeded=s["response"]["succeeded"],
        responses=ops,
    )


@pytest.mark.parametrize("name", ["txnCompareAndOps", "txnFailureOps"])
async def test_txn(
    name: str, core_fixture: dict[str, Any], start_server: StartServer, make_client: MakeClient
) -> None:
    s = core_fixture[name]
    server, client = await _client_for(start_server, make_client, kv=FakeKV(_txn_response(s)))
    cmp = s["compare"]
    assert cmp["result"] == "EQUAL"

    resp = await (
        client.txn(s["table"])
        .if_(Cmp.value(cmp["key"]).eq(cmp["value"]))
        .then(*(_txn_op(o) for o in s["success"]))
        .else_(*(_txn_op(o) for o in s["failure"]))
        .commit()
    )

    (req,) = server.kv.requests("Txn")
    assert req.table == s["table"].encode()
    (c,) = req.compare
    assert (c.key, c.value, c.result, c.target) == (
        cmp["key"].encode(),
        cmp["value"].encode(),
        mvcc_pb2.Compare.EQUAL,
        mvcc_pb2.Compare.VALUE,
    )
    for ops, specs in ((req.success, s["success"]), (req.failure, s["failure"])):
        assert len(ops) == len(specs)
        for op, spec in zip(ops, specs, strict=True):
            kind = op.WhichOneof("request")
            assert (
                kind
                == {
                    "put": "request_put",
                    "delete": "request_delete_range",
                    "get": "request_range",
                }[spec["type"]]
            )
            assert op.request_range.key.decode() == spec["key"] if kind == "request_range" else True
            if kind == "request_put":
                assert (op.request_put.key, op.request_put.value) == (
                    spec["key"].encode(),
                    spec["value"].encode(),
                )
                assert op.request_put.prev_kv == spec.get("prevKV", False)
            if kind == "request_delete_range":
                assert op.request_delete_range.key == spec["key"].encode()
                assert op.request_delete_range.prev_kv == spec.get("prevKV", False)

    want = s["response"]
    assert resp.succeeded == want["succeeded"]
    assert resp.header.revision == want["header"]["revision"]
    assert len(resp.responses) == len(want["responses"])
    for got, w in zip(resp.responses, want["responses"], strict=True):
        if w["type"] == "put":
            assert isinstance(got, PutResponse)
            assert got.prev_kv is not None
            assert got.prev_kv.key == w["prevKv"]["key"].encode()
            assert got.prev_kv.value == w["prevKv"]["value"].encode()
        elif w["type"] == "delete":
            assert type(got).__name__ == "DeleteResponse"
            assert got.deleted == w["deleted"]  # type: ignore[union-attr]
            assert_kvs(got.prev_kvs, w["prevKvs"])  # type: ignore[union-attr]
        else:
            assert isinstance(got, GetResponse)


def _build_cmp(case: dict[str, Any]) -> Cmp:
    target = case["target"]
    cmp = {
        "VALUE": Cmp.value,
        "EXISTS": Cmp.value,
        "CREATE": Cmp.create_revision,
        "MOD": Cmp.mod_revision,
    }[target](case["key"])
    if case.get("prefix"):
        cmp = cmp.with_prefix()
    elif case.get("rangeEnd"):
        cmp = cmp.with_range(case["rangeEnd"])
    if target == "EXISTS":
        return cmp
    operator = {"EQUAL": "=", "NOT_EQUAL": "!=", "GREATER": ">", "LESS": "<"}[case["result"]]
    return cmp.compare(operator, case["value"] if target == "VALUE" else case["revision"])


def _case_names(scenario: str) -> list[str]:
    import json

    from conftest import FIXTURES

    with (FIXTURES / "core-sdk.json").open() as f:
        return [c["name"] for c in json.load(f)["scenarios"][scenario]["cases"]]


async def test_txn_get_revision_filters(
    core_fixture: dict[str, Any], start_server: StartServer, make_client: MakeClient
) -> None:
    s = core_fixture["txnGetRevisionFilters"]
    server, client = await _client_for(
        start_server, make_client, kv=FakeKV(armada_pb2.TxnResponse(succeeded=True))
    )

    op = Op.get(s["key"], **read_options(s["options"]))
    await client.txn(s["table"]).then(op).commit()

    (req,) = server.kv.requests("Txn")
    (success,) = req.success
    got = success.request_range
    want = s["expectedRequest"]
    assert got.key == s["key"].encode()
    assert got.range_end == want["rangeEnd"].encode()
    assert got.limit == want["limit"]
    assert got.keys_only == want["keysOnly"]
    assert got.count_only == want["countOnly"]
    assert got.min_mod_revision == want["minModRevision"]
    assert got.max_mod_revision == want["maxModRevision"]
    assert got.min_create_revision == want["minCreateRevision"]
    assert got.max_create_revision == want["maxCreateRevision"]


@pytest.mark.parametrize("case_name", _case_names("txnCompareTargets"))
async def test_txn_compare_targets(
    case_name: str,
    core_fixture: dict[str, Any],
    start_server: StartServer,
    make_client: MakeClient,
) -> None:
    s = core_fixture["txnCompareTargets"]
    case = next(c for c in s["cases"] if c["name"] == case_name)
    server, client = await _client_for(
        start_server, make_client, kv=FakeKV(armada_pb2.TxnResponse(succeeded=True))
    )

    await client.txn(s["table"]).if_(_build_cmp(case)).commit()

    (req,) = server.kv.requests("Txn")
    assert req.table == s["table"].encode()
    (got,) = req.compare
    want = case["expected"]
    assert got.key == case["key"].encode()
    assert got.range_end == want["rangeEnd"].encode()
    assert mvcc_pb2.Compare.CompareTarget.Name(got.target) == want["target"]
    assert mvcc_pb2.Compare.CompareResult.Name(got.result) == want["result"]
    union = got.WhichOneof("target_union")
    assert {None: "none", "value": "value", "create_revision": "createRevision"}.get(
        union, "modRevision"
    ) == want["targetUnion"]
    if want["targetUnion"] == "value":
        assert got.value == want["value"].encode()
    elif want["targetUnion"] == "createRevision":
        assert got.create_revision == want["revision"]
    elif want["targetUnion"] == "modRevision":
        assert got.mod_revision == want["revision"]


async def test_get_unavailable_error(
    core_fixture: dict[str, Any], start_server: StartServer, make_client: MakeClient
) -> None:
    s = core_fixture["getUnavailableError"]
    server, client = await _client_for(
        start_server,
        make_client,
        kv=FakeKV(Fail(getattr(grpc.StatusCode, s["code"]), "conformance unavailable")),
    )

    with pytest.raises(grpc.aio.AioRpcError) as err:
        await client.get(s["table"], s["key"])

    assert err.value.code() == grpc.StatusCode.UNAVAILABLE
    # the read was retried (RetryConfig of the test client: 2 retries)
    assert len(server.kv.requests("Range")) == 3


async def test_member_list(
    core_fixture: dict[str, Any], start_server: StartServer, make_client: MakeClient
) -> None:
    s = core_fixture["memberList"]
    resp = armada_pb2.MemberListResponse(
        cluster=s["cluster"],
        members=[
            armada_pb2.Member(
                id=m["id"], name=m["name"], peerURLs=m["peerURLs"], clientURLs=m["clientURLs"]
            )
            for m in s["members"]
        ],
    )
    _, client = await _client_for(start_server, make_client, cluster=FakeCluster(resp))

    got = await client.member_list()

    assert got.cluster == s["cluster"]
    assert len(got.members) == len(s["members"])
    for member, want in zip(got.members, s["members"], strict=True):
        assert (member.id, member.name) == (want["id"], want["name"])
        assert member.peer_urls == want["peerURLs"]
        assert member.client_urls == want["clientURLs"]


# -- Watch scenarios ----------------------------------------------------------------------


def _watch_event(d: dict[str, Any]) -> mvcc_pb2.Event:
    ev = mvcc_pb2.Event(type=mvcc_pb2.Event.EventType.Value(d["type"]), kv=kv_proto(d["kv"]))
    if d.get("prevKv"):
        ev.prev_kv.CopyFrom(kv_proto(d["prevKv"]))
    return ev


def _watch_script(stream: dict[str, Any]) -> WatchScript:
    responses = [
        armada_pb2.WatchResponse(
            header=header(r.get("header")),
            watch_id=1,
            created=r.get("created", False),
            canceled=r.get("canceled", False),
            compact_revision=r.get("compactRevision", 0),
            cancel_reason=r.get("cancelReason", ""),
            fragment=r.get("fragment", False),
            events=[_watch_event(e) for e in r.get("events", [])],
        )
        for r in stream["responses"]
    ]
    error = getattr(grpc.StatusCode, stream["error"]) if stream.get("error") else None
    return WatchScript(responses, error)


def _watch_kwargs(options: dict[str, Any]) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    if options.get("rangeEnd"):
        kwargs["range_end"] = options["rangeEnd"]
    for src, dst in (
        ("prefix", "prefix"),
        ("startRevision", "start_revision"),
        ("prevKV", "prev_kv"),
        ("progressNotify", "progress_notify"),
        ("filterPut", "filter_put"),
        ("filterDelete", "filter_delete"),
    ):
        if options.get(src):
            kwargs[dst] = options[src]
    return kwargs


def _assert_event(got: Any, want: dict[str, Any]) -> None:
    assert EventType(got.type).name == want["type"]
    for kv, w in ((got.kv, want["kv"]), (got.prev_kv, want.get("prevKv"))):
        if w is None:
            assert kv is None
            continue
        assert kv.key == w["key"].encode()
        assert kv.value == w.get("value", "").encode()
        assert kv.create_revision == w.get("createRevision", 0)
        assert kv.mod_revision == w.get("modRevision", 0)


WATCH_SCENARIOS = [
    "watchOptions",
    "watchFilters",
    "watchFragments",
    "watchProgressResume",
    "watchResumeAfterEvents",
    "watchResumeStartNow",
    "watchCompacted",
    "watchCreateCanceled",
]


@pytest.mark.parametrize("name", WATCH_SCENARIOS)
async def test_watch(
    name: str, core_fixture: dict[str, Any], start_server: StartServer, make_client: MakeClient
) -> None:
    s = core_fixture[name]
    assert s["streams"], "watch scenario has no streams"
    watch = FakeWatch(*(_watch_script(st) for st in s["streams"]))
    _server, client = await _client_for(start_server, make_client, watch=watch)
    expected = s["expectedResponses"]

    got: list[WatchResponse] = []
    error: BaseException | None = None

    async def consume() -> None:
        nonlocal error
        async with contextlib.aclosing(
            client.watch(s["table"], s["key"], **_watch_kwargs(s["options"]))
        ) as responses:
            try:
                async for resp in responses:
                    got.append(resp)
                    if not s.get("expectedError") and len(got) == len(expected):
                        return
            except Exception as e:
                error = e

    await asyncio.wait_for(consume(), TIMEOUT)

    # create requests
    assert len(watch.requests) == len(s["expectedRequests"])
    for req, want in zip(watch.requests, s["expectedRequests"], strict=True):
        assert req.table == s["table"].encode()
        assert req.key == s["key"].encode()
        assert req.range_end == want["rangeEnd"].encode()
        assert req.start_revision == want["startRevision"]
        assert req.prev_kv == want["prevKV"]
        assert req.progress_notify == want["progressNotify"]
        assert req.fragment == want["fragment"]
        assert [armada_pb2.WatchCreateRequest.FilterType.Name(f) for f in req.filters] == want[
            "filters"
        ]

    # delivered responses
    assert len(got) == len(expected)
    for resp, want in zip(got, expected, strict=True):
        assert resp.header.revision == want["revision"]
        assert resp.is_progress_notify == want["progressNotify"]
        assert len(resp.events) == len(want["events"])
        for ev, w in zip(resp.events, want["events"], strict=True):
            _assert_event(ev, w)

    # the error that ends the watch
    want_err = s.get("expectedError")
    if want_err is None:
        assert error is None
        # leaving the watch closes its stream
        await asyncio.wait_for(watch.cancelled_event.wait(), TIMEOUT)
    elif want_err["type"] == "compacted":
        assert isinstance(error, CompactedError)
        assert error.compact_revision == want_err["compactRevision"]
    else:
        assert isinstance(error, WatchCanceledError)
        assert error.reason == want_err["reason"]
