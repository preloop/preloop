package cmd

import "strings"

// advanceClaudePins only touches concrete releases still owned by enrollment.
// Selectors already follow Claude Code. Never replace a local override or
// turn a failed discovery into a downgrade.
func advanceClaudePins(doc, managed map[string]interface{}, live claudeLiveModelList, allowed []string) bool {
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
		if !newerClaudeRelease(old, next) || (len(allowed) > 0 && !allowedModelsCoverSelection(allowed, next, nil)) {
			return
		}
		if !strings.HasPrefix(old, "anthropic/") {
			next = strings.TrimPrefix(next, "anthropic/")
		}
		if strings.HasSuffix(old, "[1m]") {
			next += "[1m]"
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
	client, err := newClaudeOAuthSyncClient()
	if err != nil || strings.TrimRight(client.BaseURL(), "/")+"/anthropic" != base {
		return
	}
	agentRecord, err := getManagedAgentForDiscovered(client, agent)
	if err != nil || agentRecord == nil {
		return
	}
	governance, err := fetchManagedAgentGovernance(client, agentRecord.ID)
	if err != nil {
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
	if strings.TrimRight(lookupString(current, "ANTHROPIC_BASE_URL"), "/") != base ||
		!advanceClaudePins(doc, managed, live, governanceAllowedModels(governance.Config)) {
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
