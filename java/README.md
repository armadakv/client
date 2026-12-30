# Armada Java client

The Java client for Armada.

- Coordinates: `io.armadakv:armada-java-core`; the other modules are listed under [Modules](#modules)
- Requires: Java 17 or newer

The protobuf stubs in `armada-java-grpc` are generated from the contract vendored in `../api/proto` during the Gradle
build. The wire package keeps its legacy `regatta.v1` name for compatibility.

## Install

Releases are on Maven Central; snapshots of `main` are on GitHub Packages (see
[docs/releasing.md](../docs/releasing.md)).

```kotlin
dependencies {
    implementation("io.armadakv:armada-java-core:VERSION")
}
```

```xml
<dependency>
    <groupId>io.armadakv</groupId>
    <artifactId>armada-java-core</artifactId>
    <version>VERSION</version>
</dependency>
```

## Example

```java
try (Client client = Client.builder().target("http://127.0.0.1:8443").build()) {
    client.getTablesClient().createTable("armada-test");

    KV kv = client.getKVClient();
    ByteSequence table = ByteSequence.fromUtf8String("armada-test");
    kv.put(table, ByteSequence.fromUtf8String("foo"), ByteSequence.fromUtf8String("bar"));

    GetResponse resp = kv.get(table, ByteSequence.fromUtf8String("foo"));
    KeyValue first = resp.kvs().get(0);
    System.out.println(first.key() + " " + first.value() + " " + resp.header().getRevision());
}
```

Calls block. `GetOption`, `PutOption`, `DeleteOption`, `TxnOption` and `TableOption` take a `withTimeout` deadline.

## Connecting

The transport follows the target scheme:

| Target | Transport |
|---|---|
| `http://host:port` | plaintext |
| `https://host:port`, `ip://host1:8443,host2:8443` and other targets | TLS |

- `ClientBuilder.negotiationType(...)` overrides the scheme, for example `NegotiationType.PLAINTEXT` for a plaintext
  `ip://` target.
- `ClientBuilder.sslFactory(...)` sets the trust and key material as an
  [sslcontext-kickstart](https://github.com/Hakky54/sslcontext-kickstart) `SSLFactory`; it applies whenever the
  connection negotiates TLS.
- An `SSLFactory` with unsafe trust material skips verification of the server certificate, for development servers
  with a self-signed certificate. The connection is then open to man-in-the-middle attacks.

```java
Client client = Client.builder()
        .target("https://127.0.0.1:8443")
        .sslFactory(SSLFactory.builder().withUnsafeTrustMaterial().withUnsafeHostnameVerifier().build())
        .build();
```

## Retries

`ClientBuilder.retry(RetryConfig)` configures retries: `RetryConfig.DEFAULT` retries four times, backing off from
50 ms to 1 s, and `RetryConfig.NO_RETRY` disables them. Reads (`get`, read-only transactions, `memberList`,
`listTables`) are retried on `UNAVAILABLE`, serializable reads on any error. Writes (`put`, `delete`, transactions
that write, `createTable`, `deleteTable`) are never retried, since a failed attempt may have been applied.

## Tables API token

An Armada server started with `--tables.token=<token>` requires the token for the Tables API (`createTable`,
`deleteTable`, `listTables`). `ClientBuilder.token(...)` sends it as `authorization: Bearer <token>` metadata with
every RPC; the KV, Watch and Cluster APIs ignore it. A `null` or empty token sends nothing.

```java
Client client = Client.builder()
        .target("https://armada.example.com:8443")
        .token(System.getenv("ARMADA_TABLES_TOKEN"))
        .build();
```

Like `arctl --token`, the token is only sent over TLS. `build()` throws `IllegalStateException` when the connection
would be plaintext (an `http://` target, or an explicit plaintext negotiation type), and a call over a connection that
is not secure fails with `UNAUTHENTICATED` without sending the token.

## Reads and deletes

`KV.get` and `KV.iterate` always read the latest revision and return keys in key order. `GetOption` selects the range
(`withRange`, `isPrefix`) and filters it (`withLimit`, `withSerializable`, `withKeysOnly`, `withCountOnly` and the
inclusive revision bounds `withMinModRevision`, `withMaxModRevision`, `withMinCreateRevision` and
`withMaxCreateRevision`; 0 is unbounded, and `withMinModRevision(watermark + 1)` fetches only the keys changed since a
previous read). There is no read revision option, since the server has no historical reads.

A single `KV.get` response is capped at 4 MiB. `GetResponse.more()` is `true` when the range holds more keys than were
returned; continue from the key after the last one returned, or use `KV.iterate`, which returns the range as a
`Stream<GetResponse>` of chunks and throws `StatusRuntimeException` when the stream fails.

`DeleteResponse.deleted()` is only filled in when the request sets `DeleteOption.withCount(true)` or
`withPrevKV(true)`; otherwise it is 0 even when keys were deleted.

## Watch

`Watch.watch` returns a `Watcher`, a blocking iterator of changes, which ends when it is closed or the watch fails.
It resumes on a new stream after a transient failure, without skipping or repeating events, and delivers only
complete revisions.

```java
WatchOption option = WatchOption.builder().isPrefix(true).withPrevKV().build();
try (Watch.Watcher watcher = client.getWatchClient().watch(table, ByteSequence.fromUtf8String("foo/"), option)) {
    while (watcher.hasNext()) {
        for (WatchEvent ev : watcher.next().events()) {
            System.out.println(ev.type() + " " + ev.kv().key() + " " + ev.kv().modRevision());
        }
    }
}
```

`withStartRevision(rev)` replays changes from `rev` (without it only later changes are delivered),
`withProgressNotify()` also delivers responses without events (`WatchResponse.isProgressNotify()`), and `withNoPut()`
/ `withNoDelete()` drop one kind of event. The watcher throws `CompactedException` (`getCompactRevision()`) when the
start revision is no longer available, and `WatchException` (`getCancelReason()`) when the server cancels or refuses
the watch.

## Transactions

A transaction applies the `Then` operations if every `If` comparison holds and the `Else` operations otherwise.
A `Cmp` compares the stored field of a key (left) to the operand of its `CmpTarget` (right); a missing key has
revision 0.

```java
KV kv = client.getKVClient();
ByteSequence table = ByteSequence.fromUtf8String("armada-test");
ByteSequence key = ByteSequence.fromUtf8String("foo");

// Insert only if the key does not exist.
kv.txn(table)
        .If(new Cmp(key, Cmp.Op.EQUAL, CmpTarget.createRevision(0)))
        .Then(Op.put(key, ByteSequence.fromUtf8String("bar"), PutOption.DEFAULT))
        .commit();

// Compare-and-swap: write only if the key has not changed since it was read.
long revision = kv.get(table, key).kvs().get(0).modRevision();
TxnResponse swapped = kv.txn(table)
        .If(new Cmp(key, Cmp.Op.EQUAL, CmpTarget.modRevision(revision)))
        .Then(Op.put(key, ByteSequence.fromUtf8String("baz"), PutOption.DEFAULT))
        .commit();

// Existence checks for a key and for any key under a prefix.
ByteSequence prefix = ByteSequence.fromUtf8String("foo/");
kv.txn(table).If(Cmp.exists(key)).commit();
kv.txn(table).If(Cmp.exists(prefix, OptionsUtil.prefixEndOf(prefix))).commit();
```

- `CmpTarget.value(bytes)`, `CmpTarget.createRevision(long)` and `CmpTarget.modRevision(long)` are the operands;
  `Cmp.Op` is `EQUAL`, `NOT_EQUAL`, `GREATER` or `LESS`.
- `Cmp.exists(key)` is an existence check: it holds when the key, or at least one key of the range, exists.
- `new Cmp(key, rangeEnd, op, target)` compares every live key in `[key, rangeEnd)` and holds only if each matches;
  pass `OptionsUtil.prefixEndOf(prefix)` as the range end for a prefix. An empty range compares revisions against 0,
  and value comparisons and existence checks on it fail.
- `TxnResponse.succeeded()` reports which branch ran.

## Modules

- [`armada-java-core`](armada-java-core): the client
- [`armada-java-spring-data`](armada-java-spring-data): Spring Data KeyValue support
- [`armada-java-test`](armada-java-test): JUnit and Testcontainers helpers for tests against Armada
- [`armada-java-grpc`](armada-java-grpc): the generated gRPC stubs

## Development

```bash
make check-java                            # Gradle checks and tests (from the repository root)
./java/gradlew -p java test                # the tests alone
```

The shared conformance scenarios in `../conformance/fixtures/core-sdk.json` run in `CoreConformanceTest` against an
in-process fake server. The black-box scenarios in `../conformance/fixtures/blackbox-core.json` run against real
Armada containers (`CoreBlackboxConformanceTest`, `CoreBlackboxTlsTest`, requires Docker) only with
`ARMADA_BLACKBOX=1`:

```bash
ARMADA_BLACKBOX=1 ./java/gradlew -p java test
```
