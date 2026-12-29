package client

import (
	"context"
	"encoding/json"
	"errors"
	"net"
	"os"
	"path/filepath"
	"runtime"
	"testing"

	armadapb "github.com/armadakv/client/go/internal/proto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	grpcstatus "google.golang.org/grpc/status"
	"google.golang.org/grpc/test/bufconn"
)

type coreConformanceFixture struct {
	Scenarios struct {
		GetDefault        rangeScenario      `json:"getDefault"`
		GetPrefixKeysOnly rangeScenario      `json:"getPrefixKeysOnly"`
		GetCountOnlyRange rangeScenario      `json:"getCountOnlyRange"`
		GetRevFilters     rangeScenario      `json:"getRevisionFilters"`
		IteratePrefix     iterateScenario    `json:"iteratePrefix"`
		IterateRevFilters iterateScenario    `json:"iterateRevisionFilters"`
		PutPrevKV         putScenario        `json:"putPrevKV"`
		DeletePrefixPrev  deleteScenario     `json:"deletePrefixPrevKV"`
		DeleteRange       deleteScenario     `json:"deleteRange"`
		TxnCompareAndOps  txnScenario        `json:"txnCompareAndOps"`
		TxnFailureOps     txnScenario        `json:"txnFailureOps"`
		TxnCompareTargets txnTargetsScenario `json:"txnCompareTargets"`
		TxnGetRevFilters  rangeScenario      `json:"txnGetRevisionFilters"`
		GetUnavailable    errorScenario      `json:"getUnavailableError"`
		MemberList        memberListScenario `json:"memberList"`

		WatchOptions       watchScenario `json:"watchOptions"`
		WatchFilters       watchScenario `json:"watchFilters"`
		WatchFragments     watchScenario `json:"watchFragments"`
		WatchProgress      watchScenario `json:"watchProgressResume"`
		WatchResumeEvents  watchScenario `json:"watchResumeAfterEvents"`
		WatchResumeNow     watchScenario `json:"watchResumeStartNow"`
		WatchCompacted     watchScenario `json:"watchCompacted"`
		WatchCreateCancels watchScenario `json:"watchCreateCanceled"`
	} `json:"scenarios"`
}

// watchScenario scripts one fake stream per entry of Streams; a stream without
// an error stays open until the client closes it.
type watchScenario struct {
	Table             string                  `json:"table"`
	Key               string                  `json:"key"`
	Options           watchOptions            `json:"options"`
	Streams           []watchStreamFixture    `json:"streams"`
	ExpectedRequests  []watchExpectedRequest  `json:"expectedRequests"`
	ExpectedResponses []watchExpectedResponse `json:"expectedResponses"`
	ExpectedError     *watchExpectedError     `json:"expectedError"`
}

type watchOptions struct {
	RangeEnd       string `json:"rangeEnd"`
	Prefix         bool   `json:"prefix"`
	StartRevision  int64  `json:"startRevision"`
	PrevKV         bool   `json:"prevKV"`
	ProgressNotify bool   `json:"progressNotify"`
	FilterPut      bool   `json:"filterPut"`
	FilterDelete   bool   `json:"filterDelete"`
}

type watchStreamFixture struct {
	Responses []watchResponseFixture `json:"responses"`
	Error     string                 `json:"error"`
}

type watchResponseFixture struct {
	Header          responseHeader `json:"header"`
	Created         bool           `json:"created"`
	Canceled        bool           `json:"canceled"`
	CompactRevision int64          `json:"compactRevision"`
	CancelReason    string         `json:"cancelReason"`
	Fragment        bool           `json:"fragment"`
	Events          []watchEvent   `json:"events"`
}

type watchEvent struct {
	Type   string   `json:"type"`
	Kv     watchKV  `json:"kv"`
	PrevKv *watchKV `json:"prevKv"`
}

type watchKV struct {
	Key            string `json:"key"`
	Value          string `json:"value"`
	CreateRevision int64  `json:"createRevision"`
	ModRevision    int64  `json:"modRevision"`
}

type watchExpectedRequest struct {
	RangeEnd       string   `json:"rangeEnd"`
	StartRevision  int64    `json:"startRevision"`
	PrevKV         bool     `json:"prevKV"`
	ProgressNotify bool     `json:"progressNotify"`
	Fragment       bool     `json:"fragment"`
	Filters        []string `json:"filters"`
}

type watchExpectedResponse struct {
	Revision       uint64       `json:"revision"`
	ProgressNotify bool         `json:"progressNotify"`
	Events         []watchEvent `json:"events"`
}

type watchExpectedError struct {
	Type            string `json:"type"`
	CompactRevision int64  `json:"compactRevision"`
	Reason          string `json:"reason"`
}

type rangeScenario struct {
	Table           string        `json:"table"`
	Key             string        `json:"key"`
	Options         rangeOptions  `json:"options"`
	ExpectedRequest rangeExpected `json:"expectedRequest"`
	Response        rangeResponse `json:"response"`
}

type putScenario struct {
	Table           string      `json:"table"`
	Key             string      `json:"key"`
	Value           string      `json:"value"`
	Options         putOptions  `json:"options"`
	ExpectedRequest putExpected `json:"expectedRequest"`
	Response        putResponse `json:"response"`
}

type iterateScenario struct {
	Table           string          `json:"table"`
	Key             string          `json:"key"`
	Options         rangeOptions    `json:"options"`
	ExpectedRequest rangeExpected   `json:"expectedRequest"`
	ResponseChunks  []rangeResponse `json:"responseChunks"`
}

type deleteScenario struct {
	Table           string         `json:"table"`
	Key             string         `json:"key"`
	Options         deleteOptions  `json:"options"`
	ExpectedRequest deleteExpected `json:"expectedRequest"`
	Response        deleteResponse `json:"response"`
}

type txnScenario struct {
	Table    string             `json:"table"`
	Compare  txnCompareScenario `json:"compare"`
	Success  []txnOpScenario    `json:"success"`
	Failure  []txnOpScenario    `json:"failure"`
	Response txnResponse        `json:"response"`
}

type memberListScenario struct {
	Cluster string             `json:"cluster"`
	Members []memberListMember `json:"members"`
}

type rangeOptions struct {
	RangeEnd     string `json:"rangeEnd"`
	Prefix       bool   `json:"prefix"`
	Serializable bool   `json:"serializable"`
	KeysOnly     bool   `json:"keysOnly"`
	CountOnly    bool   `json:"countOnly"`
	Limit        int64  `json:"limit"`
	revisionFilters
}

// revisionFilters are the mod and create revision bounds of a range request.
type revisionFilters struct {
	MinModRevision    int64 `json:"minModRevision"`
	MaxModRevision    int64 `json:"maxModRevision"`
	MinCreateRevision int64 `json:"minCreateRevision"`
	MaxCreateRevision int64 `json:"maxCreateRevision"`
}

// revisionFilterOptions returns the options setting the given bounds; a zero
// bound sets nothing.
func revisionFilterOptions(f revisionFilters) []OpOption {
	var opts []OpOption
	if f.MinModRevision != 0 {
		opts = append(opts, WithMinModRev(f.MinModRevision))
	}
	if f.MaxModRevision != 0 {
		opts = append(opts, WithMaxModRev(f.MaxModRevision))
	}
	if f.MinCreateRevision != 0 {
		opts = append(opts, WithMinCreateRev(f.MinCreateRevision))
	}
	if f.MaxCreateRevision != 0 {
		opts = append(opts, WithMaxCreateRev(f.MaxCreateRevision))
	}
	return opts
}

// assertRevisionFilters checks the bounds on the recorded op and on the
// RangeRequest it is sent as.
func assertRevisionFilters(t *testing.T, op Op, table string, want revisionFilters) {
	t.Helper()
	assertEqual(t, op.MinModRev(), want.MinModRevision, "op min mod revision")
	assertEqual(t, op.MaxModRev(), want.MaxModRevision, "op max mod revision")
	assertEqual(t, op.MinCreateRev(), want.MinCreateRevision, "op min create revision")
	assertEqual(t, op.MaxCreateRev(), want.MaxCreateRevision, "op max create revision")
	req := op.toRangeRequest(table)
	assertEqual(t, req.MinModRevision, want.MinModRevision, "request min mod revision")
	assertEqual(t, req.MaxModRevision, want.MaxModRevision, "request max mod revision")
	assertEqual(t, req.MinCreateRevision, want.MinCreateRevision, "request min create revision")
	assertEqual(t, req.MaxCreateRevision, want.MaxCreateRevision, "request max create revision")
}

type putOptions struct {
	PrevKV bool `json:"prevKV"`
}

type deleteOptions struct {
	RangeEnd string `json:"rangeEnd"`
	Prefix   bool   `json:"prefix"`
	PrevKV   bool   `json:"prevKV"`
}

type rangeExpected struct {
	RangeEnd     string `json:"rangeEnd"`
	Limit        int64  `json:"limit"`
	Linearizable bool   `json:"linearizable"`
	KeysOnly     bool   `json:"keysOnly"`
	CountOnly    bool   `json:"countOnly"`
	revisionFilters
}

type putExpected struct {
	PrevKV bool `json:"prevKV"`
}

type deleteExpected struct {
	RangeEnd string `json:"rangeEnd"`
	PrevKV   bool   `json:"prevKV"`
}

type responseHeader struct {
	Revision uint64 `json:"revision"`
}

type kvPair struct {
	Key   string `json:"key"`
	Value string `json:"value"`
}

type rangeResponse struct {
	Header responseHeader `json:"header"`
	KVs    []kvPair       `json:"kvs"`
	Count  int64          `json:"count"`
	More   bool           `json:"more"`
}

type putResponse struct {
	Header responseHeader `json:"header"`
	PrevKV kvPair         `json:"prevKv"`
}

type deleteResponse struct {
	Header  responseHeader `json:"header"`
	Deleted int64          `json:"deleted"`
	PrevKVs []kvPair       `json:"prevKvs"`
}

type txnCompareScenario struct {
	Key    string `json:"key"`
	Value  string `json:"value"`
	Result string `json:"result"`
}

// txnTargetsScenario lists compares built through the SDK and the wire Compare each must produce.
// target is VALUE, CREATE, MOD, or EXISTS for the operand-less existence check.
type txnTargetsScenario struct {
	Table string              `json:"table"`
	Cases []txnTargetCaseSpec `json:"cases"`
}

type txnTargetCaseSpec struct {
	Name     string `json:"name"`
	Key      string `json:"key"`
	RangeEnd string `json:"rangeEnd"`
	Prefix   bool   `json:"prefix"`
	Target   string `json:"target"`
	Result   string `json:"result"`
	Value    string `json:"value"`
	Revision int64  `json:"revision"`
	Expected struct {
		RangeEnd    string `json:"rangeEnd"`
		Target      string `json:"target"`
		Result      string `json:"result"`
		TargetUnion string `json:"targetUnion"`
		Value       string `json:"value"`
		Revision    int64  `json:"revision"`
	} `json:"expected"`
}

var conformanceCompareOperators = map[string]string{"EQUAL": "=", "NOT_EQUAL": "!=", "GREATER": ">", "LESS": "<"}

func buildConformanceCmp(t *testing.T, c txnTargetCaseSpec) Cmp {
	t.Helper()
	var cmp Cmp
	switch c.Target {
	case "VALUE", "EXISTS":
		cmp = Value(c.Key)
	case "CREATE":
		cmp = CreateRevision(c.Key)
	case "MOD":
		cmp = ModRevision(c.Key)
	default:
		t.Fatalf("unknown compare target %q", c.Target)
	}
	if c.Prefix {
		cmp = cmp.WithPrefix()
	} else if c.RangeEnd != "" {
		cmp = cmp.WithRange(c.RangeEnd)
	}
	switch c.Target {
	case "EXISTS":
		return cmp
	case "VALUE":
		return Compare(cmp, conformanceCompareOperators[c.Result], c.Value)
	default:
		return Compare(cmp, conformanceCompareOperators[c.Result], c.Revision)
	}
}

func assertConformanceCompare(t *testing.T, got *armadapb.Compare, c txnTargetCaseSpec) {
	t.Helper()
	want := c.Expected
	assertEqual(t, string(got.Key), c.Key, "compare key")
	assertEqual(t, string(got.RangeEnd), want.RangeEnd, "compare range end")
	assertEqual(t, got.Target.String(), want.Target, "compare target")
	assertEqual(t, got.Result.String(), want.Result, "compare result")
	switch want.TargetUnion {
	case "none":
		if got.TargetUnion != nil {
			t.Fatalf("expected no compare target union, got %T", got.TargetUnion)
		}
	case "value":
		tu, ok := got.TargetUnion.(*armadapb.Compare_Value)
		if !ok {
			t.Fatalf("expected value target union, got %T", got.TargetUnion)
		}
		assertEqual(t, string(tu.Value), want.Value, "compare value")
	case "createRevision":
		tu, ok := got.TargetUnion.(*armadapb.Compare_CreateRevision)
		if !ok {
			t.Fatalf("expected create_revision target union, got %T", got.TargetUnion)
		}
		assertEqual(t, tu.CreateRevision, want.Revision, "compare create revision")
	case "modRevision":
		tu, ok := got.TargetUnion.(*armadapb.Compare_ModRevision)
		if !ok {
			t.Fatalf("expected mod_revision target union, got %T", got.TargetUnion)
		}
		assertEqual(t, tu.ModRevision, want.Revision, "compare mod revision")
	default:
		t.Fatalf("unknown expected target union %q", want.TargetUnion)
	}
}

type txnOpScenario struct {
	Type   string `json:"type"`
	Key    string `json:"key"`
	Value  string `json:"value"`
	PrevKV bool   `json:"prevKV"`
}

type txnResponse struct {
	Header    responseHeader  `json:"header"`
	Succeeded bool            `json:"succeeded"`
	Responses []txnResponseOp `json:"responses"`
}

type txnResponseOp struct {
	Type    string   `json:"type"`
	PrevKV  *kvPair  `json:"prevKv"`
	Deleted int64    `json:"deleted"`
	PrevKVs []kvPair `json:"prevKvs"`
}

type memberListMember struct {
	ID         string   `json:"id"`
	Name       string   `json:"name"`
	PeerURLs   []string `json:"peerURLs"`
	ClientURLs []string `json:"clientURLs"`
}

type errorScenario struct {
	Table string `json:"table"`
	Key   string `json:"key"`
	Code  string `json:"code"`
}

func TestCoreConformance(t *testing.T) {
	fixture := loadCoreConformanceFixture(t)

	t.Run("get default", func(t *testing.T) {
		scenario := fixture.Scenarios.GetDefault
		fake, stop := NewFake(FakeResponse{Response: (&GetResponse{
			Header: &ResponseHeader{Revision: scenario.Response.Header.Revision},
			Kvs:    fixtureKVs(scenario.Response.KVs),
			Count:  scenario.Response.Count,
		}).OpResponse()})
		defer stop()

		client := fake.Client()
		defer client.Close()

		resp, err := client.Get(context.Background(), scenario.Table, scenario.Key)
		if err != nil {
			t.Fatalf("get default returned error: %v", err)
		}

		recorded := singleRecordedRequest(t, fake.RecordedRequests())
		assertEqual(t, recorded.Table, scenario.Table, "table")
		assertEqual(t, string(recorded.Request.KeyBytes()), scenario.Key, "key")
		assertEqual(t, string(recorded.Request.RangeBytes()), scenario.ExpectedRequest.RangeEnd, "range end")
		assertEqual(t, recorded.Request.limit, scenario.ExpectedRequest.Limit, "limit")
		assertEqual(t, !recorded.Request.IsSerializable(), scenario.ExpectedRequest.Linearizable, "linearizable")
		assertEqual(t, recorded.Request.IsKeysOnly(), scenario.ExpectedRequest.KeysOnly, "keysOnly")
		assertEqual(t, recorded.Request.IsCountOnly(), scenario.ExpectedRequest.CountOnly, "countOnly")

		assertEqual(t, resp.Header.Revision, scenario.Response.Header.Revision, "response revision")
		assertEqual(t, len(resp.Kvs), len(scenario.Response.KVs), "response kv count")
		assertEqual(t, string(resp.Kvs[0].Key), scenario.Response.KVs[0].Key, "response key")
		assertEqual(t, string(resp.Kvs[0].Value), scenario.Response.KVs[0].Value, "response value")
		assertEqual(t, resp.Count, scenario.Response.Count, "response count")
	})

	t.Run("get prefix keys only", func(t *testing.T) {
		scenario := fixture.Scenarios.GetPrefixKeysOnly
		fake, stop := NewFake(FakeResponse{Response: (&GetResponse{
			Header: &ResponseHeader{Revision: scenario.Response.Header.Revision},
			Kvs:    fixtureKVs(scenario.Response.KVs),
			Count:  scenario.Response.Count,
			More:   scenario.Response.More,
		}).OpResponse()})
		defer stop()

		client := fake.Client()
		defer client.Close()

		resp, err := client.Get(
			context.Background(),
			scenario.Table,
			scenario.Key,
			WithPrefix(),
			WithSerializable(),
			WithKeysOnly(),
			WithLimit(scenario.Options.Limit),
		)
		if err != nil {
			t.Fatalf("get prefix returned error: %v", err)
		}

		recorded := singleRecordedRequest(t, fake.RecordedRequests())
		assertEqual(t, string(recorded.Request.RangeBytes()), scenario.ExpectedRequest.RangeEnd, "range end")
		assertEqual(t, recorded.Request.limit, scenario.ExpectedRequest.Limit, "limit")
		assertEqual(t, !recorded.Request.IsSerializable(), scenario.ExpectedRequest.Linearizable, "linearizable")
		assertEqual(t, recorded.Request.IsKeysOnly(), scenario.ExpectedRequest.KeysOnly, "keysOnly")
		assertEqual(t, resp.Count, scenario.Response.Count, "response count")
		assertEqual(t, resp.More, scenario.Response.More, "response more")
	})

	t.Run("get count only range", func(t *testing.T) {
		scenario := fixture.Scenarios.GetCountOnlyRange
		fake, stop := NewFake(FakeResponse{Response: (&GetResponse{
			Header: &ResponseHeader{Revision: scenario.Response.Header.Revision},
			Kvs:    fixtureKVs(scenario.Response.KVs),
			Count:  scenario.Response.Count,
		}).OpResponse()})
		defer stop()

		client := fake.Client()
		defer client.Close()

		resp, err := client.Get(
			context.Background(),
			scenario.Table,
			scenario.Key,
			WithRange(scenario.Options.RangeEnd),
			WithCountOnly(),
		)
		if err != nil {
			t.Fatalf("get count only returned error: %v", err)
		}

		recorded := singleRecordedRequest(t, fake.RecordedRequests())
		assertEqual(t, string(recorded.Request.RangeBytes()), scenario.ExpectedRequest.RangeEnd, "range end")
		assertEqual(t, !recorded.Request.IsSerializable(), scenario.ExpectedRequest.Linearizable, "linearizable")
		assertEqual(t, recorded.Request.IsCountOnly(), scenario.ExpectedRequest.CountOnly, "countOnly")
		assertEqual(t, resp.Count, scenario.Response.Count, "response count")
		assertEqual(t, len(resp.Kvs), 0, "response kv count")
	})

	t.Run("get revision filters", func(t *testing.T) {
		scenario := fixture.Scenarios.GetRevFilters
		fake, stop := NewFake(FakeResponse{Response: (&GetResponse{
			Header: &ResponseHeader{Revision: scenario.Response.Header.Revision},
			Kvs:    fixtureKVs(scenario.Response.KVs),
			Count:  scenario.Response.Count,
		}).OpResponse()})
		defer stop()

		client := fake.Client()
		defer client.Close()

		opts := append([]OpOption{WithPrefix(), WithSerializable()}, revisionFilterOptions(scenario.Options.revisionFilters)...)
		resp, err := client.Get(context.Background(), scenario.Table, scenario.Key, opts...)
		if err != nil {
			t.Fatalf("get with revision filters returned error: %v", err)
		}

		recorded := singleRecordedRequest(t, fake.RecordedRequests())
		assertEqual(t, string(recorded.Request.RangeBytes()), scenario.ExpectedRequest.RangeEnd, "range end")
		assertEqual(t, !recorded.Request.IsSerializable(), scenario.ExpectedRequest.Linearizable, "linearizable")
		assertRevisionFilters(t, recorded.Request, scenario.Table, scenario.ExpectedRequest.revisionFilters)
		assertEqual(t, resp.Count, scenario.Response.Count, "response count")
	})

	t.Run("iterate revision filters", func(t *testing.T) {
		scenario := fixture.Scenarios.IterateRevFilters
		chunks := iterateChunks(scenario.ResponseChunks)
		fake, stop := NewFake(FakeResponse{Response: IteratorResponse(func(yield func(response *GetResponse, err error) bool) {
			for _, chunk := range chunks {
				if !yield(chunk, nil) {
					return
				}
			}
		}).OpResponse()})
		defer stop()

		client := fake.Client()
		defer client.Close()

		opts := append([]OpOption{WithPrefix(), WithSerializable()}, revisionFilterOptions(scenario.Options.revisionFilters)...)
		iter, err := client.Iterate(context.Background(), scenario.Table, scenario.Key, opts...)
		if err != nil {
			t.Fatalf("iterate with revision filters returned error: %v", err)
		}
		var keys []string
		iter(func(response *GetResponse, err error) bool {
			if err != nil {
				t.Fatalf("iterate callback returned error: %v", err)
			}
			for _, kv := range response.Kvs {
				keys = append(keys, string(kv.Key))
			}
			return true
		})

		recorded := singleRecordedRequest(t, fake.RecordedRequests())
		assertEqual(t, string(recorded.Request.RangeBytes()), scenario.ExpectedRequest.RangeEnd, "range end")
		assertRevisionFilters(t, recorded.Request, scenario.Table, scenario.ExpectedRequest.revisionFilters)
		assertEqual(t, len(keys), len(scenario.ResponseChunks), "iterate key count")
	})

	t.Run("iterate prefix", func(t *testing.T) {
		scenario := fixture.Scenarios.IteratePrefix
		chunks := iterateChunks(scenario.ResponseChunks)
		fake, stop := NewFake(FakeResponse{Response: IteratorResponse(func(yield func(response *GetResponse, err error) bool) {
			for _, chunk := range chunks {
				if !yield(chunk, nil) {
					return
				}
			}
		}).OpResponse()})
		defer stop()

		client := fake.Client()
		defer client.Close()

		iter, err := client.Iterate(
			context.Background(),
			scenario.Table,
			scenario.Key,
			WithPrefix(),
			WithSerializable(),
			WithLimit(scenario.Options.Limit),
		)
		if err != nil {
			t.Fatalf("iterate returned error: %v", err)
		}

		var responses []*GetResponse
		iter(func(response *GetResponse, err error) bool {
			if err != nil {
				t.Fatalf("iterate callback returned error: %v", err)
			}
			responses = append(responses, response)
			return true
		})

		recorded := singleRecordedRequest(t, fake.RecordedRequests())
		assertEqual(t, string(recorded.Request.RangeBytes()), scenario.ExpectedRequest.RangeEnd, "range end")
		assertEqual(t, recorded.Request.limit, scenario.ExpectedRequest.Limit, "limit")
		assertEqual(t, !recorded.Request.IsSerializable(), scenario.ExpectedRequest.Linearizable, "linearizable")
		assertEqual(t, len(responses), len(scenario.ResponseChunks), "iterate chunk count")
		assertEqual(t, string(responses[0].Kvs[0].Key), scenario.ResponseChunks[0].KVs[0].Key, "iterate first key")
		assertEqual(t, string(responses[1].Kvs[0].Key), scenario.ResponseChunks[1].KVs[0].Key, "iterate second key")
	})

	t.Run("put prev kv", func(t *testing.T) {
		scenario := fixture.Scenarios.PutPrevKV
		fake, stop := NewFake(FakeResponse{Response: (&PutResponse{
			Header: &ResponseHeader{Revision: scenario.Response.Header.Revision},
			PrevKv: &KeyValue{Key: []byte(scenario.Response.PrevKV.Key), Value: []byte(scenario.Response.PrevKV.Value)},
		}).OpResponse()})
		defer stop()

		client := fake.Client()
		defer client.Close()

		resp, err := client.Put(context.Background(), scenario.Table, scenario.Key, scenario.Value, WithPrevKV())
		if err != nil {
			t.Fatalf("put returned error: %v", err)
		}

		recorded := singleRecordedRequest(t, fake.RecordedRequests())
		assertEqual(t, recorded.Request.prevKV, scenario.ExpectedRequest.PrevKV, "prevKV")
		assertEqual(t, string(resp.PrevKv.Key), scenario.Response.PrevKV.Key, "response prev key")
		assertEqual(t, string(resp.PrevKv.Value), scenario.Response.PrevKV.Value, "response prev value")
	})

	t.Run("delete prefix prev kv", func(t *testing.T) {
		scenario := fixture.Scenarios.DeletePrefixPrev
		fake, stop := NewFake(FakeResponse{Response: (&DeleteResponse{
			Header:  &ResponseHeader{Revision: scenario.Response.Header.Revision},
			Deleted: scenario.Response.Deleted,
			PrevKvs: fixtureKVs(scenario.Response.PrevKVs),
		}).OpResponse()})
		defer stop()

		client := fake.Client()
		defer client.Close()

		resp, err := client.Delete(context.Background(), scenario.Table, scenario.Key, WithPrefix(), WithPrevKV())
		if err != nil {
			t.Fatalf("delete returned error: %v", err)
		}

		recorded := singleRecordedRequest(t, fake.RecordedRequests())
		assertEqual(t, string(recorded.Request.RangeBytes()), scenario.ExpectedRequest.RangeEnd, "range end")
		assertEqual(t, recorded.Request.prevKV, scenario.ExpectedRequest.PrevKV, "prevKV")
		assertEqual(t, resp.Deleted, scenario.Response.Deleted, "deleted count")
		assertEqual(t, string(resp.PrevKvs[0].Key), scenario.Response.PrevKVs[0].Key, "response prev key")
	})

	t.Run("delete range", func(t *testing.T) {
		scenario := fixture.Scenarios.DeleteRange
		fake, stop := NewFake(FakeResponse{Response: (&DeleteResponse{
			Header:  &ResponseHeader{Revision: scenario.Response.Header.Revision},
			Deleted: scenario.Response.Deleted,
			PrevKvs: fixtureKVs(scenario.Response.PrevKVs),
		}).OpResponse()})
		defer stop()

		client := fake.Client()
		defer client.Close()

		resp, err := client.Delete(context.Background(), scenario.Table, scenario.Key, WithRange(scenario.Options.RangeEnd))
		if err != nil {
			t.Fatalf("delete range returned error: %v", err)
		}

		recorded := singleRecordedRequest(t, fake.RecordedRequests())
		assertEqual(t, string(recorded.Request.RangeBytes()), scenario.ExpectedRequest.RangeEnd, "range end")
		assertEqual(t, recorded.Request.prevKV, scenario.ExpectedRequest.PrevKV, "prevKV")
		assertEqual(t, resp.Deleted, scenario.Response.Deleted, "deleted count")
	})

	t.Run("txn compare and ops", func(t *testing.T) {
		scenario := fixture.Scenarios.TxnCompareAndOps
		fake, stop := NewFake(FakeResponse{Response: (&TxnResponse{
			Header:    &ResponseHeader{Revision: scenario.Response.Header.Revision},
			Succeeded: scenario.Response.Succeeded,
			Responses: []*ResponseOp{
				NewResponseOp(&PutResponse{PrevKv: &KeyValue{Key: []byte(scenario.Response.Responses[0].PrevKV.Key), Value: []byte(scenario.Response.Responses[0].PrevKV.Value)}}),
				NewResponseOp(&DeleteResponse{Deleted: scenario.Response.Responses[1].Deleted, PrevKvs: fixtureKVs(scenario.Response.Responses[1].PrevKVs)}),
			},
		}).OpResponse()})
		defer stop()

		client := fake.Client()
		defer client.Close()

		resp, err := client.Txn(context.Background(), scenario.Table).
			If(Compare(Value(scenario.Compare.Key), "=", scenario.Compare.Value)).
			Then(OpPut(scenario.Success[0].Key, scenario.Success[0].Value, WithPrevKV()), OpDelete(scenario.Success[1].Key, WithPrevKV())).
			Else(OpGet(scenario.Failure[0].Key)).
			Commit()
		if err != nil {
			t.Fatalf("txn returned error: %v", err)
		}

		recorded := singleRecordedRequest(t, fake.RecordedRequests())
		assertEqual(t, len(recorded.Request.cmps), 1, "compare count")
		assertEqual(t, string(recorded.Request.cmps[0].KeyBytes()), scenario.Compare.Key, "compare key")
		assertEqual(t, string(recorded.Request.cmps[0].ValueBytes()), scenario.Compare.Value, "compare value")
		assertEqual(t, len(recorded.Request.thenOps), len(scenario.Success), "success op count")
		assertEqual(t, len(recorded.Request.elseOps), len(scenario.Failure), "failure op count")
		if !recorded.Request.thenOps[0].IsPut() || !recorded.Request.thenOps[1].IsDelete() || !recorded.Request.elseOps[0].IsGet() {
			t.Fatalf("unexpected txn op ordering")
		}
		assertEqual(t, recorded.Request.thenOps[0].prevKV, scenario.Success[0].PrevKV, "txn put prevKV")
		assertEqual(t, recorded.Request.thenOps[1].prevKV, scenario.Success[1].PrevKV, "txn delete prevKV")
		if len(resp.Responses) != len(scenario.Response.Responses) || !resp.Responses[0].IsPut() || !resp.Responses[1].IsDelete() {
			t.Fatalf("unexpected txn response ordering")
		}
		assertEqual(t, string(resp.Responses[0].Put().PrevKv.Key), scenario.Response.Responses[0].PrevKV.Key, "txn response put key")
		assertEqual(t, resp.Responses[1].Delete().Deleted, scenario.Response.Responses[1].Deleted, "txn response delete count")
	})

	t.Run("txn failure ops", func(t *testing.T) {
		scenario := fixture.Scenarios.TxnFailureOps
		fake, stop := NewFake(FakeResponse{Response: (&TxnResponse{
			Header:    &ResponseHeader{Revision: scenario.Response.Header.Revision},
			Succeeded: scenario.Response.Succeeded,
			Responses: []*ResponseOp{
				NewResponseOp(&GetResponse{}),
				NewResponseOp(&DeleteResponse{Deleted: scenario.Response.Responses[1].Deleted, PrevKvs: fixtureKVs(scenario.Response.Responses[1].PrevKVs)}),
			},
		}).OpResponse()})
		defer stop()

		client := fake.Client()
		defer client.Close()

		resp, err := client.Txn(context.Background(), scenario.Table).
			If(Compare(Value(scenario.Compare.Key), "=", scenario.Compare.Value)).
			Then(OpPut(scenario.Success[0].Key, scenario.Success[0].Value, WithPrevKV())).
			Else(OpGet(scenario.Failure[0].Key), OpDelete(scenario.Failure[1].Key, WithPrevKV())).
			Commit()
		if err != nil {
			t.Fatalf("txn failure branch returned error: %v", err)
		}

		recorded := singleRecordedRequest(t, fake.RecordedRequests())
		assertEqual(t, len(recorded.Request.thenOps), len(scenario.Success), "success op count")
		assertEqual(t, len(recorded.Request.elseOps), len(scenario.Failure), "failure op count")
		if !recorded.Request.elseOps[0].IsGet() || !recorded.Request.elseOps[1].IsDelete() {
			t.Fatalf("unexpected txn failure op ordering")
		}
		assertEqual(t, resp.Succeeded, scenario.Response.Succeeded, "txn succeeded")
		if len(resp.Responses) != len(scenario.Response.Responses) || !resp.Responses[0].IsGet() || !resp.Responses[1].IsDelete() {
			t.Fatalf("unexpected txn failure response ordering")
		}
		assertEqual(t, resp.Responses[1].Delete().Deleted, scenario.Response.Responses[1].Deleted, "txn failure delete count")
	})

	t.Run("txn compare targets", func(t *testing.T) {
		scenario := fixture.Scenarios.TxnCompareTargets
		if len(scenario.Cases) == 0 {
			t.Fatal("txnCompareTargets has no cases")
		}
		for _, c := range scenario.Cases {
			t.Run(c.Name, func(t *testing.T) {
				fake, stop := NewFake(FakeResponse{Response: (&TxnResponse{Succeeded: true}).OpResponse()})
				defer stop()

				client := fake.Client()
				defer client.Close()

				if _, err := client.Txn(context.Background(), scenario.Table).If(buildConformanceCmp(t, c)).Commit(); err != nil {
					t.Fatalf("txn returned error: %v", err)
				}

				recorded := singleRecordedRequest(t, fake.RecordedRequests())
				assertEqual(t, recorded.Table, scenario.Table, "txn table")
				assertEqual(t, len(recorded.Request.cmps), 1, "compare count")
				assertConformanceCompare(t, recorded.Request.cmps[0].Compare, c)
			})
		}
	})

	t.Run("txn get revision filters", func(t *testing.T) {
		scenario := fixture.Scenarios.TxnGetRevFilters
		fake, stop := NewFake(FakeResponse{Response: (&TxnResponse{Succeeded: true}).OpResponse()})
		defer stop()

		client := fake.Client()
		defer client.Close()

		opts := []OpOption{WithPrefix(), WithKeysOnly(), WithLimit(scenario.Options.Limit)}
		opts = append(opts, revisionFilterOptions(scenario.Options.revisionFilters)...)
		if _, err := client.Txn(context.Background(), scenario.Table).Then(OpGet(scenario.Key, opts...)).Commit(); err != nil {
			t.Fatalf("txn returned error: %v", err)
		}

		recorded := singleRecordedRequest(t, fake.RecordedRequests())
		assertEqual(t, len(recorded.Request.thenOps), 1, "success op count")
		got := recorded.Request.thenOps[0]
		assertEqual(t, string(got.RangeBytes()), scenario.ExpectedRequest.RangeEnd, "range end")
		assertEqual(t, got.limit, scenario.ExpectedRequest.Limit, "limit")
		assertEqual(t, got.keysOnly, scenario.ExpectedRequest.KeysOnly, "keysOnly")
		assertEqual(t, got.countOnly, scenario.ExpectedRequest.CountOnly, "countOnly")
		assertEqual(t, got.MinModRev(), scenario.ExpectedRequest.MinModRevision, "txn get min mod revision")
		assertEqual(t, got.MaxModRev(), scenario.ExpectedRequest.MaxModRevision, "txn get max mod revision")
		assertEqual(t, got.MinCreateRev(), scenario.ExpectedRequest.MinCreateRevision, "txn get min create revision")
		assertEqual(t, got.MaxCreateRev(), scenario.ExpectedRequest.MaxCreateRevision, "txn get max create revision")
	})

	t.Run("get unavailable error", func(t *testing.T) {
		scenario := fixture.Scenarios.GetUnavailable
		fake, stop := NewFake(FakeResponse{Err: grpcstatus.Error(codes.Unavailable, "conformance unavailable")})
		defer stop()

		client := fake.Client()
		defer client.Close()

		_, err := client.Get(context.Background(), scenario.Table, scenario.Key)
		if err == nil {
			t.Fatalf("expected get unavailable error")
		}
		if grpcstatus.Code(err) != codes.Unavailable {
			t.Fatalf("unexpected gRPC code: got %v want %v", grpcstatus.Code(err), codes.Unavailable)
		}
	})

	for name, scenario := range map[string]watchScenario{
		"watch options":             fixture.Scenarios.WatchOptions,
		"watch filters":             fixture.Scenarios.WatchFilters,
		"watch fragments":           fixture.Scenarios.WatchFragments,
		"watch progress resume":     fixture.Scenarios.WatchProgress,
		"watch resume after events": fixture.Scenarios.WatchResumeEvents,
		"watch resume start now":    fixture.Scenarios.WatchResumeNow,
		"watch compacted":           fixture.Scenarios.WatchCompacted,
		"watch create canceled":     fixture.Scenarios.WatchCreateCancels,
	} {
		t.Run(name, func(t *testing.T) {
			runWatchConformanceScenario(t, scenario)
		})
	}

	t.Run("member list", func(t *testing.T) {
		scenario := fixture.Scenarios.MemberList
		client, stop := newFakeClusterClient(t, scenario)
		defer stop()
		defer client.Close()

		resp, err := client.MemberList(context.Background())
		if err != nil {
			t.Fatalf("member list returned error: %v", err)
		}

		assertEqual(t, resp.Cluster, scenario.Cluster, "cluster name")
		assertEqual(t, len(resp.Members), len(scenario.Members), "member count")
		assertEqual(t, resp.Members[0].Name, scenario.Members[0].Name, "member name")
		assertEqual(t, resp.Members[0].ClientURLs[0], scenario.Members[0].ClientURLs[0], "member client url")
	})
}

func runWatchConformanceScenario(t *testing.T, scenario watchScenario) {
	t.Helper()
	if len(scenario.Streams) == 0 {
		t.Fatal("watch scenario has no streams")
	}
	scripts := make([]watchScript, 0, len(scenario.Streams))
	for _, st := range scenario.Streams {
		var script watchScript
		for _, r := range st.Responses {
			script.responses = append(script.responses, &armadapb.WatchResponse{
				Header:          &armadapb.ResponseHeader{Revision: r.Header.Revision},
				WatchId:         1,
				Created:         r.Created,
				Canceled:        r.Canceled,
				CompactRevision: r.CompactRevision,
				CancelReason:    r.CancelReason,
				Fragment:        r.Fragment,
				Events:          watchEventsToProto(t, r.Events),
			})
		}
		if st.Error != "" {
			code, ok := grpcCodes[st.Error]
			if !ok {
				t.Fatalf("unknown stream error code %q", st.Error)
			}
			script.err = grpcstatus.Error(code, "conformance stream error")
		}
		scripts = append(scripts, script)
	}
	client, fake := newFakeWatchClient(t, scripts...)

	o := scenario.Options
	var opts []OpOption
	if o.RangeEnd != "" {
		opts = append(opts, WithRange(o.RangeEnd))
	}
	if o.Prefix {
		opts = append(opts, WithPrefix())
	}
	if o.StartRevision != 0 {
		opts = append(opts, WithRev(o.StartRevision))
	}
	if o.PrevKV {
		opts = append(opts, WithPrevKV())
	}
	if o.ProgressNotify {
		opts = append(opts, WithProgressNotify())
	}
	if o.FilterPut {
		opts = append(opts, WithFilterPut())
	}
	if o.FilterDelete {
		opts = append(opts, WithFilterDelete())
	}

	var got []*WatchResponse
	var gotErr error
	for resp, err := range client.Watch(context.Background(), scenario.Table, scenario.Key, opts...) {
		if err != nil {
			gotErr = err
			break
		}
		got = append(got, resp)
		if scenario.ExpectedError == nil && len(got) == len(scenario.ExpectedResponses) {
			break
		}
	}

	assertEqual(t, len(got), len(scenario.ExpectedResponses), "watch response count")
	for i, want := range scenario.ExpectedResponses {
		assertEqual(t, got[i].Header.Revision, want.Revision, "watch response revision")
		assertEqual(t, got[i].IsProgressNotify(), want.ProgressNotify, "watch progress notify")
		assertEqual(t, len(got[i].Events), len(want.Events), "watch event count")
		for j, ev := range want.Events {
			assertWatchEvent(t, got[i].Events[j], ev)
		}
	}

	switch e := scenario.ExpectedError; {
	case e == nil:
		if gotErr != nil {
			t.Fatalf("unexpected watch error: %v", gotErr)
		}
	case e.Type == "compacted":
		var ce *CompactedError
		if !errors.Is(gotErr, ErrCompacted) || !errors.As(gotErr, &ce) {
			t.Fatalf("expected compacted error, got %v", gotErr)
		}
		assertEqual(t, ce.CompactRevision, e.CompactRevision, "compact revision")
	case e.Type == "canceled":
		var wce *WatchCanceledError
		if !errors.Is(gotErr, ErrWatchCanceled) || !errors.As(gotErr, &wce) {
			t.Fatalf("expected watch canceled error, got %v", gotErr)
		}
		assertEqual(t, wce.Reason, e.Reason, "cancel reason")
	default:
		t.Fatalf("unknown expected error type %q", e.Type)
	}

	reqs := fake.createRequests()
	assertEqual(t, len(reqs), len(scenario.ExpectedRequests), "watch create request count")
	for i, want := range scenario.ExpectedRequests {
		req := reqs[i]
		assertEqual(t, string(req.Table), scenario.Table, "watch table")
		assertEqual(t, string(req.Key), scenario.Key, "watch key")
		assertEqual(t, string(req.RangeEnd), want.RangeEnd, "watch range end")
		assertEqual(t, req.StartRevision, want.StartRevision, "watch start revision")
		assertEqual(t, req.PrevKv, want.PrevKV, "watch prevKV")
		assertEqual(t, req.ProgressNotify, want.ProgressNotify, "watch progress notify")
		assertEqual(t, req.Fragment, want.Fragment, "watch fragment")
		assertEqual(t, len(req.Filters), len(want.Filters), "watch filter count")
		for j, f := range want.Filters {
			assertEqual(t, req.Filters[j].String(), f, "watch filter")
		}
	}
}

var grpcCodes = map[string]codes.Code{
	"UNAVAILABLE":       codes.Unavailable,
	"PERMISSION_DENIED": codes.PermissionDenied,
	"INTERNAL":          codes.Internal,
}

func watchEventsToProto(t *testing.T, in []watchEvent) []*armadapb.Event {
	t.Helper()
	out := make([]*armadapb.Event, 0, len(in))
	for _, ev := range in {
		typ, ok := armadapb.Event_EventType_value[ev.Type]
		if !ok {
			t.Fatalf("unknown event type %q", ev.Type)
		}
		pev := &armadapb.Event{Type: armadapb.Event_EventType(typ), Kv: watchKVToProto(&ev.Kv)}
		if ev.PrevKv != nil {
			pev.PrevKv = watchKVToProto(ev.PrevKv)
		}
		out = append(out, pev)
	}
	return out
}

func watchKVToProto(kv *watchKV) *armadapb.KeyValue {
	p := &armadapb.KeyValue{Key: []byte(kv.Key), CreateRevision: kv.CreateRevision, ModRevision: kv.ModRevision}
	if kv.Value != "" {
		p.Value = []byte(kv.Value)
	}
	return p
}

func assertWatchEvent(t *testing.T, got *Event, want watchEvent) {
	t.Helper()
	assertEqual(t, got.Type.String(), want.Type, "event type")
	assertWatchKV(t, got.Kv, &want.Kv, "event kv")
	if want.PrevKv == nil {
		assertEqual(t, got.PrevKv == nil, true, "event prev kv unset")
		return
	}
	if got.PrevKv == nil {
		t.Fatal("event prev kv missing")
	}
	assertWatchKV(t, got.PrevKv, want.PrevKv, "event prev kv")
}

func assertWatchKV(t *testing.T, got *KeyValue, want *watchKV, field string) {
	t.Helper()
	assertEqual(t, string(got.Key), want.Key, field+" key")
	assertEqual(t, string(got.Value), want.Value, field+" value")
	assertEqual(t, got.CreateRevision, want.CreateRevision, field+" create revision")
	assertEqual(t, got.ModRevision, want.ModRevision, field+" mod revision")
}

type fakeClusterServer struct {
	armadapb.UnimplementedClusterServer
	response *armadapb.MemberListResponse
}

func (f *fakeClusterServer) MemberList(context.Context, *armadapb.MemberListRequest) (*armadapb.MemberListResponse, error) {
	return f.response, nil
}

func newFakeClusterClient(t *testing.T, scenario memberListScenario) (*Client, func()) {
	t.Helper()

	server := grpc.NewServer()
	cluster := &fakeClusterServer{
		response: &armadapb.MemberListResponse{
			Cluster: scenario.Cluster,
			Members: func() []*armadapb.Member {
				out := make([]*armadapb.Member, 0, len(scenario.Members))
				for _, member := range scenario.Members {
					out = append(out, &armadapb.Member{
						Id:         member.ID,
						Name:       member.Name,
						PeerURLs:   member.PeerURLs,
						ClientURLs: member.ClientURLs,
					})
				}
				return out
			}(),
		},
	}
	armadapb.RegisterClusterServer(server, cluster)

	listener := bufconn.Listen(1024)
	go server.Serve(listener)

	client, err := NewFromURL(
		"fake",
		WithDialOptions(
			grpc.WithTransportCredentials(insecure.NewCredentials()),
			grpc.WithContextDialer(func(context.Context, string) (net.Conn, error) {
				return listener.Dial()
			}),
		),
	)
	if err != nil {
		t.Fatalf("failed to create cluster client: %v", err)
	}

	return client, server.Stop
}

func loadCoreConformanceFixture(t *testing.T) coreConformanceFixture {
	t.Helper()

	_, currentFile, _, ok := runtime.Caller(0)
	if !ok {
		t.Fatal("failed to resolve test file path")
	}

	fixturePath := filepath.Join(filepath.Dir(currentFile), "..", "conformance", "fixtures", "core-sdk.json")
	data, err := os.ReadFile(fixturePath)
	if err != nil {
		t.Fatalf("failed to read conformance fixture: %v", err)
	}

	var fixture coreConformanceFixture
	if err := json.Unmarshal(data, &fixture); err != nil {
		t.Fatalf("failed to decode conformance fixture: %v", err)
	}

	return fixture
}

func fixtureKVs(in []kvPair) []*KeyValue {
	out := make([]*KeyValue, 0, len(in))
	for _, kv := range in {
		out = append(out, &KeyValue{Key: []byte(kv.Key), Value: []byte(kv.Value)})
	}
	return out
}

func iterateChunks(in []rangeResponse) []*GetResponse {
	out := make([]*GetResponse, 0, len(in))
	for _, chunk := range in {
		out = append(out, &GetResponse{
			Header: &ResponseHeader{Revision: chunk.Header.Revision},
			Kvs:    fixtureKVs(chunk.KVs),
			Count:  chunk.Count,
		})
	}
	return out
}

func singleRecordedRequest(t *testing.T, requests []RecordedRequest) RecordedRequest {
	t.Helper()
	if len(requests) != 1 {
		t.Fatalf("expected 1 recorded request, got %d", len(requests))
	}
	return requests[0]
}

func assertEqual[T comparable](t *testing.T, got, want T, field string) {
	t.Helper()
	if got != want {
		t.Fatalf("%s mismatch: got %v want %v", field, got, want)
	}
}
