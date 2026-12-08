# Armada Java client

This directory contains the migrated JVM SDK for the Armada client monorepo.

The JVM build now uses Armada naming throughout:

- `armada-java-grpc`
- `armada-java-core`
- `armada-java-spring-data`
- `armada-java-test`

The published coordinates are now rooted at `io.armadakv`, with `armada-java-*` artifact names for the JVM modules. The hand-written Java sources live under `io.armadakv.*`, while generated protobuf stubs follow the upstream `armada.v1`/`regatta.v1` contract shape from `api/proto`.

## Tables API token

An Armada server started with `--tables.token=<token>` requires the token for the Tables API (`createTable`,
`deleteTable`, `listTables`). `ClientBuilder.token(...)` sends it as `authorization: Bearer <token>` metadata with
every call; the KV, Watch and Cluster APIs ignore it.

```java
Client client = Client.builder()
        .target("https://armada.example.com:8443")
        .negotiationType(NegotiationType.TLS)
        .token(System.getenv("ARMADA_TABLES_TOKEN"))
        .build();
```

Like `arctl --token`, the token is only sent over TLS: `build()` throws `IllegalStateException` when the negotiation
type is plaintext, and a call over a connection that is not secure fails with `UNAUTHENTICATED` without sending the
token. A `null` or empty token sends nothing.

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

```bash
./java/gradlew check -x test
./java/gradlew test
```
