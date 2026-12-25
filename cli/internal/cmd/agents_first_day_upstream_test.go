package cmd

import (
	"net/http"
	"path/filepath"
	"strings"
	"testing"
)

func hermesUpstreamForTest(t *testing.T, config string, env map[string]string) *managedGatewayUpstream {
	t.Helper()
	home := newManualRigHome(t)
	for _, key := range []string{"OPENAI_API_KEY", "OPENROUTER_API_KEY", "LITELLM_API_KEY", "KIMI_API_KEY"} {
		t.Setenv(key, env[key])
	}
	path := filepath.Join(home.home, ".hermes", "config.yaml")
	mustWriteRecoveryFile(t, path, config)
	upstream, err := parseHermesManagedGatewayUpstream(AgentConfig{Name: "Hermes", ConfigPath: path})
	if err != nil || upstream == nil {
		t.Fatalf("upstream %v err %v", upstream, err)
	}
	return upstream
}

// Each of these used to register a model LiteLLM refuses with "LLM Provider
// NOT provided", or one the provider does not know.
func TestHermesModelsReachTheProviderThatServesThem(t *testing.T) {
	for _, tc := range []struct {
		name, config             string
		env                      map[string]string
		provider, model, address string
		key                      string
	}{
		{"kimi for coding", "model:\n  default: kimi-for-coding/k3\n", map[string]string{"KIMI_API_KEY": "sk-kimi-synthetic"},
			"kimi-for-coding", "k3", "https://api.kimi.com/coding/v1", "sk-kimi-synthetic"},
		{"openrouter keeps the vendor", "model:\n  default: z-ai/glm-5\n  provider: openrouter\n", map[string]string{"OPENROUTER_API_KEY": "sk-or-synthetic"},
			"openrouter", "z-ai/glm-5", "https://openrouter.ai/api/v1", "sk-or-synthetic"},
		{"litellm name without a proxy", "model: litellm/openrouter/z-ai/glm-5\n", map[string]string{"OPENROUTER_API_KEY": "sk-or-synthetic", "LITELLM_API_KEY": "sk-lite-synthetic"},
			"openrouter", "z-ai/glm-5", "https://openrouter.ai/api/v1", "sk-or-synthetic"},
		{"litellm proxy", "model:\n  default: openrouter/z-ai/glm-5\n  provider: litellm\n  base_url: https://llm.example.com/v1\n", map[string]string{"OPENROUTER_API_KEY": "sk-or-synthetic", "LITELLM_API_KEY": "sk-lite-synthetic"},
			"litellm", "openrouter/z-ai/glm-5", "https://llm.example.com/v1", "sk-lite-synthetic"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			got := hermesUpstreamForTest(t, tc.config, tc.env)
			if got.ProviderName != tc.provider || got.ModelIdentifier != tc.model || got.APIEndpoint != tc.address || got.APIKey != tc.key {
				t.Fatalf("got provider=%q model=%q endpoint=%q right key=%t", got.ProviderName, got.ModelIdentifier, got.APIEndpoint, got.APIKey == tc.key)
			}
		})
	}
}

func TestPiModelsReachTheProviderThatServesThem(t *testing.T) {
	home := newManualRigHome(t)
	t.Setenv("KIMI_API_KEY", "sk-kimi-synthetic")
	t.Setenv("OPENROUTER_API_KEY", "sk-or-synthetic")
	settings := filepath.Join(home.home, ".pi", "agent", "settings.json")
	agent := AgentConfig{Name: "Pi", ConfigPath: filepath.Join(filepath.Dir(settings), "mcp.json")}
	for _, tc := range []struct{ config, provider, model, address string }{
		{`{"defaultProvider":"kimi-coding","defaultModel":"k3"}`, "kimi-coding", "k3", "https://api.kimi.com/coding/v1"},
		{`{"defaultProvider":"litellm","defaultModel":"openrouter/z-ai/glm-5"}`, "openrouter", "z-ai/glm-5", "https://openrouter.ai/api/v1"},
	} {
		mustWriteRecoveryFile(t, settings, tc.config)
		got, err := parseHarnessManagedGatewayUpstream(agent)
		if err != nil || got == nil || got.ProviderName != tc.provider || got.ModelIdentifier != tc.model || got.APIEndpoint != tc.address || got.APIKey == "" {
			t.Fatalf("%s: %+v %v", tc.config, got, err)
		}
	}
}

// A model server on this machine is refused while onboarding, with the way
// that works, and nothing is left changed.
func TestLocalhostModelIsRefusedWhileOnboarding(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	t.Setenv("OPENAI_API_KEY", "local")
	path := filepath.Join(f.home.home, ".hermes", "config.yaml")
	config := "model:\n  default: qwen3\n  provider: custom\n  base_url: http://localhost:11434/v1\n"
	mustWriteRecoveryFile(t, path, config)
	f.home.agent = AgentConfig{Name: "Hermes", ConfigPath: path}
	handler := f.rig.server.Config.Handler
	const refusal = "api_endpoint must not use localhost. To use a model on your own machine, run `preloop runner setup` there, then `preloop runner models --register`."
	f.rig.server.Config.Handler = http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodPost && r.URL.Path == "/api/v1/ai-models" {
			w.WriteHeader(http.StatusBadRequest)
			_, _ = w.Write([]byte("{\"detail\":\"" + refusal + "\"}"))
			return
		}
		handler.ServeHTTP(w, r)
	})
	before := treeSnapshot(t, filepath.Dir(path))
	_, err := runOnboardFixture(t, f, managedEnrollmentOptions{AutoApprove: true, NoAgentControl: true}, "")
	if err == nil || !strings.Contains(err.Error(), "preloop runner setup") || strings.Contains(err.Error(), "API error (") {
		t.Fatalf("err = %v", err)
	}
	after := treeSnapshot(t, filepath.Dir(path))
	if after[path] != before[path] {
		t.Fatal("the Hermes configuration changed")
	}
}
