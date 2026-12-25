package cmd

import (
	"bufio"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"

	"github.com/spf13/cobra"
)

// These are independent choices. In particular an older spend enrollment
// says nothing about whether the user was ever offered approvals or control.
type updateOffer struct {
	agent       AgentConfig
	missing     []string
	selection   onboardSelection
	controlOnly bool
	// targeted offers add only what is missing. The agent keeps its key,
	// model and MCP setup, so running sessions are not cut off.
	targeted bool
}

func updateAgentOffer(agent AgentConfig, baseURL string, controlHandled bool) updateOffer {
	offer := updateOffer{agent: agent}
	state, err := readLocalEnrollmentState(agent)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return offer
	}
	if agentRuntimeMissing(agent) || (state == nil && resolvedAgentRuntimeState(agent) != agentRuntimeStatePresent) {
		return offer
	}
	if state != nil && (state.OffboardArchived || state.RestoredAt != nil || state.CancelledLocallyPending ||
		state.Unattended || state.ManagedServerURL != "" && state.ManagedServerURL != baseURL+"/mcp/v1") {
		return offer
	}
	if _, err := loadManualResumeState(agent); !errors.Is(err, os.ErrNotExist) {
		return offer
	}
	if entry, ok := agent.MCPServers["preloop"]; ok && entry.URL != "" && entry.URL != baseURL+"/mcp/v1" {
		return offer
	}

	// Restrict this probe to local reads. Normal enrollment validation can
	// repair hooks and run plugins, which requires an accepted review.
	routed := state != nil && !state.ModelRoutingDisabled &&
		(previousOnboardingLevel(state) == "spend" || state.Level == "full")
	// A gateway-only setup is missing its managed MCP entry. A complete
	// inventory is required because some clients keep that entry separately.
	routes := inventoryDiscoveryRoutes(agent)
	missingMCP := routes.Completeness == "complete" && routes.Managed == 0 && !isClaudeCodeAgent(agent)
	full := !declinedOnboardingCapability(agent, "full") &&
		(state == nil || missingMCP || agent.OnboardingState == "incomplete" || agent.OnboardingState == "gateway_only" ||
			supportLevelForAgent(agent) == agentSupportLevelFull && !routed)
	approvals := isApprovalHookSupportedAgent(agent) && !declinedOnboardingCapability(agent, "approvals")
	control := supportsAgentControlChannel(agent) && !declinedOnboardingCapability(agent, "control")
	if isExtensionHarness(agent) && !control {
		// Its plugin is required by every supported setup.
		return offer
	}
	if full {
		offer.missing = append(offer.missing, "full")
	}
	doc, _ := loadAgentConfigDocument(agent)
	channel, _ := agentControlConfigFromDocument(agent, doc)
	if approvals {
		present := agentApprovalHookLocation(agent, permissionSourceForAgent(agent)) != ""
		if isExtensionHarness(agent) {
			present = lookupString(channel, "native_tool_approvals") == "on"
		}
		if !present {
			offer.missing = append(offer.missing, "approvals")
		} else if claudePromptHookMissing(agent) {
			offer.missing = append(offer.missing, claudePromptsCapability)
		}
	}
	if control && !controlHandled && (!openCodeRemoteControlOn(channel) ||
		lookupString(channel, "control_ws_url") != managedAgentControlWebSocketURL(baseURL) ||
		updateSidecarMissing(agent)) {
		offer.missing = append(offer.missing, "control")
	}

	// Scope the review to this agent and the existing or proposed capabilities.
	// An update must never opt someone into runner installation or reporting.
	noRunner := false
	sel := onboardSelection{Runner: &noRunner}
	switch {
	case full:
		sel.setLevel("full")
	case routed && approvals:
		sel.setLevel("spend")
	case approvals:
		sel.setLevel("native")
	default:
		sel.setLevel("tools")
	}
	sel.Approvals = &approvals
	sel.AgentControl = control
	offer.targeted = state != nil && !missingMCP && !full && len(offer.missing) > 0 &&
		(!containsString(offer.missing, "approvals") || approvalsEnableSupported(agent))
	offer.controlOnly = offer.targeted && len(offer.missing) == 1 && offer.missing[0] == "control"
	offer.selection = sel
	return offer
}

func sidecarUpdateAgent(spec agentControlSidecarSpec, agents []AgentConfig) AgentConfig {
	for _, agent := range agents {
		if sidecarMatchesAgent(spec, agent) {
			return agent
		}
	}
	return AgentConfig{}
}

func sidecarMatchesAgent(spec agentControlSidecarSpec, agent AgentConfig) bool {
	return spec.Command == runtimeSessionSourceTypeForAgent(agent.Name) || spec.Command == "claude" && isClaudeCodeAgent(agent)
}

// A deferred drain already printed its own actionable instructions. For an
// unmaintained installation, look for a missing service or an old plugin.
func updateSidecarMissing(agent AgentConfig) bool {
	for _, spec := range sidecarSpecs() {
		if !sidecarMatchesAgent(spec, agent) {
			continue
		}
		return sidecarRepairNeeded(spec, agentControlSidecarServiceFile(spec))
	}
	return false
}

func sidecarRepairNeeded(spec agentControlSidecarSpec, serviceFile string) bool {
	// Windows uses the plugin directly without a managed service.
	if serviceFile != "" {
		if _, err := os.Stat(serviceFile); err != nil || !codexSidecarRunning(spec) {
			return true
		}
	}
	pkg, err := managedRuntimePackage(spec.Command, spec.PackageName)
	return err != nil || newerPlugin(runtimePins[spec.PackageName], pkg.version)
}

func (offer updateOffer) command() string {
	name := shellQuoteAgentName(offer.agent.Name)
	if offer.targeted {
		var commands []string
		for _, capability := range offer.missing {
			if capability == "control" {
				commands = append(commands, "preloop agents control enable "+name)
			} else {
				commands = append(commands, approvalsEnableCommand(offer.agent))
			}
		}
		return strings.Join(commands, " && ")
	}
	sel := offer.selection
	command := "preloop agents onboard " + name + " --level " + sel.level()
	if !sel.AgentControl && supportsAgentControlChannel(offer.agent) {
		command += " --no-agent-control"
	} else if sel.AgentControl && sel.level() == "native" {
		command += " --agent-control"
	}
	if !*sel.Approvals && isApprovalHookSupportedAgent(offer.agent) && sel.Full {
		command += " --no-approvals"
	}
	return command
}

var reviewUpdateOffer = func(cmd *cobra.Command, input *bufio.Reader, offer updateOffer, baseURL string) error {
	if offer.targeted {
		for _, capability := range offer.missing {
			enable := runAgentsApprovalsEnable
			if capability == "control" {
				enable = runAgentsControlEnable
			}
			if err := enable(cmd, []string{offer.agent.Name}); err != nil {
				return err
			}
		}
		return nil
	}
	client := authenticatedDiscoveryClient()
	if client == nil {
		return errors.New("run preloop login first")
	}
	run := newOnboardRun(client, baseURL, []AgentConfig{offer.agent}, managedEnrollmentOptions{LiveValidate: true}, offer.selection, input, cmd.OutOrStdout())
	run.gather()
	if err := run.selectCandidates([]string{offer.agent.Name}); err != nil {
		return err
	}
	return run.execute()
}

func offerUpdateOnboarding(cmd *cobra.Command, agents []AgentConfig, controlHandled map[string]bool) {
	baseURL, err := resolveConfiguredAPIURL()
	if err != nil {
		return
	}
	yes, _ := cmd.Flags().GetBool("yes")
	interactive := !yes && !nonInteractiveAutoConfirm() && loginTerminal()
	input, ok := cmd.InOrStdin().(*bufio.Reader)
	if !ok {
		input = bufio.NewReader(cmd.InOrStdin())
	}
	out := cmd.OutOrStdout()
	labels := map[string]string{"full": "full onboarding", "approvals": "tool approvals", "control": "remote control",
		claudePromptsCapability: "Claude Code's own permission prompts in Preloop"}
	for _, agent := range agents {
		offer := updateAgentOffer(agent, baseURL, controlHandled[agent.Name])
		if len(offer.missing) == 0 {
			continue
		}
		var names []string
		for _, capability := range offer.missing {
			names = append(names, labels[capability])
		}
		fmt.Fprintf(out, "%s can add or repair %s.\n", agent.Name, strings.Join(names, ", "))
		if !interactive {
			fmt.Fprintln(out, "  Run", offer.command())
			continue
		}
		question := "Review setup now?"
		if offer.targeted {
			question = "Add it now? The agent keeps its key, model and MCP servers."
		}
		if offer.controlOnly {
			question = "Enable remote control from the Preloop console now?"
		}
		fmt.Fprint(out, question+" [y = yes, n = don't ask again, Enter = later] ")
		answer, err := input.ReadString('\n')
		if err != nil {
			if !errors.Is(err, io.EOF) {
				fmt.Fprintln(out, "Could not read the setup decision.")
			}
			return
		}
		switch strings.ToLower(strings.TrimSpace(answer)) {
		case "y", "yes":
			if err := reviewUpdateOffer(cmd, input, offer, baseURL); err != nil {
				fmt.Fprintf(out, "Setup incomplete: %v. Retry with %s\n", err, offer.command())
			}
		case "n", "no":
			for _, capability := range offer.missing {
				if err := setOnboardingCapabilityDeclined(agent, capability, true); err != nil {
					fmt.Fprintf(out, "Could not save the %s choice for %s.\n", labels[capability], agent.Name)
				}
			}
		}
	}
}
