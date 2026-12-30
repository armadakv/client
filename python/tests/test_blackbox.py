"""Black-box conformance against a real Armada server (conformance/fixtures/blackbox-core.json).

Opt-in: set ``ARMADA_BLACKBOX=1`` (needs Docker). ``ARMADA_IMAGE`` overrides the server image and
``ARMADA_IMAGE_PLATFORM`` its platform (default linux/amd64). Mirrors
go/core_blackbox_conformance_test.go and go/tables_token_blackbox_test.go.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import grpc
import grpc.aio
import pytest
from fakes import new_test_certificate

from armadakv import (
    Client,
    Cmp,
    Op,
    TLSConfig,
    TokenRequiresTLSError,
    WatchCanceledError,
    connect,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("ARMADA_BLACKBOX") != "1" or shutil.which("docker") is None,
    reason="set ARMADA_BLACKBOX=1 (and have docker) to enable black-box conformance tests",
)

DEFAULT_IMAGE = "ghcr.io/armadakv/armada:v0.5.0"
DEFAULT_PLATFORM = "linux/amd64"
LEADER_LOG = re.compile(
    r"raft: storage\.leaderUpdated \{ShardID:1000 ReplicaID:1 Term:[0-9]+ LeaderID:1\}"
)
STARTUP_TIMEOUT = 120


class ArmadaContainer:
    """A single-node Armada server in a Docker container, started with the docker CLI."""

    def __init__(
        self,
        image: str,
        platform: str,
        *,
        tls_dir: Path | None = None,
        extra: list[str] | None = None,
    ) -> None:
        scheme = "https" if tls_dir else "http"
        args = [
            "docker", "run", "--detach", "--platform", platform,
            "--name", f"armada-python-blackbox-{uuid.uuid4().hex[:8]}",
            "--publish", "127.0.0.1::8443",
        ]  # fmt: skip
        if tls_dir:
            args += ["--volume", f"{tls_dir}:/etc/armada/tls:ro"]
        args += [
            image, "leader", "--dev-mode",
            "--memberlist.cluster-name", "blackbox-conformance",
            "--memberlist.node-name", "armada-1",
            "--api.address", f"{scheme}://0.0.0.0:8443",
            "--api.advertise-address", f"{scheme}://0.0.0.0:8443",
            "--rest.address", "http://0.0.0.0:8079",
            "--raft.state-machine-dir", "/tmp/stable",
            "--raft.node-host-dir", "/tmp/raft",
            "--raft.address", "127.0.0.1:5012",
            "--raft.initial-members", "127.0.0.1:5012",
            "--tables.names=default",
        ]  # fmt: skip
        if tls_dir:
            args += [
                "--api.cert-filename", "/etc/armada/tls/server.pem",
                "--api.key-filename", "/etc/armada/tls/server.key",
            ]  # fmt: skip
        args += extra or []
        self.id = subprocess.run(
            args, check=True, capture_output=True, text=True, timeout=600
        ).stdout.strip()
        self.scheme = scheme
        try:
            self._wait_for_leader()
            port = (
                subprocess.run(
                    ["docker", "port", self.id, "8443/tcp"],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                .stdout.split(":")[-1]
                .strip()
            )
        except BaseException:
            self.stop()
            raise
        self.endpoint = f"{scheme}://127.0.0.1:{port}"

    def _wait_for_leader(self) -> None:
        deadline = time.monotonic() + STARTUP_TIMEOUT
        logs = ""
        while time.monotonic() < deadline:
            proc = subprocess.run(
                ["docker", "logs", self.id], capture_output=True, text=True, check=False
            )
            logs = proc.stdout + proc.stderr
            if LEADER_LOG.search(logs):
                return
            running = subprocess.run(
                ["docker", "inspect", "--format", "{{.State.Running}}", self.id],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.strip()
            if running != "true":
                raise RuntimeError(f"armada exited during startup:\n{logs[-2000:]}")
            time.sleep(0.5)
        raise TimeoutError(f"armada did not elect a leader in {STARTUP_TIMEOUT}s:\n{logs[-2000:]}")

    def stop(self) -> None:
        subprocess.run(["docker", "rm", "--force", self.id], capture_output=True, check=False)


@pytest.fixture(scope="module")
def image() -> str:
    return os.environ.get("ARMADA_IMAGE") or DEFAULT_IMAGE


@pytest.fixture(scope="module")
def platform() -> str:
    return os.environ.get("ARMADA_IMAGE_PLATFORM") or DEFAULT_PLATFORM


@pytest.fixture(scope="module")
def armada(image: str, platform: str) -> Iterator[ArmadaContainer]:
    container = ArmadaContainer(image, platform)
    yield container
    container.stop()


@pytest.fixture
async def client(armada: ArmadaContainer) -> Client:
    c = await connect(armada.endpoint, initial_connection_timeout=30)
    try:
        yield c  # type: ignore[misc]
    finally:
        await c.close()


async def wait_for_table_read(table: Any, key: str) -> Any:
    """Read until the table serves, so a freshly created table is ready before a request that is
    not retried."""
    deadline = time.monotonic() + 30
    while True:
        try:
            return await table.get(key)
        except grpc.aio.AioRpcError:
            if time.monotonic() > deadline:
                raise
            await asyncio.sleep(0.2)


async def seed(table: Any, kvs: list[dict[str, str]]) -> None:
    for kv in kvs:
        await table.put(kv["key"], kv["value"])


def keys(resp: Any) -> list[str]:
    return [kv.key.decode() for kv in resp.kvs]


def watermark(resp: Any) -> int:
    return max((kv.mod_revision for kv in resp.kvs), default=0)


async def txn_holds(table: Any, cmp: Cmp, *then: Op) -> bool:
    return bool((await table.txn().if_(cmp).then(*then).commit()).succeeded)


async def test_table_lifecycle(client: Client, blackbox_fixture: dict[str, Any]) -> None:
    name = blackbox_fixture["scenarios"]["tableLifecycle"]["table"]

    await client.create_table(name)
    assert name in [t.name for t in (await client.list_tables()).tables]
    await client.delete_table(name)
    assert name not in [t.name for t in (await client.list_tables()).tables]


async def test_put_get(client: Client, blackbox_fixture: dict[str, Any]) -> None:
    s = blackbox_fixture["scenarios"]["putGet"]
    await client.create_table(s["table"])
    table = client.table(s["table"])

    await table.put(s["key"], s["value"])
    resp = await table.get(s["key"])

    assert resp.count == 1
    assert [kv.value for kv in resp.kvs] == [s["value"].encode()]


async def test_iterate_prefix(client: Client, blackbox_fixture: dict[str, Any]) -> None:
    s = blackbox_fixture["scenarios"]["iteratePrefix"]
    await client.create_table(s["table"])
    table = client.table(s["table"])
    await seed(table, s["seed"])

    got = [k async for r in table.iterate(s["prefix"], prefix=True) for k in keys(r)]

    assert sorted(got) == sorted(s["expectedKeys"])


async def test_revision_filters(client: Client, blackbox_fixture: dict[str, Any]) -> None:
    s = blackbox_fixture["scenarios"]["revisionFilters"]
    await client.create_table(s["table"])
    table = client.table(s["table"])
    await seed(table, s["seed"])
    mark = watermark(await table.get("", from_key=True))
    assert mark > 0
    await seed(table, s["changes"])

    for name, option, want in (
        ("min mod revision after seed", {"min_mod_revision": mark + 1}, "minModRevisionAfterSeed"),
        ("max mod revision at seed", {"max_mod_revision": mark}, "maxModRevisionAtSeed"),
        ("min create revision after seed", {"min_create_revision": mark + 1}, "minCreateRevisionAfterSeed"),
        ("max create revision at seed", {"max_create_revision": mark}, "maxCreateRevisionAtSeed"),
    ):  # fmt: skip
        got = keys(await table.get(s["prefix"], prefix=True, **option))
        assert got == s["expected"][want], name

    iterated = [
        k
        async for r in table.iterate(s["prefix"], prefix=True, min_mod_revision=mark + 1)
        for k in keys(r)
    ]
    assert iterated == s["expected"]["minModRevisionAfterSeed"]


async def test_txn_revision_filters(client: Client, blackbox_fixture: dict[str, Any]) -> None:
    """A transaction Get carries the same revision filters as a plain Get."""
    s = blackbox_fixture["scenarios"]["txnRevisionFilters"]
    await client.create_table(s["table"])
    table = client.table(s["table"])
    await seed(table, s["seed"])
    mark = watermark(await table.get("", from_key=True))
    assert mark > 0
    await seed(table, s["changes"])

    for name, option, want in (
        ("min mod revision after seed", {"min_mod_revision": mark + 1}, "minModRevisionAfterSeed"),
        ("max mod revision at seed", {"max_mod_revision": mark}, "maxModRevisionAtSeed"),
        ("min create revision after seed", {"min_create_revision": mark + 1}, "minCreateRevisionAfterSeed"),
        ("max create revision at seed", {"max_create_revision": mark}, "maxCreateRevisionAtSeed"),
    ):  # fmt: skip
        resp = await table.txn().then(Op.get(s["prefix"], prefix=True, **option)).commit()
        (got,) = resp.responses
        assert keys(got) == s["expected"][want], name


async def test_delete_prefix(client: Client, blackbox_fixture: dict[str, Any]) -> None:
    s = blackbox_fixture["scenarios"]["deletePrefix"]
    await client.create_table(s["table"])
    table = client.table(s["table"])
    await seed(table, s["seed"])

    resp = await table.delete(s["prefix"], prefix=True, count=True)

    assert resp.deleted == s["expectedDeleted"]
    assert sorted(keys(await table.get("", from_key=True))) == sorted(s["remainingKeys"])


@pytest.mark.parametrize("name", ["txnSuccess", "txnFailure"])
async def test_txn_branches(client: Client, blackbox_fixture: dict[str, Any], name: str) -> None:
    s = blackbox_fixture["scenarios"][name]
    await client.create_table(s["table"])
    table = client.table(s["table"])
    await seed(table, s["seed"])

    resp = await (
        table.txn()
        .if_(Cmp.value(s["compare"]["key"]).eq(s["compare"]["value"]))
        .then(*(Op.put(p["key"], p["value"]) for p in s["successPuts"]))
        .else_(*(Op.put(p["key"], p["value"]) for p in s["failurePuts"]))
        .commit()
    )

    assert resp.succeeded == s["expectedSucceeded"]
    assert len(resp.responses) == s["expectedResponseCount"]
    for expected in s["successPuts"] if s["expectedSucceeded"] else s["failurePuts"]:
        got = await table.get(expected["key"])
        assert [kv.value for kv in got.kvs] == [expected["value"].encode()]
    if not s["expectedSucceeded"]:
        kept = await table.get(s["successPuts"][0]["key"])
        assert [kv.value for kv in kept.kvs] == [s["seed"][0]["value"].encode()]


async def test_txn_insert_if_absent(client: Client, blackbox_fixture: dict[str, Any]) -> None:
    s = blackbox_fixture["scenarios"]["txnInsertIfAbsent"]
    await client.create_table(s["table"])
    table = client.table(s["table"])
    assert (await wait_for_table_read(table, s["key"])).kvs == []

    absent = Cmp.create_revision(s["key"]).eq(0)
    assert await txn_holds(table, absent, Op.put(s["key"], s["value"]))
    assert not await txn_holds(table, absent, Op.put(s["key"], s["secondValue"]))
    assert [kv.value for kv in (await table.get(s["key"])).kvs] == [s["value"].encode()]


async def test_txn_compare_and_swap(client: Client, blackbox_fixture: dict[str, Any]) -> None:
    s = blackbox_fixture["scenarios"]["txnCompareAndSwap"]
    await client.create_table(s["table"])
    table = client.table(s["table"])
    await table.put(s["key"], s["seedValue"])
    (kv,) = (await table.get(s["key"])).kvs
    assert kv.mod_revision != 0

    unchanged = Cmp.mod_revision(s["key"]).eq(kv.mod_revision)
    assert await txn_holds(table, unchanged, Op.put(s["key"], s["swapValue"]))
    assert not await txn_holds(table, unchanged, Op.put(s["key"], s["staleValue"]))
    assert [kv.value for kv in (await table.get(s["key"])).kvs] == [s["swapValue"].encode()]


async def test_txn_create_revision_exists(client: Client, blackbox_fixture: dict[str, Any]) -> None:
    s = blackbox_fixture["scenarios"]["txnCreateRevisionExists"]
    await client.create_table(s["table"])
    table = client.table(s["table"])
    await seed(table, s["seed"])

    assert await txn_holds(table, Cmp.create_revision(s["presentKey"]).gt(0))
    assert not await txn_holds(table, Cmp.create_revision(s["missingKey"]).gt(0))


async def test_txn_range_revision(client: Client, blackbox_fixture: dict[str, Any]) -> None:
    s = blackbox_fixture["scenarios"]["txnRangeRevision"]
    await client.create_table(s["table"])
    table = client.table(s["table"])
    await seed(table, s["seed"])
    mark = watermark(await table.get(s["prefix"], prefix=True))
    assert mark > 0

    prefix, missing = s["prefix"], s["missingPrefix"]
    for name, cmp, want in (
        ("every key modified at or before the watermark", Cmp.mod_revision(prefix).with_prefix().lt(mark + 1), True),
        ("a key modified at the watermark", Cmp.mod_revision(prefix).with_prefix().lt(mark), False),
        ("every key exists", Cmp.create_revision(prefix).with_prefix().gt(0), True),
        ("empty range compares as revision 0", Cmp.create_revision(missing).with_prefix().eq(0), True),
        ("empty range is not modified", Cmp.mod_revision(missing).with_prefix().gt(0), False),
    ):  # fmt: skip
        assert await txn_holds(table, cmp) is want, name


async def test_txn_exists(client: Client, blackbox_fixture: dict[str, Any]) -> None:
    s = blackbox_fixture["scenarios"]["txnExists"]
    await client.create_table(s["table"])
    table = client.table(s["table"])
    await seed(table, s["seed"])

    for name, cmp, want in (
        ("existing key", Cmp.value(s["key"]), True),
        ("missing key", Cmp.value(s["missingKey"]), False),
        ("prefix with keys", Cmp.value(s["prefix"]).with_prefix(), True),
        ("prefix without keys", Cmp.value(s["missingPrefix"]).with_prefix(), False),
    ):
        assert await txn_holds(table, cmp) is want, name


async def test_watch(client: Client, blackbox_fixture: dict[str, Any]) -> None:
    s = blackbox_fixture["scenarios"]["watch"]
    await client.create_table(s["table"])
    table = client.table(s["table"])

    async def apply(change: dict[str, Any]) -> None:
        if change.get("delete"):
            await table.delete(change["key"])
        else:
            await table.put(change["key"], change["value"])

    await apply(s["history"][0])
    (first,) = (await table.get(s["history"][0]["key"])).kvs
    for change in s["history"][1:]:
        await apply(change)

    events = []
    last_revision = 0

    async def consume() -> None:
        nonlocal last_revision
        async with contextlib.aclosing(
            table.watch(s["prefix"], prefix=True, start_revision=first.mod_revision, prev_kv=True)
        ) as responses:
            async for resp in responses:
                for ev in resp.events:
                    assert ev.kv.mod_revision >= last_revision, "events out of order"
                    last_revision = ev.kv.mod_revision
                    events.append(ev)
                if len(events) == len(s["expectedHistory"]) and resp.events:
                    await apply(s["live"])
                if len(events) > len(s["expectedHistory"]):
                    return

    await asyncio.wait_for(consume(), 30)

    want = [*s["expectedHistory"], s["expectedLive"]]
    assert len(events) == len(want)
    for i, (ev, w) in enumerate(zip(events, want, strict=True)):
        assert (ev.type.name, ev.kv.key.decode(), ev.kv.value.decode()) == (
            w["type"],
            w["key"],
            w.get("value", ""),
        ), f"event {i}"
        if w.get("create"):
            assert ev.is_create, f"event {i}"
    assert events[-1].prev_kv is not None
    assert events[-1].prev_kv.value.decode() == s["expectedLive"]["prevValue"]

    async def consume_missing_table() -> None:
        async with contextlib.aclosing(
            client.watch(s["missingTable"], s["prefix"], prefix=True)
        ) as responses:
            async for _ in responses:
                pass

    with pytest.raises(WatchCanceledError):
        await asyncio.wait_for(consume_missing_table(), 30)


async def test_member_list(client: Client, blackbox_fixture: dict[str, Any]) -> None:
    resp = await client.member_list()

    assert len(resp.members) >= blackbox_fixture["scenarios"]["memberList"]["minMembers"]


async def test_tables_token(blackbox_fixture: dict[str, Any], image: str, platform: str) -> None:
    """Armada over TLS with ``--tables.token``: the Tables API accepts only the token, the KV API
    needs none."""
    s = blackbox_fixture["scenarios"]["tablesToken"]
    cert = new_test_certificate()
    with tempfile.TemporaryDirectory() as tmp:
        tls_dir = Path(tmp)
        (tls_dir / "server.pem").write_bytes(cert.cert_pem)
        (tls_dir / "server.key").write_bytes(cert.key_pem)
        # Armada runs as a non-root user, which must be able to enter the mounted directory.
        tls_dir.chmod(0o755)
        for f in tls_dir.iterdir():
            f.chmod(0o644)
        container = ArmadaContainer(
            image, platform, tls_dir=tls_dir, extra=[f"--tables.token={s['token']}"]
        )
        try:
            tls = TLSConfig(root_certificates=cert.cert_pem)

            async def new_client(**options: Any) -> Client:
                return await connect(
                    container.endpoint, tls=tls, initial_connection_timeout=30, **options
                )

            authorized = await new_client(token=s["token"])
            anonymous = await new_client()
            wrong = await new_client(token=s["token"] + "-wrong")
            try:
                await authorized.create_table(s["table"])
                assert s["table"] in [t.name for t in (await authorized.list_tables()).tables]

                for name, c in (("no token", anonymous), ("wrong token", wrong)):
                    with pytest.raises(grpc.aio.AioRpcError) as err:
                        await c.list_tables()
                    assert err.value.code() == grpc.StatusCode.UNAUTHENTICATED, name

                # The KV API does not check the token.
                await anonymous.table(s["table"]).put("key", "value")

                host = container.endpoint.removeprefix("https://")
                with pytest.raises(TokenRequiresTLSError):
                    Client(f"http://{host}", token=s["token"])
            finally:
                for c in (authorized, anonymous, wrong):
                    await c.close()
        finally:
            container.stop()
