# Armada Python client

This directory contains the asyncio Python SDK for the Armada client monorepo.

- distribution and import name: `armadakv`
- Python 3.10 or newer, built on `grpcio` (`grpc.aio`)
- typed (`py.typed`); every operation is a coroutine, `iterate` and `watch` return async iterators

The generated protobuf stubs in `src/armadakv/_proto/` come from the shared vendored contract under `../api/proto`
(`make generate-python-proto`); the wire package keeps its legacy `regatta.v1` name for protocol compatibility.

## Example use

```python
import asyncio

import armadakv


async def main() -> None:
    async with armadakv.Client("http://127.0.0.1:8443") as client:
        await client.create_table("armada-test")

        table = client.table("armada-test")
        put = await table.put("foo", "bar", prev_kv=True)
        resp = await table.get("foo")
        print(resp.kvs[0].key, resp.kvs[0].value, resp.header.revision)


asyncio.run(main())
```

Keys and values are `str` (UTF-8) or `bytes` on the way in and `bytes` on the way out. Every call takes an optional
`timeout` in seconds; a failed RPC raises `grpc.aio.AioRpcError` unchanged, so check `err.code()`.

`Client(...)` does not connect until the first call. `await armadakv.connect(endpoint)` creates the client and waits
(`initial_connection_timeout`, 30 s by default) until a connection is ready, raising `TimeoutError` with the last
connection state otherwise. Use either as an async context manager, or call `await client.close()`.

### Connecting

The transport follows the endpoint scheme, as in the other SDKs:

| Endpoint | Transport |
|---|---|
| `http://host:port` | plaintext |
| `https://host:port` | TLS, verified against the system roots or the `TLSConfig` |
| `host:port` | TLS only when `tls=` is given |
| `unix:path`, `unixs:path`, `dns:///host:port`, ... | `unixs:` is TLS, the rest like `host:port` |

```python
client = armadakv.Client(
    ["https://armada-1:8443", "https://armada-2:8443"],
    tls=armadakv.TLSConfig.from_files(ca_file="/etc/armada/ca.pem"),
)
```

- `TLSConfig` takes PEM bytes (`root_certificates`, `certificate_chain` and `private_key` for mutual TLS) or reads
  them with `TLSConfig.from_files(...)`; `server_name` overrides the name the certificate is verified against.
  There is no option to skip certificate verification: trust the server's CA instead.
- With several endpoints the client keeps one channel per endpoint, rotates over them and moves a retried read to the
  next one. `client.set_endpoints(...)` replaces them, `await client.sync()` replaces them by the cluster membership,
  and `auto_sync_interval=` does that periodically.
- `armadakv.connect(..., reject_old_cluster=True)` fails with `OldClusterError` when a server is older than 0.5.
- Other options: `max_send_message_size` (default 2 MiB), `max_receive_message_size` (default unlimited),
  `keepalive_time` / `keepalive_timeout` / `keepalive_permit_without_stream`, `wait_for_ready` (queue calls while the
  endpoint is down instead of failing at once; combine with `timeout=`) and raw `channel_options`.
- Snappy compression, which the Go and Java SDKs use by default, is not available in `grpcio`: messages go
  uncompressed.

### Retries

Reads (`get`, `iterate` until its first chunk, `member_list`, `list_tables`) are retried on `UNAVAILABLE`, on the
next endpoint, with exponential backoff: `RetryConfig(max_attempts=4, delay=0.05, max_delay=1.0, max_duration=None)`
is the default, `RetryConfig.NO_RETRY` disables it. Writes (`put`, `delete`, transactions, `create_table`,
`delete_table`) are never retried by the SDK, since a failed attempt may have been applied.

### Tables API token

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

Like `arctl --token`, the token is only sent over TLS. Constructing a client (or calling `set_endpoints`) whose
connection would be plaintext (an `http://` endpoint, or an endpoint without a scheme and without `tls=`) raises
`TokenRequiresTLSError`.

### Reads and deletes

`get` and `iterate` always read the latest revision and return keys in key order. Select the range with `range_end=`,
`prefix=True` or `from_key=True` (with an empty key, `from_key=True` reads the whole table), and filter with `limit`,
`serializable`, `keys_only`, `count_only` and the inclusive revision bounds `min_mod_revision`, `max_mod_revision`,
`min_create_revision` and `max_create_revision` (0 is unbounded; readers use `min_mod_revision=watermark + 1` to fetch
only keys changed since a previous read, live keys only). `GetResponse.more` is set when the range holds more keys than
were returned. The server has no historical reads, so a read with a non-zero `revision=` raises
`ReadRevisionUnsupportedError` instead of silently returning the latest data.

`iterate` streams large ranges and stops after the first stream error, which it raises once:

```python
async for resp in table.iterate("foo/", prefix=True):
    for kv in resp.kvs:
        print(kv.key, kv.value)
```

Close the iterator (`contextlib.aclosing`) when you leave it early.

`DeleteResponse.deleted` is only filled in when the request sets `count=True` or `prev_kv=True`; otherwise it is 0 even
when keys were deleted.

### Watch

`watch` streams changes until you close it, cancel the task, or the watch fails. It resumes on a new stream after
`UNAVAILABLE` or a lost connection without skipping or repeating events, and delivers only complete revisions.

```python
async with contextlib.aclosing(table.watch("foo/", prefix=True, prev_kv=True)) as watch:
    async for resp in watch:
        for ev in resp.events:
            print(ev.type.name, ev.kv.key, ev.kv.mod_revision)
```

`start_revision=` replays history (without it only later changes are delivered), `progress_notify=True` also yields
event-less responses (`resp.is_progress_notify`), and `filter_put` / `filter_delete` drop one kind of event. The watch
ends with `CompactedError` (`compact_revision`) when the start revision is no longer available, and with
`WatchCanceledError` (`reason`) when the server cancels or refuses it, for example for an unknown table.

### Transactions

A transaction applies the `then` operations if every `if_` compare holds and the `else_` operations otherwise.
A `Cmp` compares the stored field of a key (left) to the operand (right); a missing key has revision 0.

```python
from armadakv import Cmp, Op

resp = await (
    table.txn()
    .if_(Cmp.create_revision("lock").eq(0))  # insert if absent
    .then(Op.put("lock", "me"))
    .else_(Op.get("lock"))
    .commit()
)
print(resp.succeeded, resp.responses)

# compare-and-swap
(kv,) = (await table.get("counter")).kvs
await table.txn().if_(Cmp.mod_revision("counter").eq(kv.mod_revision)).then(Op.put("counter", "2")).commit()
```

- `Cmp.value(key)`, `Cmp.create_revision(key)` and `Cmp.mod_revision(key)` start a compare; `.eq`, `.ne`, `.gt`, `.lt`
  set the operator and operand (a string for values, an `int` revision otherwise); `.with_range(end)` and
  `.with_prefix()` compare every live key of a range.
- A bare `Cmp.value(key)` is an existence check: it holds when the key (or at least one key of the range) exists.
- Transactions may nest gets, puts and deletes (`Op.get`, `Op.put`, `Op.delete`); `then` / `else_` responses come back
  in order as `GetResponse`, `PutResponse` and `DeleteResponse`.
- Operations can also be built ahead of time and run with `await client.do(table, op)`.

### Cluster and tables

```python
members = await client.member_list()          # members[i].name, .client_urls, ...
status = await client.status("http://127.0.0.1:8443")
await client.create_table("t")
tables = await client.list_tables()
await client.delete_table("t")
```

## Development

```bash
make generate-python-proto   # regenerate src/armadakv/_proto (pinned grpcio-tools)
make check-python            # ruff, mypy and pytest in python/.venv
```

or directly, from this directory:

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest tests
```

The shared conformance scenarios in `../conformance/fixtures/core-sdk.json` run in `tests/test_conformance.py` against
an in-process fake gRPC server. The black-box scenarios in `../conformance/fixtures/blackbox-core.json` run against a
real Armada container (`tests/test_blackbox.py`, requires Docker) only with `ARMADA_BLACKBOX=1`; `ARMADA_IMAGE` and
`ARMADA_IMAGE_PLATFORM` override the image and its platform.
