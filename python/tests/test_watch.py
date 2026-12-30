"""Watch behaviour beyond the shared scenarios (go/watch_test.go)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable

import grpc
import grpc.aio
import pytest
from fakes import FakeServer, FakeWatch, WatchScript

from armadakv import Client, EventType, WatchResponse, _transport
from armadakv._proto import armada_pb2, mvcc_pb2

StartServer = Callable[..., Awaitable[FakeServer]]
MakeClient = Callable[..., Client]


def put_event(key: str, create: int, mod: int, value: str = "v") -> mvcc_pb2.Event:
    return mvcc_pb2.Event(
        type=mvcc_pb2.Event.PUT,
        kv=mvcc_pb2.KeyValue(
            key=key.encode(), value=value.encode(), create_revision=create, mod_revision=mod
        ),
    )


def response(revision: int, *events: mvcc_pb2.Event, **fields: bool) -> armada_pb2.WatchResponse:
    return armada_pb2.WatchResponse(
        header=armada_pb2.ResponseHeader(revision=revision), events=events, **fields
    )


async def collect(it: object, count: int) -> list[WatchResponse]:
    got: list[WatchResponse] = []
    async with contextlib.aclosing(it) as responses:  # type: ignore[type-var]
        async for resp in responses:
            got.append(resp)
            if len(got) == count:
                break
    return got


async def test_event_mapping(start_server: StartServer, make_client: MakeClient) -> None:
    delete = mvcc_pb2.Event(
        type=mvcc_pb2.Event.DELETE,
        kv=mvcc_pb2.KeyValue(key=b"k", create_revision=3, mod_revision=9),
        prev_kv=mvcc_pb2.KeyValue(key=b"k", value=b"old", create_revision=3, mod_revision=3),
    )
    server = await start_server(
        watch=FakeWatch(
            WatchScript(
                [
                    response(1, put_event("k", 1, 1)),
                    response(2, put_event("k", 1, 2)),
                    response(9, delete),
                ]
            )
        )
    )
    client = make_client(server.url)

    created, modified, deleted = [
        r.events[0] for r in await asyncio.wait_for(collect(client.watch("t", "k"), 3), 10)
    ]

    assert (created.type, created.is_create, created.is_modify) == (EventType.PUT, True, False)
    assert (modified.is_create, modified.is_modify) == (False, True)
    assert (deleted.type, deleted.is_create, deleted.is_modify) == (EventType.DELETE, False, False)
    assert deleted.prev_kv is not None
    assert deleted.prev_kv.value == b"old"
    assert deleted.kv.value == b""
    assert created.prev_kv is None


async def test_non_transient_error_ends_the_watch(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(
        watch=FakeWatch(WatchScript([response(1, put_event("k", 1, 1))], grpc.StatusCode.INTERNAL))
    )
    client = make_client(server.url)

    got: list[WatchResponse] = []
    with pytest.raises(grpc.aio.AioRpcError) as err:
        async for resp in client.watch("t", "k"):
            got.append(resp)

    assert err.value.code() == grpc.StatusCode.INTERNAL
    assert len(got) == 1
    assert len(server.watch.requests) == 1  # no resume


async def test_clean_end_of_stream_resumes(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(
        watch=FakeWatch(
            WatchScript([response(5, put_event("k", 5, 5))], end=True),
            WatchScript([response(6, put_event("k", 5, 6))]),
        )
    )
    client = make_client(server.url)

    got = await asyncio.wait_for(collect(client.watch("t", "k", start_revision=5), 2), 10)

    assert [r.events[0].kv.mod_revision for r in got] == [5, 6]
    assert [r.start_revision for r in server.watch.requests] == [5, 6]


async def test_resume_when_the_server_is_unreachable_at_first(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(
        watch=FakeWatch(
            WatchScript([], grpc.StatusCode.UNAVAILABLE),
            WatchScript([], grpc.StatusCode.UNAVAILABLE),
            WatchScript([response(7, put_event("k", 7, 7))]),
        )
    )
    client = make_client(server.url)

    got = await asyncio.wait_for(collect(client.watch("t", "k"), 1), 10)

    assert got[0].header.revision == 7
    assert len(server.watch.requests) == 3


async def test_leaving_the_watch_closes_the_stream(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(watch=FakeWatch(WatchScript([response(1, put_event("k", 1, 1))])))
    client = make_client(server.url)

    await asyncio.wait_for(collect(client.watch("t", "k"), 1), 10)

    await asyncio.wait_for(server.watch.cancelled_event.wait(), 10)


async def test_cancelling_the_consumer_closes_the_stream(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server()
    client = make_client(server.url)
    started = asyncio.Event()

    async def consume() -> None:
        started.set()
        async for _ in client.watch("t", "k"):
            pass

    task = asyncio.create_task(consume())
    await started.wait()
    for _ in range(200):  # until the server has seen the create request
        if server.watch.requests:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    await asyncio.wait_for(server.watch.cancelled_event.wait(), 10)


async def test_table_watch_is_scoped(start_server: StartServer, make_client: MakeClient) -> None:
    server = await start_server(watch=FakeWatch(WatchScript([response(1, put_event("p/a", 1, 1))])))
    table = make_client(server.url).table("scoped")

    await asyncio.wait_for(collect(table.watch("p/", prefix=True, filter_delete=True), 1), 10)

    (req,) = server.watch.requests
    assert (req.table, req.key, req.range_end) == (b"scoped", b"p/", b"p0")
    assert list(req.filters) == [armada_pb2.WatchCreateRequest.NODELETE]


async def test_invalid_options_fail_right_away(
    start_server: StartServer, make_client: MakeClient
) -> None:
    client = make_client((await start_server()).url)

    with pytest.raises(ValueError, match="negative start revision"):
        client.watch("t", "k", start_revision=-1)
    with pytest.raises(ValueError, match="mutually exclusive"):
        client.watch("t", "k", prefix=True, from_key=True)


async def test_watch_resumes_on_another_endpoint_when_its_endpoint_is_dropped(
    start_server: StartServer, make_client: MakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_transport, "RETIRED_GRACE", 0.05)
    first = await start_server(watch=FakeWatch(WatchScript([response(1, put_event("k", 1, 1))])))
    second = await start_server(watch=FakeWatch(WatchScript([response(2, put_event("k", 1, 2))])))
    client = make_client(first.url)

    async with contextlib.aclosing(client.watch("t", "k")) as responses:
        assert (await asyncio.wait_for(anext(responses), 10)).events[0].kv.mod_revision == 1
        client.set_endpoints(second.url)
        resumed = await asyncio.wait_for(anext(responses), 10)

    assert resumed.events[0].kv.mod_revision == 2
    assert [r.start_revision for r in second.watch.requests] == [2]


async def test_cancelling_a_watch_consumer_still_cancels(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server()
    client = make_client(server.url)

    async def consume() -> None:
        async with contextlib.aclosing(client.watch("t", "k")) as responses:
            async for _ in responses:
                pass

    task = asyncio.ensure_future(consume())
    await asyncio.wait_for(_until(lambda: bool(server.watch.requests)), 10)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)


async def _until(condition: Callable[[], bool]) -> None:
    for _ in range(2000):
        if condition():
            return
        await asyncio.sleep(0.005)
    pytest.fail("condition never held")


async def test_a_stream_lost_before_the_last_fragment_replays_the_whole_revision(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(
        watch=FakeWatch(
            WatchScript(
                [response(7, put_event("a", 1, 7), fragment=True)],
                error=grpc.StatusCode.UNAVAILABLE,
            ),
            WatchScript(
                [
                    response(7, put_event("a", 1, 7), fragment=True),
                    response(7, put_event("b", 1, 7)),
                ]
            ),
        )
    )
    client = make_client(server.url)

    (delivered,) = await asyncio.wait_for(
        collect(client.watch("t", "a", start_revision=5, prefix=True), 1), 10
    )

    assert [e.kv.key for e in delivered.events] == [b"a", b"b"]
    assert [r.start_revision for r in server.watch.requests] == [5, 5]


@pytest.mark.parametrize("python_310", [False, True])
async def test_cancelling_a_watch_on_a_dropped_endpoint_before_its_grace_is_over_cancels(
    start_server: StartServer,
    make_client: MakeClient,
    monkeypatch: pytest.MonkeyPatch,
    python_310: bool,
) -> None:
    if python_310:  # Task.cancelling() does not exist before Python 3.11
        monkeypatch.setattr(_transport, "_cancel_requests", lambda: 0)
    first, second = await start_server(), await start_server()
    client = make_client(first.url)

    async def consume() -> None:
        async with contextlib.aclosing(client.watch("t", "k")) as responses:
            async for _ in responses:
                pass

    task = asyncio.ensure_future(consume())
    await asyncio.wait_for(_until(lambda: bool(first.watch.requests)), 10)
    client.set_endpoints(second.url)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert not second.watch.requests
