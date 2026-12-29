//! The [`Client`] and its [`ClientBuilder`].

use std::collections::BTreeMap;
use std::sync::{Arc, Mutex, Weak};
use std::time::Duration;

use tokio::sync::mpsc;
use tokio::task::JoinHandle;
use tonic::metadata::{Ascii, MetadataValue};
use tonic::service::Interceptor;
use tonic::service::interceptor::InterceptedService;
use tonic::transport::channel::Change;
use tonic::transport::{Channel, Endpoint};
use tonic::{Request, Status};

use crate::config::{RetryConfig, TlsConfig};
use crate::error::{Error, Result};
use crate::kv::Table;
use crate::proto::regatta::v1 as pb;
use crate::proto::regatta::v1::{
    cluster_client::ClusterClient, kv_client::KvClient, tables_client::TablesClient,
    watch_client::WatchClient,
};
use crate::retry::retry;
use crate::tls::ResolvedTls;
use crate::types::{
    CreateTableResponse, DeleteTableResponse, ListTablesResponse, MemberListResponse,
    StatusResponse, TableInfo, TableStatus, struct_to_json,
};

/// Default client-side request send limit (2 MiB). Keep it below the server's receive limit.
const DEFAULT_MAX_SEND: usize = 2 * 1024 * 1024;
/// Default client-side response receive limit: range responses easily exceed request limits.
const DEFAULT_MAX_RECV: usize = i32::MAX as usize;

/// Adds `authorization: Bearer <token>` to every call when a token is configured.
#[derive(Clone, Debug)]
pub(crate) struct AuthInterceptor {
    header: Option<MetadataValue<Ascii>>,
}

impl Interceptor for AuthInterceptor {
    fn call(&mut self, mut request: Request<()>) -> std::result::Result<Request<()>, Status> {
        if let Some(h) = &self.header {
            request.metadata_mut().insert("authorization", h.clone());
        }
        Ok(request)
    }
}

pub(crate) type Svc = InterceptedService<Channel, AuthInterceptor>;

/// Everything needed to turn an endpoint string into a configured tonic [`Endpoint`].
struct EndpointFactory {
    tls: Option<ResolvedTls>,
    tls_configured: bool,
    token: bool,
    connect_timeout: Option<Duration>,
    keepalive: Option<(Duration, Duration, bool)>,
}

impl EndpointFactory {
    /// Transport security follows the endpoint scheme: `https://` uses TLS, `http://` is plaintext. An endpoint
    /// without a scheme uses TLS only when a [`TlsConfig`] is set.
    fn make(&self, endpoint: &str) -> Result<(String, Endpoint)> {
        let endpoint = endpoint.trim();
        let (uri, secure) = match endpoint.split_once("://") {
            Some(("https", _)) => (endpoint.to_string(), true),
            Some(("http", _)) => (endpoint.to_string(), false),
            Some((scheme, _)) => {
                return Err(Error::InvalidArgument(format!(
                    "unsupported endpoint scheme {scheme:?} in {endpoint:?}; use http:// or https://"
                )));
            }
            None if endpoint.is_empty() => {
                return Err(Error::InvalidArgument("empty endpoint".into()));
            }
            None if endpoint.starts_with("unix:") => {
                return Err(Error::InvalidArgument(format!(
                    "unix socket endpoints are not supported: {endpoint:?}"
                )));
            }
            None if self.tls_configured => (format!("https://{endpoint}"), true),
            None => (format!("http://{endpoint}"), false),
        };
        if self.token && !secure {
            return Err(Error::TokenRequiresTls);
        }
        let mut ep = Endpoint::from_shared(uri.clone())
            .map_err(|e| Error::InvalidArgument(format!("invalid endpoint {endpoint:?}: {e}")))?
            .user_agent(concat!("armadakv-rust/", env!("CARGO_PKG_VERSION")))
            .map_err(|e| Error::InvalidArgument(e.to_string()))?
            .tcp_nodelay(true);
        if let Some(t) = self.connect_timeout {
            ep = ep.connect_timeout(t);
        }
        if let Some((interval, timeout, while_idle)) = self.keepalive {
            ep = ep
                .http2_keep_alive_interval(interval)
                .keep_alive_timeout(timeout)
                .keep_alive_while_idle(while_idle);
        }
        if secure {
            let tls = self.tls.clone().unwrap_or_else(ResolvedTls::default_roots);
            ep = tls.apply(ep)?;
        }
        Ok((uri, ep))
    }
}

pub(crate) struct Inner {
    channel: Channel,
    changes: mpsc::UnboundedSender<Change<String, Endpoint>>,
    endpoints: tokio::sync::Mutex<Vec<String>>,
    factory: EndpointFactory,
    auth: AuthInterceptor,
    pub(crate) retry: RetryConfig,
    max_send: usize,
    max_recv: usize,
    auto_sync: Mutex<Option<JoinHandle<()>>>,
}

impl Drop for Inner {
    fn drop(&mut self) {
        if let Some(h) = self
            .auto_sync
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .take()
        {
            h.abort();
        }
    }
}

impl Inner {
    fn svc(&self, channel: Channel) -> Svc {
        InterceptedService::new(channel, self.auth.clone())
    }

    pub(crate) fn kv(&self) -> KvClient<Svc> {
        KvClient::new(self.svc(self.channel.clone()))
            .max_decoding_message_size(self.max_recv)
            .max_encoding_message_size(self.max_send)
    }

    pub(crate) fn watch(&self) -> WatchClient<Svc> {
        WatchClient::new(self.svc(self.channel.clone()))
            .max_decoding_message_size(self.max_recv)
            .max_encoding_message_size(self.max_send)
    }

    fn cluster(&self) -> ClusterClient<Svc> {
        ClusterClient::new(self.svc(self.channel.clone()))
            .max_decoding_message_size(self.max_recv)
            .max_encoding_message_size(self.max_send)
    }

    fn tables(&self) -> TablesClient<Svc> {
        TablesClient::new(self.svc(self.channel.clone()))
            .max_decoding_message_size(self.max_recv)
            .max_encoding_message_size(self.max_send)
    }
}

/// An Armada client. It is cheap to clone: clones share the connection.
///
/// ```no_run
/// # async fn demo() -> armadakv::Result<()> {
/// let client = armadakv::Client::builder()
///     .endpoint("http://127.0.0.1:8443")
///     .build()
///     .await?;
/// let table = client.table("armada-test");
/// table.put("foo", "bar").await?;
/// let got = table.get("foo").await?;
/// assert_eq!(got.kvs[0].value, b"bar");
/// # Ok(()) }
/// ```
///
/// Calls are cancelled by dropping their future; bound them with [`tokio::time::timeout`].
#[derive(Clone)]
pub struct Client {
    pub(crate) inner: Arc<Inner>,
}

impl std::fmt::Debug for Client {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Client").finish_non_exhaustive()
    }
}

/// Builds a [`Client`].
#[derive(Clone)]
pub struct ClientBuilder {
    endpoints: Vec<String>,
    tls: Option<TlsConfig>,
    token: Option<String>,
    retry: RetryConfig,
    connect_timeout: Option<Duration>,
    initial_connection_timeout: Option<Duration>,
    keepalive: Option<(Duration, Duration, bool)>,
    auto_sync_interval: Option<Duration>,
    max_send: Option<usize>,
    max_recv: Option<usize>,
    reject_old_cluster: bool,
}

impl std::fmt::Debug for ClientBuilder {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ClientBuilder")
            .field("endpoints", &self.endpoints)
            .field("tls", &self.tls)
            .field("retry", &self.retry)
            .field("connect_timeout", &self.connect_timeout)
            .field(
                "initial_connection_timeout",
                &self.initial_connection_timeout,
            )
            .field("keepalive", &self.keepalive)
            .field("auto_sync_interval", &self.auto_sync_interval)
            .field("max_send", &self.max_send)
            .field("max_recv", &self.max_recv)
            .field("reject_old_cluster", &self.reject_old_cluster)
            .finish_non_exhaustive()
    }
}

impl Default for ClientBuilder {
    fn default() -> Self {
        ClientBuilder {
            endpoints: Vec::new(),
            tls: None,
            token: None,
            retry: RetryConfig::DEFAULT,
            connect_timeout: None,
            initial_connection_timeout: None,
            keepalive: None,
            auto_sync_interval: None,
            max_send: None,
            max_recv: None,
            reject_old_cluster: false,
        }
    }
}

impl ClientBuilder {
    /// Adds a seed endpoint: `https://host:port` connects with TLS, `http://host:port` in plaintext. An
    /// endpoint without a scheme uses TLS only when [`tls`](Self::tls) is set. Calls are balanced across the
    /// endpoints.
    pub fn endpoint(mut self, endpoint: impl Into<String>) -> Self {
        self.endpoints.push(endpoint.into());
        self
    }

    /// Adds several seed endpoints, see [`endpoint`](Self::endpoint).
    pub fn endpoints<I, S>(mut self, endpoints: I) -> Self
    where
        I: IntoIterator<Item = S>,
        S: Into<String>,
    {
        self.endpoints.extend(endpoints.into_iter().map(Into::into));
        self
    }

    /// TLS settings for `https://` endpoints; without them the platform roots verify the server.
    pub fn tls(mut self, tls: TlsConfig) -> Self {
        self.tls = Some(tls);
        self
    }

    /// Sends `authorization: Bearer <token>` with every RPC. An Armada server started with `--tables.token`
    /// requires it for the Tables API; the other APIs ignore it. An empty token sends nothing.
    ///
    /// The token is only sent over TLS: [`build`](Self::build) fails with [`Error::TokenRequiresTls`] when an
    /// endpoint would be plaintext.
    pub fn token(mut self, token: impl Into<String>) -> Self {
        let token = token.into();
        self.token = (!token.is_empty()).then_some(token);
        self
    }

    /// The retry policy, [`RetryConfig::DEFAULT`] if not set.
    pub fn retry(mut self, retry: RetryConfig) -> Self {
        self.retry = retry;
        self
    }

    /// Timeout of establishing one connection.
    pub fn connect_timeout(mut self, timeout: Duration) -> Self {
        self.connect_timeout = Some(timeout);
        self
    }

    /// Makes [`build`](Self::build) wait up to `timeout` for a connection to an endpoint and fail with
    /// [`Error::ConnectTimeout`] (naming the last connection error) if there is none. By default `build`
    /// returns immediately and connects in the background.
    pub fn initial_connection_timeout(mut self, timeout: Duration) -> Self {
        self.initial_connection_timeout = Some(timeout);
        self
    }

    /// HTTP/2 keepalive: ping the server every `interval` and close the connection when it does not answer
    /// within `timeout`. `while_idle` also pings when no call is in flight.
    pub fn keepalive(mut self, interval: Duration, timeout: Duration, while_idle: bool) -> Self {
        self.keepalive = Some((interval, timeout, while_idle));
        self
    }

    /// Refreshes the endpoints from the cluster membership every `interval`. Disabled by default.
    pub fn auto_sync_interval(mut self, interval: Duration) -> Self {
        self.auto_sync_interval = (!interval.is_zero()).then_some(interval);
        self
    }

    /// Client-side request send limit in bytes; 2 MiB by default. Keep it below the server's limit.
    pub fn max_call_send_msg_size(mut self, bytes: usize) -> Self {
        self.max_send = (bytes > 0).then_some(bytes);
        self
    }

    /// Client-side response receive limit in bytes; `i32::MAX` by default, because range responses easily
    /// exceed request limits. Keep it at or above the server's limit.
    pub fn max_call_recv_msg_size(mut self, bytes: usize) -> Self {
        self.max_recv = (bytes > 0).then_some(bytes);
        self
    }

    /// Refuses to create a client against a cluster older than 0.5.
    pub fn reject_old_cluster(mut self, reject: bool) -> Self {
        self.reject_old_cluster = reject;
        self
    }

    /// Creates the client.
    pub async fn build(self) -> Result<Client> {
        if self.endpoints.is_empty() {
            return Err(Error::NoEndpoints);
        }
        self.retry.validate()?;
        let max_send = self.max_send.unwrap_or(DEFAULT_MAX_SEND);
        let max_recv = self.max_recv.unwrap_or(DEFAULT_MAX_RECV);
        if self.max_recv.is_some() && max_send > max_recv {
            return Err(Error::InvalidArgument(format!(
                "gRPC message recv limit ({max_recv} bytes) must be greater than send limit ({max_send} bytes)"
            )));
        }
        let header = match &self.token {
            Some(t) => Some(
                format!("Bearer {t}")
                    .parse::<MetadataValue<Ascii>>()
                    .map_err(|_| {
                        Error::InvalidArgument(
                            "token holds characters not allowed in a header".into(),
                        )
                    })?,
            ),
            None => None,
        };
        let factory = EndpointFactory {
            tls: self.tls.as_ref().map(ResolvedTls::resolve).transpose()?,
            tls_configured: self.tls.is_some(),
            token: header.is_some(),
            connect_timeout: self.connect_timeout,
            keepalive: self.keepalive,
        };

        let mut seeds = Vec::with_capacity(self.endpoints.len());
        for ep in &self.endpoints {
            seeds.push(factory.make(ep)?);
        }
        if let Some(timeout) = self.initial_connection_timeout {
            wait_for_connection(&seeds, timeout).await?;
        }

        let (channel, balancer) = Channel::balance_channel::<String>(64);
        let changes = forward_changes(balancer);
        for (uri, ep) in &seeds {
            changes
                .send(Change::Insert(uri.clone(), ep.clone()))
                .map_err(|_| Error::InvalidArgument("channel closed".into()))?;
        }
        let client = Client {
            inner: Arc::new(Inner {
                channel,
                changes,
                endpoints: tokio::sync::Mutex::new(seeds.into_iter().map(|(u, _)| u).collect()),
                factory,
                auth: AuthInterceptor { header },
                retry: self.retry,
                max_send,
                max_recv,
                auto_sync: Mutex::new(None),
            }),
        };

        if self.reject_old_cluster
            && let Err(e) = client.check_version(self.initial_connection_timeout).await
        {
            return Err(e);
        }
        if let Some(interval) = self.auto_sync_interval {
            let weak = Arc::downgrade(&client.inner);
            let handle = tokio::spawn(auto_sync(weak, interval));
            *client
                .inner
                .auto_sync
                .lock()
                .unwrap_or_else(|e| e.into_inner()) = Some(handle);
        }
        Ok(client)
    }
}

/// Hands endpoint changes to the balancer from a task of their own.
///
/// The balancer only drains its bounded queue while a call is in flight, so sending to it directly would block
/// `build` and `set_endpoints` once the queue is full. The unbounded queue in front of it never blocks.
fn forward_changes(
    balancer: mpsc::Sender<Change<String, Endpoint>>,
) -> mpsc::UnboundedSender<Change<String, Endpoint>> {
    let (tx, mut rx) = mpsc::unbounded_channel();
    tokio::spawn(async move {
        while let Some(change) = rx.recv().await {
            if balancer.send(change).await.is_err() {
                return;
            }
        }
    });
    tx
}

async fn wait_for_connection(seeds: &[(String, Endpoint)], timeout: Duration) -> Result<()> {
    let deadline = tokio::time::Instant::now() + timeout;
    let mut last = String::from("no connection attempt finished");
    loop {
        let attempts = seeds
            .iter()
            .map(|(_, ep)| Box::pin(async move { ep.connect().await.map_err(|e| describe(&e)) }));
        let remaining = deadline.saturating_duration_since(tokio::time::Instant::now());
        match tokio::time::timeout(remaining, futures_util::future::select_ok(attempts)).await {
            Ok(Ok(_)) => return Ok(()),
            Ok(Err(e)) => last = e,
            Err(_) => {
                return Err(Error::ConnectTimeout {
                    timeout,
                    cause: last,
                });
            }
        }
        let remaining = deadline.saturating_duration_since(tokio::time::Instant::now());
        if remaining.is_zero() {
            return Err(Error::ConnectTimeout {
                timeout,
                cause: last,
            });
        }
        tokio::time::sleep(remaining.min(Duration::from_millis(100))).await;
    }
}

fn describe(e: &tonic::transport::Error) -> String {
    use std::error::Error as _;
    let mut s = e.to_string();
    let mut src = e.source();
    while let Some(c) = src {
        s.push_str(": ");
        s.push_str(&c.to_string());
        src = c.source();
    }
    s
}

async fn auto_sync(inner: Weak<Inner>, interval: Duration) {
    loop {
        tokio::time::sleep(interval).await;
        let Some(inner) = inner.upgrade() else { return };
        let client = Client { inner };
        match tokio::time::timeout(Duration::from_secs(5), client.sync()).await {
            Ok(Ok(())) => {}
            Ok(Err(e)) => tracing::info!(error = %e, "auto sync endpoints failed"),
            Err(_) => tracing::info!("auto sync endpoints timed out"),
        }
    }
}

impl Client {
    /// Starts configuring a client.
    pub fn builder() -> ClientBuilder {
        ClientBuilder::default()
    }

    /// Connects to one endpoint with default settings.
    pub async fn connect(endpoint: impl Into<String>) -> Result<Client> {
        ClientBuilder::default().endpoint(endpoint).build().await
    }

    /// Key-value operations scoped to one table.
    pub fn table(&self, name: impl Into<String>) -> Table {
        Table::new(self.clone(), name.into())
    }

    /// The registered endpoints.
    pub async fn endpoints(&self) -> Vec<String> {
        self.inner.endpoints.lock().await.clone()
    }

    /// Replaces the endpoints calls are balanced across.
    pub async fn set_endpoints<I, S>(&self, endpoints: I) -> Result<()>
    where
        I: IntoIterator<Item = S>,
        S: Into<String>,
    {
        let mut next = Vec::new();
        for ep in endpoints {
            next.push(self.inner.factory.make(&ep.into())?);
        }
        if next.is_empty() {
            return Err(Error::NoEndpoints);
        }
        // Nothing below awaits, so a cancelled call cannot leave `current` behind the changes it queued.
        let mut current = self.inner.endpoints.lock().await;
        let closed = || Error::InvalidArgument("channel closed".into());
        for old in current
            .iter()
            .filter(|o| !next.iter().any(|(n, _)| n == *o))
        {
            self.inner
                .changes
                .send(Change::Remove(old.clone()))
                .map_err(|_| closed())?;
        }
        for (uri, ep) in &next {
            if !current.contains(uri) {
                self.inner
                    .changes
                    .send(Change::Insert(uri.clone(), ep.clone()))
                    .map_err(|_| closed())?;
            }
        }
        *current = next.into_iter().map(|(u, _)| u).collect();
        Ok(())
    }

    /// Synchronizes the endpoints with the client URLs of the cluster members.
    pub async fn sync(&self) -> Result<()> {
        let members = self.member_list().await?;
        let eps: Vec<String> = members
            .members
            .into_iter()
            .filter(|m| !m.name.is_empty())
            .flat_map(|m| m.client_urls)
            .collect();
        if eps.is_empty() {
            return Ok(());
        }
        tracing::debug!(?eps, "set Armada endpoints by sync");
        self.set_endpoints(eps).await
    }

    /// Stops background work (auto sync). The connection closes once every clone of the client and every
    /// [`Table`] made from it is dropped.
    pub fn close(self) {
        if let Some(h) = self
            .inner
            .auto_sync
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .take()
        {
            h.abort();
        }
    }

    /// Lists the current cluster membership.
    pub async fn member_list(&self) -> Result<MemberListResponse> {
        let inner = &self.inner;
        let resp = retry(&inner.retry, true, || {
            let mut c = inner.cluster();
            async move { c.member_list(pb::MemberListRequest {}).await }
        })
        .await?;
        Ok(resp.into_inner().into())
    }

    /// Gets the status of one endpoint (a single member, not balanced).
    pub async fn status(&self, endpoint: &str) -> Result<StatusResponse> {
        let (_, ep) = self.inner.factory.make(endpoint)?;
        let channel = ep.connect_lazy();
        let inner = &self.inner;
        let resp = retry(&inner.retry, true, || {
            let mut c = ClusterClient::new(inner.svc(channel.clone()))
                .max_decoding_message_size(inner.max_recv)
                .max_encoding_message_size(inner.max_send);
            async move { c.status(pb::StatusRequest { config: true }).await }
        })
        .await?
        .into_inner();
        Ok(StatusResponse {
            id: resp.id,
            version: resp.version,
            info: resp.info,
            tables: resp
                .tables
                .into_iter()
                .map(|(k, v)| {
                    (
                        k,
                        TableStatus {
                            leader: v.leader,
                            raft_index: v.raft_index,
                            raft_term: v.raft_term,
                            raft_applied_index: v.raft_applied_index,
                        },
                    )
                })
                .collect::<BTreeMap<_, _>>(),
            errors: resp.errors,
            config: resp.config.map(struct_to_json),
        })
    }

    /// Creates a table.
    pub async fn create_table(&self, name: impl Into<String>) -> Result<CreateTableResponse> {
        let name = name.into();
        let inner = &self.inner;
        let resp = retry(&inner.retry, false, || {
            let mut c = inner.tables();
            let req = pb::CreateTableRequest {
                name: name.clone(),
                config: None,
            };
            async move { c.create(req).await }
        })
        .await?;
        Ok(CreateTableResponse {
            id: resp.into_inner().id,
        })
    }

    /// Deletes a table.
    pub async fn delete_table(&self, name: impl Into<String>) -> Result<DeleteTableResponse> {
        let name = name.into();
        let inner = &self.inner;
        retry(&inner.retry, false, || {
            let mut c = inner.tables();
            let req = pb::DeleteTableRequest { name: name.clone() };
            async move { c.delete(req).await }
        })
        .await?;
        Ok(DeleteTableResponse {})
    }

    /// Lists the registered tables.
    pub async fn list_tables(&self) -> Result<ListTablesResponse> {
        let inner = &self.inner;
        let resp = retry(&inner.retry, true, || {
            let mut c = inner.tables();
            async move { c.list(pb::ListTablesRequest {}).await }
        })
        .await?
        .into_inner();
        Ok(ListTablesResponse {
            tables: resp
                .tables
                .into_iter()
                .map(|t| TableInfo {
                    id: t.id,
                    name: t.name,
                    config: t.config.map(struct_to_json),
                })
                .collect(),
        })
    }

    async fn check_version(&self, timeout: Option<Duration>) -> Result<()> {
        let eps = self.endpoints().await;
        let checks = eps.iter().map(|ep| async move {
            let status = match timeout {
                Some(t) => tokio::time::timeout(t, self.status(ep))
                    .await
                    .map_err(|_| Error::ConnectTimeout {
                        timeout: t,
                        cause: format!("status of {ep}"),
                    })??,
                None => self.status(ep).await?,
            };
            if is_old(&status.version) {
                return Err(Error::OldCluster);
            }
            Ok(())
        });
        for r in futures_util::future::join_all(checks).await {
            r?;
        }
        Ok(())
    }
}

/// Whether `version` (`major.minor...`, optionally prefixed with `v`) is older than 0.5.
fn is_old(version: &str) -> bool {
    let mut parts = version.trim_start_matches('v').split('.');
    let (Some(major), Some(minor)) = (parts.next(), parts.next()) else {
        return false;
    };
    match (major.parse::<u32>(), minor.parse::<u32>()) {
        (Ok(major), Ok(minor)) => major == 0 && minor < 5,
        _ => false,
    }
}
