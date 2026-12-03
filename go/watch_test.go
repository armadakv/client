// Copyright JAMF Software, LLC

package client

import (
	"context"
	"errors"
	"net"
	"strings"
	"sync"
	"testing"
	"time"

	armadapb "github.com/armadakv/client/go/internal/proto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/test/bufconn"
	"google.golang.org/protobuf/proto"
)

// watchScript is what the fake server sends on one stream; a nil err holds the stream open.
type watchScript struct {
	responses []*armadapb.WatchResponse
	err       error
}

type fakeWatchServer struct {
	armadapb.UnimplementedWatchServer

	scripts []watchScript
	closed  chan struct{}

	mu       sync.Mutex
	requests []*armadapb.WatchCreateRequest
}

func (f *fakeWatchServer) Watch(srv armadapb.Watch_WatchServer) error {
	req, err := srv.Recv()
	if err != nil {
		return err
	}
	f.mu.Lock()
	i := len(f.requests)
	f.requests = append(f.requests, req.GetCreateRequest())
	f.mu.Unlock()

	var script watchScript
	if i < len(f.scripts) {
		script = f.scripts[i]
	}
	for _, r := range script.responses {
		if err := srv.Send(r); err != nil {
			return err
		}
	}
	if script.err != nil {
		return script.err
	}
	<-srv.Context().Done()
	f.closed <- struct{}{}
	return nil
}

func (f *fakeWatchServer) createRequests() []*armadapb.WatchCreateRequest {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]*armadapb.WatchCreateRequest(nil), f.requests...)
}

func newFakeWatchClient(t *testing.T, scripts ...watchScript) (*Client, *fakeWatchServer) {
	t.Helper()
	return newFakeWatchClientWith(t, nil, scripts...)
}

func newFakeWatchClientWith(t *testing.T, opts []Option, scripts ...watchScript) (*Client, *fakeWatchServer) {
	t.Helper()
	srv := grpc.NewServer()
	fs := &fakeWatchServer{scripts: scripts, closed: make(chan struct{}, len(scripts)+1)}
	armadapb.RegisterWatchServer(srv, fs)
	l := bufconn.Listen(1 << 20)
	go srv.Serve(l)
	t.Cleanup(srv.Stop)

	c, err := NewFromURL("fake", append([]Option{WithDialOptions(
		grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithContextDialer(func(context.Context, string) (net.Conn, error) { return l.Dial() }),
	)}, opts...)...)
	if err != nil {
		t.Fatalf("failed to create client: %v", err)
	}
	t.Cleanup(func() { _ = c.Close() })
	w := c.Watcher
	for {
		hw, ok := w.(*hookedWatcher)
		if !ok {
			break
		}
		w = hw.Watcher
	}
	w.(*watcher).backoff = func(uint) time.Duration { return time.Millisecond }
	return c, fs
}

func wEvent(typ armadapb.Event_EventType, key, value string, create, mod int64) *armadapb.Event {
	return &armadapb.Event{Type: typ, Kv: &armadapb.KeyValue{Key: []byte(key), Value: []byte(value), CreateRevision: create, ModRevision: mod}}
}

func wPut(key string, rev int64) *armadapb.Event {
	return wEvent(armadapb.Event_PUT, key, "v", rev, rev)
}

func wCreated(rev uint64) *armadapb.WatchResponse {
	return &armadapb.WatchResponse{Header: &armadapb.ResponseHeader{Revision: rev}, WatchId: 1, Created: true}
}

func wEvents(rev uint64, fragment bool, events ...*armadapb.Event) *armadapb.WatchResponse {
	return &armadapb.WatchResponse{Header: &armadapb.ResponseHeader{Revision: rev}, WatchId: 1, Fragment: fragment, Events: events}
}

func wCanceled(compact int64, reason string) *armadapb.WatchResponse {
	return &armadapb.WatchResponse{Header: &armadapb.ResponseHeader{}, WatchId: 1, Canceled: true, CompactRevision: compact, CancelReason: reason}
}

var errUnavailable = status.Error(codes.Unavailable, "server is shutting down")

// collectWatch gathers responses until n are received or an error ends the iteration.
func collectWatch(t *testing.T, it WatchIterator, n int) ([]*WatchResponse, error) {
	t.Helper()
	var out []*WatchResponse
	for resp, err := range it {
		if err != nil {
			return out, err
		}
		out = append(out, resp)
		if len(out) == n {
			break
		}
	}
	return out, nil
}

func eventRevisions(resps []*WatchResponse) []int64 {
	var revs []int64
	for _, r := range resps {
		for _, ev := range r.Events {
			revs = append(revs, ev.Kv.ModRevision)
		}
	}
	return revs
}

func startRevisions(reqs []*armadapb.WatchCreateRequest) []int64 {
	revs := make([]int64, len(reqs))
	for i, r := range reqs {
		revs[i] = r.StartRevision
	}
	return revs
}

func assertInt64s(t *testing.T, got, want []int64, field string) {
	t.Helper()
	if len(got) != len(want) {
		t.Fatalf("%s mismatch: got %v want %v", field, got, want)
	}
	for i := range got {
		if got[i] != want[i] {
			t.Fatalf("%s mismatch: got %v want %v", field, got, want)
		}
	}
}

func TestWatchRequestMapping(t *testing.T) {
	tests := []struct {
		name string
		key  string
		opts []OpOption
		want *armadapb.WatchCreateRequest
	}{
		{
			name: "key",
			key:  "a",
			want: &armadapb.WatchCreateRequest{Table: []byte("t"), Key: []byte("a"), Fragment: true},
		},
		{
			name: "prefix with options",
			key:  "pref/",
			opts: []OpOption{WithPrefix(), WithRev(5), WithPrevKV(), WithProgressNotify(), WithFilterDelete()},
			want: &armadapb.WatchCreateRequest{
				Table: []byte("t"), Key: []byte("pref/"), RangeEnd: []byte("pref0"), StartRevision: 5,
				PrevKv: true, ProgressNotify: true, Fragment: true,
				Filters: []armadapb.WatchCreateRequest_FilterType{armadapb.WatchCreateRequest_NODELETE},
			},
		},
		{
			name: "range filter put",
			key:  "a",
			opts: []OpOption{WithRange("c"), WithFilterPut()},
			want: &armadapb.WatchCreateRequest{
				Table: []byte("t"), Key: []byte("a"), RangeEnd: []byte("c"), Fragment: true,
				Filters: []armadapb.WatchCreateRequest_FilterType{armadapb.WatchCreateRequest_NOPUT},
			},
		},
		{
			name: "all keys",
			opts: []OpOption{WithFromKey()},
			want: &armadapb.WatchCreateRequest{Table: []byte("t"), Key: []byte{0}, RangeEnd: []byte{0}, Fragment: true},
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			c, fs := newFakeWatchClient(t, watchScript{responses: []*armadapb.WatchResponse{wCreated(1), wEvents(2, false, wPut("a", 2))}})
			if _, err := collectWatch(t, c.Watch(context.Background(), "t", tt.key, tt.opts...), 1); err != nil {
				t.Fatalf("watch failed: %v", err)
			}
			reqs := fs.createRequests()
			if len(reqs) != 1 || !proto.Equal(reqs[0], tt.want) {
				t.Fatalf("unexpected create requests: got %v want %v", reqs, tt.want)
			}
		})
	}
}

func TestWatchFragments(t *testing.T) {
	c, _ := newFakeWatchClient(t, watchScript{responses: []*armadapb.WatchResponse{
		wCreated(5),
		wEvents(6, true, wPut("a", 6)),
		wEvents(6, true, wPut("b", 6)),
		wEvents(7, false, wPut("c", 6), wPut("d", 7)),
		wEvents(8, false, wPut("e", 8)),
	}})
	resps, err := collectWatch(t, c.Watch(context.Background(), "t", "", WithFromKey()), 2)
	if err != nil {
		t.Fatalf("watch failed: %v", err)
	}
	assertEqual(t, len(resps), 2, "response count")
	assertInt64s(t, eventRevisions(resps[:1]), []int64{6, 6, 6, 7}, "first response revisions")
	assertEqual(t, string(resps[0].Events[2].Kv.Key), "c", "last fragment key")
	assertInt64s(t, eventRevisions(resps[1:]), []int64{8}, "second response revisions")
}

func TestWatchEventMapping(t *testing.T) {
	put := wEvent(armadapb.Event_PUT, "a", "2", 3, 9)
	put.PrevKv = &armadapb.KeyValue{Key: []byte("a"), Value: []byte("1"), CreateRevision: 3, ModRevision: 3}
	del := wEvent(armadapb.Event_DELETE, "b", "", 4, 9)
	c, _ := newFakeWatchClient(t, watchScript{responses: []*armadapb.WatchResponse{wCreated(8), wEvents(9, false, put, del)}})
	resps, err := collectWatch(t, c.Watch(context.Background(), "t", "", WithFromKey(), WithPrevKV()), 1)
	if err != nil {
		t.Fatalf("watch failed: %v", err)
	}
	r := resps[0]
	assertEqual(t, r.Header.Revision, uint64(9), "header revision")
	assertEqual(t, r.IsProgressNotify(), false, "progress notify")
	ev := r.Events[0]
	assertEqual(t, ev.Type, EventTypePut, "put type")
	assertEqual(t, ev.IsModify(), true, "put is modify")
	assertEqual(t, ev.Kv.CreateRevision, int64(3), "create revision")
	assertEqual(t, ev.Kv.ModRevision, int64(9), "mod revision")
	assertEqual(t, string(ev.PrevKv.Value), "1", "prev value")
	assertEqual(t, r.Events[1].Type, EventTypeDelete, "delete type")
	assertEqual(t, r.Events[1].PrevKv == nil, true, "delete prev kv")
}

func TestWatchProgressAndResume(t *testing.T) {
	c, fs := newFakeWatchClient(t,
		watchScript{responses: []*armadapb.WatchResponse{wCreated(10), wEvents(12, false)}, err: errUnavailable},
		watchScript{responses: []*armadapb.WatchResponse{wCreated(12), wEvents(13, false, wPut("a", 13))}},
	)
	resps, err := collectWatch(t, c.Watch(context.Background(), "t", "a", WithProgressNotify()), 2)
	if err != nil {
		t.Fatalf("watch failed: %v", err)
	}
	assertEqual(t, resps[0].IsProgressNotify(), true, "progress notify")
	assertEqual(t, resps[0].Header.Revision, uint64(12), "progress revision")
	assertInt64s(t, eventRevisions(resps), []int64{13}, "event revisions")
	assertInt64s(t, startRevisions(fs.createRequests()), []int64{0, 13}, "start revisions")
}

func TestWatchResumeAfterEvents(t *testing.T) {
	c, fs := newFakeWatchClient(t,
		watchScript{responses: []*armadapb.WatchResponse{
			wCreated(9),
			wEvents(9, false, wPut("a", 3), wPut("b", 4)),
			wEvents(9, true, wPut("a", 5)),
		}, err: errUnavailable},
		watchScript{responses: []*armadapb.WatchResponse{
			wCreated(9),
			wEvents(9, false, wPut("a", 5), wPut("b", 5)),
			wEvents(9, false, wPut("c", 6)),
		}},
	)
	resps, err := collectWatch(t, c.Watch(context.Background(), "t", "", WithFromKey(), WithRev(3)), 3)
	if err != nil {
		t.Fatalf("watch failed: %v", err)
	}
	assertInt64s(t, eventRevisions(resps), []int64{3, 4, 5, 5, 6}, "event revisions")
	assertInt64s(t, startRevisions(fs.createRequests()), []int64{3, 5}, "start revisions")
}

func TestWatchResumeStartNow(t *testing.T) {
	c, fs := newFakeWatchClient(t,
		watchScript{responses: []*armadapb.WatchResponse{wCreated(20)}, err: errUnavailable},
		watchScript{err: errUnavailable},
		watchScript{responses: []*armadapb.WatchResponse{wCreated(22), wEvents(22, false, wPut("a", 21))}},
	)
	resps, err := collectWatch(t, c.Watch(context.Background(), "t", "a"), 1)
	if err != nil {
		t.Fatalf("watch failed: %v", err)
	}
	assertInt64s(t, eventRevisions(resps), []int64{21}, "event revisions")
	assertInt64s(t, startRevisions(fs.createRequests()), []int64{0, 21, 21}, "start revisions")
}

func TestWatchCompacted(t *testing.T) {
	c, fs := newFakeWatchClient(t, watchScript{responses: []*armadapb.WatchResponse{wCreated(30), wCanceled(7, "compacted")}})
	resps, err := collectWatch(t, c.Watch(context.Background(), "t", "a", WithRev(2)), 1)
	assertEqual(t, len(resps), 0, "response count")
	if !errors.Is(err, ErrCompacted) {
		t.Fatalf("expected ErrCompacted, got %v", err)
	}
	var ce *CompactedError
	if !errors.As(err, &ce) || ce.CompactRevision != 7 {
		t.Fatalf("expected CompactedError with revision 7, got %v", err)
	}
	assertEqual(t, len(fs.createRequests()), 1, "create request count")
}

func TestWatchCreateCanceled(t *testing.T) {
	resp := wCanceled(0, "table not found")
	resp.Created = true
	c, fs := newFakeWatchClient(t, watchScript{responses: []*armadapb.WatchResponse{resp}})
	_, err := collectWatch(t, c.Watch(context.Background(), "missing", "a"), 1)
	var wce *WatchCanceledError
	if !errors.As(err, &wce) || wce.Reason != "table not found" {
		t.Fatalf("expected WatchCanceledError, got %v", err)
	}
	if !errors.Is(err, ErrWatchCanceled) || errors.Is(err, ErrCompacted) {
		t.Fatalf("unexpected error identity: %v", err)
	}
	assertEqual(t, len(fs.createRequests()), 1, "create request count")
}

func TestWatchNonTransientError(t *testing.T) {
	c, fs := newFakeWatchClient(t, watchScript{err: status.Error(codes.PermissionDenied, "denied")})
	_, err := collectWatch(t, c.Watch(context.Background(), "t", "a"), 1)
	assertEqual(t, status.Code(err), codes.PermissionDenied, "error code")
	assertEqual(t, len(fs.createRequests()), 1, "create request count")
}

func TestWatchBreakClosesStream(t *testing.T) {
	c, fs := newFakeWatchClient(t, watchScript{responses: []*armadapb.WatchResponse{wCreated(1), wEvents(2, false, wPut("a", 2))}})
	if _, err := collectWatch(t, c.Watch(context.Background(), "t", "a"), 1); err != nil {
		t.Fatalf("watch failed: %v", err)
	}
	select {
	case <-fs.closed:
	case <-time.After(5 * time.Second):
		t.Fatal("stream not closed after break")
	}
}

func TestWatchContextCancel(t *testing.T) {
	c, fs := newFakeWatchClient(t, watchScript{responses: []*armadapb.WatchResponse{wCreated(1)}})
	ctx, cancel := context.WithCancel(context.Background())
	time.AfterFunc(50*time.Millisecond, cancel)
	_, err := collectWatch(t, c.Watch(ctx, "t", "a"), 1)
	if !errors.Is(err, context.Canceled) {
		t.Fatalf("expected context.Canceled, got %v", err)
	}
	select {
	case <-fs.closed:
	case <-time.After(5 * time.Second):
		t.Fatal("stream not closed after cancel")
	}
	assertEqual(t, len(fs.createRequests()), 1, "create request count")
}

func TestTableWatch(t *testing.T) {
	c, fs := newFakeWatchClient(t, watchScript{responses: []*armadapb.WatchResponse{
		wCreated(1), wEvents(2, false, wPut("a/1", 2)),
	}})
	resps, err := collectWatch(t, c.Table("t").Watch(context.Background(), "a/", WithPrefix()), 1)
	if err != nil {
		t.Fatalf("watch failed: %v", err)
	}
	assertInt64s(t, eventRevisions(resps), []int64{2}, "event revisions")
	req := fs.createRequests()[0]
	if string(req.GetTable()) != "t" || string(req.GetKey()) != "a/" || string(req.GetRangeEnd()) != "a0" {
		t.Fatalf("unexpected create request: %v", req)
	}
}

// recordingHook records Watch calls and counts the responses its caller receives.
type recordingHook struct {
	name  string
	calls *[]string
	seen  int
}

func (h *recordingHook) OnWatch(ctx context.Context, table, key string, opts []OpOption, watch WatchDo) WatchIterator {
	*h.calls = append(*h.calls, h.name+":"+table+"/"+key)
	return func(yield func(*WatchResponse, error) bool) {
		for resp, err := range watch(ctx, table, key, opts...) {
			if err == nil {
				h.seen++
			}
			if !yield(resp, err) {
				return
			}
		}
	}
}

func TestWatchHooks(t *testing.T) {
	var calls []string
	inner := &recordingHook{name: "inner", calls: &calls}
	outer := &recordingHook{name: "outer", calls: &calls}
	c, fs := newFakeWatchClientWith(t, []Option{WithHooks(inner, outer)},
		watchScript{responses: []*armadapb.WatchResponse{wCreated(1), wEvents(2, false, wPut("k", 2))}},
		watchScript{responses: []*armadapb.WatchResponse{wCreated(2), wEvents(3, false, wPut("k", 3))}},
	)

	if _, err := collectWatch(t, c.Watch(context.Background(), "t", "k", WithRev(2)), 1); err != nil {
		t.Fatalf("watch failed: %v", err)
	}
	if _, err := collectWatch(t, c.Table("u").Watch(context.Background(), "k", WithRev(3)), 1); err != nil {
		t.Fatalf("table watch failed: %v", err)
	}

	want := []string{"outer:t/k", "inner:t/k", "outer:u/k", "inner:u/k"}
	if strings.Join(calls, ",") != strings.Join(want, ",") {
		t.Fatalf("hook calls = %v, want %v", calls, want)
	}
	if inner.seen != 2 || outer.seen != 2 {
		t.Fatalf("hooks saw %d and %d responses, want 2", inner.seen, outer.seen)
	}
	if got := len(fs.createRequests()); got != 2 {
		t.Fatalf("got %d streams, want 2", got)
	}
}
