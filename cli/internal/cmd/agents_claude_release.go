package cmd

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"slices"
	"strings"
	"sync"
	"time"
)

// Check the exact route with the managed credential. Counting a synthetic
// message runs registration and policy without requesting a generation.
func gatewayAdmitsClaudeRelease(ctx context.Context, base, token, model string) bool {
	payload := buildAnthropicMessagesLiveValidationPayload(model, "ping")
	delete(payload, "max_tokens")
	body, err := json.Marshal(payload)
	if err != nil {
		return false
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, base+"/v1/messages/count_tokens", bytes.NewReader(body))
	if err != nil {
		return false
	}
	req.Header.Set("x-api-key", token)
	req.Header.Set("anthropic-version", anthropicAPIVersion)
	req.Header.Set("content-type", "application/json")
	client := http.Client{CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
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

// claudePinnedRelease parses a concrete native Claude pin. Selectors and
// previews are not pins that move.
func claudePinnedRelease(pin string) *modelRelease {
	release := parseModelReleaseEntry(pin)
	if release == nil || release.Group != "anthropic" || release.Prerelease {
		return nil
	}
	return release
}

// newestClaudeReleaseInLiveList returns the newest live release of the
// pinned family that supersedes the pin, or "".
func newestClaudeReleaseInLiveList(pinned *modelRelease, live claudeLiveModelList) string {
	if !live.Obtained {
		return ""
	}
	newest, best := pinned, ""
	for _, id := range live.IDs {
		id = strings.TrimPrefix(strings.TrimSpace(id), "anthropic/")
		candidate := parseModelRelease("anthropic", id)
		if candidate.supersedes(newest) ||
			(best != "" && candidate.sameFamily(newest) && candidate.Plain && !newest.Plain &&
				slices.Equal(candidate.Version, newest.Version)) {
			newest, best = candidate, "anthropic/"+id
		}
	}
	return best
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
		release := claudePinnedRelease(old)
		if release == nil || old != lookupString(original, key) {
			return
		}
		next := newestClaudeReleaseInLiveList(release, live)
		if next == "" {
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

// A setup-token reminder is advisory while the token is usable. Preserve
// the notice for the user and defer pin discovery on credential errors.
func claudePinSyncAllowed(state *localEnrollmentState, notice string, now time.Time) bool {
	if state.ClaudeOAuthCredentialSource == claudeOAuthSourceSetupToken {
		if expires := state.ClaudeOAuthSyncedServerExpiresMS; expires > 0 && expires <= now.UnixMilli() {
			return false
		}
	}
	return notice == "" || notice == claudeSetupTokenExpiryNotice(state, now)
}

// syncClaudeReleasePins runs inside the existing SessionStart time budget.
// A native selector needs no lookup. The gateway registers the release on
// first use, including requests made before this hook has run.
func syncClaudeReleasePins(ctx context.Context, agent AgentConfig, state *localEnrollmentState) {
	// All network work shares the time left after credential sync. Reserve
	// time for the atomic settings write and enrollment snapshot.
	deadline, ok := ctx.Deadline()
	if !ok || time.Until(deadline) <= 300*time.Millisecond {
		return
	}
	probes, cancel := context.WithDeadline(ctx, deadline.Add(-300*time.Millisecond))
	defer cancel()
	reconcileClaudeReleasePins(ctx, probes, agent, state)
}

// reconcileClaudeReleasePins stops network work when probes expires and can
// still persist confirmed pins while the enclosing context is active.
func reconcileClaudeReleasePins(ctx, probes context.Context, agent AgentConfig, state *localEnrollmentState) {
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
	pinned := claudePinnedRelease(lookupString(managed, "model")) != nil ||
		claudePinnedRelease(lookupString(env, "ANTHROPIC_MODEL")) != nil ||
		claudePinnedRelease(lookupString(env, "ANTHROPIC_CUSTOM_MODEL_OPTION")) != nil
	for _, family := range claudeModelFamilies {
		pinned = pinned || claudePinnedRelease(lookupString(env, family.envKey)) != nil
	}
	if !pinned {
		return
	}
	access := claudeLiveAccessToken()
	if access == "" || probes.Err() != nil {
		return
	}
	ids, err := fetchAnthropicModelIDsWithContext(probes, access)
	if err != nil || probes.Err() != nil {
		return
	}
	live := claudeLiveModelList{Attempted: true, Obtained: true, IDs: ids}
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
	// Collect only newer managed targets without changing either document.
	// Probe each distinct spelling once, then apply successful results in one write.
	targets := map[string]bool{}
	advanceClaudePins(doc, managed, live, func(model string) bool {
		targets[model] = true
		return false
	})
	var group sync.WaitGroup
	var mu sync.Mutex
	admitted := map[string]bool{}
	for model := range targets {
		if probes.Err() != nil {
			break
		}
		group.Go(func() {
			if gatewayAdmitsClaudeRelease(probes, base, token, model) {
				mu.Lock()
				admitted[model] = true
				mu.Unlock()
			}
		})
	}
	group.Wait()
	if ctx.Err() != nil || !advanceClaudePins(doc, managed, live, func(model string) bool { return admitted[model] }) {
		return
	}
	if changes, err := snapshot.writes(); err != nil || len(changes) != 0 {
		return
	}
	if ctx.Err() != nil || writeAgentConfigDocument(agent, doc) != nil {
		return
	}
	if err := updateLocalEnrollmentManagedSnapshot(agent, managed, state.PinModelFamilies, snapshot); err != nil {
		_ = snapshot.rollback()
	}
}
