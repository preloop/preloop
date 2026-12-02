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
	seen := map[string]bool{}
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
		key := strings.ToLower(agent.Name) + "\x00" + filepath.Clean(agent.ConfigPath)
		if seen[key] {
			continue
		}
		seen[key] = true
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
	return managedEnrollmentOptions{
		Client: client, Input: input, Output: output,
		AgentPrepared: true, AutoApprove: true, SkipConfirmation: true, Reviewed: true,
		SkipLiveValidate: true,
		Level:            level, NoModelRouting: entry.state.ModelRoutingDisabled || level == "tools" || level == "native",
		NoAgentControl: !entry.state.ControlEnabled, NoSidecar: true,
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
	if len(existing) > 0 {
		fmt.Fprintln(output, "\nInstalled agent integrations")
		for _, entry := range existing {
			fmt.Fprintf(output, "  %s (%s)\n", resolveAgentDisplayName(entry.agent), previousOnboardingLevel(&entry.state))
		}
		if yes || confirmUpdateIntegrations(input, output, "Refresh these integrations at their current setup levels?") {
			for _, entry := range existing {
				opts := agentIntegrationRefreshOptions(entry, client, input, output)
				if remote := findManagedAgentForDiscovered(managed, entry.agent); remote != nil {
					opts.PreferredModel = remote.LatestModelAlias
				}
				if err := refreshInstalledAgent(entry.agent, opts); err != nil {
					failures = append(failures, fmt.Errorf("%s: %w", resolveAgentDisplayName(entry.agent), err))
				}
			}
		}
	}
	if interactive {
		var newAgents []AgentConfig
		for _, agent := range discovered {
			if !names[agent.Name] && findManagedAgentForDiscovered(managed, agent) == nil {
				newAgents = append(newAgents, agent)
			}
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

func confirmUpdateIntegrations(input *bufio.Reader, output io.Writer, prompt string) bool {
	line, _ := promptForTextInput(input, output, prompt+" [y/N] ")
	return strings.EqualFold(line, "y") || strings.EqualFold(line, "yes")
}
