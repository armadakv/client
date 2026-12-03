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

## Local checks

```bash
make -C go check
```

Additional functionality like Prometheus metrics and OpenTelemetry tracing is provided under `plugin/`.
