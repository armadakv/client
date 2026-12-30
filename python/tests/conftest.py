from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeServer

from armadakv import Client, RetryConfig

FIXTURES = Path(__file__).resolve().parents[2] / "conformance" / "fixtures"

#: Retries without the waiting, so tests of failing reads stay fast.
FAST_RETRY = RetryConfig(max_attempts=2, delay=0.001, max_delay=0.01)


@pytest.fixture(scope="session")
def core_fixture() -> dict[str, Any]:
    with (FIXTURES / "core-sdk.json").open() as f:
        data: dict[str, Any] = json.load(f)
    return data["scenarios"]  # type: ignore[no-any-return]


@pytest.fixture(scope="session")
def blackbox_fixture() -> dict[str, Any]:
    with (FIXTURES / "blackbox-core.json").open() as f:
        data: dict[str, Any] = json.load(f)
    return data


@pytest.fixture
async def start_server() -> AsyncIterator[Callable[..., Awaitable[FakeServer]]]:
    """Start a fake server; every started server is stopped at the end of the test."""
    started: list[FakeServer] = []

    async def start(**fakes: Any) -> FakeServer:
        server = await FakeServer(**fakes).start()
        started.append(server)
        return server

    yield start
    for server in started:
        await server.stop()


@pytest.fixture
async def make_client() -> AsyncIterator[Callable[..., Client]]:
    """Create a client; every client is closed at the end of the test."""
    clients: list[Client] = []

    def make(endpoints: Any, **options: Any) -> Client:
        options.setdefault("retry", FAST_RETRY)
        client = Client(endpoints, **options)
        client._watch_backoff = lambda attempt: 0.0
        clients.append(client)
        return client

    yield make
    for client in clients:
        await client.close()
