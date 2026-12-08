// Copyright Armada Contributors

package client

import (
	"context"
	"crypto/tls"
	"errors"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	armadapb "github.com/armadakv/client/go/internal/proto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

func TestNewReturnsSecureConfigErrors(t *testing.T) {
	garbage := filepath.Join(t.TempDir(), "garbage.pem")
	if err := os.WriteFile(garbage, []byte("not a certificate"), 0o600); err != nil {
		t.Fatal(err)
	}
	missing := filepath.Join(t.TempDir(), "missing.pem")

	tests := map[string]*SecureConfig{
		"missing CA":   {Cacert: missing},
		"missing cert": {Cert: missing, Key: missing},
		"invalid CA":   {Cacert: garbage},
		"invalid cert": {Cert: garbage, Key: garbage},
	}
	for name, sc := range tests {
		t.Run(name, func(t *testing.T) {
			c, err := New(WithEndpoints("127.0.0.1:1"), WithSecureConfig(sc))
			if err == nil {
				_ = c.Close()
				t.Fatal("expected an error")
			}
			if !strings.Contains(err.Error(), "invalid secure config") {
				t.Fatalf("unexpected error: %v", err)
			}
		})
	}
}

func TestSecureConfigAndTLSConfigLastWins(t *testing.T) {
	bad := &SecureConfig{Cacert: filepath.Join(t.TempDir(), "missing.pem")}
	tc := &tls.Config{MinVersion: tls.VersionTLS13, ServerName: "armada"}

	c, err := New(WithEndpoints("127.0.0.1:1"), WithSecureConfig(bad), WithTLSConfig(tc))
	if err != nil {
		t.Fatalf("WithTLSConfig after WithSecureConfig: %v", err)
	}
	defer c.Close()
	if c.cfg.TLS == nil || c.cfg.TLS.ServerName != "armada" || c.cfg.TLS.MinVersion != tls.VersionTLS13 {
		t.Fatalf("expected the given TLS config, got %+v", c.cfg.TLS)
	}
	if c.cfg.TLS == tc {
		t.Fatal("expected the TLS config to be cloned")
	}
	if c.creds == nil {
		t.Fatal("expected transport credentials")
	}

	if _, err := New(WithEndpoints("127.0.0.1:1"), WithTLSConfig(tc), WithSecureConfig(bad)); err == nil {
		t.Fatal("expected WithSecureConfig after WithTLSConfig to win and fail")
	}
}

func TestInitialConnectionTimeoutClosedPort(t *testing.T) {
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	addr := l.Addr().String()
	_ = l.Close()

	const timeout = 500 * time.Millisecond
	start := time.Now()
	c, err := New(WithEndpoints(addr), WithInitialConnectionTimeout(timeout))
	elapsed := time.Since(start)
	if err == nil {
		_ = c.Close()
		t.Fatal("expected New to fail against a closed port")
	}
	if !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("expected context.DeadlineExceeded, got %v", err)
	}
	if !strings.Contains(err.Error(), "did not become ready within 500ms") || !strings.Contains(err.Error(), "last state: ") {
		t.Fatalf("unexpected error message: %v", err)
	}
	if elapsed < timeout {
		t.Fatalf("New returned after %s, before the %s timeout", elapsed, timeout)
	}
	if elapsed > timeout+2*time.Second {
		t.Fatalf("New took %s, well past the %s timeout", elapsed, timeout)
	}
}

func TestInitialConnectionTimeoutListeningServer(t *testing.T) {
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	srv := grpc.NewServer()
	armadapb.RegisterKVServer(srv, &fakeKVServer{})
	go srv.Serve(l)
	defer srv.Stop()

	c, err := New(WithEndpoints(l.Addr().String()), WithInitialConnectionTimeout(5*time.Second))
	if err != nil {
		t.Fatalf("New: %v", err)
	}
	defer c.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if _, err := c.Get(ctx, "t", "k"); err != nil {
		t.Fatalf("Get: %v", err)
	}
}

// The initial connection wait only applies while constructing the client: a later Cluster.Status
// call to an unreachable endpoint must end with its own context, not after InitialConnectionTimeout.
func TestStatusHonorsCallerContextAfterInitialConnection(t *testing.T) {
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	srv := grpc.NewServer()
	armadapb.RegisterKVServer(srv, &fakeKVServer{})
	go srv.Serve(l)
	defer srv.Stop()

	c, err := New(WithEndpoints(l.Addr().String()), WithInitialConnectionTimeout(30*time.Second))
	if err != nil {
		t.Fatalf("New: %v", err)
	}
	defer c.Close()

	closed, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	unreachable := closed.Addr().String()
	_ = closed.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
	defer cancel()
	start := time.Now()
	if _, err := c.Status(ctx, unreachable); err == nil {
		t.Fatal("expected Status against a closed port to fail")
	}
	if elapsed := time.Since(start); elapsed > 5*time.Second {
		t.Fatalf("Status took %s; it should end with its 200ms context", elapsed)
	}
}

func TestToErrKeepsCauseAndMessage(t *testing.T) {
	expired, cancel := context.WithDeadline(context.Background(), time.Now().Add(-time.Second))
	defer cancel()
	canceled, cancel2 := context.WithCancel(context.Background())
	cancel2()

	t.Run("deadline with gRPC message", func(t *testing.T) {
		err := toErr(expired, status.Error(codes.DeadlineExceeded, "latest connection error: tls: bad certificate"))
		if !errors.Is(err, context.DeadlineExceeded) {
			t.Fatalf("expected context.DeadlineExceeded, got %v", err)
		}
		if !strings.Contains(err.Error(), "tls: bad certificate") {
			t.Fatalf("expected the gRPC message, got %v", err)
		}
		// toErr is applied more than once on some paths; it must not wrap twice.
		if again := toErr(expired, err); again != err {
			t.Fatalf("toErr is not idempotent: %v", again)
		}
	})
	t.Run("canceled without extra message", func(t *testing.T) {
		err := toErr(canceled, status.Error(codes.Canceled, context.Canceled.Error()))
		if err != context.Canceled {
			t.Fatalf("expected bare context.Canceled, got %v", err)
		}
	})
	t.Run("deadline status with live context", func(t *testing.T) {
		in := status.Error(codes.DeadlineExceeded, "server deadline")
		if err := toErr(context.Background(), in); err != in {
			t.Fatalf("expected the status error unchanged, got %v", err)
		}
	})
}
