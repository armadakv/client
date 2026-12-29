# Armada Rust client

This directory contains the Rust SDK for the Armada client monorepo.

- crate: `armadakv` (library `armadakv`), asynchronous on [tokio](https://tokio.rs) and [tonic](https://github.com/hyperium/tonic)
- minimum supported Rust version: 1.88 (edition 2024)

The wire contract is the shared protobuf definition under [`../api/proto`](../api/proto) (the historic `regatta.v1`
package). Nothing generated is checked in: `build.rs` generates the messages and gRPC stubs with `tonic-prost-build`
at build time, using a vendored `protoc` (`protoc-bin-vendored`), so no system `protoc` is needed. The generated code
is exposed as `armadakv::proto`.

## Example use

```rust
use armadakv::{Client, GetOptions};

#[tokio::main]
async fn main() -> armadakv::Result<()> {
    let client = Client::builder()
        .endpoint("http://127.0.0.1:8443")
        .build()
        .await?;

    let table = client.table("armada-test");
    table.put("foo/1", "bar").await?;

    let got = table.get_with("foo/", GetOptions::new().prefix()).await?;
    for kv in got.kvs {
        println!("{} = {}", kv.key_str(), kv.value_str());
    }
    Ok(())
}
```

Calls are cancelled by dropping their future; bound them with `tokio::time::timeout`.

### Connecting

- An `https://` endpoint connects with TLS (verified against the platform roots), an `http://` endpoint in
  plaintext. An endpoint without a scheme uses TLS only when `ClientBuilder::tls` is set.
- `TlsConfig` builds TLS from PEM bytes or files: `ca_certificate_file`, `identity_files` (mutual TLS),
  `server_name`, and `insecure_skip_verify` for self-signed development servers. The files are read by `build()`,
  which returns `Error::Config` if one cannot be read or parsed.
- Several endpoints are load balanced. `Client::set_endpoints` replaces them, `Client::sync` adopts the cluster
  membership, and `ClientBuilder::auto_sync_interval` does so periodically.
- `ClientBuilder::initial_connection_timeout(d)` makes `build()` wait up to `d` for a connection and fail with
  `Error::ConnectTimeout` (naming the last connection error) if there is none. Without it `build()` returns
  immediately and connects in the background.
- `ClientBuilder::retry(RetryConfig)` configures retries (default: four, backing off from 50 ms to 1 s). Reads are
  retried on `UNAVAILABLE`; writes (`put`, `delete`, transactions, create/delete table) only when the connection
  could not be established, so a write is never applied twice.
- `max_call_send_msg_size` (default 2 MiB), `max_call_recv_msg_size` (default `i32::MAX`), `keepalive`,
  `connect_timeout` and `reject_old_cluster` complete the connection settings.

### Tables API token

An Armada server started with `--tables.token=<token>` requires the token for the Tables API (`create_table`,
`delete_table`, `list_tables`). `ClientBuilder::token` sends it as `authorization: Bearer <token>` with every RPC;
the KV, Watch and Cluster APIs ignore it.

```rust
let client = Client::builder()
    .endpoint("https://armada.example.com:8443")
    .tls(TlsConfig::new().ca_certificate_file("/etc/armada/ca.pem"))
    .token(std::env::var("ARMADA_TABLES_TOKEN").unwrap())
    .build()
    .await?;
```

Like `arctl --token`, the token is only sent over TLS. `build()` (and `set_endpoints`) fail with
`Error::TokenRequiresTls` when an endpoint would be plaintext: an `http://` endpoint, or one without a scheme and
without `tls`. An empty token sends nothing.

### Reads and deletes

`get` and `iterate` always read the latest revision and return keys in key order. The server has no historical
reads, so `GetOptions::revision` is only a guard: a nonzero revision on a `get`, `iterate` or transaction `Op::get`
fails with `Error::ReadRevisionUnsupported`. Use `WatchOptions::start_revision` to replay history.

`get_with`/`iterate_with` take `GetOptions`: `prefix`, `from_key`, `range_end`, `limit`, `serializable`,
`keys_only`, `count_only`, and the revision filters `min_mod_revision`, `max_mod_revision`, `min_create_revision`
and `max_create_revision` (inclusive, 0 means unbounded). `min_mod_revision(watermark + 1)` fetches only the keys
changed since a previous read.

`iterate` streams large ranges and stops after the first stream error, which it yields once:

```rust
let mut chunks = table.iterate_with("foo/", GetOptions::new().prefix()).await?;
while let Some(chunk) = chunks.next().await {
    for kv in chunk?.kvs {
        println!("{} = {}", kv.key_str(), kv.value_str());
    }
}
```

`DeleteResponse::deleted` is only filled in when the request sets `DeleteOptions::count` or `prev_kv`; otherwise it
is 0 even when keys were deleted.

### Transactions

```rust
use armadakv::{Cmp, Op, PutOptions};

// Insert if absent; Cmp::mod_revision(key).equal(rev) is a compare-and-swap.
let resp = table
    .txn()
    .when([Cmp::create_revision("lock").equal(0)])
    .then([Op::put("lock", "me", PutOptions::new())])
    .or_else([Op::get("lock", GetOptions::new())])
    .commit()
    .await?;
```

`Cmp::value`, `Cmp::create_revision` and `Cmp::mod_revision` build comparisons; `with_range` and `with_prefix` make
them range comparisons that hold only if they hold for every live key in the range. `Cmp::value(key).exists()` is an
existence check.

### Watch

`watch`/`watch_with` return a lazy `Stream` that ends after its first error or when dropped. It resumes on a new
stream after transient failures, without skipping or repeating events, reassembles fragmented revisions, and
yields progress notifications as responses without events.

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

## Differences from the Go and Java SDKs

- The API is `async` and cancellation is dropping a future, so there is no per-call context argument.
- gRPC compression is not enabled: tonic has no Snappy codec, which the Go SDK uses by default.
- Hooks and interceptors are not exposed; diagnostics go through the [`tracing`](https://docs.rs/tracing) crate.
- Only `http(s)://` endpoints are supported (no `unix:` sockets).
- Key and value arguments accept anything that is `Into<Vec<u8>>` (`&str`, `String`, `&[u8]`, `Vec<u8>`).
- The key-value operations live on `Table` (`client.table("name")`).

## Development

```bash
./scripts/check-rust.sh              # fmt, clippy, unit and conformance tests (from the repo root)
ARMADA_BLACKBOX=1 ./scripts/check-rust.sh   # also the black-box suites against a real Armada (needs Docker)
```

- `tests/conformance.rs` runs every scenario of `conformance/fixtures/core-sdk.json` against an in-process fake
  server (`tests/common`); it fails when a scenario is added to the fixture without being covered.
- `tests/blackbox.rs` runs `conformance/fixtures/blackbox-core.json` against an Armada container started with the
  `docker` CLI. It is skipped unless `ARMADA_BLACKBOX=1`; `ARMADA_IMAGE` (default
  `ghcr.io/armadakv/armada:v0.5.0`) and `ARMADA_IMAGE_PLATFORM` (default `linux/amd64`) override the image.
  `ARMADA_BLACKBOX_KEEP=1` leaves the containers running for debugging.

### Publishing

`build.rs` reads the contract from `rust/proto/` when that directory exists and from `../api/proto` otherwise, and
`Cargo.toml` includes `proto/**` in the package. In the monorepo only `../api/proto` exists, which a published
crate cannot reference. Before `cargo publish`, the release step has to copy the synced `api/proto/*.proto` files
into `rust/proto/` (not checked in) and run `cargo publish --allow-dirty`; the version in `Cargo.toml` must be
bumped with the rest of the repo by `scripts/prepare-release.sh`. Neither is wired up yet.
