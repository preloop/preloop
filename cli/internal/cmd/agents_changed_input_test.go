package cmd

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/testenv"
)

const changedOutcome = `{"required":true,"request_id":"r","status":"approved","decided_by":"Jane Doe",` +
	`"changed_arguments":[{"name":"command","value":"ls"}],"arguments_changed_by":"Jane Doe"}`

// changedHook runs the hook of one agent against a server that answers every
// check with body, and returns the exact output and what was asked.
func changedHook(t *testing.T, source, flag, event, body string) (string, map[string]interface{}) {
	t.Helper()
	home := t.TempDir()
	testenv.SetHome(t, home)
	clearUnattendedEnv(t)
	for _, key := range []string{"CURSOR_AGENT", "CURSOR_VERSION", "CURSOR_PROJECT_DIR", "CURSOR_TRACE_ID", "CURSOR_CONVERSATION_ID"} {
		t.Setenv(key, "")
	}
	asked := map[string]interface{}{}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == permissionCheckPath {
			_ = json.NewDecoder(r.Body).Decode(&asked)
			_, _ = w.Write([]byte(body))
			return
		}
		_, _ = w.Write([]byte(`{}`))
	}))
	t.Cleanup(server.Close)
	writeTestPermissionCredential(t, home, "agent", permissionHookCredential{BaseURL: server.URL, Token: "agt_synthetic", Source: source})
	cmd := &cobra.Command{}
	cmd.Flags().String("source", source, "")
	cmd.Flags().String("hook-event", flag, "")
	cmd.Flags().Bool("fail-open", false, "")
	cmd.SetIn(bytes.NewBufferString(event))
	var out bytes.Buffer
	cmd.SetOut(&out)
	if err := runAgentsPermissionHook(cmd, nil); err != nil {
		t.Fatal(err)
	}
	return out.String(), asked
}

func changedAnswer(input string) string {
	return `{"decision":"allow","reason":"ok","request_id":"r","approval_outcome":` + changedOutcome +
		`,"argument_changes_note":"Jane Doe changed the arguments: command is now \"ls\".","updated_input":` + input + `}`
}

// Each agent takes a new input in its own field, together with an allow, and
// gets the complete input. A long number nobody changed keeps all its digits.
func TestCorrectedInputReachesEachAgent(t *testing.T) {
	const long = "9007199254740993"
	// The server read the number as the hook sent it, already rounded.
	updated := `{"command":"ls","timeout":9007199254740992}`
	event := func(name, tool string) string {
		return `{"hook_event_name":"` + name + `","tool_name":"` + tool + `","session_id":"s","cwd":"/tmp",` +
			`"tool_input":{"command":"rm -rf build","timeout":` + long + `}}`
	}
	for _, tc := range []struct {
		name, source, flag, event string
		input                     []string // where the input is
		allow                     []string // where the allow is
		value                     string
	}{
		{"Claude Code", permissionSourceClaudeCode, "", event("PreToolUse", "Bash"),
			[]string{"hookSpecificOutput", "updatedInput"}, []string{"hookSpecificOutput", "permissionDecision"}, "allow"},
		{"Claude Code prompt", permissionSourceClaudeCode, "PermissionRequest", event("PermissionRequest", "Bash"),
			[]string{"hookSpecificOutput", "decision", "updatedInput"}, []string{"hookSpecificOutput", "decision", "behavior"}, "allow"},
		{"Codex", permissionSourceCodexCLI, "PreToolUse", event("PreToolUse", "Bash"),
			[]string{"hookSpecificOutput", "updatedInput"}, []string{"hookSpecificOutput", "permissionDecision"}, "allow"},
		{"Cursor", permissionSourceCursor, "", event("preToolUse", "Write"),
			[]string{"updated_input"}, []string{"permission"}, "allow"},
		{"Devin", permissionSourceDevinCLI, "", event("PreToolUse", "exec"),
			[]string{"hookSpecificOutput", "updatedInput"}, []string{"decision"}, "approve"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			raw, asked := changedHook(t, tc.source, tc.flag, tc.event, changedAnswer(updated))
			if asked["accepts_updated_input"] != true {
				t.Fatalf("the hook did not say it can replace input: %v", asked)
			}
			var out map[string]interface{}
			if err := json.Unmarshal([]byte(raw), &out); err != nil {
				t.Fatal(err)
			}
			at := func(path []string) interface{} {
				var value interface{} = out
				for _, key := range path {
					object, _ := value.(map[string]interface{})
					value = object[key]
				}
				return value
			}
			input, _ := at(tc.input).(map[string]interface{})
			if input["command"] != "ls" || len(input) != 2 || !strings.Contains(raw, `"timeout":`+long) {
				t.Errorf("input = %s", raw)
			}
			if at(tc.allow) != tc.value {
				t.Errorf("allow = %v in %s", at(tc.allow), raw)
			}
		})
	}
}

// A person who changes only the last digits of a long number gets that number.
func TestCorrectedLongNumberIsNotTheOriginal(t *testing.T) {
	const sent, corrected = "9007199254740992", "9007199254740993"
	event := `{"hook_event_name":"PreToolUse","tool_name":"mcp__shop__refund","tool_input":{"order":` + sent + `,"note":"x"}}`
	answer := func(changed string) string {
		return `{"decision":"allow","reason":"ok","request_id":"r","approval_outcome":{"required":true,"request_id":"r",` +
			`"status":"approved"` + changed + `},"argument_changes_note":"changed","updated_input":{"order":` + corrected + `,"note":"x"}}`
	}
	for name, body := range map[string]string{
		"named":        answer(`,"changed_arguments":[{"name":"order","value":` + corrected + `}]`),
		"other name":   answer(`,"changed_arguments":[{"name":"order_shown","value":` + corrected + `}]`),
		"no name told": answer(``),
	} {
		for _, source := range []string{permissionSourceClaudeCode, permissionSourceCodexCLI, permissionSourceDevinCLI} {
			raw, _ := changedHook(t, source, map[bool]string{true: "PreToolUse"}[source == permissionSourceCodexCLI], event, body)
			if !strings.Contains(raw, `"order":`+corrected) || strings.Contains(raw, sent) {
				t.Errorf("%s, %s: %s", name, source, raw)
			}
		}
	}
}

// Codex sends a patch as tool_input.command and takes a new one only there.
func TestCorrectedCodexPatch(t *testing.T) {
	event := func(field string) string {
		return `{"hook_event_name":"PreToolUse","tool_name":"apply_patch","tool_input":{"` + field + `":"*** Begin Patch"}}`
	}
	raw, asked := changedHook(t, permissionSourceCodexCLI, "PreToolUse", event("command"), changedAnswer(`{"command":"*** Other"}`))
	if asked["accepts_updated_input"] != true || !strings.Contains(raw, `"updatedInput":{"command":"*** Other"}`) {
		t.Errorf("asked %v, answered %s", asked, raw)
	}
	raw, asked = changedHook(t, permissionSourceCodexCLI, "PreToolUse", event("input"), changedAnswer(`{"input":"*** Other"}`))
	if _, claimed := asked["accepts_updated_input"]; claimed || !strings.Contains(raw, `"deny"`) {
		t.Errorf("Codex refuses such an input: asked %v, answered %s", asked, raw)
	}
}

// An event that cannot carry a new input says nothing, so nobody can edit.
func TestHooksThatCannotReplaceInputDoNotClaimIt(t *testing.T) {
	for _, tc := range []struct{ name, source, flag, event string }{
		{"Codex PermissionRequest", permissionSourceCodexCLI, "PermissionRequest", `{"hook_event_name":"PermissionRequest","tool_name":"Bash","tool_input":{"command":"ls -R /"}}`},
		{"Codex command list", permissionSourceCodexCLI, "PreToolUse", `{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":["ls"]}}`},
		{"Cursor shell", permissionSourceCursor, "", `{"hook_event_name":"beforeShellExecution","command":"make deploy"}`},
		{"Cursor MCP", permissionSourceCursor, "", `{"hook_event_name":"beforeMCPExecution","tool_name":"pay","tool_input":"{\"a\":1}"}`},
		{"Copilot", permissionSourceCopilotCLI, "", `{"toolName":"bash","toolArgs":"{\"command\":\"make deploy\"}"}`},
		{"Text input", permissionSourceClaudeCode, "", `{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":"{\"command\":\"make deploy\"}"}`},
	} {
		t.Run(tc.name, func(t *testing.T) {
			raw, asked := changedHook(t, tc.source, tc.flag, tc.event, changedAnswer(`{"command":"ls"}`))
			if len(asked) == 0 {
				t.Fatal("Preloop was not asked")
			}
			if _, claimed := asked["accepts_updated_input"]; claimed {
				t.Error("the hook claims it can replace the input")
			}
			// Such an answer never comes. If it did, the original must not run.
			if !strings.Contains(raw, "deny") && !strings.Contains(raw, "block") {
				t.Errorf("the original was allowed: %s", raw)
			}
		})
	}
}

// An approval of other arguments never allows the call that was sent.
func TestUnusableCorrectionIsADenial(t *testing.T) {
	event := `{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":"rm -rf build"}}`
	for name, body := range map[string]string{
		"no input":      `{"decision":"allow","reason":"ok","request_id":"r","approval_outcome":` + changedOutcome + `}`,
		"null input":    changedAnswer(`null`),
		"other field":   changedAnswer(`{"cmd":"ls"}`),
		"missing field": changedAnswer(`{}`),
		"extra field":   changedAnswer(`{"command":"ls","run_in_background":true}`),
		"a list":        changedAnswer(`["ls"]`),
	} {
		t.Run(name, func(t *testing.T) {
			for _, source := range []string{permissionSourceClaudeCode, permissionSourceDevinCLI} {
				raw, _ := changedHook(t, source, "", event, body)
				if strings.Contains(raw, `"allow"`) || strings.Contains(raw, `"approve"`) || strings.Contains(raw, "updatedInput") {
					t.Errorf("%s allowed: %s", source, raw)
				}
			}
			raw, _ := changedHook(t, permissionSourceCodexCLI, "PreToolUse", event, body)
			if !strings.Contains(raw, `"deny"`) {
				t.Errorf("Codex allowed: %s", raw)
			}
		})
	}
}

// The expiry answers with the correction when the person was faster.
func TestCorrectionThatBeatsTheDeadline(t *testing.T) {
	raw := []byte(`{"tool_input":{"command":"rm -rf build"}}`)
	server, _, _, _ := deadlineServerWith(t, map[string]interface{}{
		"status": "approved", "updated_input": map[string]interface{}{"command": "ls"}, "argument_changes_note": "changed",
	}, nil)
	req := permissionCheckRequest{ApprovalRequestID: "00000000-0000-4000-8000-000000000000", AcceptsUpdatedInput: true}
	decision, _ := hookDeadlineDecision(server.URL, "agt_test", req, raw, permissionCheckHTTPHeadroom)
	if decision.Behavior != "allow" || !decision.InputChanged || decision.Reason != "changed" {
		t.Errorf("decision = %+v", decision)
	}
	req.AcceptsUpdatedInput = false
	if decision, _ = hookDeadlineDecision(server.URL, "agt_test", req, raw, permissionCheckHTTPHeadroom); decision.Behavior != "deny" {
		t.Errorf("a hook without the capability allowed: %+v", decision)
	}
}
