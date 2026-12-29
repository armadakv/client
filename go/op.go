// Copyright JAMF Software, LLC

package client

import (
	"fmt"

	"github.com/armadakv/client/go/internal/proto"
)

type opType int

const (
	// A default Op has opType 0, which is invalid.
	tRange opType = iota + 1
	tIterateRange
	tPut
	tDeleteRange
	tTxn
)

var noPrefixEnd = []byte{0}

// Op represents an Operation that kv can execute.
type Op struct {
	t   opType
	key []byte
	end []byte

	// for range
	limit        int64
	serializable bool
	keysOnly     bool
	countOnly    bool
	minModRev    int64
	maxModRev    int64
	minCreateRev int64
	maxCreateRev int64

	// for watch; reads reject a nonzero rev, see checkReadRev
	rev int64

	// for watch, put, delete
	prevKV bool

	// for watch
	filterPut      bool
	filterDelete   bool
	progressNotify bool

	// for put
	val []byte

	// for delete
	count bool

	// txn
	cmps    []Cmp
	thenOps []Op
	elseOps []Op

	isOptsWithFromKey bool
	isOptsWithPrefix  bool
}

// accessors / mutators

// IsTxn returns true if the "Op" type is transaction.
func (op *Op) IsTxn() bool {
	return op.t == tTxn
}

// Txn returns the comparison(if) operations, "then" operations, and "else" operations.
func (op *Op) Txn() ([]Cmp, []Op, []Op) {
	return op.cmps, op.thenOps, op.elseOps
}

// KeyBytes returns the byte slice holding the Op's key.
func (op *Op) KeyBytes() []byte { return op.key }

// WithKeyBytes sets the byte slice for the Op's key.
func (op *Op) WithKeyBytes(key []byte) { op.key = key }

// RangeBytes returns the byte slice holding with the Op's range end, if any.
func (op *Op) RangeBytes() []byte { return op.end }

// Rev returns the revision set with WithRev, if any.
func (op *Op) Rev() int64 { return op.rev }

// IsPut returns true if the operation is a Put.
func (op *Op) IsPut() bool { return op.t == tPut }

// IsGet returns true if the operation is a Get.
func (op *Op) IsGet() bool { return op.t == tRange }

// IsIterate returns true if the operation is Iterate.
func (op *Op) IsIterate() bool {
	return op.t == tIterateRange
}

// IsDelete returns true if the operation is a Delete.
func (op *Op) IsDelete() bool { return op.t == tDeleteRange }

// IsSerializable returns true if the serializable field is true.
func (op *Op) IsSerializable() bool { return op.serializable }

// IsKeysOnly returns whether keysOnly is set.
func (op *Op) IsKeysOnly() bool { return op.keysOnly }

// IsCountOnly returns whether countOnly is set.
func (op *Op) IsCountOnly() bool { return op.countOnly }

// MinModRev returns the operation's lower bound on key mod revisions, or 0.
func (op *Op) MinModRev() int64 { return op.minModRev }

// MaxModRev returns the operation's upper bound on key mod revisions, or 0.
func (op *Op) MaxModRev() int64 { return op.maxModRev }

// MinCreateRev returns the operation's lower bound on key create revisions, or 0.
func (op *Op) MinCreateRev() int64 { return op.minCreateRev }

// MaxCreateRev returns the operation's upper bound on key create revisions, or 0.
func (op *Op) MaxCreateRev() int64 { return op.maxCreateRev }

// WithRangeBytes sets the byte slice for the Op's range end.
func (op *Op) WithRangeBytes(end []byte) { op.end = end }

// ValueBytes returns the byte slice holding the Op's value, if any.
func (op *Op) ValueBytes() []byte { return op.val }

// WithValueBytes sets the byte slice for the Op's value.
func (op *Op) WithValueBytes(v []byte) { op.val = v }

func (op *Op) toRangeRequest(table string) *armadapb.RangeRequest {
	if op.t != tRange && op.t != tIterateRange {
		panic("op.t != tRange|tIterateRange")
	}
	r := &armadapb.RangeRequest{
		Table:             []byte(table),
		Key:               op.key,
		RangeEnd:          op.end,
		Limit:             op.limit,
		KeysOnly:          op.keysOnly,
		CountOnly:         op.countOnly,
		MinModRevision:    op.minModRev,
		MaxModRevision:    op.maxModRev,
		MinCreateRevision: op.minCreateRev,
		MaxCreateRevision: op.maxCreateRev,
		Linearizable:      !op.serializable,
	}
	return r
}

// checkReadRev rejects a read revision: the server only reads the latest
// revision, so a Get, Iterate or transaction Get with WithRev would otherwise
// silently return the latest data.
func (op *Op) checkReadRev() error {
	switch op.t {
	case tRange, tIterateRange:
		if op.rev != 0 {
			return ErrReadRevisionUnsupported
		}
	case tTxn:
		for _, ops := range [][]Op{op.thenOps, op.elseOps} {
			for i := range ops {
				if err := ops[i].checkReadRev(); err != nil {
					return err
				}
			}
		}
	}
	return nil
}

func (op *Op) toWatchCreateRequest(table string) *armadapb.WatchCreateRequest {
	r := &armadapb.WatchCreateRequest{
		Table:          []byte(table),
		Key:            op.key,
		RangeEnd:       op.end,
		StartRevision:  op.rev,
		ProgressNotify: op.progressNotify,
		PrevKv:         op.prevKV,
		Fragment:       true,
	}
	if op.filterPut {
		r.Filters = append(r.Filters, armadapb.WatchCreateRequest_NOPUT)
	}
	if op.filterDelete {
		r.Filters = append(r.Filters, armadapb.WatchCreateRequest_NODELETE)
	}
	return r
}

func (op *Op) toTxnRequest(table string) *armadapb.TxnRequest {
	thenOps := make([]*armadapb.RequestOp, len(op.thenOps))
	for i, tOp := range op.thenOps {
		thenOps[i] = tOp.toRequestOp()
	}
	elseOps := make([]*armadapb.RequestOp, len(op.elseOps))
	for i, eOp := range op.elseOps {
		elseOps[i] = eOp.toRequestOp()
	}
	cmps := make([]*armadapb.Compare, len(op.cmps))
	for i := range op.cmps {
		cmps[i] = op.cmps[i].Compare
	}
	return &armadapb.TxnRequest{Table: []byte(table), Compare: cmps, Success: thenOps, Failure: elseOps}
}

func (op *Op) toRequestOp() *armadapb.RequestOp {
	switch op.t {
	case tRange:
		r := &armadapb.RequestOp_Range{
			Key:       op.key,
			RangeEnd:  op.end,
			Limit:     op.limit,
			KeysOnly:  op.keysOnly,
			CountOnly: op.countOnly,

			MinModRevision:    op.minModRev,
			MaxModRevision:    op.maxModRev,
			MinCreateRevision: op.minCreateRev,
			MaxCreateRevision: op.maxCreateRev,
		}
		return &armadapb.RequestOp{Request: &armadapb.RequestOp_RequestRange{RequestRange: r}}
	case tPut:
		r := &armadapb.RequestOp_Put{Key: op.key, Value: op.val, PrevKv: op.prevKV}
		return &armadapb.RequestOp{Request: &armadapb.RequestOp_RequestPut{RequestPut: r}}
	case tDeleteRange:
		r := &armadapb.RequestOp_DeleteRange{Key: op.key, RangeEnd: op.end, PrevKv: op.prevKV, Count: op.count}
		return &armadapb.RequestOp{Request: &armadapb.RequestOp_RequestDeleteRange{RequestDeleteRange: r}}
	default:
		panic(fmt.Sprintf("unsupported transaction op type %d", op.t))
	}
}

func (op *Op) isWrite() bool {
	if op.t == tTxn {
		for _, tOp := range op.thenOps {
			if tOp.isWrite() {
				return true
			}
		}
		for _, tOp := range op.elseOps {
			if tOp.isWrite() {
				return true
			}
		}
		return false
	}
	return op.t != tRange
}

func NewOp() *Op {
	return &Op{key: []byte("")}
}

// OpGet returns "get" operation based on given key and operation options.
func OpGet(key string, opts ...OpOption) Op {
	// WithPrefix and WithFromKey are not supported together
	if IsOptsWithPrefix(opts) && IsOptsWithFromKey(opts) {
		panic("`WithPrefix` and `WithFromKey` cannot be set at the same time, choose one")
	}
	ret := Op{t: tRange, key: []byte(key)}
	ret.applyOpts(opts)
	switch {
	case ret.count:
		panic("unexpected count in range, you probably meant countOnly")
	case ret.prevKV:
		panic("unexpected prevKv in range")
	}
	return ret
}

func OpIterate(key string, opts ...OpOption) Op {
	// WithPrefix and WithFromKey are not supported together
	if IsOptsWithPrefix(opts) && IsOptsWithFromKey(opts) {
		panic("`WithPrefix` and `WithFromKey` cannot be set at the same time, choose one")
	}
	ret := Op{t: tIterateRange, key: []byte(key)}
	ret.applyOpts(opts)
	switch {
	case ret.count:
		panic("unexpected count in iterateRange, you probably meant countOnly")
	case ret.prevKV:
		panic("unexpected prevKv in iterateRange")
	}
	return ret
}

// OpDelete returns "delete" operation based on given key and operation options.
func OpDelete(key string, opts ...OpOption) Op {
	// WithPrefix and WithFromKey are not supported together
	if IsOptsWithPrefix(opts) && IsOptsWithFromKey(opts) {
		panic("`WithPrefix` and `WithFromKey` cannot be set at the same time, choose one")
	}
	ret := Op{t: tDeleteRange, key: []byte(key)}
	ret.applyOpts(opts)
	switch {
	case ret.limit != 0:
		panic("unexpected limit in delete")
	case ret.rev != 0:
		panic("unexpected revision in delete")
	case ret.serializable:
		panic("unexpected serializable in delete")
	case ret.countOnly:
		panic("unexpected countOnly in delete")
	case ret.minModRev != 0, ret.maxModRev != 0:
		panic("unexpected mod revision filter in delete")
	case ret.minCreateRev != 0, ret.maxCreateRev != 0:
		panic("unexpected create revision filter in delete")
	}
	return ret
}

// OpPut returns "put" operation based on given key-value and operation options.
func OpPut(key, val string, opts ...OpOption) Op {
	ret := Op{t: tPut, key: []byte(key), val: []byte(val)}
	ret.applyOpts(opts)
	switch {
	case ret.end != nil:
		panic("unexpected range in put")
	case ret.limit != 0:
		panic("unexpected limit in put")
	case ret.rev != 0:
		panic("unexpected revision in put")
	case ret.serializable:
		panic("unexpected serializable in put")
	case ret.countOnly:
		panic("unexpected countOnly in put")
	case ret.minModRev != 0, ret.maxModRev != 0:
		panic("unexpected mod revision filter in put")
	case ret.minCreateRev != 0, ret.maxCreateRev != 0:
		panic("unexpected create revision filter in put")
	}
	return ret
}

func opWatch(key string, opts ...OpOption) Op {
	if IsOptsWithPrefix(opts) && IsOptsWithFromKey(opts) {
		panic("`WithPrefix` and `WithFromKey` cannot be set at the same time, choose one")
	}
	ret := Op{key: []byte(key)}
	ret.applyOpts(opts)
	switch {
	case ret.limit != 0:
		panic("unexpected limit in watch")
	case ret.serializable:
		panic("unexpected serializable in watch")
	case ret.keysOnly, ret.countOnly:
		panic("unexpected keysOnly or countOnly in watch")
	case ret.count:
		panic("unexpected count in watch")
	case ret.minModRev != 0, ret.maxModRev != 0, ret.minCreateRev != 0, ret.maxCreateRev != 0:
		panic("unexpected revision filter in watch")
	case ret.rev < 0:
		panic("negative start revision in watch")
	}
	return ret
}

// OpTxn returns "txn" operation based on given transaction conditions.
func OpTxn(cmps []Cmp, thenOps []Op, elseOps []Op) Op {
	return Op{t: tTxn, cmps: cmps, thenOps: thenOps, elseOps: elseOps}
}

func (op *Op) applyOpts(opts []OpOption) {
	for _, opt := range opts {
		opt(op)
	}
}

// OpOption configures Operations like Get, Put, Delete.
type OpOption func(*Op)

// WithLimit limits the number of results to return from 'Get' request.
// If WithLimit is given a 0 limit, it is treated as no limit.
func WithLimit(n int64) OpOption { return func(op *Op) { op.limit = n } }

// WithRev specifies the start revision of a 'Watch' request: the watch replays
// changes from rev onwards. It is only supported by Watch; the server has no
// historical reads, so 'Get', 'Iterate' and transaction 'Get' operations with a
// nonzero rev fail with ErrReadRevisionUnsupported instead of reading the
// latest revision.
func WithRev(rev int64) OpOption { return func(op *Op) { op.rev = rev } }

// GetPrefixRangeEnd gets the range end of the prefix.
// 'Get(foo, WithPrefix())' is equal to 'Get(foo, WithRange(GetPrefixRangeEnd(foo))'.
func GetPrefixRangeEnd(prefix string) string {
	return string(getPrefix([]byte(prefix)))
}

func getPrefix(key []byte) []byte {
	end := make([]byte, len(key))
	copy(end, key)
	for i := len(end) - 1; i >= 0; i-- {
		if end[i] < 0xff {
			end[i] = end[i] + 1
			end = end[:i+1]
			return end
		}
	}
	// next prefix does not exist (e.g., 0xffff);
	// default to WithFromKey policy
	return noPrefixEnd
}

// WithPrefix enables 'Get', 'Delete', or 'Watch' requests to operate
// on the keys with matching prefix. For example, 'Get(foo, WithPrefix())'
// can return 'foo1', 'foo2', and so on.
func WithPrefix() OpOption {
	return func(op *Op) {
		op.isOptsWithPrefix = true
		if len(op.key) == 0 {
			op.key, op.end = []byte{0}, []byte{0}
			return
		}
		op.end = getPrefix(op.key)
	}
}

// WithRange specifies the range of 'Get', 'Delete', 'Watch' requests.
// For example, 'Get' requests with 'WithRange(end)' returns
// the keys in the range [key, end).
// endKey must be lexicographically greater than start key.
func WithRange(endKey string) OpOption {
	return func(op *Op) { op.end = []byte(endKey) }
}

// WithFromKey specifies the range of 'Get', 'Delete', 'Watch' requests
// to be equal or greater than the key in the argument.
func WithFromKey() OpOption {
	return func(op *Op) {
		if len(op.key) == 0 {
			op.key = []byte{0}
		}
		op.end = []byte("\x00")
		op.isOptsWithFromKey = true
	}
}

// WithSerializable makes 'Get' request serializable. By default,
// it's linearizable. Serializable requests are better for lower latency
// requirement.
func WithSerializable() OpOption {
	return func(op *Op) { op.serializable = true }
}

// WithKeysOnly makes the 'Get' request return only the keys and the corresponding
// values will be omitted.
func WithKeysOnly() OpOption {
	return func(op *Op) { op.keysOnly = true }
}

// WithCountOnly makes the 'Get' request return only the count of keys.
func WithCountOnly() OpOption {
	return func(op *Op) { op.countOnly = true }
}

// WithMinModRev filters a 'Get' or 'Iterate' request to the keys whose mod
// revision is at least rev; keys last modified before rev are left out. Only
// live keys are filtered: a key deleted after rev is not reported. 0 means no
// lower bound.
//
// Together with the highest mod revision seen so far it lets a reader fetch
// only what changed since: WithMinModRev(watermark+1).
func WithMinModRev(rev int64) OpOption {
	return func(op *Op) { op.minModRev = rev }
}

// WithMaxModRev filters a 'Get' or 'Iterate' request to the keys whose mod
// revision is at most rev. 0 means no upper bound.
func WithMaxModRev(rev int64) OpOption {
	return func(op *Op) { op.maxModRev = rev }
}

// WithMinCreateRev filters a 'Get' or 'Iterate' request to the keys whose
// create revision is at least rev, i.e. keys created at or after rev. 0 means
// no lower bound.
func WithMinCreateRev(rev int64) OpOption {
	return func(op *Op) { op.minCreateRev = rev }
}

// WithMaxCreateRev filters a 'Get' or 'Iterate' request to the keys whose
// create revision is at most rev. 0 means no upper bound.
func WithMaxCreateRev(rev int64) OpOption {
	return func(op *Op) { op.maxCreateRev = rev }
}

// WithPrevKV gets the previous key-value pair before the event happens. If the previous KV is already compacted,
// nothing will be returned.
func WithPrevKV() OpOption {
	return func(op *Op) {
		op.prevKV = true
	}
}

// WithFilterPut discards PUT events from the watcher.
func WithFilterPut() OpOption {
	return func(op *Op) { op.filterPut = true }
}

// WithFilterDelete discards DELETE events from the watcher.
func WithFilterDelete() OpOption {
	return func(op *Op) { op.filterDelete = true }
}

// WithProgressNotify makes the watcher receive periodic progress notifications
// while there are no events.
func WithProgressNotify() OpOption {
	return func(op *Op) { op.progressNotify = true }
}

// WithCount makes the 'Delete' request return the number of deleted key-value pairs
// in DeleteResponse.Deleted. Without WithCount or WithPrevKV the server does not
// count the deleted keys and Deleted is 0 even when keys were deleted.
func WithCount() OpOption {
	return func(op *Op) { op.count = true }
}

// IsOptsWithPrefix returns true if WithPrefix option is called in the given opts.
func IsOptsWithPrefix(opts []OpOption) bool {
	ret := NewOp()
	for _, opt := range opts {
		opt(ret)
	}

	return ret.isOptsWithPrefix
}

// IsOptsWithFromKey returns true if WithFromKey option is called in the given opts.
func IsOptsWithFromKey(opts []OpOption) bool {
	ret := NewOp()
	for _, opt := range opts {
		opt(ret)
	}

	return ret.isOptsWithFromKey
}

// CompareTarget names the key field a comparison inspects. The client API does not consume it;
// build comparisons with Value, CreateRevision or ModRevision instead.
type CompareTarget int

type CompareResult int

const (
	// CompareVersion has no Armada equivalent: Armada keys carry no version counter, so the
	// server has no VERSION compare target.
	//
	// Deprecated: Armada does not support version comparisons. Use CompareCreated or
	// CompareModified, or build comparisons with CreateRevision or ModRevision.
	CompareVersion CompareTarget = iota
	// CompareCreated compares the creation revision of a key, see CreateRevision.
	CompareCreated
	// CompareModified compares the modification revision of a key, see ModRevision.
	CompareModified
	// CompareValue compares the value of a key, see Value.
	CompareValue
)

// Cmp is a transaction predicate. Build one with Value, CreateRevision or ModRevision and set
// its operator and operand with Compare.
type Cmp struct {
	*armadapb.Compare
}

// Compare sets the comparison operator and the right-hand operand of cmp. The stored field of
// the key (or of every live key in the range, see Cmp.WithRange and Cmp.WithPrefix) is the
// left-hand side.
//
// result is one of "=", "!=", ">" or "<". v must be a string for Value comparisons and an int64
// or int revision for CreateRevision and ModRevision comparisons. Compare panics on an unknown
// operator or an operand of the wrong type.
//
// A missing key has creation and modification revision 0, so
// Compare(CreateRevision(key), "=", 0) holds only when the key does not exist and
// Compare(CreateRevision(key), ">", 0) only when it does. A Value comparison never holds for a
// missing key.
func Compare(cmp Cmp, result string, v any) Cmp {
	var r armadapb.Compare_CompareResult

	switch result {
	case "=":
		r = armadapb.Compare_EQUAL
	case "!=":
		r = armadapb.Compare_NOT_EQUAL
	case ">":
		r = armadapb.Compare_GREATER
	case "<":
		r = armadapb.Compare_LESS
	default:
		panic("Unknown result op")
	}

	cmp.Result = r
	switch cmp.Target {
	case armadapb.Compare_VALUE:
		val, ok := v.(string)
		if !ok {
			panic("bad compare value")
		}
		cmp.TargetUnion = &armadapb.Compare_Value{Value: []byte(val)}
	case armadapb.Compare_CREATE:
		cmp.TargetUnion = &armadapb.Compare_CreateRevision{CreateRevision: mustInt64(v)}
	case armadapb.Compare_MOD:
		cmp.TargetUnion = &armadapb.Compare_ModRevision{ModRevision: mustInt64(v)}
	default:
		panic("Unknown compare type")
	}
	return cmp
}

// Value returns a comparison on the value of key; set the operator and operand with Compare.
//
// Passed to If without Compare, it is an existence check: it holds when key exists or, with
// Cmp.WithRange or Cmp.WithPrefix, when at least one key in the range exists.
func Value(key string) Cmp {
	cmp := Cmp{Compare: &armadapb.Compare{}}
	cmp.Key = []byte(key)
	cmp.Target = armadapb.Compare_VALUE
	return cmp
}

// CreateRevision returns a comparison on the creation revision of key, the revision at which
// the current incarnation of the key was created; a missing key has creation revision 0. Set the
// operator and revision with Compare, for example Compare(CreateRevision("k"), "=", 0) to insert
// only if absent.
func CreateRevision(key string) Cmp {
	cmp := Cmp{Compare: &armadapb.Compare{}}
	cmp.Key = []byte(key)
	cmp.Target = armadapb.Compare_CREATE
	return cmp
}

// ModRevision returns a comparison on the modification revision of key, the revision of its last
// write; a missing key has modification revision 0. Set the operator and revision with Compare,
// for example Compare(ModRevision("k"), "=", kv.ModRevision) to write only if the key has not
// changed since it was read.
func ModRevision(key string) Cmp {
	cmp := Cmp{Compare: &armadapb.Compare{}}
	cmp.Key = []byte(key)
	cmp.Target = armadapb.Compare_MOD
	return cmp
}

func mustInt64(v any) int64 {
	switch val := v.(type) {
	case int64:
		return val
	case int:
		return int64(val)
	default:
		panic("bad compare value")
	}
}

// KeyBytes returns the byte slice holding with the comparison key.
func (cmp Cmp) KeyBytes() []byte { return cmp.Key }

// WithKeyBytes sets the byte slice for the comparison key.
func (cmp Cmp) WithKeyBytes(key []byte) Cmp {
	cmp.Key = key
	return cmp
}

// ValueBytes returns the byte slice holding the comparison value, if any.
func (cmp Cmp) ValueBytes() []byte {
	if tu, ok := cmp.TargetUnion.(*armadapb.Compare_Value); ok {
		return tu.Value
	}
	return nil
}

// WithValueBytes sets the byte slice for the comparison's value.
func (cmp Cmp) WithValueBytes(v []byte) Cmp {
	cmp.TargetUnion.(*armadapb.Compare_Value).Value = v
	return cmp
}

// WithRange sets the comparison to scan the range [key, end). The comparison holds only if it
// holds for every live key in the range. On an empty range, a revision comparison is evaluated
// once against revision 0, a Value comparison fails, and a Value existence check fails.
func (cmp Cmp) WithRange(end string) Cmp {
	cmp.RangeEnd = []byte(end)
	return cmp
}

// WithPrefix sets the comparison to scan all keys prefixed by the key, see WithRange.
func (cmp Cmp) WithPrefix() Cmp {
	cmp.RangeEnd = getPrefix(cmp.Key)
	return cmp
}
