//! Watch behaviour beyond the shared fixtures.

mod common;

use std::time::Duration;

use armadakv::proto::mvcc::v1 as mvcc;
use armadakv::proto::regatta::v1 as pb;
use armadakv::{Client, Error, WatchOptions};
use common::{Fake, WatchScript};
use futures_util::StreamExt;
use tonic::{Code, Status};

fn created(rev: u64) -> pb::WatchResponse {
    pb::WatchResponse {
        created: true,
        header: Some(pb::ResponseHeader {
            revision: rev,
            ..Default::default()
        }),
        ..Default::default()
    }
}

fn put_at(rev: i64, key: &str, value: &str) -> pb::WatchResponse {
    pb::WatchResponse {
        header: Some(pb::ResponseHeader {
            revision: rev as u64,
            ..Default::default()
        }),
        events: vec![mvcc::Event {
            r#type: mvcc::event::EventType::Put as i32,
            kv: Some(mvcc::KeyValue {
                key: key.into(),
                value: value.into(),
                create_revision: rev,
                mod_revision: rev,
            }),
            prev_kv: None,
        }],
        ..Default::default()
    }
}

async fn connect(fake: &Fake) -> (Client, common::Running) {
    let server = fake.serve().await;
    let client = Client::builder()
        .endpoint(server.http())
        .build()
        .await
        .unwrap();
    (client, server)
}

#[tokio::test]
async fn non_transient_errors_end_the_watch() {
    let fake = Fake::with_watch(vec![WatchScript {
        responses: vec![created(1)],
        error: Some(Status::permission_denied("nope")),
        end: false,
    }]);
    let (client, _server) = connect(&fake).await;
    let mut stream = client.table("t").watch("k");
    let err = stream.next().await.unwrap().unwrap_err();
    assert_eq!(err.code(), Some(Code::PermissionDenied), "got {err}");
    assert!(
        stream.next().await.is_none(),
        "the watch ends after its error"
    );
    assert_eq!(
        fake.watch_creates().len(),
        1,
        "no resume after a non-transient error"
    );
}

#[tokio::test]
async fn a_clean_end_of_stream_resumes() {
    let fake = Fake::with_watch(vec![
        WatchScript {
            responses: vec![created(5), put_at(6, "k", "1")],
            end: true,
            ..Default::default()
        },
        WatchScript {
            responses: vec![created(7), put_at(8, "k", "2")],
            ..Default::default()
        },
    ]);
    let (client, _server) = connect(&fake).await;
    let mut stream = client.table("t").watch("k");
    let first = stream.next().await.unwrap().unwrap();
    let second = stream.next().await.unwrap().unwrap();
    assert_eq!(first.events[0].kv.value, b"1");
    assert_eq!(second.events[0].kv.value, b"2");
    assert!(first.events[0].is_create());
    let creates = fake.watch_creates();
    assert_eq!(creates.len(), 2);
    assert_eq!(creates[0].start_revision, 0);
    assert_eq!(
        creates[1].start_revision, 7,
        "resumes after the last complete revision"
    );
}

#[tokio::test]
async fn dropping_the_stream_closes_the_watch() {
    let fake = Fake::with_watch(vec![WatchScript {
        responses: vec![created(1), put_at(2, "k", "v")],
        ..Default::default()
    }]);
    let (client, _server) = connect(&fake).await;
    let mut stream = client.table("t").watch("k");
    assert!(stream.next().await.unwrap().is_ok());
    assert_eq!(fake.watch_closed(), 0);
    drop(stream);

    let deadline = tokio::time::Instant::now() + Duration::from_secs(5);
    while fake.watch_closed() == 0 {
        assert!(
            tokio::time::Instant::now() < deadline,
            "the server never saw the stream close"
        );
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
}

#[tokio::test]
async fn the_stream_is_lazy() {
    let fake = Fake::with_watch(vec![]);
    let (client, _server) = connect(&fake).await;
    let _stream = client.table("t").watch("k");
    tokio::time::sleep(Duration::from_millis(100)).await;
    assert!(
        fake.watch_creates().is_empty(),
        "nothing is sent before the first poll"
    );
}

#[tokio::test]
async fn a_negative_start_revision_is_rejected() {
    let fake = Fake::with_watch(vec![]);
    let (client, _server) = connect(&fake).await;
    let mut stream = client
        .table("t")
        .watch_with("k", WatchOptions::new().start_revision(-1));
    let err = stream.next().await.unwrap().unwrap_err();
    assert!(matches!(err, Error::InvalidArgument(_)), "got {err}");
    assert!(stream.next().await.is_none());
}
