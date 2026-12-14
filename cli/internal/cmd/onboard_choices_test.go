package cmd

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
)

func TestOnboardingChoicesPersistOnlyExplicitAnswers(t *testing.T) {
	agent := threeAgents()[1]
	sel, _, err := onboardSelectionFromFlags(selectionFlagsCommand(t, "--level", "tools", "--no-approvals", "--no-agent-control"), nil)
	if err != nil {
		t.Fatal(err)
	}
	fake := newFakeOnboardRun(t, []AgentConfig{agent}, sel, "", true)
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	other := agent
	other.ConfigPath += ".other"
	for _, capability := range []string{"full", "control", "approvals"} {
		if !declinedOnboardingCapability(agent, capability) || declinedOnboardingCapability(other, capability) {
			t.Fatalf("wrong scope for %s decline", capability)
		}
	}
	sel, _, err = onboardSelectionFromFlags(selectionFlagsCommand(t, "--agent-control"), nil)
	if err != nil {
		t.Fatal(err)
	}
	fake.run.sel = sel
	fake.run.rememberOnboardingChoices(agent)
	if declinedOnboardingCapability(agent, "control") || !declinedOnboardingCapability(agent, "approvals") || !declinedOnboardingCapability(agent, "full") {
		t.Fatal("changing control altered a different answer")
	}
}

func TestOnboardingChoicesNeverInferDeclineFromDefaults(t *testing.T) {
	agent := threeAgents()[0]
	fake := newFakeOnboardRun(t, []AgentConfig{agent}, testSelection("native"), "", true)
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	for _, capability := range []string{"full", "control", "approvals"} {
		path, err := onboardingChoicePath(agent, capability)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := os.Stat(path); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("default wrote %s: %v", capability, err)
		}
	}
}

func TestOnboardingChoicesInteractiveLevelAndCancellation(t *testing.T) {
	agents := threeAgents()
	fake := newFakeOnboardRun(t, agents, testSelection("tools"), "e\n1 3\n2\n\n", false)
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	if !declinedOnboardingCapability(agents[0], "full") || declinedOnboardingCapability(agents[1], "full") || declinedOnboardingCapability(agents[0], "control") {
		t.Fatal("the selected level applies only to agents included in the review")
	}
	fake = newFakeOnboardRun(t, agents, testSelection("tools"), "e\n1 3\n2\nn\n", false)
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	if declinedOnboardingCapability(agents[0], "full") {
		t.Fatal("cancelled review persisted an answer")
	}
}

func TestOnboardingChoicesHonorLegacySidecarDisable(t *testing.T) {
	testenv.SetTempHome(t)
	for _, tc := range []struct {
		name string
		spec agentControlSidecarSpec
	}{
		{"Codex CLI", codexAgentControlSidecarSpec()},
		{"Claude Code", claudeAgentControlSidecarSpec()},
		{"OpenCode", openCodeAgentControlSidecarSpec()},
	} {
		agent := AgentConfig{Name: tc.name, ConfigPath: "test"}
		path := tc.spec.disabledMarkerPath()
		if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, nil, 0600); err != nil {
			t.Fatal(err)
		}
		if !declinedOnboardingCapability(agent, "control") || declinedOnboardingCapability(agent, "full") {
			t.Fatalf("sidecar marker lost for %s", tc.name)
		}
	}
}

func TestOnboardingChoicesExplicitReviewCanReverseOffboarding(t *testing.T) {
	agent := threeAgents()[1]
	fake := newFakeOnboardRun(t, []AgentConfig{agent}, testSelection("full"), "e\n\n\ny\nn\n\n", false)
	fake.run.runnerInstalled = true
	rememberOffboardChoices(agent, fake.out)
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	if declinedOnboardingCapability(agent, "control") || !declinedOnboardingCapability(agent, "approvals") {
		t.Fatalf("explicit control and approval choices lost: %s", fake.out)
	}
}

func TestOnboardingChoicesLeaveUnsupportedFeaturesUndecided(t *testing.T) {
	agent := threeAgents()[2]
	fake := newFakeOnboardRun(t, []AgentConfig{agent}, testSelection("tools"), "", true)
	rememberOffboardChoices(agent, fake.out)
	if !declinedOnboardingCapability(agent, "full") || !declinedOnboardingCapability(agent, "approvals") || declinedOnboardingCapability(agent, "control") {
		t.Fatal("offboarding should not decide a control feature unsupported by this agent")
	}
}

func TestOnboardingChoicesModelFallbackPerAgent(t *testing.T) {
	for _, explicit := range []bool{false, true} {
		agents := threeAgents()[:2]
		sel := testSelection("full")
		sel.levelChosen = explicit
		fake := newFakeOnboardRun(t, agents, sel, "y\ny\n", false)
		fake.run.runnerInstalled = true
		plan := fake.run.planAgent
		fake.run.planAgent = func(agent AgentConfig, opts managedEnrollmentOptions) (*enrollmentPlanState, error) {
			if agent.Name == agents[1].Name && !opts.NoModelRouting {
				return nil, modelLoginError{errors.New("unavailable model login")}
			}
			return plan(agent, opts)
		}
		if err := fake.run.execute(); err != nil {
			t.Fatal(err)
		}
		agent := agents[1]
		opts := fake.appliedOpts[agent.Name]
		if !opts.NoModelRouting || opts.Level != "native" || fake.appliedOpts[agents[0].Name].NoModelRouting {
			t.Fatal("fallback applied to the wrong agent")
		}
		if err := saveLocalEnrollmentState(&localEnrollmentState{
			AgentName: agent.Name, ConfigPath: agent.ConfigPath, Level: opts.Level,
			ModelRoutingDisabled: opts.NoModelRouting,
		}); err != nil {
			t.Fatal(err)
		}
		offer := updateAgentOffer(agent, updateTestInstance, true)
		if !declinedOnboardingCapability(agent, "full") || declinedOnboardingCapability(agents[0], "full") || offer.selection.ModelRouting || !containsString(offer.missing, "approvals") {
			t.Fatalf("explicit level %v: update lost the per-agent choice: %+v", explicit, offer)
		}
	}
}

func TestEnabledControlPreferenceWarning(t *testing.T) {
	testenv.SetTempHome(t)
	agent := threeAgents()[1]
	path, err := onboardingChoicePath(agent, "control")
	if err != nil {
		t.Fatal(err)
	}
	if err = os.MkdirAll(path, 0700); err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	rememberEnabledControl(&out, agent)
	if !bytes.Contains(out.Bytes(), []byte("Warning: control enabled")) {
		t.Fatal(out.String())
	}
}
