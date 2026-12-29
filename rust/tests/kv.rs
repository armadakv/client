//! KV behaviour beyond the shared fixtures: read revisions, iterate errors, retries, transaction misuse.

mod common;

use armadakv::proto::regatta::v1 as pb;
use armadakv::{Client, Cmp, DeleteOptions, Error, GetOptions, Op, PutOptions, RetryConfig};
use common::{Fake, Recorded, Reply};
use futures_util::StreamExt;
use tonic::{Code, Status};

async fn connect(fake: &Fake) -> (Client, common::Running) {
    let server = fake.serve().await;
    let client = Client::builder()
        .endpoint(server.http())
        .build()
        .await
        .unwrap();
    (client, server)
}

fn chunk(key: &str) -> pb::RangeResponse {
    pb::RangeResponse {
        kvs: vec![armadakv::proto::mvcc::v1::KeyValue {
            key: key.into(),
            ..Default::default()
        }],
        ..Default::default()
    }
}

#[tokio::test]
async fn reads_reject_a_read_revision() {
    let fake = Fake::new();
    let (client, _server) = connect(&fake).await;
    let t = client.table("t");
    let rev = || GetOptions::new().revision(5);

    assert!(matches!(
        t.get_with("k", rev()).await,
        Err(Error::ReadRevisionUnsupported)
    ));
    assert!(matches!(
        t.get_with("k", rev().prefix()).await,
        Err(Error::ReadRevisionUnsupported)
    ));
    assert!(matches!(
        t.iterate_with("k", rev()).await,
        Err(Error::ReadRevisionUnsupported)
    ));
    assert!(matches!(
        t.do_op(Op::get("k", rev())).await,
        Err(Error::ReadRevisionUnsupported)
    ));
    let then = t
        .txn()
        .then([Op::put("k", "v", PutOptions::new()), Op::get("k", rev())])
        .commit()
        .await;
    assert!(matches!(then, Err(Error::ReadRevisionUnsupported)));
    let or_else = t
        .txn()
        .when([Cmp::value("k").exists()])
        .or_else([Op::get("k", rev())])
        .commit()
        .await;
    assert!(matches!(or_else, Err(Error::ReadRevisionUnsupported)));
    assert!(
        fake.recorded().is_empty(),
        "no request may reach the server"
    );

    // Without a read revision the same reads go through.
    t.get("k").await.unwrap();
    t.txn()
        .then([Op::get("k", GetOptions::new())])
        .commit()
        .await
        .unwrap();
    assert_eq!(fake.recorded().len(), 2);
}

#[tokio::test]
async fn iterate_stops_after_a_stream_error() {
    let fake = Fake::with_replies(vec![Reply::Iterate(
        vec![chunk("a")],
        Some(Status::internal("stream broke")),
    )]);
    let (client, _server) = connect(&fake).await;
    let mut stream = client
        .table("t")
        .iterate_with("", GetOptions::new().from_key())
        .await
        .unwrap();

    let first = stream.next().await.unwrap().unwrap();
    assert_eq!(first.kvs[0].key, b"a");
    let err = stream.next().await.unwrap().unwrap_err();
    assert_eq!(err.code(), Some(Code::Internal));
    assert!(
        stream.next().await.is_none(),
        "the iteration ends after an error"
    );
    assert!(stream.next().await.is_none());

    let Recorded::IterateRange(req) = fake.single() else {
        panic!("expected IterateRange")
    };
    assert_eq!(
        (req.key, req.range_end),
        (vec![0], vec![0]),
        "empty key from_key reads everything"
    );
}

#[tokio::test]
async fn iterate_retries_before_the_first_chunk() {
    // Fails when opening, then fails on the first message, then serves.
    let fake = Fake::with_replies(vec![
        Reply::Err(Status::unavailable("down")),
        Reply::Iterate(vec![], Some(Status::unavailable("still down"))),
        Reply::Iterate(vec![chunk("a"), chunk("b")], None),
    ]);
    let (client, _server) = connect(&fake).await;
    let chunks: Vec<_> = client
        .table("t")
        .iterate("a")
        .await
        .unwrap()
        .collect()
        .await;
    assert_eq!(chunks.len(), 2);
    assert!(chunks.iter().all(Result::is_ok));
    assert_eq!(fake.recorded().len(), 3);
}

#[tokio::test]
async fn iterate_does_not_retry_after_the_first_chunk() {
    let fake = Fake::with_replies(vec![Reply::Iterate(
        vec![chunk("a")],
        Some(Status::unavailable("gone")),
    )]);
    let (client, _server) = connect(&fake).await;
    let items: Vec<_> = client
        .table("t")
        .iterate("a")
        .await
        .unwrap()
        .collect()
        .await;
    assert_eq!(items.len(), 2);
    assert_eq!(
        items[1].as_ref().unwrap_err().code(),
        Some(Code::Unavailable)
    );
    assert_eq!(fake.recorded().len(), 1);
}

fn fast_retry(max_attempts: u32) -> RetryConfig {
    RetryConfig {
        max_attempts,
        delay: std::time::Duration::from_millis(5),
        max_delay: std::time::Duration::from_millis(20),
        max_duration: None,
    }
}

async fn connect_with_retry(fake: &Fake, retry: RetryConfig) -> (Client, common::Running) {
    let server = fake.serve().await;
    let client = Client::builder()
        .endpoint(server.http())
        .retry(retry)
        .build()
        .await
        .unwrap();
    (client, server)
}

#[tokio::test]
async fn iterate_shares_one_retry_budget_across_open_and_first_chunk() {
    let fake = Fake::with_replies(vec![
        Reply::Err(Status::unavailable("down")),
        Reply::Iterate(vec![], Some(Status::unavailable("still down"))),
        Reply::Iterate(vec![chunk("a")], None),
    ]);
    let (client, _server) = connect_with_retry(&fake, fast_retry(1)).await;
    let items: Vec<_> = client
        .table("t")
        .iterate("a")
        .await
        .unwrap()
        .collect()
        .await;
    assert_eq!(items.len(), 1);
    assert_eq!(
        items[0].as_ref().unwrap_err().code(),
        Some(Code::Unavailable)
    );
    assert_eq!(
        fake.recorded().len(),
        2,
        "one retry in total, not one per step"
    );
}

#[tokio::test]
async fn iterate_keeps_retrying_when_reopening_fails() {
    let fake = Fake::with_replies(vec![
        Reply::Iterate(vec![], Some(Status::unavailable("broke"))),
        Reply::Err(Status::unavailable("down")),
        Reply::Err(Status::unavailable("down")),
        Reply::Iterate(vec![chunk("a")], None),
    ]);
    let (client, _server) = connect_with_retry(&fake, fast_retry(4)).await;
    let items: Vec<_> = client
        .table("t")
        .iterate("a")
        .await
        .unwrap()
        .collect()
        .await;
    assert_eq!(items.len(), 1);
    assert!(items[0].is_ok());
    assert_eq!(fake.recorded().len(), 4);
}

#[tokio::test]
async fn iterate_gives_up_when_reopening_exhausts_the_retries() {
    let fake = Fake::with_replies(vec![
        Reply::Iterate(vec![], Some(Status::unavailable("broke"))),
        Reply::Err(Status::unavailable("down")),
        Reply::Err(Status::unavailable("down")),
        Reply::Iterate(vec![chunk("a")], None),
    ]);
    let (client, _server) = connect_with_retry(&fake, fast_retry(2)).await;
    let items: Vec<_> = client
        .table("t")
        .iterate("a")
        .await
        .unwrap()
        .collect()
        .await;
    assert_eq!(items.len(), 1);
    assert_eq!(
        items[0].as_ref().unwrap_err().code(),
        Some(Code::Unavailable)
    );
    assert_eq!(fake.recorded().len(), 3);
}

#[tokio::test]
async fn reads_are_retried_on_unavailable() {
    let fake = Fake::with_replies(vec![
        Reply::Err(Status::unavailable("down")),
        Reply::Range(chunk("a")),
    ]);
    let (client, _server) = connect(&fake).await;
    let resp = client.table("t").get("a").await.unwrap();
    assert_eq!(resp.kvs[0].key, b"a");
    assert_eq!(fake.recorded().len(), 2);
}

#[tokio::test]
async fn writes_are_not_retried_after_the_request_reached_the_server() {
    let fake = Fake::with_replies(vec![
        Reply::Err(Status::unavailable("down")),
        Reply::Err(Status::unavailable("down")),
        Reply::Err(Status::unavailable("down")),
    ]);
    let (client, _server) = connect(&fake).await;
    let t = client.table("t");
    assert_eq!(
        t.put("k", "v").await.unwrap_err().code(),
        Some(Code::Unavailable)
    );
    assert_eq!(
        t.delete("k").await.unwrap_err().code(),
        Some(Code::Unavailable)
    );
    assert_eq!(
        t.txn().then([]).commit().await.unwrap_err().code(),
        Some(Code::Unavailable)
    );
    // One attempt per call: the request may have been applied, so repeating it could write twice.
    assert_eq!(fake.recorded().len(), 3);
}

#[tokio::test]
async fn a_server_message_that_mentions_a_connect_error_does_not_retry_a_write() {
    let fake = Fake::with_replies(vec![
        Reply::Err(Status::unavailable("tcp connect error: connection refused")),
        Reply::Err(Status::unavailable("dns error")),
    ]);
    let (client, _server) = connect_with_retry(&fake, fast_retry(4)).await;
    let t = client.table("t");
    assert!(t.put("k", "v").await.is_err());
    assert!(t.delete("k").await.is_err());
    assert_eq!(fake.recorded().len(), 2, "each write was sent once");
}

#[tokio::test]
async fn writes_are_retried_while_no_connection_can_be_made() {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    drop(listener);

    let client = Client::builder()
        .endpoint(format!("http://{addr}"))
        .retry(RetryConfig {
            max_attempts: 20,
            delay: std::time::Duration::from_millis(20),
            max_delay: std::time::Duration::from_millis(100),
            max_duration: None,
        })
        .build()
        .await
        .unwrap();

    // The server only comes up after the first attempts were refused.
    let fake = Fake::new();
    let starter = {
        let fake = fake.clone();
        tokio::spawn(async move {
            tokio::time::sleep(std::time::Duration::from_millis(300)).await;
            let listener = tokio::net::TcpListener::bind(addr).await.unwrap();
            fake.serve_listener(listener).await
        })
    };
    client.table("t").put("k", "v").await.unwrap();
    assert_eq!(fake.recorded().len(), 1, "the put reached the server once");
    drop(starter.await.unwrap());
}

#[tokio::test]
async fn no_retry_config_disables_retries() {
    let fake = Fake::with_replies(vec![
        Reply::Err(Status::unavailable("down")),
        Reply::Range(chunk("a")),
    ]);
    let server = fake.serve().await;
    let client = Client::builder()
        .endpoint(server.http())
        .retry(RetryConfig::NO_RETRY)
        .build()
        .await
        .unwrap();
    assert!(client.table("t").get("a").await.is_err());
    assert_eq!(fake.recorded().len(), 1);
}

#[tokio::test]
async fn delete_count_and_prefix_mapping() {
    let fake = Fake::new();
    let (client, _server) = connect(&fake).await;
    client
        .table("t")
        .delete_with("pref/", DeleteOptions::new().prefix().count())
        .await
        .unwrap();
    let Recorded::Delete(req) = fake.single() else {
        panic!("expected DeleteRange")
    };
    assert_eq!(
        (req.key, req.range_end),
        (b"pref/".to_vec(), b"pref0".to_vec())
    );
    assert!(req.count && !req.prev_kv);
}

#[tokio::test]
async fn txn_rejects_repeated_builder_calls() {
    let fake = Fake::new();
    let (client, _server) = connect(&fake).await;
    let t = client.table("t");
    let twice = t
        .txn()
        .when([Cmp::value("k").exists()])
        .when([Cmp::value("j").exists()])
        .commit()
        .await;
    assert!(matches!(twice, Err(Error::InvalidArgument(_))));
    let twice = t.txn().then([]).then([]).commit().await;
    assert!(matches!(twice, Err(Error::InvalidArgument(_))));
    let twice = t.txn().or_else([]).or_else([]).commit().await;
    assert!(matches!(twice, Err(Error::InvalidArgument(_))));
    assert!(fake.recorded().is_empty());
}

#[tokio::test]
async fn do_op_runs_single_operations() {
    let fake = Fake::new();
    let (client, _server) = connect(&fake).await;
    let t = client.table("t");
    assert!(
        t.do_op(Op::put("k", "v", PutOptions::new()))
            .await
            .unwrap()
            .as_put()
            .is_some()
    );
    assert!(
        t.do_op(Op::get("k", GetOptions::new()))
            .await
            .unwrap()
            .as_get()
            .is_some()
    );
    assert!(
        t.do_op(Op::delete("k", DeleteOptions::new()))
            .await
            .unwrap()
            .as_delete()
            .is_some()
    );
}
