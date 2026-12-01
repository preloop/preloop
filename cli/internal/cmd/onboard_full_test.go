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
		if !ok || opts.Approvals || opts.NoUsageHooks || !opts.ImportMCPServers ||
			opts.NoModelRouting != (agent.Name == "Cursor") || opts.NoAgentControl && agent.Name != "Cursor" ||
			run.reports != 1 || run.runners != 0 {
			t.Errorf("%s did not receive its release defaults", agent.Name)
		}
		for _, line := range []string{"1. Full onboarding", "Choose [1/2/3, default 1]", "runner on this machine? [y/N]"} {
			if !strings.Contains(run.out.String(), line) {
				t.Errorf("missing %q", line)
			}
		}
	}
}

func TestUnnamedOnboardingStartsWithEmptySelection(t *testing.T) {
	run := newFakeOnboardRun(t, threeAgents(), testSelection("tools"), "\n", false)
	if err := run.run.selectCandidates(nil); err != nil {
		t.Fatal(err)
	}
	if err := run.run.execute(); err != nil {
		t.Fatal(err)
	}
	if len(run.applied) != 0 || !strings.Contains(run.out.String(), "Agents to set up") ||
		strings.Contains(run.out.String(), "Set up 0 agents?") {
		t.Fatal("unnamed enrollment must start with an empty selection")
	}
}
