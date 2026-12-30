package cmd

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/testenv"
)

// lockedBuffer is a goroutine-safe writer for the hook's stderr.
type lockedBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (b *lockedBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}

func (b *lockedBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.String()
}

func captureWaitNoticeStderr(t *testing.T) *lockedBuffer {
	t.Helper()
	out := &lockedBuffer{}
	previous := permissionHookStderr
	permissionHookStderr = out
	t.Cleanup(func() { permissionHookStderr = previous })
	return out
}

func shortWaitNotice(t *testing.T) {
	t.Helper()
	previous := approvalWaitNoticeDelay
	approvalWaitNoticeDelay = 20 * time.Millisecond
	t.Cleanup(func() { approvalWaitNoticeDelay = previous })
}

// protects=filming defect 7, a held call says what waits, where and how long;
// fails_when=a held check prints nothing or omits the tool, link or timeout;
// no_claim=how Claude Code renders hook stderr.
func TestApprovalHookPrintsWaitingNotice(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	shortWaitNotice(t)
	stderr := captureWaitNoticeStderr(t)
	var mu sync.Mutex
	proposed := ""
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body permissionCheckRequest
		_ = json.NewDecoder(r.Body).Decode(&body)
		mu.Lock()
		proposed = body.ApprovalRequestID
		mu.Unlock()
		time.Sleep(150 * time.Millisecond)
		_ = json.NewEncoder(w).Encode(permissionCheckResponse{Decision: "allow", RequestID: body.ApprovalRequestID, DecidedBy: "Jane Doe"})
	}))
	defer server.Close()
	writeTestPermissionCredential(t, home, "claude-agent", permissionHookCredential{
		BaseURL: server.URL, Token: "agt_test", Source: permissionSourceClaudeCode, TimeoutSeconds: 300,
	})

	decision := resolvePermissionDecision(permissionSourceClaudeCode, []byte(`{"tool_name":"Skill","tool_input":{"skill":"release-notes"}}`), false)
	if decision.Behavior != "allow" {
		t.Fatalf("decision=%+v", decision)
	}
	mu.Lock()
	id := proposed
	mu.Unlock()
	got := stderr.String()
	for _, want := range []string{"Preloop: Skill is waiting for approval.", server.URL + "/console/approval/" + id, "stops waiting", "can still answer"} {
		if !strings.Contains(got, want) {
			t.Errorf("stderr %q missing %q", got, want)
		}
	}
}

// protects=quiet fast calls; fails_when=an immediate decision prints the
// waiting notice; no_claim=network latency.
func TestApprovalHookFastDecisionPrintsNoNotice(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	stderr := captureWaitNoticeStderr(t)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(permissionCheckResponse{Decision: "allow"})
	}))
	defer server.Close()
	writeTestPermissionCredential(t, home, "claude-agent", permissionHookCredential{
		BaseURL: server.URL, Token: "agt_test", Source: permissionSourceClaudeCode,
	})
	resolvePermissionDecision(permissionSourceClaudeCode, []byte(`{"tool_name":"Bash","tool_input":{"command":"ls"}}`), false)
	time.Sleep(50 * time.Millisecond)
	if strings.Contains(stderr.String(), "waiting for approval") {
		t.Fatalf("fast decision printed a notice: %q", stderr.String())
	}
}

// protects=filming defect 5, an extension denial points to Extensions;
// fails_when=the message sends the developer to Approvals, where no request
// exists, or drops the extension link; no_claim=other denials keep Approvals.
func TestExtensionDenialPointsToExtensions(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	link := "https://example.com/console/settings/compliance/extensions/claude_code/skill/release-notes"
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{"decision": "deny", "reason": "Blocked by Preloop: the skill 'release-notes' is Unapproved for this account.", "review_url": link})
	}))
	defer server.Close()
	writeTestPermissionCredential(t, home, "claude-agent", permissionHookCredential{
		BaseURL: server.URL, Token: "agt_test", Source: permissionSourceClaudeCode,
	})
	decision := resolvePermissionDecision(permissionSourceClaudeCode, []byte(`{"tool_name":"Skill","tool_input":{"skill":"release-notes"}}`), false)
	message, _ := renderHookDecision(permissionSourceClaudeCode, decision)["systemMessage"].(string)
	if strings.Contains(message, "Approvals") || !strings.Contains(message, "Console > Extensions ("+link+")") {
		t.Fatalf("systemMessage=%q", message)
	}

	plain := renderHookDecision(permissionSourceClaudeCode, hookDecision{Behavior: "deny", Reason: "Denied by a native rule."})
	if !strings.Contains(plain["systemMessage"].(string), "Console > Approvals") {
		t.Fatalf("native-rule denial lost its Approvals pointer: %v", plain)
	}
}
