# Armada Go client

The Go client for Armada.

- Module: `github.com/armadakv/client/go` (package `client`)
- Requires: Go 1.26 or newer
- Plugins: `github.com/armadakv/client/go/plugin/...`, see [Hooks and plugins](#hooks-and-plugins)

The protobuf stubs in `internal/proto/` are generated from the contract vendored in `../api/proto`
(`make generate-go-proto`). The wire package keeps its legacy `regatta.v1` name for compatibility.

## Install

```bash
go get github.com/armadakv/client/go
```

## Example

```go
package main

import (
	"context"
	"fmt"
	"time"

	client "github.com/armadakv/client/go"
)

func main() {
	c, err := client.New(client.WithEndpoints("http://127.0.0.1:8443"))
	if err != nil {
		panic(err)
	}
	defer c.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	if _, err := c.CreateTable(ctx, "armada-test"); err != nil {
		panic(err)
	}
	table := c.Table("armada-test")
	if _, err := table.Put(ctx, "foo", "bar"); err != nil {
		panic(err)
	}
	resp, err := table.Get(ctx, "foo")
	if err != nil {
		panic(err)
	}
	fmt.Println(string(resp.Kvs[0].Key), string(resp.Kvs[0].Value), resp.Header.Revision)
}
```

Every call takes a `context.Context` that bounds it.

## Connecting

The transport follows the endpoint scheme:

| Endpoint | Transport |
|---|---|
| `http://host:port` | plaintext |
| `https://host:port` | TLS, verified against the system roots unless TLS is configured |
| `host:port` | TLS only when TLS is configured |
| `unix://path`, `unixs://path` | `unixs://` is TLS, `unix://` behaves like `host:port` |

- `client.WithSecureConfig(&client.SecureConfig{...})` builds TLS from PEM files: `Cacert`, `Cert` and `Key`
  (mutual TLS), and `ServerName`, which overrides the name the certificate is verified against. `client.New` returns
  an error if a file cannot be read or parsed.
- `client.WithTLSConfig(tlsConfig)` passes a ready `*tls.Config` instead. `WithSecureConfig` and `WithTLSConfig`
  replace each other; the last one passed wins.
- `SecureConfig{InsecureSkipVerify: true}` skips verification of the server certificate, for development servers
  with a self-signed certificate. The connection is then open to man-in-the-middle attacks.
- With several endpoints, calls are balanced across them. `Client.SetEndpoints` replaces them, `Client.Sync` replaces
  them with the client URLs of the cluster members, and `client.WithAutoSyncInterval(d)` does that periodically.
- `client.WithInitialConnectionTimeout(d)` makes `client.New` wait up to `d` for a connection. If none becomes ready,
  `New` fails with an error that wraps `context.DeadlineExceeded` and names the last connection state. Without it,
  `New` returns immediately and connects in the background. The wait only applies to `New`: connections made later,
  such as for `Cluster.Status`, are bounded by the call's context.

When a call fails because its context expired or was canceled, the error wraps `context.DeadlineExceeded` or
`context.Canceled` (check with `errors.Is`) and keeps gRPC's message, such as the last connection or TLS error.

```go
c, err := client.New(
	client.WithEndpoints("https://armada.example.com:8443"),
	client.WithSecureConfig(&client.SecureConfig{Cacert: "/etc/armada/ca.pem"}),
	client.WithInitialConnectionTimeout(5*time.Second),
)
if errors.Is(err, context.DeadlineExceeded) {
	// the server was not reachable within 5 seconds; err says why
}
```

## Retries

Reads (`Get`, `Iterate` until its first chunk, `MemberList`, `Status`, `ListTables`) are retried on `UNAVAILABLE`, up
to 10 attempts (5 for `Iterate`), waiting 25 ms after each round over a quorum of the endpoints. Writes (`Put`,
`Delete`, transactions, `CreateTable`, `DeleteTable`) are retried only while no connection is available, so a write
is never applied twice. The retry settings are not configurable.

## Tables API token

An Armada server started with `--tables.token=<token>` requires the token for the Tables API (`CreateTable`,
`DeleteTable`, `ListTables`). `client.WithToken` sends it as `authorization: Bearer <token>` metadata with every RPC;
the KV, Watch and Cluster APIs ignore it. An empty token sends nothing.

```go
c, err := client.New(
	client.WithEndpoints("https://armada.example.com:8443"),
	client.WithSecureConfig(&client.SecureConfig{Cacert: "/etc/armada/ca.pem"}),
	client.WithToken(os.Getenv("ARMADA_TABLES_TOKEN")),
)
```

Like `arctl --token`, the token is only sent over TLS. `New` fails with `client.ErrTokenRequiresTLS` when the
connection would be plaintext: an `http://` endpoint, or an endpoint without a scheme and without `WithSecureConfig`
or `WithTLSConfig`. A plaintext transport passed with `WithDialOptions` makes gRPC itself refuse to send the token.

## Reads and deletes

`Get` and `Iterate` always read the latest revision and return keys in key order. Select the range with
`client.WithRange(end)`, `client.WithPrefix()` or `client.WithFromKey()`, and filter it with `client.WithLimit`,
`client.WithSerializable`, `client.WithKeysOnly`, `client.WithCountOnly` and the inclusive revision bounds
`client.WithMinModRev`, `client.WithMaxModRev`, `client.WithMinCreateRev` and `client.WithMaxCreateRev` (0 is
unbounded; `WithMinModRev(watermark + 1)` fetches only the keys changed since a previous read). `GetResponse.More` is
set when the range holds more keys than were returned. The server has no historical reads, so `client.WithRev` is only
accepted by `Watch`, as the start revision: a `Get`, `Iterate` or transaction `OpGet` with a non-zero `WithRev` fails
with `client.ErrReadRevisionUnsupported`.

`Iterate` streams large ranges and stops after the first stream error, which it yields once:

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

## Watch

`Watch` streams changes until the loop breaks, the context ends or the watch fails. It resumes on a new stream after
a transient failure, without skipping or repeating events, and delivers only complete revisions.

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

`client.WithRev(rev)` replays changes from `rev`; without it only later changes are delivered.

## Transactions

A transaction applies the `Then` operations if every `If` comparison holds and the `Else` operations otherwise.
A comparison compares the stored field of a key (left) to the operand (right); a missing key has revision 0.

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

// Existence checks for a key and for any key under a prefix.
resp, err = table.Txn(ctx).If(client.Value("foo")).Commit()
resp, err = table.Txn(ctx).If(client.Value("foo/").WithPrefix()).Commit()
```

- `client.Value`, `client.CreateRevision` and `client.ModRevision` start a comparison; `client.Compare(cmp, op,
  operand)` completes it, where `op` is `"="`, `"!="`, `">"` or `"<"`.
- A bare `client.Value(key)` is an existence check: it holds when the key, or at least one key of the range, exists.
- `WithRange(end)` and `WithPrefix()` make a comparison hold only if it holds for every live key in the range. An
  empty range compares revisions against 0, and value comparisons and existence checks on it fail.
- `resp.Succeeded` reports which branch ran.

## Hooks and plugins

Hooks passed with `client.WithHooks` see the client's calls: `client.HookKVOpDo` every KV call, `client.HookWatch`
every watch. The modules under [`plugin/`](plugin/) are released with the client at the same version:

- [`arprom`](plugin/arprom): Prometheus metrics, a hook
- [`arotel`](plugin/arotel): OpenTelemetry tracing, a hook
- [`arlogrus`](plugin/arlogrus) and [`arzap`](plugin/arzap): loggers for `client.WithLogger`, backed by logrus and zap

## Development

```bash
make check-go                    # tests of the client and the plugins (from the repository root)
```

The shared conformance scenarios in `../conformance/fixtures/core-sdk.json` run in `core_conformance_test.go` against
an in-process fake server. The black-box scenarios in `../conformance/fixtures/blackbox-core.json` run against a real
Armada container (`core_blackbox_conformance_test.go`, requires Docker) only with `ARMADA_BLACKBOX=1`:

```bash
ARMADA_BLACKBOX=1 go test ./...  # from go/
```
