//! An in-process fake Armada server for the SDK tests.
#![allow(dead_code)]

use std::collections::VecDeque;
use std::net::SocketAddr;
use std::pin::Pin;
use std::sync::{Arc, Mutex};

use armadakv::proto::regatta::v1 as pb;
use armadakv::proto::regatta::v1::{
    cluster_server::{Cluster, ClusterServer},
    kv_server::{Kv, KvServer},
    tables_server::{Tables, TablesServer},
    watch_server::{Watch, WatchServer},
};
use tokio::sync::{mpsc, oneshot};
use tokio_stream::wrappers::{ReceiverStream, TcpListenerStream};
use tonic::transport::{Identity, Server, ServerTlsConfig};
use tonic::{Request, Response, Status, Streaming};

/// A request recorded by the fake KV service.
#[derive(Clone, Debug)]
pub enum Recorded {
    Range(pb::RangeRequest),
    IterateRange(pb::RangeRequest),
    Put(pb::PutRequest),
    Delete(pb::DeleteRangeRequest),
    Txn(pb::TxnRequest),
}

/// A scripted answer of the fake KV service.
#[derive(Clone, Debug)]
pub enum Reply {
    Range(pb::RangeResponse),
    /// The chunks of an iterate stream; `Err` ends the stream with the status after the chunks.
    Iterate(Vec<pb::RangeResponse>, Option<Status>),
    Put(pb::PutResponse),
    Delete(pb::DeleteRangeResponse),
    Txn(pb::TxnResponse),
    Err(Status),
}

/// One scripted watch stream: the responses, then `error`, or an open stream when there is none.
#[derive(Clone, Debug, Default)]
pub struct WatchScript {
    pub responses: Vec<pb::WatchResponse>,
    pub error: Option<Status>,
    /// End the stream cleanly (without an error) after the responses instead of keeping it open.
    pub end: bool,
}

#[derive(Default)]
struct State {
    replies: Vec<Reply>,
    next_reply: usize,
    recorded: Vec<Recorded>,
    metadata: Vec<tonic::metadata::MetadataMap>,
    scripts: VecDeque<WatchScript>,
    watch_creates: Vec<pb::WatchCreateRequest>,
    watch_closed: usize,
    members: Option<pb::MemberListResponse>,
    status: Option<pb::StatusResponse>,
    tables_metadata: Vec<tonic::metadata::MetadataMap>,
    tables_token: Option<String>,
    table_names: Vec<String>,
}

#[derive(Clone, Default)]
pub struct Fake(Arc<Mutex<State>>);

impl Fake {
    pub fn new() -> Self {
        Fake::default()
    }

    pub fn with_replies(replies: Vec<Reply>) -> Self {
        let f = Fake::new();
        f.0.lock().unwrap().replies = replies;
        f
    }

    pub fn with_watch(scripts: Vec<WatchScript>) -> Self {
        let f = Fake::new();
        f.0.lock().unwrap().scripts = scripts.into();
        f
    }

    pub fn with_status(self, resp: pb::StatusResponse) -> Self {
        self.0.lock().unwrap().status = Some(resp);
        self
    }

    pub fn with_members(resp: pb::MemberListResponse) -> Self {
        let f = Fake::new();
        f.0.lock().unwrap().members = Some(resp);
        f
    }

    /// Makes the Tables service require `authorization: Bearer <token>`.
    pub fn require_tables_token(self, token: &str) -> Self {
        self.0.lock().unwrap().tables_token = Some(token.to_string());
        self
    }

    pub fn recorded(&self) -> Vec<Recorded> {
        self.0.lock().unwrap().recorded.clone()
    }

    /// The only recorded request; fails the test otherwise.
    pub fn single(&self) -> Recorded {
        let r = self.recorded();
        assert_eq!(r.len(), 1, "expected 1 recorded request, got {r:?}");
        r.into_iter().next().unwrap()
    }

    /// Metadata of every KV call.
    pub fn metadata(&self) -> Vec<tonic::metadata::MetadataMap> {
        self.0.lock().unwrap().metadata.clone()
    }

    pub fn tables_metadata(&self) -> Vec<tonic::metadata::MetadataMap> {
        self.0.lock().unwrap().tables_metadata.clone()
    }

    pub fn watch_creates(&self) -> Vec<pb::WatchCreateRequest> {
        self.0.lock().unwrap().watch_creates.clone()
    }

    /// Number of watch streams whose request half the client has closed.
    pub fn watch_closed(&self) -> usize {
        self.0.lock().unwrap().watch_closed
    }

    fn reply(&self, req: Recorded, md: &tonic::metadata::MetadataMap) -> Option<Reply> {
        let mut s = self.0.lock().unwrap();
        s.recorded.push(req);
        s.metadata.push(md.clone());
        if s.replies.is_empty() {
            return None;
        }
        let i = s.next_reply % s.replies.len();
        s.next_reply += 1;
        Some(s.replies[i].clone())
    }

    /// Serves in plaintext on a free localhost port.
    pub async fn serve(&self) -> Running {
        self.start(None).await
    }

    /// Serves over TLS with the given certificate.
    pub async fn serve_tls(&self, cert_pem: &str, key_pem: &str) -> Running {
        self.start(Some(Identity::from_pem(cert_pem, key_pem)))
            .await
    }

    /// Serves in plaintext on an already bound listener.
    pub async fn serve_listener(&self, listener: tokio::net::TcpListener) -> Running {
        self.start_on(listener, None).await
    }

    async fn start(&self, identity: Option<Identity>) -> Running {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        self.start_on(listener, identity).await
    }

    async fn start_on(
        &self,
        listener: tokio::net::TcpListener,
        identity: Option<Identity>,
    ) -> Running {
        let addr = listener.local_addr().unwrap();
        let (stop, stopped) = oneshot::channel::<()>();
        let mut builder = Server::builder();
        if let Some(id) = identity {
            builder = builder
                .tls_config(ServerTlsConfig::new().identity(id))
                .unwrap();
        }
        let router = builder
            .add_service(KvServer::new(KvSvc(self.clone())))
            .add_service(WatchServer::new(WatchSvc(self.clone())))
            .add_service(ClusterServer::new(ClusterSvc(self.clone())))
            .add_service(TablesServer::new(TablesSvc(self.clone())));
        tokio::spawn(async move {
            router
                .serve_with_incoming_shutdown(TcpListenerStream::new(listener), async {
                    let _ = stopped.await;
                })
                .await
                .unwrap();
        });
        Running { addr, _stop: stop }
    }
}

/// A running fake server; it stops when dropped.
pub struct Running {
    pub addr: SocketAddr,
    _stop: oneshot::Sender<()>,
}

impl Running {
    pub fn http(&self) -> String {
        format!("http://{}", self.addr)
    }

    pub fn https(&self) -> String {
        format!("https://localhost:{}", self.addr.port())
    }
}

struct KvSvc(Fake);

type BoxStream<T> = Pin<Box<dyn futures_core::Stream<Item = Result<T, Status>> + Send>>;

#[tonic::async_trait]
impl Kv for KvSvc {
    async fn range(
        &self,
        req: Request<pb::RangeRequest>,
    ) -> Result<Response<pb::RangeResponse>, Status> {
        let md = req.metadata().clone();
        match self.0.reply(Recorded::Range(req.into_inner()), &md) {
            None => Ok(Response::new(pb::RangeResponse::default())),
            Some(Reply::Range(r)) => Ok(Response::new(r)),
            Some(Reply::Err(s)) => Err(s),
            Some(other) => panic!("unexpected reply for Range: {other:?}"),
        }
    }

    type IterateRangeStream = BoxStream<pb::RangeResponse>;

    async fn iterate_range(
        &self,
        req: Request<pb::RangeRequest>,
    ) -> Result<Response<Self::IterateRangeStream>, Status> {
        let md = req.metadata().clone();
        let (chunks, err) = match self.0.reply(Recorded::IterateRange(req.into_inner()), &md) {
            None => (vec![], None),
            Some(Reply::Iterate(chunks, err)) => (chunks, err),
            Some(Reply::Err(s)) => return Err(s),
            Some(other) => panic!("unexpected reply for IterateRange: {other:?}"),
        };
        let items = chunks
            .into_iter()
            .map(Ok)
            .chain(err.map(Err))
            .collect::<Vec<_>>();
        Ok(Response::new(Box::pin(tokio_stream::iter(items))))
    }

    async fn put(&self, req: Request<pb::PutRequest>) -> Result<Response<pb::PutResponse>, Status> {
        let md = req.metadata().clone();
        match self.0.reply(Recorded::Put(req.into_inner()), &md) {
            None => Ok(Response::new(pb::PutResponse::default())),
            Some(Reply::Put(r)) => Ok(Response::new(r)),
            Some(Reply::Err(s)) => Err(s),
            Some(other) => panic!("unexpected reply for Put: {other:?}"),
        }
    }

    async fn delete_range(
        &self,
        req: Request<pb::DeleteRangeRequest>,
    ) -> Result<Response<pb::DeleteRangeResponse>, Status> {
        let md = req.metadata().clone();
        match self.0.reply(Recorded::Delete(req.into_inner()), &md) {
            None => Ok(Response::new(pb::DeleteRangeResponse::default())),
            Some(Reply::Delete(r)) => Ok(Response::new(r)),
            Some(Reply::Err(s)) => Err(s),
            Some(other) => panic!("unexpected reply for DeleteRange: {other:?}"),
        }
    }

    async fn txn(&self, req: Request<pb::TxnRequest>) -> Result<Response<pb::TxnResponse>, Status> {
        let md = req.metadata().clone();
        match self.0.reply(Recorded::Txn(req.into_inner()), &md) {
            None => Ok(Response::new(pb::TxnResponse::default())),
            Some(Reply::Txn(r)) => Ok(Response::new(r)),
            Some(Reply::Err(s)) => Err(s),
            Some(other) => panic!("unexpected reply for Txn: {other:?}"),
        }
    }
}

struct WatchSvc(Fake);

#[tonic::async_trait]
impl Watch for WatchSvc {
    type WatchStream = ReceiverStream<Result<pb::WatchResponse, Status>>;

    async fn watch(
        &self,
        req: Request<Streaming<pb::WatchRequest>>,
    ) -> Result<Response<Self::WatchStream>, Status> {
        let mut requests = req.into_inner();
        let first = requests
            .message()
            .await?
            .ok_or_else(|| Status::invalid_argument("no create request"))?;
        let Some(pb::watch_request::RequestUnion::CreateRequest(create)) = first.request_union
        else {
            return Err(Status::invalid_argument(
                "first request is not a create request",
            ));
        };
        let script = {
            let mut s = self.0.0.lock().unwrap();
            s.watch_creates.push(create);
            s.scripts.pop_front()
        };
        let Some(script) = script else {
            return Err(Status::internal("no watch script left"));
        };
        let (tx, rx) = mpsc::channel(64);
        let fake = self.0.clone();
        tokio::spawn(async move {
            for r in script.responses {
                if tx.send(Ok(r)).await.is_err() {
                    break;
                }
            }
            if let Some(status) = script.error {
                let _ = tx.send(Err(status)).await;
            } else if script.end {
                // Dropping the sender ends the stream with OK.
            } else {
                // Stay open until the client closes its request half.
                while let Ok(Some(_)) = requests.message().await {}
                fake.0.lock().unwrap().watch_closed += 1;
            }
        });
        Ok(Response::new(ReceiverStream::new(rx)))
    }
}

struct ClusterSvc(Fake);

#[tonic::async_trait]
impl Cluster for ClusterSvc {
    async fn member_list(
        &self,
        _: Request<pb::MemberListRequest>,
    ) -> Result<Response<pb::MemberListResponse>, Status> {
        let s = self.0.0.lock().unwrap();
        match (&s.members, &s.replies.first()) {
            (Some(m), _) => Ok(Response::new(m.clone())),
            (None, Some(Reply::Err(e))) => Err(e.clone()),
            _ => Ok(Response::new(pb::MemberListResponse::default())),
        }
    }

    async fn status(
        &self,
        _: Request<pb::StatusRequest>,
    ) -> Result<Response<pb::StatusResponse>, Status> {
        let s = self.0.0.lock().unwrap();
        Ok(Response::new(s.status.clone().unwrap_or_default()))
    }
}

struct TablesSvc(Fake);

impl TablesSvc {
    fn check(&self, md: &tonic::metadata::MetadataMap) -> Result<(), Status> {
        let mut s = self.0.0.lock().unwrap();
        s.tables_metadata.push(md.clone());
        if let Some(token) = &s.tables_token {
            let want = format!("Bearer {token}");
            if md.get("authorization").and_then(|v| v.to_str().ok()) != Some(want.as_str()) {
                return Err(Status::unauthenticated("invalid token"));
            }
        }
        Ok(())
    }
}

#[tonic::async_trait]
impl Tables for TablesSvc {
    async fn create(
        &self,
        req: Request<pb::CreateTableRequest>,
    ) -> Result<Response<pb::CreateTableResponse>, Status> {
        self.check(req.metadata())?;
        let name = req.into_inner().name;
        let mut s = self.0.0.lock().unwrap();
        s.table_names.push(name);
        Ok(Response::new(pb::CreateTableResponse {
            id: s.table_names.len().to_string(),
        }))
    }

    async fn delete(
        &self,
        req: Request<pb::DeleteTableRequest>,
    ) -> Result<Response<pb::DeleteTableResponse>, Status> {
        self.check(req.metadata())?;
        let name = req.into_inner().name;
        self.0.0.lock().unwrap().table_names.retain(|n| *n != name);
        Ok(Response::new(pb::DeleteTableResponse {}))
    }

    async fn list(
        &self,
        req: Request<pb::ListTablesRequest>,
    ) -> Result<Response<pb::ListTablesResponse>, Status> {
        self.check(req.metadata())?;
        let s = self.0.0.lock().unwrap();
        Ok(Response::new(pb::ListTablesResponse {
            tables: s
                .table_names
                .iter()
                .enumerate()
                .map(|(i, n)| pb::TableInfo {
                    name: n.clone(),
                    id: (i + 1).to_string(),
                    config: None,
                })
                .collect(),
        }))
    }
}

/// A self-signed certificate for `localhost` and `127.0.0.1`: (cert PEM, key PEM).
pub fn test_certificate() -> (String, String) {
    test_certificate_for(&["localhost", "127.0.0.1"])
}

/// A self-signed certificate for the given names: (cert PEM, key PEM).
pub fn test_certificate_for(names: &[&str]) -> (String, String) {
    let params =
        rcgen::CertificateParams::new(names.iter().map(|n| n.to_string()).collect::<Vec<_>>())
            .unwrap();
    let key = rcgen::KeyPair::generate().unwrap();
    let cert = params.self_signed(&key).unwrap();
    (cert.pem(), key.serialize_pem())
}
