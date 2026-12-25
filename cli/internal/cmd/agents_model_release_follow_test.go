package cmd

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
)

func boolPointer(value bool) *bool { return &value }

func TestCoverageUsesServerModelAccessAndFallsBack(t *testing.T) {
	sol := &aiModelResponse{ID: "model-2", ProviderName: "openai-codex", ModelIdentifier: "gpt-6.2-sol"}
	allowed := []interface{}{"openai/gpt-6.1-sol"}
	for _, tc := range []struct {
		name       string
		governance managedAgentGovernanceResponse
		covered    bool
		blocked    bool
	}{
		{
			name: "server admits a newer release", covered: true,
			governance: managedAgentGovernanceResponse{
				Config: map[string]interface{}{"allowed_models": allowed}, FollowNewReleases: boolPointer(false),
				ModelAccess: []managedAgentModelAccess{{AIModelID: "model-2", State: "newer_release"}},
			},
		},
		{
			name: "server blocks what the list names", blocked: true,
			governance: managedAgentGovernanceResponse{
				Config:      map[string]interface{}{"allowed_models": []interface{}{"openai/gpt-6.2-sol"}},
				ModelAccess: []managedAgentModelAccess{{AIModelID: "model-2", State: "blocked"}},
			},
		},
		{
			name: "model the server has not seen: follows", covered: true,
			governance: managedAgentGovernanceResponse{
				Config: map[string]interface{}{"allowed_models": allowed}, FollowNewReleases: boolPointer(true),
				ModelAccess: []managedAgentModelAccess{{AIModelID: "model-1", State: "listed"}},
			},
		},
		{
			name: "local rule honors the switch",
			governance: managedAgentGovernanceResponse{
				Config: map[string]interface{}{"allowed_models": allowed}, FollowNewReleases: boolPointer(false),
			},
		},
		{
			name: "local rule honors an exact block", blocked: true,
			governance: managedAgentGovernanceResponse{
				Config:            map[string]interface{}{"denied_models": []interface{}{"gpt-6.2-sol-2026-12-01"}},
				FollowNewReleases: boolPointer(true),
			},
		},
		{
			name: "a block holds back later releases",
			governance: managedAgentGovernanceResponse{
				Config: map[string]interface{}{
					"allowed_models": []interface{}{"openai/gpt-6-sol"},
					"denied_models":  []interface{}{"openai/gpt-6.1-sol"},
				},
				FollowNewReleases: boolPointer(true),
			},
		},
		{
			name:       "older server follows Claude only",
			governance: managedAgentGovernanceResponse{Config: map[string]interface{}{"allowed_models": allowed}},
		},
	} {
		t.Run(tc.name, func(t *testing.T) {
			policy := modelPolicyFromGovernance(&tc.governance)
			if got := policy.covers("openai/gpt-6.2-sol", sol); got != tc.covered {
				t.Errorf("covers = %v", got)
			}
			if got := policy.blocks("openai/gpt-6.2-sol", sol); got != tc.blocked {
				t.Errorf("blocks = %v", got)
			}
		})
	}
	old := agentModelPolicy{Known: true, Allowed: []string{"anthropic/claude-opus-5-5"}}
	if !old.covers("anthropic/claude-opus-5-6", nil) {
		t.Error("an older server already follows Claude releases")
	}
}

func TestEnsureSelectedModelAllowedDoesNotOfferABlockedModel(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			t.Errorf("a blocked model must not change the rules: %s", r.Method)
		}
		_, _ = w.Write([]byte(`{"config":{"allowed_models":["openai/gpt-6-sol"],"denied_models":["openai/gpt-6.1-sol"]},"follow_new_releases_effective":true}`))
	}))
	defer server.Close()
	client := api.NewClientWithToken(server.URL, "tok")
	var out strings.Builder
	if err := ensureSelectedModelAllowedMode(
		client, "agent-1", "openai/gpt-6.1-sol", nil, strings.NewReader("y\n"), &out, allowedModelAdd,
	); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "openai/gpt-6.1-sol is blocked for this agent") {
		t.Errorf("output = %q", out.String())
	}
	if selectedModelOutsideAllowedModels(client, "agent-1", "openai/gpt-6.1-sol", nil) {
		t.Error("the review must not promise to add a blocked model")
	}
}

const codexReleaseConfig = `# my notes
model = "openai/gpt-6.1-sol" # chosen at onboarding
model_provider = "preloop"

[model_providers.preloop]
name = "Preloop"
base_url = "%s/openai/v1"
experimental_bearer_token = "synthetic"
wire_api = "responses"

[profiles.review]
model = "openai/gpt-6.1-sol"
`

// runCodexReleaseSession onboards a Codex config, applies edit, starts one
// session against a gateway answering catalog, and returns the config text,
// the saved model and the gateway requests.
func runCodexReleaseSession(t *testing.T, edit func(string) string, status int, catalog string) (string, string, []string) {
	t.Helper()
	f := newCodexPullFixture(t)
	requests := []string{}
	gateway := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		requests = append(requests, r.Method+" "+r.URL.RequestURI())
		if r.Header.Get("Authorization") != "Bearer synthetic" {
			t.Error("the lookup must use the agent's own credential")
		}
		w.WriteHeader(status)
		_, _ = w.Write([]byte(catalog))
	}))
	defer gateway.Close()
	config := strings.Replace(codexReleaseConfig, "%s", gateway.URL, 1)
	if err := os.WriteFile(f.agent.ConfigPath, []byte(config), 0o600); err != nil {
		t.Fatal(err)
	}
	managed, err := loadAgentConfigDocument(f.agent)
	if err != nil {
		t.Fatal(err)
	}
	if err := saveLocalEnrollmentState(&localEnrollmentState{
		AgentName: f.agent.Name, ConfigPath: f.agent.ConfigPath,
		ManagedServerURL: gateway.URL + "/mcp/v1", ManagedConfig: managed,
	}); err != nil {
		t.Fatal(err)
	}
	if edit != nil {
		if err := os.WriteFile(f.agent.ConfigPath, []byte(edit(config)), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	oldSync, oldVersion := syncCodexOAuthFromHook, codexInstalledVersion
	defer func() { syncCodexOAuthFromHook, codexInstalledVersion = oldSync, oldVersion }()
	syncCodexOAuthFromHook = func() {}
	codexInstalledVersion = func() string { return "0.120.0" }

	runSessionSubscriptionSync(permissionSourceCodexCLI, time.Now(), true)
	if len(requests) != 0 {
		t.Error("only a session start may look for releases")
	}
	runSessionSubscriptionSync(permissionSourceCodexCLI, time.Now(), false)
	text, err := os.ReadFile(f.agent.ConfigPath)
	if err != nil {
		t.Fatal(err)
	}
	state, err := loadLocalEnrollmentState(f.agent)
	if err != nil {
		t.Fatal(err)
	}
	return strings.ReplaceAll(string(text), gateway.URL, "%s"), lookupString(state.ManagedConfig, "model"), requests
}

const codexReleaseCatalog = `{"models":[
	{"slug":"gpt-6.1-sol"},{"slug":"gpt-6.2-sol"},{"slug":"gpt-6.3-sol-preview"},
	{"slug":"gpt-6.4-sol","visibility":"hide"},{"slug":"gpt-7-luna"}]}`

func TestSessionStartMovesUneditedCodexModel(t *testing.T) {
	text, saved, requests := runCodexReleaseSession(t, nil, http.StatusOK, codexReleaseCatalog)
	want := strings.Replace(codexReleaseConfig, "gpt-6.1-sol", "gpt-6.2-sol", 1)
	if text != want {
		t.Errorf("only the root model may change:\n%s", text)
	}
	if saved != "openai/gpt-6.2-sol" {
		t.Errorf("saved model = %q", saved)
	}
	if !slices.Equal(requests, []string{"GET /openai/v1/models?client_version=0.120.0"}) {
		t.Errorf("requests = %v", requests)
	}
}

func TestSessionStartKeepsEditedCodexModel(t *testing.T) {
	for name, edit := range map[string]func(string) string{
		"other release": func(s string) string { return strings.Replace(s, "gpt-6.1-sol", "gpt-6-sol", 1) },
		"other provider": func(s string) string {
			return strings.Replace(s, `model_provider = "preloop"`, `model_provider = "openai"`, 1)
		},
	} {
		t.Run(name, func(t *testing.T) {
			text, saved, requests := runCodexReleaseSession(t, edit, http.StatusOK, codexReleaseCatalog)
			if text != edit(codexReleaseConfig) || saved != "openai/gpt-6.1-sol" || len(requests) != 0 {
				t.Errorf("an edited config must stay: saved %q, requests %v\n%s", saved, requests, text)
			}
		})
	}
}

func TestSessionStartKeepsCodexModelWhenGatewayRefuses(t *testing.T) {
	for name, tc := range map[string]struct {
		status int
		body   string
	}{
		"blocked or not followed": {http.StatusOK, `{"models":[{"slug":"gpt-6.1-sol"},{"slug":"gpt-7-luna"}]}`},
		"refused":                 {http.StatusForbidden, codexReleaseCatalog},
		"catalog unavailable":     {http.StatusBadGateway, `{}`},
		"not a catalog":           {http.StatusOK, `<html>`},
	} {
		t.Run(name, func(t *testing.T) {
			text, saved, requests := runCodexReleaseSession(t, nil, tc.status, tc.body)
			if text != codexReleaseConfig || saved != "openai/gpt-6.1-sol" || len(requests) != 1 {
				t.Errorf("the model must stay: saved %q, requests %v\n%s", saved, requests, text)
			}
		})
	}
}

func followRefreshModels(blockNewest bool) ([]aiModelResponse, agentModelPolicy) {
	models := []aiModelResponse{
		refreshTestModel("m-1", "openai", "gpt-6.1-sol", "openai/gpt-6.1-sol"),
		refreshTestModel("m-2", "openai", "gpt-6.2-sol", "openai/gpt-6.2-sol"),
		refreshTestModel("m-3", "openai", "gpt-6.3-sol-preview", "openai/gpt-6.3-sol-preview"),
		refreshTestModel("m-4", "google", "gemini-3-pro", "google/gemini-3-pro"),
		refreshTestModel("m-5", "google", "gemini-3.1-pro", "google/gemini-3.1-pro"),
	}
	policy := agentModelPolicy{Known: true, Follow: boolPointer(true)}
	if blockNewest {
		policy.Denied = []string{"openai/gpt-6.2-sol", "google/gemini-3.1-pro"}
	}
	return models, policy
}

func TestRefreshMovesUneditedSelectionForEveryAgentKind(t *testing.T) {
	kinds := []struct {
		agent      string
		doc        func(model string) map[string]interface{}
		read       func(doc map[string]interface{}) string
		old, moved string
		note       string
	}{
		{
			"OpenCode", func(model string) map[string]interface{} {
				doc := openCodeRefreshFixtureDoc()
				doc["model"] = "preloop/" + model
				return doc
			},
			func(doc map[string]interface{}) string {
				return strings.TrimPrefix(lookupString(doc, "model"), "preloop/")
			},
			"openai/gpt-6.1-sol", "openai/gpt-6.2-sol", "gpt-sol: newer version openai/gpt-6.2-sol (was openai/gpt-6.1-sol)",
		},
		{
			"OpenClaw", func(model string) map[string]interface{} {
				doc := openClawRefreshFixtureDoc()
				ensureObjectPath(doc, "agents", "defaults")["model"] = map[string]interface{}{"primary": "preloop/" + model}
				return doc
			},
			func(doc map[string]interface{}) string {
				return strings.TrimPrefix(lookupString(doc, "agents", "defaults", "model", "primary"), "preloop/")
			},
			"openai/gpt-6.1-sol", "openai/gpt-6.2-sol", "gpt-sol: newer version openai/gpt-6.2-sol (was openai/gpt-6.1-sol)",
		},
		{
			"Hermes", func(model string) map[string]interface{} {
				return map[string]interface{}{"model": map[string]interface{}{
					"default": model, "api_key": "synthetic", "base_url": "https://preloop.example/openai/v1",
				}}
			},
			func(doc map[string]interface{}) string { return lookupString(doc, "model", "default") },
			"openai/gpt-6.1-sol", "openai/gpt-6.2-sol", "gpt-sol: newer version openai/gpt-6.2-sol (was openai/gpt-6.1-sol)",
		},
		{
			"Gemini CLI", func(model string) map[string]interface{} {
				return map[string]interface{}{
					"apiKey": "synthetic", "baseUrl": "https://preloop.example/gemini",
					"model": map[string]interface{}{"name": strings.TrimPrefix(model, "google/")},
				}
			},
			func(doc map[string]interface{}) string { return "google/" + lookupString(doc, "model", "name") },
			"google/gemini-3-pro", "google/gemini-3.1-pro", "gemini-pro: newer version google/gemini-3.1-pro (was google/gemini-3-pro)",
		},
		{
			"Pi", func(model string) map[string]interface{} {
				return map[string]interface{}{"preloop": map[string]interface{}{"model": map[string]interface{}{
					"models": []interface{}{map[string]interface{}{"id": model, "reasoning": true}},
				}}}
			},
			firstHarnessModel,
			"openai/gpt-6.1-sol", "openai/gpt-6.2-sol", "gpt-sol: newer version openai/gpt-6.2-sol (was openai/gpt-6.1-sol)",
		},
	}
	for _, kind := range kinds {
		for _, tc := range []struct {
			name, saved   string
			blocked, move bool
			off           bool
		}{
			{name: "unedited", saved: kind.old, move: true},
			{name: "edited", saved: "openai/gpt-5-astra"},
			{name: "blocked", saved: kind.old, blocked: true},
			{name: "follow off", saved: kind.old, off: true},
		} {
			t.Run(kind.agent+"/"+tc.name, func(t *testing.T) {
				models, policy := followRefreshModels(tc.blocked)
				if tc.off {
					policy.Follow = boolPointer(false)
				}
				doc := kind.doc(kind.old)
				outcome, err := refreshManagedModelDocumentWithOptions(
					AgentConfig{Name: kind.agent}, doc, policy.permittedModels(models), nil,
					claudeRefreshOptions{Policy: policy, Saved: kind.doc(tc.saved)},
				)
				if err != nil || outcome.Doc == nil {
					t.Fatalf("outcome = %+v, err = %v", outcome, err)
				}
				want := kind.old
				if tc.move {
					want = kind.moved
				}
				if got := kind.read(outcome.Doc); got != want {
					t.Errorf("selection = %q, want %q", got, want)
				}
				if slices.Contains(outcome.Notes, kind.note) != tc.move || outcome.Moved != tc.move {
					t.Errorf("moved = %v, notes = %q", outcome.Moved, outcome.Notes)
				}
				if tc.move && (!outcome.changed() || !slices.Contains(outcome.added(), kind.moved)) {
					t.Errorf("before %v, after %v", outcome.Before, outcome.After)
				}
			})
		}
	}
}

// runOpenCodeRefresh refreshes an unedited OpenCode config under the given
// governance and returns the output and the config on disk.
func runOpenCodeRefresh(t *testing.T, governance map[string]interface{}) (string, map[string]interface{}) {
	t.Helper()
	home := t.TempDir()
	t.Setenv("HOME", home)
	path := home + "/opencode.json"
	doc := openCodeRefreshFixtureDoc()
	doc["model"] = "preloop/openai/gpt-6.1-sol"
	agent := AgentConfig{Name: "OpenCode", ConfigPath: path, RuntimePrincipalID: "opencode-1"}
	if err := writeAgentConfigDocument(agent, doc); err != nil {
		t.Fatal(err)
	}
	if err := saveLocalEnrollmentState(&localEnrollmentState{
		AgentName: agent.Name, ConfigPath: path, ConfigExisted: true, ManagedConfig: doc,
	}); err != nil {
		t.Fatal(err)
	}
	models, _ := followRefreshModels(false)
	models = append(models, refreshTestModel("m-6", "openai", "gpt-6.4-sol", "openai/gpt-6.4-sol"))
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body interface{}
		switch {
		case strings.HasPrefix(r.URL.Path, "/api/v1/ai-models"):
			body = models
		case r.URL.Path == "/api/v1/agents/agent-1/governance":
			body = governance
		case r.URL.Path == "/api/v1/agents/agent-1/model-bindings":
			body = []interface{}{}
		case r.URL.Path == "/api/v1/agents":
			body = managedAgentListResponse{Items: []managedAgentSummary{{
				ID: "agent-1", DisplayName: "OpenCode", SessionSourceType: "opencode", SessionSourceID: "opencode-1",
			}}}
		default:
			http.NotFound(w, r)
			return
		}
		_ = json.NewEncoder(w).Encode(body)
	}))
	defer server.Close()
	var out strings.Builder
	if err := executeAgentsRefresh(api.NewClientWithToken(server.URL, "tok"), []AgentConfig{agent}, &out, false, false); err != nil {
		t.Fatal(err)
	}
	saved, err := loadJSONDocument(path)
	if err != nil {
		t.Fatal(err)
	}
	return out.String(), saved
}

func TestRefreshKeepsConfigWhenNoModelIsPermitted(t *testing.T) {
	models, _ := followRefreshModels(false)
	denied := []string{"openai/gpt-6.4-sol"}
	for _, model := range models {
		denied = append(denied, gatewayAliasForAIModel(model))
	}
	out, saved := runOpenCodeRefresh(t, map[string]interface{}{
		"config":                        map[string]interface{}{"denied_models": denied},
		"follow_new_releases_effective": true,
	})
	if !strings.Contains(out, noPermittedModelsReason) {
		t.Errorf("output = %q", out)
	}
	want := openCodeRefreshFixtureDoc()
	want["model"] = "preloop/openai/gpt-6.1-sol"
	if got, _ := json.Marshal(saved); string(got) != string(must(json.Marshal(want))) {
		t.Errorf("config changed: %s", got)
	}
}

func must(data []byte, err error) []byte {
	if err != nil {
		panic(err)
	}
	return data
}

func TestRefreshAddsNewerReleaseToOpenCodeModelList(t *testing.T) {
	out, saved := runOpenCodeRefresh(t, map[string]interface{}{
		"config": map[string]interface{}{
			"allowed_models": []string{"openai/gpt-6.1-sol"}, "denied_models": []string{"openai/gpt-6.4-sol"},
		},
		"follow_new_releases_effective": true,
		"model_access": []map[string]string{
			{"ai_model_id": "m-1", "state": "listed"},
			{"ai_model_id": "m-2", "state": "newer_release"},
			{"ai_model_id": "m-6", "state": "blocked"},
		},
	})
	for _, want := range []string{
		"+ openai/gpt-6.2-sol", "gpt-sol: newer version openai/gpt-6.2-sol (was openai/gpt-6.1-sol)",
		"Selected model: openai/gpt-6.2-sol",
	} {
		if !strings.Contains(out, want) {
			t.Errorf("output misses %q", want)
		}
	}
	listed, _ := asObjectMap(lookupValue(saved, "provider", "preloop", "models"))
	for alias, want := range map[string]bool{
		"openai/gpt-6.1-sol": true, "openai/gpt-6.2-sol": true, "openai/gpt-6.4-sol": false,
		"openai/gpt-6.3-sol-preview": false, "google/gemini-3-pro": false,
	} {
		if _, ok := listed[alias]; ok != want {
			t.Errorf("%s listed = %v, want %v", alias, ok, want)
		}
	}
}
