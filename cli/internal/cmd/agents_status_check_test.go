package cmd

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
)

const statusCheckOverlay = `{"allowManagedHooksOnly":true,"deniedMcpServers":[{"serverName":"example-denied"}]}`

// statusCheckHost is a Claude Code home onboarded at the native level with
// the hook bundle and the extension overlay in managed settings, the way
// examples/claude-team-compose bakes them into the image.
type statusCheckHost struct {
	agent   AgentConfig
	state   *localEnrollmentState
	overlay string
	deps    statusCheckDeps
}

func newStatusCheckHost(t *testing.T) *statusCheckHost {
	t.Helper()
	home := t.TempDir()
	testenv.SetHome(t, home)
	t.Setenv("CLAUDE_CONFIG_DIR", "")
	t.Setenv("CLAUDE_CODE_SIMPLE", "")
	t.Setenv("ANTHROPIC_BASE_URL", "")
	dir := pointManagedSettings(t)
	if err := os.WriteFile(filepath.Join(dir, "managed-settings.json"), []byte(managedHookBundleJSON), 0o644); err != nil {
		t.Fatal(err)
	}
	overlay := filepath.Join(dir, "managed-settings.d", extensionArtifact)
	previous := enforcementTargetOverride
	enforcementTargetOverride = overlay
	t.Cleanup(func() { enforcementTargetOverride = previous })
	if err := os.MkdirAll(filepath.Dir(overlay), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(overlay, []byte(statusCheckOverlay), 0o644); err != nil {
		t.Fatal(err)
	}
	agent := AgentConfig{Name: "Claude Code", ConfigPath: filepath.Join(home, ".claude", "settings.json")}
	if err := installApprovalHooks(agent, "http://127.0.0.1:1", "agt_synthetic", nil); err != nil {
		t.Fatal(err)
	}
	writeJSONFile(t, filepath.Join(home, ".claude.json"), `{"mcpServers":{"preloop":{"type":"http","url":"https://preloop.example.com/mcp/v1","headers":{"Authorization":"Bearer agt_synthetic"}}}}`)
	hash := sha256Hex(statusCheckOverlay)
	body := statusCheckOverlay
	host := &statusCheckHost{agent: agent, state: &localEnrollmentState{Level: "native", ModelRoutingDisabled: true}, overlay: overlay}
	host.deps = statusCheckDeps{
		probeMCP: func(endpoint, token string) (int, error) {
			if endpoint != "https://preloop.example.com/mcp/v1" || token != "agt_synthetic" {
				return 0, errors.New("unexpected endpoint or key")
			}
			return 3, nil
		},
		overlay: func() (*deviceOverlay, error) {
			return &deviceOverlay{Action: "write", SettingsJSON: &body, PolicyRevisionHash: &hash}, nil
		},
	}
	return host
}

func writeJSONFile(t *testing.T, path, body string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
}

func checkByName(t *testing.T, result agentStatusChecks, name string) statusCheck {
	t.Helper()
	for _, check := range result.Checks {
		if check.Name == name {
			return check
		}
	}
	t.Fatalf("no %s check in %+v", name, result.Checks)
	return statusCheck{}
}

// protects=the healthy Compose role reports every control in force;
// fails_when=any check is not ok/off, routing is not reported off for a
// subscription-preserving setup, or the hook location is not named;
// no_claim=the MCP and overlay requests are stand-ins; the rig runs them.
func TestStatusCheckHealthyManagedRole(t *testing.T) {
	host := newStatusCheckHost(t)
	result := checkAgentStatus(host.agent, host.state, host.deps)
	if result.failed() != 0 {
		t.Fatalf("a healthy role fails: %+v", result.Checks)
	}
	want := map[string]string{"hooks": checkOK, "mcp": checkOK, "overlay": checkOK, "routing": checkOff}
	for name, state := range want {
		if got := checkByName(t, result, name); got.State != state {
			t.Errorf("%s = %s (%s), want %s", name, got.State, got.Detail, state)
		}
	}
	if hooks := checkByName(t, result, "hooks"); !strings.Contains(hooks.Detail, "managed ") {
		t.Errorf("the managed hook source is not named: %s", hooks.Detail)
	}
}

// protects=each control that is not in force fails the check;
// fails_when=a missing hook, a user hook under allowManagedHooksOnly, a
// missing credential, an MCP connection error, a stale or missing overlay,
// or routing that no longer points at the gateway is reported as anything
// but fail; no_claim=Claude Code's own loading of these files.
func TestStatusCheckFailsWhatIsNotInForce(t *testing.T) {
	cases := []struct {
		name   string
		check  string
		break_ func(t *testing.T, host *statusCheckHost)
	}{
		{"managed hook removed", "hooks", func(t *testing.T, host *statusCheckHost) {
			_ = os.Remove(claudeManagedSettingsPath())
		}},
		{"user hook ignored under managed-only", "hooks", func(t *testing.T, host *statusCheckHost) {
			_ = os.Remove(claudeManagedSettingsPath())
			home, _ := os.UserHomeDir()
			writeJSONFile(t, filepath.Join(home, ".claude", "settings.json"), managedHookBundleJSON)
			writeJSONFile(t, filepath.Join(filepath.Dir(host.overlay), "60-hooks-only.json"), `{"allowManagedHooksOnly":true}`)
		}},
		{"hook credential missing", "hooks", func(t *testing.T, host *statusCheckHost) {
			dir, _ := permissionHookAgentsDir()
			_ = os.RemoveAll(dir)
			home, _ := os.UserHomeDir()
			_ = os.Remove(filepath.Join(home, ".claude.json"))
		}},
		{"mcp unreachable", "mcp", func(t *testing.T, host *statusCheckHost) {
			host.deps.probeMCP = func(string, string) (int, error) { return 0, errors.New("connection refused") }
		}},
		{"overlay not delivered", "overlay", func(t *testing.T, host *statusCheckHost) {
			_ = os.Remove(host.overlay)
		}},
		{"overlay stale", "overlay", func(t *testing.T, host *statusCheckHost) {
			writeJSONFile(t, host.overlay, `{"disableSideloadFlags":true}`)
		}},
		{"overlay unusable", "overlay", func(t *testing.T, host *statusCheckHost) {
			writeJSONFile(t, host.overlay, `{"permissions":{}}`)
		}},
		{"routing lost", "routing", func(t *testing.T, host *statusCheckHost) {
			host.state.Level = "spend"
			host.state.ModelRoutingDisabled = false
		}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			host := newStatusCheckHost(t)
			tc.break_(t, host)
			result := checkAgentStatus(host.agent, host.state, host.deps)
			if got := checkByName(t, result, tc.check); got.State != checkFail {
				t.Fatalf("%s = %s (%s), want fail", tc.check, got.State, got.Detail)
			}
			if result.failed() == 0 {
				t.Fatal("the result does not count the failure")
			}
		})
	}
}

// protects=controls a setup did not ask for are off, not failures;
// fails_when=a tools-level agent fails on hooks, an account without
// enforcement fails on the overlay, or an agent never onboarded passes;
// no_claim=other agents' hook files.
func TestStatusCheckOffIsNotFailure(t *testing.T) {
	host := newStatusCheckHost(t)
	_ = os.Remove(claudeManagedSettingsPath())
	dir, _ := permissionHookAgentsDir()
	_ = os.RemoveAll(dir)
	_ = os.Remove(host.overlay)
	host.state.Level = "tools"
	host.deps.overlay = func() (*deviceOverlay, error) { return &deviceOverlay{Action: "remove"}, nil }
	home, _ := os.UserHomeDir()
	writeJSONFile(t, filepath.Join(home, ".claude.json"), `{"mcpServers":{"preloop":{"type":"http","url":"https://preloop.example.com/mcp/v1","headers":{"Authorization":"Bearer agt_synthetic"}}}}`)
	result := checkAgentStatus(host.agent, host.state, host.deps)
	if result.failed() != 0 {
		t.Fatalf("controls outside this setup fail: %+v", result.Checks)
	}
	for _, name := range []string{"hooks", "overlay", "routing"} {
		if got := checkByName(t, result, name); got.State != checkOff {
			t.Errorf("%s = %s (%s), want off", name, got.State, got.Detail)
		}
	}
	if never := checkAgentStatus(host.agent, nil, host.deps); never.failed() != 1 {
		t.Fatalf("an agent never onboarded here passes: %+v", never.Checks)
	}
}

// protects=routing on is reported with the gateway it uses; fails_when=a
// setup routed through the gateway is not ok; no_claim=a real request.
func TestStatusCheckRoutingOn(t *testing.T) {
	host := newStatusCheckHost(t)
	host.state.Level = "spend"
	host.state.ModelRoutingDisabled = false
	writeJSONFile(t, host.agent.ConfigPath, `{"env":{"ANTHROPIC_BASE_URL":"https://preloop.example.com/anthropic"}}`)
	if got := checkByName(t, checkAgentStatus(host.agent, host.state, host.deps), "routing"); got.State != checkOK || !strings.Contains(got.Detail, "https://preloop.example.com/anthropic") {
		t.Fatalf("routing = %s (%s)", got.State, got.Detail)
	}
}

// protects=a truthy CLAUDE_CODE_SIMPLE, from the environment or a settings
// file, fails the hooks check, and a falsy one does not; fails_when=the
// settings-file value passes or CLAUDE_CODE_SIMPLE=0 fails; no_claim=Claude
// Code's own parsing of the value.
func TestStatusCheckClaudeSimpleMode(t *testing.T) {
	host := newStatusCheckHost(t)
	t.Setenv("CLAUDE_CODE_SIMPLE", "0")
	if got := checkByName(t, checkAgentStatus(host.agent, host.state, host.deps), "hooks"); got.State != checkOK {
		t.Fatalf("CLAUDE_CODE_SIMPLE=0 fails: %s", got.Detail)
	}
	writeJSONFile(t, host.agent.ConfigPath, `{"env":{"CLAUDE_CODE_SIMPLE":"1"}}`)
	got := checkByName(t, checkAgentStatus(host.agent, host.state, host.deps), "hooks")
	if got.State != checkFail || !strings.Contains(got.Detail, host.agent.ConfigPath) {
		t.Fatalf("CLAUDE_CODE_SIMPLE in settings.json = %s (%s)", got.State, got.Detail)
	}
	t.Setenv("CLAUDE_CODE_SIMPLE", "true")
	writeJSONFile(t, host.agent.ConfigPath, `{}`)
	if got := checkByName(t, checkAgentStatus(host.agent, host.state, host.deps), "hooks"); got.State != checkFail {
		t.Fatalf("CLAUDE_CODE_SIMPLE=true in the environment = %s", got.State)
	}
}

// protects=routing uses the legacy level rule and does not call an
// unchecked non-Claude route ok; fails_when=an enrollment with no recorded
// level and routing on reports off, or a routed Codex CLI reports ok;
// no_claim=the per-agent gateway configuration.
func TestStatusCheckRoutingLegacyAndUnchecked(t *testing.T) {
	host := newStatusCheckHost(t)
	legacy := &localEnrollmentState{}
	if got := checkAgentRouting(host.agent, legacy); got.State != checkFail {
		t.Fatalf("a legacy routed enrollment without the gateway URL = %s (%s)", got.State, got.Detail)
	}
	codex := AgentConfig{Name: "Codex CLI", ConfigPath: filepath.Join(t.TempDir(), "config.toml")}
	if got := checkAgentRouting(codex, &localEnrollmentState{Level: "spend"}); got.State != checkWarn {
		t.Fatalf("an unchecked Codex route = %s", got.State)
	}
}

// protects=a command-hook config counts only the approval command;
// fails_when=a file holding only session hooks is reported as the approval
// hook, or the approval command is missed; no_claim=plugin-based agents,
// which use their own helpers.
func TestAgentApprovalHookLocationIgnoresSessionHooks(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	agent := AgentConfig{Name: "Cursor", ConfigPath: filepath.Join(home, ".cursor", "mcp.json")}
	path, err := approvalHookConfigPath(permissionSourceCursor)
	if err != nil {
		t.Fatal(err)
	}
	writeJSONFile(t, path, `{"hooks":{"sessionStart":[{"command":"preloop agents permission-hook session --source cursor"}]}}`)
	if got := agentApprovalHookLocation(agent, permissionSourceCursor); got != "" {
		t.Fatalf("session hooks counted as the approval hook: %q", got)
	}
	writeJSONFile(t, path, `{"hooks":{"sessionStart":[{"command":"preloop agents permission-hook session --source cursor"}],"preToolUse":[{"command":"preloop agents permission-hook --source cursor"}]}}`)
	if got := agentApprovalHookLocation(agent, permissionSourceCursor); got != path {
		t.Fatalf("approval hook not found: %q", got)
	}
}

// protects=a project's .claude settings that turn hooks off fail the
// check; fails_when=CLAUDE_CODE_SIMPLE in ./.claude/settings.local.json
// passes; no_claim=other project roots.
func TestStatusCheckClaudeSimpleModeInProject(t *testing.T) {
	host := newStatusCheckHost(t)
	project := t.TempDir()
	t.Chdir(project)
	writeJSONFile(t, filepath.Join(project, ".claude", "settings.local.json"), `{"env":{"CLAUDE_CODE_SIMPLE":"yes"}}`)
	if got := checkByName(t, checkAgentStatus(host.agent, host.state, host.deps), "hooks"); got.State != checkFail {
		t.Fatalf("project CLAUDE_CODE_SIMPLE = %s (%s)", got.State, got.Detail)
	}
}

// protects=plugin-based agents are not failed for a hook credential they
// never use; fails_when=an agent without a location helper (Pi) fails, or
// OpenCode at native without its plugin passes; no_claim=installed plugins.
func TestStatusCheckPluginAgents(t *testing.T) {
	testenv.SetHome(t, t.TempDir())
	pi := AgentConfig{Name: "Pi", ConfigPath: filepath.Join(t.TempDir(), "settings.json")}
	if got := checkAgentHooks(pi, &localEnrollmentState{Level: "native"}); got.State == checkFail {
		t.Fatalf("Pi hooks fail: %s", got.Detail)
	}
	opencode := AgentConfig{Name: "OpenCode", ConfigPath: filepath.Join(t.TempDir(), "opencode.json")}
	if permissionSourceForAgent(opencode) != permissionSourceOpenCode {
		t.Skip("OpenCode source not resolved from this config path")
	}
	if got := checkAgentHooks(opencode, &localEnrollmentState{Level: "native"}); got.State != checkFail {
		t.Fatalf("OpenCode without its plugin = %s (%s)", got.State, got.Detail)
	}
}
