package cmd

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/spf13/cobra"
	"github.com/spf13/pflag"

	"github.com/preloop/preloop/cli/internal/testenv"
)

func inventoryTestDependencies(t *testing.T, home string) inventoryProbeDependencies {
	t.Helper()
	testenv.SetHome(t, home)
	return inventoryProbeDependencies{
		Home: func() (string, error) { return home, nil },
		Stat: func(path string) (os.FileInfo, error) {
			if !strings.HasPrefix(path, home+string(filepath.Separator)) {
				return nil, os.ErrNotExist
			}
			return os.Stat(path)
		},
		ReadFile:   os.ReadFile,
		LookPath:   func(string) (string, error) { return "", exec.ErrNotFound },
		Glob:       filepath.Glob,
		Now:        func() time.Time { return time.Date(2026, 1, 2, 3, 4, 5, 0, time.FixedZone("fixture", 3600)) },
		GOOS:       "darwin",
		CodexPaths: func(string, string) codexPolicyPaths { return codexPolicyPaths{} },
	}
}

func writeInventoryFixture(t *testing.T, home, relative, data string) string {
	t.Helper()
	path := filepath.Join(home, relative)
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(data), 0600); err != nil {
		t.Fatal(err)
	}
	return path
}

func TestSafeDiscoveryJSONAllowlist(t *testing.T) {
	secret := "synthetic-secret-never-emit"
	agent := AgentConfig{
		Name: "Claude Code", DisplayName: secret, RuntimePrincipalID: secret, ConfigPath: "/home/" + secret,
		MCPServers: map[string]MCPDef{secret: {Command: secret, Args: []string{secret}, URL: "https://user:" + secret + "@example.com/?token=" + secret, Env: map[string]string{"ARBITRARY": secret}, Headers: map[string]string{"X-Custom": secret}, Auth: map[string]interface{}{"token": secret}}},
		AuthState:  "ready", AuthDetail: secret, RuntimeState: "present", RuntimeDetail: secret,
		OnboardingState: secret, SupportLevel: secret, DriftReasons: []string{secret},
	}
	data, err := json.Marshal(safeDiscoveryJSON([]AgentConfig{agent, {Name: secret}}))
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(data), secret) {
		t.Fatalf("secret leaked: %s", data)
	}
	var rows []map[string]interface{}
	if err := json.Unmarshal(data, &rows); err != nil {
		t.Fatal(err)
	}
	if len(rows) != 1 || rows[0]["name"] != "Claude Code" || rows[0]["app_id"] != "claude-code" || rows[0]["mcp_server_count"] != float64(1) {
		t.Fatalf("unexpected safe rows: %s", data)
	}
	for key := range rows[0] {
		switch key {
		case "name", "app_id", "mcp_server_count", "auth_state", "runtime_state", "mcp_routes":
		default:
			t.Errorf("unexpected key %q", key)
		}
	}
	if empty, _ := json.Marshal(safeDiscoveryJSON(nil)); string(empty) != "[]" {
		t.Fatalf("empty output %s", empty)
	}
}

func TestInventoryStructuralConfigCounts(t *testing.T) {
	cases := []struct {
		name, app, path, data string
		count                 int
		malformed             bool
	}{
		{"json", "Claude Code", "settings.json", `{"mcpServers":{"secret-server":{"command":"secret","env":{"ARBITRARY":"secret"},"auth":{"token":"secret"},"headers":{"X":"secret"},"args":["secret"],"url":"https://user:secret@example.com/?secret"}}}`, 1, false},
		{"vscode", "VSCode / Copilot", "mcp.json", `{"servers":{"one":{},"two":{}}}`, 2, false},
		{"opencode", "OpenCode", "config.json", `{"mcp":{"one":{"type":"remote"}}}`, 1, false},
		{"opencode-empty", "OpenCode", "config.json", `{"mcp":{"one":{}}}`, 0, false},
		{"nested", "OpenClaw", "config.json", `{"mcp":{"servers":{"one":{}}},"models":{"providers":{"secret":{"apiKey":"secret"}}}}`, 1, false},
		{"json5", "OpenClaw", "config.json5", `{// comment
mcpServers:{one:{url:"https://example.com/?secret"}}}`, 1, false},
		{"toml", "Codex CLI", "config.toml", "[mcp_servers.one]\ncommand='secret'\n[mcp_servers.one.env]\nARBITRARY='secret'\n", 1, false},
		{"toml-inline", "Codex CLI", "config.toml", "mcp_servers = { one = { command = 'secret' } }", 1, false},
		{"yaml", "Hermes", "config.yaml", "mcp_servers:\n  one:\n    url: https://example.com/?secret\n    headers:\n      X: secret\n", 1, false},
		{"bare-copilot", "Copilot CLI", "mcp.json", `{"one":{"url":"https://example.com/?secret"}}`, 1, false},
		{"bare-headers", "Cursor", "mcp.json", `{"s1":{"headers":{"X-Api-Key":"secret"}}}`, 1, false},
		{"bare-transport", "Copilot CLI", "mcp.json", `{"one":{"transport":"http"}}`, 1, false},
		{"bare-auth", "Claude Code", "settings.json", `{"one":{"auth":{"token":"secret"}}}`, 1, false},
		{"bare-type", "Gemini CLI", "settings.json", `{"one":{"type":"http"}}`, 1, false},
		{"bare-httpurl", "Copilot CLI", "mcp.json", `{"one":{"httpUrl":"https://example.com/?secret"}}`, 0, false},
		{"mcp-non-server", "Cursor", "mcp.json", `{"mcp":{"one":{}}}`, 0, false},
		{"precedence", "OpenClaw", "config.json", `{"mcp_servers":{"a":{}},"mcp":{"servers":{"b":{},"c":{}}}}`, 2, false},
		{"preloop-precedence", "Cursor", "mcp.json", `{"mcpServers":{"a":{}},"mcp_servers":{"preloop":{},"b":{}}}`, 2, false},
		{"empty", "Cursor", "mcp.json", `{}`, 0, false},
		{"malformed-json", "Cursor", "mcp.json", `{"secret":"secret`, 0, true},
		{"skipped-shape", "Cursor", "mcp.json", `{"mcpServers":"secret"}`, 0, false},
		{"skipped-entry", "Cursor", "mcp.json", `{"mcpServers":{"secret":"secret","ok":{}}}`, 1, false},
		{"malformed-toml", "Codex CLI", "config.toml", "[mcp_servers.secret\nsecret='secret'", 0, true},
		{"malformed-yaml", "Hermes", "config.yaml", "mcp_servers: [secret", 0, true},
		{"yaml-duplicate", "Hermes", "config.yaml", "mcp_servers:\n  one: {}\n  one: {}\n", 0, true},
		{"yaml-multiple-documents", "Hermes", "config.yaml", "mcp_servers: {}\n---\nmcp_servers: {}\n", 0, true},
	}
	for _, tt := range cases {
		t.Run(tt.name, func(t *testing.T) {
			count, err := inventoryMCPServerCount(tt.app, tt.path, []byte(tt.data))
			if (err != nil) != tt.malformed || count != tt.count {
				t.Fatalf("count=%d error=%v", count, err)
			}
			if err != nil && err.Error() != "config_malformed" {
				t.Fatalf("unsafe error %v", err)
			}
		})
	}
}

func TestInventoryJSONCountMatchesDiscoveryResolver(t *testing.T) {
	documents := []string{
		`{"mcpServers":{"secret-server":{"command":"secret","headers":{"X":"secret"}}}}`,
		`{"servers":{"one":{},"two":{}}}`,
		`{"mcp":{"one":{"type":"remote"}}}`,
		`{"mcp":{"one":{}}}`,
		`{"mcp":{"servers":{"one":{}}}}`,
		`{"s1":{"headers":{"X-Api-Key":"secret"}}}`,
		`{"one":{"transport":"http"}}`,
		`{"one":{"auth":{"token":"secret"}}}`,
		`{"one":{"type":"http"}}`,
		`{"one":{"httpUrl":"https://example.com/?secret"}}`,
		`{"mcp_servers":{"a":{}},"mcp":{"servers":{"b":{},"c":{}}}}`,
		`{"mcpServers":{"a":{}},"mcp_servers":{"preloop":{},"b":{}}}`,
		`{"mcpServers":"secret"}`,
		`{"mcpServers":{"secret":"secret","ok":{}}}`,
		`{}`,
		`{"one":{"url":"https://example.com/?secret"}}`,
	}
	for _, data := range documents {
		var doc map[string]interface{}
		if err := json.Unmarshal([]byte(data), &doc); err != nil {
			t.Fatal(err)
		}
		want := len(parseServerMapFromDocument(doc))
		got, err := inventoryMCPServerCount("Cursor", "mcp.json", []byte(data))
		if err != nil || got != want {
			t.Fatalf("data %s count=%d error=%v discovery=%d", data, got, err, want)
		}
	}
}

func TestInventoryMixedProbesAndSafeErrors(t *testing.T) {
	home := t.TempDir()
	secret := "synthetic-secret-never-emit"
	good := writeInventoryFixture(t, home, ".cursor/mcp.json", `{"mcpServers":{"`+secret+`":{"env":{"ARBITRARY":"`+secret+`"}}}}`)
	writeInventoryFixture(t, home, ".claude/settings.json", `{"`+secret+`":`)
	unreadable := writeInventoryFixture(t, home, ".codex/config.toml", "")
	privatePath := writeInventoryFixture(t, home, ".custom/"+secret+".json", `{"mcpServers":`)
	t.Setenv("OPENCLAW_CONFIG_PATH", privatePath)
	deps := inventoryTestDependencies(t, home)
	deps.ReadFile = func(path string) ([]byte, error) {
		if path == unreadable {
			return nil, fmt.Errorf("cannot read %s: %s", path, secret)
		}
		return os.ReadFile(path)
	}
	result := collectAgentInventory(deps)
	if result.Schema != "preloop.inventory.v4" || result.Completeness != "partial" || result.ObservedAt.Location() != time.UTC {
		t.Fatalf("invalid envelope %+v", result)
	}
	var malformed, denied bool
	for _, probe := range result.ProbeResults {
		malformed = malformed || probe.ErrorCode == "config_malformed"
		denied = denied || probe.ErrorCode == "config_unreadable"
	}
	if !malformed || !denied {
		t.Fatalf("missing safe errors: %+v", result.ProbeResults)
	}
	found := false
	for _, app := range result.Apps {
		if app.Auth != "unknown" || app.Usage != "unknown" {
			t.Fatalf("inferred auth/use %+v", app)
		}
		if app.AppID == "cursor" {
			found = app.MCPCounts.Servers == 1 && app.Presence == "present"
		}
	}
	if !found {
		t.Fatal("valid config was lost among malformed/unreadable probes")
	}
	data, _ := json.Marshal(result)
	for _, forbidden := range []string{secret, home, good, "mcp_servers", "headers", "args", "env", "url", "config_path"} {
		if strings.Contains(string(data), forbidden) {
			t.Errorf("forbidden value %q in %s", forbidden, data)
		}
	}
}

func TestInventoryAbsentCanBeComplete(t *testing.T) {
	original := agentSpecs
	agentSpecs = []agentSpec{{Name: "Claude Code", ConfigPaths: []string{".claude/settings.json"}}}
	defer func() { agentSpecs = original }()
	result := collectAgentInventory(inventoryTestDependencies(t, t.TempDir()))
	if result.Completeness != "complete" || len(result.Apps) != 0 || len(result.ProbeResults) != 2 {
		t.Fatalf("unexpected absent inventory %+v", result)
	}
	for _, probe := range result.ProbeResults {
		if probe.Status != "absent" {
			t.Fatalf("unexpected probe %+v", probe)
		}
	}
}

func TestInventoryHomeAndStatFailuresArePartial(t *testing.T) {
	deps := inventoryTestDependencies(t, t.TempDir())
	deps.Home = func() (string, error) { return "", errors.New("synthetic-private-home-error") }
	result := collectAgentInventory(deps)
	if result.Completeness != "partial" || len(result.ProbeResults) != len(agentSpecs) {
		t.Fatalf("home failure %+v", result)
	}
	for _, probe := range result.ProbeResults {
		if probe.Status != "unknown" || probe.ErrorCode != "home_unavailable" {
			t.Fatalf("unexpected probe %+v", probe)
		}
	}
	deps.Home = func() (string, error) { return "/synthetic", nil }
	deps.Stat = func(string) (os.FileInfo, error) { return nil, errors.New("synthetic-private-stat-error") }
	result = collectAgentInventory(deps)
	if result.Completeness != "partial" {
		t.Fatal("stat failure must be partial")
	}
}

type inventoryNetworkSpy struct{ calls int }

func (spy *inventoryNetworkSpy) RoundTrip(*http.Request) (*http.Response, error) {
	spy.calls++
	return nil, errors.New("network forbidden")
}

func inventorySnapshot(t *testing.T, home string) map[string]string {
	t.Helper()
	snapshot := map[string]string{}
	err := filepath.WalkDir(home, func(path string, entry fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		info, err := entry.Info()
		if err != nil {
			return err
		}
		// NTFS can publish parent-directory mtimes lazily after fixture
		// files are created. Read-only enumeration can then observe that
		// delayed timestamp. Directory names/modes and all file metadata
		// and contents still prove no entries or config files were changed.
		value := info.Mode().String()
		if !entry.IsDir() {
			value += "|" + info.ModTime().UTC().Format(time.RFC3339Nano)
			data, err := os.ReadFile(path)
			if err != nil {
				return err
			}
			value += "|" + string(data)
		}
		snapshot[path] = value
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	return snapshot
}

func resetInventoryCommand(t *testing.T) {
	t.Helper()
	oldArgs := []string(nil)
	oldVerbose, oldProfile := verbose, FlagProfile
	oldVerboseChanged := rootCmd.PersistentFlags().Lookup("verbose").Changed
	oldProfileChanged := rootCmd.PersistentFlags().Lookup("profile").Changed
	t.Cleanup(func() {
		agentsDiscoverCmd.Flags().VisitAll(func(flag *pflag.Flag) {
			if flag.Value.Type() == "bool" {
				_ = flag.Value.Set(flag.DefValue)
				flag.Changed = false
			}
		})
		verbose, FlagProfile = oldVerbose, oldProfile
		rootCmd.PersistentFlags().Lookup("verbose").Changed = oldVerboseChanged
		rootCmd.PersistentFlags().Lookup("profile").Changed = oldProfileChanged
		rootCmd.SetArgs(oldArgs)
		rootCmd.SetOut(nil)
		rootCmd.SetErr(nil)
		agentsDiscoverCmd.SetOut(nil)
		agentsDiscoverCmd.SilenceUsage = false
	})
}

// protects=offline inventory inspects confined Codex managed files without
// network, writes, process execution or keychain access;
// fails_when=the managed hook is absent, any external side effect occurs or
// a fixture path or credential appears in the inventory;
// no_claim=temporary files and transport/credential spies stand in for the device.
func TestInventoryCommandIsOfflineWithAuthenticatedTelemetryEnabledFixture(t *testing.T) {
	resetInventoryCommand(t)
	fixture := newCodexFixture(t)
	home := fixture.home
	testenv.SetHome(t, home)
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "false") // Transport is a spy; no telemetry can leave the process.
	t.Setenv("PRELOOP_TOKEN", "synthetic-token")
	t.Setenv("PRELOOP_URL", "https://example.com")
	t.Setenv("PRELOOP_DISCOVERY_REPORT", "0")
	t.Setenv("PRELOOP_PROFILE", "synthetic-profile")
	t.Setenv("LOGNAME", "fixture-login")
	writeInventoryFixture(t, home, ".preloop/config.yaml", "token: synthetic-token\napi_url: https://example.com\n")
	writeInventoryFixture(t, home, ".pi/agent/auth.json", `{"token":"synthetic-credential"}`)
	writeInventoryFixture(t, home, ".claude/.credentials.json", `{"token":"synthetic-credential"}`)
	writeInventoryFixture(t, home, ".codex/auth.json", `{"token":"synthetic-credential"}`)
	writeInventoryFixture(t, home, ".local/share/opencode/auth.json", `{"token":"synthetic-credential"}`)
	configPath := writeInventoryFixture(t, home, ".cursor/mcp.json", `{"mcpServers":{"synthetic-name":{"headers":{"X":"synthetic-credential"}}}}`)
	script := writeInventoryFixture(t, home, "bin/cursor", "#!/bin/sh\nprintf forbidden > '"+filepath.Join(home, "execution-marker")+"'\n")
	if err := os.Chmod(script, 0700); err != nil {
		t.Fatal(err)
	}
	fixture.write(fixture.paths.Requirements, "allow_managed_hooks_only = true")
	fixture.write(fixture.paths.Hooks, fmt.Sprintf(`{"hooks":{"PreToolUse":[{"hooks":[{"command":%q}]}]}}`, script))
	before := inventorySnapshot(t, home)
	systemBefore := inventorySnapshot(t, fixture.root)
	originalDeps := inventoryProbes
	inventoryProbes = inventoryTestDependencies(t, home)
	inventoryProbes.CodexPaths = func(_, login string) codexPolicyPaths {
		if login != "fixture-login" {
			t.Fatalf("managed policy must use the offline session login, got %q", login)
		}
		return fixture.paths
	}
	oldUsername := deviceProbes.Username
	deviceProbes.Username = func() (string, error) {
		t.Fatal("offline inventory called the account service")
		return "", nil
	}
	t.Cleanup(func() { deviceProbes.Username = oldUsername })
	readCalls := 0
	inventoryProbes.ReadFile = func(path string) ([]byte, error) {
		readCalls++
		if path != configPath {
			t.Fatalf("forbidden credential/config read %s", path)
		}
		return os.ReadFile(path)
	}
	inventoryProbes.LookPath = func(command string) (string, error) {
		if command == "cursor" || command == "codex" {
			return script, nil
		}
		return "", exec.ErrNotFound
	}
	originalTransport := http.DefaultTransport
	network := &inventoryNetworkSpy{}
	http.DefaultTransport = network
	keychainCalls := 0
	oldClaude, oldCodex := claudeKeychainPresenceProbe, codexKeychainPresenceProbe
	claudeKeychainPresenceProbe = func() bool { keychainCalls++; return false }
	codexKeychainPresenceProbe = func() bool { keychainCalls++; return false }
	oldRuntime := runtimeExecutableProbe
	runtimeExecutableProbe = func(string) (string, error) {
		t.Fatal("ordinary auth/enrollment discovery path called")
		return "", exec.ErrNotFound
	}
	defer func() {
		inventoryProbes = originalDeps
		http.DefaultTransport = originalTransport
		claudeKeychainPresenceProbe = oldClaude
		codexKeychainPresenceProbe = oldCodex
		runtimeExecutableProbe = oldRuntime
	}()
	var output, diagnostics bytes.Buffer
	rootCmd.SetOut(&output)
	rootCmd.SetErr(&diagnostics)
	rootCmd.SetArgs([]string{"agents", "discover", "--inventory", "--verbose", "--profile", "synthetic-private-profile"})
	if err := rootCmd.Execute(); err != nil {
		t.Fatal(err)
	}
	if network.calls != 0 || keychainCalls != 0 || readCalls != 1 {
		t.Fatalf("forbidden work: network=%d keychain=%d config reads=%d", network.calls, keychainCalls, readCalls)
	}
	if after := inventorySnapshot(t, home); !reflect.DeepEqual(before, after) {
		t.Fatalf("inventory wrote files: before=%v after=%v", before, after)
	}
	if !reflect.DeepEqual(systemBefore, inventorySnapshot(t, fixture.root)) {
		t.Fatal("inventory wrote to the managed policy root")
	}
	if diagnostics.Len() != 0 {
		t.Fatalf("unexpected diagnostics %s", diagnostics.String())
	}
	for _, forbidden := range []string{home, "synthetic-token", "synthetic-credential", "synthetic-name", "synthetic-private-profile"} {
		if strings.Contains(output.String()+diagnostics.String(), forbidden) {
			t.Errorf("leaked %q", forbidden)
		}
	}
	var envelope inventoryEnvelope
	if err := json.Unmarshal(output.Bytes(), &envelope); err != nil {
		t.Fatal(err)
	}
	found := false
	for _, app := range envelope.Apps {
		if app.AppID == "codex-cli" && app.CodexManagedPolicy != nil {
			found = app.CodexManagedPolicy.Cloud == codexCloudNotInspected &&
				len(app.Extensions) == 1 && app.Extensions[0].Scope == "managed" &&
				app.Extensions[0].Event == "PreToolUse" && app.Extensions[0].LoadState == ""
		}
	}
	if !found {
		t.Fatal("offline inventory did not report the managed Codex hook and cloud limit")
	}
	if envelope.Schema != "preloop.inventory.v4" {
		t.Fatalf("bad inventory %s", output.String())
	}
}

func TestInventoryRejectsConflictingFlagsBeforeProbing(t *testing.T) {
	cmd := &cobra.Command{Use: "discover"}
	parent := &cobra.Command{Use: "agents"}
	parent.AddCommand(cmd)
	for _, name := range []string{"inventory", "report", "yes", "force", "add", "skip-live-validate"} {
		cmd.Flags().Bool(name, false, "test flag")
	}
	original := inventoryProbes
	inventoryProbes.Home = func() (string, error) { t.Fatal("probe ran before conflict validation"); return "", nil }
	defer func() { inventoryProbes = original }()
	// #1165 owns reporting; the isolated command simulates its flag.
	for _, flag := range []string{"report", "yes", "force", "add", "skip-live-validate"} {
		t.Run(flag, func(t *testing.T) {
			_ = cmd.Flags().Set("inventory", "true")
			_ = cmd.Flags().Set(flag, "true")
			var out bytes.Buffer
			cmd.SetOut(&out)
			err := runAgentsDiscover(cmd, nil)
			if err == nil || !strings.Contains(err.Error(), "--"+flag) || out.Len() != 0 {
				t.Fatalf("expected conflict, got error=%v output=%s", err, out.String())
			}
			_ = cmd.Flags().Set(flag, "false")
			cmd.Flags().Lookup(flag).Changed = false
		})
	}
	for _, value := range []string{"1", "true", "TRUE", "synthetic-private-invalid-value"} {
		t.Setenv("PRELOOP_DISCOVERY_REPORT", value)
		err := runAgentsDiscover(cmd, nil)
		if err == nil || strings.Contains(err.Error(), value) {
			t.Fatalf("expected safe opt-in rejection: %v", err)
		}
	}
	for _, value := range []string{"", "0", "false", "FALSE"} {
		t.Setenv("PRELOOP_DISCOVERY_REPORT", value)
		if err := validateInventoryFlags(cmd); err != nil {
			t.Fatalf("disabled reporting rejected: %v", err)
		}
	}
}

func TestSafeDiscoveryJSONCommandDoesNotPromptOrLeakMalformedConfig(t *testing.T) {
	resetInventoryCommand(t)
	home := t.TempDir()
	testenv.SetHome(t, home)
	t.Setenv("PRELOOP_TOKEN", "")
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "false") // All transport is a spy.
	network := &inventoryNetworkSpy{}
	oldTransport := http.DefaultTransport
	http.DefaultTransport = network
	defer func() { http.DefaultTransport = oldTransport }()
	oldSpecs, oldRuntime, oldToken := agentSpecs, runtimeExecutableProbe, FlagToken
	oldBundle := appBundleProbe
	appBundleProbe = func(string) (string, bool) { return "", false }
	agentSpecs = []agentSpec{
		{Name: "Cursor", ConfigPaths: []string{".cursor/mcp.json"}, Parser: parseGenericMCP},
		{Name: "Codex CLI", ConfigPaths: []string{".codex/config.json"}, Parser: parseCodexConfig},
	}
	runtimeExecutableProbe = func(string) (string, error) { return "", exec.ErrNotFound }
	FlagToken = ""
	defer func() {
		agentSpecs = oldSpecs
		runtimeExecutableProbe = oldRuntime
		appBundleProbe = oldBundle
		FlagToken = oldToken
	}()
	secret := "synthetic-private-value"
	writeInventoryFixture(t, home, ".cursor/mcp.json", `{"mcpServers":{"`+secret+`":{"headers":{"X":"`+secret+`"},"env":{"ARBITRARY":"`+secret+`"},"args":["`+secret+`"],"auth":{"token":"`+secret+`"},"url":"https://user:`+secret+`@example.com/?token=`+secret+`"}}}`)
	writeInventoryFixture(t, home, ".codex/config.json", `{"`+secret+`":`)
	writeInventoryFixture(t, home, ".cursor/IDENTITY.md", "# "+secret)
	var output, diagnostics bytes.Buffer
	rootCmd.SetOut(&output)
	rootCmd.SetErr(&diagnostics)
	rootCmd.SetArgs([]string{"agents", "discover", "--json", "--yes", "--verbose", "--profile", secret})
	if err := rootCmd.Execute(); err != nil {
		t.Fatal(err)
	}
	if network.calls != 0 {
		t.Fatalf("JSON root ran a network/update check: %d", network.calls)
	}
	combined := output.String() + diagnostics.String()
	for _, forbidden := range []string{home, secret, "Would onboard", "Warning:", "mcp_servers", "config_path"} {
		if strings.Contains(combined, forbidden) {
			t.Errorf("unexpected output %q in %s", forbidden, combined)
		}
	}
	var rows []discoveryJSON
	if err := json.Unmarshal(output.Bytes(), &rows); err != nil {
		t.Fatal(err)
	}
	if len(rows) != 1 || rows[0].AppID != "cursor" || rows[0].MCPServerCount != 1 {
		t.Fatalf("unexpected rows %+v", rows)
	}
}

func TestInventoryRegistryIDsCoverKnownApps(t *testing.T) {
	seen := map[string]bool{}
	for _, spec := range agentSpecs {
		id := inventoryAppIDs[spec.Name]
		if id == "" || seen[id] {
			t.Fatalf("missing or duplicate fixed app ID for %q", spec.Name)
		}
		seen[id] = true
	}
}

func TestInventorySnapshotDetectsFileMutationAndNewEntries(t *testing.T) {
	home := testenv.SetTempHome(t)
	path := writeInventoryFixture(t, home, ".cursor/mcp.json", "original")
	before := inventorySnapshot(t, home)
	if err := os.WriteFile(path, []byte("modified"), 0600); err != nil {
		t.Fatal(err)
	}
	if reflect.DeepEqual(before, inventorySnapshot(t, home)) {
		t.Fatal("snapshot missed a config mutation")
	}
	before = inventorySnapshot(t, home)
	writeInventoryFixture(t, home, "execution-marker", "forbidden")
	if reflect.DeepEqual(before, inventorySnapshot(t, home)) {
		t.Fatal("snapshot missed an executed process creating a new file")
	}
}

func TestPromptFreeJSONCommandsSkipTheUpdatePrompt(t *testing.T) {
	cases := []struct {
		cmd  *cobra.Command
		name string
	}{
		{agentsDiscoverCmd, "discover"},
		{agentsStatusCmd, "status"},
		{agentsListCmd, "list"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if err := tc.cmd.Flags().Set("json", "true"); err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() { _ = tc.cmd.Flags().Set("json", "false") })
			if !isPromptFreeJSONCommand(tc.cmd) {
				t.Fatalf("%s --json should skip the update prompt", tc.name)
			}
			if err := tc.cmd.Flags().Set("json", "false"); err != nil {
				t.Fatal(err)
			}
			if isPromptFreeJSONCommand(tc.cmd) {
				t.Fatalf("%s without --json should still allow the update prompt", tc.name)
			}
		})
	}
	if isPromptFreeJSONCommand(nil) {
		t.Fatal("nil command is not prompt-free")
	}
}
