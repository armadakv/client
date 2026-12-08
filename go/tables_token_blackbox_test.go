// Copyright Armada Contributors

package client

import (
	"bytes"
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/testcontainers/testcontainers-go"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

// blackboxTablesToken starts Armada over TLS with "--tables.token=<token>": the Tables API accepts only
// the token, while the KV API needs none.
type blackboxTablesToken struct {
	Token string `json:"token"`
	Table string `json:"table"`
}

func runBlackboxTablesToken(ctx context.Context, t *testing.T, scenario blackboxTablesToken, image, platform string) {
	cert := newTestCertificate(t)
	_, endpoint, cleanup := startArmadaBlackboxContainer(ctx, t, image, platform, func(req *testcontainers.ContainerRequest) {
		for i, arg := range req.Cmd {
			req.Cmd[i] = strings.Replace(arg, "http://0.0.0.0:8443", "https://0.0.0.0:8443", 1)
		}
		req.Cmd = append(req.Cmd,
			"--api.cert-filename", "/etc/armada/tls/server.pem",
			"--api.key-filename", "/etc/armada/tls/server.key",
			"--tables.token="+scenario.Token,
		)
		req.Files = append(req.Files,
			testcontainers.ContainerFile{Reader: bytes.NewReader(cert.certPEM), ContainerFilePath: "/etc/armada/tls/server.pem", FileMode: 0o644},
			testcontainers.ContainerFile{Reader: bytes.NewReader(cert.keyPEM), ContainerFilePath: "/etc/armada/tls/server.key", FileMode: 0o644},
		)
	})
	defer cleanup()

	caFile := filepath.Join(t.TempDir(), "ca.pem")
	if err := os.WriteFile(caFile, cert.certPEM, 0o600); err != nil {
		t.Fatalf("write ca: %v", err)
	}
	newTLSClient := func(opts ...Option) *Client {
		opts = append([]Option{
			WithEndpoints("https://" + endpoint),
			WithSecureConfig(&SecureConfig{Cacert: caFile}),
			WithInitialConnectionTimeout(30 * time.Second),
		}, opts...)
		c, err := New(opts...)
		if err != nil {
			t.Fatalf("create client: %v", err)
		}
		t.Cleanup(func() { _ = c.Close() })
		return c
	}

	authorized := newTLSClient(WithToken(scenario.Token))
	if _, err := authorized.CreateTable(ctx, scenario.Table); err != nil {
		t.Fatalf("create table with token: %v", err)
	}
	tables, err := authorized.ListTables(ctx)
	if err != nil {
		t.Fatalf("list tables with token: %v", err)
	}
	if !containsTable(tables, scenario.Table) {
		t.Fatalf("expected table %q in list", scenario.Table)
	}

	for name, c := range map[string]*Client{
		"no token":    newTLSClient(),
		"wrong token": newTLSClient(WithToken(scenario.Token + "-wrong")),
	} {
		if _, err := c.ListTables(ctx); status.Code(err) != codes.Unauthenticated {
			t.Fatalf("%s: expected Unauthenticated listing tables, got %v", name, err)
		}
	}

	// The KV API does not check the token.
	unauthenticated := newTLSClient()
	if _, err := unauthenticated.Table(scenario.Table).Put(ctx, "key", "value"); err != nil {
		t.Fatalf("put without token: %v", err)
	}

	if _, err := New(WithEndpoints("http://"+endpoint), WithToken(scenario.Token)); !errors.Is(err, ErrTokenRequiresTLS) {
		t.Fatalf("expected ErrTokenRequiresTLS for a plaintext endpoint, got %v", err)
	}
}
