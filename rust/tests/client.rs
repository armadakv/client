//! Client construction, configuration and endpoint management.

mod common;

use std::time::{Duration, Instant};

use armadakv::proto::regatta::v1 as pb;
use armadakv::{Client, Error, RetryConfig, TlsConfig};
use common::Fake;

#[tokio::test]
async fn build_requires_an_endpoint() {
    let err = Client::builder().build().await.unwrap_err();
    assert!(matches!(err, Error::NoEndpoints), "got {err}");
}

#[tokio::test]
async fn build_rejects_invalid_endpoints() {
    for ep in ["", "ftp://host:1", "unix:///tmp/sock"] {
        let err = Client::builder().endpoint(ep).build().await.unwrap_err();
        assert!(
            matches!(err, Error::InvalidArgument(_)),
            "{ep:?}: got {err}"
        );
    }
}

#[tokio::test]
async fn build_validates_the_retry_config() {
    let base = RetryConfig::DEFAULT;
    let bad = [
        RetryConfig {
            delay: Duration::ZERO,
            ..base.clone()
        },
        RetryConfig {
            max_delay: base.delay,
            ..base.clone()
        },
        RetryConfig {
            max_duration: Some(base.delay),
            ..base.clone()
        },
    ];
    for cfg in bad {
        let err = Client::builder()
            .endpoint("http://127.0.0.1:1")
            .retry(cfg.clone())
            .build()
            .await
            .unwrap_err();
        assert!(
            matches!(err, Error::InvalidArgument(_)),
            "{cfg:?}: got {err}"
        );
    }
    for cfg in [RetryConfig::DEFAULT, RetryConfig::NO_RETRY] {
        Client::builder()
            .endpoint("http://127.0.0.1:1")
            .retry(cfg)
            .build()
            .await
            .unwrap();
    }
}

#[tokio::test]
async fn build_validates_message_size_limits() {
    let err = Client::builder()
        .endpoint("http://127.0.0.1:1")
        .max_call_send_msg_size(2048)
        .max_call_recv_msg_size(1024)
        .build()
        .await
        .unwrap_err();
    assert!(matches!(err, Error::InvalidArgument(_)), "got {err}");
    Client::builder()
        .endpoint("http://127.0.0.1:1")
        .max_call_send_msg_size(1024)
        .max_call_recv_msg_size(2048)
        .build()
        .await
        .unwrap();
}

#[tokio::test]
async fn build_returns_tls_config_errors() {
    let missing = TlsConfig::new().ca_certificate_file("/nonexistent/ca.pem");
    let err = Client::builder()
        .endpoint("https://127.0.0.1:1")
        .tls(missing)
        .build()
        .await
        .unwrap_err();
    assert!(matches!(err, Error::Config(_)), "got {err}");

    let not_pem = TlsConfig::new().ca_certificate_pem("not a certificate");
    let err = Client::builder()
        .endpoint("https://127.0.0.1:1")
        .tls(not_pem)
        .build()
        .await
        .unwrap_err();
    assert!(matches!(err, Error::Config(_)), "got {err}");

    let dir = std::env::temp_dir().join(format!("armadakv-tls-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let junk = dir.join("junk.pem");
    std::fs::write(&junk, "garbage").unwrap();
    let err = Client::builder()
        .endpoint("https://127.0.0.1:1")
        .tls(TlsConfig::new().ca_certificate_file(&junk))
        .build()
        .await
        .unwrap_err();
    assert!(matches!(err, Error::Config(_)), "got {err}");
    let _ = std::fs::remove_dir_all(dir);
}

#[tokio::test]
async fn initial_connection_timeout_fails_on_a_closed_port() {
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    drop(listener);

    let start = Instant::now();
    let err = Client::builder()
        .endpoint(format!("http://127.0.0.1:{port}"))
        .initial_connection_timeout(Duration::from_millis(400))
        .build()
        .await
        .unwrap_err();
    assert!(start.elapsed() < Duration::from_secs(5));
    match err {
        Error::ConnectTimeout { cause, .. } => {
            assert!(!cause.is_empty(), "the cause names the connection error")
        }
        other => panic!("expected ConnectTimeout, got {other}"),
    }
}

#[tokio::test]
async fn initial_connection_timeout_succeeds_against_a_listening_server() {
    let fake = Fake::new();
    let server = fake.serve().await;
    let client = Client::builder()
        .endpoint(server.http())
        .initial_connection_timeout(Duration::from_secs(5))
        .build()
        .await
        .unwrap();
    client.table("t").get("k").await.unwrap();
}

#[tokio::test]
async fn without_the_timeout_build_returns_before_connecting() {
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    drop(listener);
    Client::builder()
        .endpoint(format!("http://127.0.0.1:{port}"))
        .build()
        .await
        .unwrap();
}

#[tokio::test]
async fn calls_are_balanced_and_endpoints_can_be_replaced() {
    let (a, b) = (Fake::new(), Fake::new());
    let (sa, sb) = (a.serve().await, b.serve().await);
    let client = Client::builder().endpoint(sa.http()).build().await.unwrap();
    assert_eq!(client.endpoints().await, vec![sa.http()]);

    client.table("t").get("k").await.unwrap();
    assert_eq!((a.recorded().len(), b.recorded().len()), (1, 0));

    client.set_endpoints([sb.http()]).await.unwrap();
    assert_eq!(client.endpoints().await, vec![sb.http()]);
    for _ in 0..3 {
        client.table("t").get("k").await.unwrap();
    }
    assert_eq!(
        (a.recorded().len(), b.recorded().len()),
        (1, 3),
        "only the new endpoint serves"
    );

    assert!(matches!(
        client.set_endpoints(Vec::<String>::new()).await,
        Err(Error::NoEndpoints)
    ));
}

fn members(urls: &[String]) -> pb::MemberListResponse {
    pb::MemberListResponse {
        cluster: "c".into(),
        members: urls
            .iter()
            .enumerate()
            .map(|(i, u)| pb::Member {
                id: i.to_string(),
                name: format!("m{i}"),
                client_ur_ls: vec![u.clone()],
                ..Default::default()
            })
            .collect(),
    }
}

#[tokio::test]
async fn sync_adopts_the_cluster_members() {
    let b = Fake::new();
    let sb = b.serve().await;
    let a = Fake::with_members(members(&[sb.http()]));
    let sa = a.serve().await;

    let client = Client::builder().endpoint(sa.http()).build().await.unwrap();
    client.sync().await.unwrap();
    assert_eq!(client.endpoints().await, vec![sb.http()]);
    client.table("t").get("k").await.unwrap();
    assert_eq!(b.recorded().len(), 1);
}

#[tokio::test]
async fn auto_sync_refreshes_the_endpoints() {
    let b = Fake::new();
    let sb = b.serve().await;
    let a = Fake::with_members(members(&[sb.http()]));
    let sa = a.serve().await;

    let client = Client::builder()
        .endpoint(sa.http())
        .auto_sync_interval(Duration::from_millis(50))
        .build()
        .await
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(5);
    while client.endpoints().await != vec![sb.http()] {
        assert!(
            Instant::now() < deadline,
            "auto sync never adopted the members"
        );
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    client.close();
}

fn status(version: &str) -> pb::StatusResponse {
    pb::StatusResponse {
        id: "1".into(),
        version: version.into(),
        info: "info".into(),
        errors: vec!["alarm".into()],
        ..Default::default()
    }
}

#[tokio::test]
async fn status_reads_one_endpoint() {
    let fake = Fake::new().with_status(status("0.5.0"));
    let server = fake.serve().await;
    let client = Client::builder()
        .endpoint(server.http())
        .build()
        .await
        .unwrap();
    let st = client.status(&server.http()).await.unwrap();
    assert_eq!((st.version.as_str(), st.info.as_str()), ("0.5.0", "info"));
    assert_eq!(st.errors, vec!["alarm"]);
}

#[tokio::test]
async fn reject_old_cluster() {
    for (version, old) in [
        ("0.4.9", true),
        ("v0.4.0", true),
        ("0.5.0", false),
        ("v1.0.0", false),
        ("weird", false),
    ] {
        let server = Fake::new().with_status(status(version)).serve().await;
        let res = Client::builder()
            .endpoint(server.http())
            .reject_old_cluster(true)
            .build()
            .await;
        match (res, old) {
            (Err(Error::OldCluster), true) | (Ok(_), false) => {}
            (res, _) => panic!("{version}: unexpected {res:?}"),
        }
    }
}

#[tokio::test]
async fn tables_lifecycle() {
    let fake = Fake::new();
    let server = fake.serve().await;
    let client = Client::builder()
        .endpoint(server.http())
        .build()
        .await
        .unwrap();
    let created = client.create_table("t1").await.unwrap();
    assert!(!created.id.is_empty());
    let listed = client.list_tables().await.unwrap();
    assert_eq!(
        listed
            .tables
            .iter()
            .map(|t| t.name.as_str())
            .collect::<Vec<_>>(),
        vec!["t1"]
    );
    client.delete_table("t1").await.unwrap();
    assert!(client.list_tables().await.unwrap().tables.is_empty());
}

#[tokio::test]
async fn message_size_limits_apply() {
    let fake = Fake::new();
    let server = fake.serve().await;
    let client = Client::builder()
        .endpoint(server.http())
        .max_call_send_msg_size(64)
        .build()
        .await
        .unwrap();
    let err = client
        .table("t")
        .put("k", "x".repeat(1024))
        .await
        .unwrap_err();
    assert!(
        err.code().is_some(),
        "an oversized request fails client-side: {err}"
    );
    assert!(fake.recorded().is_empty(), "it never reaches the server");
    client.table("t").put("k", "small").await.unwrap();
}
