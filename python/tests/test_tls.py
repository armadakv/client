"""TLS without certificate verification (``TLSConfig.insecure_skip_verify``)."""

from __future__ import annotations

import asyncio
import contextlib
import socket
import ssl
from collections.abc import Awaitable, Callable
from typing import Any

import grpc
import grpc.aio
import pytest
from fakes import FakeServer, TestCertificate, new_test_certificate

from armadakv import Client, TLSConfig, _transport, connect
from armadakv._endpoint import translate_endpoint
from armadakv._pin import certificate_name, check_target
from armadakv._proto import armada_pb2

StartServer = Callable[..., Awaitable[FakeServer]]
MakeClient = Callable[..., Client]

SKIP_VERIFY = TLSConfig(insecure_skip_verify=True)


def der(certificate: TestCertificate) -> bytes:
    first = certificate.cert_pem.split(b"-----END CERTIFICATE-----")[0]
    return ssl.PEM_cert_to_DER_cert((first + b"-----END CERTIFICATE-----\n").decode())


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# -- the certificate name used in place of the endpoint's host ----------------------------------


@pytest.mark.parametrize(
    ("names", "host", "want"),
    [
        (("localhost", "127.0.0.1"), "localhost", "localhost"),
        (("localhost", "127.0.0.1"), "127.0.0.1", "127.0.0.1"),
        (("armada.internal", "localhost"), "10.0.0.7", "armada.internal"),
        (("*.armada.internal",), "node-1.armada.internal", "node-1.armada.internal"),
        (("*.armada.internal",), "10.0.0.7", "armadakv.armada.internal"),
        (("::1",), "::1", "::1"),
        (("10.0.0.7",), "localhost", "10.0.0.7"),
        (("LOCALHOST",), "localhost", "localhost"),
    ],
)
def test_certificate_name(names: tuple[str, ...], host: str, want: str) -> None:
    assert certificate_name(der(new_test_certificate(names)), host) == want


def test_certificate_name_falls_back_to_the_common_name() -> None:
    cert = new_test_certificate((), common_name="armada-dev")
    assert certificate_name(der(cert), "localhost") == "armada-dev"


def test_certificate_name_of_a_signed_leaf() -> None:
    ca = new_test_certificate((), common_name="Armada CA")
    leaf = new_test_certificate(("armada.internal",), ca=False, issuer=ca)
    assert certificate_name(der(leaf), "localhost") == "armada.internal"


@pytest.mark.parametrize(
    "endpoint", ["https://h:8443", "h:8443", "https://[::1]:8443", "dns:///h:8443", "unixs:/s.sock"]
)
def test_supported_targets(endpoint: str) -> None:
    check_target(translate_endpoint(endpoint))


@pytest.mark.parametrize("endpoint", ["ipv4:10.0.0.1:8443", "xds:///armada"])
def test_unsupported_targets(endpoint: str) -> None:
    with pytest.raises(ValueError, match="insecure_skip_verify"):
        Client(endpoint, tls=SKIP_VERIFY)


# -- connecting ---------------------------------------------------------------------------------


async def get_succeeds(client: Client) -> None:
    await asyncio.wait_for(client.get("t", "k"), 10)


async def test_self_signed_certificate(start_server: StartServer, make_client: MakeClient) -> None:
    server = await start_server(certificate=new_test_certificate())

    await get_succeeds(make_client(server.url, tls=SKIP_VERIFY))

    with pytest.raises(grpc.aio.AioRpcError) as err:
        await make_client(server.url, tls=TLSConfig()).get("t", "k", timeout=5)
    assert err.value.code() == grpc.StatusCode.UNAVAILABLE


async def test_certificate_for_another_host(
    start_server: StartServer, make_client: MakeClient
) -> None:
    certificate = new_test_certificate(("armada.internal",))
    server = await start_server(certificate=certificate)

    await get_succeeds(make_client(server.url, tls=SKIP_VERIFY))

    trusting = TLSConfig(root_certificates=certificate.cert_pem)
    with pytest.raises(grpc.aio.AioRpcError):
        await make_client(server.url, tls=trusting).get("t", "k", timeout=5)


async def test_certificate_of_an_untrusted_ca(
    start_server: StartServer, make_client: MakeClient
) -> None:
    ca = new_test_certificate((), common_name="Armada CA")
    server = await start_server(certificate=new_test_certificate(ca=False, issuer=ca))

    await get_succeeds(make_client(server.url, tls=SKIP_VERIFY))


async def test_mutual_tls(start_server: StartServer, make_client: MakeClient) -> None:
    ca = new_test_certificate((), common_name="Client CA")
    client_cert = new_test_certificate(("client",), ca=False, issuer=ca)
    server = await start_server(certificate=new_test_certificate(), client_ca=ca)
    tls = TLSConfig(
        certificate_chain=client_cert.cert_pem,
        private_key=client_cert.key_pem,
        insecure_skip_verify=True,
    )

    await get_succeeds(make_client(server.url, tls=tls))

    with pytest.raises(grpc.aio.AioRpcError):
        await make_client(server.url, tls=SKIP_VERIFY).get("t", "k", timeout=5)


async def test_token_is_sent(start_server: StartServer, make_client: MakeClient) -> None:
    server = await start_server(certificate=new_test_certificate())
    client = make_client(server.url, tls=SKIP_VERIFY, token="secret")

    await client.list_tables()

    assert server.tables.recorded[-1].metadata["authorization"] == "Bearer secret"


async def test_status(start_server: StartServer, make_client: MakeClient) -> None:
    from fakes import FakeCluster

    server = await start_server(
        certificate=new_test_certificate(),
        cluster=FakeCluster(armada_pb2.StatusResponse(id="1", version="0.5.0")),
    )
    client = make_client(server.url, tls=SKIP_VERIFY)

    assert (await client.status(server.url, timeout=10)).version == "0.5.0"


async def test_plaintext_endpoints_are_not_affected(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server()

    await get_succeeds(make_client(server.url, tls=SKIP_VERIFY))


async def test_concurrent_calls_fetch_the_certificate_once(
    start_server: StartServer, make_client: MakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetches = 0
    fetch = _transport.fetch_pin

    async def counting(*args: Any) -> Any:
        nonlocal fetches
        fetches += 1
        return await fetch(*args)

    monkeypatch.setattr(_transport, "fetch_pin", counting)
    server = await start_server(certificate=new_test_certificate())
    client = make_client(server.url, tls=SKIP_VERIFY)

    await asyncio.wait_for(asyncio.gather(*(client.get("t", "k") for _ in range(5))), 10)
    await client.get("t", "k")

    assert fetches == 1


async def test_unreachable_endpoint_fails_as_unavailable(make_client: MakeClient) -> None:
    client = make_client(f"https://127.0.0.1:{closed_port()}", tls=SKIP_VERIFY)

    for call in (client.get("t", "k", timeout=5), client.put("t", "k", "v", timeout=5)):
        with pytest.raises(grpc.aio.AioRpcError) as err:
            await call
        assert err.value.code() == grpc.StatusCode.UNAVAILABLE
        assert "server certificate" in (err.value.details() or "")


async def test_connect_waits_for_a_server_that_comes_up_later() -> None:
    server = FakeServer(certificate=new_test_certificate())

    async def start_later() -> None:
        await asyncio.sleep(0.3)
        await server.start()

    starting = asyncio.ensure_future(start_later())
    try:
        client = await connect(server.url, tls=SKIP_VERIFY, initial_connection_timeout=10)
        await client.get("t", "k", timeout=5)
        await client.close()
    finally:
        await starting
        await server.stop()


async def test_connect_timeout_names_the_failed_fetch() -> None:
    with pytest.raises(TimeoutError, match="server certificate"):
        await connect(
            f"https://127.0.0.1:{closed_port()}", tls=SKIP_VERIFY, initial_connection_timeout=0.5
        )


# -- review fixes -------------------------------------------------------------------------------


class StallingServer:
    """Accepts TCP connections and never answers the TLS handshake."""

    def __init__(self) -> None:
        self.accepted = 0
        self._writers: list[asyncio.StreamWriter] = []

    async def start(self) -> StallingServer:
        async def held(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            self.accepted += 1
            self._writers.append(writer)

        self._server = await asyncio.start_server(held, "127.0.0.1", 0)
        self.url = f"https://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"
        return self

    async def stop(self) -> None:
        for writer in self._writers:
            writer.close()
        self._server.close()
        await self._server.wait_closed()


class DelayingProxy:
    """Forwards every connection to ``target`` after ``delay`` seconds."""

    def __init__(self, target: str, delay: float) -> None:
        self.host, port = target.rsplit(":", 1)
        self.port = int(port)
        self.delay = delay
        self._tasks: set[asyncio.Task[Any]] = set()
        self._writers: list[asyncio.StreamWriter] = []

    async def start(self) -> DelayingProxy:
        async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            with contextlib.suppress(OSError):
                while data := await reader.read(65536):
                    writer.write(data)
                    await writer.drain()
            writer.close()

        async def forward(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            self._writers.append(writer)
            await asyncio.sleep(self.delay)
            up_reader, up_writer = await asyncio.open_connection(self.host, self.port)
            self._writers.append(up_writer)
            for task in (pipe(reader, up_writer), pipe(up_reader, writer)):
                t = asyncio.ensure_future(task)
                self._tasks.add(t)
                t.add_done_callback(self._tasks.discard)

        self._server = await asyncio.start_server(forward, "127.0.0.1", 0)
        self.url = f"https://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"
        return self

    async def stop(self) -> None:
        # Since Python 3.12 wait_closed() also waits for the accepted connections to close.
        for task in self._tasks:
            task.cancel()
        for writer in self._writers:
            writer.close()
        self._server.close()
        await self._server.wait_closed()


async def wait_for_condition(condition: Callable[[], bool]) -> None:
    for _ in range(500):
        if condition():
            return
        await asyncio.sleep(0.01)
    pytest.fail("condition never held")


async def test_fetch_presents_the_client_certificate_to_a_tls12_mutual_tls_server(
    tmp_path: Any,
) -> None:
    ca = new_test_certificate((), common_name="Client CA")
    client_cert = new_test_certificate(("client",), ca=False, issuer=ca)
    server_cert = new_test_certificate()
    for name, data in {
        "server.pem": server_cert.cert_pem,
        "server.key": server_cert.key_pem,
        "ca.pem": ca.cert_pem,
    }.items():
        (tmp_path / name).write_bytes(data)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(tmp_path / "server.pem", tmp_path / "server.key")
    ctx.load_verify_locations(tmp_path / "ca.pem")
    ctx.verify_mode = ssl.CERT_REQUIRED
    server = await asyncio.start_server(lambda _r, w: w.close(), "127.0.0.1", 0, ssl=ctx)
    url = f"https://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    with_identity = Client(
        url,
        tls=TLSConfig(
            certificate_chain=client_cert.cert_pem,
            private_key=client_cert.key_pem,
            insecure_skip_verify=True,
        ),
    )
    without_identity = Client(url, tls=SKIP_VERIFY)
    try:
        pin = await with_identity._transport._fetch_pin(url, 5)
        assert pin.name == "127.0.0.1"
        with pytest.raises(grpc.aio.AioRpcError):
            await without_identity._transport._fetch_pin(url, 5)
    finally:
        await with_identity.close()
        await without_identity.close()
        server.close()
        await server.wait_closed()


async def test_close_cancels_a_fetch_for_a_removed_endpoint(make_client: MakeClient) -> None:
    stalling = await StallingServer().start()
    other = await StallingServer().start()
    client = make_client(stalling.url, tls=SKIP_VERIFY)
    try:
        call = asyncio.ensure_future(client.get("t", "k"))
        await wait_for_condition(lambda: stalling.accepted == 1)
        client.set_endpoints(other.url)

        await client.close()

        done, _ = await asyncio.wait({call}, timeout=2)
        assert done, "close() left the certificate fetch running"
        assert not client._transport._background
    finally:
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)
        await stalling.stop()
        await other.stop()


async def test_each_call_waits_for_a_shared_fetch_within_its_own_timeout(
    start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(certificate=new_test_certificate())
    proxy = await DelayingProxy(server.address, delay=1.0).start()
    try:
        client = make_client(proxy.url, tls=SKIP_VERIFY)
        long_call = asyncio.ensure_future(client.get("t", "k", timeout=10))
        await asyncio.sleep(0.05)
        loop = asyncio.get_running_loop()
        started = loop.time()
        with pytest.raises(grpc.aio.AioRpcError) as err:
            await client.get("t", "k", timeout=0.3)
        assert err.value.code() == grpc.StatusCode.DEADLINE_EXCEEDED
        assert loop.time() - started < 0.8
        await asyncio.wait_for(long_call, 10)

        short_first = make_client(proxy.url, tls=SKIP_VERIFY)
        with pytest.raises(grpc.aio.AioRpcError):
            await short_first.get("t", "k", timeout=0.3)
        await asyncio.wait_for(short_first.get("t", "k", timeout=10), 10)
    finally:
        await proxy.stop()


async def test_close_cancels_the_certificate_fetch_of_a_status_call(
    make_client: MakeClient,
) -> None:
    stalling = await StallingServer().start()
    client = make_client(stalling.url, tls=SKIP_VERIFY)
    call = asyncio.ensure_future(client.status(stalling.url))
    try:
        await wait_for_condition(lambda: stalling.accepted == 1)

        await client.close()

        done, _ = await asyncio.wait({call}, timeout=2)
        assert done, "close() left the status call's certificate fetch running"
        assert isinstance(call.exception(), RuntimeError)
    finally:
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)
        await stalling.stop()


@pytest.mark.parametrize("operation", ["get", "iterate"])
async def test_calls_keep_their_deadline_across_the_certificate_fetch(
    operation: str, start_server: StartServer, make_client: MakeClient
) -> None:
    from fakes import FakeKV, Hang

    server = await start_server(certificate=new_test_certificate(), kv=FakeKV(Hang()))
    proxy = await DelayingProxy(server.address, delay=1.0).start()
    try:
        client = make_client(proxy.url, tls=SKIP_VERIFY)
        loop = asyncio.get_running_loop()
        started = loop.time()
        with pytest.raises(grpc.aio.AioRpcError) as err:
            if operation == "get":
                await client.get("t", "k", timeout=1.5)
            else:
                async for _ in client.iterate("t", "k", timeout=1.5):
                    pass
        assert err.value.code() == grpc.StatusCode.DEADLINE_EXCEEDED
        assert loop.time() - started < 1.9
    finally:
        await proxy.stop()


async def test_wait_for_ready_fetches_the_certificate_once_the_endpoint_comes_up() -> None:
    # A FakeServer listens as soon as it is created, so create it only when the endpoint comes up.
    port = closed_port()
    client = Client(f"https://127.0.0.1:{port}", tls=SKIP_VERIFY, wait_for_ready=True)

    async def start_later() -> FakeServer:
        await asyncio.sleep(0.5)
        return await FakeServer(certificate=new_test_certificate(), port=port).start()

    starting = asyncio.ensure_future(start_later())
    try:
        await client.put("t", "k", "v", timeout=10)
        assert (await starting).kv.requests("Put")
    finally:
        await client.close()
        await (await starting).stop()


async def test_wait_for_ready_gives_up_at_the_deadline() -> None:
    client = Client(f"https://127.0.0.1:{closed_port()}", tls=SKIP_VERIFY, wait_for_ready=True)
    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        with pytest.raises(grpc.aio.AioRpcError) as err:
            await client.put("t", "k", "v", timeout=0.5)
        assert err.value.code() == grpc.StatusCode.DEADLINE_EXCEEDED
        assert 0.4 < loop.time() - started < 1.5
    finally:
        await client.close()


async def test_status_of_a_configured_endpoint_reuses_its_pinned_certificate(
    start_server: StartServer, make_client: MakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetches = 0
    fetch = _transport.fetch_pin

    async def counting(*args: Any) -> Any:
        nonlocal fetches
        fetches += 1
        return await fetch(*args)

    monkeypatch.setattr(_transport, "fetch_pin", counting)
    server = await start_server(certificate=new_test_certificate())
    client = make_client(server.url, tls=SKIP_VERIFY)

    await client.get("t", "k", timeout=10)
    await client.status(server.url, timeout=10)

    assert fetches == 1


async def test_start_fails_when_closed_while_waiting_for_a_certificate() -> None:
    stalling = await StallingServer().start()
    client = Client(stalling.url, tls=SKIP_VERIFY)
    starting = asyncio.ensure_future(client.start(initial_connection_timeout=10))
    try:
        await wait_for_condition(lambda: stalling.accepted == 1)

        await client.close()

        with pytest.raises(RuntimeError, match="closed"):
            await asyncio.wait_for(starting, 2)
    finally:
        starting.cancel()
        await asyncio.gather(starting, return_exceptions=True)
        await stalling.stop()
