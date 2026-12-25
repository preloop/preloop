package cmd

import (
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// protects=exchange, re-entry, report and removal against the local API;
// fails_when=the runner changes on retry, reporting fails or state remains;
// no_claim=the service manager and hardware are fixtures. The API harness
// verifies the database outcome after this process returns.
func TestOrgBootstrapLocalStack(t *testing.T) {
	url := os.Getenv("PRELOOP_TEST_ORG_URL")
	if url == "" {
		t.Skip("started by test_claude_org_stack.py")
	}
	f := newOrgTestFixture(t)
	f.url = url
	f.tokenFile = os.Getenv("PRELOOP_TEST_DEVICE_FILE")
	writeAgentConfigFixture(t, f.home)
	first, err := f.run(t)
	if err != nil {
		t.Fatal(err)
	}
	again, err := f.run(t)
	if err != nil || again.RunnerID != first.RunnerID || again.State != orgStateEnrolled {
		t.Fatalf("repeat enrollment: %v", err)
	}
	mode := os.Getenv("PRELOOP_TEST_REMOVAL")
	if mode != orgStateOffboarded && mode != orgStateOptedOut {
		t.Fatal("missing removal mode")
	}
	if err := removeOrgBootstrap(mode, false, io.Discard); err != nil {
		t.Fatal(err)
	}
	if _, err := readOrgBootstrapState(); !os.IsNotExist(err) || orgBootstrapOptedOut() != (mode == orgStateOptedOut) {
		t.Fatal("wrong state after removal")
	}
}

// protects=the shipped command installs, starts and removes the native service;
// fails_when=no live service, report or enrollment, or cleanup misses the unit;
// no_claim=the exchange and discovery endpoints use the HTTP fixture. Only run
// on a disposable hosted worker, since the service belongs to the login user.
func TestOrgBootstrapHostedService(t *testing.T) {
	binary := os.Getenv("PRELOOP_TEST_SERVICE_BINARY")
	if binary == "" {
		t.Skip("requires a fresh hosted CI runner")
	}
	if os.Getenv("GITHUB_ACTIONS") != "true" || os.Getenv("PRELOOP_TEST_RUNNER_ENV") != "github-hosted" {
		t.Fatal("native services require a disposable hosted CI runner")
	}
	// TestMain normally redirects the profile. A native service sees
	// the hosted login's home, so its client must use that same profile.
	home := os.Getenv("PRELOOP_TEST_SERVICE_HOME")
	if !filepath.IsAbs(home) {
		t.Fatal("missing hosted home")
	}
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	if runnerServiceIsInstalled() {
		t.Fatal("expected a clean runner account")
	}
	server := &fakeOrgServer{t: t, runners: map[string]string{}, tokens: map[string]string{}}
	var connected atomic.Bool
	endpoint := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/ws") {
			connected.Store(true)
			w.WriteHeader(http.StatusServiceUnavailable)
			return
		}
		if strings.HasPrefix(r.URL.Path, "/api/v1/runners/") ||
			strings.HasSuffix(r.URL.Path, "/bootstrap") || strings.HasSuffix(r.URL.Path, "/status") {
			server.serve(w, r)
			return
		}
		http.NotFound(w, r)
	}))
	t.Cleanup(endpoint.Close)
	token := filepath.Join(t.TempDir(), "device.json")
	if err := os.WriteFile(token, []byte(orgTestDeviceToken), 0600); err != nil {
		t.Fatal(err)
	}
	bootstrap := func(args ...string) error {
		cmd := exec.Command(binary, append([]string{"agents", "bootstrap", "--quiet"}, args...)...)
		output, err := cmd.CombinedOutput()
		if len(output) != 0 {
			t.Errorf("quiet command emitted %d bytes", len(output))
		}
		return err
	}
	t.Cleanup(func() {
		if orgBootstrapOwnsService() {
			if err := bootstrap("--remove"); err != nil {
				t.Error(err)
			}
		}
	})
	if err := bootstrap("--url", endpoint.URL, "--device-token-file", token); err != nil {
		t.Fatal(err)
	}
	state, err := readOrgBootstrapState()
	if err != nil || state.State != orgStateEnrolled || !orgBootstrapOwnsService() {
		t.Fatalf("expected an enrolled service: %v", err)
	}
	posts, reports, runners, _ := server.snapshot()
	if posts != 1 || reports < 1 || runners != 1 {
		t.Fatalf("exchanges=%d reports=%d runners=%d", posts, reports, runners)
	}
	running := func() bool {
		status := runnerServiceState()
		switch runtime.GOOS {
		case "windows":
			return strings.Contains(strings.ToLower(status), "(running)")
		case "darwin":
			return strings.Contains(status, "PID")
		default:
			return status == "active"
		}
	}
	deadline := time.Now().Add(20 * time.Second)
	for (!running() || !connected.Load()) && time.Now().Before(deadline) {
		time.Sleep(500 * time.Millisecond)
	}
	if !running() || !connected.Load() {
		t.Fatal("service never ran")
	}
	if err := bootstrap("--remove"); err != nil {
		t.Fatal(err)
	}
	if runnerServiceIsInstalled() || running() {
		t.Fatal("service still installed or running")
	}
}
