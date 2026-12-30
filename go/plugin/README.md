# Plugins

Optional modules for the Go client. Each is its own Go module, released with the client at the same version.

- [`arprom`](arprom): Prometheus metrics for KV calls and watches
- [`arotel`](arotel): OpenTelemetry tracing for KV calls and watches, one span per watch
- [`arlogrus`](arlogrus): a client logger backed by [logrus](https://github.com/sirupsen/logrus)
- [`arzap`](arzap): a client logger backed by [zap](https://github.com/uber-go/zap)

```bash
go get github.com/armadakv/client/go@vX.Y.Z github.com/armadakv/client/go/plugin/arotel@vX.Y.Z
```

`arprom` and `arotel` are hooks, passed with `client.WithHooks`; `arlogrus` and `arzap` are loggers, passed with
`client.WithLogger`:

```go
c, err := client.New(
	client.WithEndpoints("http://127.0.0.1:8443"),
	client.WithHooks(arprom.NewMetrics(), arotel.NewTracing()),
	client.WithLogger(arzap.New(zapLogger)),
)
if err != nil {
	panic(err)
}
```
