//! Retry of unary calls.

use std::error::Error as _;
use std::future::Future;
use std::time::{Duration, Instant};

use tonic::{Code, Status};

use crate::config::RetryConfig;

/// Whether the failure happened while connecting, so the request never reached a server.
pub(crate) fn is_connect_failure(status: &Status) -> bool {
    if status.code() != Code::Unavailable {
        return false;
    }
    let mut msg = status.message().to_string();
    let mut source = status.source();
    while let Some(e) = source {
        msg.push(' ');
        msg.push_str(&e.to_string());
        source = e.source();
    }
    let msg = msg.to_lowercase();
    [
        "error trying to connect",
        "tcp connect error",
        "connection refused",
        "dns error",
        "no connection available",
    ]
    .iter()
    .any(|needle| msg.contains(needle))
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
pub(crate) struct Backoff<'a> {
    cfg: &'a RetryConfig,
    start: Instant,
    delay: Duration,
    attempt: u32,
}

impl<'a> Backoff<'a> {
    pub(crate) fn new(cfg: &'a RetryConfig) -> Self {
        Backoff {
            cfg,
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
        if let Some(budget) = self.cfg.max_duration
            && self.start.elapsed() + self.delay > budget
        {
            return None;
        }
        tracing::debug!(attempt = self.attempt, error = %status, "retrying call");
        let wait = jitter(self.delay);
        self.delay = (self.delay * 2).min(self.cfg.max_delay);
        self.attempt += 1;
        Some(wait)
    }
}

/// Runs `call`, retrying it per `cfg`. `repeatable` calls are safe to repeat after any `UNAVAILABLE`.
pub(crate) async fn retry<T, F, Fut>(
    cfg: &RetryConfig,
    repeatable: bool,
    mut call: F,
) -> Result<T, Status>
where
    F: FnMut() -> Fut,
    Fut: Future<Output = Result<T, Status>>,
{
    let mut backoff = Backoff::new(cfg);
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
