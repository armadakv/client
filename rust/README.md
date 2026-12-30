# Armada Rust client

The Rust client for Armada, asynchronous on [tokio](https://tokio.rs) and [tonic](https://github.com/hyperium/tonic).

- Crate: `armadakv`
- Requires: Rust 1.88 or newer (edition 2024)

The protobuf stubs are generated from the contract vendored in `../api/proto` by `build.rs` at build time, with a
vendored `protoc`, so no system `protoc` is needed and nothing generated is checked in. They are exposed as
`armadakv::proto`. The wire package keeps its legacy `regatta.v1` name for compatibility.

## Install

```bash
cargo add armadakv
```

The `main` branch is available as a git dependency:

```bash
cargo add armadakv --git https://github.com/armadakv/client
```

## Example

```rust
use armadakv::Client;

#[tokio::main]
async fn main() -> armadakv::Result<()> {
    let client = Client::builder()
        .endpoint("http://127.0.0.1:8443")
        .build()
        .await?;
    client.create_table("armada-test").await?;

    let table = client.table("armada-test");
    table.put("foo", "bar").await?;
    let resp = table.get("foo").await?;
    println!("{} {} {}", resp.kvs[0].key_str(), resp.kvs[0].value_str(), resp.header.revision);
    Ok(())
}
```

Key and value arguments accept anything that is `Into<Vec<u8>>` (`&str`, `String`, `&[u8]`, `Vec<u8>`). A call is
canceled by dropping its future; bound it with `tokio::time::timeout`.

## Connecting

The transport follows the endpoint scheme:

| Endpoint | Transport |
|---|---|
| `http://host:port` | plaintext |
| `https://host:port` | TLS, verified against the platform roots unless `ClientBuilder::tls` is set |
| `host:port` | TLS only when `ClientBuilder::tls` is set |

- `TlsConfig` builds TLS from PEM bytes or files: `ca_certificate_pem` / `ca_certificate_file`, `identity_pem` /
  `identity_files` (mutual TLS), and `server_name`, which overrides the name the certificate is verified against.
  `build()` reads the files and returns `Error::Config` if one cannot be read or parsed.
- `TlsConfig::insecure_skip_verify()` skips verification of the server certificate, for development servers with a
  self-signed certificate. The connection is then open to man-in-the-middle attacks.
- With several endpoints, calls are balanced across them. `Client::set_endpoints` replaces them, `Client::sync`
  replaces them with the client URLs of the cluster members, and `ClientBuilder::auto_sync_interval` does that
  periodically.
- `ClientBuilder::initial_connection_timeout(d)` makes `build()` wait up to `d` for a connection. If none becomes
  ready, `build()` fails with `Error::ConnectTimeout`, which names the last connection error. Without it, `build()`
  returns immediately and connects in the background.
- `ClientBuilder::reject_old_cluster(true)` makes `build()` fail when a server is older than 0.5.
- Other settings: `max_call_send_msg_size` (default 2 MiB), `max_call_recv_msg_size` (default unlimited),
  `keepalive` and `connect_timeout`.

```rust
let client = Client::builder()
    .endpoint("https://armada.example.com:8443")
    .tls(TlsConfig::new().ca_certificate_file("/etc/armada/ca.pem"))
    .initial_connection_timeout(Duration::from_secs(5))
    .build()
    .await?;
```

## Retries

`ClientBuilder::retry(RetryConfig)` configures retries: `RetryConfig::DEFAULT` retries four times, backing off from
50 ms to 1 s, and `RetryConfig::NO_RETRY` disables them. Reads (`get`, `iterate` until its first chunk, `status`,
`member_list`, `list_tables`) are retried on `UNAVAILABLE`. Writes (`put`, `delete`, transactions, `create_table`,
`delete_table`) are retried only while no connection can be made, so a write is never applied twice.

## Tables API token

An Armada server started with `--tables.token=<token>` requires the token for the Tables API (`create_table`,
`delete_table`, `list_tables`). `ClientBuilder::token` sends it as `authorization: Bearer <token>` metadata with every
RPC; the KV, Watch and Cluster APIs ignore it. An empty token sends nothing.

```rust
let client = Client::builder()
    .endpoint("https://armada.example.com:8443")
    .tls(TlsConfig::new().ca_certificate_file("/etc/armada/ca.pem"))
    .token(std::env::var("ARMADA_TABLES_TOKEN").unwrap())
    .build()
    .await?;
```

Like `arctl --token`, the token is only sent over TLS. `build()` and `Client::set_endpoints` fail with
`Error::TokenRequiresTls` when the connection would be plaintext: an `http://` endpoint, or an endpoint without a
scheme and without `ClientBuilder::tls`.

## Reads and deletes

`get` and `iterate` always read the latest revision and return keys in key order. `get_with` and `iterate_with` take
`GetOptions`, which select the range (`range_end`, `prefix`, `from_key`) and filter it (`limit`, `serializable`,
`keys_only`, `count_only` and the inclusive revision bounds `min_mod_revision`, `max_mod_revision`,
`min_create_revision` and `max_create_revision`; 0 is unbounded, and `min_mod_revision(watermark + 1)` fetches only
the keys changed since a previous read). `GetResponse::more` is set when the range holds more keys than were returned.
The server has no historical reads, so a `get`, `iterate` or transaction `Op::get` with a non-zero
`GetOptions::revision` fails with `Error::ReadRevisionUnsupported`.

`iterate` streams large ranges and stops after the first stream error, which it yields once:

```rust
let mut chunks = table.iterate_with("foo/", GetOptions::new().prefix()).await?;
while let Some(chunk) = chunks.next().await {
    for kv in chunk?.kvs {
        println!("{} {}", kv.key_str(), kv.value_str());
    }
}
```

`DeleteResponse::deleted` is only filled in when the request sets `DeleteOptions::count` or `prev_kv`; otherwise it
is 0 even when keys were deleted.

## Watch

`watch` and `watch_with` return a lazy `Stream` of changes, which ends when it is dropped or the watch fails. It
resumes on a new stream after a transient failure, without skipping or repeating events, and delivers only complete
revisions.

```rust
let mut watch = table.watch_with("foo/", WatchOptions::new().prefix().prev_kv());
while let Some(resp) = watch.next().await {
    match resp {
        Ok(resp) => {
            for ev in resp.events {
                println!("{} {} {}", ev.event_type, ev.kv.key_str(), ev.kv.mod_revision);
            }
        }
        Err(e) if e.is_compacted() => { /* the start revision is no longer available */ }
        Err(e) => return Err(e),
    }
}
```

`WatchOptions::start_revision` replays changes from that revision (without it only later changes are delivered), and
`WatchOptions::progress_notify` also delivers responses without events. The stream ends with `Error::Compacted` when
the start revision is no longer available, and with `Error::WatchCanceled` when the server cancels or refuses the
watch.

## Transactions

A transaction applies the `then` operations if every `when` comparison holds and the `or_else` operations otherwise.
A comparison compares the stored field of a key (left) to the operand (right); a missing key has revision 0.

```rust
use armadakv::{Cmp, Op, PutOptions};

// Insert only if the key does not exist.
let resp = table
    .txn()
    .when([Cmp::create_revision("lock").equal(0)])
    .then([Op::put("lock", "me", PutOptions::new())])
    .or_else([Op::get("lock", GetOptions::new())])
    .commit()
    .await?;

// Compare-and-swap: write only if the key has not changed since it was read.
let rev = table.get("counter").await?.kvs[0].mod_revision;
table
    .txn()
    .when([Cmp::mod_revision("counter").equal(rev)])
    .then([Op::put("counter", "2", PutOptions::new())])
    .commit()
    .await?;

// Existence checks for a key and for any key under a prefix.
table.txn().when([Cmp::value("lock").exists()]).commit().await?;
table.txn().when([Cmp::value("lock/").with_prefix().exists()]).commit().await?;
```

- `Cmp::value`, `Cmp::create_revision` and `Cmp::mod_revision` start a comparison; `equal`, `not_equal`, `greater`
  and `less` set the operator and operand.
- `Cmp::value(key).exists()` is an existence check: it holds when the key, or at least one key of the range, exists.
- `with_range` and `with_prefix` make a comparison hold only if it holds for every live key in the range. An empty
  range compares revisions against 0, and value comparisons and existence checks on it fail.
- `resp.succeeded` reports which branch ran.

## Differences from the Go and Java clients

- The API is `async`, and a call is canceled by dropping its future, so there is no per-call context argument.
- Messages are not compressed: tonic has no Snappy codec, which the Go and Java clients use by default.
- There are no hooks or interceptors; diagnostics go through the [`tracing`](https://docs.rs/tracing) crate.
- Only `http://` and `https://` endpoints are supported, no `unix:` sockets.
- Key-value operations are only on `Table` (`client.table("name")`); there is no form that takes the table name per
  call.

## Development

```bash
make check-rust                  # fmt, clippy, unit and conformance tests (from the repository root)
```

The shared conformance scenarios in `../conformance/fixtures/core-sdk.json` run in `tests/conformance.rs` against an
in-process fake server; it fails when a scenario is added to the fixture without being covered. The black-box
scenarios in `../conformance/fixtures/blackbox-core.json` run against a real Armada container started with the
`docker` CLI (`tests/blackbox.rs`) only with `ARMADA_BLACKBOX=1`; `ARMADA_IMAGE` and `ARMADA_IMAGE_PLATFORM` override
the image and its platform, and `ARMADA_BLACKBOX_KEEP=1` leaves the containers running for debugging.

```bash
ARMADA_BLACKBOX=1 make check-rust
```

### Publishing

`build.rs` reads the contract from `rust/proto/` when that directory exists and from `../api/proto` otherwise. A
published crate cannot reach files outside `rust/`, so the `rust` job of `release.yml` copies `api/proto/*.proto`
into `rust/proto/` and the repository `LICENSE` into `rust/` (neither is checked in), then runs
`cargo publish --allow-dirty` with a crates.io trusted-publishing token. See [docs/releasing.md](../docs/releasing.md).
