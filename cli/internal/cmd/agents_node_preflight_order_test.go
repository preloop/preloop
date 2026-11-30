package cmd

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
)

// stubNodeOffPath makes Node absent from PATH and limits the known-location
// search to candidates, so the real machine's installs never leak in.
func stubNodeOffPath(t *testing.T, candidates ...string) {
	t.Helper()
	previousLookup, previousCandidates := lookupAgentControlNode, agentControlNodeCandidates
	lookupAgentControlNode = func(string) (string, error) { return "", errors.New("not found") }
	agentControlNodeCandidates = func() []string { return candidates }
	t.Cleanup(func() { lookupAgentControlNode, agentControlNodeCandidates = previousLookup, previousCandidates })
}

// stubSupportedAgentControlNode satisfies the Node prerequisite for tests
// that exercise checks which run after it.
func stubSupportedAgentControlNode(t *testing.T) {
	t.Helper()
	previousLookup, previousVersion := lookupAgentControlNode, readAgentControlNodeVersion
	lookupAgentControlNode = func(string) (string, error) { return "/synthetic/node", nil }
	readAgentControlNodeVersion = func(string) (string, error) { return "v22.16.0", nil }
	t.Cleanup(func() { lookupAgentControlNode, readAgentControlNodeVersion = previousLookup, previousVersion })
}

func TestClaudeOnboardWithoutNodeInstallsMCPAndHooks(t *testing.T) {
	rig := newManualRigServer(t)
	home := newManualRigHome(t)
	stubNodeOffPath(t)
	printed, err := runManualRigOnboard(t, rig, home.agent, managedEnrollmentOptions{NoModelRouting: true, Approvals: true})
	if err != nil {
		t.Fatal(err)
	}
	if !nativeApprovalGatesInstalled(home.agent) {
		t.Fatal("missing native gates")
	}
	registration, err := loadJSONDocument(claudeUserConfigPath(home.agent))
	if err != nil || manualMCPBearer(registration) == "" {
		t.Fatal("missing user MCP registration")
	}
	if !strings.Contains(printed, "Node.js") || strings.Contains(printed, "approval hooks off") {
		t.Fatalf("unexpected setup report: %s", printed)
	}
}

func TestClaudeNodeFoundOffPathGivesOnlyPathFix(t *testing.T) {
	testenv.SetTempHome(t)
	skipNoShebangOnWindows(t, "Node version stub")
	bin := filepath.Join(t.TempDir(), "opt", "node@22", "bin")
	if err := os.MkdirAll(bin, 0o755); err != nil {
		t.Fatal(err)
	}
	node := filepath.Join(bin, "node")
	writeExecutableForTest(t, node, "#!/bin/sh\nprintf 'v22.16.0\\n'\n")
	old := filepath.Join(t.TempDir(), "node")
	writeExecutableForTest(t, old, "#!/bin/sh\nprintf 'v18.20.8\\n'\n")
	stubNodeOffPath(t, filepath.Join(t.TempDir(), "absent"), old, node)

	err := preflightClaudeAgentControlNode(AgentConfig{Name: "Claude Code"})
	if err == nil {
		t.Fatal("Node off PATH must still fail the prerequisite")
	}
	message := err.Error()
	if !strings.Contains(message, "installed at "+node+" but is not on PATH") {
		t.Fatalf("message does not say where Node was found: %s", message)
	}
	if !strings.Contains(message, `export PATH="`+bin+`:$PATH"`) {
		t.Fatalf("message lacks the PATH fix: %s", message)
	}
	for _, install := range []string{"brew install", "nodejs.org"} {
		if strings.Contains(message, install) {
			t.Fatalf("message suggests installing Node that is already installed: %s", message)
		}
	}
}

func TestClaudeControlUsesInstalledPackageWithOffPathNode(t *testing.T) {
	skipNoShebangOnWindows(t, "Node version stub")
	testenv.SetTempHome(t)
	node := filepath.Join(t.TempDir(), "node")
	writeExecutableForTest(t, node, "#!/bin/sh\nprintf 'v22.16.0\\n'\n")
	stubNodeOffPath(t, node)
	spec := claudeAgentControlSidecarSpec()
	pin := runtimePins[spec.PackageName]
	pkg := packageDir(filepath.Join(runtimePrefix(spec.Command), pin), spec.PackageName)
	writeRuntimeFixture(t, pkg, spec.PackageName, pin, "dist/index.js")
	if err := preflightClaudeAgentControlNode(AgentConfig{Name: "Claude Code"}); err != nil {
		t.Fatal(err)
	}
	invocation, err := resolveAgentControlSidecarInvocation(spec)
	if err != nil || invocation.bin != node {
		t.Fatalf("expected the installed Node interpreter, got %q (%v)", invocation.bin, err)
	}
}

func TestClaudeNodeNotFoundKeepsInstallAdvice(t *testing.T) {
	stubNodeOffPath(t, filepath.Join(t.TempDir(), "absent"))
	err := preflightClaudeAgentControlNode(AgentConfig{Name: "Claude Code"})
	if err == nil || strings.Contains(err.Error(), "is not on PATH. Run") {
		t.Fatalf("unexpected message: %v", err)
	}
	if !strings.Contains(err.Error(), "brew install") && !strings.Contains(err.Error(), "nodejs.org") {
		t.Fatalf("install advice missing: %v", err)
	}
}

func TestBatchOnboardManualSkipsNodePreflight(t *testing.T) {
	stubNodeOffPath(t)
	fake := newFakeOnboardRun(t, []AgentConfig{
		{Name: "Claude Code", ConfigPath: "/tmp/synthetic/claude/settings.json", RuntimeState: string(agentRuntimeStatePresent), AuthState: string(agentAuthStateReady)},
	}, defaultOnboardSelection(), "\n", false)
	fake.run.base.ForceManual = true
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(fake.out.String(), "Node.js") {
		t.Fatalf("--manual must not require Node:\n%s", fake.out.String())
	}
	if len(fake.applied) != 1 {
		t.Fatalf("manual onboarding did not proceed: applied=%v\n%s", fake.applied, fake.out.String())
	}
}

// --no-agent-control installs no plugin, so it does not need Node either.
func TestNoAgentControlSkipsNodePreflight(t *testing.T) {
	stubNodeOffPath(t)
	agent := AgentConfig{Name: "Claude Code", ConfigPath: "/tmp/synthetic/claude/settings.json"}
	if err := preflightLocalAgentPrerequisites(agent, managedEnrollmentOptions{NoAgentControl: true}); err != nil {
		t.Fatalf("--no-agent-control must not require Node: %v", err)
	}
	if err := preflightLocalAgentPrerequisites(agent, managedEnrollmentOptions{}); err == nil {
		t.Fatal("the fixture should lack Node without the flag")
	}
}
