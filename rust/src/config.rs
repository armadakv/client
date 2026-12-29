//! Client configuration: retry policy and TLS settings.

use std::path::PathBuf;
use std::time::Duration;

use crate::error::{Error, Result};

/// How failed calls are retried.
///
/// Reads (`get`, `iterate`, member list, list tables) are retried on `UNAVAILABLE`. Writes (`put`, `delete`,
/// transactions, create and delete table) are only retried when the connection could not be established, so
/// the request never reached a server and the write-at-most-once guarantee holds. Retries back off
/// exponentially from `delay` up to `max_delay`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RetryConfig {
    /// Retries after the first attempt; 0 disables retrying.
    pub max_attempts: u32,
    /// Delay before the first retry; must be positive.
    pub delay: Duration,
    /// Upper bound of the backoff; must be greater than `delay`.
    pub max_delay: Duration,
    /// Optional budget for all retries together; when set it must be greater than `delay`.
    pub max_duration: Option<Duration>,
}

impl RetryConfig {
    /// Four retries, backing off from 50 ms to 1 s.
    pub const DEFAULT: RetryConfig = RetryConfig {
        max_attempts: 4,
        delay: Duration::from_millis(50),
        max_delay: Duration::from_secs(1),
        max_duration: None,
    };

    /// No retries.
    pub const NO_RETRY: RetryConfig = RetryConfig {
        max_attempts: 0,
        delay: Duration::from_millis(1),
        max_delay: Duration::from_millis(10),
        max_duration: None,
    };

    pub(crate) fn validate(&self) -> Result<()> {
        if self.delay.is_zero() {
            return Err(Error::InvalidArgument(format!(
                "delay must be greater than 0, got {:?}",
                self.delay
            )));
        }
        if self.max_delay <= self.delay {
            return Err(Error::InvalidArgument(format!(
                "max_delay must be greater than delay, got max_delay {:?} and delay {:?}",
                self.max_delay, self.delay
            )));
        }
        if let Some(d) = self.max_duration
            && d <= self.delay
        {
            return Err(Error::InvalidArgument(format!(
                "max_duration must be greater than delay, got max_duration {d:?} and delay {:?}",
                self.delay
            )));
        }
        Ok(())
    }
}

impl Default for RetryConfig {
    fn default() -> Self {
        Self::DEFAULT
    }
}

#[derive(Clone, Debug)]
pub(crate) enum PemSource {
    Bytes(Vec<u8>),
    File(PathBuf),
}

impl PemSource {
    pub(crate) fn read(&self) -> Result<Vec<u8>> {
        match self {
            PemSource::Bytes(b) => Ok(b.clone()),
            PemSource::File(p) => {
                std::fs::read(p).map_err(|e| Error::Config(format!("read {}: {e}", p.display())))
            }
        }
    }
}

/// TLS settings for `https://` endpoints. Without a [`TlsConfig`] the platform's trusted roots verify the
/// server.
///
/// Files are read when the client is built, which fails with [`Error::Config`] if one cannot be read or parsed.
#[derive(Clone, Default)]
pub struct TlsConfig {
    pub(crate) ca: Vec<PemSource>,
    pub(crate) identity: Option<(PemSource, PemSource)>,
    pub(crate) server_name: Option<String>,
    pub(crate) insecure_skip_verify: bool,
}

impl std::fmt::Debug for TlsConfig {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("TlsConfig")
            .field("server_name", &self.server_name)
            .field("insecure_skip_verify", &self.insecure_skip_verify)
            .finish_non_exhaustive()
    }
}

impl TlsConfig {
    /// A configuration that trusts the platform roots.
    pub fn new() -> Self {
        Self::default()
    }

    /// Trusts the PEM encoded CA certificate(s) instead of the platform roots.
    pub fn ca_certificate_pem(mut self, pem: impl Into<Vec<u8>>) -> Self {
        self.ca.push(PemSource::Bytes(pem.into()));
        self
    }

    /// Trusts the CA certificate(s) in a PEM file instead of the platform roots.
    pub fn ca_certificate_file(mut self, path: impl Into<PathBuf>) -> Self {
        self.ca.push(PemSource::File(path.into()));
        self
    }

    /// Presents a client certificate (mutual TLS) from PEM encoded bytes.
    pub fn identity_pem(mut self, cert: impl Into<Vec<u8>>, key: impl Into<Vec<u8>>) -> Self {
        self.identity = Some((PemSource::Bytes(cert.into()), PemSource::Bytes(key.into())));
        self
    }

    /// Presents a client certificate (mutual TLS) from PEM files.
    pub fn identity_files(mut self, cert: impl Into<PathBuf>, key: impl Into<PathBuf>) -> Self {
        self.identity = Some((PemSource::File(cert.into()), PemSource::File(key.into())));
        self
    }

    /// Verifies the server certificate against this name instead of the endpoint host.
    pub fn server_name(mut self, name: impl Into<String>) -> Self {
        self.server_name = Some(name.into());
        self
    }

    /// Skips verification of the server certificate. **Insecure**: only for tests and self-signed
    /// development servers.
    pub fn insecure_skip_verify(mut self) -> Self {
        self.insecure_skip_verify = true;
        self
    }
}
