"""KV behaviour beyond the shared scenarios (go/kv_test.go)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import grpc
import grpc.aio
import pytest
from fakes import Fail, FakeKV, FakeServer

from armadakv import (
    Client,
    Cmp,
    DeleteResponse,
    GetResponse,
    Op,
    PutResponse,
    ReadRevisionUnsupportedError,
    RetryConfig,
    TxnResponse,
)
from armadakv._proto import armada_pb2, mvcc_pb2

StartServer = Callable[..., Awaitable[FakeServer]]
MakeClient = Callable[..., Client]


def chunk(*keys: str) -> armada_pb2.RangeResponse:
    return armada_pb2.RangeResponse(kvs=[mvcc_pb2.KeyValue(key=k.encode()) for k in keys])


async def test_reads_reject_revision(start_server: StartServer, make_client: MakeClient) -> None:
    server = await start_server()
    client = make_client(server.url)

    calls: dict[str, Callable[[], Any]] = {
        "get": lambda: client.get("t", "k", revision=5),
        "table.get": lambda: client.table("t").get("k", prefix=True, revision=5),
        "do get": lambda: client.do("t", Op.get("k", revision=5)),
        "do iterate": lambda: client.do("t", Op.iterate("k", revision=5)),
        "txn then get": lambda: (
            client.txn("t").then(Op.put("k", "v"), Op.get("k", revision=5)).commit()
        ),
        "txn else get": lambda: (
            client.table("t").txn().if_(Cmp.value("k")).else_(Op.get("k", revision=5)).commit()
        ),
    }
    for name, call in calls.items():
        with pytest.raises(ReadRevisionUnsupportedError):
            await call()
        assert name

    # iterate fails right away, without being iterated
    with pytest.raises(ReadRevisionUnsupportedError):
        client.iterate("t", "k", revision=5)
    with pytest.raises(ReadRevisionUnsupportedError):
        client.table("t").iterate("k", revision=5)

    assert server.kv.recorded == []

    # without a revision the same reads go through
    await client.get("t", "k")
    await client.txn("t").then(Op.get("k")).commit()
    assert len(server.kv.recorded) == 2


async def test_iterate_stops_after_stream_error(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(
        kv=FakeKV([chunk("a"), Fail(grpc.StatusCode.INTERNAL, "stream broke")])
    )
    client = make_client(server.url)

    seen: list[GetResponse] = []
    with pytest.raises(grpc.aio.AioRpcError) as err:
        async for resp in client.iterate("t", from_key=True):
            seen.append(resp)

    assert err.value.code() == grpc.StatusCode.INTERNAL
    assert [kv.key for r in seen for kv in r.kvs] == [b"a"]
    assert len(server.kv.requests("IterateRange")) == 1  # an error after data is not retried


async def test_iterate_retries_before_the_first_chunk(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(
        kv=FakeKV(Fail(grpc.StatusCode.UNAVAILABLE), [chunk("a"), chunk("b")])
    )
    client = make_client(server.url)

    got = [kv.key async for r in client.iterate("t", from_key=True) for kv in r.kvs]

    assert got == [b"a", b"b"]
    assert len(server.kv.requests("IterateRange")) == 2


async def test_iterate_early_exit_closes_the_stream(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(kv=FakeKV([chunk("a"), chunk("b"), chunk("c")]))
    client = make_client(server.url)

    it = client.iterate("t", from_key=True)
    first = await it.__anext__()
    await it.aclose()  # type: ignore[attr-defined]

    assert first.kvs[0].key == b"a"


async def test_reads_are_retried_on_unavailable(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(
        kv=FakeKV(Fail(grpc.StatusCode.UNAVAILABLE), Fail(grpc.StatusCode.UNAVAILABLE), chunk("a"))
    )
    client = make_client(server.url)

    resp = await client.get("t", "a")

    assert [kv.key for kv in resp.kvs] == [b"a"]
    assert len(server.kv.requests("Range")) == 3


async def test_reads_are_not_retried_on_other_errors(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(kv=FakeKV(Fail(grpc.StatusCode.NOT_FOUND, "no such table")))
    client = make_client(server.url)

    with pytest.raises(grpc.aio.AioRpcError) as err:
        await client.get("t", "a")

    assert err.value.code() == grpc.StatusCode.NOT_FOUND
    assert len(server.kv.requests("Range")) == 1


async def test_no_retry_config_disables_retrying(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(kv=FakeKV(Fail(grpc.StatusCode.UNAVAILABLE)))
    client = make_client(server.url, retry=RetryConfig.NO_RETRY)

    with pytest.raises(grpc.aio.AioRpcError):
        await client.get("t", "a")

    assert len(server.kv.requests("Range")) == 1


async def test_writes_are_not_retried(start_server: StartServer, make_client: MakeClient) -> None:
    server = await start_server(kv=FakeKV(Fail(grpc.StatusCode.UNAVAILABLE)))
    client = make_client(server.url)

    for call in (
        lambda: client.put("t", "k", "v"),
        lambda: client.delete("t", "k"),
        lambda: client.txn("t").then(Op.put("k", "v")).commit(),
    ):
        with pytest.raises(grpc.aio.AioRpcError) as err:
            await call()
        assert err.value.code() == grpc.StatusCode.UNAVAILABLE

    assert [r.method for r in server.kv.recorded] == ["Put", "DeleteRange", "Txn"]


async def test_retries_stop_at_max_duration(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(kv=FakeKV(Fail(grpc.StatusCode.UNAVAILABLE)))
    client = make_client(
        server.url,
        retry=RetryConfig(max_attempts=100, delay=0.02, max_delay=0.03, max_duration=0.1),
    )

    with pytest.raises(grpc.aio.AioRpcError):
        await client.get("t", "a")

    assert 2 <= len(server.kv.requests("Range")) < 100


async def test_timeout_ends_the_call(start_server: StartServer, make_client: MakeClient) -> None:
    class Slow(FakeKV):
        async def Range(self, request: Any, context: Any) -> Any:
            await asyncio.sleep(5)
            return armada_pb2.RangeResponse()

    server = await start_server(kv=Slow())
    client = make_client(server.url)

    with pytest.raises(grpc.aio.AioRpcError) as err:
        await client.get("t", "a", timeout=0.1)

    assert err.value.code() == grpc.StatusCode.DEADLINE_EXCEEDED


async def test_do_returns_the_response_of_each_op(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(
        kv=FakeKV(
            armada_pb2.PutResponse(prev_kv=mvcc_pb2.KeyValue(key=b"k", value=b"old")),
            armada_pb2.RangeResponse(count=3),
            armada_pb2.DeleteRangeResponse(deleted=2),
            armada_pb2.TxnResponse(succeeded=True),
            [chunk("a")],
        )
    )
    client = make_client(server.url)

    put = await client.do("t", Op.put("k", "v", prev_kv=True))
    assert isinstance(put, PutResponse)
    assert put.prev_kv is not None
    assert put.prev_kv.value == b"old"
    get = await client.do("t", Op.get("k", count_only=True))
    assert isinstance(get, GetResponse)
    assert get.count == 3
    delete = await client.do("t", Op.delete("k", count=True))
    assert isinstance(delete, DeleteResponse)
    assert delete.deleted == 2
    txn = await client.do("t", Op.txn([Cmp.value("k")]))
    assert isinstance(txn, TxnResponse)
    assert txn.succeeded
    it = await client.do("t", Op.iterate("k"))
    assert [r.kvs[0].key async for r in it] == [b"a"]  # type: ignore[union-attr]


async def test_put_without_prev_kv_has_none(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server()
    client = make_client(server.url)

    resp = await client.put("t", "k", b"\xff\x00")

    assert resp.prev_kv is None
    assert server.kv.requests("Put")[0].value == b"\xff\x00"
    (rec,) = server.kv.recorded
    assert rec.metadata["client-api-version"]


async def test_table_view_scopes_calls(start_server: StartServer, make_client: MakeClient) -> None:
    server = await start_server()
    table = make_client(server.url).table("scoped")

    await table.put("a", "1")
    await table.get("a", prefix=True)
    await table.delete("a", count=True)
    await table.txn().if_(Cmp.value("a")).commit()
    async for _ in table.iterate("a"):
        pass

    assert {bytes(r.table) for r in (r.request for r in server.kv.recorded)} == {b"scoped"}
    assert [r.method for r in server.kv.recorded] == [
        "Put",
        "Range",
        "DeleteRange",
        "Txn",
        "IterateRange",
    ]
    assert repr(table) == "Table('scoped')"


async def test_txn_builder_misuse(start_server: StartServer, make_client: MakeClient) -> None:
    client = make_client((await start_server()).url)
    with pytest.raises(RuntimeError, match="cannot call if_ twice"):
        client.txn("t").if_().if_()
    with pytest.raises(RuntimeError, match="cannot call if_ after then"):
        client.txn("t").then().if_()
    with pytest.raises(RuntimeError, match="cannot call then twice"):
        client.txn("t").then().then()
    with pytest.raises(RuntimeError, match="cannot call then after else_"):
        client.txn("t").else_().then()
    with pytest.raises(RuntimeError, match="cannot call else_ twice"):
        client.txn("t").else_().else_()
