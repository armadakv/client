"""Client construction, endpoints and lifecycle (go/client_test.go)."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator, Awaitable, Callable

import grpc
import grpc.aio
import pytest
from fakes import Fail, FakeCluster, FakeKV, FakeServer, Hang

import armadakv
from armadakv import (
    Client,
    NoAvailableEndpointsError,
    OldClusterError,
    RetryConfig,
    TLSConfig,
    _transport,
    connect,
)
from armadakv._proto import armada_pb2, mvcc_pb2

StartServer = Callable[..., Awaitable[FakeServer]]
MakeClient = Callable[..., Client]


def closed_port_endpoint() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}"


def test_no_endpoints() -> None:
    for endpoints in ([], "", [""]):
        with pytest.raises(NoAvailableEndpointsError):
            Client(endpoints)


def test_recv_limit_must_exceed_send_limit() -> None:
    with pytest.raises(ValueError, match="recv limit"):
        Client("http://a:1", max_send_message_size=2048, max_receive_message_size=1024)
    Client("http://a:1", max_send_message_size=1024, max_receive_message_size=2048)


def test_tls_config_validation(tmp_path: object) -> None:
    with pytest.raises(ValueError, match="both be present"):
        TLSConfig(certificate_chain=b"cert")
    with pytest.raises(ValueError, match="both be present"):
        TLSConfig(private_key=b"key")
    with pytest.raises(OSError, match=r"missing\.pem"):
        TLSConfig.from_files(ca_file="/nonexistent/missing.pem")


def test_tls_config_from_files(tmp_path: object) -> None:
    from pathlib import Path

    d = Path(str(tmp_path))
    (d / "ca.pem").write_bytes(b"CA")
    (d / "c.pem").write_bytes(b"CERT")
    (d / "k.pem").write_bytes(b"KEY")
    cfg = TLSConfig.from_files(d / "ca.pem", str(d / "c.pem"), d / "k.pem", server_name="n")
    assert (cfg.root_certificates, cfg.certificate_chain, cfg.private_key, cfg.server_name) == (
        b"CA",
        b"CERT",
        b"KEY",
        "n",
    )


def test_retry_config_validation() -> None:
    RetryConfig(max_attempts=0, delay=0.001, max_delay=0.002)
    for kwargs in (
        {"max_attempts": -1},
        {"delay": 0},
        {"delay": 1.0, "max_delay": 1.0},
        {"delay": 0.1, "max_delay": 1.0, "max_duration": 0.1},
    ):
        with pytest.raises(ValueError, match=next(iter(kwargs))):
            RetryConfig(**kwargs)  # type: ignore[arg-type]
    assert RetryConfig(4, 0.05, 1.0, None) == RetryConfig.DEFAULT


async def test_connect_times_out_on_a_closed_port() -> None:
    with pytest.raises(TimeoutError, match=r"did not become ready within 0\.3s"):
        await connect(closed_port_endpoint(), initial_connection_timeout=0.3)


async def test_connect_waits_for_a_listening_server(start_server: StartServer) -> None:
    server = await start_server()

    client = await connect(server.url, initial_connection_timeout=10)

    try:
        await client.get("t", "k")
    finally:
        await client.close()


async def test_connect_does_not_wait_without_a_timeout() -> None:
    client = await connect(closed_port_endpoint(), initial_connection_timeout=None)
    await client.close()


async def test_calls_honor_the_timeout_on_a_dead_endpoint(make_client: MakeClient) -> None:
    client = make_client(closed_port_endpoint(), wait_for_ready=True, retry=RetryConfig.NO_RETRY)

    with pytest.raises(grpc.aio.AioRpcError) as err:
        await client.get("t", "k", timeout=0.3)

    assert err.value.code() == grpc.StatusCode.DEADLINE_EXCEEDED


async def test_context_manager_closes_the_client(start_server: StartServer) -> None:
    server = await start_server()

    async with Client(server.url) as client:
        await client.put("t", "k", "v")

    with pytest.raises(RuntimeError, match="closed"):
        await client.put("t", "k", "v")
    await client.close()  # idempotent


async def test_round_robin_over_endpoints(
    start_server: StartServer, make_client: MakeClient
) -> None:
    a, b = await start_server(), await start_server()
    client = make_client([a.url, b.url])

    for _ in range(6):
        await client.get("t", "k")

    assert len(a.kv.recorded) == len(b.kv.recorded) == 3


async def test_read_fails_over_to_the_next_endpoint(
    start_server: StartServer, make_client: MakeClient
) -> None:
    live = await start_server(kv=FakeKV(armada_pb2.RangeResponse(count=7)))
    client = make_client([closed_port_endpoint(), live.url])

    for _ in range(4):
        assert (await client.get("t", "k")).count == 7


async def test_set_endpoints_switches_servers(
    start_server: StartServer, make_client: MakeClient
) -> None:
    a, b = await start_server(), await start_server()
    client = make_client(a.url)
    await client.get("t", "k")

    client.set_endpoints(b.url)
    await client.get("t", "k")

    assert client.endpoints == [b.url]
    assert (len(a.kv.recorded), len(b.kv.recorded)) == (1, 1)
    with pytest.raises(NoAvailableEndpointsError):
        client.set_endpoints()
    assert client.endpoints == [b.url]


async def test_sync_replaces_endpoints_by_the_membership(
    start_server: StartServer, make_client: MakeClient
) -> None:
    other = await start_server()
    members = armada_pb2.MemberListResponse(
        cluster="c",
        members=[
            armada_pb2.Member(id="1", name="one", clientURLs=[other.url]),
            armada_pb2.Member(id="2", name="", clientURLs=["http://unnamed:1"]),  # not joined
        ],
    )
    first = await start_server(cluster=FakeCluster(members))
    client = make_client(first.url)

    await client.sync()

    assert client.endpoints == [other.url]
    await client.get("t", "k")
    assert len(other.kv.recorded) == 1


async def test_auto_sync(start_server: StartServer, make_client: MakeClient) -> None:
    other = await start_server()
    first = await start_server(
        cluster=FakeCluster(
            armada_pb2.MemberListResponse(
                members=[armada_pb2.Member(id="1", name="one", clientURLs=[other.url])]
            )
        )
    )
    client = make_client(first.url, auto_sync_interval=0.05)
    await client.start()

    for _ in range(100):
        if client.endpoints == [other.url]:
            break
        await asyncio.sleep(0.05)

    assert client.endpoints == [other.url]


async def test_status_of_an_endpoint(start_server: StartServer, make_client: MakeClient) -> None:
    status = armada_pb2.StatusResponse(
        id="1", version="0.5.0", info="armada", errors=["alarm"],
        tables={"t": armada_pb2.TableStatus(leader="1", raftIndex=5, raftTerm=2, raftAppliedIndex=4)},
    )  # fmt: skip
    status.config.update({"raft": {"address": "x"}, "dev": True})
    server = await start_server(cluster=FakeCluster(status))
    client = make_client("http://127.0.0.1:1")  # the endpoint asked for need not be the client's

    got = await client.status(server.url)

    assert (got.id, got.version, got.info, got.errors) == ("1", "0.5.0", "armada", ["alarm"])
    assert (got.tables["t"].leader, got.tables["t"].raft_index) == ("1", 5)
    assert (got.tables["t"].raft_term, got.tables["t"].raft_applied_index) == (2, 4)
    assert got.config == {"raft": {"address": "x"}, "dev": True}
    assert server.cluster.requests("Status")[0].config is True


async def test_status_honors_the_timeout(make_client: MakeClient) -> None:
    client = make_client("http://127.0.0.1:1")

    with pytest.raises(grpc.aio.AioRpcError):
        await client.status(closed_port_endpoint(), timeout=0.3)


@pytest.mark.parametrize(
    ("version", "rejected"), [("0.4.9", True), ("0.5.0", False), ("1.0.0", False)]
)
async def test_reject_old_cluster(start_server: StartServer, version: str, rejected: bool) -> None:
    server = await start_server(
        cluster=FakeCluster(armada_pb2.StatusResponse(id="1", version=version))
    )

    if rejected:
        with pytest.raises(OldClusterError):
            await connect(server.url, reject_old_cluster=True)
    else:
        client = await connect(server.url, reject_old_cluster=True)
        await client.close()


def test_public_api_is_importable() -> None:
    for name in armadakv.__all__:
        assert hasattr(armadakv, name), name


async def wait_until(condition: Callable[[], bool], timeout: float = 5) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        assert asyncio.get_running_loop().time() < deadline, "condition never held"
        await asyncio.sleep(0.005)


async def test_failed_async_with_entry_cleans_up(start_server: StartServer) -> None:
    server = await start_server(cluster=FakeCluster(Fail(grpc.StatusCode.UNAVAILABLE)))
    client = Client(server.url, reject_old_cluster=True, auto_sync_interval=60)

    with pytest.raises(grpc.aio.AioRpcError):
        async with client:
            pytest.fail("entering the context should fail")

    assert client._transport.closed
    assert not client._transport._background


async def test_status_after_close_is_refused(start_server: StartServer) -> None:
    server = await start_server()
    client = Client(server.url)
    await client.close()

    with pytest.raises(RuntimeError, match="closed"):
        await client.status(server.url)


async def test_close_ends_a_status_call_in_flight(start_server: StartServer) -> None:
    server = await start_server(cluster=FakeCluster(Hang()))
    client = Client(server.url)
    call = asyncio.ensure_future(client.status(server.url))
    try:
        await wait_until(lambda: bool(server.cluster.recorded))

        await client.close()

        done, _ = await asyncio.wait({call}, timeout=5)
        assert done, "close() left the status call running"
        assert call.cancelled() or isinstance(call.exception(), grpc.aio.AioRpcError)
    finally:
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)


async def test_close_right_after_set_endpoints_closes_the_dropped_channel(
    start_server: StartServer,
) -> None:
    first, second = await start_server(), await start_server()
    client = Client(first.url)
    await client.get("t", "k")
    dropped = next(iter(client._transport._conns.values())).channel

    client.set_endpoints(second.url)
    await client.close()

    assert dropped.get_state() == grpc.ChannelConnectivity.SHUTDOWN
    assert not client._transport._retired


async def test_calls_in_flight_on_a_dropped_endpoint_fail_as_unavailable(
    start_server: StartServer, make_client: MakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_transport, "RETIRED_GRACE", 0.05)
    hanging = await start_server(kv=FakeKV(armada_pb2.PutResponse(), armada_pb2.RangeResponse()))
    hanging.kv.responses = [Hang()]
    healthy = await start_server(kv=FakeKV(armada_pb2.RangeResponse()))
    client = make_client(hanging.url)

    write = asyncio.ensure_future(client.put("t", "k", "v"))
    read = asyncio.ensure_future(client.get("t", "k"))
    await wait_until(lambda: len(hanging.kv.recorded) == 2)
    client.set_endpoints(healthy.url)

    with pytest.raises(grpc.aio.AioRpcError) as write_err:
        await asyncio.wait_for(write, 5)
    assert write_err.value.code() == grpc.StatusCode.UNAVAILABLE
    await asyncio.wait_for(read, 5)  # reads move on to the next endpoint
    assert healthy.kv.requests("Range")


async def collect(
    stream: AsyncIterator[armada_pb2.RangeResponse],
) -> list[armada_pb2.RangeResponse]:
    return [item async for item in stream]


async def test_iterate_before_the_first_chunk_moves_on_when_its_endpoint_is_dropped(
    start_server: StartServer, make_client: MakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_transport, "RETIRED_GRACE", 0.05)
    hanging = await start_server(kv=FakeKV(Hang()))
    chunk = armada_pb2.RangeResponse(kvs=[mvcc_pb2.KeyValue(key=b"k")])
    healthy = await start_server(kv=FakeKV([chunk]))
    client = make_client(hanging.url)

    stream = asyncio.ensure_future(collect(client.iterate("t", "k")))
    await wait_until(lambda: bool(hanging.kv.recorded))
    client.set_endpoints(healthy.url)

    got = await asyncio.wait_for(stream, 5)
    assert [r.kvs[0].key for r in got] == [b"k"]


async def test_iterate_after_the_first_chunk_fails_as_unavailable_when_its_endpoint_is_dropped(
    start_server: StartServer, make_client: MakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_transport, "RETIRED_GRACE", 0.05)
    chunk = armada_pb2.RangeResponse(kvs=[mvcc_pb2.KeyValue(key=b"k")])
    hanging = await start_server(kv=FakeKV([chunk, Hang()]))
    healthy = await start_server(kv=FakeKV([chunk]))
    client = make_client(hanging.url)
    seen: list[armadakv.GetResponse] = []

    async def consume() -> None:
        async for resp in client.iterate("t", "k"):
            seen.append(resp)
            client.set_endpoints(healthy.url)

    with pytest.raises(grpc.aio.AioRpcError) as err:
        await asyncio.wait_for(consume(), 5)

    assert err.value.code() == grpc.StatusCode.UNAVAILABLE
    assert len(seen) == 1
    assert not healthy.kv.recorded


@pytest.mark.parametrize("python_310", [False, True])
async def test_cancelling_a_call_on_a_dropped_endpoint_before_its_grace_is_over_cancels(
    start_server: StartServer,
    make_client: MakeClient,
    monkeypatch: pytest.MonkeyPatch,
    python_310: bool,
) -> None:
    if python_310:  # Task.cancelling() does not exist before Python 3.11
        monkeypatch.setattr(_transport, "_cancel_requests", lambda: 0)
    hanging = await start_server(kv=FakeKV(Hang()))
    healthy = await start_server(kv=FakeKV(armada_pb2.RangeResponse()))
    client = make_client(hanging.url)

    read = asyncio.ensure_future(client.get("t", "k"))
    await wait_until(lambda: bool(hanging.kv.recorded))
    client.set_endpoints(healthy.url)
    read.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(read, 5)
    assert not healthy.kv.recorded


async def test_closed_client_cannot_be_started(start_server: StartServer) -> None:
    server = await start_server()
    client = Client(server.url, auto_sync_interval=60)
    await client.close()

    with pytest.raises(RuntimeError, match="closed"):
        await client.start()
    with pytest.raises(RuntimeError, match="closed"):
        async with client:
            pytest.fail("entering the context should fail")

    assert not client._transport._background
