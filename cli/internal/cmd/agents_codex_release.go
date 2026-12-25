package cmd

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

// codexCatalogLimit matches the size limit of the server's own lookup.
const codexCatalogLimit = 4 << 20

// codexInstalledVersion is a seam for tests. Codex records its version next
// to the model catalog it caches, so most sessions need no extra process.
var codexInstalledVersion = func() string {
	data, err := os.ReadFile(filepath.Join(resolveCodexHomePath(), "models_cache.json"))
	if err == nil {
		var cache struct {
			ClientVersion string `json:"client_version"`
		}
		if json.Unmarshal(data, &cache) == nil && parseHarnessVersion(cache.ClientVersion) != "" {
			return parseHarnessVersion(cache.ClientVersion)
		}
	}
	return probeHarnessVersion("codex")
}

// fetchCodexGatewayModels lists the models the gateway offers this Codex
// agent. The gateway reads the subscription's live catalog and leaves out
// every model its rules refuse, so a listed model is an admitted one. No
// request that generates tokens is needed.
func fetchCodexGatewayModels(ctx context.Context, base, token, version string) []string {
	req, err := http.NewRequestWithContext(
		ctx, http.MethodGet, base+"/models?client_version="+url.QueryEscape(version), nil,
	)
	if err != nil {
		return nil
	}
	req.Header.Set("Authorization", "Bearer "+token)
	client := http.Client{CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	res, err := client.Do(req)
	if err != nil {
		return nil
	}
	defer res.Body.Close() //nolint:errcheck
	var catalog struct {
		Models []struct {
			ID         string `json:"id"`
			Slug       string `json:"slug"`
			Visibility string `json:"visibility"`
		} `json:"models"`
	}
	if res.StatusCode != http.StatusOK ||
		json.NewDecoder(io.LimitReader(res.Body, codexCatalogLimit)).Decode(&catalog) != nil {
		return nil
	}
	models := make([]string, 0, len(catalog.Models))
	for _, model := range catalog.Models {
		// Codex hides models its picker must not offer.
		if name := firstNonEmpty(model.Slug, model.ID); name != "" && model.Visibility != "hide" {
			models = append(models, name)
		}
	}
	return models
}

// newerCodexModel returns the newest offered release of the family current
// names, in the spelling current uses, or "".
func newerCodexModel(current string, offered []string) string {
	newest, best := parseModelReleaseEntry(current), ""
	if newest == nil || newest.Group != "openai" {
		return ""
	}
	for _, model := range offered {
		if release := parseModelReleaseEntry(model); release.supersedes(newest) {
			newest, best = release, model
		}
	}
	if prefix, _, found := strings.Cut(current, "/"); found && best != "" && !strings.Contains(best, "/") {
		best = prefix + "/" + best
	}
	return best
}

// replaceTOMLRootModel changes the root model key and nothing else, so
// comments and layout survive. It reports false when the line is not in the
// plain form Preloop writes.
func replaceTOMLRootModel(data []byte, old, next string) ([]byte, bool) {
	offset := 0
	for _, line := range bytes.SplitAfter(data, []byte("\n")) {
		text := strings.TrimSpace(string(line))
		if strings.HasPrefix(text, "[") {
			return nil, false
		}
		key, value, found := strings.Cut(text, "=")
		if found && strings.TrimSpace(key) == "model" {
			value = strings.TrimSpace(value)
			for _, quoted := range []string{strconv.Quote(old), "'" + old + "'"} {
				rest, ok := strings.CutPrefix(value, quoted)
				if !ok {
					continue
				}
				if rest = strings.TrimSpace(rest); rest != "" && !strings.HasPrefix(rest, "#") {
					return nil, false
				}
				at := offset + bytes.Index(line, []byte(quoted))
				updated := append([]byte{}, data[:at]...)
				updated = append(updated, strconv.Quote(next)...)
				return append(updated, data[at+len(quoted):]...), true
			}
			return nil, false
		}
		offset += len(line)
	}
	return nil, false
}

// syncCodexReleaseModel moves the model Preloop wrote into the Codex config
// to a newer release of the same family. It follows the Claude pin rules: a
// value the user changed stays, and a failed lookup changes nothing. Codex
// may already have read its config, so the move can apply to the next session.
func syncCodexReleaseModel(ctx context.Context, agent AgentConfig, state *localEnrollmentState) {
	deadline, ok := ctx.Deadline()
	if !ok || time.Until(deadline) <= 300*time.Millisecond ||
		state.ModelRoutingDisabled || state.RestoredAt != nil || state.OffboardArchived {
		return
	}
	managed, err := deepCopyMap(state.ManagedConfig)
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
	old := lookupString(doc, "model")
	if old == "" || old != lookupString(managed, "model") || newestReleaseUnknown(old) ||
		lookupString(doc, "model_provider") != "preloop" {
		return
	}
	base := strings.TrimRight(lookupString(doc, "model_providers", "preloop", "base_url"), "/")
	provider, _ := asObjectMap(lookupValue(doc, "model_providers", "preloop"))
	token := resolveConfigSecret(provider["experimental_bearer_token"])
	if token == "" || !strings.HasSuffix(base, openClawGatewayPath) ||
		strings.TrimSuffix(base, openClawGatewayPath)+"/mcp/v1" != strings.TrimRight(state.ManagedServerURL, "/") {
		return
	}
	version := codexInstalledVersion()
	if version == "" || ctx.Err() != nil {
		return
	}
	// Reserve time for the config write and the enrollment snapshot.
	lookup, cancel := context.WithDeadline(ctx, deadline.Add(-300*time.Millisecond))
	defer cancel()
	next := newerCodexModel(old, fetchCodexGatewayModels(lookup, base, token, version))
	if next == "" || ctx.Err() != nil {
		return
	}
	before := snapshot[agent.ConfigPath]
	updated, ok := replaceTOMLRootModel(before.Data, old, next)
	if !ok {
		return
	}
	// Codex writes this file too. Skip this session if it changed meanwhile.
	if changes, err := snapshot.writes(); err != nil || len(changes) != 0 {
		return
	}
	target, err := filepath.EvalSymlinks(agent.ConfigPath)
	if err != nil || writeFileAtomically(target, updated, 0o600, ".config-*.toml") != nil {
		return
	}
	managed["model"] = next
	if err := updateLocalEnrollmentManagedSnapshot(agent, managed, state.PinModelFamilies, snapshot); err != nil {
		_ = snapshot.rollback()
	}
}

// newestReleaseUnknown reports whether a Codex model has no comparable
// release, so no lookup can find a newer one.
func newestReleaseUnknown(model string) bool {
	release := parseModelReleaseEntry(model)
	return release == nil || release.Group != "openai"
}
