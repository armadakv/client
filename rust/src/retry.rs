//! Retry of unary calls.

use std::error::Error as _;
use std::future::Future;
use std::time::{Duration, Instant};

use tonic::{Code, Status};

use crate::config::RetryConfig;

const CONNECT_ERRORS: [&str; 4] = [
    "error trying to connect",
    "tcp connect error",
    "dns error",
    "no connection available",
];

/// Whether the failure happened while connecting, so the request never reached a server.
///
/// Only the local error chain counts: the message of a status a server returned is not evidence.
pub(crate) fn is_connect_failure(status: &Status) -> bool {
    if status.code() != Code::Unavailable {
        return false;
    }
    let mut source = status.source();
    while let Some(e) = source {
        if let Some(io) = e.downcast_ref::<std::io::Error>()
            && io.kind() == std::io::ErrorKind::ConnectionRefused
        {
            return true;
        }
        let msg = e.to_string().to_lowercase();
        if CONNECT_ERRORS.iter().any(|needle| msg.contains(needle)) {
            return true;
        }
        source = e.source();
    }
    false
}

fn safe_to_retry(status: &Status, repeatable: bool) -> bool {
    if repeatable {
        status.code() == Code::Unavailable
    } else {
        is_connect_failure(status)
    }
}

fn jitter(d: Duration) -> Duration {
    d.mul_f64(1.0 + 0.1 * (fastrand::f64() * 2.0 - 1.0))
}

/// Exponential backoff state of one call.
pub(crate) struct Backoff {
    cfg: RetryConfig,
    start: Instant,
    delay: Duration,
    attempt: u32,
}

impl Backoff {
    pub(crate) fn new(cfg: &RetryConfig) -> Self {
        Backoff {
            cfg: cfg.clone(),
            start: Instant::now(),
            delay: cfg.delay,
            attempt: 0,
        }
    }

    /// How long to wait before retrying after `status`, or `None` if the call must not be retried.
    pub(crate) fn next(&mut self, status: &Status, repeatable: bool) -> Option<Duration> {
        if self.attempt >= self.cfg.max_attempts || !safe_to_retry(status, repeatable) {
            return None;
        }
        let wait = jitter(self.delay);
        if let Some(budget) = self.cfg.max_duration
            && self.start.elapsed() + wait > budget
        {
            return None;
        }
        tracing::debug!(attempt = self.attempt, error = %status, "retrying call");
        self.delay = (self.delay * 2).min(self.cfg.max_delay);
        self.attempt += 1;
        Some(wait)
    }
}

/// Runs `call`, retrying it per `cfg`. `repeatable` calls are safe to repeat after any `UNAVAILABLE`.
pub(crate) async fn retry<T, F, Fut>(
    cfg: &RetryConfig,
    repeatable: bool,
    call: F,
) -> Result<T, Status>
where
    F: FnMut() -> Fut,
    Fut: Future<Output = Result<T, Status>>,
{
    retry_with(&mut Backoff::new(cfg), repeatable, call).await
}

/// Like [`retry`], drawing on a backoff that other steps of the same call share.
pub(crate) async fn retry_with<T, F, Fut>(
    backoff: &mut Backoff,
    repeatable: bool,
    mut call: F,
) -> Result<T, Status>
where
    F: FnMut() -> Fut,
    Fut: Future<Output = Result<T, Status>>,
{
    loop {
        match call().await {
            Ok(v) => return Ok(v),
            Err(status) => match backoff.next(&status, repeatable) {
                Some(wait) => tokio::time::sleep(wait).await,
                None => return Err(status),
            },
        }
    }
}

#[cfg(test)]
mod tests {
    use std::io::{Error as IoError, ErrorKind};
    use std::sync::Arc;

    use super::*;

    fn unavailable_with(source: impl std::error::Error + Send + Sync + 'static) -> Status {
        let mut status = Status::unavailable("transport error");
        status.set_source(Arc::new(source));
        status
    }

    #[test]
    fn a_refused_connection_is_a_connect_failure() {
        let status = unavailable_with(IoError::from(ErrorKind::ConnectionRefused));
        assert!(is_connect_failure(&status));
    }

    #[test]
    fn a_reset_connection_is_not_a_connect_failure() {
        let status = unavailable_with(IoError::from(ErrorKind::ConnectionReset));
        assert!(!is_connect_failure(&status));
    }

    #[test]
    fn a_server_message_is_not_evidence_of_a_connect_failure() {
        for msg in ["connection refused", "tcp connect error", "dns error"] {
            assert!(!is_connect_failure(&Status::unavailable(msg)), "{msg}");
        }
    }

    #[test]
    fn a_wait_never_exceeds_the_duration_budget() {
        let cfg = RetryConfig {
            max_attempts: 10,
            delay: Duration::from_millis(50),
            max_delay: Duration::from_millis(50),
            max_duration: Some(Duration::from_millis(51)),
        };
        let status = Status::unavailable("down");
        for _ in 0..200 {
            if let Some(wait) = Backoff::new(&cfg).next(&status, true) {
                assert!(wait <= Duration::from_millis(51), "{wait:?}");
            }
        }
    }

    #[test]
    fn other_codes_are_never_connect_failures() {
        let mut status = Status::internal("x");
        status.set_source(Arc::new(IoError::from(ErrorKind::ConnectionRefused)));
        assert!(!is_connect_failure(&status));
    }
}
