// Copyright Armada Contributors

package credentials

import (
	"context"
	"testing"
)

func TestBundlePerRPCCredentials(t *testing.T) {
	b := NewBundle(Config{Token: "secret"})
	rc := b.PerRPCCredentials()
	if !rc.RequireTransportSecurity() {
		t.Fatal("token credentials must require transport security")
	}

	md, err := rc.GetRequestMetadata(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	if got := md[AuthorizationMetadataKey]; got != "Bearer secret" {
		t.Fatalf("unexpected authorization metadata %q", got)
	}

	b.UpdateAuthToken("")
	md, err = rc.GetRequestMetadata(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	if len(md) != 0 {
		t.Fatalf("expected no metadata without a token, got %v", md)
	}
}
