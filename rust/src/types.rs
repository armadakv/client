//! Response types of the SDK.

use crate::proto::mvcc::v1 as mvcc;
use crate::proto::regatta::v1 as pb;

/// A key-value pair with its revisions.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct KeyValue {
    /// The key.
    pub key: Vec<u8>,
    /// Revision at which the current incarnation of the key was created; 0 for a missing key.
    pub create_revision: i64,
    /// Revision of the last write to the key; 0 for a missing key.
    pub mod_revision: i64,
    /// The value; empty for keys-only reads and for the key of a delete event.
    pub value: Vec<u8>,
}

impl KeyValue {
    /// The key as UTF-8, replacing invalid sequences.
    pub fn key_str(&self) -> std::borrow::Cow<'_, str> {
        String::from_utf8_lossy(&self.key)
    }

    /// The value as UTF-8, replacing invalid sequences.
    pub fn value_str(&self) -> std::borrow::Cow<'_, str> {
        String::from_utf8_lossy(&self.value)
    }
}

impl From<mvcc::KeyValue> for KeyValue {
    fn from(kv: mvcc::KeyValue) -> Self {
        KeyValue {
            key: kv.key,
            create_revision: kv.create_revision,
            mod_revision: kv.mod_revision,
            value: kv.value,
        }
    }
}

pub(crate) fn kvs(v: Vec<mvcc::KeyValue>) -> Vec<KeyValue> {
    v.into_iter().map(KeyValue::from).collect()
}

/// The header of a server response.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ResponseHeader {
    /// Shard that served the request.
    pub shard_id: u64,
    /// Replica that served the request.
    pub replica_id: u64,
    /// The store revision when the response was produced.
    pub revision: u64,
    /// Raft term of the replica.
    pub raft_term: u64,
    /// Raft leader of the shard.
    pub raft_leader_id: u64,
}

impl From<Option<pb::ResponseHeader>> for ResponseHeader {
    fn from(h: Option<pb::ResponseHeader>) -> Self {
        let h = h.unwrap_or_default();
        ResponseHeader {
            shard_id: h.shard_id,
            replica_id: h.replica_id,
            revision: h.revision,
            raft_term: h.raft_term,
            raft_leader_id: h.raft_leader_id,
        }
    }
}

/// The result of a get, or of one chunk of an iterate.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct GetResponse {
    /// Response header.
    pub header: ResponseHeader,
    /// The matched key-value pairs; empty for count-only reads.
    pub kvs: Vec<KeyValue>,
    /// Whether the range holds more keys than were returned, for example because of a limit.
    pub more: bool,
    /// The number of keys in the range, when requested.
    pub count: i64,
}

/// The result of a put.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct PutResponse {
    /// Response header.
    pub header: ResponseHeader,
    /// The previous key-value pair, when requested and the key existed.
    pub prev_kv: Option<KeyValue>,
}

/// The result of a delete.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct DeleteResponse {
    /// Response header.
    pub header: ResponseHeader,
    /// The number of deleted keys. It is only filled in when the request sets
    /// [`DeleteOptions::count`](crate::DeleteOptions::count) or
    /// [`DeleteOptions::prev_kv`](crate::DeleteOptions::prev_kv); otherwise it is 0 even when keys were
    /// deleted.
    pub deleted: i64,
    /// The deleted key-value pairs, when requested.
    pub prev_kvs: Vec<KeyValue>,
}

/// One operation result of a transaction, in the order of the operations that were run.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ResponseOp {
    /// Result of a get.
    Get(GetResponse),
    /// Result of a put.
    Put(PutResponse),
    /// Result of a delete.
    Delete(DeleteResponse),
}

impl ResponseOp {
    /// The get result, if this is one.
    pub fn as_get(&self) -> Option<&GetResponse> {
        match self {
            ResponseOp::Get(r) => Some(r),
            _ => None,
        }
    }

    /// The put result, if this is one.
    pub fn as_put(&self) -> Option<&PutResponse> {
        match self {
            ResponseOp::Put(r) => Some(r),
            _ => None,
        }
    }

    /// The delete result, if this is one.
    pub fn as_delete(&self) -> Option<&DeleteResponse> {
        match self {
            ResponseOp::Delete(r) => Some(r),
            _ => None,
        }
    }
}

/// The result of a transaction.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct TxnResponse {
    /// Response header.
    pub header: ResponseHeader,
    /// Whether the comparisons held, so the `then` operations ran; otherwise the `or_else` ones did.
    pub succeeded: bool,
    /// The results of the operations of the branch that ran.
    pub responses: Vec<ResponseOp>,
}

impl From<mvcc::ResponseOp> for Option<ResponseOp> {
    fn from(op: mvcc::ResponseOp) -> Self {
        use mvcc::response_op::Response;
        Some(match op.response? {
            Response::ResponseRange(r) => ResponseOp::Get(GetResponse {
                header: ResponseHeader::default(),
                kvs: kvs(r.kvs),
                more: r.more,
                count: r.count,
            }),
            Response::ResponsePut(r) => ResponseOp::Put(PutResponse {
                header: ResponseHeader::default(),
                prev_kv: r.prev_kv.map(KeyValue::from),
            }),
            Response::ResponseDeleteRange(r) => ResponseOp::Delete(DeleteResponse {
                header: ResponseHeader::default(),
                deleted: r.deleted,
                prev_kvs: kvs(r.prev_kvs),
            }),
        })
    }
}

/// The type of a watch [`Event`].
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum EventType {
    /// A key was created or updated.
    Put,
    /// A key was deleted.
    Delete,
}

impl std::fmt::Display for EventType {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            EventType::Put => "PUT",
            EventType::Delete => "DELETE",
        })
    }
}

/// A change to a key.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Event {
    /// Whether the key was put or deleted.
    pub event_type: EventType,
    /// The key-value pair after the event; for a delete it holds the key and revisions only.
    pub kv: KeyValue,
    /// The key-value pair before the event, when requested with
    /// [`WatchOptions::prev_kv`](crate::WatchOptions::prev_kv) and available.
    pub prev_kv: Option<KeyValue>,
}

impl Event {
    /// Whether the event creates the key.
    pub fn is_create(&self) -> bool {
        self.event_type == EventType::Put && self.kv.create_revision == self.kv.mod_revision
    }

    /// Whether the event updates an existing key.
    pub fn is_modify(&self) -> bool {
        self.event_type == EventType::Put && self.kv.create_revision != self.kv.mod_revision
    }
}

impl From<mvcc::Event> for Event {
    fn from(ev: mvcc::Event) -> Self {
        Event {
            event_type: if ev.r#type == mvcc::event::EventType::Delete as i32 {
                EventType::Delete
            } else {
                EventType::Put
            },
            kv: ev.kv.map(KeyValue::from).unwrap_or_default(),
            prev_kv: ev.prev_kv.map(KeyValue::from),
        }
    }
}

/// The events of one or more complete revisions, or none for a progress notification.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct WatchResponse {
    /// Response header; its revision is the store revision when the response was produced.
    pub header: ResponseHeader,
    /// The delivered events; empty for a progress notification.
    pub events: Vec<Event>,
}

impl WatchResponse {
    /// Whether this is a progress notification: every event up to `header.revision` has been delivered.
    pub fn is_progress_notify(&self) -> bool {
        self.events.is_empty()
    }
}

/// A member of the cluster.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Member {
    /// Member id.
    pub id: String,
    /// Member name.
    pub name: String,
    /// URLs the member uses for peer traffic.
    pub peer_urls: Vec<String>,
    /// URLs clients can reach the member at.
    pub client_urls: Vec<String>,
}

/// The cluster membership.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct MemberListResponse {
    /// Cluster name.
    pub cluster: String,
    /// The members.
    pub members: Vec<Member>,
}

impl From<pb::MemberListResponse> for MemberListResponse {
    fn from(r: pb::MemberListResponse) -> Self {
        MemberListResponse {
            cluster: r.cluster,
            members: r
                .members
                .into_iter()
                .map(|m| Member {
                    id: m.id,
                    name: m.name,
                    peer_urls: m.peer_ur_ls,
                    client_urls: m.client_ur_ls,
                })
                .collect(),
        }
    }
}

/// The status of a table on one member.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct TableStatus {
    /// Leader of the table's shard.
    pub leader: String,
    /// Raft index.
    pub raft_index: u64,
    /// Raft term.
    pub raft_term: u64,
    /// Applied raft index.
    pub raft_applied_index: u64,
}

/// The status of one member.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct StatusResponse {
    /// Member id.
    pub id: String,
    /// Semver version of the member.
    pub version: String,
    /// Additional server info.
    pub info: String,
    /// Status of the tables of the member, by table name.
    pub tables: std::collections::BTreeMap<String, TableStatus>,
    /// Alarm and health information.
    pub errors: Vec<String>,
    /// The member configuration (a JSON object), when present.
    pub config: Option<serde_json::Value>,
}

/// Information about a table.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct TableInfo {
    /// Table id.
    pub id: String,
    /// Table name.
    pub name: String,
    /// Table configuration (a JSON object), when present.
    pub config: Option<serde_json::Value>,
}

/// The result of creating a table.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct CreateTableResponse {
    /// Id of the created table.
    pub id: String,
}

/// The result of deleting a table.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct DeleteTableResponse {}

/// The registered tables.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct ListTablesResponse {
    /// The tables.
    pub tables: Vec<TableInfo>,
}

pub(crate) fn struct_to_json(s: prost_types::Struct) -> serde_json::Value {
    serde_json::Value::Object(
        s.fields
            .into_iter()
            .map(|(k, v)| (k, value_to_json(v)))
            .collect(),
    )
}

fn value_to_json(v: prost_types::Value) -> serde_json::Value {
    use prost_types::value::Kind;
    match v.kind {
        None | Some(Kind::NullValue(_)) => serde_json::Value::Null,
        Some(Kind::NumberValue(n)) => serde_json::Number::from_f64(n)
            .map(|n| {
                // Whole numbers round-trip as integers.
                if n.as_f64()
                    .is_some_and(|f| f.fract() == 0.0 && f.abs() < 9.0e15)
                {
                    serde_json::Value::from(n.as_f64().unwrap() as i64)
                } else {
                    serde_json::Value::Number(n)
                }
            })
            .unwrap_or(serde_json::Value::Null),
        Some(Kind::StringValue(s)) => serde_json::Value::String(s),
        Some(Kind::BoolValue(b)) => serde_json::Value::Bool(b),
        Some(Kind::StructValue(s)) => struct_to_json(s),
        Some(Kind::ListValue(l)) => {
            serde_json::Value::Array(l.values.into_iter().map(value_to_json).collect())
        }
    }
}
