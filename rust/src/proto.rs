//! Generated protobuf messages and gRPC stubs (`regatta.v1` is the historic wire package of Armada).
#![allow(clippy::all, missing_docs)]

/// `regatta.v1`: KV, Watch, Cluster and Tables services.
pub mod regatta {
    pub mod v1 {
        include!(concat!(env!("OUT_DIR"), "/regatta.v1.rs"));
    }
}

/// `mvcc.v1`: key-value, compare and event messages.
pub mod mvcc {
    pub mod v1 {
        include!(concat!(env!("OUT_DIR"), "/mvcc.v1.rs"));
    }
}
