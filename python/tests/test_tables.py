"""Table management."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import grpc
import grpc.aio
import pytest
from fakes import Fail, FakeServer, FakeTables

from armadakv import Client, RetryConfig
from armadakv._proto import armada_pb2

StartServer = Callable[..., Awaitable[FakeServer]]
MakeClient = Callable[..., Client]


async def test_create_delete_list(start_server: StartServer, make_client: MakeClient) -> None:
    listing = armada_pb2.ListTablesResponse(
        tables=[armada_pb2.TableInfo(id="1", name="a"), armada_pb2.TableInfo(id="2", name="b")]
    )
    listing.tables[1].config.update({"replicas": 3})
    server = await start_server(
        tables=FakeTables(armada_pb2.CreateTableResponse(id="42"), armada_pb2.DeleteTableResponse(), listing)
    )  # fmt: skip
    client = make_client(server.url)

    created = await client.create_table("a", config={"replicas": 3})
    await client.delete_table("a")
    tables = await client.list_tables()

    assert created.id == "42"
    create_req, delete_req, list_req = (r.request for r in server.tables.recorded)
    assert create_req.name == "a"
    assert dict(create_req.config) == {"replicas": 3}
    assert delete_req.name == "a"
    assert isinstance(list_req, armada_pb2.ListTablesRequest)
    assert [(t.id, t.name, t.config) for t in tables.tables] == [
        ("1", "a", {}),
        ("2", "b", {"replicas": 3}),
    ]


async def test_list_is_retried_but_create_and_delete_are_not(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(tables=FakeTables(Fail(grpc.StatusCode.UNAVAILABLE)))
    client = make_client(server.url, retry=RetryConfig(max_attempts=2, delay=0.001, max_delay=0.01))

    with pytest.raises(grpc.aio.AioRpcError):
        await client.list_tables()
    list_calls = len(server.tables.recorded)
    with pytest.raises(grpc.aio.AioRpcError):
        await client.create_table("t")
    with pytest.raises(grpc.aio.AioRpcError):
        await client.delete_table("t")

    assert list_calls == 3
    assert [r.method for r in server.tables.recorded[list_calls:]] == ["Create", "Delete"]


async def test_unauthenticated_is_reported(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(tables=FakeTables(Fail(grpc.StatusCode.UNAUTHENTICATED, "no")))
    client = make_client(server.url)

    with pytest.raises(grpc.aio.AioRpcError) as err:
        await client.list_tables()

    assert err.value.code() == grpc.StatusCode.UNAUTHENTICATED
    assert len(server.tables.recorded) == 1
