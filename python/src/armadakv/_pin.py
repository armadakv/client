"""Certificate pinning for ``TLSConfig.insecure_skip_verify``.

``grpcio`` cannot turn off server certificate verification, so the client fetches the
certificate the server presents, without verifying it, and trusts exactly that certificate.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import os
import ssl
import tempfile
from dataclasses import dataclass

from ._endpoint import Endpoint

__all__ = ["Pin", "certificate_name", "check_target", "fetch_pin"]

#: Bounds fetching the certificate when the call has no timeout of its own.
FETCH_TIMEOUT = 10.0

_SAN_OID = bytes.fromhex("551d11")  # 2.5.29.17 subjectAltName
_CN_OID = bytes.fromhex("550403")  # 2.5.4.3 commonName
_DNS_NAME = 0x82
_IP_ADDRESS = 0x87
_STRING_CODECS = {0x0C: "utf-8", 0x13: "ascii", 0x16: "ascii", 0x14: "latin-1", 0x1E: "utf-16-be"}


@dataclass(frozen=True, slots=True)
class Pin:
    #: The server certificate (PEM), trusted as the only root.
    root: bytes
    #: A name of the certificate, verified in place of the endpoint's host.
    name: str


def _unix_path(target: str) -> str | None:
    if target.startswith("unix://"):
        return target[len("unix://") :]
    if target.startswith("unix:"):
        return target[len("unix:") :]
    return None


def _host_port(target: str) -> tuple[str, int] | None:
    target = target.removeprefix("dns:///").removeprefix("dns:")
    if target.startswith("["):
        host, sep, rest = target[1:].partition("]:")
    else:
        host, sep, rest = target.rpartition(":")
    if not sep or not host or not rest.isdigit() or (":" in host and not target.startswith("[")):
        return None
    return host, int(rest)


def check_target(endpoint: Endpoint) -> None:
    """Raise :class:`ValueError` when the certificate of ``endpoint`` cannot be fetched."""
    if _unix_path(endpoint.target) is None and _host_port(endpoint.target) is None:
        raise ValueError(
            f"armadakv: insecure_skip_verify does not support the endpoint {endpoint.target!r}; "
            "use https://host:port, host:port or unixs:path"
        )


def _unverified_context(identity: tuple[bytes, bytes] | None) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    if identity is not None:
        # ssl only loads a client certificate from files.
        with tempfile.TemporaryDirectory() as directory:
            paths = []
            for name, data in zip(("cert.pem", "key.pem"), identity, strict=True):
                path = os.path.join(directory, name)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                paths.append(path)
            ctx.load_cert_chain(*paths)
    return ctx


async def fetch_pin(
    endpoint: Endpoint, timeout: float | None, identity: tuple[bytes, bytes] | None = None
) -> Pin:
    """Fetch the certificate the server of ``endpoint`` presents, without verifying it.

    ``identity`` is the client certificate chain and key, for servers that require mutual TLS.
    """
    ctx = _unverified_context(identity)
    host = endpoint.server_name or None

    async def handshake() -> bytes:
        path = _unix_path(endpoint.target)
        if path is not None:
            _, writer = await asyncio.open_unix_connection(
                path, ssl=ctx, server_hostname=host or "localhost"
            )
        else:
            address = _host_port(endpoint.target)
            if address is None:
                check_target(endpoint)
            assert address is not None
            _, writer = await asyncio.open_connection(*address, ssl=ctx, server_hostname=host)
        try:
            der = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
        finally:
            writer.close()
            with contextlib.suppress(OSError, ssl.SSLError):
                await writer.wait_closed()
        if not der:
            raise ssl.SSLError("the server presented no certificate")
        return bytes(der)

    der = await asyncio.wait_for(handshake(), FETCH_TIMEOUT if timeout is None else timeout)
    return Pin(ssl.DER_cert_to_PEM_cert(der).encode(), certificate_name(der, endpoint.server_name))


def _tlv(data: bytes, pos: int) -> tuple[int, int, int]:
    """The tag, value start and value end of the DER element at ``pos``."""
    tag, length = data[pos], data[pos + 1]
    pos += 2
    if length & 0x80:
        size = length & 0x7F
        length = int.from_bytes(data[pos : pos + size], "big")
        pos += size
    if pos + length > len(data):
        raise ValueError("truncated certificate")
    return tag, pos, pos + length


def _children(data: bytes, start: int, end: int) -> list[tuple[int, int, int]]:
    out = []
    while start < end:
        tag, value_start, value_end = _tlv(data, start)
        out.append((tag, value_start, value_end))
        start = value_end
    return out


def _names(der: bytes) -> tuple[list[str], list[str], str | None]:
    """The DNS names, IP addresses and common name of a certificate."""
    _, cert_start, cert_end = _tlv(der, 0)
    _, tbs_start, tbs_end = _children(der, cert_start, cert_end)[0]
    fields = _children(der, tbs_start, tbs_end)
    if fields and fields[0][0] == 0xA0:  # explicit version
        fields = fields[1:]
    # serialNumber, signature, issuer, validity, subject, subjectPublicKeyInfo, ...
    _, subject_start, subject_end = fields[4]

    dns: list[str] = []
    ips: list[str] = []
    for tag, ext_start, _ in fields[6:]:
        if tag != 0xA3:
            continue
        _, exts_start, exts_end = _tlv(der, ext_start)
        for _, start, end in _children(der, exts_start, exts_end):
            parts = _children(der, start, end)
            if der[parts[0][1] : parts[0][2]] != _SAN_OID:
                continue
            _, value_start, value_end = parts[-1]  # extnValue, after an optional critical flag
            _, names_start, names_end = _tlv(der, value_start)
            for name_tag, name_start, name_end in _children(der, names_start, names_end):
                value = der[name_start:name_end]
                if name_tag == _DNS_NAME:
                    dns.append(value.decode("ascii"))
                elif name_tag == _IP_ADDRESS and len(value) in (4, 16):
                    ips.append(str(ipaddress.ip_address(value)))

    common_name = None
    for _, rdn_start, rdn_end in _children(der, subject_start, subject_end):
        for _, start, end in _children(der, rdn_start, rdn_end):
            (_, oid_start, oid_end), (value_tag, value_start, value_end) = _children(
                der, start, end
            )[:2]
            if der[oid_start:oid_end] == _CN_OID and value_tag in _STRING_CODECS:
                common_name = der[value_start:value_end].decode(_STRING_CODECS[value_tag])
    return dns, ips, common_name


def _same_ip(a: str, b: str) -> bool:
    try:
        return ipaddress.ip_address(a) == ipaddress.ip_address(b)
    except ValueError:
        return False


def certificate_name(der: bytes, host: str) -> str:
    """A name the certificate is valid for, preferring ``host`` when it is one of them.

    Raises:
        ValueError: the certificate names no host.
    """
    dns, ips, common_name = _names(der)
    for name in dns:
        if name.lower() == host.lower():
            return host
        if name.startswith("*.") and host.partition(".")[2].lower() == name[2:].lower():
            return host
    if any(_same_ip(ip, host) for ip in ips):
        return host
    for name in dns:
        if not name.startswith("*."):
            return name
    if dns:  # wildcards only: any label matches
        return "armadakv" + dns[0][1:]
    if ips:
        return ips[0]
    if common_name:
        return common_name
    raise ValueError("the server certificate names no host")
