//! Error type returned by every fallible SDK call.

use std::time::Duration;

/// Result alias used throughout the SDK.
pub type Result<T, E = Error> = std::result::Result<T, E>;

/// An error returned by the Armada client.
#[derive(Debug, thiserror::Error)]
#[non_exhaustive]
pub enum Error {
    /// The client was configured without endpoints.
    #[error("armadakv: no available endpoints")]
    NoEndpoints,

    /// The cluster runs a version older than the client supports (see
    /// [`ClientBuilder::reject_old_cluster`](crate::ClientBuilder::reject_old_cluster)).
    #[error("armadakv: old cluster version")]
    OldCluster,

    /// A token is configured but the connection would not use TLS.
    #[error(
        "armadakv: refusing to send the token over an insecure connection; use an https:// endpoint or configure TLS"
    )]
    TokenRequiresTls,

    /// A read (`get`, `iterate` or a transaction `get`) set a read revision. The server only reads the latest
    /// revision, so the revision is only valid as the start revision of a watch.
    #[error("armadakv: a read revision is only supported by Watch")]
    ReadRevisionUnsupported,

    /// A call or option combination the SDK refuses to send.
    #[error("armadakv: invalid argument: {0}")]
    InvalidArgument(String),

    /// The client configuration is invalid, for example an unreadable certificate file.
    #[error("armadakv: invalid config: {0}")]
    Config(String),

    /// A watch asked for revisions that are no longer available.
    #[error(
        "armadakv: required revision has been compacted: first available revision {compact_revision}: {reason}"
    )]
    Compacted {
        /// The first available revision.
        compact_revision: i64,
        /// The reason given by the server.
        reason: String,
    },

    /// The server canceled or refused a watch.
    #[error("armadakv: watch canceled: {reason}")]
    WatchCanceled {
        /// The reason given by the server.
        reason: String,
    },

    /// The connection did not become ready in time (see
    /// [`ClientBuilder::initial_connection_timeout`](crate::ClientBuilder::initial_connection_timeout)).
    #[error("armadakv: connection did not become ready within {timeout:?}: {cause}")]
    ConnectTimeout {
        /// The configured timeout.
        timeout: Duration,
        /// The last connection error.
        cause: String,
    },

    /// The call failed with a gRPC status.
    #[error("armadakv: {0}")]
    Status(#[from] tonic::Status),

    /// The transport failed while connecting.
    #[error("armadakv: transport error: {0}")]
    Transport(#[from] tonic::transport::Error),
}

impl Error {
    /// The gRPC code of the failure, if it is a gRPC status error.
    pub fn code(&self) -> Option<tonic::Code> {
        match self {
            Error::Status(s) => Some(s.code()),
            _ => None,
        }
    }

    /// Whether this is a watch compaction error ([`Error::Compacted`]).
    pub fn is_compacted(&self) -> bool {
        matches!(self, Error::Compacted { .. })
    }

    /// Whether this is a watch cancellation error ([`Error::WatchCanceled`]).
    pub fn is_watch_canceled(&self) -> bool {
        matches!(self, Error::WatchCanceled { .. })
    }
}
