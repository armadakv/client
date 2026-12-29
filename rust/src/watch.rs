//! Watch with transparent resume.

use std::pin::Pin;
use std::time::Duration;

use futures_core::Stream;
use tokio_stream::wrappers::ReceiverStream;
use tonic::Code;

use crate::client::Client;
use crate::error::Error;
use crate::error::Result;
use crate::proto::regatta::v1 as pb;
use crate::types::{Event, WatchResponse};

/// A stream of watch responses, see [`Table::watch_with`](crate::Table::watch_with).
pub type WatchStream = Pin<Box<dyn Stream<Item = Result<WatchResponse>> + Send>>;

const BACKOFF_MIN: Duration = Duration::from_millis(50);
const BACKOFF_MAX: Duration = Duration::from_secs(5);

fn backoff(attempt: u32) -> Duration {
    let d = (BACKOFF_MIN * (1u32 << attempt.min(7))).min(BACKOFF_MAX);
    d.mul_f64(1.0 + 0.1 * (fastrand::f64() * 2.0 - 1.0))
}

fn revision_after(resp: &pb::WatchResponse) -> i64 {
    resp.header.as_ref().map_or(0, |h| h.revision) as i64 + 1
}

fn canceled_error(resp: &pb::WatchResponse) -> Error {
    if resp.compact_revision > 0 {
        Error::Compacted {
            compact_revision: resp.compact_revision,
            reason: resp.cancel_reason.clone(),
        }
    } else {
        Error::WatchCanceled {
            reason: resp.cancel_reason.clone(),
        }
    }
}

/// Runs one watch: every stream advances `req.start_revision` past each complete revision delivered, so a
/// resume on a new stream neither repeats nor skips events.
pub(crate) fn watch_stream(client: Client, mut req: pb::WatchCreateRequest) -> WatchStream {
    Box::pin(async_stream::stream! {
        let mut attempt: u32 = 0;
        loop {
            let mut progressed = false;
            // The request half stays open while the response half is read; dropping it ends the stream.
            let (tx, rx) = tokio::sync::mpsc::channel::<pb::WatchRequest>(1);
            let create = pb::WatchRequest {
                request_union: Some(pb::watch_request::RequestUnion::CreateRequest(req.clone())),
            };
            let _ = tx.send(create).await;

            let failure: Option<tonic::Status> = match client.inner.watch().watch(ReceiverStream::new(rx)).await {
                Err(status) => Some(status),
                Ok(resp) => {
                    let mut stream = resp.into_inner();
                    let mut pending: Vec<crate::proto::mvcc::v1::Event> = Vec::new();
                    loop {
                        match stream.message().await {
                            Err(status) => break Some(status),
                            // The server ended the stream without an error: resume.
                            Ok(None) => break None,
                            Ok(Some(r)) => {
                                if r.canceled {
                                    yield Err(canceled_error(&r));
                                    return;
                                }
                                if r.created {
                                    if req.start_revision == 0 {
                                        req.start_revision = revision_after(&r);
                                        progressed = true;
                                    }
                                    continue;
                                }
                                if r.fragment {
                                    pending.extend(r.events);
                                    continue;
                                }
                                let mut events = std::mem::take(&mut pending);
                                events.extend(r.events.iter().cloned());
                                match events.last() {
                                    None => req.start_revision = req.start_revision.max(revision_after(&r)),
                                    Some(last) => {
                                        req.start_revision = last.kv.as_ref().map_or(0, |kv| kv.mod_revision) + 1;
                                    }
                                }
                                progressed = true;
                                yield Ok(WatchResponse {
                                    header: r.header.into(),
                                    events: events.into_iter().map(Event::from).collect(),
                                });
                            }
                        }
                    }
                }
            };

            if let Some(status) = failure
                && status.code() != Code::Unavailable
            {
                yield Err(Error::Status(status));
                return;
            }
            if progressed {
                attempt = 0;
            }
            tracing::debug!(start_revision = req.start_revision, "watch stream failed, resuming");
            tokio::time::sleep(backoff(attempt)).await;
            attempt += 1;
        }
    })
}
