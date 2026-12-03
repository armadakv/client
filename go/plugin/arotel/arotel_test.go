// Copyright JAMF Software, LLC

package arotel

import (
	"context"
	"errors"
	"testing"

	client "github.com/armadakv/client/go"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

func scripted(resps []*client.WatchResponse, err error) client.WatchDo {
	return func(context.Context, string, string, ...client.OpOption) client.WatchIterator {
		return func(yield func(*client.WatchResponse, error) bool) {
			for _, r := range resps {
				if !yield(r, nil) {
					return
				}
			}
			if err != nil {
				yield(nil, err)
			}
		}
	}
}

func spanAttrs(s sdktrace.ReadOnlySpan) map[attribute.Key]attribute.Value {
	m := map[attribute.Key]attribute.Value{}
	for _, kv := range s.Attributes() {
		m[kv.Key] = kv.Value
	}
	return m
}

func TestOnWatch(t *testing.T) {
	rec := tracetest.NewSpanRecorder()
	tr := NewTracing(TracerProvider(sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(rec))))

	resps := []*client.WatchResponse{
		{Header: &client.ResponseHeader{Revision: 4}, Events: []*client.Event{{Type: client.EventTypePut}, {Type: client.EventTypePut}}},
		{Header: &client.ResponseHeader{Revision: 7}},
	}
	for _, err := range []error{errors.New("boom"), context.Canceled} {
		for range tr.OnWatch(context.Background(), "t", "pref/", nil, scripted(resps, err)) {
			if n := len(rec.Ended()); n > 0 && err == nil {
				t.Fatalf("span ended while iterating")
			}
		}
	}

	spans := rec.Ended()
	if len(spans) != 2 {
		t.Fatalf("got %d spans, want 2", len(spans))
	}
	for i, s := range spans {
		if s.Name() != "armada/watch" {
			t.Errorf("span %d name = %q", i, s.Name())
		}
		a := spanAttrs(s)
		if a["db.name"].AsString() != "t" || a["db.operation"].AsString() != "watch" {
			t.Errorf("span %d attributes = %v", i, a)
		}
		if a["armada.watch.responses"].AsInt64() != 2 || a["armada.watch.events"].AsInt64() != 2 || a["armada.watch.revision"].AsInt64() != 7 {
			t.Errorf("span %d watch attributes = %v", i, a)
		}
	}
	if spans[0].Status().Code != codes.Error || spans[0].Status().Description != "boom" {
		t.Errorf("failed watch status = %v", spans[0].Status())
	}
	if spans[1].Status().Code == codes.Error {
		t.Errorf("canceled watch recorded as an error")
	}
}
