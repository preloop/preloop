package cmd

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/api"
)

func newAgentsCreateTestCmd(t *testing.T, args ...string) *cobra.Command {
	t.Helper()
	// Fresh flag set mirroring agentsCreateCmd so values do not leak.
	fresh := &cobra.Command{}
	fresh.Flags().String("name", "", "")
	fresh.Flags().String("kind", "api", "")
	fresh.Flags().String("description", "", "")
	fresh.Flags().StringSlice("scope", []string{"mcp:read", "mcp:write"}, "")
	fresh.Flags().Int("expires-in-days", 365, "")
	fresh.Flags().Bool("no-key", false, "")
	if err := fresh.ParseFlags(args); err != nil {
		t.Fatal(err)
	}
	return fresh
}

func TestAgentsCreatePostsKindAndPrintsKeyOnce(t *testing.T) {
	var created agentsCreateRequest
	var minted agentsCredentialRequest
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch {
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/agents":
			_ = json.NewDecoder(r.Body).Decode(&created)
			w.WriteHeader(http.StatusCreated)
			_ = json.NewEncoder(w).Encode(map[string]string{
				"id": "agent-1", "display_name": created.DisplayName,
				"agent_kind": created.AgentKind,
			})
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/agents/agent-1/credentials":
			_ = json.NewDecoder(r.Body).Decode(&minted)
			w.WriteHeader(http.StatusCreated)
			_ = json.NewEncoder(w).Encode(map[string]interface{}{
				"credential": map[string]string{"id": "cred-1"},
				"token":      "test-token-value",
			})
		default:
			http.NotFound(w, r)
		}
	}))
	defer server.Close()

	client, err := api.NewClient("tok", server.URL)
	if err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	cmd := newAgentsCreateTestCmd(t, "--name", "eval-harness", "--kind", "api")
	if err := createAgentWithKey(cmd, client, &out); err != nil {
		t.Fatal(err)
	}
	if created.AgentKind != "api" || created.DisplayName != "eval-harness" {
		t.Fatalf("unexpected create body: %+v", created)
	}
	if strings.Join(minted.Scopes, ",") != "mcp:read,mcp:write" {
		t.Fatalf("unexpected scopes: %v", minted.Scopes)
	}
	text := out.String()
	for _, want := range []string{"Agent ID: agent-1", "kind api", "API key:  test-token-value"} {
		if !strings.Contains(text, want) {
			t.Fatalf("output missing %q:\n%s", want, text)
		}
	}
	if strings.Count(text, "test-token-value") != 1 {
		t.Fatalf("key must be printed exactly once:\n%s", text)
	}
}

func TestAgentsCreateNoKeySkipsCredential(t *testing.T) {
	var credentialCalls int
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if strings.HasSuffix(r.URL.Path, "/credentials") {
			credentialCalls++
		}
		_ = json.NewEncoder(w).Encode(map[string]string{
			"id": "agent-2", "display_name": "bot", "agent_kind": "custom",
		})
	}))
	defer server.Close()

	client, err := api.NewClient("tok", server.URL)
	if err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	cmd := newAgentsCreateTestCmd(t, "--name", "bot", "--kind", "custom", "--no-key")
	if err := createAgentWithKey(cmd, client, &out); err != nil {
		t.Fatal(err)
	}
	if credentialCalls != 0 || strings.Contains(out.String(), "API key") {
		t.Fatalf("--no-key must not mint a key: %s", out.String())
	}
}

func TestAgentsCreateRejectsBlankName(t *testing.T) {
	cmd := newAgentsCreateTestCmd(t, "--name", "  ")
	if err := createAgentWithKey(cmd, nil, &bytes.Buffer{}); err == nil {
		t.Fatal("expected blank name to be rejected")
	}
}

func TestAgentsCreateRejectsBadKeyFlagsBeforeCreating(t *testing.T) {
	var calls int
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		http.NotFound(w, r)
	}))
	defer server.Close()
	client, err := api.NewClient("tok", server.URL)
	if err != nil {
		t.Fatal(err)
	}
	cases := [][]string{
		{"--name", "bot", "--expires-in-days", "0"},
		{"--name", "bot", "--expires-in-days", "3651"},
		{"--name", strings.Repeat("n", 97)},
	}
	for _, args := range cases {
		cmd := newAgentsCreateTestCmd(t, args...)
		if err := createAgentWithKey(cmd, client, &bytes.Buffer{}); err == nil {
			t.Fatalf("expected %v to be rejected", args)
		}
	}
	if calls != 0 {
		t.Fatalf("no request may be sent for invalid flags, got %d", calls)
	}
}
