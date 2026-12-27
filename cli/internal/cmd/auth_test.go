package cmd

import (
	"bytes"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"testing/fstest"

	"github.com/spf13/cobra"
	"github.com/zalando/go-keyring"

	"github.com/preloop/preloop/cli/internal/config"

	"github.com/preloop/preloop/cli/internal/testenv"
)

func TestResolveConfiguredAPIURLUsesEnvVariable(t *testing.T) {
	tempHome := t.TempDir()
	testenv.SetHome(t, tempHome)
	t.Setenv("PRELOOP_URL", "http://example.test/api/")

	originalFlagURL := FlagURL
	originalFlagToken := FlagToken
	FlagURL = ""
	FlagToken = ""
	t.Cleanup(func() {
		FlagURL = originalFlagURL
		FlagToken = originalFlagToken
	})

	baseURL, err := resolveConfiguredAPIURL()
	if err != nil {
		t.Fatalf("resolveConfiguredAPIURL returned error: %v", err)
	}
	if baseURL != "http://example.test/api" {
		t.Fatalf("expected PRELOOP_URL to be used, got %q", baseURL)
	}
}

func TestShouldUseHeadlessOAuthDetectsSSH(t *testing.T) {
	restore := snapshotLoginFlags()
	defer restore()

	t.Setenv("SSH_CONNECTION", "client host 123 22")

	if !shouldUseHeadlessOAuth() {
		t.Fatal("expected SSH sessions to use headless OAuth")
	}
}

func TestShouldUseHeadlessOAuthHonorsLoopbackFlag(t *testing.T) {
	restore := snapshotLoginFlags()
	defer restore()

	t.Setenv("SSH_CONNECTION", "client host 123 22")
	loginLoopback = true

	if shouldUseHeadlessOAuth() {
		t.Fatal("expected --loopback to override SSH headless detection")
	}
}

func TestRootIncludesLoginAlias(t *testing.T) {
	for _, command := range rootCmd.Commands() {
		if command.Name() == "login" {
			return
		}
	}

	t.Fatal("expected root command to include a login alias")
}

func TestRootIncludesSignupCommand(t *testing.T) {
	for _, command := range rootCmd.Commands() {
		if command.Name() == "signup" {
			return
		}
	}

	t.Fatal("expected root command to include a signup command")
}

func TestAuthIncludesSignupSubcommand(t *testing.T) {
	for _, command := range authCmd.Commands() {
		if command.Name() == "signup" {
			return
		}
	}

	t.Fatal("expected 'preloop auth' to include a signup subcommand")
}

func TestBuildAuthorizationURLAddsSignupFlagWhenSignupRequested(t *testing.T) {
	originalSignup := signupRequested
	t.Cleanup(func() { signupRequested = originalSignup })

	signupRequested = false
	loginURL := buildAuthorizationURL("https://example.test", "http://127.0.0.1:1234/cb", "abc")
	if strings.Contains(loginURL, "signup=1") {
		t.Fatalf("expected login URL not to contain signup=1, got %q", loginURL)
	}

	signupRequested = true
	signupURL := buildAuthorizationURL("https://example.test", "http://127.0.0.1:1234/cb", "abc")
	if !strings.Contains(signupURL, "signup=1") {
		t.Fatalf("expected signup URL to contain signup=1, got %q", signupURL)
	}
}

func TestBuildPostAuthRedirectURL(t *testing.T) {
	cases := map[string]string{
		"":                   "",
		"https://preloop.ai": "https://preloop.ai/console/agents?cli=connected",
		// Trailing slashes should be normalized.
		"https://preloop.ai/": "https://preloop.ai/console/agents?cli=connected",
	}
	for input, expected := range cases {
		if got := buildPostAuthRedirectURL(input); got != expected {
			t.Fatalf("buildPostAuthRedirectURL(%q) = %q, want %q", input, got, expected)
		}
	}
}

func TestHandleOAuthCallbackRedirectsToConsole(t *testing.T) {
	codeChan := make(chan string, 1)
	errChan := make(chan error, 1)

	req := httptest.NewRequest("GET", "/callback?code=the-code&state=expected-state", nil)
	rec := httptest.NewRecorder()

	handleOAuthCallback(rec, req, "expected-state", "https://preloop.ai/console/agents?cli=connected", codeChan, errChan)

	if rec.Code != http.StatusFound {
		t.Fatalf("expected 302 redirect, got %d", rec.Code)
	}
	location := rec.Header().Get("Location")
	if location != "https://preloop.ai/console/agents?cli=connected" {
		t.Fatalf("unexpected Location header: %q", location)
	}
	select {
	case got := <-codeChan:
		if got != "the-code" {
			t.Fatalf("expected callback to forward code, got %q", got)
		}
	default:
		t.Fatal("expected authorization code to be sent on the channel")
	}
}

func TestRunAuthStatusRefreshesStoredLoginBeforeFetchingUser(t *testing.T) {
	tempHome := t.TempDir()
	testenv.SetHome(t, tempHome)

	restore := snapshotLoginFlags()
	defer restore()

	requestedUserInfo := false
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/oauth/token":
			if err := r.ParseForm(); err != nil {
				t.Fatalf("failed to parse refresh form: %v", err)
			}
			if r.Form.Get("grant_type") != "refresh_token" {
				t.Fatalf("expected refresh_token grant, got %q", r.Form.Get("grant_type"))
			}
			if r.Form.Get("refresh_token") != "refresh-token" {
				t.Fatalf("expected stored refresh token, got %q", r.Form.Get("refresh_token"))
			}
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(`{"access_token":"fresh-token","refresh_token":"rotated-refresh"}`))
		case userInfoPath, authUserInfoPath:
			requestedUserInfo = true
			if got := r.Header.Get("Authorization"); got != "Bearer fresh-token" {
				t.Fatalf("expected refreshed bearer token, got %q", got)
			}
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(`{"id":"u1","email":"user@example.com","name":"Test User","organization":"Acme"}`))
		default:
			t.Fatalf("unexpected path %q", r.URL.Path)
		}
	}))
	defer server.Close()

	if err := config.Save(&config.Config{
		AccessToken:  "expired-token",
		RefreshToken: "refresh-token",
		APIURL:       server.URL,
	}); err != nil {
		t.Fatalf("failed to save config: %v", err)
	}

	output := captureStdout(t, func() error {
		return runAuthStatus(authStatusCmd, nil)
	})

	if !requestedUserInfo {
		t.Fatal("expected auth status to fetch user info after refresh")
	}
	if !strings.Contains(output, "Authenticated") || !strings.Contains(output, "Test User") {
		t.Fatalf("expected authenticated output after refresh, got %q", output)
	}
}

func TestRunAuthStatusPrintsUnderlyingError(t *testing.T) {
	tempHome := t.TempDir()
	testenv.SetHome(t, tempHome)

	restore := snapshotLoginFlags()
	defer restore()

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != userInfoPath && r.URL.Path != authUserInfoPath {
			t.Fatalf("unexpected path %q", r.URL.Path)
		}
		w.WriteHeader(http.StatusBadGateway)
		_, _ = w.Write([]byte(`{"detail":"upstream unavailable"}`))
	}))
	defer server.Close()

	if err := config.Save(&config.Config{
		AccessToken: "access-token",
		APIURL:      server.URL,
	}); err != nil {
		t.Fatalf("failed to save config: %v", err)
	}

	output := captureStdout(t, func() error {
		return runAuthStatus(authStatusCmd, nil)
	})

	if !strings.Contains(output, "upstream unavailable") {
		t.Fatalf("expected auth status to print underlying error, got %q", output)
	}
}

func snapshotLoginFlags() func() {
	originalFlagURL := FlagURL
	originalLoginToken := loginToken
	originalLoginHeadless := loginHeadless
	originalLoginLoopback := loginLoopback
	originalLoginCode := loginCode
	originalLoginForce := loginForce
	originalLoginNoRunner := loginNoRunner
	originalLogoutAll := logoutAll

	return func() {
		FlagURL = originalFlagURL
		loginToken = originalLoginToken
		loginHeadless = originalLoginHeadless
		loginLoopback = originalLoginLoopback
		loginCode = originalLoginCode
		loginForce = originalLoginForce
		loginNoRunner = originalLoginNoRunner
		logoutAll = originalLogoutAll
	}
}

func captureStdout(t *testing.T, fn func() error) string {
	t.Helper()

	oldStdout := os.Stdout
	readPipe, writePipe, err := os.Pipe()
	if err != nil {
		t.Fatalf("failed to create stdout pipe: %v", err)
	}
	os.Stdout = writePipe
	defer func() {
		os.Stdout = oldStdout
	}()

	runErr := fn()
	_ = writePipe.Close()
	if runErr != nil {
		t.Fatalf("unexpected error: %v", runErr)
	}

	var output bytes.Buffer
	if _, err := io.Copy(&output, readPipe); err != nil {
		t.Fatalf("failed to read stdout: %v", err)
	}
	return output.String()
}

func TestMain(m *testing.M) {
	if os.Getenv(blockingJobHelperEnv) != "" {
		runBlockingJobHelper()
		os.Exit(0)
	}
	// The session checkout tests run git with this test binary as the
	// askpass helper, exactly as the CLI's Execute does for the real binary.
	if code, ok := maybeRunGitAskpass(); ok {
		os.Exit(code)
	}

	// Prevent tests from reading the developer's real config. This is the
	// package-wide backstop for any test that forgets to redirect the home
	// directory itself; testenv.SetProcessHome covers Windows too, where
	// setting HOME alone would leave lookups pointing at the real profile.
	tempHome, err := os.MkdirTemp("", "preloop-cli-tests-*")
	if err != nil {
		panic(err)
	}
	restoreHome, err := testenv.SetProcessHome(tempHome)
	if err != nil {
		panic(err)
	}

	// Account reads must use fixture app-servers, including on developer machines.
	codexAccountReader = func() *credentialIdentityHint { return nil }

	// OS keyrings do not honor HOME. Use an in-memory store and shadow the
	// macOS security executable so credential discovery cannot reach real logins.
	keyring.MockInit()
	keyringBin := filepath.Join(tempHome, "credential-bin")
	if err := os.MkdirAll(keyringBin, 0o700); err != nil {
		panic(err)
	}
	if err := os.WriteFile(filepath.Join(keyringBin, "security"), []byte("#!/bin/sh\nexit 1\n"), 0o700); err != nil {
		panic(err)
	}
	if err := os.Setenv("PATH", keyringBin+string(os.PathListSeparator)+os.Getenv("PATH")); err != nil {
		panic(err)
	}

	// Codex onboarding installs the Agent Control sidecar service. Tests
	// must never run launchctl or systemctl against the real user session.
	agentControlSidecarServiceInstaller = func(agentControlSidecarSpec, io.Writer) error {
		return errAgentControlSidecarServiceUnsupported
	}
	runSidecarServiceManager = func(string, ...string) error { return nil }
	// Discovery reports identify the device; never probe the real machine.
	deviceProbes = deviceProbeDependencies{GOOS: "test"}
	// Update lifecycle tests supply their own installed package inventory.
	reconcileRuntimePackages = func(*cobra.Command) error { return nil }
	runtimeBundles = fstest.MapFS{}

	// GitHub CLI CI sets this; GitLab OSS did not. Successful login posts
	// /api/v1/events/batch unless telemetry is off, which fails hermetic
	// httptest servers that only expect the user-info path.
	if err := os.Setenv("PRELOOP_DISABLE_TELEMETRY", "true"); err != nil {
		panic(err)
	}
	// Never probe harnesses installed on the developer's machine.
	runnerInventory = newRunnerInventoryPublisher(func() harnessInventory {
		return buildHarnessInventory(emptyHostInventoryDeps())
	})

	// PRELOOP_TOKEN, PRELOOP_URL, PRELOOP_PROFILE and PRELOOP_ACCOUNT override
	// the login a test saved. A developer shell that exports one would make
	// these tests call that host, or read another profile, not the fixture.
	testenv.ScrubCredentialEnv()

	// Scrub ambient agent/model env vars so upstream-resolution tests see a
	// hermetic environment. When the test suite itself runs inside a managed
	// agent session (e.g. Preloop-managed Claude Code exporting
	// ANTHROPIC_BASE_URL=https://.../anthropic, or Cursor exporting
	// CURSOR_TRACE_ID), resolvers like parseClaudeManagedGatewayUpstream
	// and isCursorHostInvokingClaudeHook read os.Getenv and would otherwise
	// fail tests that expect a bare host. Tests that need these vars set
	// them via t.Setenv or permissionHookGetenv.
	scrubPrefixes := []string{"ANTHROPIC_", "CLAUDE_CODE_", "CLAUDE_", "CURSOR_"}
	scrubExact := []string{
		"AWS_BEARER_TOKEN_BEDROCK",
		"GEMINI_API_KEY",
		"GOOGLE_API_KEY",
		"OPENAI_API_KEY",
		"CLAUDECODE",
	}
	for _, entry := range os.Environ() {
		key, _, ok := strings.Cut(entry, "=")
		if !ok {
			continue
		}
		for _, prefix := range scrubPrefixes {
			if strings.HasPrefix(key, prefix) {
				_ = os.Unsetenv(key)
				break
			}
		}
	}
	for _, key := range scrubExact {
		_ = os.Unsetenv(key)
	}

	// The real one would start this test binary again.
	startCodexLoginUpload = func() error { return nil }

	code := m.Run()

	restoreHome()
	_ = os.RemoveAll(tempHome)
	os.Exit(code)
}

func TestSuiteDoesNotInheritCredentialEnv(t *testing.T) {
	for _, name := range testenv.CredentialEnv {
		if value, ok := os.LookupEnv(name); ok {
			t.Fatalf("unit tests inherited %s=%q from the parent process", name, value)
		}
	}
}

// A valid existing login must short-circuit `preloop login` (the install
// script re-runs it on every install); --force must re-authenticate.
func TestRunAuthLoginSkipsWhenAlreadyAuthenticated(t *testing.T) {
	tempHome := t.TempDir()
	testenv.SetHome(t, tempHome)

	restore := snapshotLoginFlags()
	defer restore()
	loginToken = ""
	loginForce = false

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != userInfoPath && r.URL.Path != authUserInfoPath {
			t.Fatalf("unexpected path %q (login should not start OAuth)", r.URL.Path)
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"id":"u1","email":"user@example.com","name":"Test User","organization":"Acme"}`))
	}))
	defer server.Close()

	if err := config.Save(&config.Config{
		AccessToken: "valid-token",
		APIURL:      server.URL,
	}); err != nil {
		t.Fatalf("failed to save config: %v", err)
	}

	output := captureStdout(t, func() error {
		return runAuthLogin(authLoginCmd, nil)
	})
	if !strings.Contains(output, "Already logged in") {
		t.Fatalf("expected already-logged-in short circuit, got %q", output)
	}
	if !strings.Contains(output, "Test User") || !strings.Contains(output, "user@example.com") {
		t.Fatalf("expected identity in output, got %q", output)
	}
	if !strings.Contains(output, "--force") {
		t.Fatalf("expected --force hint, got %q", output)
	}
}

// An invalid/unverifiable stored login must NOT short-circuit: the login flow
// should proceed (here: headless OAuth against an unreachable server errors,
// proving we got past the pre-check).
func TestRunAuthLoginProceedsWhenStoredLoginInvalid(t *testing.T) {
	tempHome := t.TempDir()
	testenv.SetHome(t, tempHome)

	restore := snapshotLoginFlags()
	defer restore()
	loginToken = ""
	loginForce = false
	loginHeadless = true

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusUnauthorized)
		_, _ = w.Write([]byte(`{"detail":"invalid token"}`))
	}))
	server.Close() // immediately unreachable

	if err := config.Save(&config.Config{
		AccessToken: "stale-token",
		APIURL:      server.URL,
	}); err != nil {
		t.Fatalf("failed to save config: %v", err)
	}

	var loginErr error
	output := captureStdout(t, func() error {
		loginErr = runAuthLogin(authLoginCmd, nil)
		return nil
	})
	if strings.Contains(output, "Already logged in") {
		t.Fatalf("stale login must not short-circuit, got %q", output)
	}
	if loginErr == nil {
		t.Fatal("expected headless OAuth against a dead server to fail (proves pre-check passed through)")
	}
}

// --token login must ignore the pre-check entirely (unattended/CI flows).
func TestRunAuthLoginTokenBypassesPreCheck(t *testing.T) {
	tempHome := t.TempDir()
	testenv.SetHome(t, tempHome)

	restore := snapshotLoginFlags()
	defer restore()
	loginForce = false

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != userInfoPath && r.URL.Path != authUserInfoPath {
			t.Fatalf("unexpected path %q", r.URL.Path)
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"id":"u2","email":"new@example.com","name":"New User"}`))
	}))
	defer server.Close()

	if err := config.Save(&config.Config{
		AccessToken: "old-token",
		APIURL:      server.URL,
	}); err != nil {
		t.Fatalf("failed to save config: %v", err)
	}
	loginToken = "new-token"

	output := captureStdout(t, func() error {
		return runAuthLogin(authLoginCmd, nil)
	})
	if strings.Contains(output, "Already logged in") {
		t.Fatalf("--token must bypass the pre-check, got %q", output)
	}
	if !strings.Contains(output, "Authenticated successfully") {
		t.Fatalf("expected token login to complete, got %q", output)
	}

	cfg, err := config.Load()
	if err != nil {
		t.Fatalf("config load: %v", err)
	}
	if cfg.AccessToken != "new-token" {
		t.Fatalf("expected new token saved, got %q", cfg.AccessToken)
	}
}

// --force must skip the pre-check and start a real login even when the stored
// session is perfectly valid (switching accounts).
func TestRunAuthLoginForceIgnoresExistingSession(t *testing.T) {
	tempHome := t.TempDir()
	testenv.SetHome(t, tempHome)

	restore := snapshotLoginFlags()
	defer restore()
	loginToken = ""
	loginForce = true
	loginHeadless = true

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"id":"u1","email":"user@example.com","name":"Test User"}`))
	}))
	server.Close() // OAuth must fail; we only care that it was attempted

	if err := config.Save(&config.Config{
		AccessToken: "valid-token",
		APIURL:      server.URL,
	}); err != nil {
		t.Fatalf("failed to save config: %v", err)
	}

	var loginErr error
	output := captureStdout(t, func() error {
		loginErr = runAuthLogin(authLoginCmd, nil)
		return nil
	})
	if strings.Contains(output, "Already logged in") {
		t.Fatalf("--force must not short-circuit, got %q", output)
	}
	if loginErr == nil {
		t.Fatal("expected --force to attempt OAuth against the dead server")
	}
}

// The re-auth hint must name the command the user actually ran, so that
// `preloop auth login` does not tell them to run `preloop login --force`.
func TestPrintAlreadyLoggedInNamesTheInvokedCommand(t *testing.T) {
	for _, tt := range []struct {
		name     string
		cmd      *cobra.Command
		identity UserInfo
		wants    []string
		notWant  string
	}{
		{
			name:     "login",
			cmd:      loginCmd,
			identity: UserInfo{Name: "Test User", Email: "user@example.com", Organization: "Acme"},
			wants:    []string{"Test User (user@example.com)", "Org:     Acme", "'preloop login --force'"},
		},
		{
			name:     "auth login alias",
			cmd:      authLoginCmd,
			identity: UserInfo{Name: "Test User", Email: "user@example.com"},
			wants:    []string{"'preloop auth login --force'"},
			notWant:  "Org:",
		},
		{
			name:     "signup alias",
			cmd:      signupCmd,
			identity: UserInfo{Name: "Test User", Email: "user@example.com"},
			wants:    []string{"'preloop signup --force'"},
		},
		{
			// Accounts without a display name still get an unambiguous line.
			name:     "email only",
			cmd:      loginCmd,
			identity: UserInfo{Email: "user@example.com"},
			wants:    []string{"User:    user@example.com"},
			notWant:  "()",
		},
	} {
		t.Run(tt.name, func(t *testing.T) {
			var buf bytes.Buffer
			identity := tt.identity
			printAlreadyLoggedIn(&buf, tt.cmd, &identity)
			for _, want := range tt.wants {
				if !strings.Contains(buf.String(), want) {
					t.Fatalf("expected %q in %q", want, buf.String())
				}
			}
			if tt.notWant != "" && strings.Contains(buf.String(), tt.notWant) {
				t.Fatalf("did not expect %q in %q", tt.notWant, buf.String())
			}
		})
	}
}

func TestRunAuthLogoutClearsLocallyAndMentionsAll(t *testing.T) {
	tempHome := t.TempDir()
	testenv.SetHome(t, tempHome)
	restore := snapshotLoginFlags()
	defer restore()
	logoutAll = false

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"status":"revoked"}`))
	}))
	defer server.Close()
	setFlagURL(t, server.URL)

	if err := config.Save(&config.Config{
		AccessToken:  "access-token",
		RefreshToken: "refresh-token",
		APIURL:       server.URL,
	}); err != nil {
		t.Fatalf("failed to save config: %v", err)
	}

	output := captureStdout(t, func() error {
		return runAuthLogout(authLogoutCmd, nil)
	})

	if config.IsAuthenticated() {
		t.Fatal("expected local credentials to be cleared")
	}
	if !strings.Contains(output, "Successfully logged out") {
		t.Fatalf("expected logout confirmation, got %q", output)
	}
	if !strings.Contains(output, "preloop auth logout --all") {
		t.Fatalf("expected pointer to --all, got %q", output)
	}
}

func TestRunAuthLogoutAllPostsThenClears(t *testing.T) {
	tempHome := t.TempDir()
	testenv.SetHome(t, tempHome)
	restore := snapshotLoginFlags()
	defer restore()
	logoutAll = true

	posted := false
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			t.Fatalf("expected POST, got %s", r.Method)
		}
		if r.URL.Path != "/api/v1/auth/sessions/revoke-all" {
			t.Fatalf("unexpected path %q", r.URL.Path)
		}
		if got := r.Header.Get("Authorization"); got != "Bearer access-token" {
			t.Fatalf("expected stored bearer token, got %q", got)
		}
		posted = true
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"auth_generation":1}`))
	}))
	defer server.Close()

	if err := config.Save(&config.Config{
		AccessToken:  "access-token",
		RefreshToken: "refresh-token",
		APIURL:       server.URL,
	}); err != nil {
		t.Fatalf("failed to save config: %v", err)
	}

	output := captureStdout(t, func() error {
		return runAuthLogout(authLogoutCmd, nil)
	})

	if !posted {
		t.Fatal("expected logout --all to POST revoke-all")
	}
	if config.IsAuthenticated() {
		t.Fatal("expected local credentials to be cleared")
	}
	if !strings.Contains(output, "Successfully logged out") {
		t.Fatalf("expected logout confirmation, got %q", output)
	}
	if strings.Contains(output, "other sessions remain valid") {
		t.Fatalf("did not expect offline warning, got %q", output)
	}
}

func TestRunAuthLogoutAllOfflineStillClears(t *testing.T) {
	tempHome := t.TempDir()
	testenv.SetHome(t, tempHome)
	restore := snapshotLoginFlags()
	defer restore()
	logoutAll = true
	FlagURL = "http://127.0.0.1:1"

	if err := config.Save(&config.Config{
		AccessToken:  "access-token",
		RefreshToken: "refresh-token",
		APIURL:       "http://127.0.0.1:1",
	}); err != nil {
		t.Fatalf("failed to save config: %v", err)
	}

	output := captureStdout(t, func() error {
		return runAuthLogout(authLogoutCmd, nil)
	})

	if config.IsAuthenticated() {
		t.Fatal("expected local credentials to be cleared after an offline --all")
	}
	if !strings.Contains(output, "Could not reach the server; local credentials cleared, other sessions remain valid") {
		t.Fatalf("expected offline warning, got %q", output)
	}
}

func TestOAuthLoginInstructions(t *testing.T) {
	for _, headless := range []bool{false, true} {
		var output bytes.Buffer
		printOAuthLoginInstructions(&output, "https://example.com/oauth/authorize?state=example", headless)
		text := output.String()
		for _, want := range []string{"choose Allow (Authorize CLI in the Classic console):", "https://example.com/oauth/authorize?state=example", "Closed the browser tab?", "Successfully authenticated!"} {
			if !strings.Contains(text, want) {
				t.Errorf("headless=%v: missing %q in %q", headless, want, text)
			}
		}
		if strings.Contains(text, "\x1b") {
			t.Fatal("instructions must remain readable when piped")
		}
		if headless {
			for _, want := range []string{"ONE-TIME CODE", "paste", "no terminal timeout", "5 minutes after approval"} {
				if !strings.Contains(text, want) {
					t.Errorf("missing %q in %q", want, text)
				}
			}
		} else if !strings.Contains(text, "Waiting up to 5 minutes") {
			t.Errorf("missing loopback timeout: %q", text)
		}
	}
}

func TestHeadlessLoginWithoutTerminalPrintsRecovery(t *testing.T) {
	restore := snapshotLoginFlags()
	defer restore()
	loginCode = ""
	originalStdinIsTerminal := stdinIsTerminal
	stdinIsTerminal = func() bool { return false }
	t.Cleanup(func() { stdinIsTerminal = originalStdinIsTerminal })
	var loginErr error
	output := captureStdout(t, func() error {
		loginErr = runHeadlessOAuthLogin("https://example.com")
		return nil
	})
	if loginErr == nil || !strings.Contains(loginErr.Error(), "--code <value>") {
		t.Fatalf("expected actionable noninteractive error, got %v", loginErr)
	}
	if !strings.Contains(output, "ONE-TIME CODE") || !strings.Contains(output, "Closed the browser tab?") {
		t.Fatalf("missing recovery instructions: %q", output)
	}
}

func TestHeadlessLoginWithSuppliedCodeDoesNotPrompt(t *testing.T) {
	testenv.SetTempHome(t)
	restore := snapshotLoginFlags()
	defer restore()
	loginCode = "synthetic-authorization-code"
	server := fakeOSSServer(t, nil)
	defer server.Close()
	originalStdinIsTerminal := stdinIsTerminal
	stdinIsTerminal = func() bool { return false }
	t.Cleanup(func() { stdinIsTerminal = originalStdinIsTerminal })
	output := captureStdout(t, func() error { return runHeadlessOAuthLogin(server.URL) })
	if !strings.Contains(output, "Successfully authenticated!") {
		t.Fatalf("expected successful noninteractive login, got %q", output)
	}
	if strings.Contains(output, loginCode) || strings.Contains(output, "oss-access") || strings.Contains(output, "Authorization code:") {
		t.Fatal("noninteractive login must not echo secrets or prompt for input")
	}
}

func TestHandleOAuthCallbackRejectsInvalidResponses(t *testing.T) {
	for _, query := range []string{"code=example-code&state=wrong", "state=expected-state", "error=access_denied&state=expected-state"} {
		t.Run(query, func(t *testing.T) {
			codes := make(chan string, 1)
			errors := make(chan error, 1)
			response := httptest.NewRecorder()
			handleOAuthCallback(response, httptest.NewRequest("GET", "/callback?"+query, nil), "expected-state", "https://example.com/console", codes, errors)
			if response.Code != http.StatusBadRequest || len(codes) != 0 || len(errors) != 1 {
				t.Fatalf("invalid callback accepted: status=%d codes=%d errors=%d", response.Code, len(codes), len(errors))
			}
		})
	}
}
