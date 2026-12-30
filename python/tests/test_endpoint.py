from __future__ import annotations

import pytest

from armadakv._endpoint import Credentials, translate_endpoint


@pytest.mark.parametrize(
    ("endpoint", "target", "server_name", "credentials"),
    [
        ("http://127.0.0.1:8443", "127.0.0.1:8443", "127.0.0.1", Credentials.DROP),
        (
            "https://armada.example.com:8443",
            "armada.example.com:8443",
            "armada.example.com",
            Credentials.REQUIRE,
        ),
        (
            "https://armada.example.com",
            "armada.example.com:443",
            "armada.example.com",
            Credentials.REQUIRE,
        ),
        (
            "http://armada.example.com",
            "armada.example.com:80",
            "armada.example.com",
            Credentials.DROP,
        ),
        ("https://[::1]:8443", "[::1]:8443", "::1", Credentials.REQUIRE),
        ("10.0.0.44:437", "10.0.0.44:437", "10.0.0.44", Credentials.OPTIONAL),
        ("armada:8443", "armada:8443", "armada", Credentials.OPTIONAL),
        ("dns:///armada:8443", "dns:///armada:8443", "", Credentials.OPTIONAL),
        (
            "unix:///var/run/armada.sock",
            "unix:///var/run/armada.sock",
            "armada.sock",
            Credentials.OPTIONAL,
        ),
        (
            "unixs:///var/run/armada.sock",
            "unix:///var/run/armada.sock",
            "armada.sock",
            Credentials.REQUIRE,
        ),
        ("unix://local.sock", "unix:local.sock", "local.sock", Credentials.OPTIONAL),
        ("unixs:local.sock", "unix:local.sock", "local.sock", Credentials.REQUIRE),
    ],
)
def test_translate_endpoint(
    endpoint: str, target: str, server_name: str, credentials: Credentials
) -> None:
    got = translate_endpoint(endpoint)
    assert (got.target, got.server_name, got.credentials) == (target, server_name, credentials)
