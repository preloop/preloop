package cmd

import (
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
)

// installedPreloopKey returns the Preloop MCP key an agent config currently
// holds, or "" when the config has none or cannot be read.
func installedPreloopKey(agent AgentConfig) string {
	doc, err := loadAgentConfigDocument(agent)
	if err != nil {
		return ""
	}
	if isClaudeCodeAgent(agent) {
		if doc, err = loadJSONDocument(claudeMCPPath(agent)); err != nil {
			return ""
		}
	}
	if token := manualMCPBearer(doc); token != "" {
		return token
	}
	// Desktop configs bridge through mcp-remote with the header in env.
	server, _ := asObjectMap(lookupMCPServerContainer(doc)["preloop"])
	token, _ := strings.CutPrefix(lookupString(server, "env", "AUTH_HEADER"), "Bearer ")
	return strings.TrimSpace(token)
}

// credentialHoldingKey returns the one active credential whose prefix matches
// token. It returns nil when none or more than one match, so an ambiguous
// prefix never selects a key another installation may hold.
func credentialHoldingKey(
	credentials []managedAgentCredentialSummary, token string,
) *managedAgentCredentialSummary {
	if token == "" {
		return nil
	}
	var match *managedAgentCredentialSummary
	for i, c := range credentials {
		if !strings.EqualFold(c.Status, "active") || c.KeyPrefix == "" ||
			!strings.HasPrefix(token, c.KeyPrefix) {
			continue
		}
		if match != nil {
			return nil
		}
		match = &credentials[i]
	}
	return match
}

// replacedManagedCredential finds the durable credential that this config's
// installed key belongs to, before a refresh writes a new key over it.
func replacedManagedCredential(
	client *api.Client, agent AgentConfig, agentID string,
) *managedAgentCredentialSummary {
	token := installedPreloopKey(agent)
	if token == "" {
		return nil
	}
	detail, err := getManagedAgentDetail(client, agentID)
	if err != nil {
		return nil
	}
	return credentialHoldingKey(detail.Credentials, token)
}

// revokeManagedCredential revokes one durable credential of a managed agent.
func revokeManagedCredential(client *api.Client, agentID, credentialID string) error {
	var response managedAgentCredentialSummary
	return client.Delete(
		api.RESTPrefix+"/agents/"+agentID+"/credentials/"+credentialID, &response,
	)
}
