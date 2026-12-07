package cmd

import (
	"io"
	"os"
	"path/filepath"
	"testing"

	"github.com/preloop/preloop/cli/internal/config"
	"github.com/preloop/preloop/cli/internal/telemetry"
	"github.com/preloop/preloop/cli/internal/version"
)

// protects=a removal leaves ~/.preloop as it was before the bootstrap, apart
// from the bootstrap log; fails_when=client_id, usage counters or the version
// check stamp the bootstrapped CLI wrote stay behind, or a file the developer
// had before the bootstrap is removed.
func TestOrgBootstrapRemoveDeletesTheCLIArtifactsItCreated(t *testing.T) {
	f := newOrgTestFixture(t)
	home, err := orgBootstrapConfigDir()
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(home, 0o700); err != nil {
		t.Fatal(err)
	}
	// The developer already had a version check stamp; it stays.
	kept := filepath.Join(home, version.LastCheckFile)
	if err := os.WriteFile(kept, []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := f.enroll(true); err != nil {
		t.Fatal(err)
	}
	// The resident runner (or a plugin hook) creates these afterwards.
	for _, name := range []string{config.ClientIDFile, telemetry.CountersFile} {
		if err := os.WriteFile(filepath.Join(home, name), []byte("x"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if err := removeOrgBootstrap(orgStateOffboarded, false, io.Discard); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{config.ClientIDFile, telemetry.CountersFile} {
		if _, err := os.Stat(filepath.Join(home, name)); !os.IsNotExist(err) {
			t.Errorf("%s remains after removal: %v", name, err)
		}
	}
	if _, err := os.Stat(kept); err != nil {
		t.Errorf("a file that predates the bootstrap was removed: %v", err)
	}
	if logPath, _ := orgBootstrapLogPath(); fileSHA256(logPath) == "" {
		t.Error("log removed")
	}
}
