// Copyright Armada Contributors

package client

import (
	"context"
	"errors"
	"io"
	"testing"

	armadapb "github.com/armadakv/client/go/internal/proto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

func TestReadsRejectWithRev(t *testing.T) {
	fake, stop := NewFake()
	defer stop()
	c := fake.Client()
	defer c.Close()
	ctx := context.Background()

	tests := map[string]func() error{
		"Get": func() error {
			_, err := c.Get(ctx, "t", "k", WithRev(5))
			return err
		},
		"Iterate": func() error {
			_, err := c.Iterate(ctx, "t", "k", WithRev(5))
			return err
		},
		"Table.Get": func() error {
			_, err := c.Table("t").Get(ctx, "k", WithPrefix(), WithRev(5))
			return err
		},
		"Table.Iterate": func() error {
			_, err := c.Table("t").Iterate(ctx, "k", WithRev(5))
			return err
		},
		"Do Get": func() error {
			_, err := c.Do(ctx, "t", OpGet("k", WithRev(5)))
			return err
		},
		"Txn Then Get": func() error {
			_, err := c.Txn(ctx, "t").Then(OpPut("k", "v"), OpGet("k", WithRev(5))).Commit()
			return err
		},
		"Txn Else Get": func() error {
			_, err := c.Table("t").Txn(ctx).If(Value("k")).Else(OpGet("k", WithRev(5))).Commit()
			return err
		},
	}
	for name, call := range tests {
		t.Run(name, func(t *testing.T) {
			err := call()
			if !errors.Is(err, ErrReadRevisionUnsupported) {
				t.Fatalf("expected ErrReadRevisionUnsupported, got %v", err)
			}
		})
	}
	if n := len(fake.RecordedRequests()); n != 0 {
		t.Fatalf("expected no request to reach the server, got %d", n)
	}

	// Without WithRev the same reads go through.
	if _, err := c.Get(ctx, "t", "k"); err != nil {
		t.Fatalf("Get: %v", err)
	}
	if _, err := c.Txn(ctx, "t").Then(OpGet("k")).Commit(); err != nil {
		t.Fatalf("Txn: %v", err)
	}
}

// failingIterateKV returns an IterateRange stream that sends one chunk and
// then fails every Recv.
type failingIterateKV struct {
	armadapb.KVClient
	stream *failingIterateStream
}

func (f *failingIterateKV) IterateRange(context.Context, *armadapb.RangeRequest, ...grpc.CallOption) (armadapb.KV_IterateRangeClient, error) {
	return f.stream, nil
}

type failingIterateStream struct {
	grpc.ClientStream
	err   error
	recvs int
}

func (s *failingIterateStream) Recv() (*armadapb.RangeResponse, error) {
	s.recvs++
	if s.recvs == 1 {
		return &armadapb.RangeResponse{Kvs: []*armadapb.KeyValue{{Key: []byte("a")}}}, nil
	}
	return nil, s.err
}

func TestIterateStopsAfterStreamError(t *testing.T) {
	for name, streamErr := range map[string]error{
		"error":  status.Error(codes.Internal, "stream broke"),
		"io.EOF": io.EOF,
	} {
		t.Run(name, func(t *testing.T) {
			stream := &failingIterateStream{err: streamErr}
			k := &kv{remote: &failingIterateKV{stream: stream}}
			resp, err := k.Iterate(context.Background(), "t", "", WithFromKey())
			if err != nil {
				t.Fatalf("Iterate: %v", err)
			}

			var chunks int
			var errs []error
			// A consumer that logs errors and keeps going must not spin on a dead stream.
			for r, err := range resp {
				if err != nil {
					errs = append(errs, err)
					if len(errs) > 1 {
						t.Fatal("iterator yielded more than one error")
					}
					continue
				}
				chunks++
				if string(r.Kvs[0].Key) != "a" {
					t.Fatalf("unexpected key %q", r.Kvs[0].Key)
				}
			}

			if chunks != 1 {
				t.Fatalf("expected 1 chunk, got %d", chunks)
			}
			if stream.recvs != 2 {
				t.Fatalf("expected 2 Recv calls, got %d", stream.recvs)
			}
			if streamErr == io.EOF {
				if len(errs) != 0 {
					t.Fatalf("expected no error at EOF, got %v", errs)
				}
				return
			}
			if len(errs) != 1 || status.Code(errs[0]) != codes.Internal {
				t.Fatalf("expected the stream error once, got %v", errs)
			}
		})
	}
}
