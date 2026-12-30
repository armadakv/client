"""Client configuration types."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

__all__ = ["RetryConfig", "TLSConfig"]


@dataclass(frozen=True, slots=True)
class TLSConfig:
    """TLS settings of a client.

    With no fields set the system trust store verifies the server. All fields are PEM bytes;
    use :meth:`from_files` to read them from files.

    Attributes:
        root_certificates: CA certificate(s) to trust instead of the system trust store.
        certificate_chain: the client certificate, for servers requiring mutual TLS.
        private_key: the key of ``certificate_chain``.
        server_name: overrides the name the server certificate is verified against.
        insecure_skip_verify: accept the server's certificate without verifying it, for
            development servers with a self-signed certificate. The connection is open to
            man-in-the-middle attacks. ``root_certificates`` and ``server_name`` are ignored.
            The client fetches the certificate when it first connects to an endpoint and
            trusts only that one; restart the client after the server's certificate changes.
    """

    root_certificates: bytes | None = None
    certificate_chain: bytes | None = None
    private_key: bytes | None = None
    server_name: str | None = None
    insecure_skip_verify: bool = False

    def __post_init__(self) -> None:
        if (self.certificate_chain is None) != (self.private_key is None):
            raise ValueError(
                "certificate_chain and private_key must both be present or both absent"
            )

    @classmethod
    def from_files(
        cls,
        ca_file: str | Path | None = None,
        cert_file: str | Path | None = None,
        key_file: str | Path | None = None,
        server_name: str | None = None,
        insecure_skip_verify: bool = False,
    ) -> TLSConfig:
        """Read the PEM files; raises :class:`OSError` when one cannot be read."""

        def read(path: str | Path | None) -> bytes | None:
            return None if path is None else Path(path).read_bytes()

        return cls(
            read(ca_file), read(cert_file), read(key_file), server_name, insecure_skip_verify
        )


@dataclass(frozen=True, slots=True)
class RetryConfig:
    """How reads are retried on ``UNAVAILABLE``.

    Reads (get, iterate until the first chunk, member list, list tables) are retried on another
    endpoint after an exponentially growing delay. Writes (put, delete, transactions, table
    creation and deletion) are never retried by the SDK, since a failed attempt may have been
    applied; only a request that never left the client is retried by gRPC itself.

    Attributes:
        max_attempts: retries after the first attempt; 0 disables retrying.
        delay: seconds before the first retry; later ones double up to ``max_delay``.
        max_delay: upper bound of a retry delay in seconds.
        max_duration: give up retrying after this many seconds, if set.
    """

    max_attempts: int = 4
    delay: float = 0.05
    max_delay: float = 1.0
    max_duration: float | None = None

    #: The default configuration (4 retries, 50 ms to 1 s).
    DEFAULT: ClassVar[RetryConfig]
    #: Never retry.
    NO_RETRY: ClassVar[RetryConfig]

    def __post_init__(self) -> None:
        if self.max_attempts < 0:
            raise ValueError(
                f"max_attempts must be greater than or equal to 0, got {self.max_attempts}"
            )
        if self.delay <= 0:
            raise ValueError(f"delay must be greater than 0, got {self.delay}")
        if self.max_delay <= self.delay:
            raise ValueError(
                f"max_delay must be greater than delay, got max_delay {self.max_delay} "
                f"and delay {self.delay}"
            )
        if self.max_duration is not None and self.max_duration <= self.delay:
            raise ValueError(
                f"max_duration must be greater than delay, got max_duration {self.max_duration} "
                f"and delay {self.delay}"
            )


RetryConfig.DEFAULT = RetryConfig()
RetryConfig.NO_RETRY = RetryConfig(max_attempts=0, delay=0.001, max_delay=0.01)
