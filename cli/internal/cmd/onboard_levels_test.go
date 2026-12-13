package cmd

import (
	"bytes"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/spf13/cobra"
)

func snapshotOnboardingHome(t *testing.T, home string) map[string][]byte {
	t.Helper()
	files := map[string][]byte{}
	err := filepath.WalkDir(home, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if !d.Type().IsRegular() {
			return nil
		}
		name, err := filepath.Rel(home, path)
		if err != nil {
			return err
		}
		data, err := os.ReadFile(path)
		if err != nil {
			return err
		}
		files[filepath.ToSlash(name)] = data
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	return files
}

func TestToolsOnlyWritesMCPAndBackup(t *testing.T) {
	for _, fixture := range []struct {
		name, mcp  string
		newFixture func(*testing.T) onboardFixture
	}{
		{"Claude Code", ".claude.json", newClaudeSubscriptionFixture}, {"Codex CLI", ".codex/config.toml", newCodexAPIKeyFixture}, {"Cursor", ".cursor/mcp.json", newCursorFixture},
	} {
		t.Run(fixture.name, func(t *testing.T) {
			f := fixture.newFixture(t)
			a := f.home.agent
			a.RuntimeState = string(agentRuntimeStatePresent)
			upstream, auth := resolveManagedGatewayUpstreamWithHints, detectAgentAuthState
			resolveManagedGatewayUpstreamWithHints = func(AgentConfig, managedGatewayResolutionHints) (*managedGatewayUpstream, error) {
				t.Fatal("read a model credential")
				return nil, nil
			}
			detectAgentAuthState = func(AgentConfig) (agentAuthState, string) {
				t.Fatal("probed a model login")
				return agentAuthStateUnknown, ""
			}
			t.Cleanup(func() { resolveManagedGatewayUpstreamWithHints, detectAgentAuthState = upstream, auth })
			real := newRealOnboardRun(t, f, []AgentConfig{a}, toolsOnlySelection(), "", true)
			before := snapshotOnboardingHome(t, f.home.home)
			if err := real.run.execute(); err != nil {
				t.Fatal(err)
			}
			if real.plugins != 0 || real.runners != 0 {
				t.Fatal("installed an optional runtime")
			}
			after := snapshotOnboardingHome(t, f.home.home)
			for name, old := range before {
				if name != fixture.mcp && !strings.HasPrefix(name, ".preloop/agents/") && !bytes.Equal(old, after[name]) {
					t.Errorf("changed %s", name)
				}
			}
			// toolsOnlySelection explicitly declines remote control. Only
			// supported agents should persist that one decision.
			if supportsAgentControlChannel(a) {
				path, err := onboardingChoicePath(a, "control")
				if err != nil {
					t.Fatal(err)
				}
				rel, err := filepath.Rel(f.home.home, path)
				if err != nil {
					t.Fatal(err)
				}
				name := filepath.ToSlash(rel)
				if string(after[name]) != "declined\n" {
					t.Fatal("missing explicit remote control decline")
				}
				delete(after, name)
			}
			for name, data := range after {
				if bytes.Equal(data, before[name]) || name == fixture.mcp || strings.HasPrefix(name, ".preloop/agents/backups/") || strings.HasPrefix(name, ".preloop/agents/state/") {
					continue
				}
				t.Errorf("unexpected write: %s", name)
			}
			if bytes.Equal(after[fixture.mcp], before[fixture.mcp]) {
				t.Error("MCP registration missing")
			}
			docAgent := a
			docAgent.ConfigPath = filepath.Join(f.home.home, fixture.mcp)
			doc, err := loadAgentConfigDocument(docAgent)
			if err != nil {
				t.Fatal(err)
			}
			if manualMCPBearer(doc) == "" {
				t.Error("missing MCP key")
			}
			for _, key := range []string{"hooks", "preloop", "model_providers"} {
				if _, ok := doc[key]; ok {
					t.Errorf("unexpected setting %s", key)
				}
			}
			if len(f.rig.sent("POST", "/ai-models")) != 0 || len(f.rig.sent("PUT", "/model-bindings")) != 0 {
				t.Error("model changes sent to server")
			}
			state, err := loadLocalEnrollmentState(a)
			if err != nil {
				t.Fatal(err)
			}
			if _, err := restoreAgentFromBackup(a, state); err != nil {
				t.Fatal(err)
			}
			restored := snapshotOnboardingHome(t, f.home.home)
			if !bytes.Equal(before[fixture.mcp], restored[fixture.mcp]) {
				t.Error("undo failed to restore original MCP settings")
			}
		})
	}
}

func TestIndependentConsoleControlAfterTools(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	f.rig.agentKey = "agt_SYNTHETICCONSOLE"
	agent := f.home.agent
	agent.RuntimeState = string(agentRuntimeStatePresent)
	run := newRealOnboardRun(t, f, []AgentConfig{agent}, toolsOnlySelection(), "", true)
	if err := run.run.execute(); err != nil {
		t.Fatal(err)
	}
	settings, err := os.ReadFile(agent.ConfigPath)
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("PRELOOP_TOKEN", "synthetic-session")
	command := &cobra.Command{}
	command.SetOut(&bytes.Buffer{})
	if err := runAgentsControlEnable(command, []string{"Claude Code"}); err != nil {
		t.Fatal(err)
	}
	state, err := loadLocalEnrollmentState(agent)
	if err != nil || !state.ControlEnabled || state.Level != "tools" || run.plugins != 1 {
		t.Fatal("failed to record separate control option")
	}
	control, err := loadJSONDocument(claudeControlConfigPath())
	if err != nil || lookupString(control, "control", "runtime_session_id") == "" {
		t.Fatal("missing control session")
	}
	after, err := os.ReadFile(agent.ConfigPath)
	if err != nil || !bytes.Equal(settings, after) {
		t.Fatal("enabling console prompts changed model or hook settings")
	}
}

func TestUndoToolsKeepsLaterSettings(t *testing.T) {
	for _, fixture := range []func(*testing.T) onboardFixture{newCursorFixture, newCodexAPIKeyFixture, newClaudeSubscriptionFixture} {
		f := fixture(t)
		a := f.home.agent
		a.RuntimeState = string(agentRuntimeStatePresent)
		run := newRealOnboardRun(t, f, []AgentConfig{a}, toolsOnlySelection(), "", true)
		if err := run.run.execute(); err != nil {
			t.Fatal(err)
		}
		target := a
		if isClaudeCodeAgent(a) {
			target.ConfigPath = claudeMCPPath(a)
		}
		doc, err := loadAgentConfigDocument(target)
		if err != nil {
			t.Fatal(err)
		}
		doc["later_edit"] = "keep"
		if err := writeAgentConfigDocument(target, doc); err != nil {
			t.Fatal(err)
		}
		state, err := loadLocalEnrollmentState(a)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := restoreAgentFromBackup(a, state); err != nil {
			t.Fatal(err)
		}
		restored, err := loadAgentConfigDocument(target)
		if err != nil || restored["later_edit"] != "keep" || manualMCPBearer(restored) != "" {
			t.Errorf("%s undo did not preserve the later edit", a.Name)
		}
	}
}

func TestToolsOnFirstRunOfInstalledClients(t *testing.T) {
	skipNoShebangOnWindows(t, "runtime executable fixtures")
	f := newClaudeSubscriptionFixture(t)
	bin := t.TempDir()
	t.Setenv("PATH", bin)
	for _, product := range []struct{ name, executable, container string }{
		{"Codex CLI", "codex", "mcp_servers"},
		{"VSCode / Copilot", "code", "servers"},
		{"Gemini CLI", "gemini", "mcpServers"},
	} {
		writeExecutableForTest(t, filepath.Join(bin, product.executable), "#!/bin/sh\nexit 0\n")
		discovered, err := discoverAgentsWithAuth(nil, false, false)
		if err != nil {
			t.Fatal(err)
		}
		agent, err := findDiscoveredAgent(discovered, product.name)
		if err != nil {
			t.Errorf("%s was not discovered from the executable", product.name)
			continue
		}
		plan, err := buildMCPEnrollmentPlan(agent, f.rig.server.URL, "example", managedEnrollmentOptions{Level: "tools", NoModelRouting: true, NoAgentControl: true})
		if err != nil {
			t.Errorf("%s could not plan a first setup: %v", product.name, err)
			continue
		}
		if lookupNested(plan.ManagedDocument, product.container, "preloop") == nil {
			t.Errorf("%s: wrong MCP config location", product.name)
		}
	}
}

func TestSpendReviewOffersNativeWithUnreadableLogin(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	agent := f.home.agent
	agent.RuntimeState = string(agentRuntimeStatePresent)
	mustWriteRecoveryFile(t, filepath.Join(f.home.home, ".claude", ".credentials.json"), "invalid")
	run := newRealOnboardRun(t, f, []AgentConfig{agent}, testSelection("spend"), "y\n\n", false)
	if err := run.run.selectCandidates([]string{agent.Name}); err != nil {
		t.Fatal(err)
	}
	if err := run.run.execute(); err != nil {
		t.Fatal(err)
	}
	if !nativeApprovalGatesInstalled(agent) || !strings.Contains(run.out.String(), "Set up native for Claude Code") {
		t.Fatal("model-less setup did not install and report native checks")
	}
	state, err := loadLocalEnrollmentState(agent)
	if err != nil || state.Level != "native" || !state.ModelRoutingDisabled {
		t.Fatal("stored the wrong level")
	}
}

func TestExplicitControlWithMissingNode(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	agent := f.home.agent
	agent.RuntimeState = string(agentRuntimeStatePresent)
	sel, _, err := onboardSelectionFromFlags(selectionFlagsCommand(t, "--agent-control", "--level", "native"), nil)
	if err != nil {
		t.Fatal(err)
	}
	run := newRealOnboardRun(t, f, []AgentConfig{agent}, sel, "", true)
	stubNodeOffPath(t)
	if err := run.run.execute(); err != nil {
		t.Fatal(err)
	}
	if run.plugins != 0 || !nativeApprovalGatesInstalled(agent) || !strings.Contains(run.out.String(), "Node.js 20+") {
		t.Fatal("expected native checks and the missing Node notice")
	}
}

func TestExplicitApprovalRemovalOnReonboard(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	agent := f.home.agent
	agent.RuntimeState = string(agentRuntimeStatePresent)
	for _, tc := range []struct {
		args  []string
		hooks bool
	}{
		{[]string{"--level", "native"}, true}, {[]string{"--level", "tools"}, true}, {[]string{"--approvals=false"}, false},
	} {
		sel, _, err := onboardSelectionFromFlags(selectionFlagsCommand(t, tc.args...), nil)
		if err != nil {
			t.Fatal(err)
		}
		run := newRealOnboardRun(t, f, []AgentConfig{agent}, sel, "", true)
		if err := run.run.execute(); err != nil {
			t.Fatal(err)
		}
		if nativeApprovalGatesInstalled(agent) != tc.hooks {
			t.Fatalf("incorrect native hooks for %v", tc.args)
		}
	}
	sel, _, err := onboardSelectionFromFlags(selectionFlagsCommand(t, "--level", "spend", "--approvals=false"), nil)
	if err != nil || sel.level() != "spend" || !sel.RemoveApprovals || *sel.Approvals {
		t.Fatal("explicit spend without hooks unavailable")
	}
}

func TestToolsReloadsHermesMCP(t *testing.T) {
	skipNoShebangOnWindows(t, "Hermes gateway stub")
	f := newClaudeSubscriptionFixture(t)
	path := filepath.Join(f.home.home, ".hermes", "config.yaml")
	mustWriteRecoveryFile(t, path, "mcp_servers: {}\n")
	bin := t.TempDir()
	called := filepath.Join(bin, "called")
	t.Setenv("HERMES_RESTART_MARKER", called)
	writeExecutableForTest(t, filepath.Join(bin, "hermes"), "#!/bin/sh\n[ \"$1 $2\" = 'gateway restart' ] && : > \"$HERMES_RESTART_MARKER\"\n")
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	agent := AgentConfig{Name: hermesAgentName, ConfigPath: path, RuntimeState: string(agentRuntimeStatePresent)}
	run := newRealOnboardRun(t, f, []AgentConfig{agent}, testSelection("tools"), "", true)
	if err := run.run.execute(); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(called); err != nil {
		t.Fatalf("Hermes did not reload MCP: %s", run.out.String())
	}
}

func TestAllRefreshesExplicitControlForKnownAgent(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	agent := f.home.agent
	agent.RuntimeState = string(agentRuntimeStateMissing)
	if err := saveLocalEnrollmentState(&localEnrollmentState{AgentName: agent.Name, ConfigPath: agent.ConfigPath, Level: "tools"}); err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		args []string
		want int
	}{
		{[]string{"--agent-control"}, 0}, {[]string{"--all"}, 0}, {[]string{"--all", "--agent-control"}, 1},
	} {
		sel, _, err := onboardSelectionFromFlags(selectionFlagsCommand(t, tc.args...), nil)
		if err != nil {
			t.Fatal(err)
		}
		run := newOnboardRun(f.rig.client(), f.rig.server.URL, []AgentConfig{agent}, managedEnrollmentOptions{}, sel, nil, &bytes.Buffer{})
		if err := run.selectCandidates(nil); err != nil {
			t.Fatal(err)
		}
		if len(run.candidates) != tc.want {
			t.Errorf("%v: got %d candidates", tc.args, len(run.candidates))
		}
	}
}

// protects=a person onboarding Codex with approvals learns to trust the
// hooks in Codex; fails_when=the receipt omits the "Action needed" line
// (headless Codex skips an untrusted hook and Preloop refuses its prompts).
func TestReceiptTellsCodexUserToTrustHooks(t *testing.T) {
	approvals := true
	for _, tc := range []struct {
		agent AgentConfig
		want  bool
	}{
		{AgentConfig{Name: "Codex CLI"}, true},
		{AgentConfig{Name: "Claude Code"}, false},
	} {
		var out bytes.Buffer
		sel := testSelection("native")
		sel.Approvals = &approvals
		r := &onboardRun{output: &out, sel: sel, baseURL: "http://localhost:8000"}
		r.shortReceipt([]agentOnboardingOutcome{{Agent: tc.agent, Status: agentOnboardingStatusOnboarded}}, nil)
		if got := strings.Contains(out.String(), "Action needed: open codex, run /hooks"); got != tc.want {
			t.Errorf("%s: trust note shown=%v want %v\n%s", tc.agent.Name, got, tc.want, out.String())
		}
	}
}
