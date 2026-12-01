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

## Required behavior areas

1. request and response mapping stays faithful to the vendored protobuf contract,
2. unary request defaults behave consistently across languages,
3. transaction success and failure branches preserve request and response ordering,
4. conformance scenarios are defined in shared fixtures and consumed by each language harness,
5. `KV.Range` (get and iterate) exposes the `min_mod_revision`, `max_mod_revision`,
   `min_create_revision` and `max_create_revision` filters as options; each bound is
   inclusive and 0 means unbounded. Readers use `min_mod_revision = watermark + 1` to
   fetch only keys changed since a previous read (live keys only; deletes are not
   reported),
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

Watch fixture scenarios script the fake server per stream: `streams[i].responses` are sent
in order on the i-th stream, then the stream ends with the gRPC code in `streams[i].error`,
or stays open until the client closes it when no error is given. `expectedRequests[i]` is the
create request expected on the i-th stream, `expectedResponses` the responses the SDK
delivers in order, and `expectedError` the error that ends the watch, if any.

## Current fixture source

`conformance/fixtures/core-sdk.json` is the shared fixture source for the Go and JVM core harnesses.
