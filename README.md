# Armada client monorepo

This repository is the shared home for Armada client SDKs, protocol inputs, and cross-language conformance checks.

## Status

The repository is currently scaffolded for:

- shared release/version management,
- synced protocol inputs from `armadakv/armada`,
- root-level language SDK directories (`go/`, `java/`, `python/`, `rust/`, and future siblings),
- shared conformance specifications and harnesses.

The Go and JVM SDKs have been migrated into this monorepo under `go/` and `java/`; the Python and Rust SDKs were built on the same template under `python/` and `rust/`.

## Layout

```text
.
|-- api/             # synced protobuf inputs and generation config
|-- conformance/     # shared behavior specs, fixtures, harnesses, reports
|-- docs/            # architecture, release, and compatibility docs
|-- examples/        # cross-language examples and snippets
|-- go/              # migrated Go SDK module and plugin modules
|-- java/            # migrated JVM SDK multi-module Gradle build
|-- python/          # Python (asyncio) SDK
|-- rust/            # Rust (tokio/tonic) SDK
`-- scripts/         # sync and validation helpers
```

## Protocol source of truth

The canonical wire contract stays in `armadakv/armada`. This repository vendors a pinned copy of the protocol files under `api/proto/` so every SDK and conformance job uses the same contract snapshot.

The pin is an Armada release tag (currently `v0.5.0`); the black-box conformance suites run against the image of the same release.

## Common commands

```bash
make sync-proto
make generate-proto
make conformance
make conformance-blackbox
make check
```

`make generate-proto` regenerates the Go, Java and Python protobuf outputs from the shared vendored contract (the Rust crate generates its stubs in `build.rs`). `make conformance` runs the shared core conformance scenarios against the Go, JVM, Python and Rust core SDKs. `make conformance-blackbox` runs the black-box scenarios against a real Armada container (requires Docker; `ARMADA_IMAGE` overrides the image). The black-box suites are opt-in: `go test`, `./gradlew test`, `pytest` and `cargo test` skip them unless `ARMADA_BLACKBOX=1` is set. `make check` validates the scaffold, the protocol sync, generated protobuf drift, the conformance fixture scaffold, and the Go, JVM, Python and Rust SDKs.

## Using the SDKs

- **Go:** `go get github.com/armadakv/client/go` (plugins under `github.com/armadakv/client/go/plugin/...`).
- **Java:** `io.armadakv:armada-java-core` (client), `armada-java-spring-data` (Spring Data KeyValue),
  `armada-java-test` (JUnit and Testcontainers helpers) and `armada-java-grpc` (generated stubs). Releases
  are on Maven Central; snapshots of `main` are on GitHub Packages. See [docs/releasing.md](docs/releasing.md).
- **Python:** `armadakv` (asyncio, `import armadakv`); see [python/README.md](python/README.md).
- **Rust:** the `armadakv` crate (tokio + tonic); see [rust/README.md](rust/README.md).

