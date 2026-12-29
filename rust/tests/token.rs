//! Bearer token authentication and transport security.

mod common;

use armadakv::{Client, Error, TlsConfig};
use common::{Fake, test_certificate};
use tonic::Code;

fn bearer(md: &tonic::metadata::MetadataMap) -> Option<String> {
    md.get("authorization")
        .map(|v| v.to_str().unwrap().to_string())
}

#[tokio::test]
async fn token_is_sent_as_bearer_metadata() {
    let (cert, key) = test_certificate();
    let fake = Fake::new();
    let server = fake.serve_tls(&cert, &key).await;
    let client = Client::builder()
        .endpoint(server.https())
        .tls(TlsConfig::new().ca_certificate_pem(cert))
        .token("s3cret")
        .build()
        .await
        .unwrap();

    client.list_tables().await.unwrap();
    client.table("t").get("k").await.unwrap();
    assert_eq!(
        bearer(fake.tables_metadata().last().unwrap()).as_deref(),
        Some("Bearer s3cret")
    );
    assert_eq!(
        bearer(fake.metadata().last().unwrap()).as_deref(),
        Some("Bearer s3cret"),
        "sent with every RPC"
    );
}

#[tokio::test]
async fn no_token_sends_no_authorization() {
    let (cert, key) = test_certificate();
    let fake = Fake::new();
    let server = fake.serve_tls(&cert, &key).await;
    for token in [None, Some("")] {
        let mut b = Client::builder()
            .endpoint(server.https())
            .tls(TlsConfig::new().ca_certificate_pem(cert.clone()));
        if let Some(t) = token {
            b = b.token(t);
        }
        let client = b.build().await.unwrap();
        client.list_tables().await.unwrap();
        assert_eq!(bearer(fake.tables_metadata().last().unwrap()), None);
    }
}

#[tokio::test]
async fn an_empty_token_is_allowed_over_plaintext() {
    let fake = Fake::new();
    let server = fake.serve().await;
    let client = Client::builder()
        .endpoint(server.http())
        .token("")
        .build()
        .await
        .unwrap();
    client.list_tables().await.unwrap();
    assert_eq!(bearer(fake.tables_metadata().last().unwrap()), None);
}

#[tokio::test]
async fn token_requires_tls() {
    // http://, and a scheme-less endpoint without a TLS config, would be plaintext.
    for endpoint in ["http://127.0.0.1:1", "127.0.0.1:1"] {
        let err = Client::builder()
            .endpoint(endpoint)
            .token("s3cret")
            .build()
            .await
            .unwrap_err();
        assert!(
            matches!(err, Error::TokenRequiresTls),
            "{endpoint}: got {err}"
        );
    }
}

#[tokio::test]
async fn token_is_allowed_on_a_scheme_less_endpoint_with_tls_config() {
    let (cert, key) = test_certificate();
    let fake = Fake::new();
    let server = fake.serve_tls(&cert, &key).await;
    let client = Client::builder()
        .endpoint(server.addr.to_string())
        .tls(TlsConfig::new().ca_certificate_pem(cert))
        .token("s3cret")
        .build()
        .await
        .unwrap();
    client.list_tables().await.unwrap();
    assert_eq!(
        bearer(fake.tables_metadata().last().unwrap()).as_deref(),
        Some("Bearer s3cret")
    );
}

#[tokio::test]
async fn set_endpoints_cannot_downgrade_a_token_client_to_plaintext() {
    let (cert, key) = test_certificate();
    let fake = Fake::new();
    let server = fake.serve_tls(&cert, &key).await;
    let client = Client::builder()
        .endpoint(server.https())
        .tls(TlsConfig::new().ca_certificate_pem(cert))
        .token("s3cret")
        .build()
        .await
        .unwrap();
    let err = client
        .set_endpoints(["http://127.0.0.1:1"])
        .await
        .unwrap_err();
    assert!(matches!(err, Error::TokenRequiresTls));
    assert_eq!(client.endpoints().await, vec![server.https()]);
}

#[tokio::test]
async fn the_tables_token_is_enforced_by_the_server() {
    let (cert, key) = test_certificate();
    let fake = Fake::new().require_tables_token("bb-secret");
    let server = fake.serve_tls(&cert, &key).await;
    let tls = || TlsConfig::new().ca_certificate_pem(cert.clone());

    let ok = Client::builder()
        .endpoint(server.https())
        .tls(tls())
        .token("bb-secret")
        .build()
        .await
        .unwrap();
    ok.create_table("t").await.unwrap();
    assert!(
        ok.list_tables()
            .await
            .unwrap()
            .tables
            .iter()
            .any(|t| t.name == "t")
    );

    for token in [None, Some("bb-secret-wrong")] {
        let mut b = Client::builder().endpoint(server.https()).tls(tls());
        if let Some(t) = token {
            b = b.token(t);
        }
        let err = b.build().await.unwrap().list_tables().await.unwrap_err();
        assert_eq!(
            err.code(),
            Some(Code::Unauthenticated),
            "token {token:?}: got {err}"
        );
    }

    // The KV API does not check the token.
    let none = Client::builder()
        .endpoint(server.https())
        .tls(tls())
        .build()
        .await
        .unwrap();
    none.table("t").put("key", "value").await.unwrap();
    ok.delete_table("t").await.unwrap();
}

#[tokio::test]
async fn https_without_trust_fails_and_skip_verify_connects() {
    let (cert, key) = test_certificate();
    let fake = Fake::new();
    let server = fake.serve_tls(&cert, &key).await;

    // A self-signed certificate is not trusted by the platform roots.
    let strict = Client::builder()
        .endpoint(server.https())
        .build()
        .await
        .unwrap();
    assert!(strict.table("t").get("k").await.is_err());

    let loose = Client::builder()
        .endpoint(server.https())
        .tls(TlsConfig::new().insecure_skip_verify())
        .build()
        .await
        .unwrap();
    loose.table("t").get("k").await.unwrap();
}

#[tokio::test]
async fn server_name_overrides_the_endpoint_host() {
    // The certificate is only valid for the name "localhost", but the endpoint is addressed by IP.
    let (cert, key) = common::test_certificate_for(&["localhost"]);
    let fake = Fake::new();
    let server = fake.serve_tls(&cert, &key).await;
    let url = format!("https://127.0.0.1:{}", server.addr.port());

    let mismatched = Client::builder()
        .endpoint(url.clone())
        .tls(TlsConfig::new().ca_certificate_pem(cert.clone()))
        .build()
        .await
        .unwrap();
    assert!(
        mismatched.table("t").get("k").await.is_err(),
        "the IP is not in the certificate"
    );

    let named = Client::builder()
        .endpoint(url)
        .tls(
            TlsConfig::new()
                .ca_certificate_pem(cert)
                .server_name("localhost"),
        )
        .build()
        .await
        .unwrap();
    named.table("t").get("k").await.unwrap();
}
