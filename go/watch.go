// Copyright JAMF Software, LLC

package client

import (
	"context"
	"errors"
	"fmt"
	"io"
	"time"

	"github.com/armadakv/client/go/internal/proto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

var (
	// ErrCompacted is matched by a CompactedError.
	ErrCompacted = errors.New("armadaclient: required revision has been compacted")
	// ErrWatchCanceled is matched by a WatchCanceledError.
	ErrWatchCanceled = errors.New("armadaclient: watch canceled")
)

// CompactedError is returned when a watch asks for revisions that are no longer available.
type CompactedError struct {
	// CompactRevision is the first available revision.
	CompactRevision int64
	Reason          string
}

func (e *CompactedError) Error() string {
	return fmt.Sprintf("%s: first available revision %d: %s", ErrCompacted, e.CompactRevision, e.Reason)
}

func (e *CompactedError) Is(target error) bool { return target == ErrCompacted }

// WatchCanceledError is returned when the server cancels or refuses a watch.
type WatchCanceledError struct {
	Reason string
}

func (e *WatchCanceledError) Error() string {
	return fmt.Sprintf("%s: %s", ErrWatchCanceled, e.Reason)
}

func (e *WatchCanceledError) Is(target error) bool { return target == ErrWatchCanceled }

type EventType int32

const (
	EventTypePut    = EventType(armadapb.Event_PUT)
	EventTypeDelete = EventType(armadapb.Event_DELETE)
)

func (t EventType) String() string { return armadapb.Event_EventType(t).String() }

type Event struct {
	Type EventType `json:"type"`
	// Kv is the key-value pair after the event; for a DELETE it holds the key and revisions only.
	Kv *KeyValue `json:"kv,omitempty"`
	// PrevKv is the key-value pair before the event, when requested with WithPrevKV and available.
	PrevKv *KeyValue `json:"prev_kv,omitempty"`
}

// IsCreate returns true if the event creates the key.
func (e *Event) IsCreate() bool {
	return e.Type == EventTypePut && e.Kv.CreateRevision == e.Kv.ModRevision
}

// IsModify returns true if the event updates an existing key.
func (e *Event) IsModify() bool {
	return e.Type == EventTypePut && e.Kv.CreateRevision != e.Kv.ModRevision
}

// WatchResponse holds the events of one or more complete revisions, or none for a progress notification.
type WatchResponse struct {
	Header *ResponseHeader `json:"header,omitempty"`
	Events []*Event        `json:"events,omitempty"`
}

// IsProgressNotify returns true if the response is a progress notification:
// every event up to Header.Revision has been delivered.
func (wr *WatchResponse) IsProgressNotify() bool { return len(wr.Events) == 0 }

// WatchIterator yields watch responses until the loop breaks, the context is
// done, or the watch fails; an error is yielded once and ends the iteration.
type WatchIterator func(yield func(response *WatchResponse, err error) bool)

type Watcher interface {
	// Watch watches a key, or with WithRange, WithPrefix or WithFromKey a range of keys, of a table.
	// Without WithRev only changes after the watch is created are delivered; WithRev(rev) replays from rev.
	// WithPrevKV, WithFilterPut, WithFilterDelete and WithProgressNotify tune the delivered events.
	// The watch resumes transparently on a new stream after transient failures,
	// without duplicating or skipping events.
	Watch(ctx context.Context, table, key string, opts ...OpOption) WatchIterator
}

const (
	watchBackoffMin = 50 * time.Millisecond
	watchBackoffMax = 5 * time.Second
)

type watcher struct {
	remote   armadapb.WatchClient
	callOpts []grpc.CallOption
	lg       Logger
	backoff  func(attempt uint) time.Duration
}

type hookedWatcher struct {
	Watcher
	hook HookWatch
}

func (w *hookedWatcher) Watch(ctx context.Context, table, key string, opts ...OpOption) WatchIterator {
	return w.hook.OnWatch(ctx, table, key, opts, w.Watcher.Watch)
}

func newWatcher(c *Client) Watcher {
	var w Watcher = newBaseWatcher(c)
	for _, h := range getHooks[HookWatch](c.cfg.Hooks) {
		w = &hookedWatcher{Watcher: w, hook: h}
	}
	return w
}

func newBaseWatcher(c *Client) *watcher {
	return &watcher{
		remote:   armadapb.NewWatchClient(c.conn),
		callOpts: c.callOpts,
		lg:       c.lg,
		backoff:  watchBackoff,
	}
}

func watchBackoff(attempt uint) time.Duration {
	d := watchBackoffMin << min(attempt, 7)
	return jitterUp(min(d, watchBackoffMax), defaultBackoffJitterFraction)
}

func (w *watcher) Watch(ctx context.Context, table, key string, opts ...OpOption) WatchIterator {
	op := opWatch(key, opts...)
	return func(yield func(*WatchResponse, error) bool) {
		req := op.toWatchCreateRequest(table)
		var attempt uint
		for {
			progressed, done, err := w.stream(ctx, req, yield)
			if done {
				return
			}
			if ctx.Err() != nil {
				yield(nil, ctx.Err())
				return
			}
			if !isTransientWatchErr(err) {
				yield(nil, toErr(ctx, err))
				return
			}
			if progressed {
				attempt = 0
			}
			w.lg.Debugf("watch stream failed, resuming from revision %d: %v", req.StartRevision, err)
			select {
			case <-ctx.Done():
				yield(nil, ctx.Err())
				return
			case <-time.After(w.backoff(attempt)):
			}
			attempt++
		}
	}
}

// stream runs one Watch stream and advances req.StartRevision past every complete revision delivered.
func (w *watcher) stream(ctx context.Context, req *armadapb.WatchCreateRequest, yield func(*WatchResponse, error) bool) (progressed, done bool, err error) {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()

	s, err := w.remote.Watch(ctx, w.callOpts...)
	if err != nil {
		return false, false, err
	}
	err = s.Send(&armadapb.WatchRequest{RequestUnion: &armadapb.WatchRequest_CreateRequest{CreateRequest: req}})
	if err != nil && !errors.Is(err, io.EOF) {
		return false, false, err
	}

	var pending []*armadapb.Event
	for {
		resp, err := s.Recv()
		if err != nil {
			return progressed, false, err
		}
		switch {
		case resp.GetCanceled():
			yield(nil, watchCanceledErr(resp))
			return progressed, true, nil
		case resp.GetCreated():
			if req.StartRevision == 0 {
				req.StartRevision = revisionAfter(resp)
				progressed = true
			}
			continue
		case resp.GetFragment():
			pending = append(pending, resp.GetEvents()...)
			continue
		}
		events := append(pending, resp.GetEvents()...)
		pending = nil
		if len(events) == 0 {
			req.StartRevision = max(req.StartRevision, revisionAfter(resp))
		} else {
			req.StartRevision = events[len(events)-1].GetKv().GetModRevision() + 1
		}
		progressed = true
		if !yield(&WatchResponse{Header: (*ResponseHeader)(resp.GetHeader()), Events: convEvents(events)}, nil) {
			return progressed, true, nil
		}
	}
}

func revisionAfter(resp *armadapb.WatchResponse) int64 {
	return int64(resp.GetHeader().GetRevision()) + 1 //nolint:gosec
}

func isTransientWatchErr(err error) bool {
	return errors.Is(err, io.EOF) || status.Code(err) == codes.Unavailable
}

func watchCanceledErr(resp *armadapb.WatchResponse) error {
	if rev := resp.GetCompactRevision(); rev > 0 {
		return &CompactedError{CompactRevision: rev, Reason: resp.GetCancelReason()}
	}
	return &WatchCanceledError{Reason: resp.GetCancelReason()}
}

func convEvents(in []*armadapb.Event) []*Event {
	out := make([]*Event, len(in))
	for i, ev := range in {
		out[i] = &Event{Type: EventType(ev.GetType()), Kv: (*KeyValue)(ev.GetKv()), PrevKv: (*KeyValue)(ev.GetPrevKv())}
	}
	return out
}
