// Copyright JAMF Software, LLC

package arprom

import (
	"context"
	"errors"
	"testing"

	client "github.com/armadakv/client/go"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/testutil"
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

func event(t client.EventType) *client.Event {
	return &client.Event{Type: t, Kv: &client.KeyValue{Key: []byte("k")}}
}

func TestOnWatch(t *testing.T) {
	reg := prometheus.NewRegistry()
	m := NewMetrics(Registry(reg))
	m.OnNewClient(nil)

	resps := []*client.WatchResponse{
		{Events: []*client.Event{event(client.EventTypePut), event(client.EventTypePut)}},
		{Events: []*client.Event{event(client.EventTypeDelete)}},
	}
	for _, err := range []error{errors.New("boom"), context.Canceled} {
		for _, err := range m.OnWatch(context.Background(), "t", "k", nil, scripted(resps, err)) {
			if err == nil {
				if got := testutil.ToFloat64(m.watchActive.WithLabelValues("t")); got != 1 {
					t.Fatalf("watch_active = %v while iterating, want 1", got)
				}
			}
		}
	}

	checks := []struct {
		name string
		c    prometheus.Collector
		want float64
	}{
		{"active", m.watchActive.WithLabelValues("t"), 0},
		{"put events", m.watchEvents.WithLabelValues("t", "put"), 4},
		{"delete events", m.watchEvents.WithLabelValues("t", "delete"), 2},
		{"errors", m.watchErrors.WithLabelValues("t"), 1},
	}
	for _, c := range checks {
		if got := testutil.ToFloat64(c.c); got != c.want {
			t.Errorf("%s = %v, want %v", c.name, got, c.want)
		}
	}
}

func TestOnWatchStopsWithCaller(t *testing.T) {
	m := NewMetrics(Registry(prometheus.NewRegistry()))
	m.OnNewClient(nil)
	resps := []*client.WatchResponse{
		{Events: []*client.Event{event(client.EventTypePut)}},
		{Events: []*client.Event{event(client.EventTypePut)}},
	}
	for range m.OnWatch(context.Background(), "t", "k", nil, scripted(resps, nil)) {
		break
	}
	if got := testutil.ToFloat64(m.watchEvents.WithLabelValues("t", "put")); got != 1 {
		t.Fatalf("put events = %v, want 1", got)
	}
	if got := testutil.ToFloat64(m.watchActive.WithLabelValues("t")); got != 0 {
		t.Fatalf("watch_active = %v after break, want 0", got)
	}
}

func TestOnClientClosedUnregisters(t *testing.T) {
	reg := prometheus.NewRegistry()
	m := NewMetrics(Registry(reg))
	m.OnNewClient(nil)
	m.watchActive.WithLabelValues("t").Inc()
	m.OnClientClosed(nil)

	families, err := reg.Gather()
	if err != nil {
		t.Fatalf("gather: %v", err)
	}
	if len(families) != 0 {
		t.Fatalf("got %d metric families after close, want 0", len(families))
	}
	// A new client can register the metrics again.
	m.OnNewClient(nil)
}
