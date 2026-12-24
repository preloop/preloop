package cmd

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/spf13/cobra"
)

var agentsApprovalsCmd = &cobra.Command{Use: "approvals", Short: "Add missing approval hooks to a connected agent"}
var agentsApprovalsEnableCmd = &cobra.Command{
	Use: "enable <agent>", Short: "Add missing approval hooks and leave the rest of the setup unchanged",
	Long: `Add the approval hooks a connected agent is missing. The agent keeps its key,
model, MCP servers and console control. Nothing is asked, so the command also
works without a terminal.

For Claude Code this includes the hook that asks its own permission prompts in
Preloop. --no-claude-prompts removes that hook and remembers the choice.`,
	Args: cobra.ExactArgs(1), RunE: runAgentsApprovalsEnable,
}

func init() {
	agentsApprovalsEnableCmd.Flags().Bool("no-claude-prompts", false, "Claude Code only: keep the prompts Claude Code raises itself in the terminal")
}

// approvalsEnableSupported lists the agents whose approval gate is a command
// hook next to an already installed key. The others need plugin settings that
// only onboarding writes.
func approvalsEnableSupported(agent AgentConfig) bool {
	switch permissionSourceForAgent(agent) {
	case permissionSourceClaudeCode, permissionSourceCodexCLI, permissionSourceCursor, permissionSourceCopilotCLI, permissionSourceDevinCLI:
		return true
	}
	return false
}

func approvalsEnableCommand(agent AgentConfig) string {
	return "preloop agents approvals enable " + shellQuoteAgentName(agent.Name)
}

func runAgentsApprovalsEnable(cmd *cobra.Command, args []string) error {
	discovered, err := discoverAgentsWithAuth(io.Discard, false, false)
	if err != nil {
		return err
	}
	agent, err := findDiscoveredAgent(discovered, args[0])
	if err != nil {
		return err
	}
	// The command states a choice either way. The update offer has no such
	// flag and keeps an earlier opt-out.
	var choice *bool
	noPrompts := false
	if flag := cmd.Flags().Lookup("no-claude-prompts"); flag != nil {
		noPrompts = flag.Value.String() == "true"
		choice = &noPrompts
	}
	if noPrompts && !isClaudeCodeAgent(agent) {
		return errors.New("--no-claude-prompts applies to Claude Code only")
	}
	if !approvalsEnableSupported(agent) {
		return fmt.Errorf("add approvals to %s with preloop agents onboard %s", agent.Name, shellQuoteAgentName(agent.Name))
	}
	if isClaudeCodeAgent(agent) {
		if managed := claudeManagedApprovalHookPath(); managed != "" {
			return fmt.Errorf("the approval hooks come from managed settings (%s); change them there", managed)
		}
	}
	out := cmd.OutOrStdout()
	if isClaudeCodeAgent(agent) && nativeApprovalGatesInstalled(agent) {
		return setClaudePromptHook(out, agent, !noPrompts)
	}
	if agentApprovalHookLocation(agent, permissionSourceForAgent(agent)) != "" {
		fmt.Fprintf(out, "The approval hooks of %s are already installed.\n", agent.Name) //nolint:errcheck
		return nil
	}
	return addApprovalHooks(out, agent, choice)
}

// setClaudePromptHook adds or removes only the PermissionRequest hook of a
// setup that already has approval hooks. It needs no sign-in: the hook uses
// the credential that is already installed.
func setClaudePromptHook(out io.Writer, agent AgentConfig, enabled bool) error {
	path, err := permissionHookCredentialPath(agent)
	if err != nil {
		return err
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return fmt.Errorf("the approval credential of %s is missing; run preloop agents onboard %s", agent.Name, shellQuoteAgentName(agent.Name))
	}
	stored := map[string]json.RawMessage{}
	var cred permissionHookCredential
	if json.Unmarshal(data, &stored) != nil || json.Unmarshal(data, &cred) != nil || strings.TrimSpace(cred.Token) == "" {
		return fmt.Errorf("the approval credential of %s cannot be read; run preloop agents onboard %s", agent.Name, shellQuoteAgentName(agent.Name))
	}
	if cred.NoClaudePrompts == enabled {
		// Only the choice changes. The key and every other field stay.
		delete(stored, "no_claude_prompts")
		if !enabled {
			stored["no_claude_prompts"] = json.RawMessage("true")
		}
		if data, err = json.MarshalIndent(stored, "", "  "); err != nil {
			return err
		}
		if err := writePrivateHookFile(path, data); err != nil {
			return fmt.Errorf("failed to save the choice: %w", err)
		}
	}
	if enabled && declinedOnboardingCapability(agent, claudePromptsCapability) {
		// An explicit opt-in replaces an earlier "don't ask again".
		if err := setOnboardingCapabilityDeclined(agent, claudePromptsCapability, false); err != nil {
			return err
		}
	}
	configPath, err := approvalHookConfigPath(permissionSourceClaudeCode)
	if err != nil {
		return err
	}
	if enabled != claudePromptHookInstalled() {
		waitMessage := approvalHookWaitMessage(cred.BaseURL)
		if err := syncClaudePromptHook(agent, configPath, waitMessage); err != nil {
			return err
		}
	}
	if !enabled {
		fmt.Fprintln(out, "Claude Code's own prompts stay in the terminal. Other approvals are unchanged. Restart running Claude Code sessions.") //nolint:errcheck
		return nil
	}
	client, agentID := approvalsEnableClient(agent, cred.BaseURL)
	printClaudePromptNotice(out, agent, client, approvalHookBaseURL(cred.BaseURL), agentID)
	fmt.Fprintln(out, "Nothing else changed: same key, model and MCP servers. Restart running Claude Code sessions to use the hook.") //nolint:errcheck
	return nil
}

// approvalsEnableClient finds the agent on the instance the hook uses, for the
// notice only. Without a sign-in the notice says how to check later.
func approvalsEnableClient(agent AgentConfig, baseURL string) (*api.Client, string) {
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil || !client.IsAuthenticated() || strings.TrimRight(client.BaseURL(), "/") != approvalHookBaseURL(baseURL) {
		return nil, ""
	}
	managed, err := getManagedAgentForDiscovered(client, agent)
	if err != nil {
		return nil, ""
	}
	return client, managed.ID
}

// addApprovalHooks installs the approval hooks with the key the agent already
// uses for MCP, after checking that it belongs to this agent.
func addApprovalHooks(out io.Writer, agent AgentConfig, noClaudePrompts *bool) error {
	state, err := loadLocalEnrollmentState(agent)
	if err != nil {
		return fmt.Errorf("set up %s with preloop agents onboard first", agent.Name)
	}
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return err
	}
	base := strings.TrimRight(client.BaseURL(), "/")
	if state.ManagedServerURL != base+"/mcp/v1" {
		return fmt.Errorf("select the instance used to set up %s first", agent.Name)
	}
	registration, err := loadAgentConfigDocument(agent)
	if isClaudeCodeAgent(agent) {
		registration, err = loadJSONDocument(claudeMCPPath(agent))
	}
	if err != nil {
		return err
	}
	token := manualMCPBearer(registration)
	if token == "" {
		return fmt.Errorf("could not find the Preloop MCP key for %s", agent.Name)
	}
	managed, err := getManagedAgentForDiscovered(client, agent)
	if err != nil {
		return err
	}
	if err := verifyManualAgentKey(client, managed.ID, token); err != nil {
		return err
	}
	if noClaudePrompts != nil && isClaudeCodeAgent(agent) {
		previous := noClaudePromptsChoice
		noClaudePromptsChoice = noClaudePrompts
		defer func() { noClaudePromptsChoice = previous }()
	}
	if err := installApprovalHooks(agent, base, token, out); err != nil {
		return err
	}
	if isClaudeCodeAgent(agent) {
		// Prints nothing when the prompt hook was left out.
		printClaudePromptNotice(out, agent, client, base, managed.ID)
		if !claudePromptHookInstalled() {
			fmt.Fprintln(out, "  Claude Code's own prompts stay in the terminal.") //nolint:errcheck
		}
		if _, err := enablePermissionPromptBuiltin(client, managed.ID, out); err != nil {
			fmt.Fprintf(out, "  Warning: %v\n", err) //nolint:errcheck
		}
	}
	if state.Level == "tools" {
		state.Level = "native"
		if err := saveLocalEnrollmentState(state); err != nil {
			return err
		}
	}
	if err := setOnboardingCapabilityDeclined(agent, "approvals", false); err != nil {
		return err
	}
	fmt.Fprintf(out, "Added the approval hooks to %s. It keeps its key, model and MCP servers. Restart running sessions.\n", agent.Name) //nolint:errcheck
	return nil
}
