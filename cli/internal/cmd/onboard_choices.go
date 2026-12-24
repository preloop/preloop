package cmd

import (
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
)

// Choices have the same identity as the local enrollment, but live outside
// its ledger. An agent can decline setup before it has an enrollment, and
// offboarding deletes that ledger. One file per question keeps concurrent
// answers independent and never stores a config path, token or account ID.
func onboardingChoicePath(agent AgentConfig, capability string) (string, error) {
	switch capability {
	case "full", "approvals", "control", claudePromptsCapability:
	default:
		return "", fmt.Errorf("unknown onboarding capability %q", capability)
	}
	state, err := localEnrollmentStatePath(agent.Name, agent.ConfigPath)
	if err != nil {
		return "", err
	}
	key := strings.TrimSuffix(filepath.Base(state), ".json")
	return filepath.Join(filepath.Dir(filepath.Dir(state)), "choices", key, capability), nil
}

func declinedOnboardingCapability(agent AgentConfig, capability string) bool {
	// An explicit sidecar disable predates the per-agent questions and
	// remains in force until the corresponding sidecar is enabled again.
	if capability == "control" {
		var spec agentControlSidecarSpec
		switch {
		case isClaudeCodeAgent(agent):
			spec = claudeAgentControlSidecarSpec()
		case isCodexCLIAgent(agent):
			spec = codexAgentControlSidecarSpec()
		case isOpenCodeAgent(agent):
			spec = openCodeAgentControlSidecarSpec()
		}
		if spec.Command != "" {
			if _, err := os.Stat(spec.disabledMarkerPath()); err == nil {
				return true
			}
		}
	}
	path, err := onboardingChoicePath(agent, capability)
	if err != nil {
		return false
	}
	data, err := os.ReadFile(path)
	return err == nil && string(data) == "declined\n"
}

func setOnboardingCapabilityDeclined(agent AgentConfig, capability string, declined bool) error {
	path, err := onboardingChoicePath(agent, capability)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	answer := "selected\n"
	if declined {
		answer = "declined\n"
	}
	return writeFileAtomic(path, []byte(answer), 0o600)
}

// Remember only choices made in the command or review. A missing login,
// unsupported adapter, unavailable Node runtime or historical setup level
// is not evidence that the user declined a capability.
func (r *onboardRun) rememberOnboardingChoices(agent AgentConfig) {
	save := func(capability string, declined bool) {
		if err := setOnboardingCapabilityDeclined(agent, capability, declined); err != nil {
			fmt.Fprintf(r.output, "Warning: could not save %s preference for %s: %v\n", capability, agent.Name, err)
		}
	}
	// A confirmed fallback belongs to this agent, even when the run
	// accepted the default level and other agents kept model routing.
	if r.sel.withoutModel[onboardAgentID(agent)] {
		save("full", true)
	} else if r.sel.levelChosen {
		save("full", !r.sel.Full || !r.sel.ModelRouting)
	}
	if r.sel.Approvals != nil && (r.sel.approvalsChosen || r.sel.levelChosen && *r.sel.Approvals) && isApprovalHookSupportedAgent(agent) {
		save("approvals", !*r.sel.Approvals)
	}
	if r.base.NoSidecar && (isCodexCLIAgent(agent) || isOpenCodeAgent(agent)) {
		save("control", true)
	} else if (r.sel.controlChosen || r.sel.levelChosen && r.sel.AgentControl) && supportsAgentControlChannel(agent) {
		save("control", !r.sel.AgentControl)
	}
}

// Offboarding withdraws the capabilities offered by this version. Leave
// capabilities the agent does not support yet unanswered.
func rememberOffboardChoices(agent AgentConfig, out io.Writer) {
	choices := []string{"full"}
	if isApprovalHookSupportedAgent(agent) {
		choices = append(choices, "approvals")
	}
	if supportsAgentControlChannel(agent) {
		choices = append(choices, "control")
	}
	for _, capability := range choices {
		if err := setOnboardingCapabilityDeclined(agent, capability, true); err != nil {
			fmt.Fprintf(out, "Warning: could not save %s preference for %s: %v\n", capability, agent.Name, err)
		}
	}
}

func rememberEnabledControl(out io.Writer, agent AgentConfig) {
	if err := setOnboardingCapabilityDeclined(agent, "control", false); err != nil {
		fmt.Fprintf(out, "Warning: control enabled but could not save preference for %s: %v\n", agent.Name, err)
	}
}
