package cmd

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
)

type selfUpdateFixture struct {
	updater  *orgSelfUpdater
	served   []byte
	manifest cliManifest
	dest     string
}

func newSelfUpdateFixture(t *testing.T, pinned []byte) *selfUpdateFixture {
	t.Helper()
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	f := &selfUpdateFixture{served: pinned}
	sum := sha256.Sum256(pinned)
	mux := http.NewServeMux()
	srv := httptest.NewServer(mux)
	t.Cleanup(srv.Close)
	f.manifest = cliManifest{
		Schema: cliManifestSchema, Version: "9.9.9", MinVersion: "9.9.9",
		Assets: map[string]cliManifestAsset{cliManifestPlatform(): {
			URL: srv.URL + "/asset", SHA256: hex.EncodeToString(sum[:]), Size: int64(len(pinned)),
		}},
	}
	mux.HandleFunc(cliManifestPath, func(w http.ResponseWriter, _ *http.Request) {
		_ = json.NewEncoder(w).Encode(f.manifest)
	})
	mux.HandleFunc("/asset", func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write(f.served) })
	f.dest = filepath.Join(t.TempDir(), "preloop")
	if err := os.WriteFile(f.dest, []byte("old build"), 0o755); err != nil {
		t.Fatal(err)
	}
	f.updater = &orgSelfUpdater{client: srv.Client(), baseURL: srv.URL, current: "1.0.0", dest: f.dest}
	return f
}

func (f *selfUpdateFixture) installed(t *testing.T) string {
	t.Helper()
	b, err := os.ReadFile(f.dest)
	if err != nil {
		t.Fatal(err)
	}
	return string(b)
}

// protects=the runner self-update installs an asset only when its bytes
// equal the instance manifest pin (#2867 criterion 11); fails_when=a
// tampered asset of the pinned size replaces the binary; no_claim=the
// service restart after a replacement is not exercised here.
func TestOrgSelfUpdateRefusesHashMismatch(t *testing.T) {
	f := newSelfUpdateFixture(t, []byte("new build A"))
	f.served = []byte("new build B") // same size, different bytes
	updated, err := f.updater.check(context.Background())
	if updated || !errors.Is(err, errOrgUpdateRefused) {
		t.Fatalf("updated=%v err=%v, want refused", updated, err)
	}
	if got := f.installed(t); got != "old build" {
		t.Fatalf("binary replaced with %q", got)
	}
	f.served = []byte("new build A")
	if updated, err := f.updater.check(context.Background()); !updated || err != nil {
		t.Fatalf("pinned asset: updated=%v err=%v", updated, err)
	}
	if got := f.installed(t); got != "new build A" {
		t.Fatalf("installed %q", got)
	}
}

// protects=a current or dev build is never replaced; fails_when=the runner
// downloads when it already meets min_version; no_claim=none beyond protects.
func TestOrgSelfUpdateSkipsCurrentAndDevBuilds(t *testing.T) {
	for _, current := range []string{"9.9.9", "10.0.0", "dev"} {
		f := newSelfUpdateFixture(t, []byte("new"))
		f.updater.current = current
		if updated, err := f.updater.check(context.Background()); updated || err != nil {
			t.Fatalf("%s: updated=%v err=%v", current, updated, err)
		}
		if f.installed(t) != "old build" {
			t.Fatalf("%s: binary replaced", current)
		}
	}
}

// protects=an asset whose manifest names a platform signature that fails
// verification is refused even though its hash matches (#2867 criterion
// 12); fails_when=the hash alone installs it; no_claim=the real codesign or
// Authenticode tool is not run here (the bootstrap starter tests run it).
func TestOrgSelfUpdateRefusesFailedSignature(t *testing.T) {
	f := newSelfUpdateFixture(t, []byte("new build A"))
	asset := f.manifest.Assets[cliManifestPlatform()]
	asset.Signature = &cliManifestSignature{Kind: "apple-notarized", Identity: "EXAMPLE1234"}
	f.manifest.Assets[cliManifestPlatform()] = asset
	var verified string
	f.updater.verifySignature = func(path string, _ cliManifestSignature) error {
		b, _ := os.ReadFile(path)
		verified = string(b)
		return errors.New("not signed")
	}
	updated, err := f.updater.check(context.Background())
	if updated || !errors.Is(err, errOrgUpdateRefused) {
		t.Fatalf("updated=%v err=%v, want refused", updated, err)
	}
	if verified != "new build A" || f.installed(t) != "old build" {
		t.Fatalf("verified %q, installed %q", verified, f.installed(t))
	}
}

// protects=on macOS the real codesign check refuses an unsigned file for an
// apple-notarized pin; fails_when=verifyPlatformSignature accepts it;
// no_claim=skipped where codesign is absent; a valid signature is not tested.
func TestVerifyPlatformSignatureRefusesUnsignedOnMac(t *testing.T) {
	if _, err := os.Stat("/usr/bin/codesign"); err != nil {
		t.Skip("codesign is macOS only")
	}
	path := filepath.Join(t.TempDir(), "preloop")
	if err := os.WriteFile(path, []byte("#!/bin/sh\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := verifyPlatformSignature(path, cliManifestSignature{Kind: "apple-notarized", Identity: "EXAMPLE1234"}); err == nil {
		t.Fatal("unsigned file accepted")
	}
}
