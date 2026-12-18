package cmd

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/api"
)

func TestPrivateReviewPreflight(t *testing.T) {
	const alias = "openai/example+test"
	for _, tc := range []struct {
		name, key string
		value     any
	}{
		{"supported", "", nil}, {"missing storage", "store", nil}, {"summaries", "automatic_summaries", true}, {"other alias", "alias", "other"}, {"no pin", "pin", ""}, {"fallback", "fallback", true}, {"wrong host", "endpoint", "https://example.com"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method != "GET" || r.URL.Path != "/openai/v1/private-review" || r.URL.Query().Get("model") != alias || r.ContentLength != 0 {
					t.Errorf("unexpected preflight %s %s", r.Method, r.URL)
				}
				facts := map[string]any{"alias": alias, "provider": "openai-codex", "model": "example", "endpoint": "https://chatgpt.com/backend-api/codex/responses", "credential_reference": "cred-" + strings.Repeat("a", 20), "store": false, "tools": false, "fallback": false, "gateway_content_previews": false, "automatic_summaries": false, "zdr_verified": false, "pin": strings.Repeat("b", 64), "unexpected": "hidden"}
				if tc.key != "" {
					facts[tc.key] = tc.value
				}
				_ = json.NewEncoder(w).Encode(facts)
			}))
			defer server.Close()
			var out bytes.Buffer
			err := privateReviewPreflight(api.NewClientWithToken(server.URL, "synthetic"), &out, alias)
			if tc.key != "" {
				if err == nil || out.Len() != 0 {
					t.Fatal("printed an unverified pin")
				}
				return
			}
			if err != nil || !strings.Contains(out.String(), `"store":false`) || strings.Contains(out.String(), "hidden") {
				t.Fatalf("output %s error %v", out.String(), err)
			}
		})
	}
}
