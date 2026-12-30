"""Bearer token authentication (go/token_test.go)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import grpc
import grpc.aio
import pytest
from fakes import FakeServer, FakeWatch, TestCertificate, WatchScript, new_test_certificate

from armadakv import Client, RetryConfig, TLSConfig, TokenRequiresTLSError
from armadakv._proto import armada_pb2

StartServer = Callable[..., Awaitable[FakeServer]]
MakeClient = Callable[..., Client]


@pytest.fixture(scope="module")
def certificate() -> TestCertificate:
    return new_test_certificate()


def trusting(certificate: TestCertificate) -> TLSConfig:
    return TLSConfig(root_certificates=certificate.cert_pem)


async def test_token_is_sent_on_every_service(
    certificate: TestCertificate, start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(certificate=certificate)
    client = make_client(server.url, tls=trusting(certificate), token="secret")

    await client.list_tables()
    await client.get("t", "k")
    await client.member_list()

    for fake in (server.tables, server.kv, server.cluster):
        assert fake.recorded[-1].metadata["authorization"] == "Bearer secret"


async def test_token_on_watch_streams(
    certificate: TestCertificate, start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(
        certificate=certificate,
        watch=FakeWatch(
            WatchScript(
                [armada_pb2.WatchResponse(header=armada_pb2.ResponseHeader(revision=3))],
            )
        ),
    )
    client = make_client(server.url, tls=trusting(certificate), token="secret")

    async for resp in client.watch("t", "k", progress_notify=True):
        assert resp.is_progress_notify
        break

    assert server.watch.metadata[0]["authorization"] == "Bearer secret"


async def test_without_token_sends_no_authorization(
    certificate: TestCertificate, start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(certificate=certificate)
    client = make_client(server.url, tls=trusting(certificate))

    await client.list_tables()

    assert "authorization" not in server.tables.recorded[-1].metadata


async def test_empty_token_sends_no_authorization(
    certificate: TestCertificate, start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(certificate=certificate)
    client = make_client(server.url, tls=trusting(certificate), token="")

    await client.list_tables()

    assert "authorization" not in server.tables.recorded[-1].metadata


async def test_token_over_tls_reaches_the_tables_api(
    certificate: TestCertificate, start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(certificate=certificate)
    client = make_client(server.url, tls=trusting(certificate), token="secret")

    await client.list_tables()

    assert server.tables.recorded[-1].metadata["authorization"] == "Bearer secret"


@pytest.mark.parametrize("endpoint", ["http://127.0.0.1:8443", "127.0.0.1:8443"])
def test_token_requires_tls(endpoint: str) -> None:
    with pytest.raises(TokenRequiresTLSError):
        Client(endpoint, token="secret")


def test_token_allows_tls_on_scheme_less_endpoint(certificate: TestCertificate) -> None:
    Client("127.0.0.1:8443", token="secret", tls=trusting(certificate))


def test_token_allows_https_without_explicit_tls_config() -> None:
    Client("https://127.0.0.1:8443", token="secret")


def test_token_refused_when_any_endpoint_is_plaintext() -> None:
    with pytest.raises(TokenRequiresTLSError, match="http://b:1"):
        Client(["https://a:1", "http://b:1"], token="secret")


def test_set_endpoints_cannot_downgrade_a_token_client() -> None:
    client = Client("https://a:1", token="secret")

    with pytest.raises(TokenRequiresTLSError):
        client.set_endpoints("http://a:1")

    assert client.endpoints == ["https://a:1"]


async def test_untrusted_server_certificate_is_rejected(
    certificate: TestCertificate, start_server: StartServer, make_client: MakeClient
) -> None:
    server = await start_server(certificate=certificate, tables=None)
    other = new_test_certificate()
    client = make_client(
        server.url, tls=trusting(other), token="secret", retry=RetryConfig.NO_RETRY
    )

    with pytest.raises(grpc.aio.AioRpcError) as err:
        await client.list_tables(timeout=5)

    assert err.value.code() == grpc.StatusCode.UNAVAILABLE
    assert server.tables.recorded == []  # the token never reached the server
