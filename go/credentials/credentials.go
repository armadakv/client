// Copyright JAMF Software, LLC

package credentials

import (
	"context"
	"crypto/tls"
	"net"
	"sync"

	grpccredentials "google.golang.org/grpc/credentials"
)

// TokenFieldNameGRPC is the metadata key once used for the auth token.
//
// Deprecated: Armada reads the token from AuthorizationMetadataKey as "Bearer <token>"; this key is not sent.
const TokenFieldNameGRPC = "token"

// AuthorizationMetadataKey is the gRPC metadata key carrying the auth token as "Bearer <token>".
const AuthorizationMetadataKey = "authorization"

// Config defines gRPC credential configuration.
type Config struct {
	TLSConfig *tls.Config
	// Token is sent as "authorization: Bearer <token>" with every RPC once set. Empty sends nothing.
	Token string
}

// Bundle defines gRPC credential interface.
type Bundle interface {
	grpccredentials.Bundle
	// UpdateAuthToken replaces the token sent by PerRPCCredentials.
	UpdateAuthToken(token string)
}

// NewBundle constructs a new gRPC credential bundle.
func NewBundle(cfg Config) Bundle {
	return &bundle{
		tc: newTransportCredential(cfg.TLSConfig),
		rc: &perRPCCredential{authToken: cfg.Token},
	}
}

// bundle implements "grpccredentials.Bundle" interface.
type bundle struct {
	tc *transportCredential
	rc *perRPCCredential
}

func (b *bundle) TransportCredentials() grpccredentials.TransportCredentials {
	return b.tc
}

func (b *bundle) PerRPCCredentials() grpccredentials.PerRPCCredentials {
	return b.rc
}

func (b *bundle) NewWithMode(mode string) (grpccredentials.Bundle, error) {
	// no-op
	return nil, nil
}

// transportCredential implements "grpccredentials.TransportCredentials" interface.
type transportCredential struct {
	gtc grpccredentials.TransportCredentials
}

func newTransportCredential(cfg *tls.Config) *transportCredential {
	return &transportCredential{
		gtc: grpccredentials.NewTLS(cfg),
	}
}

func (tc *transportCredential) ClientHandshake(ctx context.Context, authority string, rawConn net.Conn) (net.Conn, grpccredentials.AuthInfo, error) {
	return tc.gtc.ClientHandshake(ctx, authority, rawConn)
}

func (tc *transportCredential) ServerHandshake(rawConn net.Conn) (net.Conn, grpccredentials.AuthInfo, error) {
	return tc.gtc.ServerHandshake(rawConn)
}

func (tc *transportCredential) Info() grpccredentials.ProtocolInfo {
	return tc.gtc.Info()
}

func (tc *transportCredential) Clone() grpccredentials.TransportCredentials {
	return &transportCredential{
		gtc: tc.gtc.Clone(),
	}
}

func (tc *transportCredential) OverrideServerName(serverNameOverride string) error {
	//nolint:staticcheck
	return tc.gtc.OverrideServerName(serverNameOverride)
}

// perRPCCredential implements "grpccredentials.PerRPCCredentials" interface.
type perRPCCredential struct {
	authToken   string
	authTokenMu sync.RWMutex
}

// RequireTransportSecurity is true: gRPC refuses to send the token over a plaintext connection.
func (rc *perRPCCredential) RequireTransportSecurity() bool { return true }

func (rc *perRPCCredential) GetRequestMetadata(ctx context.Context, s ...string) (map[string]string, error) {
	rc.authTokenMu.RLock()
	authToken := rc.authToken
	rc.authTokenMu.RUnlock()
	if authToken == "" {
		return nil, nil
	}
	return map[string]string{AuthorizationMetadataKey: "Bearer " + authToken}, nil
}

func (b *bundle) UpdateAuthToken(token string) {
	if b.rc == nil {
		return
	}
	b.rc.UpdateAuthToken(token)
}

func (rc *perRPCCredential) UpdateAuthToken(token string) {
	rc.authTokenMu.Lock()
	rc.authToken = token
	rc.authTokenMu.Unlock()
}
