//! Key-value operations of a [`Table`], and transactions.

use std::pin::Pin;

use futures_core::Stream;

use crate::client::Client;
use crate::error::{Error, Result};
use crate::op::{Cmp, DeleteOptions, GetOptions, Op, OpKind, PutOptions, WatchOptions};
use crate::proto::mvcc::v1 as mvcc;
use crate::proto::regatta::v1 as pb;
use crate::retry::{Backoff, retry, retry_with};
use crate::types::{
    DeleteResponse, GetResponse, KeyValue, PutResponse, ResponseHeader, ResponseOp, TxnResponse,
    kvs,
};
use crate::watch::{WatchStream, watch_stream};

/// A stream of the chunks of an [`iterate`](Table::iterate). It ends after the first error, which it yields once.
pub type GetStream = Pin<Box<dyn Stream<Item = Result<GetResponse>> + Send>>;

fn get_response(r: pb::RangeResponse) -> GetResponse {
    GetResponse {
        header: r.header.into(),
        kvs: kvs(r.kvs),
        more: r.more,
        count: r.count,
    }
}

/// Key-value operations scoped to one table. Made with [`Client::table`]; cheap to clone.
///
/// Keys and values are plain bytes: anything that is `Into<Vec<u8>>` (`&str`, `String`, `&[u8]`, `Vec<u8>`)
/// can be passed.
#[derive(Clone, Debug)]
pub struct Table {
    client: Client,
    name: String,
}

impl Table {
    pub(crate) fn new(client: Client, name: String) -> Self {
        Table { client, name }
    }

    /// The table name.
    pub fn name(&self) -> &str {
        &self.name
    }

    /// Puts a key-value pair.
    pub async fn put(
        &self,
        key: impl Into<Vec<u8>>,
        value: impl Into<Vec<u8>>,
    ) -> Result<PutResponse> {
        self.put_with(key, value, PutOptions::new()).await
    }

    /// Puts a key-value pair with options.
    pub async fn put_with(
        &self,
        key: impl Into<Vec<u8>>,
        value: impl Into<Vec<u8>>,
        opts: PutOptions,
    ) -> Result<PutResponse> {
        let req = pb::PutRequest {
            table: self.name.as_bytes().to_vec(),
            key: key.into(),
            value: value.into(),
            prev_kv: opts.prev_kv,
        };
        let inner = &self.client.inner;
        let resp = retry(&inner.retry, false, || {
            let mut c = inner.kv();
            let req = req.clone();
            async move { c.put(req).await }
        })
        .await?
        .into_inner();
        Ok(PutResponse {
            header: resp.header.into(),
            prev_kv: resp.prev_kv.map(KeyValue::from),
        })
    }

    /// Gets the value of a key.
    pub async fn get(&self, key: impl Into<Vec<u8>>) -> Result<GetResponse> {
        self.get_with(key, GetOptions::new()).await
    }

    /// Gets keys: the one key, or with a range option the keys in the range, in key order. A single response
    /// is limited to about 4 MiB; [`GetResponse::more`] is set when more keys exist in the range, and
    /// [`iterate`](Self::iterate) streams large ranges.
    ///
    /// Reads always see the latest revision; a read revision fails with [`Error::ReadRevisionUnsupported`].
    pub async fn get_with(&self, key: impl Into<Vec<u8>>, opts: GetOptions) -> Result<GetResponse> {
        let req = opts.to_range_request(&self.name, key.into())?;
        let inner = &self.client.inner;
        let resp = retry(&inner.retry, true, || {
            let mut c = inner.kv();
            let req = req.clone();
            async move { c.range(req).await }
        })
        .await?
        .into_inner();
        Ok(get_response(resp))
    }

    /// Streams the value of a key, see [`iterate_with`](Self::iterate_with).
    pub async fn iterate(&self, key: impl Into<Vec<u8>>) -> Result<GetStream> {
        self.iterate_with(key, GetOptions::new()).await
    }

    /// Streams keys like [`get_with`](Self::get_with); use it when the dataset may exceed 4 MiB. An empty
    /// key with [`GetOptions::from_key`] streams every key.
    ///
    /// The stream ends after its first error, which it yields once. A failure before the first chunk arrives
    /// is retried per the [`RetryConfig`](crate::RetryConfig).
    pub async fn iterate_with(
        &self,
        key: impl Into<Vec<u8>>,
        opts: GetOptions,
    ) -> Result<GetStream> {
        let req = opts.to_range_request(&self.name, key.into())?;
        let client = self.client.clone();
        let open = {
            let client = client.clone();
            let req = req.clone();
            move || {
                let mut c = client.inner.kv();
                let req = req.clone();
                async move { c.iterate_range(req).await.map(|r| r.into_inner()) }
            }
        };
        let mut backoff = Backoff::new(&client.inner.retry);
        let mut stream = retry_with(&mut backoff, true, &open).await?;
        Ok(Box::pin(async_stream::stream! {
            let mut received = false;
            loop {
                match stream.message().await {
                    Ok(Some(r)) => {
                        received = true;
                        yield Ok(get_response(r));
                    }
                    Ok(None) => return,
                    Err(status) => {
                        if !received && let Some(wait) = backoff.next(&status, true) {
                            tokio::time::sleep(wait).await;
                            match retry_with(&mut backoff, true, &open).await {
                                Ok(s) => {
                                    stream = s;
                                    continue;
                                }
                                Err(e) => {
                                    yield Err(Error::Status(e));
                                    return;
                                }
                            }
                        }
                        yield Err(Error::Status(status));
                        return;
                    }
                }
            }
        }))
    }

    /// Deletes a key.
    pub async fn delete(&self, key: impl Into<Vec<u8>>) -> Result<DeleteResponse> {
        self.delete_with(key, DeleteOptions::new()).await
    }

    /// Deletes a key, or with a range option the keys in the range.
    ///
    /// [`DeleteResponse::deleted`] is only filled in when the options set `count` or `prev_kv`.
    pub async fn delete_with(
        &self,
        key: impl Into<Vec<u8>>,
        opts: DeleteOptions,
    ) -> Result<DeleteResponse> {
        let (key, range_end) = opts.range.resolve(key.into());
        let req = pb::DeleteRangeRequest {
            table: self.name.as_bytes().to_vec(),
            key,
            range_end,
            prev_kv: opts.prev_kv,
            count: opts.count,
        };
        let inner = &self.client.inner;
        let resp = retry(&inner.retry, false, || {
            let mut c = inner.kv();
            let req = req.clone();
            async move { c.delete_range(req).await }
        })
        .await?
        .into_inner();
        Ok(DeleteResponse {
            header: resp.header.into(),
            deleted: resp.deleted,
            prev_kvs: kvs(resp.prev_kvs),
        })
    }

    /// Runs a single [`Op`] outside a transaction. Streaming is not available through this method; use
    /// [`iterate_with`](Self::iterate_with).
    pub async fn do_op(&self, op: Op) -> Result<ResponseOp> {
        op.check_read_revision()?;
        Ok(match op.0 {
            OpKind::Get { key, opts } => ResponseOp::Get(self.get_with(key, opts).await?),
            OpKind::Put { key, value, opts } => {
                ResponseOp::Put(self.put_with(key, value, opts).await?)
            }
            OpKind::Delete { key, opts } => ResponseOp::Delete(self.delete_with(key, opts).await?),
        })
    }

    /// Starts a transaction on this table.
    pub fn txn(&self) -> Txn {
        Txn {
            table: self.clone(),
            cmps: Vec::new(),
            success: Vec::new(),
            failure: Vec::new(),
            called: [false; 3],
            misuse: None,
        }
    }

    /// Watches a key for changes made after the watch is created, see [`watch_with`](Self::watch_with).
    pub fn watch(&self, key: impl Into<Vec<u8>>) -> WatchStream {
        self.watch_with(key, WatchOptions::new())
    }

    /// Watches a key, or with a range option a range of keys.
    ///
    /// Without [`WatchOptions::start_revision`] only changes after the watch is created are delivered. The
    /// returned stream is lazy: nothing is sent before it is first polled, and dropping it closes the watch.
    /// It resumes transparently on a new stream after transient failures, without duplicating or skipping
    /// events, and ends after yielding its first error: [`Error::Compacted`] when the start revision is no
    /// longer available, [`Error::WatchCanceled`] when the server cancels the watch, or the gRPC status of a
    /// non-transient failure.
    pub fn watch_with(&self, key: impl Into<Vec<u8>>, opts: WatchOptions) -> WatchStream {
        match opts.to_create_request(&self.name, key.into()) {
            Ok(req) => watch_stream(self.client.clone(), req),
            Err(e) => Box::pin(futures_util::stream::once(async move { Err(e) })),
        }
    }
}

/// A transaction: if all comparisons hold the `then` operations run, otherwise the `or_else` ones.
///
/// ```no_run
/// # async fn demo(table: armadakv::Table) -> armadakv::Result<()> {
/// use armadakv::{Cmp, Op, PutOptions};
/// // Insert only if absent.
/// let resp = table
///     .txn()
///     .when([Cmp::create_revision("lock").equal(0)])
///     .then([Op::put("lock", "me", PutOptions::new())])
///     .commit()
///     .await?;
/// assert!(resp.succeeded);
/// # Ok(()) }
/// ```
#[derive(Debug)]
pub struct Txn {
    table: Table,
    cmps: Vec<Cmp>,
    success: Vec<Op>,
    failure: Vec<Op>,
    called: [bool; 3],
    misuse: Option<&'static str>,
}

impl Txn {
    fn mark(&mut self, i: usize, msg: &'static str) {
        if self.called[i] {
            self.misuse.get_or_insert(msg);
        }
        self.called[i] = true;
    }

    /// The comparisons; the transaction succeeds if all of them hold. May be called once.
    pub fn when<I, C>(mut self, cmps: I) -> Self
    where
        I: IntoIterator<Item = C>,
        C: Into<Cmp>,
    {
        self.mark(0, "cannot call when twice");
        self.cmps.extend(cmps.into_iter().map(Into::into));
        self
    }

    /// The operations to run if the comparisons hold. May be called once.
    pub fn then(mut self, ops: impl IntoIterator<Item = Op>) -> Self {
        self.mark(1, "cannot call then twice");
        self.success.extend(ops);
        self
    }

    /// The operations to run if a comparison fails. May be called once.
    pub fn or_else(mut self, ops: impl IntoIterator<Item = Op>) -> Self {
        self.mark(2, "cannot call or_else twice");
        self.failure.extend(ops);
        self
    }

    /// Commits the transaction. It is retried only when the connection could not be established.
    pub async fn commit(self) -> Result<TxnResponse> {
        if let Some(msg) = self.misuse {
            return Err(Error::InvalidArgument(msg.into()));
        }
        for op in self.success.iter().chain(&self.failure) {
            op.check_read_revision()?;
        }
        let req = pb::TxnRequest {
            table: self.table.name.as_bytes().to_vec(),
            compare: self
                .cmps
                .into_iter()
                .map(|c| c.0)
                .collect::<Vec<mvcc::Compare>>(),
            success: self.success.iter().map(Op::to_request_op).collect(),
            failure: self.failure.iter().map(Op::to_request_op).collect(),
        };
        let inner = &self.table.client.inner;
        let resp = retry(&inner.retry, false, || {
            let mut c = inner.kv();
            let req = req.clone();
            async move { c.txn(req).await }
        })
        .await?
        .into_inner();
        Ok(TxnResponse {
            header: ResponseHeader::from(resp.header),
            succeeded: resp.succeeded,
            responses: resp
                .responses
                .into_iter()
                .filter_map(Option::<ResponseOp>::from)
                .collect(),
        })
    }
}
