"""Exceptions raised by the Armada client.

Failed RPCs surface as :class:`grpc.aio.AioRpcError` unchanged (check ``err.code()``); the
exceptions below cover what the SDK itself detects.
"""

from __future__ import annotations

__all__ = [
    "ArmadaError",
    "CompactedError",
    "NoAvailableEndpointsError",
    "OldClusterError",
    "ReadRevisionUnsupportedError",
    "TokenRequiresTLSError",
    "WatchCanceledError",
    "WatchError",
]


class ArmadaError(Exception):
    """Base class of the errors raised by the SDK itself."""


class NoAvailableEndpointsError(ArmadaError, ValueError):
    """No endpoint was configured."""

    def __init__(self) -> None:
        super().__init__("armadakv: no available endpoints")


class TokenRequiresTLSError(ArmadaError, ValueError):
    """A token is configured but the connection would not use TLS.

    The token is only ever sent over TLS: use an ``https://`` endpoint, or give the client a
    :class:`~armadakv.TLSConfig`.
    """

    def __init__(self, endpoint: str | None = None) -> None:
        where = f" to {endpoint}" if endpoint else ""
        super().__init__(
            f"armadakv: refusing to send the token over an insecure connection{where}; "
            "use an https:// endpoint or configure TLS"
        )


class ReadRevisionUnsupportedError(ArmadaError, ValueError):
    """A read asked for a revision: the server only reads the latest revision.

    Only watches take a start revision.
    """

    def __init__(self) -> None:
        super().__init__("armadakv: a read revision is only supported by watch")


class OldClusterError(ArmadaError):
    """The cluster runs a version older than the client supports."""

    def __init__(self) -> None:
        super().__init__("armadakv: old cluster version")


class WatchError(ArmadaError):
    """A watch ended because the server canceled it."""


class WatchCanceledError(WatchError):
    """The server canceled or refused the watch.

    Attributes:
        reason: the server's ``cancel_reason``.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(f"armadakv: watch canceled: {reason}")
        self.reason = reason


class CompactedError(WatchError):
    """The watch asked for revisions that are no longer available.

    Attributes:
        compact_revision: the first available revision.
        reason: the server's ``cancel_reason``.
    """

    def __init__(self, compact_revision: int, reason: str) -> None:
        super().__init__(
            f"armadakv: required revision has been compacted: "
            f"first available revision {compact_revision}: {reason}"
        )
        self.compact_revision = compact_revision
        self.reason = reason
