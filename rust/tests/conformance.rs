//! Runs the shared core conformance scenarios (`conformance/fixtures/core-sdk.json`) against a fake server.

mod common;

use armadakv::proto::mvcc::v1 as mvcc;
use armadakv::proto::regatta::v1 as pb;
use armadakv::{
    Client, Cmp, DeleteOptions, Error, GetOptions, Op, PutOptions, ResponseOp, WatchOptions,
};
use common::{Fake, Recorded, Reply, WatchScript};
use futures_util::StreamExt;
use serde_json::Value;
use tonic::{Code, Status};

fn fixture() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../conformance/fixtures/core-sdk.json"
    );
    serde_json::from_str(&std::fs::read_to_string(path).expect("read fixture"))
        .expect("parse fixture")
}

fn scenario(name: &str) -> Value {
    fixture()["scenarios"][name].clone()
}

fn s(v: &Value) -> String {
    v.as_str().unwrap_or_default().to_string()
}

fn i(v: &Value) -> i64 {
    v.as_i64().unwrap_or_default()
}

fn b(v: &Value) -> bool {
    v.as_bool().unwrap_or_default()
}

fn arr(v: &Value) -> Vec<Value> {
    v.as_array().cloned().unwrap_or_default()
}

fn header(v: &Value) -> Option<pb::ResponseHeader> {
    Some(pb::ResponseHeader {
        revision: v["revision"].as_u64().unwrap_or_default(),
        ..Default::default()
    })
}

fn kv(v: &Value) -> mvcc::KeyValue {
    mvcc::KeyValue {
        key: s(&v["key"]).into_bytes(),
        value: s(&v["value"]).into_bytes(),
        create_revision: i(&v["createRevision"]),
        mod_revision: i(&v["modRevision"]),
    }
}

fn kvs(v: &Value) -> Vec<mvcc::KeyValue> {
    arr(v).iter().map(kv).collect()
}

fn range_response(v: &Value) -> pb::RangeResponse {
    pb::RangeResponse {
        header: header(&v["header"]),
        kvs: kvs(&v["kvs"]),
        more: b(&v["more"]),
        count: i(&v["count"]),
    }
}

async fn connect(fake: &Fake) -> (Client, common::Running) {
    let server = fake.serve().await;
    let client = Client::builder()
        .endpoint(server.http())
        .build()
        .await
        .unwrap();
    (client, server)
}

/// Applies the range options of a fixture to get options.
fn get_options(o: &Value) -> GetOptions {
    let mut g = GetOptions::new();
    if !s(&o["rangeEnd"]).is_empty() {
        g = g.range_end(s(&o["rangeEnd"]));
    }
    if b(&o["prefix"]) {
        g = g.prefix();
    }
    if b(&o["serializable"]) {
        g = g.serializable();
    }
    if b(&o["keysOnly"]) {
        g = g.keys_only();
    }
    if b(&o["countOnly"]) {
        g = g.count_only();
    }
    if i(&o["limit"]) != 0 {
        g = g.limit(i(&o["limit"]));
    }
    g.min_mod_revision(i(&o["minModRevision"]))
        .max_mod_revision(i(&o["maxModRevision"]))
        .min_create_revision(i(&o["minCreateRevision"]))
        .max_create_revision(i(&o["maxCreateRevision"]))
}

fn assert_range_request(req: &pb::RangeRequest, sc: &Value) {
    let e = &sc["expectedRequest"];
    assert_eq!(req.table, s(&sc["table"]).into_bytes(), "table");
    assert_eq!(req.key, s(&sc["key"]).into_bytes(), "key");
    assert_eq!(req.range_end, s(&e["rangeEnd"]).into_bytes(), "range end");
    assert_eq!(req.limit, i(&e["limit"]), "limit");
    assert_eq!(req.linearizable, b(&e["linearizable"]), "linearizable");
    assert_eq!(req.keys_only, b(&e["keysOnly"]), "keysOnly");
    assert_eq!(req.count_only, b(&e["countOnly"]), "countOnly");
    assert_eq!(
        req.min_mod_revision,
        i(&e["minModRevision"]),
        "min mod revision"
    );
    assert_eq!(
        req.max_mod_revision,
        i(&e["maxModRevision"]),
        "max mod revision"
    );
    assert_eq!(
        req.min_create_revision,
        i(&e["minCreateRevision"]),
        "min create revision"
    );
    assert_eq!(
        req.max_create_revision,
        i(&e["maxCreateRevision"]),
        "max create revision"
    );
}

async fn run_get(name: &str) {
    let sc = scenario(name);
    let fake = Fake::with_replies(vec![Reply::Range(range_response(&sc["response"]))]);
    let (client, _server) = connect(&fake).await;
    let resp = client
        .table(s(&sc["table"]))
        .get_with(s(&sc["key"]), get_options(&sc["options"]))
        .await
        .unwrap();

    let Recorded::Range(req) = fake.single() else {
        panic!("expected a Range request")
    };
    assert_range_request(&req, &sc);
    let want = &sc["response"];
    assert_eq!(
        resp.header.revision,
        want["header"]["revision"].as_u64().unwrap()
    );
    assert_eq!(resp.kvs.len(), arr(&want["kvs"]).len());
    for (got, w) in resp.kvs.iter().zip(arr(&want["kvs"])) {
        assert_eq!(got.key, s(&w["key"]).into_bytes());
        assert_eq!(got.value, s(&w["value"]).into_bytes());
    }
    assert_eq!(resp.count, i(&want["count"]));
    assert_eq!(resp.more, b(&want["more"]));
}

#[tokio::test]
async fn get_default() {
    run_get("getDefault").await;
}

#[tokio::test]
async fn get_prefix_keys_only() {
    run_get("getPrefixKeysOnly").await;
}

#[tokio::test]
async fn get_count_only_range() {
    run_get("getCountOnlyRange").await;
}

#[tokio::test]
async fn get_revision_filters() {
    run_get("getRevisionFilters").await;
}

async fn run_iterate(name: &str) {
    let sc = scenario(name);
    let chunks: Vec<_> = arr(&sc["responseChunks"])
        .iter()
        .map(range_response)
        .collect();
    let fake = Fake::with_replies(vec![Reply::Iterate(chunks, None)]);
    let (client, _server) = connect(&fake).await;
    let stream = client
        .table(s(&sc["table"]))
        .iterate_with(s(&sc["key"]), get_options(&sc["options"]))
        .await
        .unwrap();
    let got: Vec<_> = stream.collect().await;

    let Recorded::IterateRange(req) = fake.single() else {
        panic!("expected an IterateRange request")
    };
    assert_range_request(&req, &sc);
    let want = arr(&sc["responseChunks"]);
    assert_eq!(got.len(), want.len(), "chunk count");
    for (got, w) in got.into_iter().zip(want) {
        let got = got.unwrap();
        assert_eq!(
            got.header.revision,
            w["header"]["revision"].as_u64().unwrap()
        );
        assert_eq!(got.kvs.len(), arr(&w["kvs"]).len());
        assert_eq!(got.kvs[0].key, s(&w["kvs"][0]["key"]).into_bytes());
        assert_eq!(got.kvs[0].value, s(&w["kvs"][0]["value"]).into_bytes());
        assert_eq!(got.count, i(&w["count"]));
    }
}

#[tokio::test]
async fn iterate_prefix() {
    run_iterate("iteratePrefix").await;
}

#[tokio::test]
async fn iterate_revision_filters() {
    run_iterate("iterateRevisionFilters").await;
}

#[tokio::test]
async fn put_prev_kv() {
    let sc = scenario("putPrevKV");
    let fake = Fake::with_replies(vec![Reply::Put(pb::PutResponse {
        header: header(&sc["response"]["header"]),
        prev_kv: Some(kv(&sc["response"]["prevKv"])),
    })]);
    let (client, _server) = connect(&fake).await;
    let resp = client
        .table(s(&sc["table"]))
        .put_with(s(&sc["key"]), s(&sc["value"]), PutOptions::new().prev_kv())
        .await
        .unwrap();

    let Recorded::Put(req) = fake.single() else {
        panic!("expected a Put request")
    };
    assert_eq!(req.table, s(&sc["table"]).into_bytes());
    assert_eq!(req.key, s(&sc["key"]).into_bytes());
    assert_eq!(req.value, s(&sc["value"]).into_bytes());
    assert_eq!(req.prev_kv, b(&sc["expectedRequest"]["prevKV"]));
    assert_eq!(
        resp.header.revision,
        sc["response"]["header"]["revision"].as_u64().unwrap()
    );
    let prev = resp.prev_kv.unwrap();
    assert_eq!(prev.key, s(&sc["response"]["prevKv"]["key"]).into_bytes());
    assert_eq!(
        prev.value,
        s(&sc["response"]["prevKv"]["value"]).into_bytes()
    );
}

async fn run_delete(name: &str, opts: DeleteOptions) {
    let sc = scenario(name);
    let r = &sc["response"];
    let fake = Fake::with_replies(vec![Reply::Delete(pb::DeleteRangeResponse {
        header: header(&r["header"]),
        deleted: i(&r["deleted"]),
        prev_kvs: kvs(&r["prevKvs"]),
    })]);
    let (client, _server) = connect(&fake).await;
    let resp = client
        .table(s(&sc["table"]))
        .delete_with(s(&sc["key"]), opts)
        .await
        .unwrap();

    let Recorded::Delete(req) = fake.single() else {
        panic!("expected a DeleteRange request")
    };
    assert_eq!(req.table, s(&sc["table"]).into_bytes());
    assert_eq!(req.key, s(&sc["key"]).into_bytes());
    assert_eq!(
        req.range_end,
        s(&sc["expectedRequest"]["rangeEnd"]).into_bytes()
    );
    assert_eq!(req.prev_kv, b(&sc["expectedRequest"]["prevKV"]));
    assert_eq!(resp.deleted, i(&r["deleted"]));
    assert_eq!(resp.prev_kvs.len(), arr(&r["prevKvs"]).len());
    if let Some(first) = arr(&r["prevKvs"]).first() {
        assert_eq!(resp.prev_kvs[0].key, s(&first["key"]).into_bytes());
    }
}

#[tokio::test]
async fn delete_prefix_prev_kv() {
    run_delete(
        "deletePrefixPrevKV",
        DeleteOptions::new().prefix().prev_kv(),
    )
    .await;
}

#[tokio::test]
async fn delete_range() {
    let sc = scenario("deleteRange");
    run_delete(
        "deleteRange",
        DeleteOptions::new().range_end(s(&sc["options"]["rangeEnd"])),
    )
    .await;
}

fn txn_ops(ops: &Value) -> Vec<Op> {
    arr(ops)
        .iter()
        .map(|o| {
            let key = s(&o["key"]);
            match s(&o["type"]).as_str() {
                "put" => Op::put(
                    key,
                    s(&o["value"]),
                    if b(&o["prevKV"]) {
                        PutOptions::new().prev_kv()
                    } else {
                        PutOptions::new()
                    },
                ),
                "delete" => Op::delete(
                    key,
                    if b(&o["prevKV"]) {
                        DeleteOptions::new().prev_kv()
                    } else {
                        DeleteOptions::new()
                    },
                ),
                "get" => Op::get(key, GetOptions::new()),
                other => panic!("unknown op type {other}"),
            }
        })
        .collect()
}

fn txn_response(r: &Value) -> pb::TxnResponse {
    use mvcc::response_op::{self, Response};
    pb::TxnResponse {
        header: header(&r["header"]),
        succeeded: b(&r["succeeded"]),
        responses: arr(&r["responses"])
            .iter()
            .map(|o| mvcc::ResponseOp {
                response: Some(match s(&o["type"]).as_str() {
                    "put" => Response::ResponsePut(response_op::Put {
                        prev_kv: o.get("prevKv").filter(|v| !v.is_null()).map(kv),
                    }),
                    "delete" => Response::ResponseDeleteRange(response_op::DeleteRange {
                        deleted: i(&o["deleted"]),
                        prev_kvs: kvs(&o["prevKvs"]),
                    }),
                    "get" => Response::ResponseRange(response_op::Range::default()),
                    other => panic!("unknown response type {other}"),
                }),
            })
            .collect(),
    }
}

async fn run_txn(name: &str) {
    let sc = scenario(name);
    let fake = Fake::with_replies(vec![Reply::Txn(txn_response(&sc["response"]))]);
    let (client, _server) = connect(&fake).await;
    assert_eq!(s(&sc["compare"]["result"]), "EQUAL");
    let resp = client
        .table(s(&sc["table"]))
        .txn()
        .when([Cmp::value(s(&sc["compare"]["key"])).equal(s(&sc["compare"]["value"]))])
        .then(txn_ops(&sc["success"]))
        .or_else(txn_ops(&sc["failure"]))
        .commit()
        .await
        .unwrap();

    let Recorded::Txn(req) = fake.single() else {
        panic!("expected a Txn request")
    };
    assert_eq!(req.table, s(&sc["table"]).into_bytes());
    assert_eq!(req.compare.len(), 1);
    assert_eq!(req.compare[0].key, s(&sc["compare"]["key"]).into_bytes());
    assert_eq!(
        req.compare[0].target_union,
        Some(mvcc::compare::TargetUnion::Value(
            s(&sc["compare"]["value"]).into_bytes()
        ))
    );
    assert_eq!(
        req.compare[0].result,
        mvcc::compare::CompareResult::Equal as i32
    );

    // Request ordering and per-op fields.
    for (got, want, branch) in [
        (&req.success, &sc["success"], "success"),
        (&req.failure, &sc["failure"], "failure"),
    ] {
        let want = arr(want);
        assert_eq!(got.len(), want.len(), "{branch} op count");
        for (g, w) in got.iter().zip(want) {
            use mvcc::request_op::Request;
            match (g.request.as_ref().unwrap(), s(&w["type"]).as_str()) {
                (Request::RequestPut(p), "put") => {
                    assert_eq!(p.key, s(&w["key"]).into_bytes());
                    assert_eq!(p.value, s(&w["value"]).into_bytes());
                    assert_eq!(p.prev_kv, b(&w["prevKV"]));
                }
                (Request::RequestDeleteRange(d), "delete") => {
                    assert_eq!(d.key, s(&w["key"]).into_bytes());
                    assert_eq!(d.prev_kv, b(&w["prevKV"]));
                }
                (Request::RequestRange(r), "get") => assert_eq!(r.key, s(&w["key"]).into_bytes()),
                (got, want) => panic!("unexpected {branch} op ordering: {got:?} vs {want}"),
            }
        }
    }

    // Response ordering.
    let want = &sc["response"];
    assert_eq!(
        resp.header.revision,
        want["header"]["revision"].as_u64().unwrap()
    );
    assert_eq!(resp.succeeded, b(&want["succeeded"]));
    let wr = arr(&want["responses"]);
    assert_eq!(resp.responses.len(), wr.len());
    for (got, w) in resp.responses.iter().zip(wr) {
        match (got, s(&w["type"]).as_str()) {
            (ResponseOp::Put(p), "put") => {
                assert_eq!(
                    p.prev_kv.as_ref().unwrap().key,
                    s(&w["prevKv"]["key"]).into_bytes()
                );
            }
            (ResponseOp::Delete(d), "delete") => {
                assert_eq!(d.deleted, i(&w["deleted"]));
                assert_eq!(d.prev_kvs[0].key, s(&w["prevKvs"][0]["key"]).into_bytes());
            }
            (ResponseOp::Get(_), "get") => {}
            (got, want) => panic!("unexpected response ordering: {got:?} vs {want}"),
        }
    }
}

#[tokio::test]
async fn txn_compare_and_ops() {
    run_txn("txnCompareAndOps").await;
}

#[tokio::test]
async fn txn_failure_ops() {
    run_txn("txnFailureOps").await;
}

/// Builds the compare of a `txnCompareTargets` case through the SDK.
fn build_cmp(c: &Value) -> Cmp {
    let key = s(&c["key"]);
    let (value, revision) = (s(&c["value"]), i(&c["revision"]));
    let range_end = s(&c["rangeEnd"]);
    let result = s(&c["result"]);
    let target = s(&c["target"]);

    macro_rules! ranged {
        ($t:expr) => {{
            let t = $t;
            if b(&c["prefix"]) {
                t.with_prefix()
            } else if !range_end.is_empty() {
                t.with_range(range_end.clone())
            } else {
                t
            }
        }};
    }
    macro_rules! operator {
        ($t:expr, $operand:expr) => {
            match result.as_str() {
                "EQUAL" => $t.equal($operand),
                "NOT_EQUAL" => $t.not_equal($operand),
                "GREATER" => $t.greater($operand),
                "LESS" => $t.less($operand),
                r => panic!("unknown result {r}"),
            }
        };
    }
    match target.as_str() {
        "EXISTS" => ranged!(Cmp::value(key)).exists(),
        "VALUE" => operator!(ranged!(Cmp::value(key)), value),
        "CREATE" => operator!(ranged!(Cmp::create_revision(key)), revision),
        "MOD" => operator!(ranged!(Cmp::mod_revision(key)), revision),
        t => panic!("unknown compare target {t}"),
    }
}

#[tokio::test]
async fn txn_get_revision_filters() {
    let sc = scenario("txnGetRevisionFilters");
    let fake = Fake::with_replies(vec![Reply::Txn(pb::TxnResponse {
        succeeded: true,
        ..Default::default()
    })]);
    let (client, _server) = connect(&fake).await;
    client
        .table(s(&sc["table"]))
        .txn()
        .then([Op::get(s(&sc["key"]), get_options(&sc["options"]))])
        .commit()
        .await
        .unwrap();

    let Recorded::Txn(req) = fake.single() else {
        panic!("expected a Txn request")
    };
    assert_eq!(req.success.len(), 1);
    let Some(mvcc::request_op::Request::RequestRange(got)) = &req.success[0].request else {
        panic!("expected a range op")
    };
    let want = &sc["expectedRequest"];
    assert_eq!(got.key, s(&sc["key"]).into_bytes());
    assert_eq!(got.range_end, s(&want["rangeEnd"]).into_bytes());
    assert_eq!(got.limit, i(&want["limit"]));
    assert_eq!(got.keys_only, b(&want["keysOnly"]));
    assert_eq!(got.count_only, b(&want["countOnly"]));
    assert_eq!(got.min_mod_revision, i(&want["minModRevision"]));
    assert_eq!(got.max_mod_revision, i(&want["maxModRevision"]));
    assert_eq!(got.min_create_revision, i(&want["minCreateRevision"]));
    assert_eq!(got.max_create_revision, i(&want["maxCreateRevision"]));
}

#[tokio::test]
async fn txn_compare_targets() {
    let sc = scenario("txnCompareTargets");
    let cases = arr(&sc["cases"]);
    assert!(!cases.is_empty(), "txnCompareTargets has no cases");
    for c in cases {
        let name = s(&c["name"]);
        let fake = Fake::with_replies(vec![Reply::Txn(pb::TxnResponse {
            succeeded: true,
            ..Default::default()
        })]);
        let (client, _server) = connect(&fake).await;
        client
            .table(s(&sc["table"]))
            .txn()
            .when([build_cmp(&c)])
            .commit()
            .await
            .unwrap();

        let Recorded::Txn(req) = fake.single() else {
            panic!("expected a Txn request")
        };
        assert_eq!(req.table, s(&sc["table"]).into_bytes(), "{name}: table");
        assert_eq!(req.compare.len(), 1, "{name}: compare count");
        let got = &req.compare[0];
        let want = &c["expected"];
        assert_eq!(got.key, s(&c["key"]).into_bytes(), "{name}: key");
        assert_eq!(
            got.range_end,
            s(&want["rangeEnd"]).into_bytes(),
            "{name}: range end"
        );
        assert_eq!(
            mvcc::compare::CompareTarget::try_from(got.target)
                .unwrap()
                .as_str_name(),
            s(&want["target"]),
            "{name}: target"
        );
        assert_eq!(
            mvcc::compare::CompareResult::try_from(got.result)
                .unwrap()
                .as_str_name(),
            s(&want["result"]),
            "{name}: result"
        );
        use mvcc::compare::TargetUnion;
        match (s(&want["targetUnion"]).as_str(), &got.target_union) {
            ("none", None) => {}
            ("value", Some(TargetUnion::Value(v))) => {
                assert_eq!(*v, s(&want["value"]).into_bytes(), "{name}")
            }
            ("createRevision", Some(TargetUnion::CreateRevision(r))) => {
                assert_eq!(*r, i(&want["revision"]), "{name}")
            }
            ("modRevision", Some(TargetUnion::ModRevision(r))) => {
                assert_eq!(*r, i(&want["revision"]), "{name}")
            }
            (w, g) => panic!("{name}: expected target union {w}, got {g:?}"),
        }
    }
}

#[tokio::test]
async fn get_unavailable_error() {
    let sc = scenario("getUnavailableError");
    let fake = Fake::with_replies(vec![Reply::Err(Status::unavailable(
        "conformance unavailable",
    ))]);
    let (client, _server) = connect(&fake).await;
    let err = client
        .table(s(&sc["table"]))
        .get(s(&sc["key"]))
        .await
        .unwrap_err();
    assert_eq!(err.code(), Some(Code::Unavailable), "got {err}");
    assert_eq!(s(&sc["code"]), "UNAVAILABLE");
}

#[tokio::test]
async fn member_list() {
    let sc = scenario("memberList");
    let fake = Fake::with_members(pb::MemberListResponse {
        cluster: s(&sc["cluster"]),
        members: arr(&sc["members"])
            .iter()
            .map(|m| pb::Member {
                id: s(&m["id"]),
                name: s(&m["name"]),
                peer_ur_ls: arr(&m["peerURLs"]).iter().map(s).collect(),
                client_ur_ls: arr(&m["clientURLs"]).iter().map(s).collect(),
            })
            .collect(),
    });
    let (client, _server) = connect(&fake).await;
    let resp = client.member_list().await.unwrap();
    assert_eq!(resp.cluster, s(&sc["cluster"]));
    assert_eq!(resp.members.len(), arr(&sc["members"]).len());
    assert_eq!(resp.members[0].name, s(&sc["members"][0]["name"]));
    assert_eq!(
        resp.members[0].client_urls[0],
        s(&sc["members"][0]["clientURLs"][0])
    );
    assert_eq!(
        resp.members[0].peer_urls[0],
        s(&sc["members"][0]["peerURLs"][0])
    );
}

// ---- Watch ----

fn watch_event(v: &Value) -> mvcc::Event {
    mvcc::Event {
        r#type: match s(&v["type"]).as_str() {
            "PUT" => mvcc::event::EventType::Put as i32,
            "DELETE" => mvcc::event::EventType::Delete as i32,
            t => panic!("unknown event type {t}"),
        },
        kv: Some(kv(&v["kv"])),
        prev_kv: v.get("prevKv").filter(|p| !p.is_null()).map(kv),
    }
}

fn status_for(code: &str) -> Status {
    let code = match code {
        "UNAVAILABLE" => Code::Unavailable,
        "PERMISSION_DENIED" => Code::PermissionDenied,
        "INTERNAL" => Code::Internal,
        other => panic!("unknown stream error code {other}"),
    };
    Status::new(code, "conformance stream error")
}

fn watch_options(o: &Value) -> WatchOptions {
    let mut w = WatchOptions::new();
    if !s(&o["rangeEnd"]).is_empty() {
        w = w.range_end(s(&o["rangeEnd"]));
    }
    if b(&o["prefix"]) {
        w = w.prefix();
    }
    if i(&o["startRevision"]) != 0 {
        w = w.start_revision(i(&o["startRevision"]));
    }
    if b(&o["prevKV"]) {
        w = w.prev_kv();
    }
    if b(&o["progressNotify"]) {
        w = w.progress_notify();
    }
    if b(&o["filterPut"]) {
        w = w.filter_put();
    }
    if b(&o["filterDelete"]) {
        w = w.filter_delete();
    }
    w
}

fn assert_kv(got: &armadakv::KeyValue, want: &Value, field: &str) {
    assert_eq!(got.key, s(&want["key"]).into_bytes(), "{field} key");
    assert_eq!(got.value, s(&want["value"]).into_bytes(), "{field} value");
    assert_eq!(
        got.create_revision,
        i(&want["createRevision"]),
        "{field} create revision"
    );
    assert_eq!(
        got.mod_revision,
        i(&want["modRevision"]),
        "{field} mod revision"
    );
}

async fn run_watch(name: &str) {
    let sc = scenario(name);
    let streams = arr(&sc["streams"]);
    assert!(!streams.is_empty(), "watch scenario has no streams");
    let scripts = streams
        .iter()
        .map(|st| WatchScript {
            responses: arr(&st["responses"])
                .iter()
                .map(|r| pb::WatchResponse {
                    header: header(&r["header"]),
                    watch_id: 1,
                    created: b(&r["created"]),
                    canceled: b(&r["canceled"]),
                    compact_revision: i(&r["compactRevision"]),
                    cancel_reason: s(&r["cancelReason"]),
                    fragment: b(&r["fragment"]),
                    events: arr(&r["events"]).iter().map(watch_event).collect(),
                })
                .collect(),
            error: st
                .get("error")
                .filter(|e| !e.is_null() && !s(e).is_empty())
                .map(|e| status_for(&s(e))),
            end: false,
        })
        .collect();
    let fake = Fake::with_watch(scripts);
    let (client, _server) = connect(&fake).await;

    let expected = arr(&sc["expectedResponses"]);
    let expected_error = sc.get("expectedError").filter(|e| !e.is_null()).cloned();
    let mut stream = client
        .table(s(&sc["table"]))
        .watch_with(s(&sc["key"]), watch_options(&sc["options"]));
    let mut got = Vec::new();
    let mut got_err = None;
    // The last fake stream stays open, so a lost response would otherwise wait forever.
    let consume = async {
        while let Some(item) = stream.next().await {
            match item {
                Ok(r) => {
                    got.push(r);
                    if expected_error.is_none() && got.len() == expected.len() {
                        break;
                    }
                }
                Err(e) => {
                    got_err = Some(e);
                    break;
                }
            }
        }
    };
    tokio::time::timeout(std::time::Duration::from_secs(10), consume)
        .await
        .unwrap_or_else(|_| panic!("{name}: watch did not deliver the expected responses in 10s"));
    drop(stream);

    assert_eq!(got.len(), expected.len(), "watch response count");
    for (r, want) in got.iter().zip(&expected) {
        assert_eq!(
            r.header.revision,
            want["revision"].as_u64().unwrap(),
            "revision"
        );
        assert_eq!(
            r.is_progress_notify(),
            b(&want["progressNotify"]),
            "progress notify"
        );
        let events = arr(&want["events"]);
        assert_eq!(r.events.len(), events.len(), "event count");
        for (ev, w) in r.events.iter().zip(events) {
            assert_eq!(ev.event_type.to_string(), s(&w["type"]), "event type");
            assert_kv(&ev.kv, &w["kv"], "event kv");
            match w.get("prevKv").filter(|p| !p.is_null()) {
                None => assert!(ev.prev_kv.is_none(), "event prev kv unset"),
                Some(p) => assert_kv(
                    ev.prev_kv.as_ref().expect("event prev kv"),
                    p,
                    "event prev kv",
                ),
            }
        }
    }

    match (&expected_error, got_err) {
        (None, None) => {}
        (None, Some(e)) => panic!("unexpected watch error: {e}"),
        (Some(e), got) => match (s(&e["type"]).as_str(), got) {
            (
                "compacted",
                Some(Error::Compacted {
                    compact_revision, ..
                }),
            ) => {
                assert_eq!(compact_revision, i(&e["compactRevision"]));
            }
            ("canceled", Some(Error::WatchCanceled { reason })) => {
                assert_eq!(reason, s(&e["reason"]))
            }
            (t, got) => panic!("expected {t} error, got {got:?}"),
        },
    }

    let reqs = fake.watch_creates();
    let wants = arr(&sc["expectedRequests"]);
    assert_eq!(reqs.len(), wants.len(), "watch create request count");
    for (req, want) in reqs.iter().zip(wants) {
        assert_eq!(req.table, s(&sc["table"]).into_bytes(), "watch table");
        assert_eq!(req.key, s(&sc["key"]).into_bytes(), "watch key");
        assert_eq!(
            req.range_end,
            s(&want["rangeEnd"]).into_bytes(),
            "watch range end"
        );
        assert_eq!(
            req.start_revision,
            i(&want["startRevision"]),
            "watch start revision"
        );
        assert_eq!(req.prev_kv, b(&want["prevKV"]), "watch prevKV");
        assert_eq!(
            req.progress_notify,
            b(&want["progressNotify"]),
            "watch progress notify"
        );
        assert_eq!(req.fragment, b(&want["fragment"]), "watch fragment");
        let filters: Vec<String> = req
            .filters
            .iter()
            .map(|f| {
                pb::watch_create_request::FilterType::try_from(*f)
                    .unwrap()
                    .as_str_name()
                    .to_string()
            })
            .collect();
        let want_filters: Vec<String> = arr(&want["filters"]).iter().map(s).collect();
        assert_eq!(filters, want_filters, "watch filters");
    }
}

#[tokio::test]
async fn watch_options_scenario() {
    run_watch("watchOptions").await;
}

#[tokio::test]
async fn watch_filters() {
    run_watch("watchFilters").await;
}

#[tokio::test]
async fn watch_fragments() {
    run_watch("watchFragments").await;
}

#[tokio::test]
async fn watch_progress_resume() {
    run_watch("watchProgressResume").await;
}

#[tokio::test]
async fn watch_resume_after_events() {
    run_watch("watchResumeAfterEvents").await;
}

#[tokio::test]
async fn watch_resume_start_now() {
    run_watch("watchResumeStartNow").await;
}

#[tokio::test]
async fn watch_compacted() {
    run_watch("watchCompacted").await;
}

#[tokio::test]
async fn watch_create_canceled() {
    run_watch("watchCreateCanceled").await;
}

/// Every scenario of the fixture is covered by a test above.
#[test]
fn every_scenario_is_covered() {
    let covered = [
        "getDefault",
        "getPrefixKeysOnly",
        "getCountOnlyRange",
        "getRevisionFilters",
        "iteratePrefix",
        "iterateRevisionFilters",
        "putPrevKV",
        "deletePrefixPrevKV",
        "deleteRange",
        "txnCompareAndOps",
        "txnFailureOps",
        "txnGetRevisionFilters",
        "txnCompareTargets",
        "getUnavailableError",
        "memberList",
        "watchOptions",
        "watchFilters",
        "watchFragments",
        "watchProgressResume",
        "watchResumeAfterEvents",
        "watchResumeStartNow",
        "watchCompacted",
        "watchCreateCanceled",
    ];
    let f = fixture();
    let mut names: Vec<_> = f["scenarios"]
        .as_object()
        .unwrap()
        .keys()
        .cloned()
        .collect();
    names.sort();
    let mut want: Vec<_> = covered.iter().map(|s| s.to_string()).collect();
    want.sort();
    assert_eq!(names, want, "fixture scenarios changed; cover the new ones");
}
