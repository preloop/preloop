package cmd

import (
	"bufio"
	"bytes"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"github.com/spf13/cobra"
)

// onboardedClaude is a complete setup made by the real onboarding.
func onboardedClaude(t *testing.T, sel onboardSelection) (onboardFixture, AgentConfig, *realOnboardRun) {
	t.Helper()
	t.Setenv("PRELOOP_CONFIRM", "")
	f := newClaudeSubscriptionFixture(t)
	f.rig.agentKey = "agt_SYNTHETICCONSOLE"
	agent := f.home.agent
	agent.RuntimeState = string(agentRuntimeStatePresent)
	run := newRealOnboardRun(t, f, []AgentConfig{agent}, sel, "y\n\n", false)
	if err := run.run.execute(); err != nil {
		t.Fatalf("%v\n%s", err, run.out.String())
	}
	t.Setenv("PRELOOP_TOKEN", "synthetic-session")
	return f, agent, run
}

func removeClaudePromptHook(t *testing.T) {
	t.Helper()
	settings, err := approvalHookConfigPath(permissionSourceClaudeCode)
	if err != nil {
		t.Fatal(err)
	}
	if err := removeNestedCommandHook(settings, claudePromptHookEvent, false); err != nil {
		t.Fatal(err)
	}
}

func changedFiles(before, after map[string][]byte) []string {
	var changed []string
	for name, data := range after {
		if old, ok := before[name]; !ok || !bytes.Equal(old, data) {
			changed = append(changed, name)
		}
	}
	for name := range before {
		if _, ok := after[name]; !ok {
			changed = append(changed, "removed "+name)
		}
	}
	return changed
}

func settingsWithoutPromptHook(t *testing.T, path string) map[string]interface{} {
	t.Helper()
	doc, err := loadJSONDocument(path)
	if err != nil {
		t.Fatal(err)
	}
	hooks, _ := asObjectMap(doc["hooks"])
	delete(hooks, claudePromptHookEvent)
	doc["hooks"] = hooks
	return doc
}

func approvalsEnable(t *testing.T, out io.Writer, noPrompts bool) error {
	t.Helper()
	cmd := &cobra.Command{}
	cmd.Flags().Bool("no-claude-prompts", noPrompts, "")
	cmd.SetIn(strings.NewReader(""))
	cmd.SetOut(out)
	return runAgentsApprovalsEnable(cmd, []string{"Claude Code"})
}

// A working setup that only lacks the PermissionRequest hook gets that hook
// and nothing else. A new key or model would cut off running sessions.
func TestAddingClaudePromptHookChangesNothingElse(t *testing.T) {
	for _, through := range []string{"update offer", "command"} {
		t.Run(through, func(t *testing.T) {
			f, agent, _ := onboardedClaude(t, testSelection("spend"))
			if state, err := loadLocalEnrollmentState(agent); err != nil || state.Level != "spend" || state.ModelRoutingDisabled {
				t.Fatalf("the setup must route models: %+v %v", state, err)
			}
			removeClaudePromptHook(t)
			offer := updateAgentOffer(agent, f.rig.server.URL, true)
			if !reflect.DeepEqual(offer.missing, []string{claudePromptsCapability}) {
				t.Fatalf("offer=%+v", offer)
			}
			if got := offer.command(); got != `preloop agents approvals enable "Claude Code"` {
				t.Errorf("command=%q", got)
			}
			before := snapshotOnboardingHome(t, f.home.home)
			mutations := len(f.rig.mutations())
			settings := settingsWithoutPromptHook(t, f.home.settings)

			var out bytes.Buffer
			if through == "command" {
				if err := approvalsEnable(t, &out, false); err != nil {
					t.Fatal(err)
				}
			} else {
				cmd := &cobra.Command{}
				cmd.SetOut(&out)
				if err := reviewUpdateOffer(cmd, bufio.NewReader(strings.NewReader("")), offer, f.rig.server.URL); err != nil {
					t.Fatal(err)
				}
			}

			if !claudePromptHookInstalled() {
				t.Fatalf("hook missing: %s", out.String())
			}
			after := snapshotOnboardingHome(t, f.home.home)
			if got := changedFiles(before, after); !reflect.DeepEqual(got, []string{".claude/settings.json"}) {
				t.Errorf("changed files: %v", got)
			}
			if got := settingsWithoutPromptHook(t, f.home.settings); !reflect.DeepEqual(got, settings) {
				t.Errorf("other settings changed: %v", got)
			}
			if got := f.rig.mutations(); len(got) != mutations {
				t.Errorf("server changed: %v", got[mutations:])
			}
			if strings.Contains(out.String(), "agt_") {
				t.Error("the key was printed")
			}
			// Again is a no-op.
			if err := approvalsEnable(t, io.Discard, false); err != nil {
				t.Fatal(err)
			}
			if got := changedFiles(after, snapshotOnboardingHome(t, f.home.home)); len(got) != 0 {
				t.Errorf("second run changed %v", got)
			}
		})
	}
}

// The hook can be switched off and on again without touching the key.
func TestClaudePromptHookOptOutAndBack(t *testing.T) {
	f, agent, _ := onboardedClaude(t, testSelection("spend"))
	path, err := permissionHookCredentialPath(agent)
	if err != nil {
		t.Fatal(err)
	}
	original, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	settings := settingsWithoutPromptHook(t, f.home.settings)
	mutations := len(f.rig.mutations())
	if err := approvalsEnable(t, io.Discard, true); err != nil {
		t.Fatal(err)
	}
	if claudePromptHookInstalled() || !claudePromptsOptedOut(agent) || !nativeApprovalGatesInstalled(agent) {
		t.Fatal("opt-out must remove only this hook")
	}
	if got := updateAgentOffer(agent, f.rig.server.URL, true); len(got.missing) != 0 {
		t.Fatalf("offered after opt-out: %v", got.missing)
	}
	if err := setOnboardingCapabilityDeclined(agent, claudePromptsCapability, true); err != nil {
		t.Fatal(err)
	}
	if err := approvalsEnable(t, io.Discard, false); err != nil {
		t.Fatal(err)
	}
	if !claudePromptHookInstalled() || claudePromptsOptedOut(agent) {
		t.Fatal("opt-in must replace the opt-out")
	}
	var was, is permissionHookCredential
	mustUnmarshal(t, original, &was)
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	mustUnmarshal(t, data, &is)
	if !reflect.DeepEqual(was, is) {
		t.Error("the credential changed")
	}
	if info, err := os.Stat(path); err != nil || info.Mode().Perm()&0o077 != 0 && os.PathSeparator == '/' {
		t.Error("the credential is readable by others")
	}
	if got := settingsWithoutPromptHook(t, f.home.settings); !reflect.DeepEqual(got, settings) {
		t.Errorf("other settings changed: %v", got)
	}
	if got := f.rig.mutations(); len(got) != mutations {
		t.Errorf("server changed: %v", got[mutations:])
	}
}

// Missing approval hooks are added with the key the agent already has.
func TestAddingApprovalHooksKeepsTheKey(t *testing.T) {
	f, agent, _ := onboardedClaude(t, toolsOnlySelection())
	if err := setOnboardingCapabilityDeclined(agent, "full", true); err != nil {
		t.Fatal(err)
	}
	if err := setOnboardingCapabilityDeclined(agent, "approvals", false); err != nil {
		t.Fatal(err)
	}
	offer := updateAgentOffer(agent, f.rig.server.URL, true)
	if !reflect.DeepEqual(offer.missing, []string{"approvals"}) || offer.command() != `preloop agents approvals enable "Claude Code"` {
		t.Fatalf("offer=%+v", offer)
	}
	mcp, err := os.ReadFile(claudeMCPPath(agent))
	if err != nil {
		t.Fatal(err)
	}
	settings := settingsWithoutPromptHook(t, f.home.settings)
	mutations := len(f.rig.mutations())
	cmd := &cobra.Command{}
	cmd.SetOut(io.Discard)
	if err := reviewUpdateOffer(cmd, nil, offer, f.rig.server.URL); err != nil {
		t.Fatal(err)
	}
	if !nativeApprovalGatesInstalled(agent) || !claudePromptHookInstalled() {
		t.Fatal("hooks missing")
	}
	path, err := permissionHookCredentialPath(agent)
	if err != nil {
		t.Fatal(err)
	}
	var cred permissionHookCredential
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	mustUnmarshal(t, data, &cred)
	if cred.Token != f.rig.agentKey {
		t.Error("the hooks do not use the existing key")
	}
	if after, err := os.ReadFile(claudeMCPPath(agent)); err != nil || !bytes.Equal(mcp, after) {
		t.Error("the MCP registration changed")
	}
	after := settingsWithoutPromptHook(t, f.home.settings)
	delete(settings, "hooks")
	delete(after, "hooks")
	if !reflect.DeepEqual(settings, after) {
		t.Errorf("other settings changed: %v", after)
	}
	for _, call := range f.rig.mutations()[mutations:] {
		if !strings.HasSuffix(call, "/tool-configurations") && !strings.Contains(call, "/enrollment/identity") {
			t.Errorf("unexpected server change: %s", call)
		}
	}
	state, err := loadLocalEnrollmentState(agent)
	if err != nil || state.Level != "native" {
		t.Errorf("state=%+v err=%v", state, err)
	}
	if got := updateAgentOffer(agent, f.rig.server.URL, true); len(got.missing) != 0 {
		t.Errorf("still offered %v", got.missing)
	}
}

func TestApprovalsEnableStopsWithoutASetup(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	before := snapshotOnboardingHome(t, f.home.home)
	err := approvalsEnable(t, io.Discard, false)
	if err == nil || !strings.Contains(err.Error(), "preloop agents onboard") {
		t.Errorf("err=%v", err)
	}
	if got := changedFiles(before, snapshotOnboardingHome(t, f.home.home)); len(got) != 0 {
		t.Errorf("changed %v", got)
	}
}

func mustUnmarshal(t *testing.T, data []byte, into interface{}) {
	t.Helper()
	if err := json.Unmarshal(data, into); err != nil {
		t.Fatal(err)
	}
}

func TestAddingApprovalHooksForOtherAgents(t *testing.T) {
	for _, fixture := range []func(*testing.T) onboardFixture{newCursorFixture, newCodexAPIKeyFixture} {
		f := fixture(t)
		f.rig.agentKey = "agt_SYNTHETICCONSOLE"
		agent := f.home.agent
		agent.RuntimeState = string(agentRuntimeStatePresent)
		t.Run(agent.Name, func(t *testing.T) {
			run := newRealOnboardRun(t, f, []AgentConfig{agent}, toolsOnlySelection(), "", true)
			if err := run.run.execute(); err != nil {
				t.Fatal(err)
			}
			t.Setenv("PRELOOP_TOKEN", "synthetic-session")
			before, err := loadAgentConfigDocument(agent)
			if err != nil {
				t.Fatal(err)
			}
			mutations := len(f.rig.mutations())
			cmd := &cobra.Command{}
			cmd.SetOut(io.Discard)
			if err := runAgentsApprovalsEnable(cmd, []string{agent.Name}); err != nil {
				t.Fatal(err)
			}
			if agentApprovalHookLocation(agent, permissionSourceForAgent(agent)) == "" {
				t.Fatal("hooks missing")
			}
			after, err := loadAgentConfigDocument(agent)
			if err != nil {
				t.Fatal(err)
			}
			if manualMCPBearer(before) != manualMCPBearer(after) || lookupString(before, "model") != lookupString(after, "model") {
				t.Error("key or model changed")
			}
			if got := f.rig.mutations(); len(got) != mutations {
				t.Errorf("server changed: %v", got[mutations:])
			}
		})
	}
}

// Hooks an administrator manages are changed in the managed settings only.
func TestApprovalsEnableLeavesManagedSettingsAlone(t *testing.T) {
	f, agent, _ := onboardedClaude(t, testSelection("spend"))
	managed := filepath.Join(t.TempDir(), "managed-settings.json")
	previous := claudeManagedSettingsPath
	claudeManagedSettingsPath = func() string { return managed }
	t.Cleanup(func() { claudeManagedSettingsPath = previous })
	settings, err := os.ReadFile(agent.ConfigPath)
	if err != nil {
		t.Fatal(err)
	}
	mustWriteRecoveryFile(t, managed, string(settings))
	before := snapshotOnboardingHome(t, f.home.home)
	if err := approvalsEnable(t, io.Discard, true); err == nil || !strings.Contains(err.Error(), "managed settings") {
		t.Errorf("err=%v", err)
	}
	if got := changedFiles(before, snapshotOnboardingHome(t, f.home.home)); len(got) != 0 {
		t.Errorf("changed %v", got)
	}
}

// Where approval hooks are missing too, the command still states a choice
// about Claude Code's own prompts, and the update offer keeps the old one.
func TestAddingApprovalHooksAppliesThePromptChoice(t *testing.T) {
	f, agent, _ := onboardedClaude(t, toolsOnlySelection())
	settings, err := approvalHookConfigPath(permissionSourceClaudeCode)
	if err != nil {
		t.Fatal(err)
	}
	for _, step := range []struct {
		name      string
		run       func(io.Writer) error
		installed bool
	}{
		{"opt out", func(w io.Writer) error { return approvalsEnable(t, w, true) }, false},
		{"update offer keeps the opt-out", func(w io.Writer) error {
			cmd := &cobra.Command{}
			cmd.SetOut(w)
			offer := updateOffer{agent: agent, targeted: true, missing: []string{"approvals"}}
			return reviewUpdateOffer(cmd, nil, offer, f.rig.server.URL)
		}, false},
		{"opt in", func(w io.Writer) error { return approvalsEnable(t, w, false) }, true},
	} {
		doc, err := loadJSONDocument(settings)
		if err != nil {
			t.Fatal(err)
		}
		delete(doc, "hooks")
		if err := writeJSONDocument(settings, doc); err != nil {
			t.Fatal(err)
		}
		var out bytes.Buffer
		if err := step.run(&out); err != nil {
			t.Fatalf("%s: %v", step.name, err)
		}
		if !nativeApprovalGatesInstalled(agent) || claudePromptHookInstalled() != step.installed || claudePromptsOptedOut(agent) == step.installed {
			t.Errorf("%s: wrong hooks", step.name)
		}
		if strings.Contains(out.String(), "own prompts is installed") != step.installed || strings.Contains(out.String(), "stay in the terminal") == step.installed {
			t.Errorf("%s: output contradicts the choice: %s", step.name, out.String())
		}
	}
}

// The prompt hook alone is not the approval gate, which is added again.
func TestApprovalsEnableAddsTheGateNextToThePromptHook(t *testing.T) {
	f, agent, _ := onboardedClaude(t, testSelection("spend"))
	settings, err := approvalHookConfigPath(permissionSourceClaudeCode)
	if err != nil {
		t.Fatal(err)
	}
	if err := removeNestedCommandHook(settings, "PreToolUse", false); err != nil {
		t.Fatal(err)
	}
	if !claudePromptHookInstalled() {
		t.Fatal("the setup must keep the prompt hook")
	}
	if err := approvalsEnable(t, io.Discard, false); err != nil {
		t.Fatal(err)
	}
	if agentApprovalHookLocation(agent, permissionSourceClaudeCode) == "" || !claudePromptHookInstalled() {
		t.Fatal("the approval gate is still missing")
	}
	if got := updateAgentOffer(agent, f.rig.server.URL, true); len(got.missing) != 0 {
		t.Fatalf("still offered %v", got.missing)
	}
}
