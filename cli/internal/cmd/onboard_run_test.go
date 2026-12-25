package cmd

import (
	"bufio"
	"bytes"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"

	"github.com/preloop/preloop/cli/internal/api"
	"path/filepath"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
	"github.com/spf13/cobra"
)

// fakeOnboardRun is an onboarding run whose planning and applying are
// stand-ins: it exercises selection, the review, ordering, the outcome
// rules and the output, without a server or an agent on disk.
type fakeOnboardRun struct {
	run         *onboardRun
	out         *bytes.Buffer
	applied     []string
	appliedOpts map[string]managedEnrollmentOptions
	applyErrors map[string]error
	subscribed  map[string]bool
	reports     int
	reportErr   error
	runners     int
	typed       *typedAtTerminal
}

func newFakeOnboardRun(t *testing.T, agents []AgentConfig, sel onboardSelection, typed string, autoApprove bool) *fakeOnboardRun {
	t.Helper()
	testenv.SetTempHome(t)
	t.Setenv("PRELOOP_CONFIRM", "")
	// --yes is typed at a terminal too; tests of a missing terminal say so.
	setStdinTerminal(t, true)
	fake := &fakeOnboardRun{
		out:         &bytes.Buffer{},
		appliedOpts: map[string]managedEnrollmentOptions{},
		subscribed:  map[string]bool{},
	}
	fake.typed = &typedAtTerminal{typed: typed, echo: fake.out}
	run := newOnboardRun(nil, "https://preloop.example.com", agents, managedEnrollmentOptions{
		AutoApprove: autoApprove, LiveValidate: true, SkipLiveValidate: true,
	}, sel, bufio.NewReaderSize(fake.typed, 16), fake.out)
	run.candidates = append([]AgentConfig{}, agents...)
	run.prepareReport = func() (preparedDiscoveryReport, error) {
		report := discoveryReportRequest{Candidates: make([]discoveryReportCandidate, len(agents))}
		extensions := make([]inventoryExtension, 4)
		if len(report.Candidates) > 0 {
			report.Candidates[0].Extensions = &extensions
		}
		return preparedDiscoveryReport{report: report, previewCount: 2}, nil
	}
	run.planAgent = func(agent AgentConfig, opts managedEnrollmentOptions) (*enrollmentPlanState, error) {
		state := &enrollmentPlanState{agent: agent, opts: opts, baseURL: run.baseURL}
		state.mcp.Agent = agent
		if supportsManagedGateway(agent) && !opts.NoModelRouting {
			state.managedGatewayEnabled = true
			state.mcp.ManagedModelAlias = "example/model-large"
			state.custody = []credentialCustody{{Kind: "API key", RequiredImport: true}}
			if fake.subscribed[agent.Name] {
				state.custody = []credentialCustody{{Kind: "subscription OAuth", RequiredImport: true, SubscriptionTransfer: true, SubscriptionLineage: true}}
			}
		}
		state.blocked = validateCredentialCustody(state.custody, opts)
		return state, nil
	}
	run.applyAgent = func(state *enrollmentPlanState, ui *enrollmentUI) error {
		name := state.agent.Name
		fake.applied = append(fake.applied, name)
		fake.appliedOpts[name] = state.opts
		if err := fake.applyErrors[name]; err != nil {
			return err
		}
		ui.step(stepPrepare, stepStatusOK, "agent and key created in Preloop")
		ui.receipt(agentReceipt{DisplayName: resolveAgentDisplayName(state.agent), Headline: "✓ Onboarded " + resolveAgentDisplayName(state.agent), Onboarded: true})
		return nil
	}
	run.sendReport = func(io.Writer) (discoveryReportSummary, error) {
		fake.reports++
		return discoveryReportSummary{Agents: len(agents), Extensions: 4}, fake.reportErr
	}
	run.setupRunner = func() error {
		fake.runners++
		return nil
	}
	run.probeAgents = func([]AgentConfig, io.Writer) []deferredLiveValidationResult { return nil }
	fake.run = run
	return fake
}

// threeAgents are synthetic agents that count as installed and signed in on
// every machine: without the stamped states the test would depend on what
// the machine running it has installed.
func testSelection(level string) onboardSelection {
	s := defaultOnboardSelection()
	s.setLevel(level)
	s.ReportExtensions = false
	return s
}

// toolsOnlySelection is tools with --no-agent-control: MCP and nothing else.
func toolsOnlySelection() onboardSelection {
	s := testSelection("tools")
	s.AgentControl = false
	s.controlChosen = true
	return s
}

func reportSelection() onboardSelection {
	s := testSelection("tools")
	s.ReportExtensions = true
	return s
}

func threeAgents() []AgentConfig {
	present := string(agentRuntimeStatePresent)
	return []AgentConfig{
		{Name: "Claude Code", ConfigPath: "/tmp/synthetic/claude/settings.json", AuthState: string(agentAuthStateReady), RuntimeState: present},
		{Name: "Codex CLI", ConfigPath: "/tmp/synthetic/codex/config.toml", AuthState: string(agentAuthStateReady), RuntimeState: present},
		{Name: "Cursor", ConfigPath: "/tmp/synthetic/cursor/mcp.json", RuntimeState: present},
	}
}

func TestReviewApprovalDestinationBeforeEnable(t *testing.T) {
	for _, tc := range []struct{ body, want string }{
		{`{"enforced":true,"destinations":[]}`, "No notification destination"},
		{`{"enforced":true,"destinations":["Mobile push"]}`, "Mobile push"},
	} {
		t.Run(tc.want, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
				if req.URL.Path != api.RESTPrefix+"/account/approval-readiness" {
					http.NotFound(w, req)
					return
				}
				fmt.Fprint(w, tc.body)
			}))
			defer server.Close()
			fake := newFakeOnboardRun(t, threeAgents()[:1], testSelection("native"), "?\nn\n", false)
			fake.run.client = api.NewClientWithToken(server.URL, "test-token")
			if err := fake.run.execute(); err != nil {
				t.Fatal(err)
			}
			_, after, ok := strings.Cut(fake.out.String(), "Set up 1 agent?")
			if !ok || !strings.Contains(after, tc.want) {
				t.Fatalf("missing destination at selection or review:\n%s", fake.out)
			}
			if strings.Contains(tc.body, "[]") {
				for _, want := range []string{"Approvals are on: each native tool call waits for a person at https://preloop.example.com/console/approvals.", "Off: auto-approve (recorded)", "notification-preferences"} {
					if !strings.Contains(strings.Join(strings.Fields(after), " "), want) {
						t.Errorf("missing %q in:\n%s", want, after)
					}
				}
			}
		})
	}
}

func promptCount(output string) int {
	count := 0
	for _, line := range strings.Split(output, "\n") {
		trimmed := strings.TrimSpace(line)
		if strings.HasSuffix(trimmed, ":") && (strings.Contains(trimmed, "?") || strings.Contains(trimmed, "[")) {
			count++
		}
	}
	return count
}

// protects=one question for the whole run; fails_when=a run over three
// agents on a terminal asks anything besides the single confirmation when
// the defaults are accepted, reads more than one line of input, applies
// fewer than three agents, or prints more than 24 rows before the
// confirmation; no_claim=planning and applying are stand-ins, so this does
// not show that real enrollment asks nothing (TestReviewedApplyAsksNothing
// does, for the cases it covers).
func TestRunAsksExactlyOneQuestion(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents(), testSelection("tools"), "\nUNREAD\n", false)
	fake.subscribed["Claude Code"] = true
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	output := fake.out.String()
	if got := strings.Count(output, "Set up 3 agents? [Y/n/e]:"); got != 1 {
		t.Fatalf("want the confirmation once, got %d:\n%s", got, output)
	}
	if got := promptCount(output); got != 1 {
		t.Fatalf("want one prompt, got %d:\n%s", got, output)
	}
	if fake.typed.typed != "UNREAD\n" {
		t.Fatalf("more than one answer was read; left %q", fake.typed.typed)
	}
	if strings.Join(fake.applied, ",") != "Claude Code,Codex CLI,Cursor" {
		t.Fatalf("applied %v", fake.applied)
	}
	before := output[:strings.Index(output, "Set up 3 agents?")]
	if rows := renderedRows(before, 80); rows > 24 {
		t.Fatalf("%d rows before the confirmation, limit 24:\n%s", rows, before)
	}
	if fake.reports != 0 || fake.runners != 0 {
		t.Fatal("optional setup ran")
	}
	assertOnboardGolden(t, "review_three_agents.golden", output)
}

// protects=cancelling changes nothing; fails_when=answering n applies an
// agent, sends a report, or does not say "Nothing was changed."; no_claim=
// stand-in apply, so "nothing" here means no apply call was made.
func TestReviewCancelChangesNothing(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents(), testSelection("tools"), "n\n", false)
	if err := fake.run.execute(); err != nil {
		t.Fatalf("cancel is not an error: %v", err)
	}
	if len(fake.applied) != 0 || fake.reports != 0 || fake.runners != 0 {
		t.Fatalf("cancel still acted: applied=%v reports=%d runners=%d", fake.applied, fake.reports, fake.runners)
	}
	if !strings.Contains(fake.out.String(), "Nothing was changed.") {
		t.Fatalf("output:\n%s", fake.out.String())
	}
}

// protects=the full text stays one key away; fails_when=e does not print
// what the extension report sends and how to stop it, or does not ask
// again afterwards; no_claim=the per-agent custody and plan text needs a
// real plan (TestExplainKeepsCustodyAndPlanTextByteIdentical covers it).
func TestReviewExplainPrintsTheFullTextAndAsksAgain(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents()[:1], reportSelection(), "?\n\n", false)
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	output := fake.out.String()
	if strings.Count(output, "Set up 1 agent? [Y/n/e]:") != 2 {
		t.Fatalf("want the question asked again after e:\n%s", output)
	}
	for _, want := range []string{"Extension report (on by default", "--no-report-extensions", "PRELOOP_DISCOVERY_REPORT=0", "standalone MCP servers"} {
		if !strings.Contains(output, want) {
			t.Errorf("explain misses %q:\n%s", want, output)
		}
	}
	if len(fake.applied) != 1 {
		t.Fatalf("applied %v", fake.applied)
	}
}

// protects=one option can be changed without the old question per agent;
// fails_when=deselecting an agent in "change" still applies it, the
// options chosen there do not reach apply, the plan is not shown again, or
// the unselected agent is missing from the summary; no_claim=stand-in
// apply; names and models are covered by TestReviewChangeNamesAndModels.
func TestReviewChangeDeselectsAnAgentAndSetsOptions(t *testing.T) {
	// Edit, choose agents 1 and 3, switch to native, then apply.
	fake := newFakeOnboardRun(t, threeAgents(), testSelection("tools"), "e\n1 3\n2\n\n", false)
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	output := fake.out.String()
	if strings.Join(fake.applied, ",") != "Claude Code,Cursor" {
		t.Fatalf("applied %v\n%s", fake.applied, output)
	}
	if !strings.Contains(output, "Left out of this setup") {
		t.Fatalf("the unselected agent is missing from the summary:\n%s", output)
	}
	claude := fake.appliedOpts["Claude Code"]
	if !claude.NoAgentControl || !claude.NoModelRouting || !claude.Approvals {
		t.Fatalf("options did not reach apply: %+v", claude)
	}
	if fake.reports != 0 {
		t.Fatal("editing the setup switched inventory reporting on")
	}
	if !strings.Contains(output, "Set up 2 agents? [Y/n/e]") {
		t.Fatal("edited count missing")
	}
}

func TestLevelAndLegacyFlags(t *testing.T) {
	t.Setenv(discoveryReportEnv, "")
	for _, tc := range []struct {
		args  []string
		level string
	}{
		{nil, "full"}, {[]string{"--level", "tools"}, "tools"}, {[]string{"--level", "native"}, "native"}, {[]string{"--level", "spend"}, "spend"}, {[]string{"--no-model-routing"}, "tools"}, {[]string{"--governance-only"}, "native"}, {[]string{"--approvals"}, "native"}, {[]string{"--model", "example/model"}, "spend"},
	} {
		s, _, err := onboardSelectionFromFlags(selectionFlagsCommand(t, tc.args...), nil)
		if err != nil || s.level() != tc.level || s.AgentControl != (tc.level != "native") || !s.ReportExtensions {
			t.Errorf("%v: level %s, error %v", tc.args, s.level(), err)
		}
	}
	for _, args := range [][]string{{"--level", "invalid"}, {"--level", "tools", "--approvals"}, {"--level", "tools", "--model", "example/model"}} {
		if _, _, err := onboardSelectionFromFlags(selectionFlagsCommand(t, args...), nil); err == nil {
			t.Errorf("accepted incompatible flags %v", args)
		}
	}
}

func TestSpendReviewSkipsUnsupportedAgents(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents(), testSelection("spend"), "", true)
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	if strings.Join(fake.applied, ",") != "Claude Code,Codex CLI" || !strings.Contains(fake.out.String(), "[ ] Cursor") {
		t.Fatal("spend was offered for an unsupported agent")
	}
}

// protects=--yes and PRELOOP_CONFIRM keep their meaning; fails_when=either
// asks a question, skips an already onboarded or outdated agent, enables
// approval hooks without --approvals, installs the runner, or does not
// print the plan first; no_claim=stand-in apply; the outcome list against
// the previous CLI is TestYesOutcomesMatchThePreviousCLI.
func TestRunUnderYesAppliesEveryAgentWithoutAsking(t *testing.T) {
	agents := []AgentConfig{
		{Name: "Cursor", ConfigPath: "/tmp/synthetic/cursor.json", IsOnboarded: true, RuntimeState: string(agentRuntimeStatePresent)},
		{Name: "Gemini CLI", ConfigPath: "/tmp/synthetic/gemini.json", IsOnboarded: true, ReonboardRecommended: true, DriftReasons: []string{"stale"}, RuntimeState: string(agentRuntimeStatePresent), AuthState: string(agentAuthStateReady)},
		{Name: "Codex CLI", ConfigPath: "/tmp/synthetic/codex.toml", RuntimeState: string(agentRuntimeStatePresent), AuthState: string(agentAuthStateReady)},
	}
	for _, mode := range []string{"--yes", "PRELOOP_CONFIRM"} {
		fake := newFakeOnboardRun(t, agents, testSelection("tools"), "", mode == "--yes")
		if mode == "PRELOOP_CONFIRM" {
			t.Setenv("PRELOOP_CONFIRM", "1")
			setStdinTerminal(t, false)
			fake.run.autoApprove = true
		}
		if err := fake.run.execute(); err != nil {
			t.Fatalf("%s: %v", mode, err)
		}
		output := fake.out.String()
		if len(fake.applied) != 3 {
			t.Fatalf("%s: applied %v", mode, fake.applied)
		}
		if promptCount(output) != 0 || strings.Contains(output, "c change") {
			t.Fatalf("%s asked something:\n%s", mode, output)
		}
		for name, opts := range fake.appliedOpts {
			if opts.Approvals {
				t.Fatalf("%s enabled approval hooks for %s without --approvals", mode, name)
			}
			if opts.NoAgentControl || !opts.NoModelRouting {
				t.Fatalf("%s changed a default for %s: %+v", mode, name, opts)
			}
		}
		if fake.runners != 0 {
			t.Fatalf("%s installed the runner", mode)
		}
		if strings.Index(output, "Review setup") > strings.Index(output, "Set up tools for") {
			t.Fatal("missing review before setup")
		}
	}
}

// protects=a subscription login is never moved without a person, and the
// refusal comes before anything is created; fails_when=under --yes the
// agent is applied, the error is not the established one, or (several
// agents) the others are not still set up; no_claim=stand-in apply.
func TestSubscriptionLoginIsRefusedUnderYes(t *testing.T) {
	want := "unattended subscription OAuth transfer is prohibited before apply; use an existing account-held credential or interactive onboarding"

	single := newFakeOnboardRun(t, threeAgents()[:1], testSelection("spend"), "", true)
	single.subscribed["Claude Code"] = true
	single.run.single = true
	err := single.run.execute()
	if err == nil || err.Error() != want {
		t.Fatalf("want %q, got %v", want, err)
	}
	if len(single.applied) != 0 || single.reports != 0 {
		t.Fatalf("a refused plan still acted: %v", single.applied)
	}

	batch := newFakeOnboardRun(t, threeAgents(), testSelection("spend"), "", true)
	batch.subscribed["Claude Code"] = true
	if err := batch.run.execute(); err != nil {
		t.Fatalf("the other agents onboarded, so the run succeeds: %v", err)
	}
	if strings.Join(batch.applied, ",") != "Codex CLI" {
		t.Fatalf("applied %v", batch.applied)
	}
	if !strings.Contains(batch.out.String(), "Subscription transfer needs interactive approval") {
		t.Fatalf("the refusal is not shown:\n%s", batch.out.String())
	}
}

// protects=a script without a terminal learns what would happen and gets
// the same refusal as before; fails_when=the plan is not printed, the
// error's first line is not the established one, anything is applied, or
// the command that would apply the plan is missing; no_claim=stand-in
// planning.
func TestNoTerminalPrintsThePlanThenRefuses(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents(), testSelection("tools"), "", false)
	setStdinTerminal(t, false)
	err := fake.run.execute()
	if err == nil {
		t.Fatal("want the no-terminal refusal")
	}
	first, rest, _ := strings.Cut(err.Error(), "\n")
	if first != noTerminalOnboardingError {
		t.Fatalf("first error line changed: %q", first)
	}
	if !strings.Contains(rest, "preloop agents onboard --agents claude-code,codex-cli,cursor") || !strings.HasSuffix(rest, " --yes") {
		t.Fatalf("the applying command is missing: %q", rest)
	}
	if len(fake.applied) != 0 || fake.reports != 0 {
		t.Fatalf("applied without a terminal: %v", fake.applied)
	}
	if !strings.Contains(fake.out.String(), "[x] Claude Code") {
		t.Fatalf("the plan was not printed:\n%s", fake.out.String())
	}
}

// protects=--yes alone is enough without a terminal; fails_when=the run is
// refused, asks something, or applies fewer agents; no_claim=stand-in apply.
func TestYesAppliesWithoutATerminal(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents(), testSelection("tools"), "", true)
	setStdinTerminal(t, false)
	t.Setenv("PRELOOP_CONFIRM", "")
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	if len(fake.applied) != 3 || promptCount(fake.out.String()) != 0 {
		t.Fatalf("applied %v:\n%s", fake.applied, fake.out.String())
	}
}

// protects=the extension report follows its switch and never decides the
// run; fails_when=with the default more or fewer than one report is sent or
// it is sent before the last agent is applied; with the report off one is
// sent; a failing report changes the exit status or an agent's outcome, or
// is not reported in one line; no_claim=the stand-in report does not send
// a request (TestOnboardingSendsOneExtensionReport does, against the fake
// API).
func TestExtensionReportFollowsItsSwitchAndNeverFailsTheRun(t *testing.T) {
	on := newFakeOnboardRun(t, threeAgents(), reportSelection(), "", true)
	appliedAtReport := -1
	send := on.run.sendReport
	on.run.sendReport = func(w io.Writer) (discoveryReportSummary, error) {
		appliedAtReport = len(on.applied)
		return send(w)
	}
	if err := on.run.execute(); err != nil {
		t.Fatal(err)
	}
	if on.reports != 1 || appliedAtReport != 3 {
		t.Fatalf("want one report after the third agent, got %d report(s) after %d agent(s)", on.reports, appliedAtReport)
	}
	for _, want := range []string{"Set up tools for Claude Code, Codex CLI, Cursor"} {
		if !strings.Contains(on.out.String(), want) {
			t.Errorf("output misses %q:\n%s", want, on.out.String())
		}
	}

	sel := testSelection("tools")
	sel.ReportExtensions = false
	off := newFakeOnboardRun(t, threeAgents(), sel, "", true)
	if err := off.run.execute(); err != nil {
		t.Fatal(err)
	}
	if off.reports != 0 || strings.Contains(off.out.String(), "Also sends an inventory") {
		t.Fatalf("report off still sent or disclosed:\n%s", off.out.String())
	}

	failing := newFakeOnboardRun(t, threeAgents(), reportSelection(), "", true)
	failing.reportErr = errors.New("could not fetch the account discovery salt: API error (status 403)")
	if err := failing.run.execute(); err != nil {
		t.Fatalf("a failed report must not fail onboarding: %v", err)
	}
	output := strings.Join(strings.Fields(failing.out.String()), " ")
	if !strings.Contains(output, "extension report not sent: could not fetch the account discovery salt") || !strings.Contains(output, "Set up tools for Claude Code, Codex CLI, Cursor") {
		t.Fatalf("output:\n%s", output)
	}
	if strings.Contains(output, "Report: extension inventory sent") {
		t.Fatal("the receipt claims a report that was not sent")
	}
}

// protects=the explicit off values of the environment variable; fails_when=
// 0, false, no or off leave the report on, a flag does not win over the
// variable, or anything else switches the default off; no_claim=none
// beyond protects.
func TestReportExtensionsDefault(t *testing.T) {
	for value, want := range map[string]bool{"": true, "1": true, "true": true, "0": false, "no": false, "OFF": false, "maybe": true} {
		t.Setenv(discoveryReportEnv, value)
		// Interactive discover hands off to onboarding with these defaults.
		if got := defaultOnboardSelection().ReportExtensions; got != want {
			t.Errorf("%s=%q: got %t, want %t", discoveryReportEnv, value, got, want)
		}
	}
}

func TestDryRunDoesNotRequestDiscoverySalt(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents()[:1], reportSelection(), "", true)
	fake.run.base.DryRun = true
	fake.run.prepareReport = func() (preparedDiscoveryReport, error) {
		t.Fatal("dry runs must not request a discovery salt")
		return preparedDiscoveryReport{}, nil
	}
	fake.run.plan()
}

// protects=the runner is only installed when chosen or required; fails_when
// =it is installed by default, not installed with --runner, shown when the
// organisation forbids it, or switchable when the organisation requires
// it; no_claim=the installer itself is a stand-in.
func TestRunnerRowFollowsChoiceAndPolicy(t *testing.T) {
	yes := true
	cases := []struct {
		name       string
		choice     *bool
		policy     *runnerPolicy
		wantRuns   int
		wantOption string
	}{
		{"default", nil, nil, 0, "runner off"},
		{"--runner", &yes, nil, 1, "runner on"},
		{"forbidden", &yes, &runnerPolicy{Requirement: "forbidden"}, 0, ""},
		{"required", nil, &runnerPolicy{Requirement: "required"}, 1, "runner on (required by your organisation)"},
	}
	for _, tc := range cases {
		sel := testSelection("tools")
		sel.Runner = tc.choice
		sel.Explain = true
		fake := newFakeOnboardRun(t, threeAgents()[:1], sel, "", true)
		fake.run.runnerPolicy = tc.policy
		if err := fake.run.execute(); err != nil {
			t.Fatalf("%s: %v", tc.name, err)
		}
		output := strings.Join(strings.Fields(fake.out.String()), " ")
		if fake.runners != tc.wantRuns {
			t.Errorf("%s: runner set up %d time(s), want %d", tc.name, fake.runners, tc.wantRuns)
		}
		if tc.wantOption == "" && strings.Contains(output, "runner") {
			t.Errorf("%s: a forbidden runner is mentioned:\n%s", tc.name, output)
		}
		if tc.wantOption != "" && !strings.Contains(output, tc.wantOption) {
			t.Errorf("%s: options line misses %q:\n%s", tc.name, tc.wantOption, output)
		}
	}
}

// protects=--name is not silently applied to several agents; fails_when=a
// run over two agents accepts --name, or the error does not name --agents;
// no_claim=none beyond protects.
func TestNameNeedsExactlyOneAgent(t *testing.T) {
	sel := testSelection("tools")
	sel.Name = "Work laptop"
	fake := newFakeOnboardRun(t, threeAgents()[:2], sel, "", true)
	err := fake.run.selectCandidates(nil)
	if err == nil || !strings.Contains(err.Error(), "--agents") {
		t.Fatalf("want an error naming --agents, got %v", err)
	}
	one := newFakeOnboardRun(t, threeAgents()[:1], sel, "", true)
	if err := one.run.selectCandidates([]string{"Claude Code"}); err != nil {
		t.Fatal(err)
	}
	if err := one.run.execute(); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(one.out.String(), "Set up tools for Work laptop") {
		t.Fatalf("--name not applied:\n%s", one.out.String())
	}
}

func selectionFlagsCommand(t *testing.T, args ...string) *cobra.Command {
	t.Helper()
	cmd := &cobra.Command{Use: "onboard"}
	registerOnboardSelectionFlags(cmd)
	cmd.Flags().BoolP("yes", "y", false, "")
	if err := cmd.Flags().Parse(args); err != nil {
		t.Fatal(err)
	}
	return cmd
}

// protects=every choice has a flag; fails_when=a flag in the table does not
// set its field of the selection, a default differs from the documented
// one, the positional name and --agents are both accepted, or contradictory
// flags pass; no_claim=that the field then changes the plan is asserted by
// the tests of each option.
func TestEveryChoiceHasAFlag(t *testing.T) {
	t.Setenv(discoveryReportEnv, "")
	defaults, named, err := onboardSelectionFromFlags(selectionFlagsCommand(t), nil)
	if err != nil {
		t.Fatal(err)
	}
	if !defaults.Full || !defaults.ModelRouting || !defaults.AgentControl || !defaults.ReportExtensions || defaults.Approvals == nil || !*defaults.Approvals ||
		!defaults.runnerEnabled() || defaults.Explain || defaults.Plain || defaults.Name != "" || defaults.Model != "" || len(named) != 0 {
		t.Fatalf("defaults: %+v named=%v", defaults, named)
	}
	cases := []struct {
		args  []string
		check func(onboardSelection, []string) bool
	}{
		{[]string{"--agents", "claude-code,cursor"}, func(_ onboardSelection, n []string) bool { return strings.Join(n, "+") == "claude-code+cursor" }},
		{[]string{"--name", "Work laptop"}, func(s onboardSelection, _ []string) bool { return s.Name == "Work laptop" }},
		{[]string{"--model", "example/model-small"}, func(s onboardSelection, _ []string) bool { return s.Model == "example/model-small" }},
		{[]string{"--no-model-routing"}, func(s onboardSelection, _ []string) bool { return !s.ModelRouting }},
		{[]string{"--no-agent-control"}, func(s onboardSelection, _ []string) bool { return !s.AgentControl }},
		{[]string{"--approvals"}, func(s onboardSelection, _ []string) bool { return s.Approvals != nil && *s.Approvals }},
		{[]string{"--no-approvals"}, func(s onboardSelection, _ []string) bool {
			return s.ModelRouting && s.Approvals != nil && !*s.Approvals
		}},
		{[]string{"--approvals=false"}, func(s onboardSelection, _ []string) bool { return s.Approvals != nil && !*s.Approvals }},
		{[]string{"--no-report-extensions"}, func(s onboardSelection, _ []string) bool { return !s.ReportExtensions }},
		{[]string{"--report-extensions=false"}, func(s onboardSelection, _ []string) bool { return !s.ReportExtensions }},
		{[]string{"--runner"}, func(s onboardSelection, _ []string) bool { return s.Runner != nil && *s.Runner }},
		{[]string{"--no-runner"}, func(s onboardSelection, _ []string) bool { return s.Runner != nil && !*s.Runner }},
		{[]string{"--flow-execution-consent", "never"}, func(s onboardSelection, _ []string) bool { return s.RunnerConsent == "never" }},
		{[]string{"--explain"}, func(s onboardSelection, _ []string) bool { return s.Explain }},
		{[]string{"--plain"}, func(s onboardSelection, _ []string) bool { return s.Plain }},
	}
	for _, tc := range cases {
		selection, named, err := onboardSelectionFromFlags(selectionFlagsCommand(t, tc.args...), nil)
		if err != nil || !tc.check(selection, named) {
			t.Errorf("%v: selection %+v named %v err %v", tc.args, selection, named, err)
		}
	}
	_, named, err = onboardSelectionFromFlags(selectionFlagsCommand(t), []string{"Claude", "Code"})
	if err != nil || len(named) != 1 || named[0] != "Claude Code" {
		t.Errorf("positional name: %v %v", named, err)
	}
	for _, bad := range [][]string{{"--runner", "--no-runner"}, {"--approvals", "--no-approvals"}, {"--report-extensions", "--no-report-extensions"}, {"--flow-execution-consent", "sometimes"}} {
		if _, _, err := onboardSelectionFromFlags(selectionFlagsCommand(t, bad...), nil); err == nil {
			t.Errorf("%v should be refused", bad)
		}
	}
	if _, _, err := onboardSelectionFromFlags(selectionFlagsCommand(t, "--agents", "cursor"), []string{"Cursor"}); err == nil {
		t.Error("a positional name together with --agents should be refused")
	}
}

// protects=the receipt's command repeats the run; fails_when=parsing the
// printed "Again:" command and planning with it gives a different set of
// agents or options than the run that printed it; no_claim=stand-in
// planning, so "same plan" means the same agents, capabilities and
// options, not the same server state.
func TestAgainCommandReproducesThePlan(t *testing.T) {
	sel := testSelection("tools")
	sel.AgentControl = false
	sel.Explain = true
	approvals := true
	sel.Approvals = &approvals
	sel.ReportExtensions = false
	first := newFakeOnboardRun(t, threeAgents(), sel, "", true)
	first.run.candidates = first.run.candidates[1:]
	firstPlan := first.run.plan()
	if err := first.run.execute(); err != nil {
		t.Fatal(err)
	}
	// The command is one line whatever its length, so it can be pasted.
	var again string
	for _, line := range strings.Split(first.out.String(), "\n") {
		if rest, found := strings.CutPrefix(strings.TrimSpace(line), "Again:"); found {
			again = strings.TrimSpace(rest)
		}
	}
	if again != "preloop agents onboard --agents codex-cli,cursor --level native --no-report-extensions --yes" {
		t.Fatalf("again command: %q\n%s", again, first.out.String())
	}

	fields := strings.Fields(strings.TrimPrefix(again, "preloop agents onboard "))
	cmd := selectionFlagsCommand(t, fields...)
	parsed, named, err := onboardSelectionFromFlags(cmd, nil)
	if err != nil {
		t.Fatal(err)
	}
	second := newFakeOnboardRun(t, threeAgents(), parsed, "", true)
	if err := second.run.selectCandidates(named); err != nil {
		t.Fatal(err)
	}
	secondPlan := second.run.plan()
	describe := func(plan onboardPlan) string {
		var parts []string
		for _, agent := range plan.Agents {
			parts = append(parts, fmt.Sprintf("%s %v %s", agent.Agent.Name, agent.Capabilities, agent.ModelAlias))
		}
		return strings.Join(parts, "\n") + "\n" + plan.OptionsLine
	}
	if describe(firstPlan) != describe(secondPlan) {
		t.Fatalf("the repeated plan differs:\n--- first\n%s\n--- again\n%s", describe(firstPlan), describe(secondPlan))
	}
}

// protects=the note that replaces --yes for a subscription login; fails_when
// =the Again command for a run that moved a subscription login ends in
// --yes, or the reason is not given; no_claim=stand-in apply.
func TestAgainCommandOmitsYesForASubscriptionLogin(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents()[:1], testSelection("spend"), "\n", false)
	fake.run.sel.Explain = true
	fake.subscribed["Claude Code"] = true
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	output := fake.out.String()
	if !strings.Contains(output, "Again:  preloop agents onboard --agents claude-code --level spend --no-report-extensions\n") {
		t.Fatalf("again line:\n%s", output)
	}
	if !strings.Contains(output, "(asks once: a subscription login is never moved with --yes)") {
		t.Fatalf("the reason is missing:\n%s", output)
	}
	assertOnboardGolden(t, "review_one_agent.golden", strings.ReplaceAll(output, runtimePrincipalIDForAgent(threeAgents()[0]), "<runtime ID>"))
}

func TestToolsLevelLeavesApprovalsOff(t *testing.T) {
	for _, auto := range []bool{false, true} {
		for _, name := range []string{"Cursor", "Claude Code", "Codex CLI", "Copilot CLI"} {
			typed := "\n"
			if auto {
				typed = ""
			}
			fake := newFakeOnboardRun(t, []AgentConfig{{Name: name, ConfigPath: "/tmp/synthetic-config", RuntimeState: string(agentRuntimeStatePresent), AuthState: string(agentAuthStateReady)}}, testSelection("tools"), typed, auto)
			if err := fake.run.execute(); err != nil {
				t.Fatalf("%s auto=%v: %v", name, auto, err)
			}
			if opts, ok := fake.appliedOpts[name]; !ok || opts.Approvals {
				t.Fatalf("%s auto=%v: applied=%v approvals=%v", name, auto, ok, opts.Approvals)
			}
			if strings.Contains(fake.out.String(), "approval hooks on") {
				t.Fatalf("%s auto=%v: approval hooks on without the flag", name, auto)
			}
		}
	}
}

// protects=the one-line listing the installer shows; fails_when=`agents
// discover --brief` prints anything but the count line other tools match
// and one line per agent, prints an MCP server name, or offers onboarding
// when told not to; no_claim=one Cursor fixture; the full listing without
// --brief is covered by the existing discovery tests.
func TestDiscoverBriefPrintsOneLinePerAgent(t *testing.T) {
	home := setupDiscoveryHome(t)
	runtimeExecutableProbe = func(string) (string, error) { return "/fixture/cursor", nil }
	t.Setenv("PRELOOP_CONFIRM", "")
	setStdinTerminal(t, true)
	cmd := newDiscoverTestCmd(t, "--no-onboard-prompt")
	cmd.Flags().Bool("brief", true, "")
	output := captureStdout(t, func() error { return runAgentsDiscover(cmd, nil) })
	lines := strings.Split(strings.TrimRight(output, "\n"), "\n")
	if len(lines) != 2 || lines[0] != "Found 1 AI agent(s):" {
		t.Fatalf("want the count line and one agent line, got %d lines:\n%s", len(lines), output)
	}
	if !strings.Contains(lines[1], "Cursor") || !strings.Contains(lines[1], filepath.Join(home, ".cursor", "mcp.json")) || !strings.Contains(lines[1], "(not onboarded)") {
		t.Fatalf("agent line: %q", lines[1])
	}
	if strings.Contains(output, "internal-tracker") || strings.Contains(output, "?") {
		t.Fatalf("the brief listing says too much:\n%s", output)
	}
}

func TestAgainCommandKeepsContentOptOut(t *testing.T) {
	previous := discoveryNoExtensionContent
	discoveryNoExtensionContent = true
	t.Cleanup(func() { discoveryNoExtensionContent = previous })
	fake := newFakeOnboardRun(t, threeAgents()[:2], reportSelection(), "", true)
	again, _ := fake.run.againCommand(fake.run.plan())
	if !strings.Contains(again, "--report-extensions --no-extension-content") {
		t.Fatalf("missing opt-out in %s", again)
	}
}

// protects=what the collector says about extension text reaches the person;
// fails_when=the notice it shows once per device or a reason the text was
// not sent is dropped from the default output, the step claims the text
// was uploaded when the upload failed, or the collector's two routine
// summary lines are printed as well as the step line; no_claim=the
// collector's lines are fed in by a stand-in.
func TestReportPassesOnTheCollectorsNoticesAndFailures(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents()[:1], reportSelection(), "", true)
	fake.run.sel.Explain = true
	fake.run.sendReport = func(w io.Writer) (discoveryReportSummary, error) {
		fmt.Fprintln(w, "Extension content for review (shown once on this device)")
		fmt.Fprintln(w, "  Synthetic notice line about retention and redaction.")
		fmt.Fprintln(w, "Extension content upload did not complete; the next report sends what is still missing.")
		fmt.Fprintln(w, "Reported 1 agent(s) to Preloop (1 new). Sent inventory metadata; no file bodies, hook arguments or credential files.")
		return discoveryReportSummary{Agents: 1, Extensions: 3, ContentFailed: true}, nil
	}
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	output := strings.Join(strings.Fields(fake.out.String()), " ")
	for _, want := range []string{
		"Extension content for review (shown once on this device)",
		"Synthetic notice line about retention and redaction.",
		"Extension content upload did not complete",
		"extension report sent: 1 agent, 3 extensions; their text was not uploaded",
	} {
		if !strings.Contains(output, want) {
			t.Errorf("output misses %q:\n%s", want, fake.out.String())
		}
	}
	if !strings.Contains(output, "Reported 1 agent(s)") {
		t.Errorf("the routine summary line is printed as well:\n%s", fake.out.String())
	}

	// A partial upload is neither "uploaded" nor "not uploaded".
	partial := newFakeOnboardRun(t, threeAgents()[:1], reportSelection(), "", true)
	partial.run.sel.Explain = true
	partial.run.sendReport = func(io.Writer) (discoveryReportSummary, error) {
		return discoveryReportSummary{Agents: 1, Extensions: 3, ContentUploaded: 2, ContentFailed: true}, nil
	}
	if err := partial.run.execute(); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(strings.Join(strings.Fields(partial.out.String()), " "), "text of 2 uploaded, the rest was not") {
		t.Fatalf("a partial upload is misreported:\n%s", partial.out.String())
	}

	uploaded := newFakeOnboardRun(t, threeAgents()[:1], reportSelection(), "", true)
	uploaded.run.sel.Explain = true
	uploaded.run.sendReport = func(io.Writer) (discoveryReportSummary, error) {
		return discoveryReportSummary{Agents: 1, Extensions: 3, ContentUploaded: 2}, nil
	}
	if err := uploaded.run.execute(); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(strings.Join(strings.Fields(uploaded.out.String()), " "), "extension report sent: 1 agent, 3 extensions; text of 2 uploaded") {
		t.Fatalf("output:\n%s", uploaded.out.String())
	}
}

func TestRunnerStartupFailureInOnboarding(t *testing.T) {
	enabled := true
	selection := testSelection("tools")
	selection.Runner = &enabled
	fake := newFakeOnboardRun(t, threeAgents()[:1], selection, "", true)
	fake.run.setupRunner = func() error { return errors.New("the runner service did not start") }
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	output := strings.Join(strings.Fields(fake.out.String()), " ")
	if !strings.Contains(output, "runner not ready: the runner service did not start") {
		t.Fatalf("missing startup failure in receipt: %s", output)
	}
}

func TestSpendReviewSkipsMissingLogin(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents()[:1], testSelection("spend"), "", true)
	fake.run.planAgent = func(a AgentConfig, o managedEnrollmentOptions) (*enrollmentPlanState, error) {
		return &enrollmentPlanState{agent: a, opts: o, managedGatewayEnabled: true}, nil
	}
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	if len(fake.applied) != 0 {
		t.Fatal("agent without a login was selected")
	}
	output := fake.out.String()
	for _, want := range []string{
		"Model login unavailable for setup: no Claude login was readable here and the account has no Claude model",
		"run `claude /login`", "--model <alias>", "--level native", "Nothing was changed",
	} {
		if !strings.Contains(output, want) {
			t.Errorf("missing %q in:\n%s", want, output)
		}
	}
}

func TestModelLoginReason(t *testing.T) {
	agents := threeAgents()
	if got := modelLoginReason(agents[0], modelLoginError{errors.New("the login has expired")}); got != "Model login unavailable for setup: the login has expired" {
		t.Errorf("reason = %q", got)
	}
	got := modelLoginReason(agents[1], nil)
	if strings.Contains(got, "claude") || !strings.Contains(got, "sign in to Codex CLI") {
		t.Errorf("reason = %q", got)
	}
}

func TestAccountClaudeModelNeedsNoLocalLogin(t *testing.T) {
	agent := threeAgents()[0]
	agent.AuthState = string(agentAuthStateNotLoggedIn)
	for name, tc := range map[string]struct {
		model       aiModelResponse
		unavailable bool
	}{
		"stored Bedrock key": {aiModelResponse{ProviderName: "bedrock", ModelIdentifier: "eu.anthropic.claude-example", HasAPIKey: true}, false},
		"no credential":      {aiModelResponse{ProviderName: "bedrock", ModelIdentifier: "eu.anthropic.claude-example"}, true},
		"another family":     {aiModelResponse{ProviderName: "openai", ModelIdentifier: "gpt-example", HasAPIKey: true}, true},
		"built-in model":     {aiModelResponse{ProviderName: "bedrock", ModelIdentifier: "claude-example", HasAPIKey: true, IsBuiltIn: true}, true},
	} {
		t.Run(name, func(t *testing.T) {
			fake := newFakeOnboardRun(t, []AgentConfig{agent}, testSelection("spend"), "", true)
			state := &enrollmentPlanState{agent: agent}
			state.mcp.ManagedModelAlias = "preloop/" + tc.model.ProviderName + "/" + tc.model.ModelIdentifier
			state.gatewayHints.SelectedAIModel = &tc.model
			state.upstream = applySelectedModelToUpstream(nil, state.mcp.ManagedModelAlias, &tc.model)
			if got := fake.run.modelLoginUnavailable(agent, managedEnrollmentOptions{}, state, nil); got != tc.unavailable {
				t.Fatalf("unavailable = %v, want %v", got, tc.unavailable)
			}
		})
	}
}

func TestInteractiveOnboardingCanChooseTools(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents()[:1], defaultOnboardSelection(), "3\n\n", false)
	fake.run.sel.PromptGoal = true
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	opts := fake.appliedOpts["Claude Code"]
	if !opts.NoModelRouting || opts.Approvals || opts.NoAgentControl {
		t.Fatal("tools must install tool governance with remote control")
	}
	output := fake.out.String()
	if !strings.Contains(output, "MCP tools and remote control.") ||
		!strings.Contains(output, "Full onboarding.") {
		t.Fatal("the goal choice is missing")
	}
}

func TestBlockedReviewPrintsTheReason(t *testing.T) {
	for name, tc := range map[string]struct {
		err  error
		want string
	}{
		"plan error": {errNoClaudeDefault(threeAgents()[0]), "[ ] Claude Code — no Claude login was readable here and the account has no Claude model"},
		// Filesystem diagnostics stay out of the review.
		"local file": {&os.PathError{Op: "open", Path: "/private/example/path", Err: os.ErrPermission}, "[ ] Claude Code — the local configuration could not be accessed"},
	} {
		t.Run(name, func(t *testing.T) {
			fake := newFakeOnboardRun(t, threeAgents()[:1], testSelection("spend"), "n\n", false)
			fake.run.planAgent = func(AgentConfig, managedEnrollmentOptions) (*enrollmentPlanState, error) {
				return nil, tc.err
			}
			if err := fake.run.execute(); err == nil {
				t.Fatal("expected blocked setup to fail")
			}
			out := fake.out.String()
			if !strings.Contains(out, tc.want) {
				t.Fatalf("the reason is missing:\n%s", out)
			}
			if strings.Contains(out, "Set up 0 agents") || strings.Contains(out, "/private/example/path") || len(fake.applied) > 0 {
				t.Fatalf("unexpected review:\n%s", out)
			}
		})
	}
}

func TestInteractiveOnboardingMCPImportDefaultsToNone(t *testing.T) {
	agents := threeAgents()[:1]
	agents[0].MCPServers = map[string]MCPDef{"example tools": {URL: "https://example.com/mcp"}}
	fake := newFakeOnboardRun(t, agents, testSelection("tools"), "\n\n", false)
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	if fake.appliedOpts["Claude Code"].ImportMCPServers ||
		strings.Contains(fake.out.String(), "Import these MCP servers into Preloop? [y/N]") {
		t.Fatal("expected a list of proposed imports and an opt-in")
	}
}

func TestCompactReportAnnouncesSuccessfulUpload(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents()[:1], reportSelection(), "", true)
	fake.run.sendReport = func(w io.Writer) (discoveryReportSummary, error) {
		extensionContentNotice(w, 1, 30)
		if !strings.Contains(fake.out.String(), "(text of up to 2, redacted)") || !strings.Contains(fake.out.String(), discoveryReportDocsURL) {
			t.Fatal("missing notice before upload")
		}
		fmt.Fprintln(w, "Reported 1 agent(s)")
		return discoveryReportSummary{Agents: 1, Extensions: 1, ContentUploaded: 1}, nil
	}
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	result := fake.out.String()
	if strings.Count(result, "redacted") != 1 || strings.Contains(result, "30 days") || strings.Contains(result, "Reported 1 agent(s)") {
		t.Fatal("incorrect compact disclosure")
	}
}

func TestSpendFallbackKeepsOtherAgentsOnSpend(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents()[:2], testSelection("spend"), "e\n\n\ny\ny\n", false)
	basePlan := fake.run.planAgent
	fake.run.planAgent = func(agent AgentConfig, opts managedEnrollmentOptions) (*enrollmentPlanState, error) {
		state, err := basePlan(agent, opts)
		if agent.Name == "Claude Code" && !opts.NoModelRouting {
			state.mcp.ManagedModelAlias = ""
		}
		return state, err
	}
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	if fake.appliedOpts["Claude Code"].Level != "native" || fake.appliedOpts["Codex CLI"].Level != "spend" {
		t.Fatal("applied the fallback to the wrong agent")
	}
	commands, _ := fake.run.againCommands(fake.run.plan())
	if len(commands) != 2 || !strings.Contains(commands[0], "--agents codex-cli --level spend") || !strings.Contains(commands[1], "--agents claude-code --level native") {
		t.Fatal("retry commands changed an agent's level")
	}
	if !strings.Contains(fake.out.String(), "Claude Code (native), Codex CLI (spend)") {
		t.Fatal("receipt did not identify each agent's actual level")
	}
}

func TestReviewKeepsSpendFallbackOnEnter(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents()[:1], testSelection("spend"), "y\ne\n\n\ny\n", false)
	basePlan := fake.run.planAgent
	fake.run.planAgent = func(a AgentConfig, o managedEnrollmentOptions) (*enrollmentPlanState, error) {
		state, err := basePlan(a, o)
		state.mcp.ManagedModelAlias = ""
		return state, err
	}
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	if fake.appliedOpts["Claude Code"].Level != "native" {
		t.Fatal("re-selecting spend cleared the accepted fallback")
	}
}

func TestReviewKeepsExplicitApprovalRemovalAtSameLevel(t *testing.T) {
	sel, _, err := onboardSelectionFromFlags(selectionFlagsCommand(t, "--level", "spend", "--approvals=false"), nil)
	if err != nil {
		t.Fatal(err)
	}
	fake := newFakeOnboardRun(t, threeAgents()[:1], sel, "e\n\n\ny\n", false)
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	opts := fake.appliedOpts["Claude Code"]
	if opts.Approvals || !opts.RemoveApprovals || opts.NoModelRouting {
		t.Fatal("re-selecting spend cleared explicit hook removal")
	}
}

func TestUnattendedOptInToModelFallback(t *testing.T) {
	for _, named := range []bool{true, false} {
		sel, _, err := onboardSelectionFromFlags(selectionFlagsCommand(t, "--level", "spend", "--allow-model-fallback"), nil)
		if err != nil {
			t.Fatal(err)
		}
		agents := threeAgents()[:2]
		if named {
			agents = agents[:1]
		}
		fake := newFakeOnboardRun(t, agents, sel, "", true)
		basePlan := fake.run.planAgent
		fake.run.single = named
		fake.run.namedSelection = named
		fake.run.planAgent = func(a AgentConfig, o managedEnrollmentOptions) (*enrollmentPlanState, error) {
			if a.Name == "Claude Code" && !o.NoModelRouting {
				return nil, modelLoginError{errors.New("unusable model login")}
			}
			return basePlan(a, o)
		}
		if err := fake.run.execute(); err != nil {
			t.Fatal(err)
		}
		if fake.appliedOpts["Claude Code"].Level != "native" || !named && fake.appliedOpts["Codex CLI"].Level != "spend" {
			t.Fatal("unexpected levels in unattended setup")
		}
	}
}

func TestOnboardingReviewDistinguishesArchivedEnrollment(t *testing.T) {
	for _, testCase := range []struct {
		lifecycle string
		want      string
	}{
		{"active", "Claude Code (already onboarded)"},
		{"decommissioned", "Claude Code (set up again)"},
	} {
		t.Run(testCase.lifecycle, func(t *testing.T) {
			fake := newFakeOnboardRun(t, threeAgents()[:1], testSelection("tools"), "", false)
			agent := fake.run.candidates[0]
			fake.run.managed = []managedAgentSummary{{
				LifecycleState:    testCase.lifecycle,
				SessionSourceID:   runtimePrincipalIDForAgent(agent),
				SessionSourceType: managedAgentLookupSourceTypes(agent)[0],
			}}
			fake.run.showReview(fake.run.plan())
			if !strings.Contains(fake.out.String(), testCase.want) {
				t.Fatalf("want %q in review:\n%s", testCase.want, fake.out.String())
			}
		})
	}
}

func TestAgentStatusCountsOnlyActiveDurableCredentials(t *testing.T) {
	var out bytes.Buffer
	printDurableCredentialStatus(&out, []managedAgentCredentialSummary{
		{Status: "revoked"},
		{Status: "active"},
	})
	if got, want := out.String(), "Active durable credentials: 1\n"; got != want {
		t.Fatalf("got %q, want %q", got, want)
	}
}

func TestDeferredProbeRollbackUsesCanonicalOnboardingSelector(t *testing.T) {
	agent := AgentConfig{Name: "Claude Code", DisplayName: "Claude Code on workstation"}
	fake := newFakeOnboardRun(t, []AgentConfig{agent}, testSelection("spend"), "", true)
	fake.run.caps.Width = 120
	fake.run.probeAgents = func([]AgentConfig, io.Writer) []deferredLiveValidationResult {
		return []deferredLiveValidationResult{{
			Agent: agent,
			Outcome: &managedLiveValidationOutcome{
				Attempted: true,
				ValidationResult: map[string]interface{}{
					"live_validation_gateway_rolled_back": true,
				},
			},
			Err: errors.New("HTTP 401 bad credential"),
		}}
	}
	fake.run.runProbes([]AgentConfig{agent}, nil, nil)
	if out := fake.out.String(); !strings.Contains(out, `then run: preloop agents onboard "Claude Code"`) {
		t.Fatalf("retry must use the agent kind that resolves without local state:\n%s", out)
	}
}
