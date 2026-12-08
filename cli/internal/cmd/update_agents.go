package cmd

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"github.com/preloop/preloop/cli/internal/config"
)

type installedAgentIntegration struct {
	agent AgentConfig
	state localEnrollmentState
}

// Start from the enrollment ledger. Discovery can pick a different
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
		// installation as its MCP config.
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
