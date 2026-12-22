package cmd

import (
	"bytes"
	"encoding/json"
	"net/http"
	"strings"
	"time"
)

// Check the exact route with the managed credential. Counting a synthetic
// message runs registration and policy without requesting a generation.
func gatewayAdmitsClaudeRelease(base, token, model string) bool {
	payload := buildAnthropicMessagesLiveValidationPayload(model, "ping")
	delete(payload, "max_tokens")
	body, err := json.Marshal(payload)
	if err != nil {
		return false
	}
	req, err := http.NewRequest(http.MethodPost, base+"/v1/messages/count_tokens", bytes.NewReader(body))
	if err != nil {
		return false
	}
	req.Header.Set("x-api-key", token)
	req.Header.Set("anthropic-version", anthropicAPIVersion)
	req.Header.Set("content-type", "application/json")
	client := http.Client{Timeout: 2 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	res, err := client.Do(req)
	if err != nil {
		return false
	}
	defer res.Body.Close() //nolint:errcheck
	var count struct {
		InputTokens *int `json:"input_tokens"`
	}
	return res.StatusCode == http.StatusOK && json.NewDecoder(res.Body).Decode(&count) == nil && count.InputTokens != nil
}

// advanceClaudePins only touches concrete releases still owned by enrollment.
// Selectors already follow Claude Code. Never replace a local override or
// turn a failed discovery into a downgrade.
func advanceClaudePins(doc, managed map[string]interface{}, live claudeLiveModelList, admitted func(string) bool) bool {
	env, _ := asObjectMap(doc["env"])
	saved, _ := asObjectMap(managed["env"])
	changed := false
	advance := func(current, original map[string]interface{}, key string) {
		old := lookupString(current, key)
		match := claudeRelease.FindStringSubmatch(old)
		if match == nil || old != lookupString(original, key) {
			return
		}
		family, ok := claudeFamilyForSelector(match[1])
		if !ok {
			return
		}
		next := newestFamilyAliasInLiveList(family, live)
		if !newerClaudeRelease(old, next) {
			return
		}
		if !strings.HasPrefix(old, "anthropic/") {
			next = strings.TrimPrefix(next, "anthropic/")
		}
		if strings.HasSuffix(old, "[1m]") {
			next += "[1m]"
		}
		if !admitted(next) {
			return
		}
		current[key] = next
		original[key] = next
		if label := lookupString(current, key+"_NAME"); label != "" && label == lookupString(original, key+"_NAME") {
			current[key+"_NAME"] = strings.ReplaceAll(label, old, next)
			original[key+"_NAME"] = current[key+"_NAME"]
		}
		changed = true
	}
	advance(doc, managed, "model")
	advance(env, saved, "ANTHROPIC_MODEL")
	advance(env, saved, "ANTHROPIC_CUSTOM_MODEL_OPTION")
	for _, family := range claudeModelFamilies {
		advance(env, saved, family.envKey)
	}
	return changed
}

// syncClaudeReleasePins runs inside the existing SessionStart time budget.
// A native selector needs no lookup. The gateway registers the release on
// first use, including requests made before this hook has run.
func syncClaudeReleasePins(agent AgentConfig, state *localEnrollmentState) {
	if state.ModelRoutingDisabled || state.RestoredAt != nil || state.OffboardArchived {
		return
	}
	// Keep the enrollment snapshot limited to the pins we actually changed.
	// Copying the whole settings document would claim unrelated user edits.
	managed, err := deepCopyMap(state.ManagedConfig)
	if err != nil {
		return
	}
	env, _ := asObjectMap(managed["env"])
	base := strings.TrimRight(lookupString(env, "ANTHROPIC_BASE_URL"), "/")
	if !strings.HasSuffix(base, "/anthropic") {
		return
	}
	pinned := claudeRelease.MatchString(lookupString(managed, "model")) ||
		claudeRelease.MatchString(lookupString(env, "ANTHROPIC_MODEL")) ||
		claudeRelease.MatchString(lookupString(env, "ANTHROPIC_CUSTOM_MODEL_OPTION"))
	for _, family := range claudeModelFamilies {
		pinned = pinned || claudeRelease.MatchString(lookupString(env, family.envKey))
	}
	if !pinned {
		return
	}
	live := fetchClaudeLiveModelList()
	if !live.Obtained {
		return
	}
	if strings.TrimSuffix(base, "/anthropic")+"/mcp/v1" != strings.TrimRight(state.ManagedServerURL, "/") {
		return
	}
	snapshot, err := captureConfig([]string{agent.ConfigPath})
	if err != nil {
		return
	}
	doc, err := loadAgentConfigDocument(agent)
	if err != nil {
		return
	}
	current, _ := asObjectMap(doc["env"])
	token := firstNonEmpty(resolveConfigSecret(current["ANTHROPIC_API_KEY"]), resolveConfigSecret(current["ANTHROPIC_AUTH_TOKEN"]))
	if token == "" || strings.TrimRight(lookupString(current, "ANTHROPIC_BASE_URL"), "/") != base {
		return
	}
	checked := map[string]bool{}
	admitted := func(model string) bool {
		if _, ok := checked[model]; !ok {
			checked[model] = gatewayAdmitsClaudeRelease(base, token, model)
		}
		return checked[model]
	}
	if !advanceClaudePins(doc, managed, live, admitted) {
		return
	}
	if changes, err := snapshot.writes(); err != nil || len(changes) != 0 {
		return
	}
	if writeAgentConfigDocument(agent, doc) != nil {
		return
	}
	if err := updateLocalEnrollmentManagedSnapshot(agent, managed, state.PinModelFamilies, snapshot); err != nil {
		_ = snapshot.rollback()
	}
}
