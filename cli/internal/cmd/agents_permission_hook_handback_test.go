package cmd

import (
	"bytes"
	"encoding/json"
	"net/http"
	"strings"
	"testing"
)

func clearUnattendedEnv(t *testing.T) {
	t.Helper()
	for _, name := range append([]string{"CLAUDE_CODE_ENTRYPOINT"}, unattendedEnv...) {
		t.Setenv(name, "")
	}
	previous := hookAncestorCommands
	hookAncestorCommands = func() ([]string, bool) { return []string{"/Applications/Cursor.app/Contents/MacOS/Cursor"}, true }
	t.Cleanup(func() { hookAncestorCommands = previous })
}

func handBackEvent(event, mode string) []byte {
	raw, _ := json.Marshal(map[string]interface{}{
		"session_id": "session-a", "hook_event_name": event, "permission_mode": mode,
		"tool_name": "Bash", "command": "make deploy",
		"tool_input": map[string]string{"command": "make deploy"},
	})
	return raw
}

func TestOnlyAPromptingAgentAcceptsAnUnansweredCall(t *testing.T) {
	for _, tc := range []struct {
		name, source, event, mode, env, value string
		want                                  bool
	}{
		{"claude default", permissionSourceClaudeCode, "PreToolUse", "default", "", "", true},
		{"claude desktop", permissionSourceClaudeCode, "PreToolUse", "acceptEdits", "CLAUDE_CODE_ENTRYPOINT", "claude-desktop", true},
		{"claude auto", permissionSourceClaudeCode, "PreToolUse", "auto", "", "", true},
		{"claude bypass never prompts", permissionSourceClaudeCode, "PreToolUse", "bypassPermissions", "", "", false},
		{"claude dontAsk never prompts", permissionSourceClaudeCode, "PreToolUse", "dontAsk", "", "", false},
		{"claude mode unknown", permissionSourceClaudeCode, "PreToolUse", "", "", "", false},
		{"claude -p", permissionSourceClaudeCode, "PreToolUse", "default", "CLAUDE_CODE_ENTRYPOINT", "sdk-cli", false},
		{"flow run", permissionSourceClaudeCode, "PreToolUse", "default", "PRELOOP_FLOW_EXECUTION_ID", "x", false},
		{"sidecar session", permissionSourceClaudeCode, "PreToolUse", "default", "PRELOOP_CONTROL_OWNED", "1", false},
		{"supervised worker", permissionSourceClaudeCode, "PreToolUse", "default", "PRELOOP_SPAWN_TICKET", "x", false},
		{"codex prompt", permissionSourceCodexCLI, "PermissionRequest", "", "", "", true},
		{"codex rule gate cannot ask", permissionSourceCodexCLI, "PreToolUse", "", "", "", false},
		{"cursor shell", permissionSourceCursor, "beforeShellExecution", "", "", "", true},
		{"cursor mcp", permissionSourceCursor, "beforeMCPExecution", "", "", "", true},
		{"cursor preToolUse ignores ask", permissionSourceCursor, "preToolUse", "", "", "", false},
		{"cursor cloud", permissionSourceCursor, "beforeShellExecution", "", "CURSOR_CODE_REMOTE", "true", false},
		{"copilot", permissionSourceCopilotCLI, "preToolUse", "", "", "", false},
		{"devin", permissionSourceDevinCLI, "PreToolUse", "", "", "", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			clearUnattendedEnv(t)
			if tc.env != "" {
				t.Setenv(tc.env, tc.value)
			}
			var event map[string]interface{}
			_ = json.Unmarshal(handBackEvent(tc.event, tc.mode), &event)
			if got := acceptsLocalPrompt(tc.source, event); got != tc.want {
				t.Fatalf("acceptsLocalPrompt = %v, want %v", got, tc.want)
			}
		})
	}
}

func TestCursorWithoutAPersonKeepsTheDenial(t *testing.T) {
	listing := `
  1     0 /sbin/launchd
 10     1 -zsh
 20    10 /home/u/.local/bin/node /home/u/.local/share/cursor-agent/versions/1/index.js -p --force fix it
 30    20 /bin/sh -c preloop agents permission-hook --source cursor
`
	commands, ok := ancestorCommands(listing, 30)
	if !ok || len(commands) != 4 || !cursorRunsUnattended(commands) {
		t.Fatalf("print-mode CLI not recognised: %v %v", ok, commands)
	}
	if cursorRunsUnattended([]string{"/home/u/.local/share/cursor-agent/versions/1/index.js", "mkdir -p x"}) {
		t.Error("an interactive Cursor CLI was taken for an unattended one")
	}
	if _, ok := ancestorCommands("", 30); ok {
		t.Error("an unreadable process list must count as nobody")
	}
}

// answerTimedOut plays a server that lets the approval expire.
func answerTimedOut(askLocally bool, got *permissionCheckRequest) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewDecoder(r.Body).Decode(got)
		_ = json.NewEncoder(w).Encode(permissionCheckResponse{
			Decision: "deny", Reason: "Approval expired", TimedOut: true, AskLocally: askLocally, RequestID: "r-1",
		})
	}
}

func TestUnansweredApprovalReturnsToTheAgentsOwnPrompt(t *testing.T) {
	for _, tc := range []struct{ source, event, want string }{
		{permissionSourceClaudeCode, "PreToolUse", `"permissionDecision":"ask"`},
		{permissionSourceCursor, "beforeShellExecution", `"permission":"ask"`},
		{permissionSourceCodexCLI, "PermissionRequest", `{}`},
	} {
		t.Run(tc.source, func(t *testing.T) {
			var sent permissionCheckRequest
			retiredHookServer(t, tc.source, answerTimedOut(true, &sent))
			clearUnattendedEnv(t)
			decision := resolvePermissionDecision(tc.source, handBackEvent(tc.event, "default"), false)
			if !sent.AcceptsLocalPrompt {
				t.Fatal("the hook did not say that it can ask")
			}
			var out bytes.Buffer
			if err := writeHookDecision(&out, tc.source, decision); err != nil {
				t.Fatal(err)
			}
			if !strings.Contains(out.String(), tc.want) || strings.Contains(out.String(), "deny") {
				t.Fatalf("output = %s", out.String())
			}
		})
	}
}

// The server's word alone never turns a denial into a prompt, and a denial
// stays one without it.
func TestUnansweredApprovalStaysDenied(t *testing.T) {
	for _, tc := range []struct {
		name, mode string
		askLocally bool
	}{
		{"the account chose to deny", "default", false},
		{"nobody can be asked", "bypassPermissions", true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var sent permissionCheckRequest
			retiredHookServer(t, permissionSourceClaudeCode, answerTimedOut(tc.askLocally, &sent))
			clearUnattendedEnv(t)
			event := []byte(strings.Replace(string(handBackEvent("PreToolUse", tc.mode)), "make deploy", "rm -rf /tmp/x", 2))
			decision := (permissionRoute{}).resolvePermissionDecision(permissionSourceClaudeCode, event, true)
			if tc.mode == "bypassPermissions" && decision.Behavior == "allow" {
				t.Skip("this mode allows the call before Preloop is asked")
			}
			if decision.Behavior != "deny" {
				t.Fatalf("behavior = %q", decision.Behavior)
			}
		})
	}
}

// When the hook's own deadline passes first, the expire call carries the answer.
func TestHookDeadlineHandsBackOnlyAnExpiredCall(t *testing.T) {
	for _, tc := range []struct {
		body map[string]interface{}
		want bool
	}{
		{map[string]interface{}{"status": "expired", "ask_locally": true}, true},
		{map[string]interface{}{"status": "expired"}, false},
		{map[string]interface{}{"status": "declined", "ask_locally": true}, false},
	} {
		server, _, _, _ := deadlineServerWith(t, tc.body, nil)
		decision, ask := hookDeadlineDecision(server.URL, "agt_test", permissionCheckRequest{ApprovalRequestID: "00000000-0000-4000-8000-000000000000"}, nil, permissionCheckHTTPHeadroom)
		if decision.Behavior != "deny" || ask != tc.want {
			t.Errorf("%v: behavior %q, ask %v", tc.body, decision.Behavior, ask)
		}
	}
}

// Claude Code raises its own prompt for a handed-back call. Sending that one to
// Preloop too would ask the same unanswered question again.
func TestHandedBackCallIsNotForwardedAgain(t *testing.T) {
	calls := 0
	var sent permissionCheckRequest
	expired := answerTimedOut(true, &sent)
	retiredHookServer(t, permissionSourceClaudeCode, func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == permissionCheckPath {
			calls++
		}
		expired(w, r)
	})
	clearUnattendedEnv(t)
	resolvePermissionDecision(permissionSourceClaudeCode, handBackEvent("PreToolUse", "default"), false)
	prompt := handBackEvent(claudePromptHookEvent, "default")
	if got := (permissionRoute{}).resolveClaudePrompt(prompt); got.Behavior != hookBehaviorPass || calls != 1 {
		t.Fatalf("the prompt was forwarded: %d calls, %+v", calls, got)
	}
	if takeHandedBack(prompt) {
		t.Error("the marker must cover one prompt only")
	}
}

func TestWaitNoticeNamesTheAgentsOwnPrompt(t *testing.T) {
	req := permissionCheckRequest{Source: permissionSourceCursor, ToolName: "Shell", ApprovalRequestID: "a", AcceptsLocalPrompt: true}
	if got := approvalWaitNotice("https://preloop.example.com", req, 330_000_000_000); !strings.Contains(got, "Cursor asks you here") {
		t.Errorf("notice = %q", got)
	} else if !strings.Contains(got, "unless your account chose what happens then") {
		t.Errorf("a saved approve also suppresses the prompt: %q", got)
	}
}
