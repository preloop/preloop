package cmd

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/config"
	"github.com/spf13/cobra"
)

type installedAgentIntegration struct {
	agent AgentConfig
	state localEnrollmentState
}

// Update starts from the enrollment ledger. Discovery can pick a different
// config path for the same installation, and it stops after the first path.
func installedAgentIntegrations(discovered []AgentConfig, baseURL string) ([]installedAgentIntegration, error) {
	configDir, err := config.GetConfigDir()
	if err != nil {
		return nil, err
	}
	stateDir := filepath.Join(configDir, "agents", "state")
	files, err := os.ReadDir(stateDir)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var installed []installedAgentIntegration
	seen := map[string]int{}
	for _, file := range files {
		if file.IsDir() || file.Type()&os.ModeSymlink != 0 || !strings.HasSuffix(file.Name(), ".json") {
			continue
		}
		raw, err := os.ReadFile(filepath.Join(stateDir, file.Name()))
		if err != nil {
			return nil, fmt.Errorf("read an agent enrollment record: %w", err)
		}
		var record localEnrollmentState
		if err := json.Unmarshal(raw, &record); err != nil {
			return nil, fmt.Errorf("read an agent enrollment record: %w", err)
		}
		if record.AgentName == "" || record.ConfigPath == "" {
			continue
		}
		agent := AgentConfig{Name: record.AgentName, ConfigPath: record.ConfigPath}
		// Prefer the current ledger file when both a legacy and a newer
		// record refer to the same config path.
		state, err := loadLocalEnrollmentState(agent)
		if err != nil {
			return nil, err
		}
		if state.OffboardArchived || state.RestoredAt != nil ||
			(state.AppliedAt.IsZero() && state.ManagedServerURL == "" && state.Level == "") {
			continue
		}
		if state.ManagedServerURL != "" &&
			strings.TrimSuffix(state.ManagedServerURL, "/mcp/v1") != strings.TrimRight(baseURL, "/") {
			continue
		}
		// A record keyed on the agent's hook settings file is the same
		// installation as its MCP config; listing both refreshed it twice.
		recorded := agent.ConfigPath
		agent.ConfigPath = canonicalInstallationConfigPath(agent, discovered)
		key := strings.ToLower(agent.Name) + "\x00" + filepath.Clean(agent.ConfigPath)
		if at, dup := seen[key]; dup {
			// Prefer the record written for the MCP config itself.
			if filepath.Clean(recorded) == filepath.Clean(agent.ConfigPath) {
				installed[at].state = *state
			}
			continue
		}
		seen[key] = len(installed)
		for _, candidate := range discovered {
			if candidate.Name == agent.Name && filepath.Clean(candidate.ConfigPath) == filepath.Clean(agent.ConfigPath) {
				agent = candidate
				break
			}
		}
		// Reload this particular config path for tool inventories. Desktop
		// configs and paths selected explicitly at enrollment may not appear
		// in discovery's single match for an agent kind.
		if agent.MCPServers == nil {
			for _, spec := range agentSpecs {
				if spec.Name != agent.Name {
					continue
				}
				agent.MCPServers, _ = spec.Parser(agent.ConfigPath)
				break
			}
		}
		installed = append(installed, installedAgentIntegration{normalizeDiscoveredAgent(agent), *state})
	}
	sort.Slice(installed, func(i, j int) bool {
		a, b := installed[i].agent, installed[j].agent
		return a.Name < b.Name || a.Name == b.Name && a.ConfigPath < b.ConfigPath
	})
	return installed, nil
}

// canonicalInstallationConfigPath maps a ledger record that names an agent's
// separate hook settings file (for example Devin's config.json next to its
// mcp_config.json) to the MCP config path of that same installation.
func canonicalInstallationConfigPath(agent AgentConfig, discovered []AgentConfig) string {
	source := permissionSourceForAgent(agent)
	if source == "" {
		return agent.ConfigPath
	}
	hookPath, err := approvalHookConfigPath(source)
	if err != nil || hookPath == "" || filepath.Clean(hookPath) != filepath.Clean(agent.ConfigPath) {
		return agent.ConfigPath
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return agent.ConfigPath
	}
	for _, spec := range agentSpecs {
		if spec.Name != agent.Name {
			continue
		}
		for _, rel := range spec.ConfigPaths {
			if filepath.Clean(filepath.Join(home, rel)) == filepath.Clean(hookPath) {
				return agent.ConfigPath // the hook file is the agent's config
			}
		}
		for _, candidate := range discovered {
			if candidate.Name == agent.Name {
				return candidate.ConfigPath
			}
		}
		if path, ok := detectInstalledAgent(home, spec); ok {
			return path
		}
	}
	return agent.ConfigPath
}

func updateUsageHookOptions(agent AgentConfig) (installed, transcript bool) {
	switch source := permissionSourceForAgent(agent); source {
	case permissionSourceCursor, permissionSourceCopilotCLI:
		path, err := approvalHookConfigPath(source)
		if err != nil {
			return false, false
		}
		doc, exists, err := loadJSONDocumentIfExists(path)
		if err != nil || !exists {
			return false, false
		}
		hooks := compactJSON(doc["hooks"])
		return strings.Contains(hooks, usageHookCommandMarker), strings.Contains(hooks, "--store-transcript")
	default:
		return false, false
	}
}

func agentIntegrationRefreshOptions(
	entry installedAgentIntegration, client *api.Client, input io.Reader, output io.Writer,
) managedEnrollmentOptions {
	usageHooks, transcript := updateUsageHookOptions(entry.agent)
	level := previousOnboardingLevel(&entry.state)
	noRouting := entry.state.ModelRoutingDisabled || level == "tools" || level == "native"
	return managedEnrollmentOptions{
		Client: client, Input: input, Output: output,
		AgentPrepared: true, AutoApprove: true, SkipConfirmation: true, Reviewed: true,
		// A routed agent gets the gateway probe `agents validate --live`
		// sends, once every refresh is written (see verifyRefreshedRoutes).
		LiveValidate: !noRouting, DeferLiveValidate: !noRouting, SkipLiveValidate: noRouting,
		Level: level, NoModelRouting: noRouting,
		NoAgentControl: !entry.state.ControlEnabled,
		// `sidecar disable` is sticky: only an explicit enable clears it.
		NoSidecar:    sidecarDisabledByUser(entry.agent),
		Approvals:    nativeApprovalGatesInstalled(entry.agent),
		NoUsageHooks: !usageHooks, StoreTranscript: transcript,
	}
}

var refreshInstalledAgent = executeManagedEnrollment

func updateAgentIntegrationsFromState(cmd *cobra.Command) error {
	output := cmd.OutOrStdout()
	input := bufio.NewReader(cmd.InOrStdin())
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return err
	}
	if !client.IsAuthenticated() {
		return nil
	}
	baseURL, err := resolveConfiguredAPIURL()
	if err != nil {
		return err
	}
	discovered, err := discoverAgentsWithAuth(output, true, false)
	if err != nil {
		return err
	}
	installed, err := installedAgentIntegrations(discovered, baseURL)
	if err != nil {
		return err
	}
	yes, _ := cmd.Flags().GetBool("yes")
	interactive := !yes && loginTerminal() && strings.TrimSpace(FlagToken) == "" &&
		strings.TrimSpace(os.Getenv(config.EnvToken)) == ""
	if !interactive && !yes {
		return nil
	}
	if !interactive && len(installed) == 0 {
		return nil
	}
	managed, err := listManagedAgents(client)
	if err != nil {
		return fmt.Errorf("find onboarded agents for the selected account: %w", err)
	}
	names := map[string]bool{}
	var existing []installedAgentIntegration
	for _, entry := range installed {
		names[entry.agent.Name] = true
		if FlagAccount != "" || FlagProfile != "" {
			remote := findManagedAgentForDiscovered(managed, entry.agent)
			if remote == nil {
				continue
			}
		}
		existing = append(existing, entry)
	}
	var failures []error
	var routed []AgentConfig
	if len(existing) > 0 {
		fmt.Fprintln(output, "\nInstalled agent integrations")
		for _, entry := range existing {
			fmt.Fprintf(output, "  %s (%s)\n", resolveAgentDisplayName(entry.agent), previousOnboardingLevel(&entry.state))
		}
		if yes || confirmUpdateIntegrations(input, output, "Refresh these integrations at their current setup levels?") {
			for _, entry := range existing {
				opts := agentIntegrationRefreshOptions(entry, client, input, output)
				if offerAgentControl(entry, interactive, input, output) {
					opts.NoAgentControl = false
				}
				if remote := findManagedAgentForDiscovered(managed, entry.agent); remote != nil {
					opts.PreferredModel = remote.LatestModelAlias
					// The latest model the agent used is not necessarily one it
					// may use; the model picker keeps the refresh within these.
					if governance, err := fetchManagedAgentGovernance(client, remote.ID); err == nil {
						opts.AllowedModels = governanceAllowedModels(governance.Config)
					}
				}
				if opts.DeferLiveValidate {
					entry.agent.deferredProbe = &enrollmentProbeTransaction{}
				}
				if err := ignoreLauncherSkipped(refreshInstalledAgent(entry.agent, opts)); err != nil {
					failures = append(failures, fmt.Errorf("%s: %w", resolveAgentDisplayName(entry.agent), err))
				} else if opts.DeferLiveValidate {
					routed = append(routed, entry.agent)
				}
			}
			verifyRefreshedRoutes(client, routed, output)
		}
		reportAgentControlStatus(client, existing, output)
	}
	if interactive {
		var newAgents []AgentConfig
		for _, agent := range discovered {
			if !names[agent.Name] && findManagedAgentForDiscovered(managed, agent) == nil {
				newAgents = append(newAgents, agent)
			}
		}
		// Offer only agents onboarding can set up; say why the rest are left out.
		newAgents, configOnly := splitRuntimeMissingCandidates(newAgents)
		if len(configOnly) > 0 {
			fmt.Fprintln(output, "\nNot offered for setup:")
			printRuntimeMissingOnboardingSkips(output, configOnly)
		}
		if len(newAgents) > 0 {
			var labels []string
			for _, agent := range newAgents {
				labels = append(labels, resolveAgentDisplayName(agent))
			}
			fmt.Fprintf(output, "\nNewly discovered: %s\n", strings.Join(labels, ", "))
			if confirmUpdateIntegrations(input, output, "Set up any newly discovered agents?") {
				failures = append(failures, promptToOnboardDiscoveredAgentsWithIO(newAgents, false, input, output))
			}
		}
	}
	return errors.Join(failures...)
}

// verifyRefreshedRoutes sends each refreshed model-routed agent the gateway
// probe `preloop agents validate --live` sends, so a refresh does not leave
// a routed login unverified. Agents the probe does not support are named.
var verifyRefreshedRoutes = func(client *api.Client, agents []AgentConfig, output io.Writer) {
	if len(agents) == 0 {
		return
	}
	fmt.Fprintln(output, "\nChecking the refreshed gateway routes")
	for _, result := range runDeferredLiveValidationsParallel(client, agents, output) {
		if result.Outcome != nil && !result.Outcome.Attempted && !supportsManagedLiveValidation(result.Agent) {
			fmt.Fprintf(output, "  %s: not checked; this agent has no direct gateway probe\n",
				resolveAgentDisplayName(result.Agent))
		}
	}
}

func confirmUpdateIntegrations(input *bufio.Reader, output io.Writer, prompt string) bool {
	line, _ := promptForTextInput(input, output, prompt+" [y/N] ")
	return strings.EqualFold(line, "y") || strings.EqualFold(line, "yes")
}
