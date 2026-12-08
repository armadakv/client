# Armada Go client

This directory contains the migrated Go SDK for the Armada client monorepo.

- import path: `github.com/armadakv/client/go`
- package name: `client`
- plugin modules: `github.com/armadakv/client/go/plugin/...`

The Go surface now uses Armada naming. The main remaining legacy identifier is the wire-level `regatta.v1` protobuf package, which stays in place for protocol compatibility.

Checked-in Go protobuf sources in `internal/proto/` are generated from the shared vendored contract under `../api/proto`.

## Example use

```go
package main

import (
	"context"
	"fmt"
	"time"

	client "github.com/armadakv/client/go"
)

func main() {
	// Create Armada client
	c, err := client.New(
		client.WithEndpoints("127.0.0.1:8443"),
		client.WithLogger(client.PrintLogger{}),
		client.WithSecureConfig(&client.SecureConfig{
			InsecureSkipVerify: true, // Skip verification of self-signed certificate
		}),
	)
	if err != nil {
		panic(err)
	}

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second) // Provide operation timeout
	defer cancel()
	
	put, err := c.Table("armada-test").Put(ctx, "foo", "bar")
	if err != nil {
		panic(err)
	}
	fmt.Printf("%+v\n", put)
}
```

### Connecting

- `client.WithSecureConfig(&client.SecureConfig{...})` builds TLS from certificate, key and CA files. `client.New`
  returns an error if a file cannot be read or parsed.
- `client.WithTLSConfig(tlsConfig)` passes a ready `*tls.Config` instead. `WithSecureConfig` and `WithTLSConfig`
  replace each other; the last one passed wins.
- `client.WithInitialConnectionTimeout(d)` makes `client.New` wait up to `d` for the connection to become ready. If
  it does not, `New` fails with an error that wraps `context.DeadlineExceeded` and names the last connection state.
  Without it, `New` returns immediately and connects in the background. The wait only applies to `New`: connections
  made later, such as for `Cluster.Status`, are bounded by the calling operation's context.

When a request fails because its context expired or was canceled, the error wraps `context.DeadlineExceeded` or
`context.Canceled` (check with `errors.Is`) and keeps gRPC's message, for example the last connection or TLS error.

```go
c, err := client.New(
	client.WithEndpoints("127.0.0.1:8443"),
	client.WithTLSConfig(&tls.Config{MinVersion: tls.VersionTLS12, RootCAs: pool}),
	client.WithInitialConnectionTimeout(5*time.Second),
)
if errors.Is(err, context.DeadlineExceeded) {
	// the server was not reachable within 5 seconds; err says why
}
```

### Tables API token

An Armada server started with `--tables.token=<token>` requires the token for the Tables API (`CreateTable`,
`DeleteTable`, `ListTables`). `client.WithToken` sends it as `authorization: Bearer <token>` metadata with every
RPC; the KV, Watch and Cluster APIs ignore it.

```go
c, err := client.New(
	client.WithEndpoints("https://armada.example.com:8443"),
	client.WithSecureConfig(&client.SecureConfig{Cacert: "/etc/armada/ca.pem"}),
	client.WithToken(os.Getenv("ARMADA_TABLES_TOKEN")),
)
```

Like `arctl --token`, the token is only sent over TLS. `New` fails with `client.ErrTokenRequiresTLS` when the
connection would be plaintext: an `http://` endpoint, or an endpoint without a scheme and without
`WithSecureConfig` or `WithTLSConfig`. Configure TLS through either of them; a plaintext transport passed with
`WithDialOptions` makes gRPC itself refuse to send the token.

### Reads and deletes

`Get` and `Iterate` always read the latest revision; keys are returned in key order. The server has no historical
reads, so `client.WithRev` is only accepted by `Watch` (as the start revision): `Get`, `Iterate` and transaction
`OpGet` operations with a nonzero `WithRev` fail with `client.ErrReadRevisionUnsupported`.

`Iterate` stops after the first stream error, which it yields once:

```go
it, err := c.Table("armada-test").Iterate(ctx, "foo/", client.WithPrefix())
if err != nil {
	panic(err)
}
for resp, err := range it {
	if err != nil {
		panic(err) // the iteration ends after an error even if the loop continues
	}
	for _, kv := range resp.Kvs {
		fmt.Println(string(kv.Key), string(kv.Value))
	}
}
```

`DeleteResponse.Deleted` is only filled in when the request sets `client.WithCount()` or `client.WithPrevKV()`;
otherwise it is 0 even when keys were deleted.

### Watch

`Watch` streams changes until the loop breaks, the context ends, or the watch fails. It resumes on another
node after transient failures without skipping or repeating events.

```go
for resp, err := range c.Table("armada-test").Watch(ctx, "foo/", client.WithPrefix(), client.WithPrevKV()) {
	if err != nil {
		panic(err) // errors.Is(err, client.ErrCompacted) when the start revision is no longer available
	}
	for _, ev := range resp.Events {
		fmt.Println(ev.Type, string(ev.Kv.Key), ev.Kv.ModRevision)
	}
}
```

Hooks implementing `client.HookWatch` see every watch, like `client.HookKVOpDo` does for KV calls.

### Transactions

`Txn` applies the `Then` operations if every `If` comparison holds and the `Else` operations otherwise.
Comparisons are built with `client.Value`, `client.CreateRevision` or `client.ModRevision` and completed with
`client.Compare(cmp, op, operand)`, where `op` is `"="`, `"!="`, `">"` or `"<"`. The stored field is the left-hand
side; a missing key has revision 0.

```go
table := c.Table("armada-test")

// Insert only if the key does not exist.
resp, err := table.Txn(ctx).
	If(client.Compare(client.CreateRevision("foo"), "=", 0)).
	Then(client.OpPut("foo", "bar")).
	Commit()

// Compare-and-swap: write only if the key has not changed since it was read.
get, err := table.Get(ctx, "foo")
resp, err = table.Txn(ctx).
	If(client.Compare(client.ModRevision("foo"), "=", get.Kvs[0].ModRevision)).
	Then(client.OpPut("foo", "baz")).
	Commit()

// Existence checks: client.Value without Compare holds if the key, or any key in the range, exists.
resp, err = table.Txn(ctx).If(client.Value("foo")).Commit()
resp, err = table.Txn(ctx).If(client.Value("foo/").WithPrefix()).Commit()
```

`WithRange(end)` and `WithPrefix()` make a comparison hold only if it holds for every live key in the range; an
empty range compares revisions against 0, and value comparisons and existence checks on it fail.
`resp.Succeeded` reports which branch ran.

## Local checks

```bash
make -C go check
```

Additional functionality like Prometheus metrics and OpenTelemetry tracing is provided under `plugin/`.
