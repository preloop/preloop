package cmd

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
)

// enableCustomCodexControl uses the registration's durable credential directly.
// Issuing a normal CLI session here would enroll a second, unrelated principal.
func enableCustomCodexControl(client *api.Client, id, path string, out io.Writer) error {
	home := os.Getenv("CODEX_HOME")
	if !filepath.IsAbs(home) || filepath.Clean(home) != home || strings.TrimSpace(home) != home || strings.ContainsAny(home, "\r\n") {
		return fmt.Errorf("set CODEX_HOME to the absolute path of the intended Codex profile")
	}
	agent := AgentConfig{Name: "Codex CLI", ConfigPath: filepath.Join(home, "config.toml")}
	if info, err := os.Stat(agent.ConfigPath); err != nil || !info.Mode().IsRegular() {
		return fmt.Errorf("expected an existing config.toml in CODEX_HOME")
	}
	spec := codexAgentControlSidecarSpec()
	unit := agentControlSidecarServiceFile(spec)
	if unit == "" {
		return errAgentControlSidecarServiceUnsupported
	}
	for _, file := range []string{unit, spec.socketPath()} {
		if _, err := os.Lstat(file); !os.IsNotExist(err) {
			return fmt.Errorf("Codex sidecar already present or inaccessible; stop and disable it before selecting a profile")
		}
	}
	route, err := pinnedPermissionRoute(path, permissionSourceCodexCLI)
	if err != nil {
		return err
	}
	base := strings.TrimRight(client.BaseURL(), "/")
	if strings.TrimRight(route.pinned.BaseURL, "/") != base {
		return fmt.Errorf("select the instance used by the Codex credential first")
	}
	detail, err := getManagedAgentDetail(client, id)
	if err != nil {
		return err
	}
	a := detail.Agent
	if a.ID != id || a.AgentKind != "codex" || a.SessionSourceType != "custom" || a.LifecycleState != "active" || a.SessionSourceID == "" || a.ControlOnline {
		return fmt.Errorf("select an active custom Codex registration without an online sidecar")
	}
	token := route.pinned.Token
	if err := verifyManualAgentKey(client, id, token); err != nil {
		return err
	}
	doc, err := loadAgentConfigDocument(agent)
	if err != nil {
		return err
	}
	if _, exists := lookupMCPServerContainer(doc)["preloop"]; exists {
		mcpToken := manualMCPBearer(doc)
		if mcpToken == "" {
			return fmt.Errorf("cannot verify the Preloop MCP key in CODEX_HOME")
		}
		if err := verifyManualAgentKey(client, id, mcpToken); err != nil {
			return fmt.Errorf("CODEX_HOME has an unverified or different Preloop MCP registration")
		}
	}
	agent.RuntimePrincipalID = a.SessionSourceID
	agent.DisplayName = a.DisplayName
	control := buildManagedAgentControlConfig(agent, base, token, &a, nil, nil)
	control["session_source_type"] = a.SessionSourceType
	control["session_source_id"] = a.SessionSourceID
	control["codex_home"] = home
	config := spec.ConfigPath()
	if info, err := os.Lstat(config); !os.IsNotExist(err) {
		if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0077 != 0 {
			return fmt.Errorf("expected a private, regular control file in CODEX_HOME")
		}
		previous, ok := readPreloopControlFile(config)
		if !ok || lookupString(previous, "managed_agent_id") != id || lookupString(previous, "codex_home") != home || lookupString(previous, "control_ws_url") != managedAgentControlWebSocketURL(base) {
			return fmt.Errorf("refusing to replace existing control settings in CODEX_HOME")
		}
		for k, v := range previous {
			if _, exists := control[k]; !exists {
				control[k] = v
			}
		}
	}
	data, err := json.MarshalIndent(map[string]any{"control": control}, "", "  ")
	if err != nil {
		return err
	}
	if err := writeFileAtomic(config, data, 0600); err != nil {
		return err
	}
	if err := agentControlSidecarServiceInstaller(spec, out); err != nil {
		return fmt.Errorf("control configured, but sidecar installation failed: %w", err)
	}
	fmt.Fprintf(out, "Configured Agent Control for Codex %s. Check Agent Control online in Agents before sending a prompt.\n", id)
	return nil
}
