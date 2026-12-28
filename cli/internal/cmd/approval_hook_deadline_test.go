package cmd

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/config"
	"github.com/preloop/preloop/cli/internal/testenv"
)

func TestApprovalHookDeadlineBelowHostTimeout(t *testing.T) {
	sources := []string{
		permissionSourceClaudeCode, permissionSourceCodexCLI, permissionSourceCursor,
		permissionSourceCopilotCLI, permissionSourceDevinCLI,
	}
	for _, source := range sources {
		for _, configured := range []int{0, 30, 300, 540, 600, 1800, 86400, 90000} {
			deadline := permissionCheckTimeoutFor(permissionHookCredential{Source: source, TimeoutSeconds: configured})
			host := time.Duration(approvalHookHostTimeoutSeconds(source, configured)) * time.Second
			if deadline >= host {
				t.Errorf("%s/%d: hook deadline %s not below host timeout %s", source, configured, deadline, host)
			}
			if source == permissionSourceClaudeCode && host > claudeCodeHookHostTimeoutCapSeconds*time.Second {
				t.Errorf("%s/%d: host timeout %s above Claude Code's 600 s default", source, configured, host)
			}
		}
	}
}

// deadlineServer holds permission-check past the hook's deadline and records
// the expire call.
func deadlineServer(t *testing.T, expireStatus string) (*httptest.Server, *string, *string, *sync.Mutex) {
	return deadlineServerWith(t, map[string]interface{}{"approval_request_id": "x", "status": expireStatus}, nil)
}

func deadlineServerWith(t *testing.T, expireBody map[string]interface{}, gotWaited *float64) (*httptest.Server, *string, *string, *sync.Mutex) {
	t.Helper()
	var mu sync.Mutex
	var proposedID, expiredPath string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path == permissionCheckPath:
			var body permissionCheckRequest
			_ = json.NewDecoder(r.Body).Decode(&body)
			mu.Lock()
			proposedID = body.ApprovalRequestID
			mu.Unlock()
			select {
			case <-r.Context().Done():
			case <-time.After(2 * time.Second):
			}
		case strings.HasSuffix(r.URL.Path, "/expire"):
			var body map[string]interface{}
			_ = json.NewDecoder(r.Body).Decode(&body)
			mu.Lock()
			expiredPath = r.URL.Path
			if gotWaited != nil {
				*gotWaited, _ = body["waited_seconds"].(float64)
			}
			mu.Unlock()
			_ = json.NewEncoder(w).Encode(expireBody)
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(server.Close)
	return server, &proposedID, &expiredPath, &mu
}

func shortHookDeadline(t *testing.T) {
	t.Helper()
	previous := permissionHookDeadline
	permissionHookDeadline = func(permissionHookCredential) time.Duration { return 150 * time.Millisecond }
	t.Cleanup(func() { permissionHookDeadline = previous })
}

func TestApprovalHookExpiresServerApprovalOnDeadline(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	shortHookDeadline(t)
	server, proposedID, expiredPath, mu := deadlineServer(t, "expired")
	writeTestPermissionCredential(t, home, "codex-agent", permissionHookCredential{
		BaseURL: server.URL, Token: "agt_test", Source: permissionSourceCodexCLI,
	})

	decision := resolvePermissionDecision(permissionSourceCodexCLI, []byte(`{"tool_name":"Bash","tool_input":{"command":"ls"}}`), false)

	mu.Lock()
	defer mu.Unlock()
	if decision.Behavior != "deny" {
		t.Fatalf("decision=%+v, want deny", decision)
	}
	if len(*proposedID) != 36 {
		t.Fatalf("hook did not propose an approval id: %q", *proposedID)
	}
	if *expiredPath != "/api/v1/approvals/"+*proposedID+"/expire" {
		t.Fatalf("expire path=%q, want the proposed id %q", *expiredPath, *proposedID)
	}
}

func TestApprovalHookDenyReasonNamesTimeoutNotTransport(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	shortHookDeadline(t)
	server, proposedID, _, mu := deadlineServer(t, "expired")
	writeTestPermissionCredential(t, home, "codex-agent", permissionHookCredential{
		BaseURL: server.URL, Token: "agt_test", Source: permissionSourceCodexCLI,
	})

	decision := resolvePermissionDecision(permissionSourceCodexCLI, []byte(`{"tool_name":"Bash","tool_input":{"command":"ls"}}`), false)

	mu.Lock()
	id := *proposedID
	mu.Unlock()
	if strings.Contains(decision.Reason, "could not reach") {
		t.Fatalf("deadline reported as a transport failure: %q", decision.Reason)
	}
	for _, want := range []string{"Preloop approval " + id[:8], "was not answered within 1 min", server.URL + "/console/approval/" + id} {
		if !strings.Contains(decision.Reason, want) {
			t.Errorf("reason %q missing %q", decision.Reason, want)
		}
	}

	// A real transport failure still says so.
	server.Close()
	failed := resolvePermissionDecision(permissionSourceCodexCLI, []byte(`{"tool_name":"Bash","tool_input":{"command":"ls"}}`), false)
	if failed.Behavior != "deny" || !strings.Contains(failed.Reason, "could not reach") {
		t.Errorf("transport failure=%+v, want could-not-reach deny", failed)
	}
}

func TestApprovalHookSystemMessageNamesApprover(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	responses := []permissionCheckResponse{
		{Decision: "allow", Reason: "", RequestID: "r1", DecidedBy: "jane"},
		{Decision: "deny", Reason: "not on main", RequestID: "r2", DecidedBy: "jane"},
	}
	var mu sync.Mutex
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		next := responses[0]
		responses = responses[1:]
		mu.Unlock()
		_ = json.NewEncoder(w).Encode(next)
	}))
	defer server.Close()
	writeTestPermissionCredential(t, home, "claude-agent", permissionHookCredential{
		BaseURL: server.URL, Token: "agt_test", Source: permissionSourceClaudeCode,
	})
	raw := []byte(`{"tool_name":"Bash","tool_input":{"command":"ls"}}`)

	approved := resolvePermissionDecision(permissionSourceClaudeCode, raw, false)
	if approved.SystemMessage != "Approved in Preloop by jane" {
		t.Errorf("approved systemMessage=%q", approved.SystemMessage)
	}
	rendered := renderHookDecision(permissionSourceClaudeCode, approved)
	if rendered["systemMessage"] != "Approved in Preloop by jane" {
		t.Errorf("Claude payload missing systemMessage: %v", rendered)
	}

	denied := resolvePermissionDecision(permissionSourceClaudeCode, raw, false)
	if denied.SystemMessage != "Denied in Preloop by jane: not on main" {
		t.Errorf("denied systemMessage=%q", denied.SystemMessage)
	}
	codex := renderHookDecision(permissionSourceCodexCLI, denied)
	if codex["systemMessage"] != "Denied in Preloop by jane: not on main" {
		t.Errorf("Codex payload missing systemMessage: %v", codex)
	}
}

func TestApprovalHookEntriesCarryConsoleLink(t *testing.T) {
	for _, tc := range []struct {
		name, source, baseURL, wantBase string
		events                          []string
	}{
		{"Claude Code", permissionSourceClaudeCode, " https://example.com/ ", "https://example.com", []string{"PreToolUse"}},
		{"Codex CLI", permissionSourceCodexCLI, "", config.DefaultAPIURL, []string{"PreToolUse", "PermissionRequest"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			home := t.TempDir()
			testenv.SetHome(t, home)
			agent := AgentConfig{Name: tc.name, ConfigPath: filepath.Join(home, "config.json")}
			if err := installApprovalHooks(agent, tc.baseURL, "agt_synthetic", nil); err != nil {
				t.Fatal(err)
			}
			path, _ := approvalHookConfigPath(tc.source)
			doc := readJSONDoc(t, path)
			for _, event := range tc.events {
				entry := doc["hooks"].(map[string]interface{})[event].([]interface{})[0].(map[string]interface{})
				inner := entry["hooks"].([]interface{})[0].(map[string]interface{})
				if inner["statusMessage"] != "Waiting for approval in Preloop: "+tc.wantBase+"/console/approvals" {
					t.Errorf("%s statusMessage=%v", event, inner["statusMessage"])
				}
			}
		})
	}
}

func TestApprovalHookDeadlineHonoursDecisionThatLandedFirst(t *testing.T) {
	for _, tc := range []struct {
		status, behavior, message string
	}{
		{"approved", "allow", "Approved in Preloop by jane"},
		{"declined", "deny", "Denied in Preloop by jane: not on main"},
	} {
		t.Run(tc.status, func(t *testing.T) {
			home := t.TempDir()
			testenv.SetHome(t, home)
			shortHookDeadline(t)
			comment := ""
			if tc.status == "declined" {
				comment = "not on main"
			}
			server, _, _, _ := deadlineServerWith(t, map[string]interface{}{
				"approval_request_id": "x", "status": tc.status,
				"approver_comment": comment, "decided_by": "jane",
			}, nil)
			writeTestPermissionCredential(t, home, "codex-agent", permissionHookCredential{
				BaseURL: server.URL, Token: "agt_test", Source: permissionSourceCodexCLI,
			})
			decision := resolvePermissionDecision(permissionSourceCodexCLI, []byte(`{"tool_name":"Bash","tool_input":{"command":"ls"}}`), false)
			if decision.Behavior != tc.behavior || decision.SystemMessage != tc.message {
				t.Fatalf("decision=%+v", decision)
			}
			if strings.Contains(decision.Reason, "not answered") {
				t.Errorf("answered approval reported as a timeout: %q", decision.Reason)
			}
		})
	}
}

func TestApprovalHookExpireSendsWaitBudgetWithinServerBound(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	previous := permissionHookDeadline
	// The default 24 h budget plus HTTP headroom; the deadline fires at once.
	permissionHookDeadline = func(permissionHookCredential) time.Duration { return 150 * time.Millisecond }
	t.Cleanup(func() { permissionHookDeadline = previous })
	var waited float64
	server, _, _, mu := deadlineServerWith(t, map[string]interface{}{"status": "expired"}, &waited)
	decision, _ := hookDeadlineDecision(server.URL, "agt_test", permissionCheckRequest{ApprovalRequestID: "00000000-0000-4000-8000-000000000000"}, nil,
		time.Duration(maxApprovalWorkflowTimeoutSeconds)*time.Second+permissionCheckHTTPHeadroom)
	mu.Lock()
	defer mu.Unlock()
	if waited != float64(maxApprovalWorkflowTimeoutSeconds) {
		t.Errorf("waited_seconds=%v, want the %d s budget", waited, maxApprovalWorkflowTimeoutSeconds)
	}
	if decision.Behavior != "deny" {
		t.Errorf("decision=%+v", decision)
	}
}

func TestNativeHooksHonorTimeoutApprovalBeforeHostDeadline(t *testing.T) {
	for _, tc := range []struct {
		source, event string
		budget, host  int
	}{
		{permissionSourceClaudeCode, "PreToolUse", 570, 600},
		{permissionSourceCodexCLI, "PermissionRequest", 86400, 86430},
	} {
		t.Run(tc.source, func(t *testing.T) {
			home := t.TempDir()
			testenv.SetHome(t, home)
			shortHookDeadline(t)
			if got := approvalHookWaitBudgetSeconds(tc.source, 86400); got != tc.budget {
				t.Errorf("decision budget = %d, want %d", got, tc.budget)
			}
			if got := approvalHookHostTimeoutSeconds(tc.source, 86400); got != tc.host {
				t.Errorf("host budget = %d, want %d", got, tc.host)
			}
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path != permissionCheckPath {
					t.Errorf("hook called unexpected path %s", r.URL.Path)
					http.NotFound(w, r)
					return
				}
				time.Sleep(25 * time.Millisecond)
				_ = json.NewEncoder(w).Encode(permissionCheckResponse{
					Decision: "allow", RequestID: "timeout-request",
					DecidedBy: "Preloop (approval timeout)",
					ApprovalOutcome: &approvalOutcome{
						RequestID: "timeout-request", Required: true, Status: "approved",
						AutoApprovedReason: "timeout",
					},
				})
			}))
			defer server.Close()
			writeTestPermissionCredential(t, home, tc.source, permissionHookCredential{
				BaseURL: server.URL, Token: "agt_test", Source: tc.source,
			})
			raw := []byte(`{"hook_event_name":"` + tc.event + `","tool_name":"Bash","tool_input":{"command":"git restore example.txt"}}`)
			decision := resolvePermissionDecision(tc.source, raw, false)
			if decision.Behavior != "allow" || decision.ApprovalOutcome == nil ||
				decision.ApprovalOutcome.AutoApprovedReason != "timeout" {
				t.Fatalf("hook discarded timeout approval: %+v", decision)
			}
		})
	}
}
