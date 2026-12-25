package cmd

import (
	"context"
	"fmt"
	"github.com/preloop/preloop/cli/internal/testenv"
	"net/url"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestDiscoverySummaryAccountsForEveryAgent(t *testing.T) {
	agents := []AgentConfig{
		{Name: "Cursor", ConfigPath: "/cursor", RuntimeState: "present", IsOnboarded: true, OnboardingState: "mcp_proxy_only"},
		{Name: "Antigravity", ConfigPath: "/antigravity", RuntimeState: "present", IsOnboarded: true, OnboardingState: "mcp_proxy_only"},
		{Name: "Pi", ConfigPath: "/pi", RuntimeState: "missing"},
		{Name: "Claude Code", ConfigPath: "/claude"},
	}
	outcomes := completeDiscoveryOutcomes(agents, []agentOnboardingOutcome{{Agent: agents[3], Status: agentOnboardingStatusPartial, Reason: "probe timed out"}})
	if len(outcomes) != len(agents) {
		t.Fatalf("missing rows: %+v", outcomes)
	}
	for i, want := range []string{"unchanged", "unchanged", "skipped", "partial"} {
		if outcomes[i].Status != want {
			t.Fatalf("row %d: %+v", i, outcomes[i])
		}
	}
	for _, want := range []string{"Managed MCP bridge configured", "model routing: unsupported", "--approvals"} {
		if !strings.Contains(outcomes[0].Reason, want) {
			t.Errorf("missing %q: %s", want, outcomes[0].Reason)
		}
	}
	if !strings.Contains(outcomes[1].Reason, "native approvals unsupported") {
		t.Fatal(outcomes[1].Reason)
	}
}

func TestSkippedDiscoveryRowsDoNotHideFailures(t *testing.T) {
	if err := agentOnboardingSummaryError([]agentOnboardingOutcome{{Status: "skipped"}, {Status: "failed"}}); err == nil {
		t.Fatal("skipped row hid failure")
	}
	if err := agentOnboardingSummaryError([]agentOnboardingOutcome{{Status: "skipped"}}); err != nil {
		t.Fatal(err)
	}
}

func TestValidationTimeoutIsInconclusiveWithoutClaimingVerification(t *testing.T) {
	err := fmt.Errorf("request failed: %w", &url.Error{Op: "Post", URL: "https://example.com", Err: context.DeadlineExceeded})
	if !isLiveValidationTimeout(err) {
		t.Fatal("wrapped HTTP timeout not classified")
	}
	if isLiveValidationTimeout(fmt.Errorf("invalid credential")) {
		t.Fatal("auth error classified as timeout")
	}
	validation := map[string]interface{}{"live_validation_status": "timeout"}
	if !liveValidationStatusInconclusive(validation) {
		t.Fatal("timeout proves nothing about the enrollment")
	}
	if liveValidationStatusGatewayVerified(validation) {
		t.Fatal("timeout does not verify routing")
	}
	agent := AgentConfig{Name: "Claude Code"}
	outcomes := []agentOnboardingOutcome{{Agent: agent, Status: agentOnboardingStatusOnboarded}}
	applyLiveValidationOutcomesToSummary(outcomes, []deferredLiveValidationResult{{Agent: agent, Err: err, Outcome: &managedLiveValidationOutcome{Attempted: true, ValidationResult: validation}}})
	if outcomes[0].Status != agentOnboardingStatusPartial || !strings.Contains(outcomes[0].Reason, "no answer arrived in time") {
		t.Fatal(outcomes)
	}
}

func TestWindsurfNotActivelyDiscovered(t *testing.T) {
	for _, spec := range agentSpecs {
		if spec.Name == "Windsurf" {
			t.Fatal("retired Windsurf spec remains")
		}
	}
}

func TestRepairedConfigOverridesSavedRollbackBeforeValidation(t *testing.T) {
	saved := map[string]interface{}{"gateway_provider_ok": false, "gateway_base_url_ok": false, "gateway_token_ok": false, "live_validation_gateway_rolled_back": true, "live_validation_skip_reason": "old missing gateway"}
	current := map[string]interface{}{"preloop_server_present": true, "gateway_provider_ok": true, "gateway_base_url_ok": true, "gateway_token_ok": true}
	inputs := currentLiveValidationInputs(saved, current)
	if reason := missingManagedGatewayValidationPrerequisite(inputs); reason != "" {
		t.Fatal(reason)
	}
	if liveValidationGatewayRolledBack(inputs) {
		t.Fatal("stale rollback survived repaired config")
	}
	if _, ok := inputs["live_validation_skip_reason"]; ok {
		t.Fatal("stale skip reason survived new validation")
	}
	if saved["gateway_provider_ok"] != false {
		t.Fatal("saved result was mutated")
	}
}

func TestVSCodeBootstrapMatchesInstalledVariant(t *testing.T) {
	for command, app := range map[string]string{"code": "Code", "code-insiders": "Code - Insiders", "codium": "VSCodium"} {
		t.Run(command, func(t *testing.T) {
			home := t.TempDir()
			testenv.SetHome(t, home)
			t.Setenv("APPDATA", filepath.Join(home, "AppData"))
			t.Setenv("XDG_CONFIG_HOME", filepath.Join(home, ".config"))
			previous := runtimeExecutableProbe
			runtimeExecutableProbe = func(candidate string) (string, error) {
				if candidate == command {
					return "/bin/" + candidate, nil
				}
				return "", exec.ErrNotFound
			}
			t.Cleanup(func() { runtimeExecutableProbe = previous })
			path, ok := detectInstalledAgent(home, specByName(t, "VSCode / Copilot"))
			if !ok || filepath.Base(filepath.Dir(filepath.Dir(path))) != app {
				t.Fatalf("%s: %q, %v", command, path, ok)
			}
		})
	}
}

func TestRetiredWindsurfEnrollmentRemainsUndoable(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	if got := appendRetiredEnrolledAgents(nil); len(got) != 0 {
		t.Fatal("unenrolled retired app surfaced")
	}
	path := filepath.Join(home, ".codeium", "windsurf", "mcp_config.json")
	if err := saveLocalEnrollmentState(&localEnrollmentState{AgentName: "Windsurf", ConfigPath: path, DisplayName: "Legacy editor"}); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"Windsurf", "Legacy editor"} {
		agent, err := findDiscoveredAgent(appendRetiredEnrolledAgents(nil), name)
		if err != nil || agent.ConfigPath != path {
			t.Fatalf("%s: %+v %v", name, agent, err)
		}
	}
}
