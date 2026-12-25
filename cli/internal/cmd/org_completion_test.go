package cmd

import (
	"bytes"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestReceiptTimeoutKeepsEnrollmentUnverified(t *testing.T) {
	result := map[string]any{}
	recordUsageLookupFailure(result, errValidationReceiptPending)
	outcome := &managedLiveValidationOutcome{Attempted: true, ValidationResult: result}
	if !liveValidationOutcomeInconclusive(outcome) || deferredLiveValidationPersistStatus(outcome) != "validation_inconclusive" || liveValidationStatusGatewayVerified(result) {
		t.Fatalf("unexpected receipt status %v", result)
	}
	if !strings.Contains(liveValidationUpstreamNote(result), "usage") {
		t.Fatal("missing explanation")
	}
	hard := map[string]any{"live_validation_status": "failed"}
	recordUsageLookupFailure(hard, errors.New("access denied"))
	if liveValidationStatusInconclusive(hard) {
		t.Fatal("concealed a permission failure")
	}
}

func TestPendingReceiptPreservesDeferredEnrollment(t *testing.T) {
	kept, finished := false, false
	agent := AgentConfig{Name: "Claude Code"}
	agent.deferredProbe = &enrollmentProbeTransaction{
		keep: func(error) bool { kept = true; return false },
		finish: func(err error) {
			finished = true
			if err != nil {
				t.Fatalf("pending receipt rolled back: %v", err)
			}
		},
	}
	result := deferredLiveValidationResult{
		Agent:   agent,
		Outcome: &managedLiveValidationOutcome{Attempted: true, ValidationResult: map[string]interface{}{"live_validation_status": "usage_pending"}},
		Err:     errValidationReceiptPending,
	}
	finishDeferredProbe(result, deferredProbeFailure(result))
	if kept || !finished || liveValidationGatewayRolledBack(result.Outcome.ValidationResult) {
		t.Fatal("pending receipt must retain the enrollment without prompting")
	}
	var output bytes.Buffer
	printDeferredLiveValidationLine(&output, result)
	if !strings.Contains(output.String(), "confirmation is pending") || strings.Contains(output.String(), "validate") {
		t.Fatal(output.String())
	}
	if !strings.Contains(liveValidationSummaryReason(result), "confirmation pending") {
		t.Fatal(liveValidationSummaryReason(result))
	}
	output.Reset()
	printLiveValidationRoundTripResult(&output, result.Outcome, result.Err, "model", 0)
	if !strings.Contains(output.String(), "confirmation pending") || strings.Contains(output.String(), "FAILED") {
		t.Fatal(output.String())
	}

	fake := newFakeOnboardRun(t, []AgentConfig{agent}, testSelection("spend"), "", true)
	fake.run.probeAgents = func([]AgentConfig, io.Writer) []deferredLiveValidationResult {
		return []deferredLiveValidationResult{result}
	}
	fake.run.runProbes([]AgentConfig{agent}, nil, nil)
	if text := fake.out.String(); !strings.Contains(text, "confirmation pending") || strings.Contains(text, "To fix:") {
		t.Fatal(text)
	}
}

func TestPendingReceiptPreservesSingleEnrollment(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	f.rig.usagePending = true
	setStdinTerminal(t, true)
	before, err := os.ReadFile(f.home.settings)
	if err != nil {
		t.Fatal(err)
	}
	output, err := runOnboardFixture(t, f, managedEnrollmentOptions{NoAgentControl: true}, "\n\ny\n\n")
	if err != nil {
		t.Fatalf("pending receipt must not fail onboarding: %v\n%s", err, output)
	}
	after, err := os.ReadFile(f.home.settings)
	if err != nil || bytes.Equal(before, after) {
		t.Fatal("pending receipt must retain the managed configuration")
	}
	if !strings.Contains(output, "usage confirmation pending") || strings.Contains(output, "Keep the Preloop configuration anyway?") || strings.Contains(output, "✓ Onboarded") {
		t.Fatal(output)
	}
	records := f.rig.sent("POST", "/validate")
	if len(records) == 0 || records[len(records)-1]["status"] != "validation_inconclusive" {
		t.Fatalf("pending validation not persisted: %v", records)
	}
	if f.rig.probeCalls != 1 {
		t.Fatalf("expected one model request, got %d", f.rig.probeCalls)
	}
}

func TestClaudeOrganizationRoutingOnlyForMatchingGateway(t *testing.T) {
	home := t.TempDir()
	t.Setenv("CLAUDE_CONFIG_DIR", home)
	if err := os.WriteFile(filepath.Join(home, "remote-settings.json"), []byte(`{"env":{"ANTHROPIC_BASE_URL":"https://example.com/anthropic/"}}`), 0600); err != nil {
		t.Fatal(err)
	}
	if !claudeOrganizationRoutes(home, "https://example.com") || claudeOrganizationRoutes(home, "https://other.example.com") {
		t.Fatal("unexpected route detection")
	}
	t.Setenv("ANTHROPIC_BASE_URL", "https://elsewhere.example")
	if claudeOrganizationRoutes(home, "https://example.com") {
		t.Fatal("ignored local provider")
	}
}

func TestManagedRoutePlansNativeWithoutCredentialTransfer(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	t.Setenv("CLAUDE_CONFIG_DIR", "")
	mustWriteRecoveryFile(t, filepath.Join(f.home.home, ".claude", "remote-settings.json"), `{"env":{"ANTHROPIC_BASE_URL":"`+f.rig.server.URL+`/anthropic"}}`)
	state := planFixture(t, f, managedEnrollmentOptions{Level: "full", Approvals: true}).Agents[0].state
	if !state.organizationRouting || !state.opts.NoModelRouting || state.mcp.ManagedModelAlias != "" || !state.opts.Approvals {
		t.Fatal("plan did not retain the organization route and approvals")
	}
}

func TestOrgSetupRequiresManagedOptInAndUntouchedProfile(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	for _, key := range []string{"CLAUDE_CONFIG_DIR", "PRELOOP_TOKEN", "PRELOOP_URL"} {
		t.Setenv(key, "")
	}
	env := pluginHookEnv{Home: f.home.home, URL: "https://example.com"}
	state := &orgBootstrapState{State: orgStateEnrolled, URL: env.URL, RunnerID: "runner", Fingerprint: "salted"}
	target := orgLocalSetupTarget{AccountID: "account", MemberID: "member", ConnectionID: "org", RunnerID: "runner"}
	if target.matches(env, state) {
		t.Fatal("accepted missing settings")
	}
	mustWriteRecoveryFile(t, filepath.Join(env.Home, ".claude", "remote-settings.json"), `{"env":{"PRELOOP_ORG_LOCAL_SETUP":"org"},"enabledPlugins":{"preloop@preloop":true},"pluginConfigs":{"preloop@preloop":{"options":{"org":"org","url":"https://example.com"}}}}`)
	if !target.matches(env, state) {
		t.Fatal("matching managed settings rejected")
	}
	if !freshOrgProfile(f.home.agent) {
		t.Fatal("fresh profile rejected")
	}
	state.RunnerID = "different"
	if target.matches(env, state) {
		t.Fatal("wrong runner accepted")
	}
	state.RunnerID = "runner"
	t.Setenv("PRELOOP_TOKEN", "ambient")
	if target.matches(env, state) {
		t.Fatal("ambient identity accepted")
	}
	t.Setenv("PRELOOP_TOKEN", "")
	dir, err := orgBootstrapDir()
	if err != nil {
		t.Fatal(err)
	}
	mustWriteRecoveryFile(t, filepath.Join(dir, orgBootstrapOptOutFile), "opt out")
	if target.matches(env, state) {
		t.Fatal("opt out ignored")
	}
	mustWriteRecoveryFile(t, f.home.settings, `{"disableAllHooks":true}`)
	if freshOrgProfile(f.home.agent) {
		t.Fatal("disabled hooks ignored")
	}
	mustWriteRecoveryFile(t, f.home.settings, `{"mcpServers":{"preloop":{"url":"https://another.example/mcp"}}}`)
	if freshOrgProfile(f.home.agent) {
		t.Fatal("existing profile would be replaced")
	}
}

func TestOrgLocalSetupAppliesNativeOnce(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	stubAgentControlInstalled(t)
	f.rig.agentKey = "agt_SYNTHETICORG"
	for _, key := range []string{"CLAUDE_CONFIG_DIR", "PRELOOP_TOKEN", "PRELOOP_URL"} {
		t.Setenv(key, "")
	}
	env := pluginHookEnv{Home: f.home.home, Dir: t.TempDir(), URL: "https://example.com"}
	state := &orgBootstrapState{State: orgStateEnrolled, URL: env.URL, RunnerID: "runner", Fingerprint: "salted"}
	target := orgLocalSetupTarget{AccountID: "account", MemberID: "member", ConnectionID: "org", RunnerID: "runner"}
	mustWriteRecoveryFile(t, filepath.Join(env.Home, ".claude", "remote-settings.json"), `{"env":{"PRELOOP_ORG_LOCAL_SETUP":"org"},"enabledPlugins":{"preloop@preloop":true},"pluginConfigs":{"preloop@preloop":{"options":{"org":"org","url":"https://example.com"}}}}`)
	agent := normalizeDiscoveredAgent(f.home.agent)
	applyOrgLocalSetup(env, state, target, f.rig.client(), agent, time.Now())
	local, err := readLocalEnrollmentState(agent)
	if err != nil || local.Level != "native" || !local.ControlEnabled || freshOrgProfile(agent) {
		t.Fatalf("expected native control enrollment, err %v, requests %v", err, f.rig.mutations())
	}
	doc, err := loadJSONDocument(agent.ConfigPath)
	if err != nil || !documentHasPreloopHooks(doc) || doc["model"] != "claude-sonnet-4-5" {
		t.Fatal("expected approval hooks and preserved model")
	}
	if _, err := os.Stat(filepath.Join(env.Dir, "local-setup-completed")); err != nil {
		t.Fatal(err)
	}
}
