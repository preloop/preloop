package cmd

import (
	"strings"
	"testing"
)

func TestReleaseDefaultsForFullOnboarding(t *testing.T) {
	t.Setenv(discoveryReportEnv, "")
	for _, agent := range threeAgents() {
		sel, _, err := onboardSelectionFromFlags(selectionFlagsCommand(t), []string{agent.Name})
		if err != nil {
			t.Fatal(err)
		}
		run := newFakeOnboardRun(t, []AgentConfig{agent}, sel, "\n\n\n", false)
		run.run.namedSelection = true
		if err := run.run.execute(); err != nil {
			t.Fatal(err)
		}
		opts, ok := run.appliedOpts[agent.Name]
		if !ok || !opts.Approvals || opts.NoUsageHooks || !opts.ImportMCPServers ||
			opts.NoModelRouting != (agent.Name == "Cursor") || opts.NoAgentControl && agent.Name != "Cursor" ||
			run.reports != 1 || run.runners != 1 {
			t.Errorf("%s did not receive its release defaults", agent.Name)
		}
		for _, line := range []string{"1. Full onboarding", "Choose [1/2/3, default 1]", "Preloop runner on this machine? [Y/n]"} {
			if !strings.Contains(run.out.String(), line) {
				t.Errorf("missing %q", line)
			}
		}
	}
}

func TestUnnamedOnboardingRequiresChoiceForSeveralEligibleAgents(t *testing.T) {
	const notYet = "Nothing is selected yet. Type the numbers"
	for _, tt := range []struct {
		name    string
		input   string
		asked   int
		applied int
	}{
		{name: "Enter asks again, none stops", input: "\n\nnone\n", asked: 3},
		{name: "Enter, then numbers", input: "\n1,2\n\n\n\n", asked: 2, applied: 2},
		{name: "a number not listed asks again", input: "9\nnone\n", asked: 2},
		{name: "all", input: "all\n\n\n\n", asked: 1, applied: 3},
	} {
		t.Run(tt.name, func(t *testing.T) {
			run := newFakeOnboardRun(t, threeAgents(), testSelection("tools"), tt.input, false)
			if err := run.run.selectCandidates(nil); err != nil {
				t.Fatal(err)
			}
			if err := run.run.execute(); err != nil {
				t.Fatal(err)
			}
			out := run.out.String()
			if got := strings.Count(out, "Agents to set up (numbers such as 1,2, or all, or none): "); got != tt.asked {
				t.Fatalf("asked %d times, want %d:\n%s", got, tt.asked, out)
			}
			if got := strings.Count(out, notYet); got != tt.asked-1 {
				t.Fatalf("explained %d times, want %d:\n%s", got, tt.asked-1, out)
			}
			if len(run.applied) != tt.applied {
				t.Fatalf("applied %v, want %d agents:\n%s", run.applied, tt.applied, out)
			}
			if tt.applied == 0 && !strings.Contains(out, "Nothing was changed.\nTo set up agents later: preloop agents onboard") {
				t.Fatalf("stopping must say how to continue later:\n%s", out)
			}
		})
	}
}

func TestUnnamedOnboardingChangesNothingWhenInputEnds(t *testing.T) {
	run := newFakeOnboardRun(t, threeAgents(), testSelection("tools"), "\n", false)
	if err := run.run.selectCandidates(nil); err != nil {
		t.Fatal(err)
	}
	if err := run.run.execute(); err == nil || len(run.applied) != 0 {
		t.Fatalf("closed input must stop without changes: %v, applied %v", err, run.applied)
	}
}

func TestUnnamedOnboardingPreselectsOnlyEligibleAgent(t *testing.T) {
	for _, tt := range []struct {
		name       string
		agents     int
		lifecycles []string
		want       string
	}{
		{name: "fresh", agents: 1, want: "1"},
		{name: "archived", agents: 1, lifecycles: []string{"decommissioned"}, want: "1"},
		{name: "only live", agents: 1, lifecycles: []string{"active"}, want: "none"},
		{name: "with live", agents: 2, lifecycles: []string{"active"}, want: "2"},
	} {
		t.Run(tt.name, func(t *testing.T) {
			agents := threeAgents()[:tt.agents]
			run := newFakeOnboardRun(t, agents, testSelection("tools"), "\n\n\n", false)
			for i, lifecycle := range tt.lifecycles {
				agent := agents[i]
				run.run.managed = append(run.run.managed, managedAgentSummary{
					SessionSourceType: managedAgentLookupSourceTypes(agent)[0],
					SessionSourceID:   runtimePrincipalIDForAgent(agent),
					LifecycleState:    lifecycle,
				})
			}
			if err := run.run.selectCandidates(nil); err != nil {
				t.Fatal(err)
			}
			if err := run.run.execute(); err != nil {
				t.Fatal(err)
			}
			if !strings.Contains(run.out.String(), "Agents to set up (numbers, all or none) ["+tt.want+"]") {
				t.Fatalf("incorrect default:\n%s", run.out)
			}
			if tt.want == "none" {
				if len(run.applied) != 0 {
					t.Fatalf("selected a live enrollment: %v", run.applied)
				}
				return
			}
			if len(run.applied) != 1 || run.applied[0] != agents[tt.agents-1].Name {
				t.Fatalf("Enter should select the eligible agent:\n%s", run.out)
			}
		})
	}
}

func TestDiscoverYesRequiresExplicitOnboardTargets(t *testing.T) {
	setupDiscoveryHome(t)
	setStdinTerminal(t, true)
	cmd := newDiscoverTestCmd(t, "--yes")
	err := runAgentsDiscover(cmd, nil)
	if err == nil || !strings.Contains(err.Error(), "preloop agents onboard --all --yes") || !strings.Contains(err.Error(), "preloop agents onboard <agent>") {
		t.Fatalf("discover --yes should explain both explicit target choices; got %v", err)
	}
}

func TestSpendEditorCanSelectFull(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents()[:1], testSelection("spend"), "1\n", false)
	if err := fake.run.chooseGoal(); err != nil {
		t.Fatal(err)
	}
	sel := fake.run.sel
	if !sel.Full || !sel.AgentControl || sel.ReportExtensions || !sel.ImportMCPServers {
		t.Fatal("choosing option 1 from spend must select full setup")
	}
}

func TestFullOnboardingDefaultReviewGolden(t *testing.T) {
	t.Setenv(discoveryReportEnv, "")
	agent := threeAgents()[0]
	sel, _, err := onboardSelectionFromFlags(selectionFlagsCommand(t), []string{"claude-code"})
	if err != nil {
		t.Fatal(err)
	}
	fake := newFakeOnboardRun(t, []AgentConfig{agent}, sel, "\n\n\n", false)
	fake.run.namedSelection = true
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	output := strings.ReplaceAll(fake.out.String(), runtimePrincipalIDForAgent(agent), "<runtime ID>")
	assertOnboardGolden(t, "review_default_full.golden", output)
}

func TestFullOnboardingOptOutsKeepModelRouting(t *testing.T) {
	agent := threeAgents()[0]
	sel, _, err := onboardSelectionFromFlags(selectionFlagsCommand(t, "--no-approvals", "--no-runner"), []string{"claude-code"})
	if err != nil {
		t.Fatal(err)
	}
	fake := newFakeOnboardRun(t, []AgentConfig{agent}, sel, "", true)
	plan := fake.run.plan()
	again, _ := fake.run.againCommand(plan)
	repeated, _, err := onboardSelectionFromFlags(
		selectionFlagsCommand(t, strings.Fields(strings.TrimSuffix(strings.TrimPrefix(again, "preloop agents onboard "), " --yes"))...), nil)
	if err != nil || repeated.runnerEnabled() || !repeated.ModelRouting || !repeated.RemoveApprovals {
		t.Fatalf("repeat command did not preserve the opt-outs: %s (%v)", again, err)
	}
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	opts, ok := fake.appliedOpts[agent.Name]
	if !ok || opts.Approvals || !opts.RemoveApprovals || opts.NoModelRouting || fake.runners != 0 {
		t.Fatalf("opt-outs did not preserve model routing: applied=%v approvals=%v remove=%v routing=%v runners=%d",
			ok, opts.Approvals, opts.RemoveApprovals, !opts.NoModelRouting, fake.runners)
	}
}
