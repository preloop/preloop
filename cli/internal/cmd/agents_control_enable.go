package cmd

import (
	"fmt"
	"io"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/spf13/cobra"
)

var agentsControlCmd = &cobra.Command{Use: "control", Short: "Send prompts to a connected agent from the console"}
var agentsControlEnableCmd = &cobra.Command{
	Use: "enable <agent>", Short: "Enable prompts from the console for a connected agent",
	Args: cobra.ExactArgs(1), RunE: runAgentsControlEnable,
}

func init() {
	flags := agentsControlEnableCmd.Flags()
	flags.String("agent-id", "", "Bind a custom Codex registration by managed agent UUID (set CODEX_HOME)")
	flags.String("credential-file", "", "Private Codex permission credential for --agent-id")
	agentsControlEnableCmd.MarkFlagsRequiredTogether("agent-id", "credential-file")
}

func runAgentsControlEnable(cmd *cobra.Command, args []string) error {
	if cmd.Flags().Changed("agent-id") || cmd.Flags().Changed("credential-file") {
		id, _ := cmd.Flags().GetString("agent-id")
		path, _ := cmd.Flags().GetString("credential-file")
		if !isCodexCLIAgent(AgentConfig{Name: args[0]}) || !flowExecutionIDPattern.MatchString(id) || path == "" {
			return fmt.Errorf("custom control requires Codex CLI, --agent-id UUID and --credential-file")
		}
		client, err := api.NewClient(FlagToken, FlagURL)
		if err != nil {
			return err
		}
		return enableCustomCodexControl(client, id, path, cmd.OutOrStdout())
	}
	discovered, err := discoverAgentsWithAuth(io.Discard, false, false)
	if err != nil {
		return err
	}
	agent, err := findDiscoveredAgent(discovered, args[0])
	if err != nil {
		return err
	}
	if !supportsAgentControlChannel(agent) {
		return fmt.Errorf("%s does not support prompts from the console", agent.Name)
	}
	state, err := loadLocalEnrollmentState(agent)
	if err != nil {
		return fmt.Errorf("set up %s with preloop agents onboard first", agent.Name)
	}
	if err := preflightClaudeAgentControlNode(agent); err != nil {
		return err
	}
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return err
	}
	base := strings.TrimRight(client.BaseURL(), "/")
	if state.ManagedServerURL != base+"/mcp/v1" {
		return fmt.Errorf("select the instance used to set up %s first", agent.Name)
	}
	detail, err := getManagedAgentDetailForDiscovered(client, agent)
	if err != nil {
		return err
	}
	doc, err := loadAgentConfigDocument(agent)
	if err != nil {
		return err
	}
	registration := doc
	if isClaudeCodeAgent(agent) {
		registration, err = loadJSONDocument(claudeMCPPath(agent))
		if err != nil {
			return err
		}
	}
	token := manualMCPBearer(registration)
	if token == "" {
		return fmt.Errorf("could not find the Preloop MCP key for %s", agent.Name)
	}
	if err := verifyManualAgentKey(client, detail.Agent.ID, token); err != nil {
		return err
	}
	plan := managedMCPEnrollmentPlan{Agent: agent, ManagedDocument: doc}
	credential := managedAgentCredentialCreateResponse{Token: token}
	for _, c := range detail.Credentials {
		if strings.EqualFold(c.Status, "active") && c.KeyPrefix != "" && strings.HasPrefix(token, c.KeyPrefix) {
			credential.Credential = c
			break
		}
	}
	session, err := issueRuntimeSessionToken(client, agent, detail.Agent.ManagedMCPServers)
	if err != nil {
		return err
	}
	plan, err = applyManagedAgentControlConfig(plan, base, &credential, &detail.Agent, session)
	if err != nil {
		return err
	}
	if !isClaudeCodeAgent(agent) && !isCodexCLIAgent(agent) && !isOpenCodeAgent(agent) {
		if err := writeAgentConfigDocument(agent, plan.ManagedDocument); err != nil {
			return err
		}
	}
	state.ControlEnabled = true
	if err := saveLocalEnrollmentState(state); err != nil {
		return err
	}
	result := agentControlRuntimePluginInstaller(agent, cmd.OutOrStdout())
	if result["control_plugin_verified"] != true && result["control_plugin_installed"] != true {
		return fmt.Errorf("could not enable prompts for %s: %s", agent.Name, agentControlPluginStatus(result))
	}
	maybeEnableCodexSidecarOnOnboard(agent, managedEnrollmentOptions{}, result, cmd.OutOrStdout())
	for _, note := range plan.Notes {
		fmt.Fprintln(cmd.OutOrStdout(), publicPlanNote(note))
	}
	rememberEnabledControl(cmd.ErrOrStderr(), agent)
	return nil
}
