package cmd

import (
	"slices"
	"strings"
)

// managedAgentModelAccess is the server's verdict on one model an agent
// could reach: listed, pinned, newer_release, configured or blocked.
type managedAgentModelAccess struct {
	AIModelID string `json:"ai_model_id"`
	Alias     string `json:"alias"`
	State     string `json:"state"`
}

const modelAccessBlocked = "blocked"

// agentModelPolicy is what the CLI knows about an agent's model rules.
type agentModelPolicy struct {
	Allowed []string
	Denied  []string
	// Follow is nil when the server predates the switch.
	Follow *bool
	Access []managedAgentModelAccess
	// Known is false when the rules could not be read.
	Known bool
}

func modelPolicyFromGovernance(governance *managedAgentGovernanceResponse) agentModelPolicy {
	return agentModelPolicy{
		Allowed: governanceAllowedModels(governance.Config),
		Denied:  governanceModelEntries(governance.Config, "denied_models"),
		Follow:  governance.FollowNewReleases,
		Access:  governance.ModelAccess,
		Known:   true,
	}
}

// movesSelections reports whether a refresh may move an unedited selection
// to a newer release.
func (p agentModelPolicy) movesSelections() bool {
	return p.Known && (p.Follow == nil || *p.Follow)
}

// blocks reports whether an administrator blocked this release by name.
func (p agentModelPolicy) blocks(alias string, model *aiModelResponse) bool {
	if row := p.serverAccess(alias, model); row != nil {
		return row.State == modelAccessBlocked
	}
	release := selectedModelRelease(alias, model)
	return slices.ContainsFunc(p.Denied, func(entry string) bool {
		if allowlistEntryNames(entry, alias, model) {
			return true
		}
		denied := parseModelReleaseEntry(entry)
		return denied.sameFamily(release) && slices.Equal(denied.Version, release.Version) &&
			(release.Prerelease || !denied.Prerelease)
	})
}

// covers reports whether the agent may use the model. The server's answer
// wins. Without one, for an older server or a model it does not know yet,
// the same rules run here: backend/preloop/services/model_allowlist.py.
func (p agentModelPolicy) covers(alias string, model *aiModelResponse) bool {
	if row := p.serverAccess(alias, model); row != nil {
		return row.State != modelAccessBlocked
	}
	if p.blocks(alias, model) {
		return false
	}
	if len(p.Allowed) == 0 {
		return true
	}
	release := selectedModelRelease(alias, model)
	var floor *modelRelease
	for _, entry := range p.Allowed {
		if allowlistEntryNames(entry, alias, model) {
			return true
		}
		// Another build of a listed release is that release.
		if listed := parseModelReleaseEntry(entry); listed.sameFamily(release) && !listed.Prerelease && !release.Prerelease &&
			slices.Compare(listed.Version, release.Version) <= 0 &&
			(floor == nil || slices.Compare(listed.Version, floor.Version) > 0) {
			floor = listed
		}
	}
	if floor == nil || (p.Follow != nil && !*p.Follow) ||
		// A server without the switch follows Claude releases only.
		(p.Known && p.Follow == nil && release.Group != "anthropic") {
		return false
	}
	return !slices.ContainsFunc(p.Denied, func(entry string) bool {
		denied := parseModelReleaseEntry(entry)
		return denied.sameFamily(release) && !denied.Prerelease &&
			slices.Compare(denied.Version, floor.Version) >= 0 &&
			slices.Compare(denied.Version, release.Version) <= 0
	})
}

func (p agentModelPolicy) serverAccess(alias string, model *aiModelResponse) *managedAgentModelAccess {
	alias = normalizeGatewayModelAlias(alias)
	for i, row := range p.Access {
		if model != nil && strings.TrimSpace(model.ID) != "" {
			if strings.EqualFold(row.AIModelID, model.ID) {
				return &p.Access[i]
			}
			continue
		}
		if alias != "" && normalizeGatewayModelAlias(row.Alias) == alias {
			return &p.Access[i]
		}
	}
	return nil
}

// selectedModelRelease parses the model behind a selection. A catalog row
// decides its own provider; its alias cannot claim another one.
func selectedModelRelease(alias string, model *aiModelResponse) *modelRelease {
	if model != nil {
		return parseModelRelease(model.ProviderName, model.ModelIdentifier)
	}
	return parseModelReleaseEntry(normalizeGatewayModelAlias(alias))
}

// permittedModels drops the catalog rows the agent's rules refuse. It
// returns nil when they refuse every row.
func (p agentModelPolicy) permittedModels(models []aiModelResponse) []aiModelResponse {
	var kept []aiModelResponse
	for i := range models {
		if p.covers(gatewayAliasForAIModel(models[i]), &models[i]) {
			kept = append(kept, models[i])
		}
	}
	return kept
}
