// Copyright Armada Contributors

package client

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"errors"
	"math/big"
	"net"
	"sync"
	"testing"
	"time"

	armadapb "github.com/armadakv/client/go/internal/proto"
	"google.golang.org/grpc"
	grpccredentials "google.golang.org/grpc/credentials"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
)

// testCertificate is a self-signed certificate for localhost and 127.0.0.1.
type testCertificate struct {
	certPEM []byte
	keyPEM  []byte
}

func newTestCertificate(t *testing.T) testCertificate {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatalf("generate key: %v", err)
	}
	tmpl := &x509.Certificate{
		SerialNumber:          big.NewInt(1),
		Subject:               pkix.Name{CommonName: "localhost"},
		NotBefore:             time.Now().Add(-time.Hour),
		NotAfter:              time.Now().Add(24 * time.Hour),
		KeyUsage:              x509.KeyUsageDigitalSignature | x509.KeyUsageCertSign,
		ExtKeyUsage:           []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
		BasicConstraintsValid: true,
		IsCA:                  true,
		DNSNames:              []string{"localhost"},
		IPAddresses:           []net.IP{net.ParseIP("127.0.0.1"), net.IPv6loopback},
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &key.PublicKey, key)
	if err != nil {
		t.Fatalf("create certificate: %v", err)
	}
	keyDER, err := x509.MarshalECPrivateKey(key)
	if err != nil {
		t.Fatalf("marshal key: %v", err)
	}
	return testCertificate{
		certPEM: pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}),
		keyPEM:  pem.EncodeToMemory(&pem.Block{Type: "EC PRIVATE KEY", Bytes: keyDER}),
	}
}

type metadataTablesServer struct {
	armadapb.UnimplementedTablesServer

	mu       sync.Mutex
	metadata []metadata.MD
}

func (s *metadataTablesServer) List(ctx context.Context, _ *armadapb.ListTablesRequest) (*armadapb.ListTablesResponse, error) {
	md, _ := metadata.FromIncomingContext(ctx)
	s.mu.Lock()
	s.metadata = append(s.metadata, md)
	s.mu.Unlock()
	return &armadapb.ListTablesResponse{}, nil
}

func (s *metadataTablesServer) last() metadata.MD {
	s.mu.Lock()
	defer s.mu.Unlock()
	if len(s.metadata) == 0 {
		return nil
	}
	return s.metadata[len(s.metadata)-1]
}

// startTLSTablesServer starts a TLS gRPC server with a Tables service recording request metadata.
func startTLSTablesServer(t *testing.T) (string, *metadataTablesServer) {
	t.Helper()
	cert := newTestCertificate(t)
	pair, err := tls.X509KeyPair(cert.certPEM, cert.keyPEM)
	if err != nil {
		t.Fatalf("load key pair: %v", err)
	}
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen: %v", err)
	}
	srv := grpc.NewServer(grpc.Creds(grpccredentials.NewTLS(&tls.Config{Certificates: []tls.Certificate{pair}, MinVersion: tls.VersionTLS12})))
	tables := &metadataTablesServer{}
	armadapb.RegisterTablesServer(srv, tables)
	go func() { _ = srv.Serve(l) }()
	t.Cleanup(srv.Stop)
	return l.Addr().String(), tables
}

func TestWithTokenSendsBearerMetadata(t *testing.T) {
	addr, tables := startTLSTablesServer(t)

	c, err := NewFromURL("https://"+addr, WithSecureConfig(&SecureConfig{InsecureSkipVerify: true}), WithToken("secret"))
	if err != nil {
		t.Fatalf("new client: %v", err)
	}
	defer c.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if _, err := c.ListTables(ctx); err != nil {
		t.Fatalf("list tables: %v", err)
	}
	if got := tables.last().Get("authorization"); len(got) != 1 || got[0] != "Bearer secret" {
		t.Fatalf("unexpected authorization metadata: %q", got)
	}
}

func TestWithoutTokenSendsNoAuthorization(t *testing.T) {
	addr, tables := startTLSTablesServer(t)

	c, err := NewFromURL("https://"+addr, WithSecureConfig(&SecureConfig{InsecureSkipVerify: true}))
	if err != nil {
		t.Fatalf("new client: %v", err)
	}
	defer c.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if _, err := c.ListTables(ctx); err != nil {
		t.Fatalf("list tables: %v", err)
	}
	if got := tables.last().Get("authorization"); len(got) != 0 {
		t.Fatalf("unexpected authorization metadata: %q", got)
	}
}

func TestWithTokenRequiresTLS(t *testing.T) {
	for _, endpoint := range []string{"http://127.0.0.1:8443", "127.0.0.1:8443"} {
		t.Run(endpoint, func(t *testing.T) {
			c, err := NewFromURL(endpoint, WithToken("secret"))
			if !errors.Is(err, ErrTokenRequiresTLS) {
				if c != nil {
					_ = c.Close()
				}
				t.Fatalf("expected ErrTokenRequiresTLS, got %v", err)
			}
		})
	}
}

func TestWithTokenAllowsTLSOnSchemeLessEndpoint(t *testing.T) {
	c, err := NewFromURL("127.0.0.1:8443", WithToken("secret"), WithSecureConfig(&SecureConfig{InsecureSkipVerify: true}))
	if err != nil {
		t.Fatalf("new client: %v", err)
	}
	_ = c.Close()
}

func TestWithTokenPlaintextDialOptionRefusedByGRPC(t *testing.T) {
	c, err := NewFromURL("https://127.0.0.1:8443", WithToken("secret"), WithDialOptions(grpc.WithTransportCredentials(insecure.NewCredentials())))
	if err == nil {
		_ = c.Close()
		t.Fatal("expected gRPC to refuse sending the token over a plaintext transport")
	}
	t.Log(err)
}
