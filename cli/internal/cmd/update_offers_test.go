package cmd

import (
	"bufio"
	"bytes"
	"io"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
	"github.com/spf13/cobra"
)

const updateTestInstance = "https://preloop.example.org"

func prepareUpdateOffer(t *testing.T, name string) AgentConfig {
	t.Helper()
	home := testenv.SetTempHome(t)
	t.Setenv("PRELOOP_CONFIRM", "")
	t.Setenv("CODEX_HOME", filepath.Join(home, ".codex"))
	t.Setenv("CLAUDE_CONFIG_DIR", filepath.Join(home, ".claude"))
	setFlagURL(t, updateTestInstance)
	return AgentConfig{Name: name, ConfigPath: filepath.Join(home, "example.json"), RuntimeState: "present"}
}

func TestUpdateOfferUsesSupportedCapabilities(t *testing.T) {
	for _, tc := range []struct {
		name string
		want []string
	}{
		{"Codex CLI", []string{"full", "approvals", "control"}},
		{"Claude Code", []string{"full", "approvals", "control"}},
		{"OpenCode", []string{"full", "approvals", "control"}},
		{"Pi", []string{"full", "approvals", "control"}},
		{"Cursor", []string{"full", "approvals"}},
		{"Gemini CLI", []string{"full"}},
		{"VSCode / Copilot", []string{"full"}},
		{"OpenClaw", []string{"full", "control"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			a := prepareUpdateOffer(t, tc.name)
			offer := updateAgentOffer(a, updateTestInstance, false)
			if !reflect.DeepEqual(offer.missing, tc.want) {
				t.Fatalf("got %v, want %v", offer.missing, tc.want)
			}
			a.RuntimeState = "missing"
			if len(updateAgentOffer(a, updateTestInstance, false).missing) != 0 {
				t.Fatal("uninstalled agent was offered")
			}
		})
	}
}

func TestUpdateOfferRespectsEarlierDecisionsAndScope(t *testing.T) {
	a := prepareUpdateOffer(t, "Codex CLI")
	state := localEnrollmentState{AgentName: a.Name, ConfigPath: a.ConfigPath, ManagedServerURL: updateTestInstance + "/mcp/v1", Level: "tools"}
	if err := saveLocalEnrollmentState(&state); err != nil {
		t.Fatal(err)
	}
	if len(updateAgentOffer(a, "https://other.example.org", false).missing) != 0 {
		t.Fatal("foreign enrollment")
	}
	if got := updateAgentOffer(a, updateTestInstance, false); len(got.missing) != 3 {
		t.Fatalf("legacy defaults suppressed offers: %v", got.missing)
	}
	for _, key := range []string{"full", "approvals"} {
		if err := setOnboardingCapabilityDeclined(a, key, true); err != nil {
			t.Fatal(err)
		}
	}
	got := updateAgentOffer(a, updateTestInstance, false)
	if !reflect.DeepEqual(got.missing, []string{"control"}) || !strings.Contains(got.command(), "agents control enable") || got.selection.Full || *got.selection.Approvals {
		t.Fatalf("wrong offer: %+v", got)
	}
	if len(updateAgentOffer(a, updateTestInstance, true).missing) != 0 {
		t.Fatal("deferred sidecar already had an actionable message")
	}
	state.OffboardArchived = true
	if err := saveLocalEnrollmentState(&state); err != nil {
		t.Fatal(err)
	}
	if len(updateAgentOffer(a, updateTestInstance, false).missing) != 0 {
		t.Fatal("archived enrollment")
	}
}

func TestUpdateOfferPromptsOnlyOnInteractiveConsent(t *testing.T) {
	for _, tc := range []struct {
		label, answer                   string
		tty, yes, auto, review, decline bool
	}{
		{label: "interactive review", tty: true, answer: "yes\n", review: true},
		{label: "decline", tty: true, answer: "n\n", decline: true},
		{label: "later", tty: true, answer: "\n"},
		{label: "eof", tty: true},
		{label: "yes flag", tty: true, yes: true, answer: "y\n"},
		{label: "pipe", answer: "yes\n"},
		{label: "auto confirm", tty: true, auto: true, answer: "y\n"},
	} {
		t.Run(tc.label, func(t *testing.T) {
			a := prepareUpdateOffer(t, "Codex CLI")
			if err := setOnboardingCapabilityDeclined(a, "control", true); err != nil {
				t.Fatal(err)
			}
			if tc.auto {
				t.Setenv("PRELOOP_CONFIRM", "1")
			}
			oldTTY, oldReview := loginTerminal, reviewUpdateOffer
			t.Cleanup(func() { loginTerminal, reviewUpdateOffer = oldTTY, oldReview })
			loginTerminal = func() bool { return tc.tty }
			reviews := 0
			reviewUpdateOffer = func(_ *cobra.Command, _ *bufio.Reader, offer updateOffer, baseURL string) error {
				reviews++
				if offer.selection.AgentControl || !offer.selection.Full || offer.selection.ReportExtensions || offer.selection.runnerEnabled() || baseURL != updateTestInstance {
					t.Fatalf("unexpected setup: %+v", offer)
				}
				return nil
			}
			cmd := &cobra.Command{}
			cmd.Flags().Bool("yes", tc.yes, "")
			var out bytes.Buffer
			input := strings.NewReader(tc.answer)
			cmd.SetIn(input)
			cmd.SetOut(&out)
			offerUpdateOnboarding(cmd, []AgentConfig{a}, nil)
			if (reviews == 1) != tc.review || declinedOnboardingCapability(a, "full") != tc.decline || declinedOnboardingCapability(a, "approvals") != tc.decline || !declinedOnboardingCapability(a, "control") {
				t.Fatalf("wrong decision: reviews=%d output=%q", reviews, out.String())
			}
			if strings.Contains(out.String(), "remote control") {
				t.Fatal("declined control offered again")
			}
			if tc.yes || !tc.tty || tc.auto {
				if input.Len() != len(tc.answer) || !strings.Contains(out.String(), "--no-agent-control") || strings.Contains(out.String(), "?") {
					t.Fatalf("unsafe unattended output: %q", out.String())
				}
			}
			if tc.decline {
				out.Reset()
				offerUpdateOnboarding(cmd, []AgentConfig{a}, nil)
				if out.Len() != 0 {
					t.Fatalf("asked again: %s", out.String())
				}
			}
		})
	}
}

func TestUpdateOfferHealthySidecarAndStoppedService(t *testing.T) {
	a := prepareUpdateOffer(t, "Codex CLI")
	spec := codexAgentControlSidecarSpec()
	if agentControlSidecarServiceFile(spec) == "" {
		t.Skip("requires service support")
	}
	state := localEnrollmentState{AgentName: a.Name, ConfigPath: a.ConfigPath, ManagedServerURL: updateTestInstance + "/mcp/v1", Level: "full", ControlEnabled: true}
	if err := saveLocalEnrollmentState(&state); err != nil {
		t.Fatal(err)
	}
	a.inventoryRoutes = &inventoryMCPRoutes{Completeness: "complete", Managed: 1}
	writeControlConfigForTest(t, spec)
	hooks := []byte(`{"hooks":{"PreToolUse":[{"hooks":[{"type":"command","command":"preloop agents permission-hook --source codex_cli"}]}]}}`)
	if err := os.WriteFile(filepath.Join(os.Getenv("CODEX_HOME"), "hooks.json"), hooks, 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(spec.ConfigPath(), []byte(`{"control_ws_url":"wss://preloop.example.org/api/v1/agents/control/ws","bearer_token":"synthetic"}`), 0600); err != nil {
		t.Fatal(err)
	}
	old := codexSidecarRunning
	t.Cleanup(func() { codexSidecarRunning = old })
	service := agentControlSidecarServiceFile(spec)
	if err := os.MkdirAll(filepath.Dir(service), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(service, nil, 0600); err != nil {
		t.Fatal(err)
	}
	running := true
	codexSidecarRunning = func(agentControlSidecarSpec) bool { return running }
	if len(updateAgentOffer(a, updateTestInstance, false).missing) != 1 {
		t.Fatal("missing plugin was ignored")
	}
	pin := runtimePins[spec.PackageName]
	writeRuntimeFixture(t, packageDir(filepath.Join(runtimePrefix(spec.Command), pin), spec.PackageName), spec.PackageName, pin, "dist/index.js")
	if got := updateAgentOffer(a, updateTestInstance, false); len(got.missing) != 0 {
		t.Fatalf("healthy integration: %+v", got)
	}
	running = false
	if got := updateAgentOffer(a, updateTestInstance, false); !reflect.DeepEqual(got.missing, []string{"control"}) {
		t.Fatalf("stopped integration: %+v", got)
	}
}

func TestUpdateOfferKeepsModelChoiceWhenAddingApprovals(t *testing.T) {
	for _, tc := range []struct{ prior, want string }{
		{"native", "native"}, {"tools", "native"}, {"spend", "spend"}, {"full", "spend"},
	} {
		t.Run(tc.prior, func(t *testing.T) {
			a := prepareUpdateOffer(t, "Codex CLI")
			state := localEnrollmentState{AgentName: a.Name, ConfigPath: a.ConfigPath,
				ManagedServerURL: updateTestInstance + "/mcp/v1", Level: tc.prior}
			if err := saveLocalEnrollmentState(&state); err != nil {
				t.Fatal(err)
			}
			if tc.want == "native" {
				if err := setOnboardingCapabilityDeclined(a, "full", true); err != nil {
					t.Fatal(err)
				}
			}
			if err := setOnboardingCapabilityDeclined(a, "control", true); err != nil {
				t.Fatal(err)
			}
			got := updateAgentOffer(a, updateTestInstance, false)
			if !reflect.DeepEqual(got.missing, []string{"approvals"}) || got.selection.level() != tc.want || got.selection.AgentControl || got.selection.ImportMCPServers {
				t.Fatalf("unexpected offer %+v", got)
			}
		})
	}
}

func TestUpdateOfferDeclinedServiceNotReinstalled(t *testing.T) {
	codex := specByName(t, "Codex CLI")
	home := setupDiscoveryHome(t)
	agentSpecs = []agentSpec{codex}
	pinClaudeNpmGlobalRoots(t, nil)
	t.Setenv("PATH", home)
	t.Setenv("OPENCLAW_STATE_DIR", filepath.Join(home, ".openclaw"))
	t.Setenv("CODEX_HOME", filepath.Join(home, ".codex"))
	runtimeExecutableProbe = func(string) (string, error) { return "example", nil }
	spec := codexAgentControlSidecarSpec()
	writeControlConfigForTest(t, spec)
	a := AgentConfig{Name: codex.Name, ConfigPath: filepath.Join(home, ".codex", "config.toml")}
	if err := os.WriteFile(a.ConfigPath, nil, 0600); err != nil {
		t.Fatal(err)
	}
	if err := setOnboardingCapabilityDeclined(a, "control", true); err != nil {
		t.Fatal(err)
	}
	pin := runtimePins[spec.PackageName]
	writeRuntimeFixture(t, packageDir(filepath.Join(runtimePrefix(spec.Command), pin), spec.PackageName), spec.PackageName, pin, "dist/index.js")
	calls := stubSidecarInstallerCalls(t)
	cmd := &cobra.Command{Use: postUpdateSetupCommand}
	cmd.SetContext(t.Context())
	cmd.Flags().Bool("yes", true, "")
	var out bytes.Buffer
	cmd.SetOut(&out)
	if err := runRuntimeReconciliation(cmd); err != nil {
		t.Fatal(err)
	}
	if *calls != 0 || strings.Contains(out.String(), "remote control") || !strings.Contains(out.String(), "--no-agent-control") {
		t.Fatalf("calls=%d out=%q", *calls, out.String())
	}
}

func TestExplicitSidecarEnableUpdatesControlChoice(t *testing.T) {
	a := prepareUpdateOffer(t, "Codex CLI")
	a.ConfigPath = defaultCodexConfigPath()
	if err := os.MkdirAll(filepath.Dir(a.ConfigPath), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(a.ConfigPath, nil, 0600); err != nil {
		t.Fatal(err)
	}
	if err := setOnboardingCapabilityDeclined(a, "control", true); err != nil {
		t.Fatal(err)
	}
	old := agentControlSidecarServiceInstaller
	t.Cleanup(func() { agentControlSidecarServiceInstaller = old })
	installErr := errAgentControlSidecarServiceUnsupported
	agentControlSidecarServiceInstaller = func(agentControlSidecarSpec, io.Writer) error { return installErr }
	spec := codexAgentControlSidecarSpec()
	cmd := &cobra.Command{}
	if err := runAgentControlSidecarEnable(spec, cmd, nil); err == nil || !declinedOnboardingCapability(a, "control") {
		t.Fatal("failed enable must preserve opt-out")
	}
	installErr = nil
	if err := runAgentControlSidecarEnable(spec, cmd, nil); err != nil {
		t.Fatal(err)
	}
	if declinedOnboardingCapability(a, "control") {
		t.Fatal("explicit enable did not restore maintenance")
	}
}

func TestUpdateSidecarWithoutServiceManager(t *testing.T) {
	testenv.SetTempHome(t)
	spec := codexAgentControlSidecarSpec()
	if !sidecarRepairNeeded(spec, "") {
		t.Fatal("missing plugin")
	}
	for _, v := range []string{"0.0.1", runtimePins[spec.PackageName]} {
		dir := packageDir(filepath.Join(runtimePrefix(spec.Command), v), spec.PackageName)
		writeRuntimeFixture(t, dir, spec.PackageName, v, "dist/index.js")
		if sidecarRepairNeeded(spec, "") != (v == "0.0.1") {
			t.Fatalf("wrong repair decision for %s", v)
		}
	}
}
