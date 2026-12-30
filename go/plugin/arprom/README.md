# arprom

[Prometheus](https://prometheus.io) metrics for the Armada Go client. Pass `arprom.NewMetrics()` to
`client.WithHooks`.

## Metrics

- `<namespace>[_subsystem]_connects_total`: connections opened
- `<namespace>[_subsystem]_disconnects_total`: connections closed
- `<namespace>[_subsystem]_connect_active`: open connections
- `<namespace>[_subsystem]_write_bytes_total`: bytes written
- `<namespace>[_subsystem]_read_bytes_total`: bytes read
- `<namespace>[_subsystem]_request_duration_seconds{table,op}`: histogram of KV call durations, per table and operation
- `<namespace>[_subsystem]_request_errors_total{table,op}`: failed KV calls, per table and operation
- `<namespace>[_subsystem]_watch_active{table}`: watches being iterated, per table
- `<namespace>[_subsystem]_watch_events_total{table,type}`: watch events received, per table and event type (`put`,
  `delete`)
- `<namespace>[_subsystem]_watch_errors_total{table}`: watches that ended with an error, per table, not counting the
  caller's cancellation
