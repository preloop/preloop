package cmd

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"gopkg.in/yaml.v3"
)

// hermesAgentName is the canonical product name used in agentSpecs and CLI output.
const hermesAgentName = "Hermes"

// hermesSourceType is the stable runtime/API kind string emitted by the CLI and
// recognised by the backend allowlist (RUNTIME_SESSION_SOURCE_TYPES).
const hermesSourceType = "hermes"

// hermesConfigRelativePaths lists the YAML config files Hermes Agent reads at
// startup. Hermes documents `~/.hermes/config.yaml` as the canonical path; the
// `.yml` variant is included to cover users who follow common YAML conventions.
var hermesConfigRelativePaths = []string{
	".hermes/config.yaml",
	".hermes/config.yml",
}

// hermesDetectionPaths lets us recognise an installed-but-unconfigured Hermes
// agent so `preloop agents discover` can still synthesize an enrollment plan.
var hermesDetectionPaths = []string{
	".hermes",
	".hermes/hermes-agent",
	".hermes/sessions",
	".local/bin/hermes",
}

// hermesBootstrapConfigPath is where Preloop will create a managed Hermes
// config when none exists locally yet.
const hermesBootstrapConfigPath = ".hermes/config.yaml"

// isHermesAgent reports whether the given agent is the Hermes managed agent.
// It accepts the human-readable display name ("Hermes") and the source type.
func isHermesAgent(agent AgentConfig) bool {
	name := strings.ToLower(strings.TrimSpace(agent.Name))
	return name == strings.ToLower(hermesAgentName) || name == hermesSourceType
}

// parseHermesConfig loads a Hermes Agent YAML config and extracts its declared
// MCP servers. Hermes uses an `mcp_servers:` mapping with stdio entries
// (`command`/`args`/`env`) and HTTP entries (`url`/`headers`).
func parseHermesConfig(path string) (map[string]MCPDef, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	doc, err := decodeHermesYAMLDocument(data)
	if err != nil {
		return nil, err
	}
	return parseServerMapFromDocument(doc), nil
}

// loadHermesAgentConfigDocument reads the Hermes YAML config, returning an
// empty map when the config file does not yet exist so we can synthesize one
// during onboarding.
func loadHermesAgentConfigDocument(path string) (map[string]interface{}, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		if os.IsNotExist(err) {
			return map[string]interface{}{}, nil
		}
		return nil, err
	}
	if len(strings.TrimSpace(string(data))) == 0 {
		return map[string]interface{}{}, nil
	}
	return decodeHermesYAMLDocument(data)
}

// writeHermesAgentConfigDocument serializes a Hermes managed config back to
// disk as YAML, preserving the directory permissions used by the rest of the
// agent enrollment pipeline.
func writeHermesAgentConfigDocument(path string, doc map[string]interface{}) error {
	if err := os.MkdirAll(filepath.Dir(path), 0755); err != nil {
		return fmt.Errorf("failed to create config directory: %w", err)
	}
	normalised := normaliseForYAMLEncoding(doc)
	data, err := yaml.Marshal(normalised)
	if err != nil {
		return fmt.Errorf("failed to encode managed Hermes config: %w", err)
	}
	if len(data) == 0 || data[len(data)-1] != '\n' {
		data = append(data, '\n')
	}
	// 0600: the Hermes config embeds the runtime bearer token in the managed
	// preloop.control block, so keep it non-world-readable. Chmod enforces the
	// mode even if the file already existed.
	if err := os.WriteFile(path, data, 0600); err != nil {
		return fmt.Errorf("failed to write managed Hermes config: %w", err)
	}
	if err := os.Chmod(path, 0600); err != nil {
		return fmt.Errorf("failed to secure managed Hermes config permissions: %w", err)
	}
	return nil
}

// decodeHermesYAMLDocument parses YAML bytes into a generic JSON-compatible
// map[string]interface{} document. The yaml.v3 decoder yields
// map[interface{}]interface{} for nested objects by default, which breaks the
// rest of the agent pipeline (which assumes JSON-style maps); this helper
// normalises the shape.
func decodeHermesYAMLDocument(data []byte) (map[string]interface{}, error) {
	var raw interface{}
	if err := yaml.Unmarshal(data, &raw); err != nil {
		return nil, fmt.Errorf("failed to parse Hermes YAML config: %w", err)
	}
	if raw == nil {
		return map[string]interface{}{}, nil
	}
	normalised, ok := normaliseFromYAMLDecoding(raw).(map[string]interface{})
	if !ok {
		return nil, fmt.Errorf("Hermes config root must be a YAML mapping, got %T", raw)
	}
	return normalised, nil
}

// normaliseFromYAMLDecoding converts the loosely typed values returned by
// yaml.Unmarshal (e.g. map[interface{}]interface{}) into JSON-friendly
// map[string]interface{} / []interface{} that the rest of the agent pipeline
// understands. Non-string keys are coerced via fmt.Sprint.
func normaliseFromYAMLDecoding(value interface{}) interface{} {
	switch typed := value.(type) {
	case map[interface{}]interface{}:
		result := make(map[string]interface{}, len(typed))
		for key, child := range typed {
			result[fmt.Sprint(key)] = normaliseFromYAMLDecoding(child)
		}
		return result
	case map[string]interface{}:
		result := make(map[string]interface{}, len(typed))
		for key, child := range typed {
			result[key] = normaliseFromYAMLDecoding(child)
		}
		return result
	case []interface{}:
		result := make([]interface{}, len(typed))
		for index, child := range typed {
			result[index] = normaliseFromYAMLDecoding(child)
		}
		return result
	default:
		return typed
	}
}

// normaliseForYAMLEncoding makes sure values produced by JSON-style cloning
// (which can introduce json.Number or other interface mixes) round-trip cleanly
// through the YAML encoder. We re-marshal/unmarshal through encoding/json so
// the resulting structure is uniformly typed.
func normaliseForYAMLEncoding(doc map[string]interface{}) map[string]interface{} {
	bytes, err := json.Marshal(doc)
	if err != nil {
		return doc
	}
	var out map[string]interface{}
	if err := json.Unmarshal(bytes, &out); err != nil {
		return doc
	}
	return out
}

// hermesManagedMCPAdapter is the Hermes-specific override over the generic
// adapter. It guarantees the `mcp_servers` container shape that Hermes expects
// and emits a managed entry that uses Hermes' HTTP MCP server schema.
type hermesManagedMCPAdapter struct {
	agent AgentConfig
}

func (a hermesManagedMCPAdapter) Key() string {
	return hermesSourceType
}

// EnsureServerContainer returns the `mcp_servers` mapping from the document,
// creating it when missing. Hermes documents mcp servers under the snake_case
// key `mcp_servers:` (see https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp).
func (a hermesManagedMCPAdapter) EnsureServerContainer(doc map[string]interface{}) (map[string]interface{}, error) {
	if servers, ok := asObjectMap(doc["mcp_servers"]); ok {
		return servers, nil
	}
	created := make(map[string]interface{})
	doc["mcp_servers"] = created
	return created, nil
}

// BuildManagedServer returns the Hermes mcp_servers entry for Preloop. Hermes'
// HTTP MCP transport reads `url:` and a `headers:` mapping for bearer auth.
func (a hermesManagedMCPAdapter) BuildManagedServer(baseURL, token string) map[string]interface{} {
	return map[string]interface{}{
		"url": strings.TrimRight(baseURL, "/") + "/mcp/v1",
		"headers": map[string]interface{}{
			"Authorization": "Bearer " + token,
		},
		"enabled": true,
	}
}

// ValidateManagedConfig confirms the Preloop entry exists in `mcp_servers` and
// is correctly authorised. When the managed gateway has been wired up it also
// verifies that `model.provider` / `model.base_url` / `model.api_key` route
// through Preloop.
func (a hermesManagedMCPAdapter) ValidateManagedConfig(doc map[string]interface{}, baseURL string) map[string]interface{} {
	expectedURL := strings.TrimRight(baseURL, "/") + "/mcp/v1"
	expectedGatewayBaseURL := strings.TrimRight(baseURL, "/") + hermesGatewayPath
	result := map[string]interface{}{
		"adapter_key":             a.Key(),
		"expected_preloop_url":    expectedURL,
		"preloop_server_present":  false,
		"preloop_url_ok":          false,
		"transport_ok":            true, // Hermes infers transport from url presence
		"authorization_header_ok": false,
		"validation_passed":       false,
	}
	for key, value := range validateAgentControlConfig(a.agent, doc, baseURL) {
		result[key] = value
	}
	servers, ok := asObjectMap(doc["mcp_servers"])
	if !ok {
		return result
	}
	preloop, ok := asObjectMap(servers["preloop"])
	if !ok {
		return result
	}
	result["preloop_server_present"] = true
	if url, _ := preloop["url"].(string); url == expectedURL {
		result["preloop_url_ok"] = true
	}
	if headers, ok := asObjectMap(preloop["headers"]); ok {
		if auth, _ := headers["Authorization"].(string); strings.HasPrefix(auth, "Bearer ") &&
			strings.TrimSpace(strings.TrimPrefix(auth, "Bearer ")) != "" {
			result["authorization_header_ok"] = true
		}
	}
	mcpOK := result["preloop_server_present"] == true &&
		result["preloop_url_ok"] == true &&
		result["transport_ok"] == true &&
		result["authorization_header_ok"] == true

	// Optional gateway fields: only meaningful once the managed model gateway
	// has been wired into `model:`. We surface explicit booleans so the
	// enrollment audit trail can distinguish "MCP-only" from "fully managed".
	gatewayPresent := false
	gatewayBaseURLOK := false
	gatewayProviderOK := false
	gatewayAlias := ""
	if model, ok := asObjectMap(doc["model"]); ok {
		provider, _ := model["provider"].(string)
		baseURLValue, _ := model["base_url"].(string)
		modelAlias := strings.TrimSpace(lookupString(model, "default"))
		if modelAlias == "" {
			modelAlias, _ = model["model"].(string)
			modelAlias = strings.TrimSpace(modelAlias)
		}
		if strings.EqualFold(strings.TrimSpace(provider), "custom") {
			gatewayProviderOK = true
		}
		if strings.TrimSpace(baseURLValue) == expectedGatewayBaseURL {
			gatewayBaseURLOK = true
		}
		if gatewayProviderOK || gatewayBaseURLOK {
			gatewayPresent = true
		}
		gatewayAlias = modelAlias
	}
	result["gateway_present"] = gatewayPresent
	result["gateway_base_url_ok"] = gatewayBaseURLOK
	result["gateway_provider_ok"] = gatewayProviderOK
	if gatewayAlias != "" {
		result["gateway_model_alias"] = gatewayAlias
	}

	if gatewayPresent {
		result["validation_passed"] = mcpOK && gatewayBaseURLOK && gatewayProviderOK
	} else {
		result["validation_passed"] = mcpOK
	}
	return result
}

// hermesGatewayPath is the OpenAI-compatible suffix appended to the Preloop
// base URL when wiring Hermes' `model.base_url:` to route through Preloop.
// Hermes treats `model.provider: custom` as "any OpenAI-compatible endpoint"
// (see https://hermes-agent.nousresearch.com/docs/user-guide/configuration/),
// which matches the same `/openai/v1` prefix that Codex CLI / OpenCode use.
const hermesGatewayPath = "/openai/v1"

// hermesGatewayProviderName is the literal value Hermes uses to flag that the
// configured `model.base_url` should be honoured directly instead of going
// through one of the named providers. We always emit this so Preloop's gateway
// is reached regardless of what the user originally selected.
const hermesGatewayProviderName = "custom"

// applyHermesManagedGateway rewrites the Hermes config so chat traffic flows
// through Preloop's OpenAI-compatible gateway. Hermes accepts an
// OpenAI-compatible endpoint via `model.provider: custom` plus
// `model.base_url:` and either `model.api_key:` or the `OPENAI_API_KEY` env
// var. We embed the durable Preloop credential directly in `api_key` so the
// onboarding works without touching the user's `~/.hermes/.env`.
func applyHermesManagedGateway(plan managedMCPEnrollmentPlan, baseURL, token, modelAlias string) (managedMCPEnrollmentPlan, error) {
	model, ok := asObjectMap(plan.ManagedDocument["model"])
	if !ok {
		model = make(map[string]interface{})
	}
	// Only retarget fallbacks that repeat a previous CLI-managed selection.
	// Direct-provider fallbacks and other user-selected models remain intact.
	reconcileHermesManagedFallbacks(plan, baseURL, token, modelAlias)
	model["provider"] = hermesGatewayProviderName
	model["base_url"] = strings.TrimRight(baseURL, "/") + hermesGatewayPath
	model["api_key"] = token
	model["default"] = modelAlias
	// Hermes accepts both `model:` (string shorthand) and the structured
	// mapping. If we leave a stale shorthand around it will silently win, so we
	// drop it once we've populated the mapping.
	delete(model, "model")
	delete(model, "name")
	plan.ManagedDocument["model"] = model
	plan.ManagedModelAlias = modelAlias
	plan.ManagedProviderName = "preloop"
	plan.Notes = append(
		plan.Notes,
		fmt.Sprintf("Model traffic will route through Preloop using %s.", modelAlias),
	)
	return refreshManagedPlanSnapshots(plan)
}

// hermesUsesManagedGateway identifies the CLI's gateway by its URL, rather
// than treating every custom provider as managed.
func hermesUsesManagedGateway(agent AgentConfig, doc map[string]interface{}) bool {
	_, provider, endpoint := extractHermesModelSelection(doc)
	if provider != hermesGatewayProviderName || endpoint == "" {
		return false
	}
	if endpoint == strings.TrimRight(clientBaseURLForFlags(), "/")+hermesGatewayPath {
		return true
	}
	state, err := loadLocalEnrollmentState(agent)
	if err != nil {
		return false
	}
	return endpoint == strings.TrimSuffix(state.ManagedServerURL, "/mcp/v1")+hermesGatewayPath
}

func reconcileHermesManagedFallbacks(plan managedMCPEnrollmentPlan, baseURL, token, alias string) {
	gateway := strings.TrimRight(baseURL, "/") + hermesGatewayPath
	// Include the last applied selection: the user may already have changed the
	// primary model while a fallback still names the previous managed default.
	previous := map[string]string{}
	remember := func(doc map[string]interface{}) {
		ref, provider, endpoint := extractHermesModelSelection(doc)
		if provider == hermesGatewayProviderName && endpoint != "" && ref != "" &&
			(endpoint == gateway || hermesUsesManagedGateway(plan.Agent, doc)) {
			previous[ref] = endpoint
		}
	}
	remember(plan.ManagedDocument)
	if state, err := loadLocalEnrollmentState(plan.Agent); err == nil {
		remember(state.ManagedConfig)
	}
	reconcile := func(raw interface{}) {
		entry, ok := asObjectMap(raw)
		if !ok {
			return
		}
		ref := lookupString(entry, "model")
		endpoint, managed := previous[ref]
		if !managed {
			return
		}
		entryEndpoint := lookupString(entry, "base_url")
		if entryEndpoint != endpoint && !(entryEndpoint == "" && lookupString(entry, "provider") == "preloop") {
			return
		}
		entry["model"] = alias
		entry["provider"] = hermesGatewayProviderName
		entry["base_url"] = gateway
		entry["api_key"] = token
	}
	switch fallback := plan.ManagedDocument["fallback_model"].(type) {
	case []interface{}:
		for _, entry := range fallback {
			reconcile(entry)
		}
	default:
		reconcile(fallback)
	}
}

// hermesAuthFile is the path Hermes uses to persist provider OAuth tokens
// (e.g. ChatGPT/Codex). Layout:
//
//	{
//	  "providers": {
//	    "openai-codex": { "tokens": {"access_token": "...", "refresh_token": "..."}, "auth_mode": "chatgpt" }
//	  }
//	}
const hermesAuthFile = ".hermes/auth.json"

// hermesEnvFile is the path Hermes uses to persist API keys and other secrets
// referenced by `${VAR}` substitution in `~/.hermes/config.yaml`.
const hermesEnvFile = ".hermes/.env"

// parseHermesManagedGatewayUpstream inspects `~/.hermes/config.yaml` and the
// associated secret stores to determine which model Hermes is currently using
// and whether we have enough material to register that model in Preloop.
//
// The returned upstream is suitable for `applyManagedGatewayForAgent` /
// `syncManagedGatewayAIModel`. When credentials cannot be recovered the
// function still returns a non-nil upstream populated with notes so the
// enrollment plan can explain why the gateway step was skipped.
func parseHermesManagedGatewayUpstream(agent AgentConfig) (*managedGatewayUpstream, error) {
	document, err := readAgentConfigForGatewayResolution(agent)
	if err != nil {
		return nil, fmt.Errorf("failed to parse Hermes config: %w", err)
	}
	notes := []string{}

	modelRef, providerHint, configBaseURL := extractHermesModelSelection(document)
	if hermesUsesManagedGateway(agent, document) && modelRef != "" {
		// The saved discovered config is a restore snapshot, not the current model
		// choice. Reuse the account's credential for the current alias; never import
		// the local Preloop bearer token as an upstream provider API key.
		alias := strings.TrimPrefix(modelRef, "preloop/")
		provider, identifier := splitHermesModelRef(alias, "")
		return &managedGatewayUpstream{
			SourceAgent: hermesSourceType, SourceProviderID: provider,
			ProviderName: provider, ModelIdentifier: identifier,
			ManagedModelAlias: alias, AllowServerCredentialReuse: true,
		}, nil
	}
	if modelRef == "" {
		// No upstream model declared yet: nothing to mirror in Preloop. We
		// still run the MCP-only enrollment flow above this layer.
		return nil, nil
	}
	if looksManagedGatewayModelRef(modelRef) {
		// Already pointed at Preloop — we can't recover the original upstream
		// from this state alone.
		return nil, nil
	}

	providerID, modelID := splitHermesModelRef(modelRef, providerHint)
	providerID, modelID = unwrapLiteLLMModel(providerID, modelID, configBaseURL)
	if providerID == "" || modelID == "" {
		return nil, nil
	}

	managedAlias := normalizeHermesManagedAlias(modelRef, providerID, modelID)

	apiEndpoint := normalizeAIModelEndpoint(strings.TrimSpace(configBaseURL))
	apiKey, credentialType, credentialPayload, providerName, credNotes := resolveHermesUpstreamCredentials(
		document, providerID, modelID,
	)
	notes = append(notes, credNotes...)

	if apiEndpoint == "" {
		apiEndpoint = hermesDefaultEndpointFor(providerID)
	}

	return &managedGatewayUpstream{
		SourceAgent:       hermesSourceType,
		SourceProviderID:  providerID,
		ProviderName:      providerName,
		ModelIdentifier:   modelID,
		APIEndpoint:       apiEndpoint,
		APIKey:            apiKey,
		CredentialType:    credentialType,
		CredentialPayload: credentialPayload,
		ManagedModelAlias: managedAlias,
		Notes:             notes,
	}, nil
}

// extractHermesModelSelection collapses Hermes' multiple model-config shapes
// (string shorthand vs structured `model:` mapping) into a single tuple of
// (modelRef, providerHint, baseURL).
//
// Hermes config supports both:
//
//	model: anthropic/claude-opus-4.6
//
//	model:
//	  default: gpt-5.4
//	  provider: openai-codex
//	  base_url: https://chatgpt.com/backend-api/codex
func extractHermesModelSelection(document map[string]interface{}) (string, string, string) {
	if document == nil {
		return "", "", ""
	}
	if shorthand, ok := document["model"].(string); ok {
		return strings.TrimSpace(shorthand), "", ""
	}
	model, ok := asObjectMap(document["model"])
	if !ok {
		return "", "", ""
	}
	modelRef := strings.TrimSpace(lookupString(model, "default"))
	if modelRef == "" {
		modelRef = strings.TrimSpace(lookupString(model, "model"))
	}
	providerHint := strings.TrimSpace(lookupString(model, "provider"))
	baseURL := strings.TrimSpace(lookupString(model, "base_url"))
	return modelRef, providerHint, baseURL
}

// splitHermesModelRef resolves the "provider/model" tuple Hermes uses to
// describe a model. When the user has an explicit `model.provider:` we trust
// that hint, otherwise we fall back on the prefix in the model identifier.
func splitHermesModelRef(modelRef, providerHint string) (string, string) {
	modelRef = strings.TrimSpace(modelRef)
	providerHint = strings.ToLower(strings.TrimSpace(providerHint))
	if modelRef == "" {
		return "", ""
	}
	if strings.Contains(modelRef, "/") {
		parts := strings.SplitN(modelRef, "/", 2)
		modelProviderID := strings.ToLower(strings.TrimSpace(parts[0]))
		modelID := strings.TrimSpace(parts[1])
		switch providerHint {
		case "", "auto":
			return modelProviderID, modelID
		case "openrouter", "litellm", modelProviderID:
			if providerHint != modelProviderID {
				// The vendor is part of the id these serve: OpenRouter knows
				// "anthropic/claude-opus-4.6", not "claude-opus-4.6".
				return providerHint, modelRef
			}
		}
		if providerHint != "" {
			return providerHint, modelID
		}
		return modelProviderID, modelID
	}
	if providerHint != "" && providerHint != "auto" {
		return providerHint, modelRef
	}
	// Hermes auto-detection defaults to OpenRouter when nothing else is
	// configured (see Hermes docs: "auto - Best available: OpenRouter → Nous
	// Portal → main endpoint"). Mirror that assumption so Preloop can register
	// the model under a sensible provider name.
	return "openrouter", modelRef
}

// unwrapLiteLLMModel resolves a model named LiteLLM's way. Without a proxy
// address "litellm" is no provider: in "litellm/openrouter/vendor/model" the
// next part says who serves the model, and whose key belongs to it.
func unwrapLiteLLMModel(providerID, modelID, endpoint string) (string, string) {
	if providerID != "litellm" || strings.TrimSpace(endpoint) != "" {
		return providerID, modelID
	}
	provider, model, found := strings.Cut(modelID, "/")
	if !found || provider == "" || model == "" {
		return providerID, modelID
	}
	return strings.ToLower(provider), model
}

// normalizeHermesManagedAlias produces the `provider/model` alias Preloop's
// gateway expects. We collapse `openai-codex` to `openai` so the alias matches
// the rest of the Preloop catalogue (Codex OAuth still works because the
// upstream credential carries the `openai-codex` provider runtime).
func normalizeHermesManagedAlias(modelRef, providerID, modelID string) string {
	modelRef = strings.TrimSpace(modelRef)
	if strings.Contains(modelRef, "/") {
		return modelRef
	}
	provider := strings.ToLower(strings.TrimSpace(providerID))
	switch provider {
	case "openai-codex":
		provider = "openai"
	case "google-gemini-cli", "gemini":
		provider = "google"
	}
	return provider + "/" + strings.TrimSpace(modelID)
}

// hermesDefaultEndpointFor returns the canonical OpenAI-compatible endpoint
// for the named provider when the local Hermes config has not pinned one.
// Used by the upstream parser so that a Codex OAuth user, for example, ends
// up registered against the ChatGPT backend rather than an empty endpoint.
func hermesDefaultEndpointFor(providerID string) string {
	switch strings.ToLower(strings.TrimSpace(providerID)) {
	case "openai-codex":
		return "https://chatgpt.com/backend-api/codex"
	case "openai":
		return "https://api.openai.com/v1"
	case "openrouter":
		return "https://openrouter.ai/api/v1"
	case "anthropic":
		return "https://api.anthropic.com/v1"
	case "nous", "nous-api":
		return "https://api.nousresearch.com/v1"
	case "kimi-coding", "kimi-for-coding":
		return openCodeDefaultEndpointByProvider["kimi-for-coding"]
	default:
		return ""
	}
}

// resolveHermesUpstreamCredentials looks up reusable upstream credentials
// based on the configured provider, falling back through standard Hermes
// secret stores. Returned values are:
//
//   - apiKey: a bearer token Preloop can use directly (empty when none).
//   - credentialType: provider-runtime tag (e.g. `oauth_openai_codex`) for
//     OAuth payloads that Preloop must refresh on the user's behalf.
//   - credentialPayload: structured credential bundle for OAuth providers.
//   - providerName: normalized Preloop provider name (e.g. "openai-codex").
//   - notes: human-readable notes to surface in the enrollment plan.
func resolveHermesUpstreamCredentials(
	document map[string]interface{},
	providerID string,
	modelID string,
) (string, string, map[string]interface{}, string, []string) {
	notes := []string{}
	provider := strings.ToLower(strings.TrimSpace(providerID))
	providerName := provider

	switch provider {
	case "openai-codex":
		providerName = "openai-codex"
		if oauthCredential, oauthNote := resolveHermesCodexOAuthCredential(); oauthCredential != nil {
			if oauthNote != "" {
				notes = append(notes, oauthNote)
			}
			return "", "oauth_openai_codex", oauthCredential.Payload(), providerName, notes
		}
		notes = append(
			notes,
			"Hermes is signed in with ChatGPT OAuth, but the local OAuth session in ~/.hermes/auth.json could not be resolved into a reusable Preloop credential bundle.",
		)
	case "openai", "custom":
		providerName = "openai"
		if apiKey, note := resolveHermesEnvSecret("OPENAI_API_KEY"); apiKey != "" {
			return apiKey, "", nil, providerName, append(notes, note)
		}
		if apiKey := resolveHermesConfigAPIKey(document); apiKey != "" {
			return apiKey, "", nil, providerName, append(
				notes,
				"Resolved Hermes API key from `model.api_key` in ~/.hermes/config.yaml.",
			)
		}
	case "openrouter":
		providerName = "openrouter"
		for _, env := range []string{"OPENROUTER_API_KEY", "OPENAI_API_KEY"} {
			if apiKey, note := resolveHermesEnvSecret(env); apiKey != "" {
				return apiKey, "", nil, providerName, append(notes, note)
			}
		}
	case "anthropic":
		providerName = "anthropic"
		if apiKey, note := resolveHermesEnvSecret("ANTHROPIC_API_KEY"); apiKey != "" {
			return apiKey, "", nil, providerName, append(notes, note)
		}
	case "google", "gemini", "google-gemini-cli":
		providerName = "google"
		for _, env := range []string{"GEMINI_API_KEY", "GOOGLE_API_KEY"} {
			if apiKey, note := resolveHermesEnvSecret(env); apiKey != "" {
				return apiKey, "", nil, providerName, append(notes, note)
			}
		}
	case "nous", "nous-api":
		providerName = "nous"
		if apiKey, note := resolveHermesEnvSecret("NOUS_API_KEY"); apiKey != "" {
			return apiKey, "", nil, providerName, append(notes, note)
		}
	default:
		// Latest Hermes versions can add providers faster than Preloop's CLI
		// ships named cases. Mirror Hermes' provider-specific environment
		// convention (for example DEEPSEEK_API_KEY) before falling back to the
		// universal OpenAI-compatible key.
		for _, env := range hermesProviderAPIKeyEnvCandidates(provider) {
			if apiKey, note := resolveHermesEnvSecret(env); apiKey != "" {
				return apiKey, "", nil, providerName, append(notes, note)
			}
		}
		if apiKey, note := resolveHermesEnvSecret("OPENAI_API_KEY"); apiKey != "" {
			return apiKey, "", nil, providerName, append(notes, note)
		}
	}

	return "", "", nil, providerName, notes
}

func hermesProviderAPIKeyEnvCandidates(provider string) []string {
	provider = strings.ToUpper(strings.TrimSpace(provider))
	if provider == "" {
		return nil
	}
	replacer := strings.NewReplacer("-", "_", ".", "_", " ", "_", "/", "_")
	provider = replacer.Replace(provider)
	provider = strings.Trim(provider, "_")
	if provider == "" || provider == "OPENAI" {
		return nil
	}
	candidates := []string{provider + "_API_KEY"}
	if strings.HasPrefix(provider, "KIMI_") {
		candidates = append(candidates, "KIMI_API_KEY")
	}
	return candidates
}

// resolveHermesEnvSecret reads a secret from the user's process environment
// first (so an active shell takes precedence) and then `~/.hermes/.env`,
// matching how Hermes resolves provider credentials at runtime.
func resolveHermesEnvSecret(key string) (string, string) {
	if value := strings.TrimSpace(os.Getenv(key)); value != "" {
		return value, fmt.Sprintf("Resolved Hermes upstream key from %s in the active shell.", key)
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", ""
	}
	path := filepath.Join(home, hermesEnvFile)
	if value := resolveEnvFileSecret(path, key); value != "" {
		return value, fmt.Sprintf("Resolved Hermes upstream key from %s in %s.", key, path)
	}
	return "", ""
}

// resolveHermesConfigAPIKey returns the api_key embedded directly in the
// `model:` block of the user's Hermes config (Hermes' "custom" provider
// supports inline keys per the upstream docs).
func resolveHermesConfigAPIKey(document map[string]interface{}) string {
	model, ok := asObjectMap(document["model"])
	if !ok {
		return ""
	}
	return resolveConfigSecret(model["api_key"])
}

// resolveHermesCodexOAuthCredential reads `~/.hermes/auth.json` and pulls the
// Codex OAuth bundle so Preloop can call ChatGPT on the user's behalf. The
// bundle is structurally identical to `~/.codex/auth.json` apart from being
// nested under `providers.openai-codex` in Hermes.
func resolveHermesCodexOAuthCredential() (*codexOAuthCredential, string) {
	home, err := os.UserHomeDir()
	if err != nil {
		return nil, ""
	}
	path := filepath.Join(home, hermesAuthFile)
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, ""
	}
	blob := extractHermesProviderAuthBlob(data, "openai-codex")
	if len(blob) == 0 {
		return nil, ""
	}
	fallbackExpiry := time.Now().UTC().Add(time.Hour).UnixMilli()
	if info, statErr := os.Stat(path); statErr == nil {
		fallbackExpiry = info.ModTime().UTC().Add(time.Hour).UnixMilli()
	}
	credential := parseCodexOAuthCredentialBlob(blob, fallbackExpiry)
	if credential == nil {
		return nil, ""
	}
	return credential, fmt.Sprintf(
		"Resolved Hermes ChatGPT OAuth credentials from %s.",
		path,
	)
}

// extractHermesProviderAuthBlob returns the JSON sub-document under
// `providers.<providerName>` from a Hermes auth.json payload. Returns nil
// when the file is malformed or the provider is missing so callers can fall
// back to other credential sources.
func extractHermesProviderAuthBlob(data []byte, providerName string) []byte {
	var document map[string]interface{}
	if err := json.Unmarshal(data, &document); err != nil {
		return nil
	}
	providers, ok := asObjectMap(document["providers"])
	if !ok {
		return nil
	}
	provider, ok := asObjectMap(providers[providerName])
	if !ok {
		return extractHermesCredentialPoolAuthBlob(document, providerName)
	}
	if tokens, _ := asObjectMap(provider["tokens"]); len(tokens) == 0 {
		if pooled := extractHermesCredentialPoolAuthBlob(document, providerName); len(pooled) > 0 {
			return pooled
		}
	}
	encoded, err := json.Marshal(provider)
	if err != nil {
		return nil
	}
	return encoded
}

func extractHermesCredentialPoolAuthBlob(
	document map[string]interface{},
	providerName string,
) []byte {
	pool, ok := asObjectMap(document["credential_pool"])
	if !ok {
		return nil
	}
	entries, ok := pool[providerName].([]interface{})
	if !ok {
		return nil
	}
	for _, entry := range entries {
		credential, ok := asObjectMap(entry)
		if !ok {
			continue
		}
		accessToken := strings.TrimSpace(lookupString(credential, "access_token"))
		refreshToken := strings.TrimSpace(lookupString(credential, "refresh_token"))
		if accessToken == "" || refreshToken == "" {
			continue
		}
		blob := map[string]interface{}{
			"tokens": map[string]interface{}{
				"access_token":  accessToken,
				"refresh_token": refreshToken,
			},
			"last_refresh": credential["last_refresh"],
		}
		encoded, err := json.Marshal(blob)
		if err != nil {
			return nil
		}
		return encoded
	}
	return nil
}

// hermesInstallDirVersionPrefix is the label Hermes prints in its
// `hermes --version` banner ahead of the installation root, e.g.
//
//	Hermes Agent 1.2.3
//	Install directory: /usr/local/lib/hermes-agent
//
// The virtualenv Hermes runs from (and loads `hermes_agent.plugins` entry
// points from) lives at `<install-dir>/venv`, so this line is the most
// reliable discovery signal for the interpreter pip installs must target.
const hermesInstallDirVersionPrefix = "Install directory:"

// hermesInstallDirFromVersionOutput extracts the install directory from
// `hermes --version` output. Returns "" when the banner does not include one.
func hermesInstallDirFromVersionOutput(output string) string {
	for _, line := range strings.Split(output, "\n") {
		line = strings.TrimSpace(line)
		if strings.HasPrefix(line, hermesInstallDirVersionPrefix) {
			return strings.TrimSpace(strings.TrimPrefix(line, hermesInstallDirVersionPrefix))
		}
	}
	return ""
}

// hermesInstallDirFromVersionCommand runs `hermes --version` and parses the
// reported install directory. Returns "" when hermes cannot be resolved or the
// banner carries no install directory. CombinedOutput is used deliberately:
// some Hermes builds print the banner on stderr, and even a failing invocation
// may still emit the line we need.
func hermesInstallDirFromVersionCommand() string {
	hermesPath, err := resolveRuntimeExecutable("hermes")
	if err != nil {
		return ""
	}
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	output, _ := exec.CommandContext(ctx, hermesPath, "--version").CombinedOutput()
	return hermesInstallDirFromVersionOutput(string(output))
}

// hermesVenvBinDirCandidates returns directories that may hold Hermes'
// virtualenv executables (python, pip, plugin console scripts), most specific
// first:
//
//  1. `<install-dir>/venv/bin` where install-dir comes from `hermes --version`
//     (matches the running gateway process, whose cmdline is
//     `<install-dir>/venv/bin/python -m hermes_cli.main gateway run`).
//  2. The directory containing the hermes executable itself, but only when it
//     actually is a virtualenv bin directory (pipx-style installs put hermes
//     directly inside the venv bin). The `pyvenv.cfg` gate stops us from
//     mistaking `/usr/bin` for a venv when hermes and the system python3
//     happen to share a bin directory.
//  3. The default `~/.hermes/hermes-agent/venv/bin` location.
func hermesVenvBinDirCandidates() []string {
	dirs := []string{}
	if installDir := hermesInstallDirFromVersionCommand(); installDir != "" {
		dirs = append(dirs, filepath.Join(installDir, "venv", "bin"))
	}
	if hermesPath, err := resolveRuntimeExecutable("hermes"); err == nil {
		// pipx exposes ~/.local/bin/hermes as a symlink into its venv.
		// Follow it before checking pyvenv.cfg, without accepting system Python.
		if resolved, resolveErr := filepath.EvalSymlinks(hermesPath); resolveErr == nil {
			hermesPath = resolved
		}
		hermesBinDir := filepath.Dir(hermesPath)
		if _, statErr := os.Stat(filepath.Join(filepath.Dir(hermesBinDir), "pyvenv.cfg")); statErr == nil {
			dirs = append(dirs, hermesBinDir)
		}
	}
	if homeDir, err := os.UserHomeDir(); err == nil {
		dirs = append(dirs, filepath.Join(homeDir, ".hermes", "hermes-agent", "venv", "bin"))
	}
	return dirs
}

// findHermesVenvExecutable looks for the named executable inside Hermes'
// virtualenv bin directories. Console scripts installed by pip (for example
// `preloop-hermes-plugin`) land there rather than on PATH, so validation must
// check these locations before concluding the plugin is missing.
func findHermesVenvExecutable(command string) (string, bool) {
	for _, dir := range hermesVenvBinDirCandidates() {
		candidate := filepath.Join(dir, command)
		if isExecutableRegularFile(candidate) {
			return candidate, true
		}
	}
	return "", false
}

// isExecutableRegularFile reports whether path is an executable regular file.
func isExecutableRegularFile(path string) bool {
	info, err := os.Stat(path)
	return err == nil && !info.IsDir() && info.Mode().Perm()&0111 != 0
}

// hermesPipPythonCandidates returns Python interpreters that live inside
// Hermes' own environment, most specific first. Hermes loads plugins from its
// Python environment via the `hermes_agent.plugins` entry point, so pip
// installs must target that interpreter rather than an arbitrary system one.
func hermesPipPythonCandidates() []string {
	candidates := []string{}
	for _, dir := range hermesVenvBinDirCandidates() {
		candidates = append(
			candidates,
			filepath.Join(dir, "python3"),
			filepath.Join(dir, "python"),
		)
	}
	return candidates
}

// resolveHermesPipPython picks the interpreter used for pip-installing the
// Preloop Hermes plugin. Only interpreters inside Hermes' own environment are
// considered: installing into the system Python both fails PEP 668
// (externally-managed-environment) on stock Debian and would not be visible to
// Hermes' plugin loader anyway, so there is deliberately no PATH fallback.
func resolveHermesPipPython() (string, error) {
	for _, candidate := range hermesPipPythonCandidates() {
		if isExecutableRegularFile(candidate) {
			return candidate, nil
		}
	}
	return "", fmt.Errorf(
		"could not locate Hermes' virtualenv Python interpreter (checked the `Install directory:` "+
			"reported by `hermes --version`, the directory containing the hermes executable, and "+
			"~/.hermes/hermes-agent/venv/bin). Hermes loads plugins from its own virtualenv, and the "+
			"system Python rejects installs on PEP 668 (externally-managed-environment) systems, so "+
			"no system interpreter is used. Install the plugin manually with: %s",
		hermesManualPluginInstallCommand("preloop-hermes-plugin"),
	)
}

// hermesVenvPipFallbackPath returns the best-known path to Hermes' venv pip
// binary for use in copy-pasteable remediation commands. It never degrades to
// a bare `pip`: when the venv cannot be located it returns the path where the
// venv pip is expected to live so the user runs the right interpreter.
func hermesVenvPipFallbackPath() string {
	for _, candidate := range hermesPipPythonCandidates() {
		if isExecutableRegularFile(candidate) {
			return filepath.Join(filepath.Dir(candidate), "pip")
		}
	}
	if installDir := hermesInstallDirFromVersionCommand(); installDir != "" {
		return filepath.Join(installDir, "venv", "bin", "pip")
	}
	if homeDir, err := os.UserHomeDir(); err == nil {
		return filepath.Join(homeDir, ".hermes", "hermes-agent", "venv", "bin", "pip")
	}
	return "<hermes-install-dir>/venv/bin/pip"
}

// hermesManualPluginInstallCommand renders the manual (and `--dry-run`)
// install command for the Preloop Hermes plugin. `hermes plugins install`
// only accepts Git URLs / owner-repo shorthands, so the working command is a
// pip install into Hermes' virtualenv followed by a plugin enable.
func hermesManualPluginInstallCommand(installTarget string) string {
	return fmt.Sprintf(
		"%s install --upgrade %s && hermes plugins enable preloop --allow-tool-override",
		hermesVenvPipFallbackPath(),
		installTarget,
	)
}

// installHermesPluginViaPip installs the Preloop Hermes plugin with pip.
// Hermes has no central plugin marketplace — `hermes plugins install` accepts
// only Git URLs or owner/repo shorthands — so the canonical distribution
// channel is PyPI (`preloop-hermes-plugin`) plus the `hermes_agent.plugins`
// entry point (see runtime-plugins/PUBLISHING.md). installTarget is either
// the PyPI package name or a local plugin source directory; pip accepts both.
// After a successful install the plugin is enabled best-effort so Hermes
// actually loads it. Returns (true, "") on success, otherwise
// (false, failure message).
func installHermesPluginViaPip(installTarget string, writer io.Writer) (bool, string) {
	pythonPath, err := resolveHermesPipPython()
	if err != nil {
		return false, err.Error()
	}
	if writer != nil {
		fmt.Fprintf(
			writer,
			"  Installing %s into Hermes' Python environment with pip (%s)...\n",
			installTarget,
			pythonPath,
		) //nolint:errcheck
	}
	ctx, cancel := context.WithTimeout(context.Background(), 120*time.Second)
	defer cancel()
	output, err := exec.CommandContext(
		ctx, pythonPath, "-m", "pip", "install", "--upgrade", installTarget,
	).CombinedOutput()
	if err != nil && strings.Contains(string(output), "No module named pip") {
		// Hermes' official installer creates an unseeded uv virtualenv.
		// Target that interpreter explicitly; never fall back to system pip.
		uvPath, uvErr := resolveRuntimeExecutable("uv")
		if uvErr != nil {
			hermesHome := os.Getenv("HERMES_HOME")
			if hermesHome == "" {
				if home, homeErr := os.UserHomeDir(); homeErr == nil {
					hermesHome = filepath.Join(home, ".hermes")
				}
			}
			candidate := filepath.Join(hermesHome, "bin", "uv")
			if hermesHome != "" && isExecutableRegularFile(candidate) {
				uvPath, uvErr = candidate, nil
			}
		}
		if uvErr == nil {
			output, err = exec.CommandContext(ctx, uvPath, "pip", "install", "--python", pythonPath, "--upgrade", installTarget).CombinedOutput()
		}
	}
	if err != nil {
		message := strings.TrimSpace(string(output))
		if message == "" {
			message = err.Error()
		}
		return false, message
	}
	enableHermesPreloopPlugin(writer)
	return true, ""
}

// enableHermesPreloopPlugin best-effort enables the entry-point-installed
// Preloop plugin so Hermes loads it. Newer Hermes builds require
// `--allow-tool-override` because the plugin overrides tool dispatch; older
// builds reject the flag, so we retry without it. Failures are non-fatal —
// verification and the printed remediation cover the manual path.
func enableHermesPreloopPlugin(writer io.Writer) bool {
	hermesPath, err := resolveRuntimeExecutable("hermes")
	if err != nil {
		return false
	}
	for _, args := range [][]string{
		{"plugins", "enable", "preloop", "--allow-tool-override"},
		{"plugins", "enable", "preloop"},
	} {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		_, runErr := exec.CommandContext(ctx, hermesPath, args...).CombinedOutput()
		cancel()
		if runErr == nil {
			if writer != nil {
				fmt.Fprintln(writer, "  Enabled the Preloop plugin in Hermes.") //nolint:errcheck
			}
			return true
		}
	}
	if writer != nil {
		fmt.Fprintln(
			writer,
			"  Warning: could not enable the Preloop plugin automatically. "+
				"Run `hermes plugins enable preloop --allow-tool-override` manually, then restart Hermes.",
		) //nolint:errcheck
	}
	return false
}

// hermesPluginsListPreloopStatus inspects `hermes plugins list` for the
// Preloop plugin. Entry-point installs (pip into Hermes' venv) register the
// plugin with Hermes itself even when no console script is discoverable, so
// this is the authoritative fallback signal for "plugin installed". Returns
// (installed, enabled).
func hermesPluginsListPreloopStatus() (bool, bool) {
	hermesPath, err := resolveRuntimeExecutable("hermes")
	if err != nil {
		return false, false
	}
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	output, err := exec.CommandContext(ctx, hermesPath, "plugins", "list").CombinedOutput()
	if err != nil {
		return false, false
	}
	for _, line := range strings.Split(string(output), "\n") {
		lower := strings.ToLower(line)
		if !strings.Contains(lower, "preloop") {
			continue
		}
		if strings.Contains(lower, "disabled") {
			return true, false
		}
		return true, true
	}
	return false, false
}

// verifyHermesEntryPointPlugin recognises a Preloop plugin installed through
// the `hermes_agent.plugins` entry point (pip install into Hermes' venv) when
// no console script is discoverable. Returns nil when Hermes does not report
// the plugin at all so callers can fall through to the managed sidecar check.
func verifyHermesEntryPointPlugin() map[string]interface{} {
	installed, enabled := hermesPluginsListPreloopStatus()
	if !installed {
		return nil
	}
	result := map[string]interface{}{
		"control_plugin_installed": true,
		"control_plugin_verified":  enabled,
	}
	if enabled {
		result["control_plugin_verification"] = "hermes_entry_point_plugin_enabled"
	} else {
		result["control_plugin_verification"] = "hermes_entry_point_plugin_disabled"
		result["control_plugin_install_remediation"] = "Run `hermes plugins enable preloop --allow-tool-override`, then restart Hermes (`hermes gateway restart`)."
	}
	return result
}

// hermesSystemdGOOS is the GOOS used to decide whether to probe systemd user
// units. Tests override it so a fake systemctl on PATH can be exercised off
// Linux.
var hermesSystemdGOOS = runtime.GOOS

// restartHermesGatewayAfterReconfig reloads the Hermes messaging gateway so MCP
// server changes written during onboarding take effect before config validation
// and live checks run. It also best-effort lists systemd user units named
// hermes-* so the operator knows a respawner exists.
func restartHermesGatewayAfterReconfig(agent AgentConfig, writer io.Writer) map[string]interface{} {
	result := map[string]interface{}{}
	if !isHermesAgent(agent) {
		return result
	}

	units := listHermesSystemdUserUnits()
	if len(units) > 0 {
		result["systemd_user_units"] = units
		warnHermesSystemdUserUnits(writer, units)
	}

	hermesPath, err := resolveRuntimeExecutable("hermes")
	if err != nil {
		result["gateway_restart_status"] = "skipped"
		result["gateway_restart_skip_reason"] = "hermes_not_found"
		result["gateway_restarted"] = false
		if writer != nil {
			fmt.Fprintf(
				writer,
				"  Warning: Hermes gateway was not restarted because %q was not found on %s. "+
					"Run `hermes gateway restart` manually after onboarding so MCP tools reload.\n",
				"hermes",
				runtimeExecutableSearchDescription("hermes"),
			) //nolint:errcheck
		}
		return result
	}

	if writer != nil {
		fmt.Fprintln(writer, "  Restarting Hermes gateway to load updated MCP configuration...") //nolint:errcheck
	}

	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()
	output, err := exec.CommandContext(ctx, hermesPath, "gateway", "restart").CombinedOutput()
	result["gateway_restart_status"] = "restarted"
	result["gateway_restarted"] = true
	if err != nil {
		message := strings.TrimSpace(string(output))
		if message == "" {
			message = err.Error()
		}
		result["gateway_restart_status"] = "failed"
		result["gateway_restart_error"] = message
		result["gateway_restarted"] = false
		if writer != nil {
			fmt.Fprintf(
				writer,
				"  Warning: Hermes gateway restart failed: %s. "+
					"Run `hermes gateway restart` manually so MCP tools reload.\n",
				message,
			) //nolint:errcheck
		}
		return result
	}

	if writer != nil {
		fmt.Fprintln(writer, "  Hermes gateway restarted.") //nolint:errcheck
	}
	return result
}

// listHermesSystemdUserUnits returns names of systemd user units matching
// hermes-*. Linux only, best effort: a missing systemctl, a failed listing, or
// a non-Linux host yields an empty slice and never fails the caller. --all is
// required so an enabled-but-inactive unit (loaded, not currently running)
// still surfaces; list-units without it hides those respawners.
func listHermesSystemdUserUnits() []string {
	if hermesSystemdGOOS != "linux" {
		return nil
	}
	systemctlPath, err := exec.LookPath("systemctl")
	if err != nil {
		return nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	cmd := exec.CommandContext(
		ctx,
		systemctlPath,
		"--user",
		"list-units",
		"hermes-*",
		"--all",
		"--no-legend",
	)
	cmd.Env = append(os.Environ(), "SYSTEMD_PAGER=")
	output, err := cmd.CombinedOutput()
	if err != nil {
		return nil
	}
	return parseHermesSystemdUnitNames(string(output))
}

// parseHermesSystemdUnitNames extracts unit names that start with hermes-
// from `systemctl --user list-units --all --no-legend` output.
func parseHermesSystemdUnitNames(output string) []string {
	var units []string
	seen := map[string]struct{}{}
	for _, line := range strings.Split(output, "\n") {
		fields := strings.Fields(line)
		if len(fields) == 0 {
			continue
		}
		name := strings.TrimSpace(fields[0])
		if !strings.HasPrefix(name, "hermes-") {
			continue
		}
		if _, exists := seen[name]; exists {
			continue
		}
		seen[name] = struct{}{}
		units = append(units, name)
	}
	return units
}

// warnHermesSystemdUserUnits prints the units and the exact restart command.
func warnHermesSystemdUserUnits(writer io.Writer, units []string) {
	if writer == nil || len(units) == 0 {
		return
	}
	fmt.Fprintf(
		writer,
		"  Found systemd user units that can respawn Hermes: %s.\n"+
			"  Restart with: systemctl --user restart %s\n"+
			"  Stop them before killing processes: systemctl --user stop %s\n",
		strings.Join(units, ", "),
		strings.Join(units, " "),
		strings.Join(units, " "),
	) //nolint:errcheck
}
