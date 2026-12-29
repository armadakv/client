//! Operation options, transaction operations and comparisons.

use crate::error::{Error, Result};
use crate::proto::mvcc::v1 as mvcc;
use crate::proto::regatta::v1 as pb;

/// The range end that, together with the key `[0]`, selects every key (and with any key, every key from it).
const NO_PREFIX_END: [u8; 1] = [0];

/// The smallest key greater than every key that has `prefix` as a prefix, or `[0]` (meaning "no upper bound")
/// when there is none, for example for an all-`0xff` prefix.
pub fn prefix_range_end(prefix: &[u8]) -> Vec<u8> {
    let mut end = prefix.to_vec();
    while let Some(last) = end.last_mut() {
        if *last < 0xff {
            *last += 1;
            return end;
        }
        end.pop();
    }
    NO_PREFIX_END.to_vec()
}

/// The keys an operation applies to.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub enum KeyRange {
    /// Only the key itself.
    #[default]
    Single,
    /// Every key with the key as a prefix. An empty key selects every key.
    Prefix,
    /// Every key greater than or equal to the key. An empty key selects every key.
    FromKey,
    /// The keys in `[key, end)`; `end` must be lexicographically greater than the key.
    End(Vec<u8>),
}

impl KeyRange {
    /// Resolves the range for `key` into the wire `(key, range_end)` pair.
    pub(crate) fn resolve(&self, key: Vec<u8>) -> (Vec<u8>, Vec<u8>) {
        match self {
            KeyRange::Single => (key, Vec::new()),
            KeyRange::Prefix if key.is_empty() => (vec![0], vec![0]),
            KeyRange::Prefix => {
                let end = prefix_range_end(&key);
                (key, end)
            }
            KeyRange::FromKey => {
                let key = if key.is_empty() { vec![0] } else { key };
                (key, vec![0])
            }
            KeyRange::End(end) => (key, end.clone()),
        }
    }
}

macro_rules! range_methods {
    () => {
        /// Operates on the keys in `[key, end)`.
        pub fn range_end(mut self, end: impl Into<Vec<u8>>) -> Self {
            self.range = KeyRange::End(end.into());
            self
        }

        /// Operates on the keys that have the key as a prefix. An empty key selects every key.
        pub fn prefix(mut self) -> Self {
            self.range = KeyRange::Prefix;
            self
        }

        /// Operates on the keys greater than or equal to the key. An empty key selects every key.
        pub fn from_key(mut self) -> Self {
            self.range = KeyRange::FromKey;
            self
        }
    };
}

/// Options of [`Table::get`](crate::Table::get), [`Table::iterate`](crate::Table::iterate) and transaction gets.
///
/// Keys are returned in key order. Reads always see the latest revision.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct GetOptions {
    pub(crate) range: KeyRange,
    pub(crate) limit: i64,
    pub(crate) serializable: bool,
    pub(crate) keys_only: bool,
    pub(crate) count_only: bool,
    pub(crate) min_mod_revision: i64,
    pub(crate) max_mod_revision: i64,
    pub(crate) min_create_revision: i64,
    pub(crate) max_create_revision: i64,
    pub(crate) revision: i64,
}

impl GetOptions {
    /// Default options: read the one key, linearizably.
    pub fn new() -> Self {
        Self::default()
    }

    range_methods!();

    /// Bounds the number of returned keys; 0 means no limit.
    pub fn limit(mut self, limit: i64) -> Self {
        self.limit = limit;
        self
    }

    /// Makes the read serializable instead of linearizable: better latency, possibly stale data.
    pub fn serializable(mut self) -> Self {
        self.serializable = true;
        self
    }

    /// Returns only the keys, omitting the values.
    pub fn keys_only(mut self) -> Self {
        self.keys_only = true;
        self
    }

    /// Returns only the number of keys.
    pub fn count_only(mut self) -> Self {
        self.count_only = true;
        self
    }

    /// Only keys whose mod revision is at least `rev`; 0 means no lower bound. Only live keys are filtered:
    /// a key deleted after `rev` is not reported. With the highest mod revision seen so far it lets a reader
    /// fetch only what changed since: `min_mod_revision(watermark + 1)`.
    pub fn min_mod_revision(mut self, rev: i64) -> Self {
        self.min_mod_revision = rev;
        self
    }

    /// Only keys whose mod revision is at most `rev`; 0 means no upper bound.
    pub fn max_mod_revision(mut self, rev: i64) -> Self {
        self.max_mod_revision = rev;
        self
    }

    /// Only keys whose create revision is at least `rev`; 0 means no lower bound.
    pub fn min_create_revision(mut self, rev: i64) -> Self {
        self.min_create_revision = rev;
        self
    }

    /// Only keys whose create revision is at most `rev`; 0 means no upper bound.
    pub fn max_create_revision(mut self, rev: i64) -> Self {
        self.max_create_revision = rev;
        self
    }

    /// Requests a read at a revision. The server has no historical reads, so a nonzero `rev` makes the read
    /// fail with [`Error::ReadRevisionUnsupported`] instead of silently returning the latest data. Use
    /// [`WatchOptions::start_revision`] to replay history.
    pub fn revision(mut self, rev: i64) -> Self {
        self.revision = rev;
        self
    }

    pub(crate) fn check_read_revision(&self) -> Result<()> {
        if self.revision != 0 {
            return Err(Error::ReadRevisionUnsupported);
        }
        Ok(())
    }

    pub(crate) fn to_range_request(&self, table: &str, key: Vec<u8>) -> Result<pb::RangeRequest> {
        self.check_read_revision()?;
        let (key, range_end) = self.range.resolve(key);
        Ok(pb::RangeRequest {
            table: table.as_bytes().to_vec(),
            key,
            range_end,
            limit: self.limit,
            linearizable: !self.serializable,
            keys_only: self.keys_only,
            count_only: self.count_only,
            min_mod_revision: self.min_mod_revision,
            max_mod_revision: self.max_mod_revision,
            min_create_revision: self.min_create_revision,
            max_create_revision: self.max_create_revision,
        })
    }
}

/// Options of [`Table::put_with`](crate::Table::put_with).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct PutOptions {
    pub(crate) prev_kv: bool,
}

impl PutOptions {
    /// Default options.
    pub fn new() -> Self {
        Self::default()
    }

    /// Returns the previous key-value pair, if the key existed.
    pub fn prev_kv(mut self) -> Self {
        self.prev_kv = true;
        self
    }
}

/// Options of [`Table::delete_with`](crate::Table::delete_with).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct DeleteOptions {
    pub(crate) range: KeyRange,
    pub(crate) prev_kv: bool,
    pub(crate) count: bool,
}

impl DeleteOptions {
    /// Default options: delete the one key.
    pub fn new() -> Self {
        Self::default()
    }

    range_methods!();

    /// Returns the deleted key-value pairs (and fills in the deleted count).
    pub fn prev_kv(mut self) -> Self {
        self.prev_kv = true;
        self
    }

    /// Fills in [`DeleteResponse::deleted`](crate::DeleteResponse::deleted). Without this or
    /// [`prev_kv`](Self::prev_kv) the server does not count and reports 0 even when keys were deleted.
    pub fn count(mut self) -> Self {
        self.count = true;
        self
    }
}

/// Options of [`Table::watch_with`](crate::Table::watch_with).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct WatchOptions {
    pub(crate) range: KeyRange,
    pub(crate) start_revision: i64,
    pub(crate) prev_kv: bool,
    pub(crate) progress_notify: bool,
    pub(crate) filter_put: bool,
    pub(crate) filter_delete: bool,
}

impl WatchOptions {
    /// Default options: watch the one key for changes made after the watch is created.
    pub fn new() -> Self {
        Self::default()
    }

    range_methods!();

    /// Replays changes from `rev` onwards instead of starting at the creation of the watch.
    pub fn start_revision(mut self, rev: i64) -> Self {
        self.start_revision = rev;
        self
    }

    /// Includes the key-value pair before each event, if it is still available.
    pub fn prev_kv(mut self) -> Self {
        self.prev_kv = true;
        self
    }

    /// Delivers periodic progress notifications while there are no events.
    pub fn progress_notify(mut self) -> Self {
        self.progress_notify = true;
        self
    }

    /// Discards PUT events.
    pub fn filter_put(mut self) -> Self {
        self.filter_put = true;
        self
    }

    /// Discards DELETE events.
    pub fn filter_delete(mut self) -> Self {
        self.filter_delete = true;
        self
    }

    pub(crate) fn to_create_request(
        &self,
        table: &str,
        key: Vec<u8>,
    ) -> Result<pb::WatchCreateRequest> {
        if self.start_revision < 0 {
            return Err(Error::InvalidArgument(
                "negative start revision in watch".into(),
            ));
        }
        let (key, range_end) = self.range.resolve(key);
        let mut filters = Vec::new();
        if self.filter_put {
            filters.push(pb::watch_create_request::FilterType::Noput as i32);
        }
        if self.filter_delete {
            filters.push(pb::watch_create_request::FilterType::Nodelete as i32);
        }
        Ok(pb::WatchCreateRequest {
            table: table.as_bytes().to_vec(),
            key,
            range_end,
            start_revision: self.start_revision,
            progress_notify: self.progress_notify,
            filters,
            prev_kv: self.prev_kv,
            watch_id: 0,
            fragment: true,
        })
    }
}

/// An operation of a transaction ([`Txn::then`](crate::Txn::then), [`Txn::or_else`](crate::Txn::or_else)).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Op(pub(crate) OpKind);

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) enum OpKind {
    Get {
        key: Vec<u8>,
        opts: GetOptions,
    },
    Put {
        key: Vec<u8>,
        value: Vec<u8>,
        opts: PutOptions,
    },
    Delete {
        key: Vec<u8>,
        opts: DeleteOptions,
    },
}

impl Op {
    /// A get of `key`; see [`GetOptions`].
    pub fn get(key: impl Into<Vec<u8>>, opts: GetOptions) -> Op {
        Op(OpKind::Get {
            key: key.into(),
            opts,
        })
    }

    /// A put of `value` under `key`; see [`PutOptions`].
    pub fn put(key: impl Into<Vec<u8>>, value: impl Into<Vec<u8>>, opts: PutOptions) -> Op {
        Op(OpKind::Put {
            key: key.into(),
            value: value.into(),
            opts,
        })
    }

    /// A delete of `key`; see [`DeleteOptions`].
    pub fn delete(key: impl Into<Vec<u8>>, opts: DeleteOptions) -> Op {
        Op(OpKind::Delete {
            key: key.into(),
            opts,
        })
    }

    /// Rejects a read revision on a get.
    pub(crate) fn check_read_revision(&self) -> Result<()> {
        match &self.0 {
            OpKind::Get { opts, .. } => opts.check_read_revision(),
            _ => Ok(()),
        }
    }

    pub(crate) fn to_request_op(&self) -> mvcc::RequestOp {
        use mvcc::request_op::{self, Request};
        let request = match &self.0 {
            OpKind::Get { key, opts } => {
                let (key, range_end) = opts.range.resolve(key.clone());
                Request::RequestRange(request_op::Range {
                    key,
                    range_end,
                    limit: opts.limit,
                    keys_only: opts.keys_only,
                    count_only: opts.count_only,
                    min_create_revision: opts.min_create_revision,
                    max_create_revision: opts.max_create_revision,
                    min_mod_revision: opts.min_mod_revision,
                    max_mod_revision: opts.max_mod_revision,
                })
            }
            OpKind::Put { key, value, opts } => Request::RequestPut(request_op::Put {
                key: key.clone(),
                value: value.clone(),
                prev_kv: opts.prev_kv,
            }),
            OpKind::Delete { key, opts } => {
                let (key, range_end) = opts.range.resolve(key.clone());
                Request::RequestDeleteRange(request_op::DeleteRange {
                    key,
                    range_end,
                    prev_kv: opts.prev_kv,
                    count: opts.count,
                })
            }
        };
        mvcc::RequestOp {
            request: Some(request),
        }
    }
}

/// A transaction predicate. Build one with [`Cmp::value`], [`Cmp::create_revision`] or [`Cmp::mod_revision`]
/// and finish it with an operator and operand.
///
/// The server compares the stored field (left) to the operand (right). A missing key has creation and
/// modification revision 0, so `Cmp::create_revision(k).equal(0)` is insert-if-absent,
/// `Cmp::create_revision(k).greater(0)` requires the key to exist, and
/// `Cmp::mod_revision(k).equal(rev)` is a compare-and-swap that fails once the key has been written again.
/// A range compare holds only if it holds for every live key in the range; an empty range evaluates a
/// revision compare once against 0 and fails a value compare or existence check.
#[derive(Clone, Debug, PartialEq)]
pub struct Cmp(pub(crate) mvcc::Compare);

/// A [`Cmp`] on a key value, waiting for an operator and operand.
#[derive(Clone, Debug)]
pub struct ValueTarget {
    key: Vec<u8>,
    range_end: Vec<u8>,
}

/// A [`Cmp`] on a key revision, waiting for an operator and operand.
#[derive(Clone, Debug)]
pub struct RevisionTarget {
    key: Vec<u8>,
    range_end: Vec<u8>,
    target: mvcc::compare::CompareTarget,
}

impl Cmp {
    /// A comparison on the value of `key`. Without an operator ([`ValueTarget::exists`]) it is an existence
    /// check. A value comparison never holds for a missing key.
    pub fn value(key: impl Into<Vec<u8>>) -> ValueTarget {
        ValueTarget {
            key: key.into(),
            range_end: Vec::new(),
        }
    }

    /// A comparison on the creation revision of `key`, the revision at which the current incarnation of the
    /// key was created; a missing key has creation revision 0.
    pub fn create_revision(key: impl Into<Vec<u8>>) -> RevisionTarget {
        RevisionTarget {
            key: key.into(),
            range_end: Vec::new(),
            target: mvcc::compare::CompareTarget::Create,
        }
    }

    /// A comparison on the modification revision of `key`, the revision of its last write; a missing key has
    /// modification revision 0.
    pub fn mod_revision(key: impl Into<Vec<u8>>) -> RevisionTarget {
        RevisionTarget {
            key: key.into(),
            range_end: Vec::new(),
            target: mvcc::compare::CompareTarget::Mod,
        }
    }
}

macro_rules! target_range {
    ($t:ty) => {
        impl $t {
            /// Scans the range `[key, end)`: the comparison holds only if it holds for every live key in it.
            pub fn with_range(mut self, end: impl Into<Vec<u8>>) -> Self {
                self.range_end = end.into();
                self
            }

            /// Scans every key that has the key as a prefix, see [`with_range`](Self::with_range).
            pub fn with_prefix(mut self) -> Self {
                self.range_end = prefix_range_end(&self.key);
                self
            }
        }
    };
}
target_range!(ValueTarget);
target_range!(RevisionTarget);

impl ValueTarget {
    fn build(self, result: mvcc::compare::CompareResult, value: Vec<u8>) -> Cmp {
        Cmp(mvcc::Compare {
            result: result as i32,
            target: mvcc::compare::CompareTarget::Value as i32,
            key: self.key,
            range_end: self.range_end,
            target_union: Some(mvcc::compare::TargetUnion::Value(value)),
        })
    }

    /// The value equals `value`.
    pub fn equal(self, value: impl Into<Vec<u8>>) -> Cmp {
        self.build(mvcc::compare::CompareResult::Equal, value.into())
    }

    /// The value differs from `value`.
    pub fn not_equal(self, value: impl Into<Vec<u8>>) -> Cmp {
        self.build(mvcc::compare::CompareResult::NotEqual, value.into())
    }

    /// The value is greater than `value`.
    pub fn greater(self, value: impl Into<Vec<u8>>) -> Cmp {
        self.build(mvcc::compare::CompareResult::Greater, value.into())
    }

    /// The value is less than `value`.
    pub fn less(self, value: impl Into<Vec<u8>>) -> Cmp {
        self.build(mvcc::compare::CompareResult::Less, value.into())
    }

    /// An existence check: holds when the key exists or, with a range, when at least one live key in the
    /// range exists.
    pub fn exists(self) -> Cmp {
        Cmp(mvcc::Compare {
            result: mvcc::compare::CompareResult::Equal as i32,
            target: mvcc::compare::CompareTarget::Value as i32,
            key: self.key,
            range_end: self.range_end,
            target_union: None,
        })
    }
}

impl From<ValueTarget> for Cmp {
    /// An existence check, see [`ValueTarget::exists`].
    fn from(t: ValueTarget) -> Cmp {
        t.exists()
    }
}

impl RevisionTarget {
    fn build(self, result: mvcc::compare::CompareResult, revision: i64) -> Cmp {
        let target_union = match self.target {
            mvcc::compare::CompareTarget::Create => {
                mvcc::compare::TargetUnion::CreateRevision(revision)
            }
            _ => mvcc::compare::TargetUnion::ModRevision(revision),
        };
        Cmp(mvcc::Compare {
            result: result as i32,
            target: self.target as i32,
            key: self.key,
            range_end: self.range_end,
            target_union: Some(target_union),
        })
    }

    /// The revision equals `revision`.
    pub fn equal(self, revision: i64) -> Cmp {
        self.build(mvcc::compare::CompareResult::Equal, revision)
    }

    /// The revision differs from `revision`.
    pub fn not_equal(self, revision: i64) -> Cmp {
        self.build(mvcc::compare::CompareResult::NotEqual, revision)
    }

    /// The revision is greater than `revision`.
    pub fn greater(self, revision: i64) -> Cmp {
        self.build(mvcc::compare::CompareResult::Greater, revision)
    }

    /// The revision is less than `revision`.
    pub fn less(self, revision: i64) -> Cmp {
        self.build(mvcc::compare::CompareResult::Less, revision)
    }
}

impl Cmp {
    /// The wire representation of the comparison.
    pub fn as_proto(&self) -> &mvcc::Compare {
        &self.0
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use mvcc::compare::{CompareResult, CompareTarget, TargetUnion};

    fn want(
        key: &str,
        range_end: &str,
        target: CompareTarget,
        result: CompareResult,
        target_union: Option<TargetUnion>,
    ) -> mvcc::Compare {
        mvcc::Compare {
            result: result as i32,
            target: target as i32,
            key: key.into(),
            range_end: range_end.into(),
            target_union,
        }
    }

    #[test]
    fn compare_request_building() {
        let tests = [
            (
                "value equal",
                Cmp::value("k").equal("v"),
                want(
                    "k",
                    "",
                    CompareTarget::Value,
                    CompareResult::Equal,
                    Some(TargetUnion::Value(b"v".to_vec())),
                ),
            ),
            (
                "value existence check",
                Cmp::value("k").exists(),
                want("k", "", CompareTarget::Value, CompareResult::Equal, None),
            ),
            (
                "value existence check over prefix",
                Cmp::value("pref/").with_prefix().exists(),
                want(
                    "pref/",
                    "pref0",
                    CompareTarget::Value,
                    CompareResult::Equal,
                    None,
                ),
            ),
            (
                "value existence check from a target",
                Cmp::from(Cmp::value("k")),
                want("k", "", CompareTarget::Value, CompareResult::Equal, None),
            ),
            (
                "create revision absent",
                Cmp::create_revision("k").equal(0),
                want(
                    "k",
                    "",
                    CompareTarget::Create,
                    CompareResult::Equal,
                    Some(TargetUnion::CreateRevision(0)),
                ),
            ),
            (
                "create revision exists",
                Cmp::create_revision("k").greater(0),
                want(
                    "k",
                    "",
                    CompareTarget::Create,
                    CompareResult::Greater,
                    Some(TargetUnion::CreateRevision(0)),
                ),
            ),
            (
                "mod revision equal",
                Cmp::mod_revision("k").equal(42),
                want(
                    "k",
                    "",
                    CompareTarget::Mod,
                    CompareResult::Equal,
                    Some(TargetUnion::ModRevision(42)),
                ),
            ),
            (
                "mod revision zero",
                Cmp::mod_revision("k").equal(0),
                want(
                    "k",
                    "",
                    CompareTarget::Mod,
                    CompareResult::Equal,
                    Some(TargetUnion::ModRevision(0)),
                ),
            ),
            (
                "mod revision less over a range",
                Cmp::mod_revision("a").with_range("c").less(7),
                want(
                    "a",
                    "c",
                    CompareTarget::Mod,
                    CompareResult::Less,
                    Some(TargetUnion::ModRevision(7)),
                ),
            ),
            (
                "mod revision not equal over prefix",
                Cmp::mod_revision("pref/").with_prefix().not_equal(7),
                want(
                    "pref/",
                    "pref0",
                    CompareTarget::Mod,
                    CompareResult::NotEqual,
                    Some(TargetUnion::ModRevision(7)),
                ),
            ),
        ];
        for (name, cmp, want) in tests {
            assert_eq!(cmp.as_proto(), &want, "{name}");
        }
    }

    #[test]
    fn prefix_range_end_cases() {
        assert_eq!(prefix_range_end(b"foo"), b"fop");
        assert_eq!(prefix_range_end(b"pref/"), b"pref0");
        assert_eq!(prefix_range_end(b"a\xff"), b"b");
        assert_eq!(prefix_range_end(b"\xff\xff"), vec![0]);
        assert_eq!(prefix_range_end(b""), vec![0]);
    }

    #[test]
    fn key_range_resolution() {
        assert_eq!(
            KeyRange::Single.resolve(b"k".to_vec()),
            (b"k".to_vec(), vec![])
        );
        assert_eq!(
            KeyRange::Prefix.resolve(b"k".to_vec()),
            (b"k".to_vec(), b"l".to_vec())
        );
        assert_eq!(KeyRange::Prefix.resolve(vec![]), (vec![0], vec![0]));
        assert_eq!(
            KeyRange::FromKey.resolve(b"k".to_vec()),
            (b"k".to_vec(), vec![0])
        );
        assert_eq!(KeyRange::FromKey.resolve(vec![]), (vec![0], vec![0]));
        assert_eq!(
            KeyRange::End(b"z".to_vec()).resolve(b"a".to_vec()),
            (b"a".to_vec(), b"z".to_vec())
        );
    }

    #[test]
    fn range_request_mapping() {
        let req = GetOptions::new()
            .prefix()
            .limit(3)
            .keys_only()
            .min_mod_revision(5)
            .max_create_revision(9)
            .to_range_request("t", b"p/".to_vec())
            .unwrap();
        assert_eq!(req.table, b"t");
        assert_eq!(req.range_end, b"p0");
        assert_eq!(req.limit, 3);
        assert!(req.linearizable && req.keys_only && !req.count_only);
        assert_eq!((req.min_mod_revision, req.max_mod_revision), (5, 0));
        assert_eq!((req.min_create_revision, req.max_create_revision), (0, 9));
        assert!(
            !GetOptions::new()
                .serializable()
                .to_range_request("t", vec![])
                .unwrap()
                .linearizable
        );
    }

    #[test]
    fn read_revision_is_rejected() {
        let opts = GetOptions::new().revision(5);
        assert!(matches!(
            opts.to_range_request("t", b"k".to_vec()),
            Err(Error::ReadRevisionUnsupported)
        ));
        assert!(matches!(
            Op::get("k", opts).check_read_revision(),
            Err(Error::ReadRevisionUnsupported)
        ));
        assert!(
            Op::put("k", "v", PutOptions::new())
                .check_read_revision()
                .is_ok()
        );
    }

    #[test]
    fn txn_range_op_keeps_revision_filters() {
        let op = Op::get(
            "p/",
            GetOptions::new()
                .prefix()
                .min_mod_revision(4)
                .max_create_revision(8),
        )
        .to_request_op();
        let Some(mvcc::request_op::Request::RequestRange(r)) = op.request else {
            panic!("not a range op")
        };
        assert_eq!((r.key, r.range_end), (b"p/".to_vec(), b"p0".to_vec()));
        assert_eq!((r.min_mod_revision, r.max_create_revision), (4, 8));
    }

    #[test]
    fn watch_request_mapping() {
        let req = WatchOptions::new()
            .prefix()
            .start_revision(7)
            .prev_kv()
            .progress_notify()
            .filter_put()
            .filter_delete()
            .to_create_request("t", b"k/".to_vec())
            .unwrap();
        assert_eq!(
            (
                req.table.as_slice(),
                req.key.as_slice(),
                req.range_end.as_slice()
            ),
            (&b"t"[..], &b"k/"[..], &b"k0"[..])
        );
        assert_eq!(req.start_revision, 7);
        assert!(req.prev_kv && req.progress_notify && req.fragment);
        assert_eq!(
            req.filters,
            vec![
                pb::watch_create_request::FilterType::Noput as i32,
                pb::watch_create_request::FilterType::Nodelete as i32
            ]
        );
        assert!(
            WatchOptions::new()
                .start_revision(-1)
                .to_create_request("t", vec![])
                .is_err()
        );
    }
}
