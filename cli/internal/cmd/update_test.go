package cmd

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"runtime"
	"strings"
	"testing"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/config"
	"github.com/preloop/preloop/cli/internal/testenv"
	"github.com/preloop/preloop/cli/internal/version"
)

func resetUpdateFlags(t *testing.T) {
	t.Helper()
	old := updateSetupLifecycle
	updateSetupLifecycle = func(*cobra.Command, string, bool) error { t.Fatal("unexpected post-update setup"); return nil }
	t.Cleanup(func() { updateSetupLifecycle = old })
	if err := updateCmd.Flags().Set("check", "false"); err != nil {
		t.Fatal(err)
	}
	if err := updateCmd.Flags().Set("yes", "false"); err != nil {
		t.Fatal(err)
	}
}

func withVersionCheckServer(t *testing.T, latest string) {
	t.Helper()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{"latest_version": latest})
	}))
	t.Cleanup(server.Close)
	old := version.VersionCheckOrigin
	version.VersionCheckOrigin = server.URL
	setFlagURL(t, server.URL)
	t.Cleanup(func() { version.VersionCheckOrigin = old })
	testenv.SetHome(t, t.TempDir())
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "")
	t.Setenv("DISABLE_VERSION_CHECK", "")
}

func captureUpdateStdout(t *testing.T, fn func() error) (string, error) {
	t.Helper()
	old := os.Stdout
	r, w, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	os.Stdout = w
	runErr := fn()
	_ = w.Close()
	os.Stdout = old
	var buf bytes.Buffer
	if _, err := io.Copy(&buf, r); err != nil {
		t.Fatal(err)
	}
	return buf.String(), runErr
}

func TestUpdateCheckPrintsAndExits(t *testing.T) {
	resetUpdateFlags(t)
	oldVersion := version.Version
	version.Version = "0.1.0"
	t.Cleanup(func() { version.Version = oldVersion })
	withVersionCheckServer(t, "9.9.9")
	if err := updateCmd.Flags().Set("check", "true"); err != nil {
		t.Fatal(err)
	}

	out, err := captureUpdateStdout(t, func() error {
		return runUpdate(updateCmd, nil)
	})
	if err != nil {
		t.Fatalf("runUpdate --check: %v", err)
	}
	if !strings.Contains(out, "preloop 0.1.0") {
		t.Fatalf("missing current version, got %q", out)
	}
	if !strings.Contains(out, "latest 9.9.9") {
		t.Fatalf("missing latest, got %q", out)
	}
	if !strings.Contains(out, "update available") {
		t.Fatalf("missing availability line, got %q", out)
	}
}

func TestUpdateCheckUpToDate(t *testing.T) {
	resetUpdateFlags(t)
	oldVersion := version.Version
	version.Version = "1.2.3"
	t.Cleanup(func() { version.Version = oldVersion })
	withVersionCheckServer(t, "1.2.3")
	if err := updateCmd.Flags().Set("check", "true"); err != nil {
		t.Fatal(err)
	}

	out, err := captureUpdateStdout(t, func() error {
		return runUpdate(updateCmd, nil)
	})
	if err != nil {
		t.Fatalf("runUpdate --check: %v", err)
	}
	if !strings.Contains(out, "up to date") {
		t.Fatalf("expected up to date, got %q", out)
	}
}

func TestUpdateHonorsTelemetryOptOut(t *testing.T) {
	resetUpdateFlags(t)
	testenv.SetHome(t, t.TempDir())
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	if err := updateCmd.Flags().Set("check", "true"); err != nil {
		t.Fatal(err)
	}
	err := runUpdate(updateCmd, nil)
	if err == nil {
		t.Fatal("expected error when telemetry is disabled")
	}
	if !strings.Contains(err.Error(), "PRELOOP_DISABLE_TELEMETRY") {
		t.Fatalf("error should name the env var, got %v", err)
	}
}

func TestUpdateRequiresYesWhenNotTTY(t *testing.T) {
	resetUpdateFlags(t)
	oldVersion := version.Version
	version.Version = "0.1.0"
	t.Cleanup(func() { version.Version = oldVersion })
	withVersionCheckServer(t, "9.9.9")

	dir := t.TempDir()
	dest := filepath.Join(dir, "preloop")
	if err := os.WriteFile(dest, []byte("old"), 0o755); err != nil {
		t.Fatal(err)
	}
	restore := version.OverrideExecutablePathForTest(func() (string, error) {
		return dest, nil
	})
	t.Cleanup(restore)
	restoreTerm := version.OverrideStdinIsTerminalForTest(func() bool { return false })
	t.Cleanup(restoreTerm)

	_, err := captureUpdateStdout(t, func() error {
		return runUpdate(updateCmd, nil)
	})
	if err == nil || !strings.Contains(err.Error(), "--yes") {
		t.Fatalf("expected --yes requirement, got %v", err)
	}
}

func TestUpdateYesReplacesBinary(t *testing.T) {
	resetUpdateFlags(t)
	var maintained string
	updateSetupLifecycle = func(_ *cobra.Command, binary string, yes bool) error {
		if !yes {
			t.Fatal("--yes not forwarded")
		}
		maintained = binary
		return nil
	}
	oldVersion := version.Version
	version.Version = "0.1.0"
	t.Cleanup(func() { version.Version = oldVersion })
	withVersionCheckServer(t, "9.9.9")

	asset := version.ReleaseAssetName(runtime.GOOS, runtime.GOARCH)
	payload := []byte("brand-new-cli")
	sum := sha256.Sum256(payload)
	checksums := hex.EncodeToString(sum[:]) + "  " + asset + "\n"
	dl := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case strings.HasSuffix(r.URL.Path, "/"+asset):
			_, _ = w.Write(payload)
		case strings.HasSuffix(r.URL.Path, "/SHA256SUMS"):
			_, _ = w.Write([]byte(checksums))
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(dl.Close)
	oldBase := version.ReleaseDownloadBase
	version.ReleaseDownloadBase = dl.URL
	t.Cleanup(func() { version.ReleaseDownloadBase = oldBase })

	dir := t.TempDir()
	dest := filepath.Join(dir, "preloop")
	if err := os.WriteFile(dest, []byte("old"), 0o755); err != nil {
		t.Fatal(err)
	}
	restore := version.OverrideExecutablePathForTest(func() (string, error) {
		return dest, nil
	})
	t.Cleanup(restore)

	if err := updateCmd.Flags().Set("yes", "true"); err != nil {
		t.Fatal(err)
	}
	out, err := captureUpdateStdout(t, func() error {
		return runUpdate(updateCmd, nil)
	})
	if err != nil {
		t.Fatalf("runUpdate --yes: %v\n%s", err, out)
	}
	got, err := os.ReadFile(dest)
	if err != nil {
		t.Fatal(err)
	}
	// The updater resolves the executable path, including Windows short-name
	// directories (RUNNER~1). Compare file identity rather than path spelling.
	maintainedInfo, err := os.Stat(maintained)
	if err != nil {
		t.Fatalf("stat maintained binary: %v", err)
	}
	destInfo, err := os.Stat(dest)
	if err != nil {
		t.Fatalf("stat destination binary: %v", err)
	}
	if !os.SameFile(maintainedInfo, destInfo) {
		t.Fatalf("maintained %q does not identify destination %q", maintained, dest)
	}
	if string(got) != string(payload) {
		t.Fatalf("installed %q", got)
	}
	if !strings.Contains(out, "Updated to 9.9.9") {
		t.Fatalf("missing success line, got %q", out)
	}
}

func TestUpdateCheckNewerThanLatest(t *testing.T) {
	resetUpdateFlags(t)
	oldVersion := version.Version
	version.Version = "9.9.9"
	t.Cleanup(func() { version.Version = oldVersion })
	withVersionCheckServer(t, "1.2.3")
	if err := updateCmd.Flags().Set("check", "true"); err != nil {
		t.Fatal(err)
	}

	out, err := captureUpdateStdout(t, func() error {
		return runUpdate(updateCmd, nil)
	})
	if err != nil {
		t.Fatalf("runUpdate --check: %v", err)
	}
	if strings.Contains(out, "update available") {
		t.Fatalf("newer local build must not offer an update, got %q", out)
	}
	if !strings.Contains(out, "newer than latest release") {
		t.Fatalf("expected newer-than-latest line, got %q", out)
	}
}

func TestUpdateCheckDevBuildIsNewerThanLatestRelease(t *testing.T) {
	// A `make build` binary reports the git-describe form; `preloop update
	// --check` must say it is newer than the release, not offer a downgrade.
	resetUpdateFlags(t)
	oldVersion := version.Version
	version.Version = "v0.15.0-678-g5c9e8bc3"
	t.Cleanup(func() { version.Version = oldVersion })
	withVersionCheckServer(t, "0.15.0")
	if err := updateCmd.Flags().Set("check", "true"); err != nil {
		t.Fatal(err)
	}

	out, err := captureUpdateStdout(t, func() error {
		return runUpdate(updateCmd, nil)
	})
	if err != nil {
		t.Fatalf("runUpdate --check: %v", err)
	}
	if strings.Contains(out, "update available") {
		t.Fatalf("dev build must not offer a downgrade to the release, got %q", out)
	}
	if !strings.Contains(out, "newer than latest release") {
		t.Fatalf("expected newer-than-latest line, got %q", out)
	}
}

func TestUpdateRunnerLifecycle(t *testing.T) {
	for _, tc := range []struct {
		name                string
		installed, tty, yes bool
		fail                string
		want                []string
	}{
		{name: "interactive refresh", installed: true, tty: true, want: []string{"install", "restart"}},
		{name: "yes refresh", installed: true, yes: true, want: []string{"install", "restart"}},
		{name: "refresh failure", installed: true, fail: "install", want: []string{"install"}},
		{name: "restart failure", installed: true, fail: "restart", want: []string{"install", "restart"}},
		{name: "noninteractive skips"},
		{name: "yes skips interactive setup", tty: true, yes: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			oldInstalled, oldInstall, oldAction, oldTTY := runnerServiceInstalled, setupInstallRunner, runnerServiceAction, loginTerminal
			t.Cleanup(func() {
				runnerServiceInstalled, setupInstallRunner, runnerServiceAction, loginTerminal = oldInstalled, oldInstall, oldAction, oldTTY
			})
			runnerServiceInstalled = func() bool { return tc.installed }
			loginTerminal = func() bool { return tc.tty }
			var calls []string
			action := func(name string) error {
				calls = append(calls, name)
				if tc.fail == name {
					return errors.New("service unavailable")
				}
				return nil
			}
			setupInstallRunner = func(io.Writer) error { return action("install") }
			runnerServiceAction = action
			cmd := &cobra.Command{}
			cmd.Flags().Bool("yes", tc.yes, "")
			cmd.SetOut(io.Discard)
			err := runUpdateRunner(cmd, nil)
			if (err != nil) != (tc.fail != "") {
				t.Fatalf("error = %v", err)
			}
			if !reflect.DeepEqual(calls, tc.want) {
				t.Fatalf("calls = %v, want %v", calls, tc.want)
			}
		})
	}
}

func TestUpdateOffersRunnerSetupAgain(t *testing.T) {
	testenv.SetTempHome(t)
	t.Setenv("PRELOOP_TOKEN", "")
	t.Setenv("PRELOOP_NO_RUNNER", "")
	oldInstalled, oldTTY := runnerServiceInstalled, loginTerminal
	runnerServiceInstalled = func() bool { return false }
	loginTerminal = func() bool { return true }
	t.Cleanup(func() { runnerServiceInstalled, loginTerminal = oldInstalled, oldTTY })
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{"runner_policy": map[string]any{"requirement": "optional"}})
	}))
	defer server.Close()
	saveRunnerSetupClient(t, server.URL)
	if err := config.SetRunnerPromptAnsweredNow(); err != nil {
		t.Fatal(err)
	}
	shortenRunnerOnlineWait(t)
	installs := stubRunnerInstall(t)
	var out bytes.Buffer
	cmd := &cobra.Command{}
	cmd.Flags().Bool("yes", false, "")
	cmd.SetOut(&out)
	cmd.SetIn(strings.NewReader("n\n"))
	if err := runUpdateRunner(cmd, nil); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "Install a Preloop runner on this machine?") {
		t.Fatalf("missing prompt: %s", out.String())
	}
	if *installs != 0 {
		t.Fatal("declining installed a runner")
	}
	cmd.SetIn(strings.NewReader("y\n\n"))
	if err := runUpdateRunner(cmd, nil); err != nil {
		t.Fatal(err)
	}
	if *installs != 1 {
		t.Fatalf("accepting installed %d runners", *installs)
	}
}

func TestUpdateRunnerLifecycleUsesInstalledBinary(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("shell fixture requires a POSIX shell")
	}
	oldURL, oldToken, oldProfile, oldAccount, oldConfig := FlagURL, FlagToken, FlagProfile, FlagAccount, cfgFile
	FlagURL, FlagToken = "https://example.com", ""
	FlagProfile, FlagAccount, cfgFile = "work", "acme", "/tmp/preloop-work.yaml"
	t.Cleanup(func() {
		FlagURL, FlagToken, FlagProfile, FlagAccount, cfgFile = oldURL, oldToken, oldProfile, oldAccount, oldConfig
	})
	binary := filepath.Join(t.TempDir(), "preloop")
	if err := os.WriteFile(binary, []byte("#!/bin/sh\nprintf '%s\\n' \"$@\"\ncat\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	for _, yes := range []bool{false, true} {
		cmd := &cobra.Command{}
		cmd.SetContext(context.Background())
		var out bytes.Buffer
		cmd.SetOut(&out)
		cmd.SetIn(strings.NewReader("runner consent input\n"))
		if err := updateSetupLifecycle(cmd, binary, yes); err != nil {
			t.Fatal(err)
		}
		want := "update\npost-update-setup\n"
		if yes {
			want += "--yes\n"
		}
		want += "--url\nhttps://example.com\n--config\n/tmp/preloop-work.yaml\n--profile\nwork\n--account\nacme\nrunner consent input\n"
		if out.String() != want {
			t.Fatalf("child received %q, want %q", out.String(), want)
		}
	}
}

func TestUpdateSetupAlwaysOffersAgentsInteractively(t *testing.T) {
	for _, tc := range []struct {
		name                                    string
		installed, yes, tty, tokenAuth, envAuth bool
		fail                                    bool
		want                                    bool
	}{
		{name: "runner already installed", installed: true, tty: true, want: true},
		{name: "runner declined", tty: true, want: true},
		{name: "runner failure", installed: true, tty: true, fail: true, want: true},
		{name: "yes skips installed integrations", installed: true, tty: true, yes: true},
		{name: "unattended yes", installed: true, yes: true, envAuth: true},
		{name: "noninteractive", installed: true},
		{name: "token auth", installed: true, tty: true, tokenAuth: true},
		{name: "environment auth", installed: true, tty: true, envAuth: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			testenv.SetTempHome(t)
			oldInstalled, oldInstall, oldAction, oldTTY, oldAgents := runnerServiceInstalled, setupInstallRunner, runnerServiceAction, loginTerminal, updateAgentIntegrations
			oldToken := FlagToken
			t.Cleanup(func() {
				runnerServiceInstalled, setupInstallRunner, runnerServiceAction, loginTerminal, updateAgentIntegrations = oldInstalled, oldInstall, oldAction, oldTTY, oldAgents
				FlagToken = oldToken
			})
			FlagToken = ""
			if tc.tokenAuth {
				FlagToken = "synthetic-token"
			}
			t.Setenv(config.EnvToken, "")
			if tc.envAuth {
				t.Setenv(config.EnvToken, "synthetic-token")
			}
			runnerServiceInstalled = func() bool { return tc.installed }
			loginTerminal = func() bool { return tc.tty }
			setupInstallRunner = func(io.Writer) error {
				if tc.fail {
					return errors.New("refresh failed")
				}
				return nil
			}
			runnerServiceAction = func(string) error { return nil }
			calls := 0
			updateAgentIntegrations = func(*cobra.Command) error { calls++; return nil }
			cmd := &cobra.Command{}
			cmd.Flags().Bool("yes", tc.yes, "")
			var output bytes.Buffer
			cmd.SetOut(&output)
			err := runUpdateSetup(cmd, nil)
			if (err != nil) != tc.fail {
				t.Fatalf("error = %v", err)
			}
			if (calls == 1) != tc.want {
				t.Fatalf("agent setup calls = %d, want offered = %v", calls, tc.want)
			}
			if strings.Contains(output.String(), "Skipped agent integration refresh in unattended mode.") != !tc.want {
				t.Fatal("the update must report when it skips the integration refresh")
			}
		})
	}
}

func TestUpdateRefreshesRecordedIntegrationsAtTheirLevels(t *testing.T) {
	codexSpec, hermesSpec := specByName(t, "Codex CLI"), specByName(t, "Hermes")
	home := setupDiscoveryHome(t)
	agentSpecs = []agentSpec{codexSpec, hermesSpec}
	stubRuntimeProbes(t, map[string]string{"codex": "/synthetic/bin/codex", "hermes": "/synthetic/bin/hermes"})
	for path, content := range map[string]string{
		".codex/config.toml":  "",
		".codex/config.json":  "{}",
		".hermes/config.yaml": "model: example/model\n",
	} {
		full := filepath.Join(home, path)
		if err := os.MkdirAll(filepath.Dir(full), 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(full, []byte(content), 0600); err != nil {
			t.Fatal(err)
		}
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			t.Errorf("update unexpectedly mutated server: %s %s", r.Method, r.URL.Path)
		}
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprint(w, `{"items":[]}`)
	}))
	defer server.Close()
	saveRunnerSetupClient(t, server.URL)
	setFlagURL(t, server.URL)
	t.Setenv(config.EnvToken, "")
	oldTTY, oldRefresh := loginTerminal, refreshInstalledAgent
	oldToken, oldAccount, oldProfile := FlagToken, FlagAccount, FlagProfile
	FlagToken, FlagAccount, FlagProfile = "", "", ""
	loginTerminal = func() bool { return true }
	t.Cleanup(func() {
		loginTerminal, refreshInstalledAgent = oldTTY, oldRefresh
		FlagToken, FlagAccount, FlagProfile = oldToken, oldAccount, oldProfile
	})

	// Discovery chooses config.toml. The enrollment has the older exact path.
	codexPath := filepath.Join(home, ".codex/config.json")
	desktopPath := filepath.Join(home, "desktop", "mcp.json")
	for _, state := range []localEnrollmentState{
		{AgentName: "Codex CLI", ConfigPath: codexPath, Level: "native", ControlEnabled: true},
		{AgentName: "Claude Desktop", ConfigPath: desktopPath, Level: "tools"},
	} {
		state.ManagedServerURL = server.URL + "/mcp/v1"
		if err := saveLocalEnrollmentState(&state); err != nil {
			t.Fatal(err)
		}
	}
	var calls []string
	refreshInstalledAgent = func(agent AgentConfig, opts managedEnrollmentOptions) error {
		calls = append(calls, agent.Name)
		if !opts.NoModelRouting || !opts.SkipLiveValidate || !opts.SkipConfirmation || !opts.NoSidecar {
			t.Fatalf("unexpected refresh options for %s", agent.Name)
		}
		switch agent.Name {
		case "Codex CLI":
			if agent.ConfigPath != codexPath || opts.Level != "native" || opts.NoAgentControl {
				t.Fatalf("did not preserve Codex integration")
			}
		case "Claude Desktop":
			if agent.ConfigPath != desktopPath || opts.Level != "tools" || !opts.NoAgentControl {
				t.Fatalf("did not preserve desktop integration")
			}
		}
		return nil
	}

	var out bytes.Buffer
	cmd := &cobra.Command{}
	cmd.Flags().Bool("yes", false, "")
	cmd.SetOut(&out)
	cmd.SetIn(strings.NewReader("y\nn\n"))
	if err := updateAgentIntegrations(cmd); err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(calls, []string{"Claude Desktop", "Codex CLI"}) {
		t.Fatalf("refreshed %v", calls)
	}
	for _, want := range []string{
		"Installed agent integrations", "Claude Desktop (tools)", "Codex CLI (native)",
		"Refresh these integrations at their current setup levels? [y/N]",
		"Set up any newly discovered agents? [y/N]",
	} {
		if !strings.Contains(out.String(), want) {
			t.Fatalf("missing %q in %s", want, out.String())
		}
	}
	if strings.Contains(out.String(), "What do you want to set up?") {
		t.Fatalf("update opened first-time setup: %s", out.String())
	}
	t.Logf("Interactive update output:\n%s", out.String())
	calls = nil
	if err := cmd.Flags().Set("yes", "true"); err != nil {
		t.Fatal(err)
	}
	out.Reset()
	if err := updateAgentIntegrations(cmd); err != nil {
		t.Fatal(err)
	}
	if len(calls) != 2 || strings.Contains(out.String(), "[y/N]") {
		t.Fatalf("--yes refreshed %v, output: %s", calls, out.String())
	}
}

func TestUpdateUpToDateStillOffersInteractiveSetup(t *testing.T) {
	resetUpdateFlags(t)
	withVersionCheckServer(t, "1.2.3")
	oldVersion, oldTTY, oldInstalled, oldAgents := version.Version, loginTerminal, runnerServiceInstalled, updateAgentIntegrations
	version.Version = "1.2.3"
	loginTerminal = func() bool { return true }
	runnerServiceInstalled = func() bool { return false }
	calls := 0
	updateAgentIntegrations = func(*cobra.Command) error { calls++; return nil }
	t.Cleanup(func() {
		version.Version, loginTerminal, runnerServiceInstalled, updateAgentIntegrations = oldVersion, oldTTY, oldInstalled, oldAgents
	})
	updateCmd.SetOut(io.Discard)
	t.Cleanup(func() { updateCmd.SetOut(nil) })
	if _, err := captureUpdateStdout(t, func() error { return runUpdate(updateCmd, nil) }); err != nil {
		t.Fatal(err)
	}
	if calls != 1 {
		t.Fatalf("up-to-date interactive update offered setup %d times", calls)
	}
}

func TestPostUpdateSetupResolvesSelection(t *testing.T) {
	home := testenv.SetTempHome(t)
	for _, key := range []string{"PRELOOP_TOKEN", "PRELOOP_URL", "PRELOOP_PROFILE", "PRELOOP_ACCOUNT"} {
		t.Setenv(key, "")
	}
	path := filepath.Join(home, "selected", "config.yaml")
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(`access_token: wrong-default-token
api_url: https://default.example.com
profiles:
  work:
    api_url: https://work.example.com
    access_token: wrong-profile-token
    accounts:
      example:
        access_token: selected-account-token
        refresh_token: selected-refresh-token
`), 0600); err != nil {
		t.Fatal(err)
	}
	oldConfig, oldProfile, oldAccount, oldToken, oldURL := cfgFile, FlagProfile, FlagAccount, FlagToken, FlagURL
	oldInstalled, oldInstall, oldAction, oldTTY := runnerServiceInstalled, setupInstallRunner, runnerServiceAction, loginTerminal
	oldVerify := verifyUpdatedRunner
	verifyUpdatedRunner = func(context.Context) error { return nil }
	t.Cleanup(func() {
		verifyUpdatedRunner = oldVerify
		cfgFile, FlagProfile, FlagAccount, FlagToken, FlagURL = oldConfig, oldProfile, oldAccount, oldToken, oldURL
		config.SetConfigFile(oldConfig)
		config.Select(oldProfile, oldAccount)
		runnerServiceInstalled, setupInstallRunner, runnerServiceAction, loginTerminal = oldInstalled, oldInstall, oldAction, oldTTY
		rootCmd.SetArgs(nil)
		updateSetupCmd.SetOut(nil)
		updateSetupCmd.SetIn(nil)
		_ = updateSetupCmd.Flags().Set("yes", "false")
	})
	runnerServiceInstalled = func() bool { return true }
	loginTerminal = func() bool { return false }
	runnerServiceAction = func(string) error { return nil }
	called := false
	setupInstallRunner = func(io.Writer) error {
		called = true
		cfg, err := config.Resolve(FlagToken, FlagURL)
		if err != nil {
			return err
		}
		if cfg.Profile != "work" || cfg.Account != "example" || cfg.AccessToken != "selected-account-token" || cfg.RefreshToken != "selected-refresh-token" || cfg.APIURL != "https://work.example.com" {
			t.Fatalf("setup resolved the wrong context: %#v", cfg)
		}
		return nil
	}
	FlagToken, FlagURL = "", ""
	updateSetupCmd.SetOut(io.Discard)
	updateSetupCmd.SetIn(strings.NewReader(""))
	rootCmd.SetArgs([]string{"update", "post-update-setup", "--yes", "--config", path, "--profile", "work", "--account", "example"})
	if err := rootCmd.Execute(); err != nil {
		t.Fatal(err)
	}
	if !called {
		t.Fatal("runner refresh was not called")
	}
}

func TestExplicitUpdateReportsDisabledLookup(t *testing.T) {
	for flag, value := range map[string]string{"pre": "true", "version": "1.2.0b2"} {
		t.Run(flag, func(t *testing.T) {
			resetUpdateFlags(t)
			t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
			f := updateCmd.Flags().Lookup(flag)
			t.Cleanup(func() { _ = f.Value.Set(f.DefValue); f.Changed = false })
			if err := updateCmd.Flags().Set(flag, value); err != nil {
				t.Fatal(err)
			}
			err := runUpdate(updateCmd, nil)
			if err == nil || !strings.Contains(err.Error(), "PRELOOP_DISABLE_TELEMETRY") {
				t.Fatalf("expected disabled release lookup, got %v", err)
			}
		})
	}
}

func TestUpdateSelectsOnlyRequestedRelease(t *testing.T) {
	oldVersion := version.Version
	version.Version = "0.16.0"
	t.Cleanup(func() { version.Version = oldVersion })
	for _, tc := range []struct {
		flag, value, reply string
		found              bool
	}{
		{"pre", "true", "1.2.3b2", true},
		{"version", "v1.2.3-alpha.1", "1.2.3-alpha.1", true},
		{"version", "1.2.3-rc.4", "1.2.3", false},
	} {
		t.Run(tc.flag+tc.value, func(t *testing.T) {
			resetUpdateFlags(t)
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method != http.MethodGet || r.URL.Path != version.LegacyVersionPath || r.URL.Query().Get(tc.flag) != tc.value {
					t.Errorf("unexpected release lookup %s %s", r.Method, r.URL)
				}
				_ = json.NewEncoder(w).Encode(map[string]string{"latest_version": tc.reply})
			}))
			t.Cleanup(server.Close)
			oldOrigin := version.VersionCheckOrigin
			version.VersionCheckOrigin = server.URL
			setFlagURL(t, server.URL)
			t.Cleanup(func() { version.VersionCheckOrigin = oldOrigin })
			t.Setenv("PRELOOP_DISABLE_TELEMETRY", "")
			t.Setenv("DISABLE_VERSION_CHECK", "")
			for name, value := range map[string]string{"check": "true", tc.flag: tc.value} {
				flag := updateCmd.Flags().Lookup(name)
				t.Cleanup(func() { _ = flag.Value.Set(flag.DefValue); flag.Changed = false })
				if err := updateCmd.Flags().Set(name, value); err != nil {
					t.Fatal(err)
				}
			}
			out, err := captureUpdateStdout(t, func() error { return runUpdate(updateCmd, nil) })
			if tc.found && !strings.Contains(out, "update available") {
				t.Errorf("expected update to %s, got %q", tc.reply, out)
			}
			if (err == nil) != tc.found {
				t.Fatalf("selection error = %v, want found %v", err, tc.found)
			}
		})
	}
}

// Devin keeps its hooks in config.json next to mcp_config.json. A ledger
// record for each is one installation and must be refreshed once.
func TestUpdateListsAnInstallationRecordedUnderItsHookFileOnce(t *testing.T) {
	devinSpec := specByName(t, "Devin")
	home := setupDiscoveryHome(t)
	t.Setenv("XDG_CONFIG_HOME", "")
	agentSpecs = []agentSpec{devinSpec}
	t.Setenv("APPDATA", filepath.Join(home, "AppData"))
	mcpPath, err := devinConfigPath("mcp_config.json")
	if err != nil {
		t.Fatal(err)
	}
	hookPath, err := devinConfigPath("config.json")
	if err != nil {
		t.Fatal(err)
	}
	for _, path := range []string{mcpPath, hookPath} {
		if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte("{}"), 0600); err != nil {
			t.Fatal(err)
		}
	}
	baseURL := "https://preloop.example.com"
	for _, path := range []string{hookPath, mcpPath} {
		state := localEnrollmentState{
			AgentName: "Devin", ConfigPath: path, Level: "spend",
			ManagedServerURL: baseURL + "/mcp/v1",
		}
		if err := saveLocalEnrollmentState(&state); err != nil {
			t.Fatal(err)
		}
	}
	discovered := []AgentConfig{{Name: "Devin", ConfigPath: mcpPath}}
	installed, err := installedAgentIntegrations(discovered, baseURL)
	if err != nil {
		t.Fatal(err)
	}
	if len(installed) != 1 || installed[0].agent.ConfigPath != mcpPath ||
		installed[0].state.ConfigPath != mcpPath {
		t.Fatalf("installed = %+v", installed)
	}
}

// An agent whose installation cannot be confirmed is not offered: the
// onboarding run would only answer "No agents to set up".
func TestUpdateDoesNotOfferAgentsItCannotSetUp(t *testing.T) {
	hermesSpec := specByName(t, "Hermes")
	home := setupDiscoveryHome(t)
	agentSpecs = []agentSpec{hermesSpec}
	stubRuntimeProbes(t, map[string]string{})
	full := filepath.Join(home, ".hermes/config.yaml")
	if err := os.MkdirAll(filepath.Dir(full), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(full, []byte("model: example/model\n"), 0600); err != nil {
		t.Fatal(err)
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprint(w, `{"items":[]}`)
	}))
	defer server.Close()
	saveRunnerSetupClient(t, server.URL)
	setFlagURL(t, server.URL)
	t.Setenv(config.EnvToken, "")
	oldTTY := loginTerminal
	oldToken, oldAccount, oldProfile := FlagToken, FlagAccount, FlagProfile
	FlagToken, FlagAccount, FlagProfile = "", "", ""
	loginTerminal = func() bool { return true }
	t.Cleanup(func() {
		loginTerminal = oldTTY
		FlagToken, FlagAccount, FlagProfile = oldToken, oldAccount, oldProfile
	})
	var out bytes.Buffer
	cmd := &cobra.Command{}
	cmd.Flags().Bool("yes", false, "")
	cmd.SetOut(&out)
	cmd.SetIn(strings.NewReader("y\n"))
	if err := updateAgentIntegrations(cmd); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(out.String(), "Set up any newly discovered agents?") ||
		!strings.Contains(out.String(), "Skipping Hermes:") {
		t.Fatalf("output:\n%s", out.String())
	}
	t.Logf("Update output:\n%s", out.String())
}

// A refreshed model-routed agent is probed once the refresh is written,
// instead of reporting its routed login as unverified.
func TestRefreshProbesRoutedAgentsAfterwards(t *testing.T) {
	agent := AgentConfig{Name: "Claude Code", ConfigPath: "/synthetic/settings.json"}
	routed := agentIntegrationRefreshOptions(installedAgentIntegration{agent, localEnrollmentState{Level: "spend"}}, nil, nil, nil)
	if !routed.LiveValidate || !routed.DeferLiveValidate || routed.SkipLiveValidate {
		t.Fatalf("routed refresh options = %+v", routed)
	}
	tools := agentIntegrationRefreshOptions(installedAgentIntegration{agent, localEnrollmentState{Level: "tools"}}, nil, nil, nil)
	if tools.DeferLiveValidate || !tools.SkipLiveValidate {
		t.Fatalf("tools refresh options = %+v", tools)
	}
	var out bytes.Buffer
	verifyRefreshedRoutes(nil, []AgentConfig{{Name: "Cursor", ConfigPath: "/synthetic/mcp.json"}}, &out)
	if !strings.Contains(out.String(), "Cursor: not checked; this agent has no direct gateway probe") {
		t.Fatalf("output:\n%s", out.String())
	}
}
