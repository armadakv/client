//! Generates the gRPC stubs from the shared protobuf contract at build time; nothing generated is checked in.

use std::path::PathBuf;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let manifest = PathBuf::from(std::env::var("CARGO_MANIFEST_DIR")?);
    // A published crate carries its own copy under `proto/`; in the monorepo the contract is `../api/proto`.
    let proto_dir = ["proto", "../api/proto"]
        .iter()
        .map(|p| manifest.join(p))
        .find(|p| p.join("armada.proto").is_file())
        .ok_or("armada.proto not found in ./proto or ../api/proto")?;

    // SAFETY: build scripts are single threaded at this point.
    unsafe {
        std::env::set_var("PROTOC", protoc_bin_vendored::protoc_bin_path()?);
    }

    // `armada.proto` imports `mvcc.proto`; the other synced files (maintenance, replication, metrics) are not
    // part of the client surface.
    tonic_prost_build::configure()
        .build_client(true)
        .build_server(true)
        .compile_protos(
            &[proto_dir.join("armada.proto")],
            std::slice::from_ref(&proto_dir),
        )?;

    println!("cargo:rerun-if-changed={}", proto_dir.display());
    println!("cargo:rerun-if-changed=build.rs");
    Ok(())
}
