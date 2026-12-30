//! Black-box conformance against a real Armada container (`conformance/fixtures/blackbox-core.json`).
//!
//! Opt-in: set `ARMADA_BLACKBOX=1` (needs Docker). `ARMADA_IMAGE` overrides the image and
//! `ARMADA_IMAGE_PLATFORM` the platform (default `linux/amd64`).

mod common;

use std::process::Command;
use std::time::{Duration, Instant};

use armadakv::{
    Client, Cmp, DeleteOptions, Error, GetOptions, Op, PutOptions, Table, TlsConfig, WatchOptions,
};
use futures_util::StreamExt;
use serde_json::Value;

const DEFAULT_IMAGE: &str = "ghcr.io/armadakv/armada:v0.5.0";
const DEFAULT_PLATFORM: &str = "linux/amd64";

fn enabled() -> bool {
    if std::env::var("ARMADA_BLACKBOX").as_deref() != Ok("1") {
        eprintln!("set ARMADA_BLACKBOX=1 to enable black-box conformance tests");
        return false;
    }
    if Command::new("docker").arg("--version").output().is_err() {
        eprintln!("docker binary unavailable");
        return false;
    }
    true
}

fn fixture() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../conformance/fixtures/blackbox-core.json"
    );
    serde_json::from_str(&std::fs::read_to_string(path).expect("read fixture"))
        .expect("parse fixture")
}

fn image(fixture: &Value) -> String {
    std::env::var("ARMADA_IMAGE")
        .ok()
        .filter(|i| !i.is_empty())
        .or_else(|| fixture["image"].as_str().map(str::to_string))
        .unwrap_or_else(|| DEFAULT_IMAGE.to_string())
}

fn platform() -> String {
    std::env::var("ARMADA_IMAGE_PLATFORM")
        .ok()
        .filter(|p| !p.is_empty())
        .unwrap_or_else(|| DEFAULT_PLATFORM.to_string())
}

fn docker(args: &[&str]) -> String {
    let out = Command::new("docker")
        .args(args)
        .output()
        .expect("run docker");
    assert!(
        out.status.success(),
        "docker {args:?} failed: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8_lossy(&out.stdout).trim().to_string()
}

/// A running Armada container; it is removed when dropped.
struct Container {
    id: String,
    port: u16,
}

impl Drop for Container {
    fn drop(&mut self) {
        if std::env::var("ARMADA_BLACKBOX_KEEP").as_deref() == Ok("1") {
            return;
        }
        let _ = Command::new("docker").args(["rm", "-f", &self.id]).output();
    }
}

impl Container {
    /// Starts a single-node Armada. `tls` is a (cert PEM, key PEM) pair that makes the API serve TLS, and
    /// `extra` are additional server flags.
    fn start(
        image: &str,
        platform: &str,
        tls: Option<(&str, &str)>,
        extra: &[String],
    ) -> Container {
        let api = if tls.is_some() {
            "https://0.0.0.0:8443"
        } else {
            "http://0.0.0.0:8443"
        };
        let mut args: Vec<String> = [
            "create",
            "--platform",
            platform,
            "-p",
            "127.0.0.1::8443",
            image,
            "leader",
            "--dev-mode",
            "--memberlist.cluster-name",
            "blackbox-conformance",
            "--memberlist.node-name",
            "armada-1",
            "--api.address",
            api,
            "--api.advertise-address",
            api,
            "--rest.address",
            "http://0.0.0.0:8079",
            "--raft.state-machine-dir",
            "/tmp/stable",
            "--raft.node-host-dir",
            "/tmp/raft",
            "--raft.address",
            "127.0.0.1:5012",
            "--raft.initial-members",
            "127.0.0.1:5012",
            "--tables.names=default",
        ]
        .iter()
        .map(|s| s.to_string())
        .collect();
        if tls.is_some() {
            args.extend(
                [
                    "--api.cert-filename",
                    "/armada-tls/server.pem",
                    "--api.key-filename",
                    "/armada-tls/server.key",
                ]
                .iter()
                .map(|s| s.to_string()),
            );
        }
        args.extend(extra.iter().cloned());
        let id = docker(&args.iter().map(String::as_str).collect::<Vec<_>>());
        let mut container = Container {
            id: id.clone(),
            port: 0,
        };

        if let Some((cert, key)) = tls {
            // `docker cp` needs an existing destination, so copy a directory to the root of the filesystem.
            let dir = std::env::temp_dir().join(format!(
                "armada-tls-{}-{}",
                std::process::id(),
                &id[..12]
            ));
            let tls_dir = dir.join("armada-tls");
            std::fs::create_dir_all(&tls_dir).unwrap();
            for (name, content) in [("server.pem", cert), ("server.key", key)] {
                let path = tls_dir.join(name);
                std::fs::write(&path, content).unwrap();
                #[cfg(unix)]
                {
                    use std::os::unix::fs::PermissionsExt;
                    std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o644))
                        .unwrap();
                }
            }
            docker(&["cp", tls_dir.to_str().unwrap(), &format!("{id}:/")]);
            let _ = std::fs::remove_dir_all(dir);
        }
        docker(&["start", &id]);

        // Ready once the raft leader of the default shard is elected.
        let deadline = Instant::now() + Duration::from_secs(120);
        loop {
            let out = Command::new("docker")
                .args(["logs", &id])
                .output()
                .expect("docker logs");
            let logs = format!(
                "{}{}",
                String::from_utf8_lossy(&out.stdout),
                String::from_utf8_lossy(&out.stderr)
            );
            if logs.contains("raft: storage.leaderUpdated {ShardID:1000 ReplicaID:1 Term:")
                && logs.contains("LeaderID:1}")
            {
                break;
            }
            assert!(
                Instant::now() < deadline,
                "Armada did not become ready:\n{logs}"
            );
            std::thread::sleep(Duration::from_millis(300));
        }

        let mapped = docker(&["port", &id, "8443/tcp"]);
        let port = mapped
            .lines()
            .next()
            .and_then(|l| l.rsplit(':').next())
            .and_then(|p| p.parse().ok())
            .unwrap_or_else(|| panic!("cannot parse mapped port from {mapped:?}"));
        container.port = port;
        container
    }

    fn host(&self) -> String {
        format!("127.0.0.1:{}", self.port)
    }
}

fn s(v: &Value) -> String {
    v.as_str().unwrap_or_default().to_string()
}

fn arr(v: &Value) -> Vec<Value> {
    v.as_array().cloned().unwrap_or_default()
}

fn keys_of(kvs: &[armadakv::KeyValue]) -> Vec<String> {
    kvs.iter().map(|kv| kv.key_str().into_owned()).collect()
}

fn sorted(mut v: Vec<String>) -> Vec<String> {
    v.sort();
    v
}

fn strings(v: &Value) -> Vec<String> {
    arr(v).iter().map(s).collect()
}

async fn seed(table: &Table, seed: &Value) {
    for kv in arr(seed) {
        table
            .put(s(&kv["key"]), s(&kv["value"]))
            .await
            .unwrap_or_else(|e| panic!("seed put {}: {e}", s(&kv["key"])));
    }
}

async fn create_table(client: &Client, name: &str) {
    client
        .create_table(name)
        .await
        .unwrap_or_else(|e| panic!("create table {name}: {e}"));
}

/// Reads `key` until the table serves reads, so a freshly created table is ready before a non-retried write.
async fn wait_for_table_read(table: &Table, key: &str) -> armadakv::GetResponse {
    let deadline = Instant::now() + Duration::from_secs(30);
    loop {
        match table.get(key).await {
            Ok(r) => return r,
            Err(e) => assert!(Instant::now() < deadline, "table did not become ready: {e}"),
        }
        tokio::time::sleep(Duration::from_millis(200)).await;
    }
}

async fn assert_value(table: &Table, key: &str, want: &str) {
    let resp = table.get(key).await.unwrap();
    assert!(
        resp.kvs.len() == 1 && resp.kvs[0].value == want.as_bytes(),
        "unexpected value for key {key:?}: got {:?} want {want:?}",
        resp.kvs
    );
}

/// Commits a transaction guarded by `cmp` and reports whether it held.
async fn txn_holds(table: &Table, cmp: Cmp, then: Vec<Op>) -> bool {
    table
        .txn()
        .when([cmp])
        .then(then)
        .commit()
        .await
        .expect("txn")
        .succeeded
}

fn highest_mod_revision(kvs: &[armadakv::KeyValue]) -> i64 {
    kvs.iter().map(|kv| kv.mod_revision).max().unwrap_or(0)
}

#[tokio::test]
async fn core_blackbox_conformance() {
    if !enabled() {
        return;
    }
    let fx = fixture();
    let sc = &fx["scenarios"];
    let container = Container::start(&image(&fx), &platform(), None, &[]);
    let client = Client::builder()
        .endpoint(format!("http://{}", container.host()))
        .initial_connection_timeout(Duration::from_secs(30))
        .build()
        .await
        .unwrap();

    // table lifecycle
    {
        let name = s(&sc["tableLifecycle"]["table"]);
        client.create_table(&name).await.unwrap();
        assert!(
            client
                .list_tables()
                .await
                .unwrap()
                .tables
                .iter()
                .any(|t| t.name == name)
        );
        client.delete_table(&name).await.unwrap();
        assert!(
            !client
                .list_tables()
                .await
                .unwrap()
                .tables
                .iter()
                .any(|t| t.name == name)
        );
    }

    // put get
    {
        let c = &sc["putGet"];
        create_table(&client, &s(&c["table"])).await;
        let table = client.table(s(&c["table"]));
        table.put(s(&c["key"]), s(&c["value"])).await.unwrap();
        let resp = table.get(s(&c["key"])).await.unwrap();
        assert!(
            resp.count == 1 && resp.kvs.len() == 1,
            "unexpected get result: {resp:?}"
        );
        assert_eq!(resp.kvs[0].value, s(&c["value"]).into_bytes());
    }

    // iterate prefix
    {
        let c = &sc["iteratePrefix"];
        create_table(&client, &s(&c["table"])).await;
        let table = client.table(s(&c["table"]));
        seed(&table, &c["seed"]).await;
        let mut stream = table
            .iterate_with(s(&c["prefix"]), GetOptions::new().prefix())
            .await
            .unwrap();
        let mut keys = Vec::new();
        while let Some(chunk) = stream.next().await {
            keys.extend(keys_of(&chunk.unwrap().kvs));
        }
        assert_eq!(sorted(keys), sorted(strings(&c["expectedKeys"])));
    }

    // revision filters
    {
        let c = &sc["revisionFilters"];
        create_table(&client, &s(&c["table"])).await;
        let table = client.table(s(&c["table"]));
        seed(&table, &c["seed"]).await;
        let seeded = table
            .get_with("", GetOptions::new().from_key())
            .await
            .unwrap();
        let watermark = highest_mod_revision(&seeded.kvs);
        assert!(
            watermark != 0,
            "seeded keys carry no mod revision: {seeded:?}"
        );
        seed(&table, &c["changes"]).await;

        let prefix = s(&c["prefix"]);
        let want = &c["expected"];
        for (name, opts, expected) in [
            (
                "min mod revision after seed",
                GetOptions::new().prefix().min_mod_revision(watermark + 1),
                &want["minModRevisionAfterSeed"],
            ),
            (
                "max mod revision at seed",
                GetOptions::new().prefix().max_mod_revision(watermark),
                &want["maxModRevisionAtSeed"],
            ),
            (
                "min create revision after seed",
                GetOptions::new()
                    .prefix()
                    .min_create_revision(watermark + 1),
                &want["minCreateRevisionAfterSeed"],
            ),
            (
                "max create revision at seed",
                GetOptions::new().prefix().max_create_revision(watermark),
                &want["maxCreateRevisionAtSeed"],
            ),
        ] {
            let got = keys_of(&table.get_with(prefix.clone(), opts).await.unwrap().kvs);
            assert_eq!(got, strings(expected), "{name}");
        }

        let mut stream = table
            .iterate_with(
                prefix,
                GetOptions::new().prefix().min_mod_revision(watermark + 1),
            )
            .await
            .unwrap();
        let mut iterated = Vec::new();
        while let Some(chunk) = stream.next().await {
            iterated.extend(keys_of(&chunk.unwrap().kvs));
        }
        assert_eq!(
            iterated,
            strings(&want["minModRevisionAfterSeed"]),
            "iterate min mod revision"
        );
    }

    // txn revision filters: a transaction Get carries the same filters as a plain Get
    {
        let c = &sc["txnRevisionFilters"];
        create_table(&client, &s(&c["table"])).await;
        let table = client.table(s(&c["table"]));
        seed(&table, &c["seed"]).await;
        let seeded = table
            .get_with("", GetOptions::new().from_key())
            .await
            .unwrap();
        let watermark = highest_mod_revision(&seeded.kvs);
        assert!(
            watermark != 0,
            "seeded keys carry no mod revision: {seeded:?}"
        );
        seed(&table, &c["changes"]).await;

        let want = &c["expected"];
        for (name, opts, expected) in [
            (
                "min mod revision after seed",
                GetOptions::new().prefix().min_mod_revision(watermark + 1),
                &want["minModRevisionAfterSeed"],
            ),
            (
                "max mod revision at seed",
                GetOptions::new().prefix().max_mod_revision(watermark),
                &want["maxModRevisionAtSeed"],
            ),
            (
                "min create revision after seed",
                GetOptions::new()
                    .prefix()
                    .min_create_revision(watermark + 1),
                &want["minCreateRevisionAfterSeed"],
            ),
            (
                "max create revision at seed",
                GetOptions::new().prefix().max_create_revision(watermark),
                &want["maxCreateRevisionAtSeed"],
            ),
        ] {
            let resp = table
                .txn()
                .then([Op::get(s(&c["prefix"]), opts)])
                .commit()
                .await
                .unwrap();
            assert_eq!(resp.responses.len(), 1, "{name}");
            let got = resp.responses[0].as_get().expect("a get response");
            assert_eq!(keys_of(&got.kvs), strings(expected), "{name}");
        }
    }

    // delete prefix
    {
        let c = &sc["deletePrefix"];
        create_table(&client, &s(&c["table"])).await;
        let table = client.table(s(&c["table"]));
        seed(&table, &c["seed"]).await;
        let resp = table
            .delete_with(s(&c["prefix"]), DeleteOptions::new().prefix().count())
            .await
            .unwrap();
        assert_eq!(resp.deleted, c["expectedDeleted"].as_i64().unwrap());
        let remaining = table
            .get_with("", GetOptions::new().from_key())
            .await
            .unwrap();
        assert_eq!(
            sorted(keys_of(&remaining.kvs)),
            sorted(strings(&c["remainingKeys"]))
        );
    }

    // txn success / failure
    for name in ["txnSuccess", "txnFailure"] {
        run_txn_scenario(&client, &sc[name]).await;
    }

    // txn insert if absent
    {
        let c = &sc["txnInsertIfAbsent"];
        create_table(&client, &s(&c["table"])).await;
        let table = client.table(s(&c["table"]));
        let key = s(&c["key"]);
        assert!(
            wait_for_table_read(&table, &key).await.kvs.is_empty(),
            "key should start absent"
        );
        let absent = || Cmp::create_revision(key.clone()).equal(0);
        let put = |v: &Value| vec![Op::put(key.clone(), s(v), PutOptions::new())];
        assert!(
            txn_holds(&table, absent(), put(&c["value"])).await,
            "insert of a missing key should succeed"
        );
        assert!(
            !txn_holds(&table, absent(), put(&c["secondValue"])).await,
            "insert of an existing key should fail"
        );
        assert_value(&table, &key, &s(&c["value"])).await;
    }

    // txn compare and swap
    {
        let c = &sc["txnCompareAndSwap"];
        create_table(&client, &s(&c["table"])).await;
        let table = client.table(s(&c["table"]));
        let key = s(&c["key"]);
        table.put(key.clone(), s(&c["seedValue"])).await.unwrap();
        let read = table.get(key.clone()).await.unwrap();
        assert_eq!(read.kvs.len(), 1);
        let rev = read.kvs[0].mod_revision;
        assert!(rev != 0, "read carries no mod revision");
        let unchanged = || Cmp::mod_revision(key.clone()).equal(rev);
        let put = |v: &Value| vec![Op::put(key.clone(), s(v), PutOptions::new())];
        assert!(
            txn_holds(&table, unchanged(), put(&c["swapValue"])).await,
            "swap at the read revision should succeed"
        );
        assert!(
            !txn_holds(&table, unchanged(), put(&c["staleValue"])).await,
            "swap at a stale revision should fail"
        );
        assert_value(&table, &key, &s(&c["swapValue"])).await;
    }

    // txn create revision exists
    {
        let c = &sc["txnCreateRevisionExists"];
        create_table(&client, &s(&c["table"])).await;
        let table = client.table(s(&c["table"]));
        seed(&table, &c["seed"]).await;
        assert!(
            txn_holds(
                &table,
                Cmp::create_revision(s(&c["presentKey"])).greater(0),
                vec![]
            )
            .await
        );
        assert!(
            !txn_holds(
                &table,
                Cmp::create_revision(s(&c["missingKey"])).greater(0),
                vec![]
            )
            .await
        );
    }

    // txn range revision
    {
        let c = &sc["txnRangeRevision"];
        create_table(&client, &s(&c["table"])).await;
        let table = client.table(s(&c["table"]));
        seed(&table, &c["seed"]).await;
        let prefix = s(&c["prefix"]);
        let read = table
            .get_with(prefix.clone(), GetOptions::new().prefix())
            .await
            .unwrap();
        assert!(!read.kvs.is_empty());
        let watermark = highest_mod_revision(&read.kvs);
        let missing = s(&c["missingPrefix"]);
        for (name, cmp, want) in [
            (
                "every key modified at or before the watermark",
                Cmp::mod_revision(prefix.clone())
                    .with_prefix()
                    .less(watermark + 1),
                true,
            ),
            (
                "a key modified at the watermark",
                Cmp::mod_revision(prefix.clone())
                    .with_prefix()
                    .less(watermark),
                false,
            ),
            (
                "every key exists",
                Cmp::create_revision(prefix.clone())
                    .with_prefix()
                    .greater(0),
                true,
            ),
            (
                "empty range compares as revision 0",
                Cmp::create_revision(missing.clone()).with_prefix().equal(0),
                true,
            ),
            (
                "empty range is not modified",
                Cmp::mod_revision(missing.clone()).with_prefix().greater(0),
                false,
            ),
        ] {
            assert_eq!(txn_holds(&table, cmp, vec![]).await, want, "{name}");
        }
    }

    // txn exists
    {
        let c = &sc["txnExists"];
        create_table(&client, &s(&c["table"])).await;
        let table = client.table(s(&c["table"]));
        seed(&table, &c["seed"]).await;
        for (name, cmp, want) in [
            ("existing key", Cmp::value(s(&c["key"])).exists(), true),
            (
                "missing key",
                Cmp::value(s(&c["missingKey"])).exists(),
                false,
            ),
            (
                "prefix with keys",
                Cmp::value(s(&c["prefix"])).with_prefix().exists(),
                true,
            ),
            (
                "prefix without keys",
                Cmp::value(s(&c["missingPrefix"])).with_prefix().exists(),
                false,
            ),
        ] {
            assert_eq!(txn_holds(&table, cmp, vec![]).await, want, "{name}");
        }
    }

    // watch
    run_watch_scenario(&client, &sc["watch"]).await;

    // member list
    {
        let resp = client.member_list().await.unwrap();
        let min = sc["memberList"]["minMembers"].as_u64().unwrap() as usize;
        assert!(
            resp.members.len() >= min,
            "unexpected member count {}",
            resp.members.len()
        );
    }
}

async fn run_txn_scenario(client: &Client, c: &Value) {
    create_table(client, &s(&c["table"])).await;
    let table = client.table(s(&c["table"]));
    seed(&table, &c["seed"]).await;
    let puts = |v: &Value| -> Vec<Op> {
        arr(v)
            .iter()
            .map(|p| Op::put(s(&p["key"]), s(&p["value"]), PutOptions::new()))
            .collect()
    };
    let resp = table
        .txn()
        .when([Cmp::value(s(&c["compare"]["key"])).equal(s(&c["compare"]["value"]))])
        .then(puts(&c["successPuts"]))
        .or_else(puts(&c["failurePuts"]))
        .commit()
        .await
        .unwrap();
    let want_succeeded = c["expectedSucceeded"].as_bool().unwrap();
    assert_eq!(resp.succeeded, want_succeeded);
    assert_eq!(
        resp.responses.len() as u64,
        c["expectedResponseCount"].as_u64().unwrap()
    );

    let checks = if want_succeeded {
        &c["successPuts"]
    } else {
        &c["failurePuts"]
    };
    for p in arr(checks) {
        assert_value(&table, &s(&p["key"]), &s(&p["value"])).await;
    }
    if !want_succeeded && let Some(first) = arr(&c["successPuts"]).first() {
        assert_value(&table, &s(&first["key"]), &s(&c["seed"][0]["value"])).await;
    }
}

async fn run_watch_scenario(client: &Client, c: &Value) {
    let name = s(&c["table"]);
    create_table(client, &name).await;
    let table = client.table(name.clone());
    let history = arr(&c["history"]);
    let apply = |ch: Value| {
        let table = table.clone();
        async move {
            let key = s(&ch["key"]);
            if ch["delete"].as_bool().unwrap_or(false) {
                table.delete(key).await.map(|_| ())
            } else {
                table.put(key, s(&ch["value"])).await.map(|_| ())
            }
            .unwrap_or_else(|e| panic!("apply change to {}: {e}", s(&ch["key"])));
        }
    };
    apply(history[0].clone()).await;
    let first = table.get(s(&history[0]["key"])).await.unwrap();
    assert_eq!(first.kvs.len(), 1);
    for ch in &history[1..] {
        apply(ch.clone()).await;
    }

    let expected_history = arr(&c["expectedHistory"]);
    let mut stream = table.watch_with(
        s(&c["prefix"]),
        WatchOptions::new()
            .prefix()
            .start_revision(first.kvs[0].mod_revision)
            .prev_kv(),
    );
    let mut events = Vec::new();
    let mut last_rev = 0;
    let deadline = Instant::now() + Duration::from_secs(30);
    while events.len() <= expected_history.len() {
        let item = tokio::time::timeout(
            deadline.saturating_duration_since(Instant::now()),
            stream.next(),
        )
        .await
        .unwrap_or_else(|_| panic!("watch timed out after {} events", events.len()))
        .expect("watch ended");
        let resp =
            item.unwrap_or_else(|e| panic!("watch failed after {} events: {e}", events.len()));
        for ev in &resp.events {
            assert!(ev.kv.mod_revision >= last_rev, "events out of order");
            last_rev = ev.kv.mod_revision;
        }
        let delivered = !resp.events.is_empty();
        events.extend(resp.events);
        if events.len() == expected_history.len() && delivered {
            apply(c["live"].clone()).await;
        }
    }
    drop(stream);

    let mut want = expected_history;
    want.push(c["expectedLive"].clone());
    assert_eq!(events.len(), want.len(), "unexpected watch event count");
    for (i, (ev, w)) in events.iter().zip(&want).enumerate() {
        assert_eq!(
            (
                ev.event_type.to_string(),
                ev.kv.key_str().into_owned(),
                ev.kv.value_str().into_owned()
            ),
            (s(&w["type"]), s(&w["key"]), s(&w["value"])),
            "event {i}"
        );
        if w["create"].as_bool().unwrap_or(false) {
            assert!(ev.is_create(), "event {i} should be a create");
        }
    }
    let live = events.last().unwrap();
    assert_eq!(
        live.prev_kv.as_ref().map(|kv| kv.value_str().into_owned()),
        Some(s(&c["expectedLive"]["prevValue"]))
    );

    // A watch of a missing table is canceled.
    let mut missing = table_for(client, &s(&c["missingTable"]))
        .watch_with(s(&c["prefix"]), WatchOptions::new().prefix());
    let err = tokio::time::timeout(Duration::from_secs(30), missing.next())
        .await
        .expect("timed out")
        .expect("watch ended")
        .unwrap_err();
    assert!(
        matches!(err, Error::WatchCanceled { .. }),
        "expected a canceled watch, got {err}"
    );
}

fn table_for(client: &Client, name: &str) -> Table {
    client.table(name)
}

#[tokio::test]
async fn tables_token_blackbox() {
    if !enabled() {
        return;
    }
    let fx = fixture();
    let c = &fx["scenarios"]["tablesToken"];
    let token = s(&c["token"]);
    let table = s(&c["table"]);
    let (cert, key) = common::test_certificate();
    let container = Container::start(
        &image(&fx),
        &platform(),
        Some((&cert, &key)),
        &[format!("--tables.token={token}")],
    );
    let tls = || TlsConfig::new().ca_certificate_pem(cert.clone());
    let new_client = |token: Option<String>| {
        let tls = tls();
        let endpoint = format!("https://{}", container.host());
        async move {
            let mut b = Client::builder()
                .endpoint(endpoint)
                .tls(tls)
                .initial_connection_timeout(Duration::from_secs(30));
            if let Some(t) = token {
                b = b.token(t);
            }
            b.build().await.expect("create client")
        }
    };

    let authorized = new_client(Some(token.clone())).await;
    authorized
        .create_table(&table)
        .await
        .expect("create table with token");
    assert!(
        authorized
            .list_tables()
            .await
            .unwrap()
            .tables
            .iter()
            .any(|t| t.name == table)
    );

    for (name, client) in [
        ("no token", new_client(None).await),
        (
            "wrong token",
            new_client(Some(format!("{token}-wrong"))).await,
        ),
    ] {
        let err = client.list_tables().await.unwrap_err();
        assert_eq!(
            err.code(),
            Some(tonic::Code::Unauthenticated),
            "{name}: got {err}"
        );
    }

    // The KV API does not check the token.
    new_client(None)
        .await
        .table(table)
        .put("key", "value")
        .await
        .expect("put without token");

    let err = Client::builder()
        .endpoint(format!("http://{}", container.host()))
        .token(token)
        .build()
        .await
        .unwrap_err();
    assert!(
        matches!(err, Error::TokenRequiresTls),
        "expected TokenRequiresTls for a plaintext endpoint, got {err}"
    );
}
