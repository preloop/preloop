package cmd

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
)

// pointManagedSettings isolates the managed settings path in a temp dir and
// returns that dir (managed-settings.json and managed-settings.d live there).
func pointManagedSettings(t *testing.T) string {
	t.Helper()
	dir := t.TempDir()
	previous := claudeManagedSettingsPath
	claudeManagedSettingsPath = func() string { return filepath.Join(dir, "managed-settings.json") }
	t.Cleanup(func() { claudeManagedSettingsPath = previous })
	return dir
}

// managedHookBundleJSON is the managed-settings.json that
// `preloop agents managed-config claude-code` renders for an image, so the
// detection is tested against the real bundle (which names the source
// claude-code, not claude_code).
var managedHookBundleJSON = func() string {
	files, err := renderClaudeManagedBundle("linux", "/usr/local/bin/preloop", 300)
	if err != nil {
		panic(err)
	}
	return string(files[0].data)
}()

// protects=a managed hook bundle in managed-settings.json or a
// managed-settings.d drop-in is recognised; fails_when=either location is
// missed or a drop-in without the hook is reported; no_claim=Claude Code's
// own precedence between managed sources.
func TestClaudeManagedApprovalHookPathFindsBundleAndDropIn(t *testing.T) {
	dir := pointManagedSettings(t)
	if got := claudeManagedApprovalHookPath(); got != "" {
		t.Fatalf("no managed settings, got %q", got)
	}
	dropIns := filepath.Join(dir, "managed-settings.d")
	if err := os.MkdirAll(dropIns, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dropIns, "50-preloop-extensions.json"), []byte(`{"deniedMcpServers":[]}`), 0o644); err != nil {
		t.Fatal(err)
	}
	if got := claudeManagedApprovalHookPath(); got != "" {
		t.Fatalf("a drop-in without the hook counted, got %q", got)
	}
	hookFile := filepath.Join(dropIns, "10-preloop-hooks.json")
	if err := os.WriteFile(hookFile, []byte(managedHookBundleJSON), 0o644); err != nil {
		t.Fatal(err)
	}
	if got := claudeManagedApprovalHookPath(); got != hookFile {
		t.Fatalf("drop-in hook: got %q, want %q", got, hookFile)
	}
	if !claudeApprovalHookInstalled() {
		t.Fatal("claudeApprovalHookInstalled misses the managed drop-in")
	}
}

// protects=with the Preloop hook already in managed settings, onboarding
// writes only the hook credential and leaves user settings alone, so a
// read-only settings.json needs no manual step and tool calls are not gated
// twice; fails_when=user settings gain a PreToolUse hook or the credential
// is not written; no_claim=Claude Code loading the managed file.
func TestInstallApprovalHooksDefersToManagedHook(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	dir := pointManagedSettings(t)
	if err := os.WriteFile(filepath.Join(dir, "managed-settings.json"), []byte(managedHookBundleJSON), 0o644); err != nil {
		t.Fatal(err)
	}
	agent := AgentConfig{Name: "Claude Code", ConfigPath: filepath.Join(home, ".claude", "settings.json")}
	var out bytes.Buffer
	if err := installApprovalHooks(agent, "http://127.0.0.1:1", "agt_synthetic", &out); err != nil {
		t.Fatal(err)
	}
	path, err := approvalHookConfigPath(permissionSourceClaudeCode)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatalf("user settings were written although a managed hook exists: %v", err)
	}
	creds, err := loadPermissionHookCredentials(permissionSourceClaudeCode)
	if err != nil || len(creds) != 1 {
		t.Fatalf("hook credential not written: %v %v", creds, err)
	}
	if !strings.Contains(out.String(), "managed settings") {
		t.Errorf("the deferral is not explained: %q", out.String())
	}
	for _, unwanted := range []string{"Mobile approvals: installed", "Operator notes: SessionStart"} {
		if strings.Contains(out.String(), unwanted) {
			t.Errorf("reports hooks it did not install (%q): %q", unwanted, out.String())
		}
	}
}

// protects=the Compose path: an image owner baked the Preloop hook into
// managed settings and settings.json is read-only, so native onboarding
// finishes with no manual step and leaves settings.json as it was;
// fails_when=a manual step is handed over, the run exits non-zero or the
// settings file changes; no_claim=a chmod stands in for the read-only bind
// mount; the sandbox rig and examples/claude-team-compose run the real one.
func TestNativeOnboardingWithManagedHookNeedsNoManualStep(t *testing.T) {
	skipIfRootOrWindows(t)
	f := newReadOnlySettingsFixture(t)
	f.home.agent.RuntimeState = string(agentRuntimeStatePresent)
	dir := pointManagedSettings(t)
	if err := os.WriteFile(filepath.Join(dir, "managed-settings.json"), []byte(managedHookBundleJSON), 0o644); err != nil {
		t.Fatal(err)
	}
	before, err := os.ReadFile(f.home.agent.ConfigPath)
	if err != nil {
		t.Fatal(err)
	}
	sel := testSelection("native")
	sel.AgentControl = false
	real := newRealOnboardRun(t, f, []AgentConfig{f.home.agent}, sel, "\n", false)
	real.run.single = true
	if err := real.run.execute(); err != nil {
		t.Fatalf("onboarding failed: %v\n%s", err, real.out.String())
	}
	output := real.out.String()
	if strings.Contains(output, "Manual step") || strings.Contains(output, "your turn") || strings.Contains(output, "manual change required") {
		t.Fatalf("a manual step was handed over although nothing in settings.json changes:\n%s", output)
	}
	after, err := os.ReadFile(f.home.agent.ConfigPath)
	if err != nil {
		t.Fatal(err)
	}
	if string(after) != string(before) {
		t.Fatalf("settings.json changed:\n%s", after)
	}
}

// protects=the review does not announce a manual step for settings.json
// when tool governance leaves it alone, and still does when the file holds
// Preloop configuration that onboarding would change; fails_when=a clean
// read-only settings.json is a write target for native Claude Code with a
// managed hook, or one holding a Preloop key, hook or gateway URL is not;
// no_claim=other agents and levels.
func TestNativeWriteTargetsSkipCleanSettingsWithManagedHook(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	dir := pointManagedSettings(t)
	settings := filepath.Join(home, ".claude", "settings.json")
	agent := AgentConfig{Name: "Claude Code", ConfigPath: settings}
	opts := managedEnrollmentOptions{Level: "native", Approvals: true, NoModelRouting: true, NoAgentControl: true}
	hasSettings := func() bool {
		for _, target := range onboardingWriteTargets(agent, opts) {
			if filepath.Clean(target.Path) == filepath.Clean(settings) {
				return true
			}
		}
		return false
	}
	writeJSONFile(t, settings, `{"permissions":{"allow":["Bash(git status)"]}}`)
	if !hasSettings() {
		t.Fatal("without a managed hook native onboarding writes its hooks to settings.json")
	}
	if err := os.WriteFile(filepath.Join(dir, "managed-settings.json"), []byte(managedHookBundleJSON), 0o644); err != nil {
		t.Fatal(err)
	}
	if hasSettings() {
		t.Fatal("with the managed hook a clean settings.json is still a write target")
	}
	for _, held := range []string{
		`{"env":{"ANTHROPIC_BASE_URL":"https://preloop.example.com/anthropic"}}`,
		`{"env":{"ANTHROPIC_API_KEY":"agt_SYNTHETIC"}}`,
		`{"hooks":{"SessionStart":[{"hooks":[{"type":"command","command":"preloop agents permission-hook session --source claude_code"}]}]}}`,
		`{"env":{"CLAUDE_CODE_SIMPLE":"1"}}`,
	} {
		writeJSONFile(t, settings, held)
		if !hasSettings() {
			t.Errorf("settings.json holding Preloop configuration is not a write target: %s", held)
		}
	}
	for _, falsy := range []string{`{"env":{"CLAUDE_CODE_SIMPLE":"0"}}`, `{"env":{"CLAUDE_CODE_SIMPLE":"false"}}`} {
		writeJSONFile(t, settings, falsy)
		if hasSettings() {
			t.Errorf("a falsy CLAUDE_CODE_SIMPLE makes settings.json a write target: %s", falsy)
		}
	}
	writeJSONFile(t, settings, `{}`)
	opts.NoModelRouting = false
	opts.Level = "spend"
	if !hasSettings() {
		t.Error("model routing writes settings.json, managed hook or not")
	}
}

// protects=with the managed hook and no settings.json at all, a blocked
// side file is the only manual step; fails_when=the step names a file with
// an empty path or asks to create settings.json; no_claim=a chmod stands in
// for a read-only directory.
func TestManagedHookMissingSettingsHandsOverOnlySideFile(t *testing.T) {
	skipIfRootOrWindows(t)
	f := newReadOnlySettingsFixture(t)
	f.home.agent.RuntimeState = string(agentRuntimeStatePresent)
	dir := pointManagedSettings(t)
	if err := os.WriteFile(filepath.Join(dir, "managed-settings.json"), []byte(managedHookBundleJSON), 0o644); err != nil {
		t.Fatal(err)
	}
	settingsDir := filepath.Dir(f.home.agent.ConfigPath)
	_ = os.Chmod(settingsDir, 0o755)
	_ = os.Remove(f.home.agent.ConfigPath)
	_ = os.Chmod(settingsDir, 0o555)
	sel := testSelection("native")
	sel.AgentControl = true
	real := newRealOnboardRun(t, f, []AgentConfig{f.home.agent}, sel, "\nlater\n", false)
	real.run.single = true
	_ = real.run.execute()
	output := real.out.String()
	if strings.Contains(output, "File:  \n") || strings.Contains(output, "/.merge") || strings.Contains(output, "File:  "+f.home.agent.ConfigPath) {
		t.Fatalf("settings.json, which nothing changes, is handed over:\n%s", output)
	}
}
