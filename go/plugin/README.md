Plugins
---

This directory contains plug-in support for external libraries to use with a `Client`.

<pre>
<a href="./">plugin</a> — you are here
├── <a href="./arprom">arprom</a> — plug-in Prometheus metrics for KV calls and watches
├── <a href="./arotel">arotel</a> — plug-in OpenTelemetry tracing for KV calls and watches (one span per watch)
├── <a href="./arlogrus">arlogrus</a> — plug-in sirupsen/logrus logging lib
└── <a href="./arzap">arzap</a> — plug-in uber-go/zap logging lib
</pre>

Each plugin is its own Go module, released together with the core at the same version:

```
go get github.com/armadakv/client/go@vX.Y.Z github.com/armadakv/client/go/plugin/arotel@vX.Y.Z
```

These plugins can be enabled by using [Client.WithHooks](https://pkg.go.dev/github.com/armadakv/client/go?utm_source=godoc#WithHooks) in your
Go application. For example:

```
// Create the client
c, err := client.New(
    client.WithEndpoints("127.0.0.1:8443"),
    client.WithLogger(client.PrintLogger{}),
    client.WithSecureConfig(&client.SecureConfig{
        InsecureSkipVerify: true, // Skip verification of self-signed certificate
    }),
    client.WithHooks(arprom.NewMetrics(), arotel.NewTracing()), // Enable arprom and arotel plugins
)
if err != nil {
    panic(err)
}
```
