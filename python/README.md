# Armada Python client

The Python client for Armada, built on `grpcio` (`grpc.aio`).

- Package: `armadakv` (distribution and import name), typed (`py.typed`)
- Requires: Python 3.10 or newer

The protobuf stubs in `armadakv._proto` are generated from the Armada protocol contract vendored in the
[repository](https://github.com/armadakv/client) and are part of the package. The wire package keeps its legacy
`regatta.v1` name for compatibility.

## Install

```bash
pip install armadakv
```

The `main` branch installs from the repository:

```bash
pip install "armadakv @ git+https://github.com/armadakv/client#subdirectory=python"
```

## Example

```python
import asyncio

import armadakv


async def main() -> None:
    async with armadakv.Client("http://127.0.0.1:8443") as client:
        await client.create_table("armada-test")

        table = client.table("armada-test")
        await table.put("foo", "bar")
        resp = await table.get("foo")
        print(resp.kvs[0].key, resp.kvs[0].value, resp.header.revision)


asyncio.run(main())
```

Every operation is a coroutine; `iterate` and `watch` return async iterators. Keys and values are `str` (UTF-8) or
`bytes` on the way in and `bytes` on the way out. Every call takes an optional `timeout` in seconds. A failed RPC
raises `grpc.aio.AioRpcError` unchanged, so check `err.code()`.

`Client(...)` does not connect until the first call. `await armadakv.connect(endpoint)` creates the client and waits
(`initial_connection_timeout`, 30 s by default) until a connection is ready, raising `TimeoutError` with the last
connection state otherwise. Use either as an async context manager, or call `await client.close()`.

## Connecting

The transport follows the endpoint scheme:

| Endpoint | Transport |
|---|---|
| `http://host:port` | plaintext |
| `https://host:port` | TLS, verified against the system roots unless `tls=` is given |
| `host:port` | TLS only when `tls=` is given |
| `unix:path`, `unixs:path`, `dns:///host:port`, ... | `unixs:` is TLS, the rest behave like `host:port` |

```python
client = armadakv.Client(
    ["https://armada-1:8443", "https://armada-2:8443"],
    tls=armadakv.TLSConfig.from_files(ca_file="/etc/armada/ca.pem"),
)
```

- `TLSConfig` takes PEM bytes (`root_certificates`, and `certificate_chain` and `private_key` for mutual TLS) or reads
  them with `TLSConfig.from_files(...)`; `server_name` overrides the name the certificate is verified against.
- `TLSConfig(insecure_skip_verify=True)` skips verification of the server certificate, for development servers with a
  self-signed certificate. The connection is then open to man-in-the-middle attacks. `grpcio` cannot turn
  verification off, so the client fetches the certificate the server presents when it first connects to an endpoint
  and trusts only that one: restart the client after the server's certificate changes.
- With several endpoints the client keeps one channel per endpoint and rotates over them. `client.set_endpoints(...)`
  replaces them, `await client.sync()` replaces them with the client URLs of the cluster members, and
  `auto_sync_interval=` does that periodically.
- `armadakv.connect(..., reject_old_cluster=True)` fails with `OldClusterError` when a server is older than 0.5.
- Other options: `max_send_message_size` (default 2 MiB), `max_receive_message_size` (default unlimited),
  `keepalive_time` / `keepalive_timeout` / `keepalive_permit_without_stream`, `wait_for_ready` (queue calls while the
  endpoint is down instead of failing at once; combine with `timeout=`) and raw `channel_options`.

## Retries

`retry=` configures retries: `RetryConfig()` retries four times, backing off from 50 ms to 1 s, and
`RetryConfig.NO_RETRY` disables them. Reads (`get`, `iterate` until its first chunk, `member_list`, `list_tables`)
are retried on `UNAVAILABLE`, on the next endpoint. Writes (`put`, `delete`, transactions, `create_table`,
`delete_table`) are never retried, since a failed attempt may have been applied.

## Tables API token

An Armada server started with `--tables.token=<token>` requires the token for the Tables API (`create_table`,
`delete_table`, `list_tables`). `token=` sends it as `authorization: Bearer <token>` metadata with every RPC; the KV,
Watch and Cluster APIs ignore it. An empty token sends nothing.

```python
client = armadakv.Client(
    "https://armada.example.com:8443",
    tls=armadakv.TLSConfig.from_files(ca_file="/etc/armada/ca.pem"),
    token=os.environ["ARMADA_TABLES_TOKEN"],
)
```

Like `arctl --token`, the token is only sent over TLS. Constructing a client, or calling `set_endpoints`, raises
`TokenRequiresTLSError` when the connection would be plaintext: an `http://` endpoint, or an endpoint without a scheme
and without `tls=`.

## Reads and deletes

`get` and `iterate` always read the latest revision and return keys in key order. Select the range with `range_end=`,
`prefix=True` or `from_key=True` (with an empty key, `from_key=True` reads the whole table), and filter it with
`limit`, `serializable`, `keys_only`, `count_only` and the inclusive revision bounds `min_mod_revision`,
`max_mod_revision`, `min_create_revision` and `max_create_revision` (0 is unbounded; `min_mod_revision=watermark + 1`
fetches only the keys changed since a previous read). `GetResponse.more` is set when the range holds more keys than
were returned. The server has no historical reads, so a read with a non-zero `revision=` raises
`ReadRevisionUnsupportedError`.

`iterate` streams large ranges and stops after the first stream error, which it raises once:

```python
async with contextlib.aclosing(table.iterate("foo/", prefix=True)) as chunks:
    async for resp in chunks:
        for kv in resp.kvs:
            print(kv.key, kv.value)
```

`contextlib.aclosing` closes the stream when the loop is left early.

`DeleteResponse.deleted` is only filled in when the request sets `count=True` or `prev_kv=True`; otherwise it is 0 even
when keys were deleted.

## Watch

`watch` streams changes until it is closed, its task is canceled or the watch fails. It resumes on a new stream after
a transient failure, without skipping or repeating events, and delivers only complete revisions.

```python
async with contextlib.aclosing(table.watch("foo/", prefix=True, prev_kv=True)) as watch:
    async for resp in watch:
        for ev in resp.events:
            print(ev.type.name, ev.kv.key, ev.kv.mod_revision)
```

`start_revision=` replays changes from that revision (without it only later changes are delivered),
`progress_notify=True` also delivers responses without events (`resp.is_progress_notify`), and `filter_put` /
`filter_delete` drop one kind of event. The watch ends with `CompactedError` (`compact_revision`) when the start
revision is no longer available, and with `WatchCanceledError` (`reason`) when the server cancels or refuses it, for
example for an unknown table.

## Transactions

A transaction applies the `then` operations if every `if_` comparison holds and the `else_` operations otherwise.
A comparison compares the stored field of a key (left) to the operand (right); a missing key has revision 0.

```python
from armadakv import Cmp, Op

# Insert only if the key does not exist.
resp = await (
    table.txn()
    .if_(Cmp.create_revision("lock").eq(0))
    .then(Op.put("lock", "me"))
    .else_(Op.get("lock"))
    .commit()
)

# Compare-and-swap: write only if the key has not changed since it was read.
(kv,) = (await table.get("counter")).kvs
await table.txn().if_(Cmp.mod_revision("counter").eq(kv.mod_revision)).then(Op.put("counter", "2")).commit()

# Existence checks for a key and for any key under a prefix.
await table.txn().if_(Cmp.value("lock")).commit()
await table.txn().if_(Cmp.value("lock/").with_prefix()).commit()
```

- `Cmp.value(key)`, `Cmp.create_revision(key)` and `Cmp.mod_revision(key)` start a comparison; `.eq`, `.ne`, `.gt`
  and `.lt` set the operator and operand (a string for values, an `int` revision otherwise).
- A bare `Cmp.value(key)` is an existence check: it holds when the key, or at least one key of the range, exists.
- `.with_range(end)` and `.with_prefix()` make a comparison hold only if it holds for every live key in the range. An
  empty range compares revisions against 0, and value comparisons and existence checks on it fail.
- `resp.succeeded` reports which branch ran; `resp.responses` holds the results of the operations that ran, in order.
- Operations can also be built ahead of time and run with `await client.do(table, op)`.

## Cluster and tables

```python
members = await client.member_list()          # members.members[i].name, .client_urls, ...
status = await client.status("http://127.0.0.1:8443")
await client.create_table("t")
tables = await client.list_tables()
await client.delete_table("t")
```

## Differences from the Go and Java clients

- The API is asyncio only.
- Messages are not compressed: `grpcio` has no Snappy codec, which the Go and Java clients use by default.
- There are no hooks or interceptors; diagnostics go through the `armadakv` logger.
- `insecure_skip_verify` pins the certificate fetched on first connect instead of skipping verification on every
  connection (see Connecting above).

## Development

The client is developed in [armadakv/client](https://github.com/armadakv/client), together with the Go, Java and Rust
clients. From the repository root:

```bash
make check-python                # ruff, mypy and pytest in python/.venv
make generate-python-proto       # regenerate python/src/armadakv/_proto with the pinned grpcio-tools
```

or directly, from `python/`:

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest tests
```

The shared conformance scenarios in `conformance/fixtures/core-sdk.json` run in `tests/test_conformance.py` against an
in-process fake server. The black-box scenarios in `conformance/fixtures/blackbox-core.json` run against a real Armada
container (`tests/test_blackbox.py`, requires Docker) only with `ARMADA_BLACKBOX=1`; `ARMADA_IMAGE` and
`ARMADA_IMAGE_PLATFORM` override the image and its platform.
