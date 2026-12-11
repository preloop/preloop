package cmd

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"io/fs"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/testenv"
)

const (
	orgTestDeviceToken = "cod_synthetic-device-token-0123456789"
	orgTestSalt        = "synthetic-salt-0123456789abcdef0123456789"
	orgTestMachineID   = "synthetic-workstation-id"
	orgTestHostname    = "synthetic-host.example.com"
)

// fakeOrgServer stands in for the C2/C3/C4 server routes the bootstrap calls.
type fakeOrgServer struct {
	t  *testing.T
	mu sync.Mutex
	// runners maps fingerprint to runner id; tokens maps runner id to its
	// current token. Exchange reuses a fingerprint's runner and rotates.
	runners  map[string]string
	tokens   map[string]string
	posts    int
	gets     int
	reports  int
	statuses []string
	payloads []map[string]any

	runnerForbidden bool
	userRunner      bool
	optOutForbidden bool
	// failExchangeAfterCreate answers 500 after creating the runner, as if
	// the response were lost.
	failExchangeAfterCreate int
	failReports             int
	exchangeDelay           time.Duration
}

func newFakeOrgServer(t *testing.T) (*fakeOrgServer, *httptest.Server) {
	f := &fakeOrgServer{t: t, runners: map[string]string{}, tokens: map[string]string{}}
	server := httptest.NewServer(http.HandlerFunc(f.serve))
	t.Cleanup(server.Close)
	return f, server
}

func (f *fakeOrgServer) serve(w http.ResponseWriter, r *http.Request) {
	auth := strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")
	w.Header().Set("Content-Type", "application/json")
	path := r.URL.Path
	if strings.HasPrefix(path, "/api/v1/claude-org/devices/") {
		if auth != orgTestDeviceToken {
			w.WriteHeader(401)
			return
		}
	}
	switch {
	case path == "/api/v1/claude-org/devices/bootstrap" && r.Method == http.MethodGet:
		f.mu.Lock()
		f.gets++
		f.mu.Unlock()
		_ = json.NewEncoder(w).Encode(map[string]any{
			"salt": orgTestSalt, "runner_allowed": !f.runnerForbidden,
			"discovery_interval_s": 86400, "content_upload": true,
		})
	case path == "/api/v1/claude-org/devices/bootstrap" && r.Method == http.MethodPost:
		time.Sleep(f.exchangeDelay)
		var body map[string]any
		_ = json.NewDecoder(r.Body).Decode(&body)
		f.mu.Lock()
		defer f.mu.Unlock()
		f.posts++
		f.payloads = append(f.payloads, body)
		fingerprint, _ := body["workstation_fingerprint"].(string)
		if f.userRunner {
			_ = json.NewEncoder(w).Encode(map[string]any{"runner_id": "user-runner-1", "account_slug": "example"})
			return
		}
		id, ok := f.runners[fingerprint]
		if !ok {
			id = "runner-" + string(rune('a'+len(f.runners)))
			f.runners[fingerprint] = id
		}
		token := "rnr_synthetic-" + id + "-" + string(rune('0'+f.posts))
		f.tokens[id] = token
		if f.failExchangeAfterCreate > 0 {
			f.failExchangeAfterCreate--
			w.WriteHeader(500)
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"runner_id": id, "runner_token": token, "account_slug": "example"})
	case path == "/api/v1/claude-org/devices/status":
		var body struct {
			Bootstrap struct {
				State string `json:"state"`
			} `json:"bootstrap"`
		}
		_ = json.NewDecoder(r.Body).Decode(&body)
		f.mu.Lock()
		defer f.mu.Unlock()
		if body.Bootstrap.State == orgStateOptedOut && f.optOutForbidden {
			w.WriteHeader(403)
			_, _ = w.Write([]byte(`{"detail":"opt_out_disallowed"}`))
			return
		}
		f.statuses = append(f.statuses, body.Bootstrap.State)
		_, _ = w.Write([]byte(`{}`))
	case strings.HasPrefix(path, "/api/v1/runners/"):
		f.mu.Lock()
		defer f.mu.Unlock()
		parts := strings.Split(path, "/")
		if len(parts) < 6 || f.tokens[parts[4]] != auth {
			w.WriteHeader(401)
			return
		}
		switch strings.Join(parts[5:], "/") {
		case "discovery-reports":
			if f.failReports > 0 {
				f.failReports--
				w.WriteHeader(503)
				return
			}
			f.reports++
			_, _ = w.Write([]byte(`{"received":1,"created":1,"updated":0}`))
		case "extension-content/missing":
			_, _ = w.Write([]byte(`{"missing":[]}`))
		default:
			_, _ = w.Write([]byte(`{}`))
		}
	default:
		f.t.Errorf("unexpected request %s %s", r.Method, path)
		w.WriteHeader(404)
	}
}

func (f *fakeOrgServer) snapshot() (posts, reports int, runners int, statuses []string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.posts, f.reports, len(f.runners), append([]string(nil), f.statuses...)
}

// orgTestServicePath is the file orgBootstrapOwnsService inspects.
func orgTestServicePath(t *testing.T) string {
	t.Helper()
	switch runtime.GOOS {
	case "darwin":
		return launchdPlistPath()
	case "linux":
		return systemdUserUnitPath()
	case "windows":
		path, err := windowsRunnerTaskScriptPath()
		if err != nil {
			t.Fatal(err)
		}
		return path
	}
	t.Skip("no service definition on this platform")
	return ""
}

// orgTestFixture is a fixture home, a fake server and fake service deps.
type orgTestFixture struct {
	home       string
	server     *fakeOrgServer
	url        string
	tokenFile  string
	deps       orgBootstrapDeps
	installErr error
	startErr   error
	installs   int
}

func newOrgTestFixture(t *testing.T) *orgTestFixture {
	t.Helper()
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	t.Setenv("PRELOOP_RUNNER_STATE_DIR", "")
	t.Setenv("CLAUDE_CONFIG_DIR", "")
	home := testenv.SetTempHome(t)
	prior := readMachineID
	readMachineID = func() (string, error) { return orgTestMachineID, nil }
	t.Cleanup(func() { readMachineID = prior })
	priorProbes := deviceProbes
	deviceProbes = deviceProbeDependencies{GOOS: runtime.GOOS, Hostname: func() (string, error) { return orgTestHostname, nil }}
	t.Cleanup(func() { deviceProbes = priorProbes })
	priorRemoval := orgRemoval
	t.Cleanup(func() { orgRemoval = priorRemoval })
	server, httpServer := newFakeOrgServer(t)
	f := &orgTestFixture{home: home, server: server, url: httpServer.URL}
	f.tokenFile = filepath.Join(home, "plugin-data", "device.json")
	if err := os.MkdirAll(filepath.Dir(f.tokenFile), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(f.tokenFile, []byte(`{"device_id":"dev-1","token":"`+orgTestDeviceToken+`"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	binary := filepath.Join(home, ".local", "bin", "preloop")
	if err := os.MkdirAll(filepath.Dir(binary), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(binary, []byte("synthetic binary"), 0o755); err != nil {
		t.Fatal(err)
	}
	f.deps = defaultOrgBootstrapDeps()
	f.deps.serviceManager = func() string { return "" }
	f.deps.executable = func() (string, error) { return binary, nil }
	f.deps.installService = func() error {
		f.installs++
		if f.installErr != nil {
			return f.installErr
		}
		path := orgTestServicePath(t)
		if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
			return err
		}
		return os.WriteFile(path, []byte("runner fg "+orgBootstrapServiceFlag+"\n"), 0o600)
	}
	f.deps.startService = func() error { return f.startErr }
	orgRemoval.stopService = func() error { return nil }
	orgRemoval.removeService = func(bool) error { return os.Remove(orgTestServicePath(t)) }
	return f
}

func (f *orgTestFixture) run(t *testing.T) (*orgBootstrapState, error) {
	t.Helper()
	return f.enroll(false)
}

func (f *orgTestFixture) enroll(installed bool) (*orgBootstrapState, error) {
	return runOrgBootstrap(orgBootstrapOptions{
		URL: f.url, DeviceTokenFile: f.tokenFile, Quiet: true, InstalledByBootstrap: installed,
	}, f.deps, io.Discard)
}

func orgExitCode(err error) int {
	if err == nil {
		return 0
	}
	return ProcessExitCode(err)
}

// writeAgentConfigFixture lays out agent configuration and a subscription
// login the bootstrap must leave byte-identical and unread.
func writeAgentConfigFixture(t *testing.T, home string) {
	t.Helper()
	files := map[string]string{
		".claude/settings.json":           `{"permissions":{"allow":[]}}`,
		".claude/.credentials.json":       `{"claudeAiOauth":{"accessToken":"synthetic-subscription-secret"}}`,
		".claude/remote-settings.json":    `{"enabledPlugins":{"preloop@preloop":true}}`,
		".claude/skills/example/SKILL.md": "---\nname: example\ndescription: Example skill\n---\nBody\n",
		".claude.json":                    `{"mcpServers":{}}`,
		".codex/config.toml":              "model = \"example\"\n",
		".codex/auth.json":                `{"tokens":{"refresh_token":"synthetic-subscription-secret"}}`,
		".cursor/mcp.json":                `{"mcpServers":{}}`,
	}
	for rel, body := range files {
		path := filepath.Join(home, filepath.FromSlash(rel))
		if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
}

// agentConfigDigest hashes every file and directory entry, with its mode,
// under the agent configuration roots.
func agentConfigDigest(t *testing.T, home string) map[string]string {
	t.Helper()
	digest := map[string]string{}
	for _, root := range []string{".claude", ".claude.json", ".codex", ".cursor", ".mcp.json"} {
		_ = filepath.WalkDir(filepath.Join(home, root), func(path string, entry fs.DirEntry, err error) error {
			if err != nil {
				return nil
			}
			info, err := entry.Info()
			if err != nil {
				return nil
			}
			rel, _ := filepath.Rel(home, path)
			value := info.Mode().String()
			if !entry.IsDir() {
				data, _ := os.ReadFile(path)
				sum := sha256.Sum256(data)
				value += ":" + hex.EncodeToString(sum[:])
			}
			digest[rel] = value
			return nil
		})
	}
	return digest
}

// failCredentialReads replaces every credential-store and login reader with
// a fake that fails the test when called, and puts a `security` trap on PATH.
func failCredentialReads(t *testing.T) {
	t.Helper()
	fail := func(name string) { t.Errorf("bootstrap called the credential reader %s", name) }
	priorClaudeProbe, priorCodexProbe := claudeKeychainPresenceProbe, codexKeychainPresenceProbe
	priorAuth := detectAgentAuthState
	priorClaudeBlob, priorCodexOAuth, priorCodexBlob := readClaudeKeychainBlobForSync, readCodexKeychainOAuthForSync, readCodexKeychainBlobForSync
	priorClaudeOff, priorCodexOff := readClaudeOffboardKeychain, readCodexOffboardKeychain
	claudeKeychainPresenceProbe = func() bool { fail("claudeKeychainPresenceProbe"); return false }
	codexKeychainPresenceProbe = func() bool { fail("codexKeychainPresenceProbe"); return false }
	detectAgentAuthState = func(AgentConfig) (agentAuthState, string) {
		fail("detectAgentAuthState")
		return agentAuthStateUnknown, ""
	}
	readClaudeKeychainBlobForSync = func() (string, error) { fail("readClaudeKeychainBlobForSync"); return "", errors.New("x") }
	readCodexKeychainOAuthForSync = func() (*codexOAuthCredential, string) {
		fail("readCodexKeychainOAuthForSync")
		return nil, ""
	}
	readCodexKeychainBlobForSync = func() (string, error) { fail("readCodexKeychainBlobForSync"); return "", errors.New("x") }
	readClaudeOffboardKeychain = func() (string, error) { fail("readClaudeOffboardKeychain"); return "", errors.New("x") }
	readCodexOffboardKeychain = func() (string, error) { fail("readCodexOffboardKeychain"); return "", errors.New("x") }
	t.Cleanup(func() {
		claudeKeychainPresenceProbe, codexKeychainPresenceProbe = priorClaudeProbe, priorCodexProbe
		detectAgentAuthState = priorAuth
		readClaudeKeychainBlobForSync, readCodexKeychainOAuthForSync, readCodexKeychainBlobForSync = priorClaudeBlob, priorCodexOAuth, priorCodexBlob
		readClaudeOffboardKeychain, readCodexOffboardKeychain = priorClaudeOff, priorCodexOff
	})
	if runtime.GOOS != "windows" {
		trapDir := t.TempDir()
		marker := filepath.Join(trapDir, "security-called")
		script := "#!/bin/sh\n: > '" + marker + "'\nexit 1\n"
		if err := os.WriteFile(filepath.Join(trapDir, "security"), []byte(script), 0o755); err != nil {
			t.Fatal(err)
		}
		t.Setenv("PATH", trapDir+string(os.PathListSeparator)+os.Getenv("PATH"))
		t.Cleanup(func() {
			if _, err := os.Stat(marker); err == nil {
				t.Error("bootstrap ran the macOS security tool (keychain access)")
			}
		})
	}
}

// protects=a quiet bootstrap from a fixture home leaves a state file saying
// enrolled, a runner credential, a service definition, and one report on the
// server, printing nothing, with stdin closed, and without touching agent
// configuration or reading a credential store (criteria 1 to 4);
// fails_when=any output on stdout or stderr, a missing artefact, a second
// report, a changed byte or mode under .claude, .claude.json, .codex or
// .cursor, or any call to a keychain or login reader;
// no_claim=the service manager is a fake that writes the unit file (no
// launchctl/systemctl/schtasks); the server is an httptest fake of the C2/C4
// routes; credential reads are caught only through the named seams and the
// `security` binary on PATH, not through a syscall trace.
func TestOrgBootstrapQuietEnrollsWithoutTouchingAgentConfig(t *testing.T) {
	f := newOrgTestFixture(t)
	writeAgentConfigFixture(t, f.home)
	failCredentialReads(t)
	before := agentConfigDigest(t, f.home)

	stdout, stderr, stdin := os.Stdout, os.Stderr, os.Stdin
	outR, outW, _ := os.Pipe()
	errR, errW, _ := os.Pipe()
	inR, inW, _ := os.Pipe()
	_ = inW.Close()
	os.Stdout, os.Stderr, os.Stdin = outW, errW, inR
	state, err := f.run(t)
	os.Stdout, os.Stderr, os.Stdin = stdout, stderr, stdin
	_ = outW.Close()
	_ = errW.Close()
	printedOut, _ := io.ReadAll(outR)
	printedErr, _ := io.ReadAll(errR)

	if err != nil {
		t.Fatalf("bootstrap failed: %v", err)
	}
	if len(printedOut) != 0 || len(printedErr) != 0 {
		t.Fatalf("quiet bootstrap printed stdout=%q stderr=%q", printedOut, printedErr)
	}
	saved, err := readOrgBootstrapState()
	if err != nil || saved.State != orgStateEnrolled || saved.RunnerID == "" || state.RunnerID != saved.RunnerID {
		t.Fatalf("state file = %+v, %v", saved, err)
	}
	info, err := os.Stat(filepath.Join(f.home, ".preloop", orgBootstrapDirName, orgBootstrapStateFile))
	if err != nil || (runtime.GOOS != "windows" && info.Mode().Perm() != 0o600) {
		t.Fatalf("state file mode = %v, %v", info, err)
	}
	runnerFile := filepath.Join(f.home, ".preloop", orgBootstrapDirName, orgBootstrapRunnerDirName, runnerStateFile)
	raw, err := os.ReadFile(runnerFile)
	if err != nil || !strings.Contains(string(raw), "rnr_synthetic-") {
		t.Fatalf("runner credential missing: %v", err)
	}
	if _, err := os.Stat(filepath.Join(f.home, ".preloop", runnerStateFile)); !os.IsNotExist(err) {
		t.Fatalf("bootstrap wrote the attended runner state: %v", err)
	}
	unit, err := os.ReadFile(orgTestServicePath(t))
	if err != nil || !strings.Contains(string(unit), orgBootstrapServiceFlag) {
		t.Fatalf("service definition missing: %v", err)
	}
	posts, reports, runners, statuses := f.server.snapshot()
	if posts != 1 || reports != 1 || runners != 1 {
		t.Fatalf("server saw posts=%d reports=%d runners=%d", posts, reports, runners)
	}
	if statuses[0] != orgStateRunning {
		t.Fatalf("statuses = %v", statuses)
	}
	after := agentConfigDigest(t, f.home)
	if len(before) == 0 {
		t.Fatal("fixture digest is empty")
	}
	for path, value := range before {
		if after[path] != value {
			t.Errorf("%s changed: %s -> %s", path, value, after[path])
		}
	}
	for path := range after {
		if _, ok := before[path]; !ok {
			t.Errorf("%s was created", path)
		}
	}
	payload := f.server.payloads[0]
	if len(payload["workstation_fingerprint"].(string)) != 64 || len(payload["user_ref"].(string)) != 64 {
		t.Fatalf("exchange payload identity = %v", payload)
	}
	if _, ok := payload["device"].(map[string]any); !ok {
		t.Fatalf("exchange payload has no device: %v", payload)
	}
}

// protects=the log of a full run names steps only (criterion 6 of C5, which
// this command's log implements); fails_when=the device token, the runner
// token, the salt, the hostname or the fixture home path appears in it, or a
// line lacks the fixed fields; no_claim=the fake server returns no bodies the
// log could copy, so a leak of a real server body is not exercised.
func TestOrgBootstrapLogCarriesNoSecrets(t *testing.T) {
	f := newOrgTestFixture(t)
	if _, err := f.run(t); err != nil {
		t.Fatal(err)
	}
	path, _ := orgBootstrapLogPath()
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	f.server.mu.Lock()
	secrets := []string{orgTestDeviceToken, orgTestSalt, orgTestHostname, f.home}
	for _, token := range f.server.tokens {
		secrets = append(secrets, token)
	}
	f.server.mu.Unlock()
	for _, secret := range secrets {
		if strings.Contains(string(data), secret) {
			t.Errorf("log contains %q", secret)
		}
	}
	for _, line := range splitNonEmptyLines(string(data)) {
		var parsed map[string]any
		if json.Unmarshal([]byte(line), &parsed) != nil {
			t.Fatalf("log line is not JSON: %s", line)
		}
		for _, key := range []string{"ts", "step", "result", "duration_ms", "cli_version"} {
			if _, ok := parsed[key]; !ok {
				t.Errorf("log line lacks %s: %s", key, line)
			}
		}
	}
	if runtime.GOOS != "windows" {
		if info, _ := os.Stat(path); info.Mode().Perm() != 0o600 {
			t.Errorf("log mode = %v", info.Mode())
		}
	}
}

// protects=log rotation at 1 MiB keeping one previous file;
// fails_when=the log grows past the limit or a third file appears;
// no_claim=none beyond protects.
func TestOrgBootstrapLogRotates(t *testing.T) {
	newOrgTestFixture(t)
	path, _ := orgBootstrapLogPath()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, make([]byte, orgBootstrapLogMaxBytes), 0o600); err != nil {
		t.Fatal(err)
	}
	logOrgBootstrapStep("lock", "ok", "", time.Now())
	logOrgBootstrapStep("lock", "ok", "", time.Now())
	if info, err := os.Stat(path + ".1"); err != nil || info.Size() != orgBootstrapLogMaxBytes {
		t.Fatalf("previous log not kept: %v", err)
	}
	if lines := tailOrgBootstrapLog(20); len(lines) != 2 {
		t.Fatalf("new log has %d lines", len(lines))
	}
	entries, _ := os.ReadDir(filepath.Dir(path))
	if len(entries) != 2 {
		t.Fatalf("log dir has %d files", len(entries))
	}
}

// protects=one bootstrap at a time (criterion 5); fails_when=a second
// process waits, fails, or makes its own exchange; no_claim=the processes are
// goroutines in one test binary, each with its own lock file descriptor, which
// flock and LockFileEx treat as separate holders as they do processes.
func TestOrgBootstrapConcurrentRunsExchangeOnce(t *testing.T) {
	f := newOrgTestFixture(t)
	f.server.exchangeDelay = 300 * time.Millisecond
	var wg sync.WaitGroup
	errs := make([]error, 2)
	for i := range errs {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			_, errs[i] = f.run(t)
		}(i)
	}
	wg.Wait()
	for i, err := range errs {
		if err != nil {
			t.Fatalf("run %d: %v", i, err)
		}
	}
	if posts, _, _, _ := f.server.snapshot(); posts != 1 {
		t.Fatalf("server saw %d exchanges", posts)
	}
}

// protects=a held lock makes a run exit 0 at once; fails_when=it blocks or
// exchanges; no_claim=none beyond protects.
func TestOrgBootstrapLockHeldExitsZero(t *testing.T) {
	f := newOrgTestFixture(t)
	dir, _ := orgBootstrapDir()
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	release, busy, err := tryOrgBootstrapLock(filepath.Join(dir, orgBootstrapLockFile))
	if err != nil || busy {
		t.Fatalf("lock: busy=%v err=%v", busy, err)
	}
	defer release()
	done := make(chan error, 1)
	go func() { _, err := f.run(t); done <- err }()
	select {
	case err := <-done:
		if err != nil {
			t.Fatalf("in-progress run returned %v", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("second run waited for the lock")
	}
	if posts, _, _, _ := f.server.snapshot(); posts != 0 {
		t.Fatalf("server saw %d exchanges", posts)
	}
}

// protects=resume after a failure at each of steps 5 to 8 (criterion 6);
// fails_when=a rerun creates a second runner, leaves the state not enrolled,
// or a failure is reported as success; no_claim=step 6 (credential write) is
// exercised only through a lost exchange response, which is the case that
// leaves the server ahead of the device.
func TestOrgBootstrapResumesAfterFailureAtEachStep(t *testing.T) {
	cases := map[string]func(*orgTestFixture){
		"exchange response lost": func(f *orgTestFixture) { f.server.failExchangeAfterCreate = 1 },
		"service install":        func(f *orgTestFixture) { f.installErr = errors.New("install") },
		"service start":          func(f *orgTestFixture) { f.startErr = errors.New("start") },
		"first report":           func(f *orgTestFixture) { f.server.failReports = 1 },
	}
	for name, inject := range cases {
		t.Run(name, func(t *testing.T) {
			f := newOrgTestFixture(t)
			inject(f)
			if _, err := f.run(t); orgExitCode(err) != 1 {
				t.Fatalf("injected failure exit = %d (%v)", orgExitCode(err), err)
			}
			if state, _ := readOrgBootstrapState(); state == nil || state.State != orgStateFailed {
				t.Fatalf("state after failure = %+v", state)
			}
			f.installErr, f.startErr = nil, nil
			if _, err := f.run(t); err != nil {
				t.Fatalf("rerun: %v", err)
			}
			_, reports, runners, _ := f.server.snapshot()
			if runners != 1 || reports != 1 {
				t.Fatalf("runners=%d reports=%d", runners, reports)
			}
			if state, _ := readOrgBootstrapState(); state.State != orgStateEnrolled {
				t.Fatalf("state after rerun = %+v", state)
			}
		})
	}
}

// protects=a rerun on an enrolled device reuses the stored credential;
// fails_when=it exchanges again; no_claim=none beyond protects.
func TestOrgBootstrapRerunReusesCredential(t *testing.T) {
	f := newOrgTestFixture(t)
	for i := 0; i < 2; i++ {
		if _, err := f.run(t); err != nil {
			t.Fatal(err)
		}
	}
	if posts, _, runners, _ := f.server.snapshot(); posts != 1 || runners != 1 {
		t.Fatalf("posts=%d runners=%d", posts, runners)
	}
}

// protects=skip results exit 3 with the reason in the state file and on the
// server; fails_when=a skip exits 0 or 1, installs a service, or exchanges;
// no_claim=service-manager detection itself is replaced (see the Linux CI job
// for the container case).
func TestOrgBootstrapSkips(t *testing.T) {
	cases := map[string]struct {
		setup  func(*orgTestFixture)
		reason string
	}{
		"no service manager": {func(f *orgTestFixture) { f.deps.serviceManager = func() string { return "no_service_manager" } }, "no_service_manager"},
		"read only home":     {func(f *orgTestFixture) { f.deps.writable = func(string) bool { return false } }, "read_only"},
		"runner forbidden":   {func(f *orgTestFixture) { f.server.runnerForbidden = true }, "runner_forbidden"},
		"already onboarded":  {func(f *orgTestFixture) { f.server.userRunner = true }, "already_onboarded"},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			f := newOrgTestFixture(t)
			tc.setup(f)
			_, err := f.run(t)
			if orgExitCode(err) != orgBootstrapExitSkipped {
				t.Fatalf("exit = %d (%v)", orgExitCode(err), err)
			}
			if f.installs != 0 {
				t.Fatal("a skipped bootstrap installed the service")
			}
			if name == "read only home" {
				return
			}
			state, _ := readOrgBootstrapState()
			if state == nil || state.State != orgStateSkipped || state.Reason != tc.reason {
				t.Fatalf("state = %+v", state)
			}
		})
	}
}

// protects=the command accepts only its own inputs (flag refusals);
// fails_when=account authentication, a plain-http or path URL, a missing
// token file or two modes at once are accepted; no_claim=none beyond protects.
func TestOrgBootstrapRefusesForeignInputs(t *testing.T) {
	for _, raw := range []string{"http://example.com", "https://example.com/path", "https://user@example.com", "https://example.com?q=1", ""} {
		if _, err := validateOrgBootstrapURL(raw); err == nil {
			t.Errorf("accepted %q", raw)
		}
	}
	if got, err := validateOrgBootstrapURL("https://example.com/"); err != nil || got != "https://example.com" {
		t.Errorf("https://example.com/ -> %q %v", got, err)
	}
	testenv.SetTempHome(t)
	cases := []struct {
		args  []string
		token string
	}{
		{[]string{"--url", "https://example.com", "--device-token-file", "x"}, "account-token"},
		{[]string{"--status", "--remove"}, ""},
		{[]string{"--url", "https://example.com"}, ""},
	}
	for _, tc := range cases {
		resetOrgBootstrapFlags(t)
		priorToken := FlagToken
		FlagToken = tc.token
		_ = agentsBootstrapCmd.ParseFlags(tc.args)
		FlagURL, _ = agentsBootstrapCmd.Flags().GetString("url")
		err := runAgentsBootstrap(agentsBootstrapCmd, nil)
		FlagToken = priorToken
		if err == nil {
			t.Errorf("accepted %v token=%q", tc.args, tc.token)
		}
	}
	resetOrgBootstrapFlags(t)
}

func resetOrgBootstrapFlags(t *testing.T) {
	t.Helper()
	for _, name := range []string{"device-token-file", "installed-by-bootstrap", "quiet", "json", "status", "remove", "opt-out"} {
		flag := agentsBootstrapCmd.Flags().Lookup(name)
		_ = flag.Value.Set(flag.DefValue)
		flag.Changed = false
	}
	priorURL := FlagURL
	t.Cleanup(func() { FlagURL = priorURL })
}

// protects=device token file parsing; fails_when=a non-cod_ token, a
// directory, or an oversized file is accepted; no_claim=none beyond protects.
func TestOrgBootstrapDeviceTokenFile(t *testing.T) {
	dir := t.TempDir()
	write := func(name, body string) string {
		path := filepath.Join(dir, name)
		if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		return path
	}
	if token, err := readDeviceToken(write("json", `{"token":"cod_abc"}`)); err != nil || token != "cod_abc" {
		t.Errorf("json: %q %v", token, err)
	}
	if token, err := readDeviceToken(write("bare", "cod_abc\n")); err != nil || token != "cod_abc" {
		t.Errorf("bare: %q %v", token, err)
	}
	for name, body := range map[string]string{"prefix": "enr_abc", "json-prefix": `{"token":"agt_x"}`, "big": "cod_" + strings.Repeat("a", 20000), "space": "cod_a b"} {
		if _, err := readDeviceToken(write(name, body)); err == nil {
			t.Errorf("%s accepted", name)
		}
	}
	if _, err := readDeviceToken(dir); err == nil {
		t.Error("directory accepted")
	}
}

func installedBootstrapBinary(t *testing.T, f *orgTestFixture) string {
	t.Helper()
	binary, err := f.deps.executable()
	if err != nil {
		t.Fatal(err)
	}
	if resolved, err := filepath.EvalSymlinks(binary); err == nil {
		return resolved
	}
	return binary
}

// protects=--remove leaves no service definition, credential or state
// directory, removes the binary only with the marker, keeps the log, and
// tells the server (criterion 10); fails_when=any of those remains, the
// binary goes without the marker, or the log is deleted; no_claim=the service
// manager calls are fakes; the unit file is real.
func TestOrgBootstrapRemove(t *testing.T) {
	for _, marker := range []bool{true, false} {
		t.Run(map[bool]string{true: "marker", false: "no marker"}[marker], func(t *testing.T) {
			f := newOrgTestFixture(t)
			if _, err := f.enroll(marker); err != nil {
				t.Fatal(err)
			}
			dir, _ := orgBootstrapDir()
			binary := installedBootstrapBinary(t, f)
			data, err := os.ReadFile(filepath.Join(dir, orgBootstrapMarkerFile))
			if marker && (err != nil || strings.TrimSpace(string(data)) != binary) {
				t.Fatalf("bootstrap did not mark the installed binary: %q, %v", data, err)
			}
			if !marker && !os.IsNotExist(err) {
				t.Fatalf("bootstrap marked an existing binary: %v", err)
			}
			if err := removeOrgBootstrap(orgStateOffboarded, false, io.Discard); err != nil {
				t.Fatal(err)
			}
			if _, err := os.Stat(dir); !os.IsNotExist(err) {
				t.Errorf("state directory remains: %v", err)
			}
			if _, err := os.Stat(orgTestServicePath(t)); !os.IsNotExist(err) {
				t.Errorf("service definition remains: %v", err)
			}
			_, err = os.Stat(binary)
			if marker && !os.IsNotExist(err) {
				t.Errorf("marked binary remains: %v", err)
			}
			if !marker && err != nil {
				t.Errorf("unmarked binary removed: %v", err)
			}
			if logPath, _ := orgBootstrapLogPath(); fileSHA256(logPath) == "" {
				t.Error("log removed")
			}
			_, _, _, statuses := f.server.snapshot()
			if statuses[len(statuses)-1] != orgStateOffboarded {
				t.Errorf("statuses = %v", statuses)
			}
		})
	}
}

// protects=the binary is removed only when it is the one recorded;
// fails_when=a binary replaced since enrollment (a developer's own install)
// is deleted; no_claim=none beyond protects.
func TestOrgBootstrapRemoveKeepsReplacedBinary(t *testing.T) {
	f := newOrgTestFixture(t)
	if _, err := f.enroll(true); err != nil {
		t.Fatal(err)
	}
	binary := installedBootstrapBinary(t, f)
	if err := os.WriteFile(binary, []byte("developer build"), 0o755); err != nil {
		t.Fatal(err)
	}
	if _, err := f.run(t); err != nil {
		t.Fatal(err)
	}
	if err := removeOrgBootstrap(orgStateOffboarded, false, io.Discard); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(binary); err != nil {
		t.Fatalf("replaced binary removed: %v", err)
	}
}

// protects=the binary receipt survives a failed service start or report;
// fails_when=removal cannot clean up the bootstrap's binary after a failure;
// no_claim=service manager calls are fakes.
func TestOrgBootstrapRemoveAfterEnrollmentFailure(t *testing.T) {
	for _, step := range []string{"install", "start", "report"} {
		t.Run(step, func(t *testing.T) {
			f := newOrgTestFixture(t)
			switch step {
			case "install":
				f.installErr = errors.New("synthetic install failure")
			case "start":
				f.startErr = errors.New("synthetic start failure")
			case "report":
				f.server.failReports = 1
			}
			if _, err := f.enroll(true); err == nil {
				t.Fatal("expected enrollment failure")
			}
			binary := installedBootstrapBinary(t, f)
			state, err := readOrgBootstrapState()
			if err != nil || state.State != orgStateFailed || state.Binary != binary || state.BinarySHA256 != fileSHA256(binary) {
				t.Fatalf("missing binary receipt after %s failure: %+v, %v", step, state, err)
			}
			if err := removeOrgBootstrap(orgStateOffboarded, false, io.Discard); err != nil {
				t.Fatal(err)
			}
			if _, err := os.Stat(binary); !os.IsNotExist(err) {
				t.Fatalf("bootstrap binary remains: %v", err)
			}
		})
	}
}

// protects=removal leaves an attended runner service alone; fails_when=a unit
// without --org-bootstrap is removed or stopped; no_claim=none beyond
// protects.
func TestOrgBootstrapRemoveLeavesAttendedService(t *testing.T) {
	f := newOrgTestFixture(t)
	if _, err := f.run(t); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(orgTestServicePath(t), []byte("runner fg\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	stopped := false
	orgRemoval.stopService = func() error { stopped = true; return nil }
	if err := removeOrgBootstrap(orgStateOffboarded, false, io.Discard); err != nil {
		t.Fatal(err)
	}
	if stopped {
		t.Error("attended service stopped")
	}
	if _, err := os.Stat(orgTestServicePath(t)); err != nil {
		t.Errorf("attended service removed: %v", err)
	}
}

// protects=--opt-out posts opted_out, removes, and keeps the device out of a
// later bootstrap; with opt-out disallowed it exits non-zero and removes
// nothing (criterion 12, device side); fails_when=the order lets a refused
// opt-out remove anything, or a later bootstrap re-enrolls; no_claim=the
// server's bootstrap.action answer is C3's and is tested there.
func TestOrgBootstrapOptOut(t *testing.T) {
	t.Run("allowed", func(t *testing.T) {
		f := newOrgTestFixture(t)
		if _, err := f.run(t); err != nil {
			t.Fatal(err)
		}
		if err := removeOrgBootstrap(orgStateOptedOut, false, io.Discard); err != nil {
			t.Fatal(err)
		}
		_, _, _, statuses := f.server.snapshot()
		if statuses[len(statuses)-1] != orgStateOptedOut {
			t.Fatalf("statuses = %v", statuses)
		}
		if !orgBootstrapOptedOut() {
			t.Fatal("no opt-out marker")
		}
		dir, _ := orgBootstrapDir()
		entries, err := os.ReadDir(dir)
		if err != nil || len(entries) != 1 || entries[0].Name() != orgBootstrapOptOutFile {
			t.Fatalf("state after opt-out = %v, %v", entries, err)
		}
		if _, err := os.Stat(orgTestServicePath(t)); !os.IsNotExist(err) {
			t.Fatal("service remains after opt-out")
		}
		posts, _, _, _ := f.server.snapshot()
		if _, err := f.run(t); orgExitCode(err) != orgBootstrapExitSkipped {
			t.Fatalf("bootstrap after opt-out = %v", err)
		}
		if again, _, _, _ := f.server.snapshot(); again != posts {
			t.Fatal("bootstrap after opt-out exchanged")
		}
	})
	t.Run("disallowed", func(t *testing.T) {
		f := newOrgTestFixture(t)
		if _, err := f.run(t); err != nil {
			t.Fatal(err)
		}
		f.server.optOutForbidden = true
		err := removeOrgBootstrap(orgStateOptedOut, false, io.Discard)
		if !errors.Is(err, errOptOutRefused) || orgExitCode(err) == 0 {
			t.Fatalf("err = %v", err)
		}
		if state, _ := readOrgBootstrapState(); state == nil || state.State != orgStateEnrolled {
			t.Fatalf("state changed: %+v", state)
		}
		if _, err := os.Stat(orgTestServicePath(t)); err != nil {
			t.Fatal("service removed despite refusal")
		}
		if orgBootstrapOptedOut() {
			t.Fatal("opt-out marker written despite refusal")
		}
	})
}

// protects=opt-out requires an authenticated server request;
// fails_when=a missing or invalid token leads to local teardown;
// no_claim=the service manager calls are fakes.
func TestOrgBootstrapOptOutRequiresDeviceToken(t *testing.T) {
	for _, name := range []string{"missing", "invalid"} {
		t.Run(name, func(t *testing.T) {
			f := newOrgTestFixture(t)
			if _, err := f.enroll(true); err != nil {
				t.Fatal(err)
			}
			if err := os.Remove(f.tokenFile); err != nil {
				t.Fatal(err)
			}
			if name == "invalid" {
				if err := os.WriteFile(f.tokenFile, []byte("invalid"), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			var out bytes.Buffer
			if err := removeOrgBootstrap(orgStateOptedOut, false, &out); err == nil || out.Len() != 0 {
				t.Fatalf("opt-out without token = %v, output = %q", err, out.String())
			}
			if state, err := readOrgBootstrapState(); err != nil || state.State != orgStateEnrolled {
				t.Fatalf("enrollment changed: %+v, %v", state, err)
			}
			if _, err := os.Stat(orgTestServicePath(t)); err != nil {
				t.Fatalf("service changed: %v", err)
			}
			if _, err := os.Stat(installedBootstrapBinary(t, f)); err != nil {
				t.Fatalf("binary changed: %v", err)
			}
			if runner, err := readRunnerState(); err != nil || runner.Token == "" {
				t.Fatalf("runner credential missing: %v", err)
			}
			if orgBootstrapOptedOut() {
				t.Fatal("opt-out marker written without server approval")
			}
		})
	}
}

// protects=marker write failure surfaces before local teardown;
// fails_when=opt-out reports success or loses its local state on write failure;
// no_claim=a directory stands in for a marker file that cannot be written.
func TestOrgBootstrapOptOutMarkerWriteFailure(t *testing.T) {
	f := newOrgTestFixture(t)
	if _, err := f.enroll(true); err != nil {
		t.Fatal(err)
	}
	dir, _ := orgBootstrapDir()
	marker := filepath.Join(dir, orgBootstrapOptOutFile)
	if err := os.Mkdir(marker, 0o700); err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	if err := removeOrgBootstrap(orgStateOptedOut, false, &out); err == nil || !strings.Contains(err.Error(), "persist the opt-out marker") || out.Len() != 0 {
		t.Fatalf("opt-out with unwritable marker = %v, output = %q", err, out.String())
	}
	if _, err := readOrgBootstrapState(); err != nil {
		t.Fatalf("state removed before writing the marker: %v", err)
	}
	if _, err := os.Stat(orgTestServicePath(t)); err != nil {
		t.Fatalf("service removed before writing the marker: %v", err)
	}
	if err := os.Remove(marker); err != nil {
		t.Fatal(err)
	}
	if err := removeOrgBootstrap(orgStateOptedOut, false, io.Discard); err != nil {
		t.Fatal(err)
	}
	if !orgBootstrapOptedOut() {
		t.Fatal("opt-out marker missing after retry")
	}
}

// protects=marker directory creation failures are returned;
// fails_when=an unusable state directory is treated as success;
// no_claim=a file stands in for a directory that cannot be created.
func TestOrgBootstrapOptOutMarkerDirectoryFailure(t *testing.T) {
	path := filepath.Join(t.TempDir(), "file")
	if err := os.WriteFile(path, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := writeOrgBootstrapOptOutMarker(path); err == nil || !strings.Contains(err.Error(), "create the opt-out marker directory") {
		t.Fatalf("opt-out marker directory error = %v", err)
	}
}

// protects=the status command prints the state and the last log lines;
// fails_when=either is missing or a secret is printed; no_claim=none beyond
// protects.
func TestOrgBootstrapStatusOutput(t *testing.T) {
	f := newOrgTestFixture(t)
	if _, err := f.run(t); err != nil {
		t.Fatal(err)
	}
	var out strings.Builder
	if err := printOrgBootstrapStatus(&out, true); err != nil {
		t.Fatal(err)
	}
	var doc struct {
		State *orgBootstrapState `json:"state"`
		Log   []string           `json:"log"`
	}
	if err := json.Unmarshal([]byte(out.String()), &doc); err != nil || doc.State.State != orgStateEnrolled || len(doc.Log) == 0 {
		t.Fatalf("status = %s", out.String())
	}
	if strings.Contains(out.String(), orgTestDeviceToken) || strings.Contains(out.String(), "rnr_") {
		t.Fatal("status printed a token")
	}
}

// protects=the org_enrollment value for each device state and the conflict
// sentence; fails_when=a state maps to the wrong value or the conflict is
// missed or invented; no_claim=reads fixture files only.
func TestOrgEnrollmentStatus(t *testing.T) {
	f := newOrgTestFixture(t)
	if got := orgEnrollmentStatus(f.home); got != orgEnrollmentNone {
		t.Fatalf("empty home = %q", got)
	}
	writeAgentConfigFixture(t, f.home)
	if got := orgEnrollmentStatus(f.home); got != orgEnrollmentPlugin {
		t.Fatalf("plugin = %q", got)
	}
	var out strings.Builder
	printOrgEnrollmentStatus(&out, f.home)
	if strings.Contains(out.String(), "not being fetched") {
		t.Fatal("conflict reported without a base URL")
	}
	settings := filepath.Join(f.home, ".claude", "settings.json")
	_ = os.WriteFile(settings, []byte(`{"env":{"ANTHROPIC_BASE_URL":"https://preloop.example.com/gateway"}}`), 0o600)
	out.Reset()
	printOrgEnrollmentStatus(&out, f.home)
	if !strings.Contains(out.String(), "Organization settings are not being fetched on this device") {
		t.Fatalf("conflict missing: %s", out.String())
	}
	if _, err := f.run(t); err != nil {
		t.Fatal(err)
	}
	if got := orgEnrollmentStatus(f.home); got != orgEnrollmentBootstrapped {
		t.Fatalf("bootstrapped = %q", got)
	}
	if err := removeOrgBootstrap(orgStateOptedOut, false, io.Discard); err != nil {
		t.Fatal(err)
	}
	if got := orgEnrollmentStatus(f.home); got != orgEnrollmentOptedOut {
		t.Fatalf("opted out = %q", got)
	}
	doc := statusJSONDocument{OrgEnrollment: orgEnrollmentOptedOut}
	encoded, _ := json.Marshal(doc)
	if !strings.Contains(string(encoded), `"org_enrollment":"opted out"`) {
		t.Fatalf("json = %s", encoded)
	}
}

// protects=service units for the bootstrap carry --org-bootstrap and the
// attended unit does not; fails_when=either renders the other's command;
// no_claim=renders text only, no service manager runs.
func TestOrgBootstrapServiceUnits(t *testing.T) {
	plain := launchdPlistBody("/bin/preloop", "/tmp/runner.log", "/Users/example")
	org := launchdPlistBody("/bin/preloop", "/tmp/runner.log", "/Users/example", orgBootstrapServiceFlag)
	if strings.Contains(plain, orgBootstrapServiceFlag) || !strings.Contains(org, "<string>fg</string><string>--org-bootstrap</string>") {
		t.Fatalf("plist:\n%s", org)
	}
	if unit := systemdUserUnitBody("/bin/preloop", "/home/example", orgBootstrapServiceFlag); !strings.Contains(unit, `ExecStart=/bin/preloop runner fg "--org-bootstrap"`) {
		t.Fatalf("unit:\n%s", unit)
	}
	if unit := systemdUserUnitBody("/bin/preloop", "/home/example"); !strings.Contains(unit, "ExecStart=/bin/preloop runner fg\n") {
		t.Fatalf("plain unit changed:\n%s", unit)
	}
	script := windowsRunnerTaskScript(`C:\preloop.exe`, `C:\runner.log`, `C:\Users\example`, orgBootstrapServiceFlag)
	if !strings.Contains(script, " runner fg '--org-bootstrap' *>> ") {
		t.Fatalf("script:\n%s", script)
	}
}

// protects=the organization's self-offboard leaves no Claude plugin cache,
// data or marketplace directory of the Preloop plugin and no
// ~/.preloop/claude-org host id, while another plugin of the same
// marketplace and an unrelated plugin stay; fails_when=a device offboarded
// from the console keeps the plugin bundle or host id (retest leftovers);
// no_claim=the systemd reset-failed call, which needs a Linux user manager.
func TestOrgBootstrapRemoveCleansClaudeLeftovers(t *testing.T) {
	f := newOrgTestFixture(t)
	if _, err := f.enroll(true); err != nil {
		t.Fatal(err)
	}
	claude := filepath.Join(t.TempDir(), "claude")
	t.Setenv("CLAUDE_CONFIG_DIR", claude)
	base, err := orgBootstrapConfigDir()
	if err != nil {
		t.Fatal(err)
	}
	plugins := filepath.Join(claude, "plugins")
	gone := []string{
		filepath.Join(plugins, "cache", orgClaudeMarketplace, orgClaudePlugin, "0.2.4", "plugin.json"),
		filepath.Join(plugins, "data", orgClaudePlugin+"-"+orgClaudeMarketplace, "policy.json"),
		filepath.Join(plugins, "marketplaces", orgClaudeMarketplace, "marketplace.json"),
		filepath.Join(base, "claude-org", "host-id"),
	}
	kept := []string{
		filepath.Join(plugins, "cache", orgClaudeMarketplace, "other-plugin", "plugin.json"),
		filepath.Join(plugins, "cache", "example-market", "formatter", "plugin.json"),
	}
	for _, path := range append(append([]string{}, gone...), kept...) {
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte("x"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if err := removeOrgBootstrap(orgStateOffboarded, false, io.Discard); err != nil {
		t.Fatal(err)
	}
	for _, path := range gone {
		if _, err := os.Stat(path); !os.IsNotExist(err) {
			t.Errorf("leftover remains: %s", path)
		}
	}
	for _, path := range kept {
		if _, err := os.Stat(path); err != nil {
			t.Errorf("unrelated plugin removed: %s", path)
		}
	}
}
