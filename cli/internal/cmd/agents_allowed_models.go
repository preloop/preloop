package cmd

import (
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
)

// managedAgentGovernanceResponse mirrors GET/PUT /api/v1/agents/{id}/governance.
// Config is kept as a raw map so a PUT round-trips every field the backend
// knows about (model_budgets, tool_rules, approval settings) without the CLI
// having to track the schema.
type managedAgentGovernanceResponse struct {
	SubjectType string                 `json:"subject_type"`
	SubjectID   string                 `json:"subject_id"`
	Config      map[string]interface{} `json:"config"`
	// Revision names this stored config. Older servers send none.
	Revision string `json:"revision"`
	// Absent on servers that predate the follow switch.
	FollowNewReleases *bool                     `json:"follow_new_releases_effective,omitempty"`
	ModelAccess       []managedAgentModelAccess `json:"model_access,omitempty"`
}

func managedAgentGovernancePath(agentID string) string {
	return api.RESTPrefix + "/agents/" + strings.TrimSpace(agentID) + "/governance"
}

func fetchManagedAgentGovernance(
	client *api.Client,
	agentID string,
) (*managedAgentGovernanceResponse, error) {
	var response managedAgentGovernanceResponse
	if err := client.Get(managedAgentGovernancePath(agentID), &response); err != nil {
		return nil, err
	}
	if response.Config == nil {
		response.Config = map[string]interface{}{}
	}
	return &response, nil
}

// governanceAllowedModels returns the trimmed, non-empty allowed_models entries.
// Matching contract: backend/preloop/services/model_allowlist.py
// Non-string JSON values are dropped, not stringified.
func governanceAllowedModels(config map[string]interface{}) []string {
	return governanceModelEntries(config, "allowed_models")
}

func governanceModelEntries(config map[string]interface{}, field string) []string {
	raw, ok := config[field].([]interface{})
	if !ok {
		return nil
	}
	entries := make([]string, 0, len(raw))
	for _, item := range raw {
		text, _ := item.(string)
		text = strings.TrimSpace(text)
		if text != "" {
			entries = append(entries, text)
		}
	}
	return entries
}

// allowedModelsCoverSelection reports whether an allowlist alone admits the
// chosen model, by name or as a newer release of a listed one.
func allowedModelsCoverSelection(
	allowed []string,
	alias string,
	model *aiModelResponse,
) bool {
	return agentModelPolicy{Allowed: allowed}.covers(alias, model)
}

// allowlistEntryNames reports whether one entry names the chosen model.
// Aliases (and their bare tails) compare exactly; model names and ids
// compare case-insensitively.
func allowlistEntryNames(entry, alias string, model *aiModelResponse) bool {
	entry, alias = strings.TrimSpace(entry), strings.TrimSpace(alias)
	if entry == "" {
		return false
	}
	if _, tail, _ := strings.Cut(alias, "/"); entry == alias || entry == strings.TrimSpace(tail) {
		return true
	}
	if model == nil {
		return false
	}
	for _, name := range previousGatewayAliases(*model) {
		if _, tail, _ := strings.Cut(name, "/"); entry == name || entry == strings.TrimSpace(tail) {
			return true
		}
	}
	return strings.EqualFold(entry, strings.TrimSpace(model.Name)) ||
		strings.EqualFold(entry, strings.TrimSpace(model.ID)) ||
		entry == strings.TrimSpace(gatewayAliasForAIModel(*model))
}

func formatAllowedModelsList(allowed []string) string {
	const maxListed = 5
	if len(allowed) <= maxListed {
		return strings.Join(allowed, ", ")
	}
	return strings.Join(allowed[:maxListed], ", ") + ", ..."
}

// allowedModelMode is what to do when the routed model is outside the
// agent's allowed models.
type allowedModelMode int

const (
	// allowedModelNote prints the mismatch and changes nothing.
	allowedModelNote allowedModelMode = iota
	// allowedModelAsk asks whether to add the model.
	allowedModelAsk
	// allowedModelAdd adds it: the review already showed that it would.
	allowedModelAdd
)

// selectedModelOutsideAllowedModels reports whether alias is outside the
// allowed models of an existing managed agent. It only reads.
func selectedModelOutsideAllowedModels(client *api.Client, managedAgentID, alias string, model *aiModelResponse) bool {
	alias = strings.TrimSpace(alias)
	if client == nil || strings.TrimSpace(managedAgentID) == "" || alias == "" {
		return false
	}
	governance, err := fetchManagedAgentGovernance(client, managedAgentID)
	if err != nil {
		return false
	}
	policy := modelPolicyFromGovernance(governance)
	// Listing a blocked model would not admit it, so do not offer to.
	return !policy.blocks(alias, model) && !policy.covers(alias, model)
}

// ensureSelectedModelAllowed warns when the chosen gateway alias is outside the
// managed agent's allowed_models policy, which would make the live check (and
// every later request) fail with a 403. Interactive runs may append the alias;
// non-interactive runs only print the note. Governance read failures are soft:
// onboarding must not stall on an optional policy check.
func ensureSelectedModelAllowed(
	client *api.Client,
	managedAgentID string,
	alias string,
	model *aiModelResponse,
	input io.Reader,
	output io.Writer,
	interactive bool,
) error {
	mode := allowedModelNote
	if interactive {
		mode = allowedModelAsk
	}
	return ensureSelectedModelAllowedMode(client, managedAgentID, alias, model, input, output, mode)
}

// ensureSelectedModelAllowedMode is ensureSelectedModelAllowed with the
// third choice a reviewed plan needs: add the model without asking.
func ensureSelectedModelAllowedMode(
	client *api.Client,
	managedAgentID string,
	alias string,
	model *aiModelResponse,
	input io.Reader,
	output io.Writer,
	mode allowedModelMode,
) error {
	if output == nil {
		output = io.Discard
	}
	alias = strings.TrimSpace(alias)
	if client == nil || strings.TrimSpace(managedAgentID) == "" || alias == "" {
		return nil
	}
	governance, err := fetchManagedAgentGovernance(client, managedAgentID)
	if err != nil {
		fmt.Fprintf(
			output,
			"Note: could not read this agent's governance (%s); skipping the allowed-models check.\n",
			firstErrorLine(err),
		) //nolint:errcheck
		return nil
	}
	policy := modelPolicyFromGovernance(governance)
	if policy.blocks(alias, model) {
		fmt.Fprintf(
			output,
			"Note: %s is blocked for this agent. Gateway requests for it will be denied until an administrator unblocks it.\n",
			alias,
		) //nolint:errcheck
		return nil
	}
	allowed := policy.Allowed
	if len(allowed) == 0 || policy.covers(alias, model) {
		return nil
	}
	fmt.Fprintf(
		output,
		"Note: %s is not in this agent's allowed models (%s).\n",
		alias,
		formatAllowedModelsList(allowed),
	) //nolint:errcheck
	if mode == allowedModelNote {
		fmt.Fprintln(
			output,
			"  Gateway requests for this model will be denied until the allowed models are updated in the Preloop console.",
		) //nolint:errcheck
		return nil
	}
	if mode == allowedModelAsk {
		confirmed, err := confirmActionDefaultYes(
			input,
			output,
			fmt.Sprintf("Add %s to the allowed models? (Y/n): ", alias),
		)
		if err != nil {
			return fmt.Errorf("failed to read allowed-models confirmation: %w", err)
		}
		if !confirmed {
			fmt.Fprintln(
				output,
				"  Left the allowed models unchanged; gateway requests for this model will be denied.",
			) //nolint:errcheck
			return nil
		}
	}
	policy, err = addAllowedModel(client, managedAgentID, alias, model, governance)
	if err != nil {
		return fmt.Errorf("failed to update the agent's allowed models: %w", err)
	}
	if policy.blocks(alias, model) {
		fmt.Fprintf(
			output,
			"Note: %s was blocked for this agent in the meantime. Nothing was changed; gateway requests for it will be denied.\n",
			alias,
		) //nolint:errcheck
		return nil
	}
	fmt.Fprintf(output, "Added %s to the allowed models.\n", alias) //nolint:errcheck
	return nil
}

// addAllowedModel appends alias to the stored allow-list. Somebody may change
// the agent while the question is on screen: the save is then refused, and the
// alias is added to what is stored now instead of writing the older list back.
// Rules that block or cover the model by then are left alone. It returns the
// rules it last read.
func addAllowedModel(
	client *api.Client,
	managedAgentID string,
	alias string,
	model *aiModelResponse,
	governance *managedAgentGovernanceResponse,
) (agentModelPolicy, error) {
	for attempt := 0; ; attempt++ {
		policy := modelPolicyFromGovernance(governance)
		if len(policy.Allowed) == 0 || policy.blocks(alias, model) || policy.covers(alias, model) {
			// An empty list allows every model. Adding one would narrow it.
			return policy, nil
		}
		governance.Config["allowed_models"] = append(policy.Allowed, alias)
		path := managedAgentGovernancePath(managedAgentID)
		if governance.Revision != "" {
			path += "?expected_revision=" + url.QueryEscape(governance.Revision)
		}
		var saved managedAgentGovernanceResponse
		err := client.Put(path, governance.Config, &saved)
		var apiErr *api.APIError
		if err == nil || attempt >= 2 ||
			!errors.As(err, &apiErr) || apiErr.StatusCode != http.StatusConflict {
			return policy, err
		}
		if governance, err = fetchManagedAgentGovernance(client, managedAgentID); err != nil {
			return policy, err
		}
	}
}

// liveCheckDeniedByAllowedModels reports whether a live validation failure
// was the gateway's allowed-models denial (the 403 detail names the policy).
// Budget denials are 429 since #1447 and never match.
func liveCheckDeniedByAllowedModels(outcome *managedLiveValidationOutcome, err error) bool {
	texts := make([]string, 0, 2)
	if err != nil {
		texts = append(texts, err.Error())
	}
	if outcome != nil {
		if message, _ := outcome.ValidationResult["live_validation_error"].(string); message != "" {
			texts = append(texts, message)
		}
	}
	for _, text := range texts {
		if strings.Contains(strings.ToLower(text), "allowed models") {
			return true
		}
	}
	return false
}

// allowedModelsLiveCheckHint is the one-line remediation printed under a live
// check that the allowed-models policy denied. Empty for every other failure.
func allowedModelsLiveCheckHint(
	agent AgentConfig,
	outcome *managedLiveValidationOutcome,
	err error,
) string {
	if !liveCheckDeniedByAllowedModels(outcome, err) {
		return ""
	}
	name := strings.TrimSpace(agent.Name)
	if name == "" {
		name = "<agent>"
	}
	return fmt.Sprintf(
		"  Fix: preloop agents onboard %s and accept the allow-list prompt, or edit governance in the console.",
		name,
	)
}
