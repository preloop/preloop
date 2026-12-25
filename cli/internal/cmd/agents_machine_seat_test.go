package cmd

import (
	"bufio"
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/api"
)

// protects: exact compare, default, saved and explicit choices / fails_when:
// a different account is silently reused / no_claim: live provider credentials.
func TestMachineSeatPlan(t *testing.T) {
	for _, tc := range []struct {
		name, email         string
		status              int
		matches, flag       bool
		answer, saved, want string
	}{
		{"default", "kim@example.com", 200, false, false, "", "", "own"},
		{"flag", "kim@example.com", 200, false, true, "", "", "stored"},
		{"prompt", "kim@example.com", 200, false, false, "2\n", "", "stored"},
		{"remember", "kim@example.com", 200, false, false, "", "stored", "stored"},
		{"changed", "lee@example.com", 200, false, false, "", "stored", "own"},
		{"same", "jane@example.com", 200, true, false, "", "", "same"},
		{"own now matches", "kim@example.com", 200, true, false, "", "own", "same"},
		{"unknown", "", 200, false, false, "", "", ""},
		{"stored while locked", "", 200, false, false, "", "stored", "stored"},
		{"older", "kim@example.com", 404, false, false, "", "", ""},
	} {
		t.Run(tc.name, func(t *testing.T) {
			upstream := claudeFableUpstreamForTest(map[string]any{"access": "fixture-access"})
			upstream.IdentityHint = &credentialIdentityHint{Email: tc.email, Source: "claude_local_config"}
			target := claudeManagedOAuthSiblingForTest("model-a", upstream.ModelIdentifier, upstream.ManagedModelAlias, "login-a")
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path != "/api/v1/account/subscriptions/logins/login-a/identity" {
					t.Errorf("unexpected path %s", r.URL.Path)
				}
				if got := r.Header.Get("X-Preloop-Seat-Email"); tc.email != "" && got != seatDigest("login-a", tc.email) {
					t.Error("wrong comparison")
				}
				w.WriteHeader(tc.status)
				_ = json.NewEncoder(w).Encode(map[string]any{"masked_email": "j***@example.com", "subscription_label": "Claude Team", "matches_local": tc.matches})
			}))
			defer server.Close()
			var out bytes.Buffer
			var previous *seatPreference
			if tc.saved != "" {
				fingerprint, err := localSeatIdentity("original-login", upstream.CredentialType, "kim@example.com", "")
				if err != nil {
					t.Fatal(err)
				}
				previous = &seatPreference{LocalIdentity: fingerprint, ComparisonScope: "original-login", Choice: tc.saved, ModelID: target.ID}
			}
			input := strings.NewReader(tc.answer)
			if tc.matches {
				input = strings.NewReader("2\n")
			}
			err := chooseSubscriptionSeat(api.NewClientWithToken(server.URL, ""), upstream, &target, previous, tc.flag, tc.answer != "" || tc.matches, bufio.NewReader(input), &out)
			if tc.matches && (input.Len() != 2 || out.Len() != 0) {
				t.Fatal("same identity prompted or consumed input")
			}
			if err != nil {
				t.Fatal(err)
			}
			choice := ""
			if upstream.seatPreference != nil {
				choice = upstream.seatPreference.Choice
			}
			if choice != tc.want {
				t.Errorf("choice %q, want %q", choice, tc.want)
			}
			if tc.want == "own" && (len(upstream.CredentialPayload) == 0 || upstream.storedLoginID != "") {
				t.Error("lost own credential")
			}
			if tc.want == "stored" || tc.want == "same" {
				if upstream.storedLoginID != target.CredentialsSecretID || len(upstream.CredentialPayload) != 0 {
					t.Error("failed to pin the reviewed stored login")
				}
			}
			if strings.Contains(out.String()+upstream.seatLine, tc.email) && tc.email != "" {
				t.Error("printed full email")
			}
			if tc.name == "unknown" && !strings.Contains(upstream.seatLine, "could not be compared") {
				t.Error("missing comparison notice")
			}
			if tc.name == "prompt" && !strings.Contains(out.String(), "2. Use the account's stored login") {
				t.Error("missing stored choice")
			}
		})
	}
}

// protects: second-machine primary and family requests / fails_when: a first-machine
// row receives a mutation or a family receives a separate grant / no_claim: provider traffic.
func TestMachineSeatPrimaryAndSiblings(t *testing.T) {
	upstream := claudeFableUpstreamForTest(map[string]any{"access": "fixture-access"})
	stubAnthropicModels(t, "claude-opus-4-7", "claude-sonnet-4-6", "claude-haiku-4-5")
	upstream.IdentityHint = &credentialIdentityHint{Email: "kim@example.com", Source: "claude_local_config"}
	old := claudeManagedOAuthSiblingForTest("model-a", upstream.ModelIdentifier, upstream.ManagedModelAlias, "login-a")
	firstMachine := []aiModelResponse{old}
	for _, f := range resolveClaudeSiblingFamilyTargets(upstream.ManagedModelAlias) {
		firstMachine = append(firstMachine, claudeManagedOAuthSiblingForTest("model-a-"+f.identifier, f.identifier, f.alias, "login-a"))
	}
	var created []aiModelCreateRequest
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.Method {
		case http.MethodGet:
			if strings.HasSuffix(r.URL.Path, "/identity") {
				_ = json.NewEncoder(w).Encode(map[string]any{"masked_email": "j***@example.com", "subscription_label": "Claude Team", "matches_local": false})
			} else {
				_ = json.NewEncoder(w).Encode(firstMachine)
			}
		case http.MethodPost:
			var req aiModelCreateRequest
			if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
				t.Error(err)
			}
			created = append(created, req)
			row := claudeManagedOAuthSiblingForTest(fmt.Sprintf("model-b-%d", len(created)), req.ModelIdentifier, "anthropic/"+req.ModelIdentifier+"-2", "login-b")
			row.MetaData["managed_agent_id"] = "agent-b"
			_ = json.NewEncoder(w).Encode(row)
		default:
			t.Errorf("mutation of first machine: %s %s", r.Method, r.URL.Path)
			w.WriteHeader(409)
		}
	}))
	defer server.Close()
	client := api.NewClientWithToken(server.URL, "")
	agent := AgentConfig{Name: "Claude Code"}
	managed := &managedAgentSummary{ID: "agent-b"}
	upstream, err := planGatewayCustody(client, agent, upstream, managedEnrollmentOptions{AutoApprove: true}, bufio.NewReader(strings.NewReader("")), io.Discard)
	if err != nil {
		t.Fatal(err)
	}
	if err := validateCredentialCustody([]credentialCustody{gatewayCredentialCustody(upstream)}, managedEnrollmentOptions{AutoApprove: true}); err != nil {
		t.Fatal(err)
	}
	primary, _, err := syncManagedGatewayAIModel(client, managed, agent, upstream, server.URL)
	if err != nil || primary == nil || primary.CredentialsSecretID != "login-b" {
		t.Fatalf("own primary not created: %v", err)
	}
	bindings, _, _, err := syncClaudeSiblingFamilyAIModels(client, managed, agent, upstream, primary, server.URL)
	if err != nil || len(bindings) == 0 || len(created) != len(bindings)+1 {
		t.Fatalf("missing family bindings: %v", err)
	}
	for i, row := range created {
		if row.MetaData["managed_agent_id"] != "agent-b" {
			t.Fatal("foreign agent tag")
		}
		if i == 0 && (row.CredentialsJSON["access"] != "fixture-access" || row.CredentialsSecretID != "") {
			t.Fatal("wrong initial grant")
		}
		if i > 0 && (len(row.CredentialsJSON) > 0 || row.CredentialsSecretID != "login-b" || bindings[i-1].AIModelID != fmt.Sprintf("model-b-%d", i+1)) {
			t.Fatal("wrong sibling binding or grant")
		}
	}
}

// protects: reuse never writes the other member's native login / fails_when:
// either periodic sync exchanges grants for a stored-seat enrollment / no_claim: offboard.
func TestStoredSeatKeepsNativeLogins(t *testing.T) {
	state := &localEnrollmentState{SubscriptionSeat: &seatPreference{Choice: "stored"}}
	claude, err := syncClaudeOAuthCredentials(AgentConfig{Name: "Claude Code"}, state, true)
	if err != nil || !claude.Unchanged {
		t.Fatal("Claude attempted to sync a different member")
	}
	codex, err := syncCodexOAuthCredentials(AgentConfig{Name: "Codex CLI"}, state, true)
	if err != nil || !codex.Unchanged {
		t.Fatal("Codex attempted to sync a different member")
	}
}

// protects: durable identity metadata is scoped / fails_when: two independent
// enrollments yield a linkable email fingerprint / no_claim: transport security.
func TestSeatIdentityScope(t *testing.T) {
	first, err := localSeatIdentity("login-a", "anthropic", "jane@example.com", "team")
	if err != nil {
		t.Fatal(err)
	}
	second, err := localSeatIdentity("login-b", "anthropic", "jane@example.com", "team")
	if err != nil || len(first) != 64 || first == second {
		t.Fatal("identity reused across enrollment scopes")
	}
}
