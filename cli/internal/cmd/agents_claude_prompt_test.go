package cmd

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"os/signal"
	"path/filepath"
	"reflect"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/testenv"
	"github.com/spf13/cobra"
)

const claudePromptEvent = `{"hook_event_name":"PermissionRequest","session_id":"session-a","permission_mode":"bypassPermissions","tool_name":"Bash","tool_input":{"command":"cd logs; rm old/*","description":"Clear old logs"},"permission_suggestions":[{"type":"addRules","behavior":"allow"}]}`

// promptServer answers permission-check with respond and records the bodies
// and every expire call.
type promptServer struct {
	*httptest.Server
	mu      sync.Mutex
	posted  []map[string]interface{}
	expired []string
	// closed holds the tool use ids the expire calls named.
	closed []interface{}
}

func newPromptServer(t *testing.T, respond http.HandlerFunc) *promptServer {
	t.Helper()
	s := &promptServer{}
	s.Server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path == permissionCheckPath:
			var body map[string]interface{}
			_ = json.NewDecoder(r.Body).Decode(&body)
			s.mu.Lock()
			s.posted = append(s.posted, body)
			s.mu.Unlock()
			respond(w, r)
		case strings.HasSuffix(r.URL.Path, "/expire"):
			s.mu.Lock()
			var body map[string]interface{}
			_ = json.NewDecoder(r.Body).Decode(&body)
			s.expired = append(s.expired, r.URL.Path)
			s.closed = append(s.closed, body["tool_use_id"])
			s.mu.Unlock()
			_ = json.NewEncoder(w).Encode(map[string]string{"status": "expired"})
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(s.Close)
	return s
}

func (s *promptServer) calls() ([]map[string]interface{}, []string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return append([]map[string]interface{}(nil), s.posted...), append([]string(nil), s.expired...)
}

func respondJSON(body string) http.HandlerFunc {
	return func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write([]byte(body)) }
}

func claudePromptHome(t *testing.T, baseURL string) string {
	t.Helper()
	home := t.TempDir()
	testenv.SetHome(t, home)
	for _, key := range []string{"CLAUDE_CODE_ENTRYPOINT", "PRELOOP_FLOW_EXECUTION_ID", "PRELOOP_FLOW_CREDENTIAL_REQUIRED", "CURSOR_AGENT", "CURSOR_VERSION", "CURSOR_PROJECT_DIR", "CURSOR_TRACE_ID", "CURSOR_CONVERSATION_ID"} {
		t.Setenv(key, "")
	}
	if baseURL != "" {
		writeTestPermissionCredential(t, home, "agent", permissionHookCredential{BaseURL: baseURL, Token: "agt_synthetic", Source: permissionSourceClaudeCode})
	}
	return home
}

func invokeClaudeHook(t *testing.T, event, raw string, failOpen bool) map[string]interface{} {
	t.Helper()
	cmd := &cobra.Command{}
	cmd.Flags().String("source", permissionSourceClaudeCode, "")
	cmd.Flags().String("hook-event", event, "")
	cmd.Flags().Bool("fail-open", failOpen, "")
	cmd.SetIn(bytes.NewBufferString(raw))
	var out bytes.Buffer
	cmd.SetOut(&out)
	if err := runAgentsPermissionHook(cmd, nil); err != nil {
		t.Fatal(err)
	}
	var result map[string]interface{}
	if err := json.Unmarshal(out.Bytes(), &result); err != nil {
		t.Fatalf("invalid JSON %q: %v", out.String(), err)
	}
	return result
}

func outcomeJSON(status, by, automatic string) string {
	extra := ""
	if automatic != "" {
		extra = `,"auto_approved_reason":"` + automatic + `"`
	}
	return `"request_id":"r1","approval_outcome":{"required":true,"request_id":"r1","status":"` + status + `","decided_by":"` + by + `"` + extra + `}`
}

// Only a person's answer, or an explicit deny, may answer Claude Code's own
// prompt. Everything else leaves the local prompt in charge.
func TestClaudePromptDecisionSchema(t *testing.T) {
	allow := map[string]interface{}{"behavior": "allow"}
	for _, tc := range []struct {
		name, response string
		want           map[string]interface{}
	}{
		{"person approved", `{"decision":"allow","reason":"","decided_by":"jane",` + outcomeJSON("approved", "jane", "") + `}`, allow},
		{"person declined", `{"decision":"deny","reason":"not now","decided_by":"jane",` + outcomeJSON("declined", "jane", "") + `}`, map[string]interface{}{"behavior": "deny", "message": "not now"}},
		{"still waiting", `{"decision":"deny","reason_code":"approval_pending","request_id":"r1","reason":"Still waiting for a person."}`, map[string]interface{}{"behavior": "deny", "message": "Still waiting for a person."}},
		{"deny rule", `{"decision":"deny","reason":"No deletes"}`, map[string]interface{}{"behavior": "deny", "message": "No deletes"}},
		{"allow rule", `{"decision":"allow","reason":"Allow shell"}`, nil},
		{"remembered approval or approvals off", `{"decision":"allow","reason":"","request_id":"r1","decided_by":"policy"}`, nil},
		{"AI review", `{"decision":"allow","reason":"","decided_by":"AI review",` + outcomeJSON("approved", "AI review", "") + `}`, nil},
		{"approved by timeout", `{"decision":"allow","reason":"",` + outcomeJSON("approved", "Preloop (approval timeout)", "timeout") + `}`, nil},
		{"the setting let a rule answer", `{"decision":"allow","reason":"Allowed by your rule: Clean","prompt_answered_by":"rule"}`, allow},
		{"the setting let the AI review answer", `{"decision":"allow","reason":"Fine","decided_by":"AI review","prompt_answered_by":"ai_review",` + outcomeJSON("approved", "AI review", "") + `}`, allow},
		{"the setting approves automatically", `{"decision":"allow","reason":"","request_id":"r1","decided_by":"policy","prompt_answered_by":"auto_approve"}`, allow},
		{"an answer this CLI does not know", `{"decision":"allow","reason":"","prompt_answered_by":"someone_else"}`, nil},
		{"text that only reads like it", `{"decision":"allow","reason":"Approved automatically","reason_code":"auto_approve","decided_by":"rule"}`, nil},
		{"named answer on a released call", `{"decision":"allow","native_hook_released":true,"prompt_answered_by":"auto_approve"}`, nil},
		{"named answer on a refusal without an approver", `{"decision":"deny","request_id":"r1","reason":"x","prompt_answered_by":"auto_approve"}`, nil},
		{"left to the terminal for an older CLI", `{"decision":"allow","native_hook_released":true,"reason":"Run preloop update","reason_code":"claude_code_prompts_old_cli"}`, nil},
		{"unidentified approver", `{"decision":"allow","reason":"",` + outcomeJSON("approved", "Unknown approver", "") + `}`, nil},
		{"declined by AI", `{"decision":"deny","reason":"Looks risky",` + outcomeJSON("declined", "AI review", "") + `}`, nil},
		{"expired", `{"decision":"deny","reason":"Approval expired","timed_out":true,` + outcomeJSON("expired", "", "") + `}`, nil},
		{"cancelled", `{"decision":"deny","reason":"Approval cancelled",` + outcomeJSON("cancelled", "", "") + `}`, nil},
		{"no approval route", `{"decision":"allow","native_hook_released":true,"reason":"No approval route"}`, nil},
		{"required route missing", `{"decision":"deny","reason":"Required approval route is unavailable","reason_code":"approval_unavailable"}`, nil},
		{"parked", `{"decision":"deny","parked":true,"reason":"parked","request_id":"r1"}`, nil},
	} {
		t.Run(tc.name, func(t *testing.T) {
			server := newPromptServer(t, respondJSON(tc.response))
			claudePromptHome(t, server.URL)
			out := invokeClaudeHook(t, "PermissionRequest", claudePromptEvent, true)
			if tc.want == nil {
				if _, present := out["hookSpecificOutput"]; present {
					t.Fatalf("must leave the local prompt in charge: %v", out)
				}
				return
			}
			// A person's denial also carries the approval outcome for the model.
			if spec, _ := out["hookSpecificOutput"].(map[string]interface{}); spec != nil {
				inner := spec["decision"].(map[string]interface{})
				if message, ok := inner["message"].(string); ok {
					inner["message"], _, _ = strings.Cut(message, "\n\nPreloop approval outcome:")
				}
			}
			want := map[string]interface{}{"hookEventName": "PermissionRequest", "decision": tc.want}
			if !reflect.DeepEqual(out["hookSpecificOutput"], want) {
				t.Fatalf("got %v, want %v", out["hookSpecificOutput"], want)
			}
		})
	}
}

func TestClaudePromptFailuresLeaveLocalPrompt(t *testing.T) {
	status := func(code int) http.HandlerFunc {
		return func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(code) }
	}
	for _, tc := range []struct {
		name    string
		respond http.HandlerFunc
	}{
		{"signed out", status(401)}, {"forbidden", status(403)}, {"server error", status(503)},
		{"broken body", respondJSON(`{"decision":`)}, {"unknown decision", respondJSON(`{"decision":"maybe"}`)},
	} {
		t.Run(tc.name, func(t *testing.T) {
			server := newPromptServer(t, tc.respond)
			claudePromptHome(t, server.URL)
			if out := invokeClaudeHook(t, "PermissionRequest", claudePromptEvent, true); out["hookSpecificOutput"] != nil {
				t.Fatalf("a failure must not decide: %v", out)
			}
			if _, expired := server.calls(); len(expired) != 1 {
				t.Errorf("an approval nobody waits for must be closed, expire calls=%v", expired)
			}
		})
	}
	t.Run("server down", func(t *testing.T) {
		server := newPromptServer(t, respondJSON(`{}`))
		server.Close()
		claudePromptHome(t, server.URL)
		if out := invokeClaudeHook(t, "PermissionRequest", claudePromptEvent, true); out["hookSpecificOutput"] != nil {
			t.Fatalf("decided: %v", out)
		}
	})
	t.Run("not onboarded", func(t *testing.T) {
		claudePromptHome(t, "")
		if out := invokeClaudeHook(t, "PermissionRequest", claudePromptEvent, true); out["hookSpecificOutput"] != nil {
			t.Fatalf("decided: %v", out)
		}
	})
	for name, raw := range map[string]string{
		"not JSON": `{`, "null": `null`, "no tool": `{"hook_event_name":"PermissionRequest"}`,
		"other event": strings.Replace(claudePromptEvent, "PermissionRequest", "PreToolUse", 1),
	} {
		t.Run(name, func(t *testing.T) {
			server := newPromptServer(t, respondJSON(`{"decision":"deny","reason":"x"}`))
			claudePromptHome(t, server.URL)
			if out := invokeClaudeHook(t, "PermissionRequest", raw, false); out["hookSpecificOutput"] != nil {
				t.Fatalf("decided: %v", out)
			}
			if posted, _ := server.calls(); len(posted) != 0 {
				t.Errorf("unexpected request %v", posted)
			}
		})
	}
}

func TestClaudePromptNoAnswerInTime(t *testing.T) {
	previous := claudePromptWait
	claudePromptWait = 150 * time.Millisecond
	t.Cleanup(func() { claudePromptWait = previous })
	server := newPromptServer(t, func(_ http.ResponseWriter, r *http.Request) { <-r.Context().Done() })
	claudePromptHome(t, server.URL)
	out := invokeClaudeHook(t, "PermissionRequest", claudePromptEvent, false)
	if out["hookSpecificOutput"] != nil {
		t.Fatalf("no answer must not decide: %v", out)
	}
	if _, expired := server.calls(); len(expired) != 1 {
		t.Errorf("expire calls=%v", expired)
	}
}

func TestClaudePromptRequestAsksAPerson(t *testing.T) {
	server := newPromptServer(t, respondJSON(`{"decision":"allow","reason":""}`))
	home := claudePromptHome(t, server.URL)
	// A local allow rule already satisfied PreToolUse and must not be claimed here.
	settings := filepath.Join(home, ".claude", "settings.json")
	_ = os.MkdirAll(filepath.Dir(settings), 0o700)
	_ = os.WriteFile(settings, []byte(`{"permissions":{"allow":["Bash"]}}`), 0o600)
	raw := strings.Replace(claudePromptEvent, `"permission_mode"`, `"agent_id":"a1","agent_type":"general-purpose","permission_mode"`, 1)
	// The event name alone selects the prompt path too.
	out := invokeClaudeHook(t, "", raw, false)
	if out["hookSpecificOutput"] != nil {
		t.Fatalf("decided: %v", out)
	}
	posted, _ := server.calls()
	if len(posted) != 1 {
		t.Fatalf("POSTs=%d", len(posted))
	}
	body := posted[0]
	if body["accepts_prompt_answers"] != true {
		t.Errorf("the server must know what this CLI reads: %v", body)
	}
	if body["client_decision"] != "ask" || body["hook_event_name"] != "PermissionRequest" || body["session_id"] != "session-a" || body["tool_name"] != "Bash" {
		t.Errorf("request=%v", body)
	}
	if input, _ := body["tool_input"].(map[string]interface{}); input["command"] != "cd logs; rm old/*" {
		t.Errorf("the whole command must be shown: %v", input)
	}
	reason, _ := body["agent_reasoning"].(string)
	for _, want := range []string{"Claude Code asked for confirmation", "general-purpose subagent", "Clear old logs"} {
		if !strings.Contains(reason, want) {
			t.Errorf("reason %q lacks %q", reason, want)
		}
	}
	if strings.Contains(string(mustJSON(t, body)), "permission_suggestions") {
		t.Error("suggestions must not be forwarded")
	}
}

func mustJSON(t *testing.T, v interface{}) []byte {
	t.Helper()
	data, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	return data
}

// Questions, plans, Preloop's own tools and runs without a local prompt keep
// today's path: no request, no decision, no wait.
func TestClaudePromptIsNotAskedWhereItCannotHelp(t *testing.T) {
	tool := func(name string) string {
		return `{"hook_event_name":"PermissionRequest","tool_name":"` + name + `","tool_input":{}}`
	}
	for _, tc := range []struct{ name, raw, env, value string }{
		{"question", tool("AskUserQuestion"), "", ""},
		{"plan", tool("ExitPlanMode"), "", ""},
		{"Preloop tool", tool("mcp__preloop__ask_user"), "", ""},
		{"claude -p", claudePromptEvent, "CLAUDE_CODE_ENTRYPOINT", "sdk-cli"},
		{"Agent SDK", claudePromptEvent, "CLAUDE_CODE_ENTRYPOINT", "sdk-ts"},
		{"flow execution", claudePromptEvent, "PRELOOP_FLOW_EXECUTION_ID", "6f1f7f0e-1111-4222-8333-444455556666"},
		{"flow credential", claudePromptEvent, "PRELOOP_FLOW_CREDENTIAL_REQUIRED", "1"},
		{"Cursor", claudePromptEvent, "CURSOR_AGENT", "1"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			server := newPromptServer(t, respondJSON(`{"decision":"deny","reason":"x"}`))
			claudePromptHome(t, server.URL)
			if tc.env != "" {
				t.Setenv(tc.env, tc.value)
			}
			if out := invokeClaudeHook(t, "PermissionRequest", tc.raw, false); len(out) != 0 {
				t.Errorf("want {}, got %v", out)
			}
			if posted, _ := server.calls(); len(posted) != 0 {
				t.Errorf("unexpected request %v", posted)
			}
		})
	}
}

// A question still reaches Preloop through PreToolUse exactly as before.
func TestClaudeQuestionKeepsPreToolUsePath(t *testing.T) {
	server := newPromptServer(t, respondJSON(`{"decision":"allow","reason":""}`))
	claudePromptHome(t, server.URL)
	raw := `{"hook_event_name":"PreToolUse","tool_name":"AskUserQuestion","tool_input":{"questions":[]}}`
	out := invokeClaudeHook(t, "", raw, false)
	spec, _ := out["hookSpecificOutput"].(map[string]interface{})
	if spec["hookEventName"] != "PreToolUse" || spec["permissionDecision"] != "allow" {
		t.Errorf("PreToolUse changed: %v", out)
	}
	if posted, _ := server.calls(); len(posted) != 1 {
		t.Errorf("POSTs=%d", len(posted))
	}
}

// PreToolUse approved this call; Claude Code's own warning is a second question.
func TestClaudePromptAsksAgainAfterPreToolUseApproval(t *testing.T) {
	server := newPromptServer(t, respondJSON(`{"decision":"allow","reason":"","decided_by":"jane",`+outcomeJSON("approved", "jane", "")+`}`))
	claudePromptHome(t, server.URL)
	pre := invokeClaudeHook(t, "", strings.Replace(claudePromptEvent, "PermissionRequest", "PreToolUse", 1), false)
	prompt := invokeClaudeHook(t, "PermissionRequest", claudePromptEvent, false)
	posted, _ := server.calls()
	if len(posted) != 2 || posted[0]["approval_request_id"] == posted[1]["approval_request_id"] {
		t.Fatalf("the two gates must ask separately: %v", posted)
	}
	if spec, _ := pre["hookSpecificOutput"].(map[string]interface{}); spec["hookEventName"] != "PreToolUse" {
		t.Errorf("pre=%v", pre)
	}
	if spec, _ := prompt["hookSpecificOutput"].(map[string]interface{}); spec["hookEventName"] != "PermissionRequest" {
		t.Errorf("prompt=%v", prompt)
	}
}

// PermissionRequest cannot carry a note, so the next PreToolUse delivers it.
func TestClaudePromptNoteRidesNextPreToolUse(t *testing.T) {
	var n int
	server := newPromptServer(t, func(w http.ResponseWriter, _ *http.Request) {
		if n++; n == 1 {
			_, _ = w.Write([]byte(`{"decision":"allow","reason":"","operator_note":"use the staging branch"}`))
			return
		}
		_, _ = w.Write([]byte(`{"decision":"allow","reason":""}`))
	})
	claudePromptHome(t, server.URL)
	if out := invokeClaudeHook(t, "PermissionRequest", claudePromptEvent, false); strings.Contains(string(mustJSON(t, out)), "staging") {
		t.Errorf("note written to an event that cannot carry it: %v", out)
	}
	next := invokeClaudeHook(t, "", strings.Replace(claudePromptEvent, "PermissionRequest", "PreToolUse", 1), false)
	if !strings.Contains(string(mustJSON(t, next)), "use the staging branch") {
		t.Errorf("note lost: %v", next)
	}
}

// Answered in the terminal (or by Claude Code's countdown): the result reaches
// the transcript, so the hook closes the approval instead of leaving it open.
func TestClaudePromptClosesApprovalAnsweredLocally(t *testing.T) {
	previous := claudePromptPollInterval
	claudePromptPollInterval = 10 * time.Millisecond
	t.Cleanup(func() { claudePromptPollInterval = previous })
	for _, subagent := range []bool{false, true} {
		dir := t.TempDir()
		transcript := filepath.Join(dir, "session-a.jsonl")
		written, agentField := transcript, ""
		if subagent {
			written = filepath.Join(dir, "session-a", "subagents", "agent-a1.jsonl")
			agentField = `"agent_id":"a1",`
			_ = os.MkdirAll(filepath.Dir(written), 0o700)
		}
		use := func(id, command string) string {
			return `{"type":"assistant","message":{"content":[{"type":"tool_use","id":"` + id + `","name":"Bash","input":{"command":"` + command + `","description":"Clear old logs"}}]}}` + "\n"
		}
		result := func(id string) string {
			return `{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"` + id + `","content":"ok"}]}}` + "\n"
		}
		_ = os.WriteFile(written, []byte(use("t0", "cd logs; rm old/*")+result("t0")+use("t1", "cd logs; rm old/*")), 0o600)
		server := newPromptServer(t, func(_ http.ResponseWriter, r *http.Request) {
			f, _ := os.OpenFile(written, os.O_APPEND|os.O_WRONLY, 0o600)
			_, _ = f.WriteString(result("other"))
			time.Sleep(50 * time.Millisecond)
			_, _ = f.WriteString(result("t1"))
			_ = f.Close()
			select {
			case <-r.Context().Done():
			case <-time.After(4 * time.Second):
			}
		})
		claudePromptHome(t, server.URL)
		path, _ := json.Marshal(transcript)
		raw := strings.Replace(claudePromptEvent, `"session_id"`, agentField+`"transcript_path":`+string(path)+`,"session_id"`, 1)
		start := time.Now()
		out := invokeClaudeHook(t, "PermissionRequest", raw, false)
		if len(out) != 0 || time.Since(start) > 3*time.Second {
			t.Errorf("subagent=%v out=%v after %s", subagent, out, time.Since(start))
		}
		if _, expired := server.calls(); len(expired) != 1 {
			t.Errorf("subagent=%v expire calls=%v", subagent, expired)
		}
		if !reflect.DeepEqual(server.closed, []interface{}{"t1"}) {
			t.Errorf("subagent=%v named calls %v, want t1", subagent, server.closed)
		}
	}
}

// Claude Code ends the hook when the person answers No in the terminal.
func TestClaudePromptClosesApprovalWhenTheHookIsStopped(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("no SIGTERM to a process on Windows")
	}
	// Keep a signal that arrives outside the hook from ending the test run.
	guard := make(chan os.Signal, 1)
	signal.Notify(guard, syscall.SIGTERM)
	defer signal.Stop(guard)
	server := newPromptServer(t, func(_ http.ResponseWriter, r *http.Request) {
		self, _ := os.FindProcess(os.Getpid())
		_ = self.Signal(syscall.SIGTERM)
		select {
		case <-r.Context().Done():
		case <-time.After(4 * time.Second):
		}
	})
	claudePromptHome(t, server.URL)
	start := time.Now()
	out := invokeClaudeHook(t, "PermissionRequest", claudePromptEvent, false)
	if len(out) != 0 || time.Since(start) > 3*time.Second {
		t.Errorf("out=%v after %s", out, time.Since(start))
	}
	if _, expired := server.calls(); len(expired) != 1 {
		t.Errorf("expire calls=%v", expired)
	}
}

// The route's window ended first: Claude Code asks next, so the hook names the
// call and the server can match the report that it ran.
func TestClaudePromptNamesTheCallWhenTheRouteTimedOut(t *testing.T) {
	previous := claudePromptPollInterval
	claudePromptPollInterval = 10 * time.Millisecond
	t.Cleanup(func() { claudePromptPollInterval = previous })
	for _, known := range []bool{true, false} {
		transcript := filepath.Join(t.TempDir(), "session-a.jsonl")
		if known {
			use := `{"type":"assistant","message":{"content":[{"type":"tool_use","id":"t1","name":"Bash","input":{"command":"cd logs; rm old/*","description":"Clear old logs"}}]}}` + "\n"
			_ = os.WriteFile(transcript, []byte(use), 0o600)
		}
		server := newPromptServer(t, func(w http.ResponseWriter, _ *http.Request) {
			time.Sleep(200 * time.Millisecond)
			_, _ = w.Write([]byte(`{"decision":"deny","reason":"Approval expired","timed_out":true,"request_id":"r1"}`))
		})
		claudePromptHome(t, server.URL)
		path, _ := json.Marshal(transcript)
		raw := strings.Replace(claudePromptEvent, `"session_id"`, `"transcript_path":`+string(path)+`,"session_id"`, 1)
		out := invokeClaudeHook(t, "PermissionRequest", raw, false)
		if out["hookSpecificOutput"] != nil || !strings.Contains(fmt.Sprint(out["systemMessage"]), "Answer it here") {
			t.Errorf("known=%v out=%v", known, out)
		}
		if known && !reflect.DeepEqual(server.closed, []interface{}{"t1"}) || !known && len(server.closed) != 0 {
			t.Errorf("known=%v named calls %v", known, server.closed)
		}
	}
}

func TestClaudePromptHookInstallLifecycle(t *testing.T) {
	home := claudePromptHome(t, "")
	settings := filepath.Join(home, ".claude", "settings.json")
	agent := AgentConfig{Name: "Claude Code", ConfigPath: settings}
	_ = os.MkdirAll(filepath.Dir(settings), 0o700)
	foreign := `{"model":"opus","hooks":{"PermissionRequest":[{"matcher":"Bash","hooks":[{"type":"command","command":"echo keep"}]}]}}`
	if err := os.WriteFile(settings, []byte(foreign), 0o600); err != nil {
		t.Fatal(err)
	}
	install := func() []string {
		t.Helper()
		if err := installApprovalHooks(agent, "https://example.com", "agt_x", nil); err != nil {
			t.Fatal(err)
		}
		return nestedHookCommands(t, readJSONDoc(t, settings), "PermissionRequest")
	}
	const ours = "permission-hook --source claude_code --hook-event PermissionRequest"
	for i := 0; i < 2; i++ {
		if got := install(); countSubstring(got, ours) != 1 || !containsSubstring(got, "echo keep") {
			t.Fatalf("install %d: %v", i, got)
		}
	}
	doc := readJSONDoc(t, settings)
	entries := doc["hooks"].(map[string]interface{})["PermissionRequest"].([]interface{})
	hook := entries[len(entries)-1].(map[string]interface{})["hooks"].([]interface{})[0].(map[string]interface{})
	if hook["timeout"] != float64(600) {
		t.Errorf("timeout=%v, want the bounded hook wait plus headroom", hook["timeout"])
	}

	// The opt-out removes only this hook and survives a plain re-onboard.
	off, on := true, false
	setNoClaudePrompts(t, &off)
	if got := install(); containsSubstring(got, ours) || !containsSubstring(got, "echo keep") {
		t.Fatalf("opt-out: %v", got)
	}
	setNoClaudePrompts(t, nil)
	if got := install(); containsSubstring(got, ours) {
		t.Fatalf("opt-out forgotten: %v", got)
	}
	if line := claudePromptStatus(agent, nil); !strings.Contains(line, "terminal only") {
		t.Errorf("status=%q", line)
	}
	if !containsSubstring(nestedHookCommands(t, readJSONDoc(t, settings), "PreToolUse"), "permission-hook --source claude_code") {
		t.Error("opt-out removed PreToolUse")
	}
	setNoClaudePrompts(t, &on)
	if got := install(); countSubstring(got, ours) != 1 {
		t.Fatalf("opt back in: %v", got)
	}
	if line := claudePromptStatus(agent, nil); !strings.Contains(line, "hook installed") || !strings.Contains(line, "could not be checked") {
		t.Errorf("status=%q", line)
	}

	if err := removeApprovalHooks(agent, nil); err != nil {
		t.Fatal(err)
	}
	if got := nestedHookCommands(t, readJSONDoc(t, settings), "PermissionRequest"); len(got) != 1 || got[0] != "echo keep" {
		t.Fatalf("after offboard: %v", got)
	}
}

func claudePromptStatus(agent AgentConfig, client *api.Client) string {
	var out bytes.Buffer
	printClaudePromptStatus(&out, agent, client, "agent-1")
	return out.String()
}

func TestClaudePromptStatusSaysWhetherItWorks(t *testing.T) {
	home := claudePromptHome(t, "")
	agent := AgentConfig{Name: "Claude Code", ConfigPath: filepath.Join(home, ".claude", "settings.json")}
	if got := claudePromptStatus(agent, nil); got != "" {
		t.Errorf("without approval hooks: %q", got)
	}
	if err := installApprovalHooks(agent, "https://example.com", "agt_x", nil); err != nil {
		t.Fatal(err)
	}
	noRoute := []string{"Not asked in Preloop", "no approval route", "/console/inbox/approval-routes?edit_workflow=new"}
	for name, tc := range map[string]struct {
		body string
		want []string
	}{
		"on":             {`{"enforced":true,"route_name":"Team","route_id":"r1","timeout_seconds":300}`, []string{"Asked in Preloop", "Team, timeout 5 min", "only in Preloop", "edit_workflow=r1", "43200"}},
		"long":           {`{"enforced":true,"workflow_name":"Team","workflow_id":"r1","timeout_seconds":43200}`, []string{"Team, timeout 12 h", "hook waits up to 9 min 30 s", "must ask again"}},
		"old server off": {`{"enforced":false,"route_name":"Team","route_id":"r1"}`, []string{"Not asked in Preloop", "Update the server", "/console/agents/agent-1?tab=tools"}},
		"native off":     {`{"enforced":false,"claude_code_prompts":"ask","claude_code_prompts_source":"default","route_name":"Team","route_id":"r1"}`, []string{"Asked in Preloop", "Team, timeout inherited", "nothing is set", "Native approvals are off", "does not affect these prompts", "/console/agents/agent-1?tab=tools"}},
		"agent asks":     {`{"enforced":true,"claude_code_prompts":"ask","claude_code_prompts_source":"agent","route_name":"Team","route_id":"r1"}`, []string{"Asked in Preloop", "setting on this agent decides"}},
		"agent terminal": {`{"enforced":true,"claude_code_prompts":"terminal","claude_code_prompts_source":"agent","route_name":"Team","route_id":"r1"}`, []string{"Not asked in Preloop", "setting on this agent decides", "/console/agents/agent-1?tab=tools"}},
		"account":        {`{"enforced":true,"claude_code_prompts":"terminal","claude_code_prompts_source":"account","route_name":"Team","route_id":"r1"}`, []string{"Not asked in Preloop", "account default decides", "Claude Code's own prompts"}},
		"no route":       {`{"enforced":true}`, []string{"no approval route"}},
		"preview route":  {`{"enforced":true,"claude_code_prompts":"ask","workflow_name":"Agent Tool Approvals","workflow_id":null,"timeout_seconds":300}`, noRoute},
		"route missing":  {`{"enforced":true,"claude_code_prompts":"ask","workflow_name":"Team","workflow_id":"r1","issue_codes":["approval_route_missing"]}`, noRoute},
		"unknown answer": {`{}`, []string{"could not be checked"}},
	} {
		t.Run(name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path != api.RESTPrefix+"/account/approval-readiness" || r.URL.Query().Get("agent_id") != "agent-1" {
					t.Errorf("unexpected call %s", r.URL)
				}
				_, _ = w.Write([]byte(tc.body))
			}))
			defer server.Close()
			got := claudePromptStatus(agent, api.NewClientWithToken(server.URL, "test-token"))
			if strings.Contains(got, "edit_workflow= ") || strings.Contains(got, "edit_workflow=\n") {
				t.Errorf("link without a route: %q", got)
			}
			if tc.want[0] == "Not asked in Preloop" && strings.Contains(got, "Asked in Preloop.") {
				t.Errorf("says both: %q", got)
			}
			for _, want := range append(tc.want, "hook installed") {
				if !strings.Contains(got, want) {
					t.Errorf("%q lacks %q", got, want)
				}
			}
		})
	}
}

// An update offers the hook to a setup that predates it and keeps the level.
func TestUpdateOffersClaudePromptHook(t *testing.T) {
	for prior, level := range map[string]string{"native": "native", "spend": "spend", "full": "spend"} {
		t.Run(prior, func(t *testing.T) {
			agent := prepareUpdateOffer(t, "Claude Code")
			if err := installApprovalHooks(agent, updateTestInstance, "agt_x", nil); err != nil {
				t.Fatal(err)
			}
			state := localEnrollmentState{AgentName: agent.Name, ConfigPath: agent.ConfigPath,
				ManagedServerURL: updateTestInstance + "/mcp/v1", Level: prior}
			if err := saveLocalEnrollmentState(&state); err != nil {
				t.Fatal(err)
			}
			for _, capability := range []string{"full", "control"} {
				if prior != "native" && capability == "full" {
					continue
				}
				if err := setOnboardingCapabilityDeclined(agent, capability, true); err != nil {
					t.Fatal(err)
				}
			}
			if got := updateAgentOffer(agent, updateTestInstance, false); len(got.missing) != 0 {
				t.Fatalf("complete setup was offered %v", got.missing)
			}
			settings, err := approvalHookConfigPath(permissionSourceClaudeCode)
			if err != nil {
				t.Fatal(err)
			}
			if err := removeNestedCommandHook(settings, claudePromptHookEvent, false); err != nil {
				t.Fatal(err)
			}
			got := updateAgentOffer(agent, updateTestInstance, false)
			if !reflect.DeepEqual(got.missing, []string{claudePromptsCapability}) || got.selection.level() != level || !*got.selection.Approvals {
				t.Fatalf("offer=%+v", got)
			}
			if got.command() != approvalsEnableCommand(agent) {
				t.Errorf("command=%q", got.command())
			}
			if err := setOnboardingCapabilityDeclined(agent, claudePromptsCapability, true); err != nil {
				t.Fatal(err)
			}
			if got := updateAgentOffer(agent, updateTestInstance, false); len(got.missing) != 0 || !*got.selection.Approvals {
				t.Fatalf("declined, still offered %+v", got)
			}
			// Another accepted update reinstalls the approval hooks.
			if err := installApprovalHooks(agent, updateTestInstance, "agt_x", nil); err != nil {
				t.Fatal(err)
			}
			if claudePromptHookInstalled() {
				t.Fatal("a declined hook was installed")
			}
			off := false
			setNoClaudePrompts(t, &off)
			if err := installApprovalHooks(agent, updateTestInstance, "agt_x", nil); err != nil {
				t.Fatal(err)
			}
			if !claudePromptHookInstalled() || declinedOnboardingCapability(agent, claudePromptsCapability) {
				t.Fatal("explicit opt-in did not replace the decline")
			}
		})
	}
}

func setNoClaudePrompts(t *testing.T, value *bool) {
	t.Helper()
	previous := noClaudePromptsChoice
	noClaudePromptsChoice = value
	t.Cleanup(func() { noClaudePromptsChoice = previous })
}

func TestClaudePromptInstallNoticeNamesTheSideEffect(t *testing.T) {
	home := claudePromptHome(t, "")
	agent := AgentConfig{Name: "Claude Code", ConfigPath: filepath.Join(home, ".claude", "settings.json")}
	if err := installApprovalHooks(agent, "https://example.com", "agt_x", nil); err != nil {
		t.Fatal(err)
	}
	for value, want := range map[string]string{"": "has no effect", "1": "is set here"} {
		t.Setenv(claudeSkipRemovalPromptEnv, value)
		var out bytes.Buffer
		printClaudePromptNotice(&out, agent, nil, "", "")
		for _, text := range []string{claudeSkipRemovalPromptEnv, "--no-claude-prompts", want} {
			if !strings.Contains(out.String(), text) {
				t.Errorf("env=%q notice %q lacks %q", value, out.String(), text)
			}
		}
	}
}

func preToolUse(agentID, command string) string {
	agent := ""
	if agentID != "" {
		agent = `"agent_id":"` + agentID + `",`
	}
	return `{"hook_event_name":"PreToolUse","session_id":"session-a",` + agent + `"tool_name":"Bash","tool_input":{"command":"` + command + `"}}`
}

func promptFrom(agentID, command string) string {
	return strings.Replace(preToolUse(agentID, command), "PreToolUse", "PermissionRequest", 1)
}

// Two subagents and the main agent share one session id. Each outcome reaches
// the agent that asked and nobody else, whatever the order of the calls.
func TestApprovalOutcomeReachesOnlyTheAgentThatAsked(t *testing.T) {
	server := newPromptServer(t, respondJSON(`{"decision":"allow","reason":""}`))
	claudePromptHome(t, server.URL)
	commands := map[string]string{"": "rm main/*", "a1": "rm one/*", "a2": "rm two/*"}
	var asked sync.WaitGroup
	for agent, command := range commands {
		raw := promptFrom(agent, command)
		asked.Add(1)
		go func() {
			defer asked.Done()
			decision := hookDecision{Behavior: "allow", OutcomeNote: approvalOutcomeHeading + ":\n{}"}
			defaultNoteRoute.applyOperatorNoteDelivery(decision, permissionSourceClaudeCode, claudePromptHookEvent, []byte(raw))
		}()
	}
	asked.Wait()
	if next := string(mustJSON(t, invokeClaudeHook(t, "", preToolUse("a3", "ls"), false))); strings.Contains(next, approvalOutcomeHeading) {
		t.Errorf("an agent that asked nothing got an outcome: %s", next)
	}
	for _, agent := range []string{"a2", "", "a1"} {
		next := string(mustJSON(t, invokeClaudeHook(t, "", preToolUse(agent, "ls"), false)))
		if !strings.Contains(next, "earlier Bash call") || strings.Count(next, approvalOutcomeHeading) != 1 {
			t.Errorf("agent %q: outcome missing or without its call: %s", agent, next)
		}
		for other, command := range commands {
			if strings.Contains(next, command) != (other == agent) {
				t.Errorf("agent %q: wrong call in %s", agent, next)
			}
		}
		if again := string(mustJSON(t, invokeClaudeHook(t, "", preToolUse(agent, "ls"), false))); strings.Contains(again, approvalOutcomeHeading) {
			t.Errorf("agent %q got its outcome twice", agent)
		}
	}
}

// The whole way through the hook: a subagent's approval, then the main agent.
func TestSubagentOutcomeWaitsForThatSubagent(t *testing.T) {
	var n int
	server := newPromptServer(t, func(w http.ResponseWriter, _ *http.Request) {
		if n++; n == 1 {
			_, _ = w.Write([]byte(`{"decision":"allow","reason":"","decided_by":"jane","operator_note":"use the staging branch",` + outcomeJSON("approved", "jane", "") + `}`))
			return
		}
		_, _ = w.Write([]byte(`{"decision":"allow","reason":""}`))
	})
	claudePromptHome(t, server.URL)
	invokeClaudeHook(t, "PermissionRequest", promptFrom("a1", "rm one/*"), false)
	next := string(mustJSON(t, invokeClaudeHook(t, "", preToolUse("", "ls"), false)))
	if strings.Contains(next, approvalOutcomeHeading) || !strings.Contains(next, "use the staging branch") {
		t.Errorf("the session note goes to the next call, the outcome does not: %s", next)
	}
	if next = string(mustJSON(t, invokeClaudeHook(t, "", preToolUse("a1", "ls"), false))); !strings.Contains(next, "rm one/*") {
		t.Errorf("the subagent never learned the outcome: %s", next)
	}
}

// A subagent that never calls again must not leave its outcome to another, and
// many outcomes must not push out the session's notes.
func TestUnreadOutcomeExpiresAndNeverCrowdsOutNotes(t *testing.T) {
	claudePromptHome(t, "")
	defaultNoteRoute.spoolOperatorNote(permissionSourceClaudeCode, "session-a", "note for the session")
	for i := 0; i < operatorNoteSpoolMaxEntries+2; i++ {
		defaultNoteRoute.spool(operatorNoteSpoolEntry{
			Source: permissionSourceClaudeCode, SessionID: "session-a", Outcome: true, AgentID: "a1", Note: fmt.Sprintf("outcome %d", i),
		})
	}
	if got := defaultNoteRoute.drainOperatorNoteSpool(permissionSourceClaudeCode, "session-a", ""); !reflect.DeepEqual(got, []string{"note for the session"}) {
		t.Fatalf("main agent got %v", got)
	}
	path, err := defaultNoteRoute.operatorNoteSpoolPath(permissionSourceClaudeCode, "session-a")
	if err != nil {
		t.Fatal(err)
	}
	entries := readOperatorNoteSpool(path)
	if len(entries) != operatorNoteSpoolMaxEntries || entries[0].Note != "outcome 2" {
		t.Fatalf("kept %v", entries)
	}
	for i := range entries {
		entries[i].SpooledAt = time.Now().Add(-operatorNoteSpoolTTL - time.Hour)
	}
	if err := writeOperatorNoteSpoolEntries(path, entries); err != nil {
		t.Fatal(err)
	}
	if got := defaultNoteRoute.drainOperatorNoteSpool(permissionSourceClaudeCode, "session-a", ""); len(got) != 0 {
		t.Errorf("expired outcomes were handed on: %v", got)
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Errorf("expired outcomes stay on disk: %v", err)
	}
}

func TestClaudePromptStatusNamesEachChoice(t *testing.T) {
	route := `"enforced":true,"route_name":"Main","route_id":"w1","timeout_seconds":300,"claude_code_prompts_source":"agent"`
	for _, tc := range []struct {
		prompts string
		want    []string
	}{
		{"ask", []string{"Asked in Preloop. Approval route: Main", "the setting on this agent decides"}},
		{"rules", []string{"Your rules answer first", "The rest is asked in Preloop. Approval route: Main"}},
		{"auto", []string{"Approved automatically", "Nobody is asked", "A deny rule still refuses"}},
		{"terminal", []string{"Not asked in Preloop", "stays in the terminal"}},
		{"later_choice", []string{`"later_choice", which this CLI does not know`, "preloop update"}},
	} {
		t.Run(tc.prompts, func(t *testing.T) {
			server := httptest.NewServer(respondJSON(`{` + route + `,"claude_code_prompts":"` + tc.prompts + `"}`))
			defer server.Close()
			client := api.NewClientWithToken(server.URL, "test-token")
			var out bytes.Buffer
			writeClaudePromptRoute(&out, client, server.URL, "agent-1")
			for _, want := range tc.want {
				if !strings.Contains(out.String(), want) {
					t.Errorf("missing %q in %s", want, out.String())
				}
			}
			if !strings.Contains(out.String(), "/console/agents/agent-1") {
				t.Errorf("no link to the setting: %s", out.String())
			}
		})
	}
}
