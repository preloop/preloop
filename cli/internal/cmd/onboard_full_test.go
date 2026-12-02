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

func TestUnnamedOnboardingRequiresChoiceForSeveralEligibleAgents(t *testing.T) {
	run := newFakeOnboardRun(t, threeAgents(), testSelection("tools"), "\n", false)
	if err := run.run.selectCandidates(nil); err != nil {
		t.Fatal(err)
	}
	if err := run.run.execute(); err != nil {
		t.Fatal(err)
	}
	if len(run.applied) != 0 || !strings.Contains(run.out.String(), "Agents to set up (numbers or none) [none]") ||
		strings.Contains(run.out.String(), "Set up 0 agents?") {
		t.Fatal("unnamed enrollment must start with an empty selection")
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
			if !strings.Contains(run.out.String(), "Agents to set up (numbers or none) ["+tt.want+"]") {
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

func TestFullReplayPreservesApprovalChoicePerAgent(t *testing.T) {
	agents := threeAgents()[:2]
	fake := newFakeOnboardRun(t, agents, defaultOnboardSelection(), "", false)
	path, err := approvalHookConfigPath(permissionSourceClaudeCode)
	if err != nil {
		t.Fatal(err)
	}
	mustWriteRecoveryFile(t, path, `{"hooks":{"PreToolUse":[{"matcher":"*","hooks":[{"type":"command","command":"preloop `+permissionHookCommandMarker+` claude-code"}]}]}}`)
	commands, _ := fake.run.againCommands(fake.run.plan())
	if len(commands) != 2 {
		t.Fatalf("mixed hook settings require separate commands, got %v", commands)
	}
	for _, command := range commands {
		args := strings.Fields(strings.TrimPrefix(command, "preloop agents onboard "))
		repeat, ids, err := onboardSelectionFromFlags(selectionFlagsCommand(t, args...), nil)
		if err != nil || len(ids) != 1 {
			t.Fatalf("invalid repeat command: %s (%v)", command, err)
		}
		if !repeat.Full || (repeat.Approvals != nil && *repeat.Approvals) != (ids[0] == "claude-code") {
			t.Errorf("repeat changed the agent's hook setting: %s", command)
		}
	}
}
