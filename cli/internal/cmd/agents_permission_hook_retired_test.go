package cmd

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
)

// retiredHookServer answers every check the way handler does and installs a
// credential for source that points at it.
func retiredHookServer(t *testing.T, source string, handler http.HandlerFunc) {
	t.Helper()
	home := t.TempDir()
	testenv.SetHome(t, home)
	overrideManagedSettingsPath(t, filepath.Join(home, "absent.json"))
	server := httptest.NewServer(handler)
	t.Cleanup(server.Close)
	writeTestPermissionCredential(t, home, "agent", permissionHookCredential{
		BaseURL: server.URL, Token: "agt_synthetic", Source: source,
	})
}

func refuseCredential(detail string) http.HandlerFunc {
	return func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusUnauthorized)
		_ = json.NewEncoder(w).Encode(map[string]string{"detail": detail})
	}
}

func retiredEvent(session string) []byte {
	raw, _ := json.Marshal(map[string]interface{}{
		"session_id": session, "hook_event_name": "PreToolUse", "tool_name": "Bash",
		"tool_input": map[string]string{"command": "rm -rf /tmp/example"},
	})
	return raw
}

// A refused key is not an outage: the first call of a session names the cause
// and the command that removes the hook, later calls stay short, all refuse.
func TestRetiredCredentialExplainsItselfOncePerSession(t *testing.T) {
	for _, tc := range []struct{ source, detail, cause, command string }{
		{permissionSourceClaudeCode, "API key is inactive", "key is no longer active", `preloop agents offboard "Claude Code"`},
		{permissionSourceCodexCLI, "Managed agent is not active", "paused or removed", `preloop agents offboard "Codex CLI"`},
		{permissionSourceCursor, "Managed agent credential is invalid", "removed from Preloop", `preloop agents offboard "Cursor"`},
		{permissionSourceClaudeCode, "Invalid API key", "removed from Preloop", `preloop agents offboard "Claude Code"`},
		{permissionSourceClaudeCode, "API key has expired", "key has expired", `preloop agents offboard "Claude Code"`},
	} {
		t.Run(tc.source+"/"+tc.detail, func(t *testing.T) {
			retiredHookServer(t, tc.source, refuseCredential(tc.detail))
			first := resolvePermissionDecision(tc.source, retiredEvent("session-one"), true)
			second := resolvePermissionDecision(tc.source, retiredEvent("session-one"), true)
			other := resolvePermissionDecision(tc.source, retiredEvent("session-two"), true)
			for name, decision := range map[string]hookDecision{"first": first, "second": second, "other": other} {
				if decision.Behavior != "deny" {
					t.Errorf("%s call must still be refused, got %q", name, decision.Behavior)
				}
				if !strings.Contains(decision.Reason, tc.cause) {
					t.Errorf("%s reason lacks the cause %q: %s", name, tc.cause, decision.Reason)
				}
				if strings.Contains(decision.Reason, "could not reach") || strings.Contains(decision.Reason, "status 401") {
					t.Errorf("%s reason reads as an outage: %s", name, decision.Reason)
				}
			}
			if !strings.Contains(first.Reason, tc.command) || !strings.Contains(other.Reason, tc.command) {
				t.Errorf("the first call of a session must name %q:\n%s\n%s", tc.command, first.Reason, other.Reason)
			}
			if strings.Contains(second.Reason, "offboard") {
				t.Errorf("the notice was repeated: %s", second.Reason)
			}
		})
	}
}

// Without a session id the hook cannot tell whether it already said it.
func TestRetiredCredentialWithoutSessionAlwaysExplains(t *testing.T) {
	retiredHookServer(t, permissionSourceClaudeCode, refuseCredential("API key is inactive"))
	for range 2 {
		decision := resolvePermissionDecision(permissionSourceClaudeCode, retiredEvent(""), false)
		if decision.Behavior != "deny" || !strings.Contains(decision.Reason, "preloop agents offboard") {
			t.Fatalf("want the full notice, got %+v", decision)
		}
	}
}

// The Claude Code text must not send the user to Approvals: there is no
// request to review there.
func TestRetiredCredentialDoesNotPointAtApprovals(t *testing.T) {
	retiredHookServer(t, permissionSourceClaudeCode, refuseCredential("API key is inactive"))
	var out bytes.Buffer
	decision := resolvePermissionDecision(permissionSourceClaudeCode, retiredEvent("s"), false)
	if err := writeHookDecision(&out, permissionSourceClaudeCode, decision); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(out.String(), "Console > Approvals") || !strings.Contains(out.String(), "preloop agents offboard") {
		t.Fatalf("unexpected output: %s", out.String())
	}
}

// Any other 401 keeps today's message and an unknown body is never echoed.
func TestUnknownCredentialRefusalKeepsGenericReason(t *testing.T) {
	retiredHookServer(t, permissionSourceClaudeCode, refuseCredential("proxy login page text"))
	decision := resolvePermissionDecision(permissionSourceClaudeCode, retiredEvent("s"), true)
	if decision.Behavior != "deny" || !strings.Contains(decision.Reason, "status 401") ||
		strings.Contains(decision.Reason, "proxy login") {
		t.Fatalf("unexpected decision: %+v", decision)
	}
}

// A paused or removed agent whose gate is released says so once per session,
// with the real agent name in the command; every call still passes through.
func TestReleasedHookNoticeOncePerSession(t *testing.T) {
	retiredHookServer(t, permissionSourceClaudeCode, func(w http.ResponseWriter, _ *http.Request) {
		_ = json.NewEncoder(w).Encode(permissionCheckResponse{
			Decision: "allow", NativeHookReleased: true, ReasonCode: hookReleasedReasonCode,
			Reason: "This agent is removed in Preloop. Run `preloop agents offboard <agent>` to restore your configuration.",
		})
	})
	var stderr bytes.Buffer
	previous := permissionHookStderr
	permissionHookStderr = &stderr
	t.Cleanup(func() { permissionHookStderr = previous })
	first := resolvePermissionDecision(permissionSourceClaudeCode, retiredEvent("s"), false)
	second := resolvePermissionDecision(permissionSourceClaudeCode, retiredEvent("s"), false)
	if first.Behavior != hookBehaviorPass || second.Behavior != hookBehaviorPass {
		t.Fatalf("a released hook must pass: %q %q", first.Behavior, second.Behavior)
	}
	if !strings.Contains(first.SystemMessage, `preloop agents offboard "Claude Code"`) {
		t.Errorf("first notice lacks the command: %q", first.SystemMessage)
	}
	if second.SystemMessage != "" || strings.Count(stderr.String(), "\n") != 1 {
		t.Errorf("notice repeated: %q / %q", second.SystemMessage, stderr.String())
	}
}
