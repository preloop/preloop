package cmd

import (
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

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

// protects=a device bootstrapped by an older CLI (state without
// home_artifacts) still gets the artifacts its runner created removed;
// fails_when=files created after enrollment are treated as pre-existing, or a
// file older than the enrollment is recorded; no_claim=mtime is the only
// evidence of who created a file.
func TestOrgBootstrapHomeArtifactsForAnUpgradedState(t *testing.T) {
	newOrgTestFixture(t)
	home, err := orgBootstrapConfigDir()
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(home, 0o700); err != nil {
		t.Fatal(err)
	}
	enrolled := time.Now().Add(-time.Hour)
	older := filepath.Join(home, version.LastCheckFile)
	if err := os.WriteFile(older, []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chtimes(older, enrolled.Add(-time.Hour), enrolled.Add(-time.Hour)); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(home, config.ClientIDFile), []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	got := orgBootstrapHomeArtifacts(&orgBootstrapState{EnrolledAt: &enrolled})
	want := []string{config.ClientIDFile, telemetry.CountersFile}
	if !slices.Equal(got, want) {
		t.Fatalf("artifacts = %v, want %v", got, want)
	}
	recorded := []string{}
	if got := orgBootstrapHomeArtifacts(&orgBootstrapState{HomeArtifacts: recorded, EnrolledAt: &enrolled}); got == nil || len(got) != 0 {
		t.Fatalf("a recorded empty list was recomputed: %v", got)
	}
	data, _ := json.Marshal(orgBootstrapState{HomeArtifacts: recorded})
	if !strings.Contains(string(data), `"home_artifacts":[]`) {
		t.Fatalf("an empty list is not persisted: %s", data)
	}
}

// protects=`--remove` on a device whose state an older CLI wrote (no
// home_artifacts) removes the artifacts its runner created after enrolling;
// fails_when=they stay; no_claim=none beyond protects.
func TestOrgBootstrapRemoveOnAnUpgradedStateDeletesArtifacts(t *testing.T) {
	f := newOrgTestFixture(t)
	if _, err := f.enroll(true); err != nil {
		t.Fatal(err)
	}
	state, err := readOrgBootstrapState()
	if err != nil || state.EnrolledAt == nil {
		t.Fatalf("state = %+v, %v", state, err)
	}
	state.HomeArtifacts = nil // as written by an older CLI
	if err := writeOrgBootstrapState(state); err != nil {
		t.Fatal(err)
	}
	home, _ := orgBootstrapConfigDir()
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
}

// protects=a file the runner wrote right after enrolling counts as its artifact
// even when the filesystem mtime trails time.Now() (Linux coarse clock);
// fails_when=an mtime a few milliseconds before EnrolledAt is treated as
// pre-existing, or a file just outside the skew window is claimed;
// no_claim=none beyond protects.
func TestOrgBootstrapHomeArtifactsToleratesCoarseMtime(t *testing.T) {
	newOrgTestFixture(t)
	home, err := orgBootstrapConfigDir()
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(home, 0o700); err != nil {
		t.Fatal(err)
	}
	enrolled := time.Now()
	path := filepath.Join(home, config.ClientIDFile)
	if err := os.WriteFile(path, []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	lagged := enrolled.Add(-10 * time.Millisecond)
	if err := os.Chtimes(path, lagged, lagged); err != nil {
		t.Fatal(err)
	}
	got := orgBootstrapHomeArtifacts(&orgBootstrapState{EnrolledAt: &enrolled})
	if !slices.Contains(got, config.ClientIDFile) {
		t.Fatalf("artifacts = %v, want %s", got, config.ClientIDFile)
	}
	outside := enrolled.Add(-orgBootstrapMtimeSkew - time.Millisecond)
	if err := os.Chtimes(path, outside, outside); err != nil {
		t.Fatal(err)
	}
	got = orgBootstrapHomeArtifacts(&orgBootstrapState{EnrolledAt: &enrolled})
	if slices.Contains(got, config.ClientIDFile) {
		t.Fatalf("a file older than the skew window was claimed: %v", got)
	}
}
