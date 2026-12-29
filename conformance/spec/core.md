# Core conformance specification

This specification captures the shared behavior every Armada core SDK must implement.

The suite is intentionally limited to the language-agnostic core client surface. It excludes symbiotic or framework-specific integrations such as Spring Data.

## Covered shared core surface

- `KV.Range`
- `KV.Put`
- `KV.DeleteRange`
- `KV.Txn`
- `Watch.Watch`
- `Cluster.MemberList`

## Deferred surface

- `Cluster.Status` once every core SDK exposes it consistently.

## Connection

- Transport security follows the target scheme: an `http://` target connects in plaintext and
  an `https://` target uses TLS, without further configuration. The JVM SDK lets
  `ClientBuilder.negotiationType` override the scheme; the Go SDK always drops TLS for `http://`.
  Targets with other schemes keep the SDK's own default (Go: TLS only when a TLS config is set,
  JVM: TLS, e.g. for `ip://`).

## Required behavior areas

1. request and response mapping stays faithful to the vendored protobuf contract,
2. unary request defaults behave consistently across languages,
3. transaction success and failure branches preserve request and response ordering,
4. conformance scenarios are defined in shared fixtures and consumed by each language harness,
5. `KV.Range` (get and iterate) exposes the `min_mod_revision`, `max_mod_revision`,
   `min_create_revision` and `max_create_revision` filters as options; each bound is
   inclusive and 0 means unbounded. Readers use `min_mod_revision = watermark + 1` to
   fetch only keys changed since a previous read (live keys only; deletes are not
   reported). Every `KV.Range` response exposes `more`, set when the range holds more keys
   than were returned (for example because of `limit`). The server has no historical
   reads: `KV.Range` always reads the latest revision, so an SDK must reject a read
   revision (such as Go's `WithRev` on Get, Iterate or a transaction Get) instead of
   silently ignoring it. An iterate stream ends at its first error; the SDK reports that
   error once and reads no further,
6. `Watch.Watch` maps key, range end, start revision, `prev_kv`, `progress_notify` and
   the `NOPUT`/`NODELETE` filters to one `WatchCreateRequest` per stream, always with
   `fragment` set. The SDK:
   - reassembles fragments and delivers a revision only once the part with `fragment`
     unset arrives, never a partial revision;
   - delivers a response without events that is neither `created` nor `canceled` as a
     progress notification, and never delivers the `created` acknowledgement;
   - resumes on a new stream after `UNAVAILABLE` or a lost connection, with
     `start_revision` set to the revision after the last complete revision delivered, after
     the last progress notification's `header.revision`, or, for a watch without a start
     revision that has received nothing, after the `created` response's `header.revision`;
     no event is delivered twice or skipped;
   - ends the watch with a compacted error carrying `compact_revision` when it is set on a
     cancellation, and otherwise with a canceled error carrying `cancel_reason`, including a
     canceled reply to the create request.
7. `KV.Txn` compares map to one `Compare` each, with `key`, `range_end` and `result` set
   and `target` matching the `target_union` the SDK sets:
   - a value compare sets `target = VALUE` and `value`;
   - a creation revision compare sets `target = CREATE` and `create_revision`, and a
     modification revision compare sets `target = MOD` and `mod_revision`, including when
     the revision is 0;
   - an existence check sets `target = VALUE` and leaves `target_union` unset; it holds when
     the key, or at least one live key in `[key, range_end)`, exists;
   - range and prefix compares set `range_end` the same way `KV.Range` does.
8. A `Get` inside `KV.Txn` maps to the same `RequestOp.Range` fields as `KV.Range`: key, range end,
   `limit`, `keys_only`, `count_only` and the four revision filters (item 5). The server validates and
   applies the filters in a transaction exactly as in a plain range read, so an SDK must not drop them.
   The `txnGetRevisionFilters` fixture covers this. A read revision is rejected in a transaction Get
   like in any other read (item 5).
9. `KV.DeleteRange` returns `deleted` only when the request sets `count` or `prev_kv`;
   otherwise the server reports 0 even when keys were deleted.

   The server compares the stored field (left) to the operand (right). A missing key has
   creation and modification revision 0, so `CREATE = 0` is insert-if-absent, `CREATE > 0`
   requires the key to exist, and `MOD = <mod_revision from a previous read>` is a
   compare-and-swap that fails once the key has been written again. A range compare holds only
   if it holds for every live key in the range; an empty range evaluates a revision compare once
   against 0 and fails a value compare or existence check.

Watch fixture scenarios script the fake server per stream: `streams[i].responses` are sent
in order on the i-th stream, then the stream ends with the gRPC code in `streams[i].error`,
or stays open until the client closes it when no error is given. `expectedRequests[i]` is the
create request expected on the i-th stream, `expectedResponses` the responses the SDK
delivers in order, and `expectedError` the error that ends the watch, if any.

The `txnCompareTargets` fixture lists compares by `target` (`VALUE`, `CREATE`, `MOD`, or
`EXISTS` for the existence check), `result`, operand (`value` or `revision`) and `rangeEnd` or
`prefix`; `expected` is the `Compare` each SDK must send, with `targetUnion` naming the set
`target_union` field (`none` when unset).

## Authentication

An Armada server started with `--tables.token=<token>` requires gRPC metadata
`authorization: Bearer <token>` on every `regatta.v1.Tables` call (`Create`, `Delete`, `List`) and
answers `UNAUTHENTICATED` otherwise; the KV, Watch and Cluster services do not check it. Each SDK
takes an optional token (Go: `client.WithToken`, JVM: `ClientBuilder.token`) and then:

- sends `authorization: Bearer <token>` with every RPC, and nothing when no or an empty token is set;
- sends the token only over TLS, like `arctl --token`: creating a client whose connection would be
  plaintext fails (Go: `ErrTokenRequiresTLS` from `New`, JVM: `IllegalStateException` from
  `build()`), and a call over a connection that is not secure fails without sending the token.

## Black-box scenarios

`conformance/fixtures/blackbox-core.json` drives the Go, JVM, Python and Rust suites against a real Armada
server (`make conformance-blackbox`). The transaction compare scenarios check, against the
server's evaluation:

- `txnInsertIfAbsent`: a put under `CREATE = 0` succeeds for a missing key, and the same
  transaction then fails without overwriting the value;
- `txnCompareAndSwap`: a put under `MOD = <mod_revision read before>` succeeds once, and a second
  put under the now stale revision fails;
- `txnCreateRevisionExists`: `CREATE > 0` holds for an existing key and not for a missing one;
- `txnRangeRevision`: prefix compares hold only if every key matches (`MOD < watermark + 1` holds,
  `MOD < watermark` does not, where the watermark is the highest mod revision under the prefix),
  and an empty prefix compares as revision 0;
- `txnRevisionFilters`: a transaction Get under each of the four revision filters returns the same keys as
  the plain Get of `revisionFilters`;
- `txnExists`: the existence check holds for an existing key and a prefix with keys, and not for a
  missing key or an empty prefix.
- `tablesToken`: against a second server with a TLS API and `--tables.token=<token>`, a client with
  the token creates and lists tables, a client without it or with a wrong one gets `UNAUTHENTICATED`
  from `ListTables`, and KV calls work without a token.

## Current fixture source

`conformance/fixtures/core-sdk.json` is the shared fixture source for the Go, JVM, Python and Rust core harnesses.
