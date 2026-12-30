# Armada clients

Client libraries for [Armada](https://github.com/armadakv/armada) in Go, Java, Python and Rust, together with the
vendored protocol contract and the conformance tests they share.

## Clients

| Language | Package | Documentation |
|---|---|---|
| Go | `github.com/armadakv/client/go`, plugins under `github.com/armadakv/client/go/plugin/...` | [go/README.md](go/README.md) |
| Java | `io.armadakv:armada-java-core` on Maven Central, snapshots of `main` on GitHub Packages | [java/README.md](java/README.md) |
| Python | `armadakv`, installed from this repository (not on PyPI yet) | [python/README.md](python/README.md) |
| Rust | `armadakv`, a git dependency on this repository (not on crates.io yet) | [rust/README.md](rust/README.md) |

All four cover the same core API (KV, Watch, Cluster and Tables) and run the same conformance scenarios. Releases are
described in [docs/releasing.md](docs/releasing.md).

## Layout

```text
.
|-- api/             # vendored protobuf contract and generation config
|-- conformance/     # shared behavior spec, fixtures, harnesses, reports
|-- docs/            # architecture, release, and compatibility docs
|-- examples/        # cross-language examples and snippets
|-- go/              # Go client and plugin modules
|-- java/            # Java client, multi-module Gradle build
|-- python/          # Python client
|-- rust/            # Rust client
`-- scripts/         # sync and validation helpers
```

## Protocol

The wire contract lives in `armadakv/armada`. This repository vendors a pinned copy under `api/proto/`, so every client
and conformance job uses the same snapshot. The pin is an Armada release tag (currently `v0.5.0`), and the black-box
conformance suites run against the image of the same release.

## Common commands

```bash
make sync-proto
make generate-proto
make conformance
make conformance-blackbox
make check
```

- `make generate-proto` regenerates the Go, Java and Python protobuf stubs from the vendored contract; the Rust crate
  generates its stubs in `build.rs`.
- `make conformance` runs the shared core conformance scenarios against all four clients.
- `make conformance-blackbox` runs the black-box scenarios against a real Armada container (requires Docker;
  `ARMADA_IMAGE` overrides the image). `go test`, `./gradlew test`, `pytest` and `cargo test` skip these suites unless
  `ARMADA_BLACKBOX=1` is set.
- `make check` validates the repository layout and the conformance fixtures, and runs the checks of all four clients
  (`make check-go`, `check-java`, `check-python` and `check-rust`). `make check-proto-sync` and `make check-go-proto`
  check that the vendored contract and the generated Go stubs are up to date; `make check-python` covers the Python
  stubs.
