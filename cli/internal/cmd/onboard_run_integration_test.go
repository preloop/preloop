package cmd

import (
	"bufio"
	"bytes"
	"errors"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/config"
	"github.com/preloop/preloop/cli/internal/testenv"
)

// realOnboardRun plans and applies against the fake API and a temp home with
// a synthetic machine identity and stand-ins for the runtime installers.
type realOnboardRun struct {
	run     *onboardRun
	out     *bytes.Buffer
	fixture onboardFixture
	runners int
	plugins int
}

func newRealOnboardRun(t *testing.T, f onboardFixture, agents []AgentConfig, sel onboardSelection, typed string, autoApprove bool) *realOnboardRun {
	t.Helper()
	// Minimal containers have no OS machine ID. Model a workstation with an
	// ID so enrollment and inventory do not depend on host files.
	oldReader, oldInventoryReader := readMachineID, readInventoryMachineID
	readMachineID = func() (string, error) { return testMachineID, nil }
	readInventoryMachineID = readMachineID
	t.Cleanup(func() { readMachineID, readInventoryMachineID = oldReader, oldInventoryReader })
	stubAgentControlInstalled(t)
	setStdinTerminal(t, true)
	real := &realOnboardRun{out: &bytes.Buffer{}, fixture: f}
	installer := agentControlRuntimePluginInstaller
	agentControlRuntimePluginInstaller = func(agent AgentConfig, w io.Writer) map[string]interface{} {
		real.plugins++
		return installer(agent, w)
	}
	t.Cleanup(func() { agentControlRuntimePluginInstaller = installer })
	input := bufio.NewReaderSize(&typedAtTerminal{typed: typed, echo: real.out}, 16)
	sel.All = true // The fixture supplies the exact set this test exercises.
	run := newOnboardRun(f.rig.client(), f.rig.server.URL, agents, managedEnrollmentOptions{
		AutoApprove: autoApprove, LiveValidate: true, NoSidecar: true,
	}, sel, input, real.out)
	run.gather()
	if err := run.selectCandidates(nil); err != nil {
		t.Fatal(err)
	}
	run.setupRunner = func() error {
		real.runners++
		return nil
	}
	real.run = run
	return real
}

func requestIndex(requests []string, method, suffix string) []int {
	var at []int
	for index, request := range requests {
		if strings.HasPrefix(request, method+" ") && strings.HasSuffix(request, suffix) {
			at = append(at, index)
		}
	}
	return at
}

// Both unattended entry points apply tools-only setup to runnable agents.
func TestUnattendedToolsOutcomes(t *testing.T) {
	for _, mode := range []string{"--yes", "PRELOOP_CONFIRM"} {
		f, agents := newThreeAgentFixture(t)
		sel := testSelection("tools")
		real := newRealOnboardRun(t, f, agents, sel, "", mode == "--yes")
		if mode == "PRELOOP_CONFIRM" {
			t.Setenv("PRELOOP_CONFIRM", "1")
			setStdinTerminal(t, false)
			real.run.autoApprove = true
		}
		plan := real.run.plan()
		outcomes, _, _ := real.run.apply(plan)
		if len(outcomes) != 3 {
			t.Fatal("expected three agents")
		}
		for _, o := range outcomes {
			if o.Status != agentOnboardingStatusOnboarded {
				t.Errorf("%s: %s", o.Agent.Name, o.Status)
			}
		}
		if err := agentOnboardingSummaryError(outcomes); err != nil {
			t.Fatalf("%s: the previous CLI exited 0 for this fixture, got %v", mode, err)
		}
		if strings.Contains(real.out.String(), "? [") {
			t.Fatalf("%s asked a question:\n%s", mode, real.out.String())
		}
	}
}

func TestDefaultOnboardingAppliesGatewayHooksAndRunner(t *testing.T) {
	rig := newManualRigServer(t)
	home := newManualRigHome(t)
	f := onboardFixture{rig: rig, home: home}
	agent := normalizeDiscoveredAgent(AgentConfig{
		Name: "Claude Code", ConfigPath: home.settings, RuntimeState: string(agentRuntimeStatePresent),
	})
	sel, _, err := onboardSelectionFromFlags(selectionFlagsCommand(t), nil)
	if err != nil {
		t.Fatal(err)
	}
	real := newRealOnboardRun(t, f, []AgentConfig{agent}, sel, "", true)
	// The host service check must be independent of the test machine.
	real.run.runnerInstalled = false
	if err := real.run.execute(); err != nil {
		t.Fatalf("%v\n%s", err, real.out)
	}
	state, err := loadLocalEnrollmentState(agent)
	if err != nil {
		t.Fatal(err)
	}
	if hooks := checkAgentHooks(agent, state); hooks.State != checkOK {
		t.Fatalf("default approval hook status: %+v", hooks)
	}
	if state.ModelRoutingDisabled || real.runners != 1 {
		t.Fatalf("default onboarding did not apply gateway and runner:\n%s", real.out)
	}
	if !strings.Contains(real.out.String(), "See model spend:") {
		t.Fatalf("missing model spend receipt:\n%s", real.out)
	}
}

// protects=a subscription login is refused under --yes before anything is
// created; fails_when=the single-agent command returns another error, or
// any request that is not a GET is sent; no_claim=the fake API stands in
// for the server.
func TestSubscriptionRefusalUnderYesWritesNothing(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	f.home.agent.RuntimeState = string(agentRuntimeStatePresent)
	real := newRealOnboardRun(t, f, []AgentConfig{f.home.agent}, testSelection("spend"), "", true)
	real.run.single = true
	if len(real.run.candidates) != 1 {
		t.Fatalf("fixture not selected: %v", real.run.candidates)
	}
	original, _ := os.ReadFile(f.home.settings)
	err := real.run.execute()
	want := "unattended subscription OAuth transfer is prohibited before apply; use an existing account-held credential or interactive onboarding"
	if err == nil || err.Error() != want {
		t.Fatalf("want %q, got %v", want, err)
	}
	if mutations := f.rig.mutations(); len(mutations) != 0 {
		t.Fatalf("the refusal came after server writes: %v", mutations)
	}
	if after, _ := os.ReadFile(f.home.settings); string(after) != string(original) {
		t.Fatal("the refusal came after the settings file was written")
	}
}

// protects=without a terminal the plan is shown and nothing is written;
// fails_when=any request that is not a GET is sent, the plan is missing
// from the output, or the error is not the established one; no_claim=a
// stubbed terminal check stands in for a real pipe.
func TestNoTerminalWritesNothing(t *testing.T) {
	f, agents := newThreeAgentFixture(t)
	real := newRealOnboardRun(t, f, agents, testSelection("tools"), "", false)
	setStdinTerminal(t, false)
	err := real.run.execute()
	if err == nil || !strings.HasPrefix(err.Error(), noTerminalOnboardingError) {
		t.Fatalf("want the no-terminal refusal, got %v", err)
	}
	if mutations := f.rig.mutations(); len(mutations) != 0 {
		t.Fatalf("server writes without a terminal: %v", mutations)
	}
	for _, want := range []string{"Claude Code", "Codex CLI", "Cursor", "Review setup"} {
		if !strings.Contains(real.out.String(), want) {
			t.Errorf("plan misses %q:\n%s", want, real.out.String())
		}
	}
}

// protects=after the one confirmation nothing else is asked, and the three
// agents end up onboarded; fails_when=a second answer is read during
// apply, an agent is not recorded as applied, or the confirmation is not
// the only prompt; no_claim=agent kinds other than these three, and the
// prompts that only appear for OpenClaw or Claude Desktop.
func TestReviewedApplyAsksNothing(t *testing.T) {
	f, agents := newThreeAgentFixture(t)
	real := newRealOnboardRun(t, f, agents, testSelection("tools"), "\n", false)
	if err := real.run.execute(); err != nil {
		t.Fatalf("%v\n%s", err, real.out.String())
	}
	output := real.out.String()
	if got := promptCount(output); got != 1 {
		t.Fatalf("want one prompt, got %d:\n%s", got, output)
	}
	enrollments := f.rig.sent(http.MethodPost, "/enrollments")
	if len(enrollments) != 3 {
		t.Fatalf("want three enrollments, got %d:\n%s", len(enrollments), output)
	}
	for _, enrollment := range enrollments {
		if enrollment["status"] != "applied" {
			t.Fatalf("enrollment recorded %v", enrollment["status"])
		}
	}
	if !strings.Contains(output, "Set up tools for Claude Code, Codex CLI, Cursor") {
		t.Fatal("missing receipt")
	}
}

// protects=--no-model-routing onboards MCP only; fails_when=an AI model is
// created, a model binding is written, the settings file gains a gateway
// URL or key, or the row still claims model routing; no_claim=an agent
// that is already routed is not un-routed by this flag (see the CLI guide).
func TestNoModelRoutingImportsNoCredential(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	f.home.agent.RuntimeState = string(agentRuntimeStatePresent)
	sel := testSelection("tools")
	sel.setLevel("tools")
	real := newRealOnboardRun(t, f, []AgentConfig{f.home.agent}, sel, "", true)
	if err := real.run.execute(); err != nil {
		t.Fatalf("%v\n%s", err, real.out.String())
	}
	if models := f.rig.sent(http.MethodPost, "/ai-models"); len(models) != 0 {
		t.Fatalf("a model was created: %v", models)
	}
	if bindings := f.rig.sent(http.MethodPut, "/model-bindings"); len(bindings) != 0 {
		t.Fatalf("a model binding was written: %v", bindings)
	}
	for _, body := range f.rig.bodies {
		for _, item := range body {
			if text := compactJSON(item); strings.Contains(text, "sk-ant-oat01") || strings.Contains(text, "sk-ant-ort01") {
				t.Fatal("the subscription login was sent to the server")
			}
		}
	}
	doc, err := loadJSONDocument(f.home.settings)
	if err != nil {
		t.Fatal(err)
	}
	if lookupNested(doc, "env", "ANTHROPIC_BASE_URL") != nil || lookupNested(doc, "env", "ANTHROPIC_API_KEY") != nil {
		t.Fatalf("the settings file was routed anyway: %v", doc["env"])
	}
	output := real.out.String()
	if strings.Contains(output, "Claude Code   model routing") || !strings.Contains(output, "Review setup (tools)") {
		t.Fatalf("the review does not show model routing off:\n%s", output)
	}
	if strings.Contains(output, "subscription login") {
		t.Fatalf("a custody disclosure without an import:\n%s", output)
	}
}

// protects=--no-agent-control leaves the channel out and the enrollment
// whole; fails_when=the control file is written, the plugin installer
// runs, or the enrollment is not recorded as applied with the declined
// marker; no_claim=the installer is a stand-in, so "runs" means it was
// called.
func TestNoAgentControlStillCountsAsApplied(t *testing.T) {
	f := newCodexAPIKeyFixture(t)
	claude := AgentConfig{Name: "Claude Code", ConfigPath: f.home.settings, RuntimeState: string(agentRuntimeStatePresent)}
	if err := os.Remove(filepath.Join(f.home.home, ".claude", ".credentials.json")); err != nil {
		t.Fatal(err)
	}
	mustWriteRecoveryFile(t, f.home.settings, manualRigOriginalSettings)
	sel := testSelection("tools")
	sel.AgentControl = false
	real := newRealOnboardRun(t, f, []AgentConfig{claude}, sel, "", true)
	if err := real.run.execute(); err != nil {
		t.Fatalf("%v\n%s", err, real.out.String())
	}
	if real.plugins != 0 {
		t.Fatalf("the Agent Control plugin installer ran %d time(s)", real.plugins)
	}
	if _, err := os.Stat(filepath.Join(f.home.home, ".claude", "preloop-control.json")); err == nil {
		t.Fatal("the Agent Control file was written")
	}
	enrollments := f.rig.sent(http.MethodPost, "/enrollments")
	if len(enrollments) != 1 || enrollments[0]["status"] != "applied" {
		t.Fatalf("enrollments: %v", enrollments)
	}
	validation, _ := asObjectMap(enrollments[0]["validation_result"])
	if validation["control_channel_declined"] != true {
		t.Fatalf("the declined marker is missing: %v", validation)
	}
	for _, validated := range f.rig.sent(http.MethodPost, "/validate") {
		if validated["status"] == "validation_failed" {
			t.Fatalf("the enrollment was marked failed: %v", validated)
		}
	}
	output := real.out.String()
	if !strings.Contains(output, "Set up tools for Claude Code") || strings.Contains(output, "Agent Control off") {
		t.Fatalf("output:\n%s", output)
	}
}

// protects=the extension report is one request, sent last, and optional;
// fails_when=with the default the fake API receives zero or several
// reports or receives one before the last agent's enrollment; with
// --no-report-extensions it receives one; a report the server rejects
// changes the exit status or the outcomes; no_claim=the fake API accepts
// any payload; what the payload contains is checked by
// TestExtensionReportDisclosureMatchesThePayload.
func TestOnboardingSendsOneExtensionReport(t *testing.T) {
	f, agents := newThreeAgentFixture(t)
	real := newRealOnboardRun(t, f, agents[1:], reportSelection(), "", true)
	if err := real.run.execute(); err != nil {
		t.Fatalf("%v\n%s", err, real.out.String())
	}
	f.rig.mu.Lock()
	requests := append([]string{}, f.rig.requests...)
	f.rig.mu.Unlock()
	reports := requestIndex(requests, http.MethodPost, "/agents/discovery-reports")
	enrollments := requestIndex(requests, http.MethodPost, "/enrollments")
	if len(reports) != 1 || len(enrollments) != 2 || reports[0] < enrollments[1] {
		t.Fatalf("want one report after the last enrollment; reports at %v, enrollments at %v", reports, enrollments)
	}
	if !strings.Contains(real.out.String(), "Set up tools for") {
		t.Fatalf("output:\n%s", real.out.String())
	}

	off, offAgents := newThreeAgentFixture(t)
	sel := reportSelection()
	sel.ReportExtensions = false
	realOff := newRealOnboardRun(t, off, offAgents[1:], sel, "", true)
	if err := realOff.run.execute(); err != nil {
		t.Fatal(err)
	}
	if got := off.rig.sent(http.MethodPost, "/agents/discovery-reports"); len(got) != 0 {
		t.Fatalf("a report was sent with the report off: %d", len(got))
	}

	accountOff, accountOffAgents := newThreeAgentFixture(t)
	accountOff.rig.inventoryOff = true
	noInventory := newRealOnboardRun(t, accountOff, accountOffAgents[1:], reportSelection(), "\n", false)
	if err := noInventory.run.execute(); err != nil {
		t.Fatalf("an account opt-out failed onboarding: %v", err)
	}
	if got := accountOff.rig.sent(http.MethodPost, "/agents/discovery-reports"); len(got) != 0 {
		t.Fatalf("reported to an opted-out account: %d", len(got))
	}
	if transcript := noInventory.out.String(); strings.Count(transcript, inventoryDisabledNotice) != 1 || strings.Contains(transcript, "Also sends an inventory") {
		t.Fatalf("onboarding transcript:\n%s", transcript)
	}

	failing, failingAgents := newThreeAgentFixture(t)
	failing.rig.reportStatus = http.StatusForbidden
	realFailing := newRealOnboardRun(t, failing, failingAgents[1:], reportSelection(), "", true)
	if err := realFailing.run.execute(); err != nil {
		t.Fatalf("a rejected report failed onboarding: %v", err)
	}
	output := strings.Join(strings.Fields(realFailing.out.String()), " ")
	if !strings.Contains(output, "extension report not sent") || !strings.Contains(output, "Set up tools for") {
		t.Fatalf("output:\n%s", realFailing.out.String())
	}
}

// protects=the one line about the extension report says what is sent;
// fails_when=a category the line names (name, version, content hash,
// description, author; plugin, skill, hook, command) is missing from the
// report built for a fixture, or something the full text rules out (a path
// in clear, an MCP server name, a hook argument) is in it; no_claim=the
// fixture has one skill, one command, one hook and one plugin; the upload
// of redacted text is a second request with its own tests
// (agents_extension_content_test.go).
func TestExtensionReportDisclosureMatchesThePayload(t *testing.T) {
	skipIfRootOrWindows(t)
	rig := newManualRigServer(t)
	// The collector hashes a name and withholds a description that contains
	// any part of the home directory's path, so the fixture lives under a
	// path whose parts appear in none of its names.
	home, err := os.MkdirTemp("/tmp", "qz")
	if err != nil {
		t.Skipf("no /tmp to build the fixture in: %v", err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(home) })
	testenv.SetHome(t, home)
	t.Setenv("PATH", t.TempDir())
	// Avoid discovering app bundles installed on the developer's host.
	previousStat := inventoryProbes.Stat
	inventoryProbes.Stat = func(path string) (os.FileInfo, error) {
		if !strings.HasPrefix(path, home+string(os.PathSeparator)) {
			return nil, os.ErrNotExist
		}
		return previousStat(path)
	}
	t.Cleanup(func() { inventoryProbes.Stat = previousStat })
	f := onboardFixture{rig: rig, home: manualRigHome{home: home, settings: filepath.Join(home, ".claude", "settings.json")}}
	mustWriteRecoveryFile(t, filepath.Join(home, ".claude", "skills", "release-notes", "SKILL.md"),
		"---\nname: release-notes\ndescription: Drafts release notes from merged changes.\n---\nBody kept on this machine.\n")
	mustWriteRecoveryFile(t, filepath.Join(home, ".claude", "commands", "sort-issues.md"),
		"---\ndescription: Sorts new issues.\n---\nCommand body kept on this machine.\n")
	mustWriteRecoveryFile(t, f.home.settings, `{
  "model": "claude-sonnet-4-5",
  "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "audit-hook --secret-flag synthetic-argument"}]}]},
  "mcpServers": {"internal-tracker": {"command": "tracker-mcp", "args": ["--workspace", "synthetic-workspace"]}}
}`)
	var detail bytes.Buffer
	previous := discoveryNoExtensionContent
	discoveryNoExtensionContent = true
	t.Cleanup(func() { discoveryNoExtensionContent = previous })
	prepared, err := prepareDiscoveryReport(f.rig.client(), "synthetic-device", true)
	if err != nil {
		t.Fatal(err)
	}
	line := prepared.disclosure().Short
	if !strings.Contains(line, "1 agent and 3 extensions found on it (text of 0, redacted)") {
		t.Fatalf("inventory disclosure: %s", line)
	}
	if got := f.rig.sent(http.MethodPost, "/agents/discovery-reports"); len(got) != 0 {
		t.Fatal("preview sent the inventory before confirmation")
	}
	if _, err := prepared.send(f.rig.client(), &detail); err != nil {
		t.Fatal(err)
	}
	sent := f.rig.sent(http.MethodPost, "/agents/discovery-reports")
	if len(sent) != 1 {
		t.Fatalf("want one report, got %d", len(sent))
	}
	payload := compactJSON(sent[0])

	for _, want := range []string{`"kind":"skill"`, `"kind":"command"`, `"kind":"hook"`, `"release-notes"`, `"content_hash"`, "Drafts release notes from merged changes.", `"executable":"audit-hook"`, `"mcp_server_count":1`} {
		if !strings.Contains(payload, want) {
			t.Errorf("the report misses %s, which the disclosure describes:\n%s", want, payload)
		}
	}
	for _, excluded := range []string{home, "internal-tracker", "synthetic-workspace", "--secret-flag", "synthetic-argument", "kept on this machine"} {
		if strings.Contains(payload, excluded) {
			t.Errorf("the report contains %q, which the disclosure rules out", excluded)
		}
	}
	full := extensionReportFullText()
	for _, want := range []string{"--no-report-extensions", "PRELOOP_DISCOVERY_REPORT=0", "standalone MCP servers", "hook arguments", discoveryReportDocsURL} {
		if !strings.Contains(full, want) {
			t.Errorf("the full text misses %q", want)
		}
	}
}

// protects=a refused report is one line of the step list; fails_when=the
// server's response body spills over several rows; no_claim=stand-in
// report sender.
func TestRefusedReportIsOneShortLine(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents()[:1], reportSelection(), "", true)
	fake.reportErr = errors.New("failed to send discovery report: API error (status 422): " + strings.Repeat(`{"detail":"synthetic"} `, 40))
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	rows := 0
	inReport := false
	for _, line := range strings.Split(fake.out.String(), "\n") {
		if strings.Contains(line, "extension report not sent") {
			inReport = true
		} else if inReport && !strings.HasPrefix(line, "                    ") {
			inReport = false
		}
		if inReport {
			rows++
		}
	}
	if rows == 0 || rows > 3 {
		t.Fatalf("the refusal takes %d rows:\n%s", rows, fake.out.String())
	}
}

// protects=--no-model-routing reads no model credential; fails_when=a
// stored subscription login that is unreadable or stale blocks an MCP-only
// onboarding, or is sent anywhere; no_claim=the macOS keychain is not
// exercised (the fixture has a credentials file); the guard skips the
// preflight that would ask it.
func TestNoModelRoutingIgnoresABrokenStoredLogin(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	f.home.agent.RuntimeState = string(agentRuntimeStatePresent)
	mustWriteRecoveryFile(t, filepath.Join(f.home.home, ".claude", ".credentials.json"), "not a credentials file")

	sel := testSelection("spend")
	routed := newRealOnboardRun(t, f, []AgentConfig{f.home.agent}, sel, "", true)
	routed.run.single = true
	if err := routed.run.execute(); err == nil {
		t.Fatal("with model routing a broken stored login must stop onboarding (the fixture is not broken enough)")
	}
	if mutations := f.rig.mutations(); len(mutations) != 0 {
		t.Fatalf("the refusal came after server writes: %v", mutations)
	}

	sel.setLevel("tools")
	mcpOnly := newRealOnboardRun(t, f, []AgentConfig{f.home.agent}, sel, "", true)
	mcpOnly.run.single = true
	if err := mcpOnly.run.execute(); err != nil {
		t.Fatalf("an MCP-only onboarding must not look at the stored login: %v\n%s", err, mcpOnly.out.String())
	}
	if !strings.Contains(mcpOnly.out.String(), "Set up tools for Claude Code") {
		t.Fatalf("output:\n%s", mcpOnly.out.String())
	}
	if models := f.rig.sent(http.MethodPost, "/ai-models"); len(models) != 0 {
		t.Fatalf("a model was created: %v", models)
	}
}

// protects=the review says when it will change an agent's allowed models,
// and apply then does exactly that; fails_when=for an existing agent whose
// allowed models exclude the routed model the plan line is missing, the
// model is not added on apply, a question is asked about it, or under --yes
// (which never added it) it is added; no_claim=the fake API stores the list
// it is given without the server's validation.
func TestReviewAddsTheRoutedModelToAllowedModels(t *testing.T) {
	for _, underYes := range []bool{false, true} {
		rig := newManualRigServer(t)
		home := newManualRigHome(t)
		previousURL, previousToken := FlagURL, FlagToken
		FlagURL, FlagToken = "", ""
		t.Cleanup(func() { FlagURL, FlagToken = previousURL, previousToken })
		f := onboardFixture{rig: rig, home: home}
		agent := normalizeDiscoveredAgent(AgentConfig{Name: "Claude Code", ConfigPath: home.settings, RuntimeState: string(agentRuntimeStatePresent)})
		rig.agents = append(rig.agents, map[string]interface{}{
			"id": "agent-1", "display_name": "Claude Code", "session_source_type": runtimeSessionSourceTypeForAgent(agent.Name),
			"session_source_id": runtimePrincipalIDForAgent(agent), "lifecycle_state": "active", "managed_mcp_servers": []string{},
		})
		rig.allowedModels = []string{"example/other-model"}
		typed := "\n"
		if underYes {
			typed = ""
		}
		real := newRealOnboardRun(t, f, []AgentConfig{agent}, testSelection("spend"), typed, underYes)
		if err := real.run.execute(); err != nil {
			t.Fatalf("yes=%v: %v\n%s", underYes, err, real.out.String())
		}
		output := strings.Join(strings.Fields(real.out.String()), " ")
		line := "adds anthropic/claude-sonnet-4-5 to this agent's allowed models"
		added := containsString(rig.allowedModels, "anthropic/claude-sonnet-4-5")
		if underYes {
			if strings.Contains(output, line) || added {
				t.Fatalf("--yes must only note the mismatch, as before: added=%v\n%s", added, real.out.String())
			}
			continue
		}
		if !strings.Contains(output, line) {
			t.Fatalf("the review does not say it will change the allowed models:\n%s", real.out.String())
		}
		if !added || !containsString(rig.allowedModels, "example/other-model") {
			t.Fatalf("allowed models after apply: %v", rig.allowedModels)
		}
		if got := promptCount(real.out.String()); got != 1 {
			t.Fatalf("want only the review's question, got %d prompts:\n%s", got, real.out.String())
		}
	}
}

// protects=a runner chosen in the review is installed without another
// question; fails_when=the real runner setup, called after the review,
// prompts for the flow-run choice or for local models, does not store a
// flow-run choice, or stores another one than the flag asked for; no_claim=
// the service installer and starter are stand-ins, so no service is
// installed.
func TestRunnerFromTheReviewAsksNothing(t *testing.T) {
	for chosen, want := range map[string]string{"": "ask_me", "never": "never"} {
		sel := testSelection("tools")
		yes := true
		sel.Runner = &yes
		sel.RunnerConsent = chosen
		fake := newFakeOnboardRun(t, threeAgents()[:1], sel, "\nUNREAD\n", false)
		oldInstall, oldStart := setupInstallRunner, setupStartRunner
		installs := 0
		setupInstallRunner = func(io.Writer) error {
			installs++
			return nil
		}
		setupStartRunner = func() error { return errors.New("synthetic: the service stays stopped") }
		t.Cleanup(func() { setupInstallRunner, setupStartRunner = oldInstall, oldStart })
		// The real setup, not the harness's stand-in.
		fake.run.setupRunner = newOnboardRun(nil, fake.run.baseURL, nil, managedEnrollmentOptions{}, sel, fake.run.input, fake.out).setupRunner
		if err := fake.run.execute(); err != nil {
			t.Fatalf("consent %q: %v\n%s", chosen, err, fake.out.String())
		}
		if installs != 1 {
			t.Fatalf("consent %q: the runner was installed %d time(s)\n%s", chosen, installs, fake.out.String())
		}
		if got := promptCount(fake.out.String()); got != 1 || fake.typed.typed != "UNREAD\n" {
			t.Fatalf("consent %q: the runner asked something (prompts=%d, unread=%q):\n%s", chosen, got, fake.typed.typed, fake.out.String())
		}
		stored, _, err := config.RunnerFlowExecutionConsent()
		if err != nil || stored != want {
			t.Fatalf("consent %q: stored %q, want %q (%v)", chosen, stored, want, err)
		}
	}
}

func TestClaudeOnboardingCreatesMissingSettings(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	for _, path := range []string{f.home.settings, filepath.Join(f.home.home, ".claude", ".credentials.json")} {
		if err := os.Remove(path); err != nil {
			t.Fatal(err)
		}
	}
	f.home.agent.RuntimeState = string(agentRuntimeStatePresent)
	t.Setenv("ANTHROPIC_MODEL", "claude-sonnet-4-5")
	t.Setenv("ANTHROPIC_API_KEY", "sk-ant-api03-synthetic-onboarding")
	sel := testSelection("spend")
	sel.AgentControl = false
	real := newRealOnboardRun(t, f, []AgentConfig{f.home.agent}, sel, "", true)
	real.run.single = true
	if err := real.run.execute(); err != nil {
		t.Fatalf("%v\n%s", err, real.out.String())
	}
	doc, err := loadJSONDocument(f.home.settings)
	if err != nil {
		t.Fatalf("read applied settings: %v\n%s", err, real.out.String())
	}
	if lookupNested(doc, "env", "ANTHROPIC_BASE_URL") == nil {
		t.Fatal("new settings file has no gateway route")
	}
}

func TestClaudeBuiltInPreviewMatchesAppliedFamilyPins(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	f.home.agent.RuntimeState = string(agentRuntimeStatePresent)
	const alias = "anthropic/claude-sonnet-4-6"
	f.rig.models = []map[string]interface{}{{
		"id": "example-built-in", "name": "Claude Sonnet 4.6", "provider_name": "anthropic",
		"model_identifier": "claude-sonnet-4-6", "is_built_in": true, "has_api_key": true,
		"meta_data": map[string]interface{}{"gateway": map[string]interface{}{"model_alias": alias, "enabled": true}},
	}}
	sel := testSelection("spend")
	sel.Model = alias
	real := newRealOnboardRun(t, f, []AgentConfig{f.home.agent}, sel, "", true)
	real.run.base.SkipLiveValidate = true

	plan := real.run.plan()
	if len(plan.Agents) != 1 || plan.Agents[0].ModelAlias != alias {
		t.Fatal("expected to preview the selected built-in")
	}
	if err := real.run.execute(); err != nil {
		t.Fatal(err)
	}
	applied, err := loadAgentConfigDocument(f.home.agent)
	if err != nil {
		t.Fatal(err)
	}
	preview := plan.Agents[0].state.mcp.ManagedDocument
	for _, family := range claudeModelFamilies {
		got := lookupString(applied, "env", family.envKey)
		want := lookupString(preview, "env", family.envKey)
		if got != want {
			t.Errorf("%s differs between review and apply", family.envKey)
		}
	}
	updates := f.rig.sent(http.MethodPut, "/ai-models/example-built-in")
	creates := f.rig.sent(http.MethodPost, "/ai-models")
	if len(updates) != 0 || len(creates) != 0 {
		t.Fatal("binding a built-in wrote to the model catalog")
	}
}

// protects=choosing approval hooks (choice 2) says in the review what they
// do; fails_when=the native review omits which calls go to Preloop or what
// an unanswered request does; no_claim=the wording of other levels.
func TestNativeReviewSaysWhatApprovalHooksDo(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	f.home.agent.RuntimeState = string(agentRuntimeStatePresent)
	sel := testSelection("native")
	sel.setLevel("native")
	real := newRealOnboardRun(t, f, []AgentConfig{f.home.agent}, sel, "", true)
	real.run.showReview(real.run.plan())
	output := real.out.String()
	for _, want := range []string{"Review setup (native)", "Approval hooks: Preloop checks shell commands", "auto-approve escalations"} {
		if !strings.Contains(output, want) {
			t.Fatalf("the native review misses %q:\n%s", want, output)
		}
	}
}
