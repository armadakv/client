"""Interpretation of endpoint strings."""

from __future__ import annotations

import enum
import posixpath
from dataclasses import dataclass
from urllib.parse import urlsplit

__all__ = ["Credentials", "Endpoint", "translate_endpoint"]


class Credentials(enum.Enum):
    """Whether an endpoint needs TLS credentials."""

    REQUIRE = "require"  # https, unixs: always TLS
    DROP = "drop"  # http: always plaintext
    OPTIONAL = "optional"  # no scheme, unix, others: TLS only when configured


@dataclass(frozen=True, slots=True)
class Endpoint:
    #: The gRPC target to dial.
    target: str
    #: The name the server certificate is verified against, when it differs from the target.
    server_name: str
    credentials: Credentials


def _host_from_host_port(ep: str) -> str:
    if ep.startswith("["):  # [::1]:8443
        return ep[1:].split("]", 1)[0]
    if ep.count(":") == 1:
        return ep.split(":", 1)[0]
    return ep


def _host_from_path(path: str) -> str:
    return _host_from_host_port(posixpath.basename(path))


def _scheme_credentials(scheme: str) -> Credentials:
    if scheme in ("https", "unixs"):
        return Credentials.REQUIRE
    if scheme == "http":
        return Credentials.DROP
    return Credentials.OPTIONAL


def translate_endpoint(ep: str) -> Endpoint:
    """Translate an endpoint as the Armada server names it into a gRPC target.

    Supported forms: ``http(s)://host[:port]``, ``host:port`` (plain), ``unix(s)://path`` and
    ``unix(s):path``, and any other gRPC target (``dns:///host:port``, ``ipv4:...``). The ``s``
    variants (and ``https``) require TLS, ``http`` forbids it, the rest use TLS only when the
    client is configured with it.
    """
    if ep.startswith(("unix:", "unixs:")):
        scheme, _, rest = ep.partition(":")
        if rest.startswith("///"):  # absolute path
            path = rest[2:]
            return Endpoint(f"unix://{path}", _host_from_path(path), _scheme_credentials(scheme))
        path = rest[2:] if rest.startswith("//") else rest  # "//": legacy local path
        return Endpoint(f"unix:{path}", _host_from_path(path), _scheme_credentials(scheme))

    if "://" in ep:
        try:
            parts = urlsplit(ep)
            hostname = parts.hostname or ""
            port = parts.port
        except ValueError:
            return Endpoint(ep, _host_from_host_port(ep), Credentials.OPTIONAL)
        if parts.scheme in ("http", "https"):
            host = f"[{hostname}]" if ":" in hostname else hostname
            default_port = 80 if parts.scheme == "http" else 443
            return Endpoint(
                f"{host}:{port or default_port}", hostname, _scheme_credentials(parts.scheme)
            )
        return Endpoint(ep, hostname, _scheme_credentials(parts.scheme))

    return Endpoint(ep, _host_from_host_port(ep), Credentials.OPTIONAL)
