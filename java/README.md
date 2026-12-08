# Armada Java client

This directory contains the migrated JVM SDK for the Armada client monorepo.

The JVM build now uses Armada naming throughout:

- `armada-java-grpc`
- `armada-java-core`
- `armada-java-spring-data`
- `armada-java-test`

The published coordinates are now rooted at `io.armadakv`, with `armada-java-*` artifact names for the JVM modules. The hand-written Java sources live under `io.armadakv.*`, while generated protobuf stubs follow the upstream `armada.v1`/`regatta.v1` contract shape from `api/proto`.

## Connecting

```java
Client client = Client.builder()
        .target("https://armada.example.com:8443")
        .build();
```

The negotiation type follows the target scheme: an `http://` target connects in plaintext, every other target
(`https://`, `ip://host1:8443,host2:8443`, ...) negotiates TLS. `ClientBuilder.negotiationType(...)` overrides it,
for example `NegotiationType.PLAINTEXT` for a plaintext `ip://` target. `ClientBuilder.sslFactory(...)` configures
the TLS trust and key material and applies whenever the connection negotiates TLS.

## Tables API token

An Armada server started with `--tables.token=<token>` requires the token for the Tables API (`createTable`,
`deleteTable`, `listTables`). `ClientBuilder.token(...)` sends it as `authorization: Bearer <token>` metadata with
every call; the KV, Watch and Cluster APIs ignore it.

```java
Client client = Client.builder()
        .target("https://armada.example.com:8443")
        .token(System.getenv("ARMADA_TABLES_TOKEN"))
        .build();
```

Like `arctl --token`, the token is only sent over TLS: `build()` throws `IllegalStateException` when the connection
would be plaintext (an `http://` target, or an explicit plaintext negotiation type), and a call over a connection that
is not secure fails with `UNAUTHENTICATED` without sending the token. A `null` or empty token sends nothing.

## Reads

`KV.get` returns at most `GetOption.withLimit` keys (0 means no limit) and a single response is capped at ~4MiB.
`GetResponse.more()` is `true` when the range holds more keys than were returned; continue the read from the key
after the last one returned, or use `KV.iterate`.

## Transactions

`KV.txn(table)` applies the `Then` operations if every `If` predicate holds and the `Else` operations otherwise.
A `Cmp` compares the stored field of a key (left) to the operand of its `CmpTarget` (right):
`CmpTarget.value(bytes)`, `CmpTarget.createRevision(long)` or `CmpTarget.modRevision(long)`. A missing key has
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

`new Cmp(key, rangeEnd, op, target)` compares every live key in `[key, rangeEnd)` and holds only if each matches; pass
`OptionsUtil.prefixEndOf(prefix)` as the range end for a prefix. An empty range compares revisions against 0, and
value comparisons and existence checks on it fail. `TxnResponse.succeeded()` reports which branch ran.

## Local checks

Run these from the repository root (or drop `-p java` inside `java/`):

```bash
./java/gradlew -p java check -x test
./java/gradlew -p java test
```

The black-box conformance suites (`CoreBlackboxConformanceTest`, `CoreBlackboxTlsTest`) start Armada containers and are
skipped unless `ARMADA_BLACKBOX=1` is set and Docker is available. `make conformance-blackbox` sets the flag:

```bash
ARMADA_BLACKBOX=1 ./java/gradlew -p java test
```
