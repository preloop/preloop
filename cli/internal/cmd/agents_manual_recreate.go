package cmd

import (
	"encoding/json"
	"io"
	"os"
	"path/filepath"
)

// manualPreparedUserConfigName is the prepared Claude Code user configuration
// that resume saves for the owner when it cannot write the file itself.
const manualPreparedUserConfigName = "claude.json"

// recoverIssuedAgentKey returns the key the pending setup issued, read from
// the approval hook's credential under ~/.preloop. That directory survives a
// container recreate when it is on a volume. A key that does not match the
// setup's fingerprint is never returned.
func recoverIssuedAgentKey(agent AgentConfig, tokenSHA256 string) string {
	if tokenSHA256 == "" {
		return ""
	}
	path, err := permissionHookCredentialPath(agent)
	if err != nil {
		return ""
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return ""
	}
	var credential permissionHookCredential
	if json.Unmarshal(data, &credential) != nil || sha256Hex(credential.Token) != tokenSHA256 {
		return ""
	}
	return credential.Token
}

// restoreClaudeUserRegistration puts back the managed MCP registration in
// Claude Code's user configuration, which onboarding wrote itself and which
// has gone missing, for example because the container was recreated and the
// file was not on a volume. It writes the file when it can. Otherwise it
// prepares the complete file for the owner. It reports whether the
// registration is in place now.
func restoreClaudeUserRegistration(state *manualResumeState, agent AgentConfig, output io.Writer) bool {
	displayName := firstNonEmptyString(state.DisplayName, state.AgentName)
	path := claudeUserConfigPath(agent)
	token := recoverIssuedAgentKey(agent, state.TokenSHA256)
	if token == "" {
		printManualLine(output, "The managed MCP registration in %s is missing, and the key this setup issued is no longer on this machine.", path)
		printManualLine(output, "Start over: preloop agents onboard --cancel %s, then preloop agents onboard", shellQuoteAgentName(displayName))
		printManualLine(output, "Keep %s on a volume so that recreating the container does not drop it. Guide: %s", path, manualSetupDocsURL)
		return false
	}
	probe := probeWriteTarget(configWriteTarget{
		Label: "Claude Code user configuration (MCP server)",
		Path:  path,
		Role:  writeRoleUserConfig,
	})
	if probe.Writable {
		var err error
		if state.Level != "" {
			err = updateClaudeUserMCPRegistration(agent, state.BaseURL, token)
		} else {
			err = syncClaudeCodeManagedMCPServer(agent, state.BaseURL, token)
		}
		if err == nil {
			printManualLine(output, "  ✓ Re-applied the managed MCP registration in %s (it was missing).", path)
			printManualLine(output, "  Keep %s on a volume so that recreating the container does not drop it.", path)
			return true
		}
		printManualLine(output, "  ✗ could not re-apply the managed MCP registration in %s: %v", path, err)
	}
	prepared, err := prepareClaudeUserConfig(state, agent, path, token)
	if err != nil {
		printManualLine(output, "Apply the managed MCP registration in %s, then resume onboarding. It could not be prepared: %v", path, err)
		return false
	}
	printManualLine(output, "%s is not writable from here and lacks the managed MCP registration.", path)
	printManualLine(output, "Apply it: copy %s to %s (it holds the agent key), then run: %s", prepared, path, manualResumeCommand(displayName))
	return false
}

// prepareClaudeUserConfig saves the complete user configuration, the current
// content plus the managed entry, next to the setup's other instructions.
func prepareClaudeUserConfig(state *manualResumeState, agent AgentConfig, path, token string) (string, error) {
	dir := state.BundleDir
	if dir == "" {
		dir = manualOffboardBundleDir(agent)
	}
	if dir == "" {
		return "", os.ErrNotExist
	}
	doc, _, err := loadJSONDocumentIfExists(path)
	if err != nil {
		return "", err
	}
	if doc == nil {
		doc = map[string]interface{}{}
	}
	userAgent := AgentConfig{Name: agent.Name, ConfigPath: path}
	adapter := managedMCPAdapterForAgent(userAgent)
	servers, err := adapter.EnsureServerContainer(doc)
	if err != nil {
		return "", err
	}
	servers["preloop"] = adapter.BuildManagedServer(state.BaseURL, token)
	data, err := json.MarshalIndent(doc, "", "  ")
	if err != nil {
		return "", err
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return "", err
	}
	prepared := filepath.Join(dir, manualPreparedUserConfigName)
	if err := os.WriteFile(prepared, append(data, '\n'), 0o600); err != nil {
		return "", err
	}
	return prepared, os.Chmod(prepared, 0o600)
}

// forgetRevokedLocalKey removes what still holds the key of a setup that was
// cancelled or expired, where this process can write it: the approval hook
// credential and the managed MCP registration. Entries holding another key
// are kept.
func forgetRevokedLocalKey(agent AgentConfig, tokenSHA256 string) {
	if recoverIssuedAgentKey(agent, tokenSHA256) != "" {
		if path, err := permissionHookCredentialPath(agent); err == nil {
			_ = os.Remove(path)
		}
	}
	if !isClaudeCodeAgent(agent) || isClaudeCodeUserMCPConfig(agent) {
		return
	}
	registration, err := loadJSONDocument(claudeUserConfigPath(agent))
	if err == nil && tokenSHA256 != "" && sha256Hex(manualMCPBearer(registration)) == tokenSHA256 {
		_ = removeClaudeCodeManagedMCPServer(agent)
	}
}

// onlyPreloopHooksRemain is true when the Preloop hook commands are all that
// is left of the setup in the file. They hold no key.
func onlyPreloopHooksRemain(agent AgentConfig, baseURL string) bool {
	doc, err := loadJSONDocument(agent.ConfigPath)
	if err != nil {
		return false
	}
	references := preloopReferencesIn(agent, doc, baseURL)
	return len(references) == 1 && references[0] == "hooks (Preloop hook commands)"
}
