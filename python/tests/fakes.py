"""In-process fake Armada servers: scripted gRPC services that record what they receive."""

from __future__ import annotations

import asyncio
import datetime
import ipaddress
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import grpc
import grpc.aio
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from armadakv._proto import armada_pb2, armada_pb2_grpc


@dataclass
class Fail:
    """A scripted RPC failure."""

    code: grpc.StatusCode
    message: str = "scripted failure"


class Hang:
    """A scripted RPC that never answers."""


@dataclass
class Recorded:
    method: str
    request: Any
    metadata: dict[str, str]


class _Scripted:
    """Responses served round robin, like the Go fake; no script serves empty responses."""

    def __init__(self, *responses: Any) -> None:
        self.responses: list[Any] = list(responses)
        self.recorded: list[Recorded] = []
        self._idx = 0

    def requests(self, method: str | None = None) -> list[Any]:
        return [r.request for r in self.recorded if method in (None, r.method)]

    def record(self, method: str, request: Any, context: grpc.aio.ServicerContext) -> None:
        md = {k: v if isinstance(v, str) else v.decode() for k, v in context.invocation_metadata()}
        self.recorded.append(Recorded(method, request, md))

    def next(self) -> Any:
        if not self.responses:
            return None
        resp = self.responses[self._idx % len(self.responses)]
        self._idx += 1
        return resp


class FakeKV(_Scripted, armada_pb2_grpc.KVServicer):
    """``IterateRange`` serves a script item that is a list of chunks (optionally ending in a
    :class:`Fail`); the other RPCs serve a response message or a :class:`Fail`."""

    async def _unary(self, method: str, request: Any, context: Any, empty: Any) -> Any:
        self.record(method, request, context)
        item = self.next()
        if isinstance(item, Fail):
            await context.abort(item.code, item.message)
        if isinstance(item, Hang):
            await asyncio.get_running_loop().create_future()
        return empty if item is None else item

    async def Range(self, request: Any, context: Any) -> Any:
        return await self._unary("Range", request, context, armada_pb2.RangeResponse())

    async def Put(self, request: Any, context: Any) -> Any:
        return await self._unary("Put", request, context, armada_pb2.PutResponse())

    async def DeleteRange(self, request: Any, context: Any) -> Any:
        return await self._unary("DeleteRange", request, context, armada_pb2.DeleteRangeResponse())

    async def Txn(self, request: Any, context: Any) -> Any:
        return await self._unary("Txn", request, context, armada_pb2.TxnResponse())

    async def IterateRange(self, request: Any, context: Any) -> AsyncIterator[Any]:
        self.record("IterateRange", request, context)
        item = self.next()
        if isinstance(item, Fail):
            await context.abort(item.code, item.message)
        if isinstance(item, Hang):
            await asyncio.get_running_loop().create_future()
        for chunk in item or []:
            if isinstance(chunk, Fail):
                await context.abort(chunk.code, chunk.message)
            if isinstance(chunk, Hang):
                await asyncio.get_running_loop().create_future()
            yield chunk


@dataclass
class WatchScript:
    """What the fake sends on one watch stream, then it ends with ``error`` or, without one,
    stays open until the client closes it."""

    responses: list[armada_pb2.WatchResponse] = field(default_factory=list)
    error: grpc.StatusCode | None = None
    #: End the stream cleanly (status OK) after the responses instead of keeping it open.
    end: bool = False


class FakeWatch(armada_pb2_grpc.WatchServicer):
    """The i-th Watch stream plays the i-th script; further streams stay open and silent."""

    def __init__(self, *scripts: WatchScript) -> None:
        self.scripts = list(scripts)
        self.requests: list[armada_pb2.WatchCreateRequest] = []
        self.metadata: list[dict[str, str]] = []
        self.cancelled = 0
        self._streams = 0
        self.cancelled_event = asyncio.Event()

    async def Watch(self, request_iterator: Any, context: Any) -> AsyncIterator[Any]:
        index = self._streams
        self._streams += 1
        self.metadata.append(
            {k: v if isinstance(v, str) else v.decode() for k, v in context.invocation_metadata()}
        )
        script = self.scripts[index] if index < len(self.scripts) else WatchScript()
        try:
            first = await request_iterator.__anext__()
            self.requests.append(first.create_request)
            for resp in script.responses:
                yield resp
            if script.error is not None:
                await context.abort(script.error, "conformance stream error")
            if script.end:
                return
            await asyncio.get_running_loop().create_future()  # until the client closes the stream
        except asyncio.CancelledError:
            self.cancelled += 1
            self.cancelled_event.set()
            raise


class FakeCluster(_Scripted, armada_pb2_grpc.ClusterServicer):
    async def MemberList(self, request: Any, context: Any) -> Any:
        self.record("MemberList", request, context)
        item = self.next()
        if isinstance(item, Fail):
            await context.abort(item.code, item.message)
        return item or armada_pb2.MemberListResponse()

    async def Status(self, request: Any, context: Any) -> Any:
        self.record("Status", request, context)
        item = self.next()
        if isinstance(item, Fail):
            await context.abort(item.code, item.message)
        if isinstance(item, Hang):
            await asyncio.get_running_loop().create_future()
        return item or armada_pb2.StatusResponse()


class FakeTables(_Scripted, armada_pb2_grpc.TablesServicer):
    async def _call(self, method: str, request: Any, context: Any, empty: Any) -> Any:
        self.record(method, request, context)
        item = self.next()
        if isinstance(item, Fail):
            await context.abort(item.code, item.message)
        return empty if item is None else item

    async def Create(self, request: Any, context: Any) -> Any:
        return await self._call("Create", request, context, armada_pb2.CreateTableResponse())

    async def Delete(self, request: Any, context: Any) -> Any:
        return await self._call("Delete", request, context, armada_pb2.DeleteTableResponse())

    async def List(self, request: Any, context: Any) -> Any:
        return await self._call("List", request, context, armada_pb2.ListTablesResponse())


@dataclass(frozen=True)
class TestCertificate:
    """A certificate and its key; ``cert_pem`` may hold the issuing chain after the leaf."""

    __test__ = False

    cert_pem: bytes
    key_pem: bytes


def new_test_certificate(
    names: tuple[str, ...] = ("localhost", "127.0.0.1", "::1"),
    *,
    common_name: str = "localhost",
    ca: bool = True,
    issuer: TestCertificate | None = None,
) -> TestCertificate:
    """A certificate for ``names`` (DNS names or IP addresses), self-signed unless ``issuer``
    signs it; a signed certificate's ``cert_pem`` holds the issuer after the leaf."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    issuer_cert = x509.load_pem_x509_certificate(issuer.cert_pem) if issuer else None
    issuer_key: Any = (
        serialization.load_pem_private_key(issuer.key_pem, password=None) if issuer else key
    )
    alt_names: list[x509.GeneralName] = []
    for n in names:
        try:
            alt_names.append(x509.IPAddress(ipaddress.ip_address(n)))
        except ValueError:
            alt_names.append(x509.DNSName(n))
    now = datetime.datetime.now(datetime.timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(issuer_cert.subject if issuer_cert else name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(hours=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    if alt_names:
        builder = builder.add_extension(x509.SubjectAlternativeName(alt_names), critical=False)
    cert = builder.sign(issuer_key, hashes.SHA256())
    return TestCertificate(
        cert.public_bytes(serialization.Encoding.PEM) + (issuer.cert_pem if issuer else b""),
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        ),
    )


class FakeServer:
    """A gRPC server hosting the given fakes on a free localhost port."""

    def __init__(
        self,
        *,
        kv: FakeKV | None = None,
        watch: FakeWatch | None = None,
        cluster: FakeCluster | None = None,
        tables: FakeTables | None = None,
        certificate: TestCertificate | None = None,
        client_ca: TestCertificate | None = None,
        port: int = 0,
    ) -> None:
        self.kv = kv or FakeKV()
        self.watch = watch or FakeWatch()
        self.cluster = cluster or FakeCluster()
        self.tables = tables or FakeTables()
        self.certificate = certificate
        self._server = grpc.aio.server()
        armada_pb2_grpc.add_KVServicer_to_server(self.kv, self._server)
        armada_pb2_grpc.add_WatchServicer_to_server(self.watch, self._server)
        armada_pb2_grpc.add_ClusterServicer_to_server(self.cluster, self._server)
        armada_pb2_grpc.add_TablesServicer_to_server(self.tables, self._server)
        if certificate is None:
            port = self._server.add_insecure_port(f"127.0.0.1:{port}")
        else:
            creds = grpc.ssl_server_credentials(
                [(certificate.key_pem, certificate.cert_pem)],
                root_certificates=client_ca.cert_pem if client_ca else None,
                require_client_auth=client_ca is not None,
            )
            port = self._server.add_secure_port(f"127.0.0.1:{port}", creds)
        self.address = f"127.0.0.1:{port}"

    @property
    def url(self) -> str:
        return ("https://" if self.certificate else "http://") + self.address

    async def start(self) -> FakeServer:
        await self._server.start()
        return self

    async def stop(self) -> None:
        await self._server.stop(0)
