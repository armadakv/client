//! Rust client for [Armada](https://github.com/armadakv/armada), a replicated key-value store.
//!
//! ```no_run
//! use armadakv::{Client, GetOptions};
//!
//! # async fn demo() -> armadakv::Result<()> {
//! let client = Client::builder().endpoint("http://127.0.0.1:8443").build().await?;
//! let table = client.table("armada-test");
//! table.put("foo/1", "bar").await?;
//! let got = table.get_with("foo/", GetOptions::new().prefix()).await?;
//! for kv in got.kvs {
//!     println!("{} = {}", kv.key_str(), kv.value_str());
//! }
//! # Ok(()) }
//! ```
//!
//! The API is asynchronous (tokio, tonic). The wire contract is the protobuf definitions of `armadakv/armada`
//! (the historic `regatta.v1` package), generated at build time and exposed as [`proto`].
//!
//! - [`Client`] holds the connection; [`Client::table`] gives a [`Table`] with `get`, `put`, `delete`,
//!   `iterate`, `txn` and `watch`.
//! - [`GetOptions`], [`PutOptions`], [`DeleteOptions`] and [`WatchOptions`] tune the calls.
//! - [`Cmp`] and [`Op`] build [`Txn`] transactions.
#![warn(missing_docs)]

mod client;
mod config;
mod error;
mod kv;
mod op;
pub mod proto;
mod retry;
mod tls;
mod types;
mod watch;

pub use client::{Client, ClientBuilder};
pub use config::{RetryConfig, TlsConfig};
pub use error::{Error, Result};
pub use kv::{GetStream, Table, Txn};
pub use op::{
    Cmp, DeleteOptions, GetOptions, KeyRange, Op, PutOptions, RevisionTarget, ValueTarget,
    WatchOptions, prefix_range_end,
};
pub use types::{
    CreateTableResponse, DeleteResponse, DeleteTableResponse, Event, EventType, GetResponse,
    KeyValue, ListTablesResponse, Member, MemberListResponse, PutResponse, ResponseHeader,
    ResponseOp, StatusResponse, TableInfo, TableStatus, TxnResponse, WatchResponse,
};
pub use watch::WatchStream;
