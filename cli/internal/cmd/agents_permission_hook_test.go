package cmd

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/testenv"
)

func TestNormalizePermissionSource(t *testing.T) {
	cases := map[string]string{
		"claude_code": permissionSourceClaudeCode,
		"Claude Code": permissionSourceClaudeCode,
		"codex_cli":   permissionSourceCodexCLI,
		"Codex CLI":   permissionSourceCodexCLI,
		"codex":       permissionSourceCodexCLI,
		"cursor":      permissionSourceCursor,
		"unknown":     "",
		"":            "",
	}
	for input, want := range cases {
		if got := normalizePermissionSource(input); got != want {
			t.Errorf("normalizePermissionSource(%q) = %q, want %q", input, got, want)
		}
	}
}

func TestCoerceToolInput(t *testing.T) {
	if got := coerceToolInput(map[string]interface{}{"a": 1}); got["a"] != 1 {
		t.Errorf("object passthrough failed: %v", got)
	}
	if got := coerceToolInput(`{"command":"ls"}`); got["command"] != "ls" {
		t.Errorf("json string decode failed: %v", got)
	}
	if got := coerceToolInput("plain text"); got["value"] != "plain text" {
		t.Errorf("non-json string wrap failed: %v", got)
	}
	if got := coerceToolInput(nil); got != nil {
		t.Errorf("nil should map to nil, got %v", got)
	}
}

func TestBuildPermissionRequestClaudeCodeHonorsConfig(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	overrideManagedSettingsPath(t, filepath.Join(t.TempDir(), "absent.json"))
	claudeDir := filepath.Join(home, ".claude")
	if err := os.MkdirAll(claudeDir, 0700); err != nil {
		t.Fatalf("mkdir: %v", err)
	}
	settings := `{"permissions":{"allow":["Bash(npm run test:*)"]}}`
	if err := os.WriteFile(filepath.Join(claudeDir, "settings.json"), []byte(settings), 0644); err != nil {
		t.Fatalf("write settings: %v", err)
	}

	raw := []byte(`{
		"session_id":"sess-1",
		"cwd":"/repo",
		"hook_event_name":"PreToolUse",
		"tool_name":"Bash",
		"tool_input":{"command":"npm run test:unit","description":"run unit tests"}
	}`)
	req, err := buildPermissionRequest(permissionSourceClaudeCode, raw, permissionHookCredential{})
	if err != nil {
		t.Fatalf("buildPermissionRequest: %v", err)
	}
	if req.ToolName != "Bash" {
		t.Errorf("tool_name = %q", req.ToolName)
	}
	if req.SessionID != "sess-1" || req.Cwd != "/repo" {
		t.Errorf("session/cwd mismatch: %+v", req)
	}
	if req.ClientDecision != "allow" {
		t.Errorf("client_decision = %q, want allow", req.ClientDecision)
	}
	if req.AgentReasoning != "run unit tests" {
		t.Errorf("agent_reasoning = %q", req.AgentReasoning)
	}
}

func TestBuildPermissionRequestCodexOmitsClientDecision(t *testing.T) {
	raw := []byte(`{"session_id":"s","cwd":"/w","tool_name":"Bash","tool_input":{"command":"ls"}}`)
	req, err := buildPermissionRequest(permissionSourceCodexCLI, raw, permissionHookCredential{})
	if err != nil {
		t.Fatalf("buildPermissionRequest: %v", err)
	}
	if req.ToolName != "Bash" {
		t.Errorf("tool_name = %q", req.ToolName)
	}
	if req.ClientDecision != "" {
		t.Errorf("codex should omit client_decision, got %q", req.ClientDecision)
	}
}

func TestBuildPermissionRequestCursorShellAndMCP(t *testing.T) {
	shell := []byte(`{"command":"rm -rf /tmp/x","cwd":"/w","conversation_id":"c-1","sandbox":false}`)
	req, err := buildPermissionRequest(permissionSourceCursor, shell, permissionHookCredential{})
	if err != nil {
		t.Fatalf("buildPermissionRequest shell: %v", err)
	}
	if req.ToolName != "Shell" {
		t.Errorf("expected synthesized Shell tool, got %q", req.ToolName)
	}
	if req.ToolInput["command"] != "rm -rf /tmp/x" {
		t.Errorf("command mapping failed: %v", req.ToolInput)
	}
	if req.SessionID != "c-1" {
		t.Errorf("expected conversation_id as session, got %q", req.SessionID)
	}
	if req.ClientDecision != "ask" {
		t.Errorf("non-allowlisted non-sandbox shell should ask, got %q", req.ClientDecision)
	}

	mcp := []byte(`{"tool_name":"search","tool_input":"{\"q\":\"hi\"}","url":"https://x","conversation_id":"c-2"}`)
	req, err = buildPermissionRequest(permissionSourceCursor, mcp, permissionHookCredential{})
	if err != nil {
		t.Fatalf("buildPermissionRequest mcp: %v", err)
	}
	if req.ToolName != "search" {
		t.Errorf("tool_name = %q", req.ToolName)
	}
	if req.ToolInput["q"] != "hi" {
		t.Errorf("expected decoded tool_input, got %v", req.ToolInput)
	}
	if req.ClientDecision != "ask" {
		t.Errorf("third-party MCP should ask, got %q", req.ClientDecision)
	}
}

func TestRenderHookDecision(t *testing.T) {
	allow := hookDecision{Behavior: "allow", Reason: "ok"}
	deny := hookDecision{Behavior: "deny", Reason: "blocked"}

	claudeAllow := renderHookDecision(permissionSourceClaudeCode, allow)
	cs := claudeAllow["hookSpecificOutput"].(map[string]interface{})
	if cs["hookEventName"] != "PreToolUse" || cs["permissionDecision"] != "allow" {
		t.Errorf("claude allow mapping wrong: %v", cs)
	}
	claudeDeny := renderHookDecision(permissionSourceClaudeCode, deny)
	cs = claudeDeny["hookSpecificOutput"].(map[string]interface{})
	if cs["permissionDecision"] != "deny" || cs["permissionDecisionReason"] != "blocked" {
		t.Errorf("claude deny mapping wrong: %v", cs)
	}

	message, _ := claudeDeny["systemMessage"].(string)
	for _, want := range []string{"Denied", "blocked", "tool did not run", "retry"} {
		if !strings.Contains(message, want) {
			t.Errorf("Claude user message missing %q: %q", want, message)
		}
	}

	codexAllow := renderHookDecision(permissionSourceCodexCLI, allow)
	co := codexAllow["hookSpecificOutput"].(map[string]interface{})
	dec := co["decision"].(map[string]interface{})
	if co["hookEventName"] != "PermissionRequest" || dec["behavior"] != "allow" {
		t.Errorf("codex allow mapping wrong: %v", co)
	}
	if _, hasMessage := dec["message"]; hasMessage {
		t.Errorf("codex allow should not carry a message: %v", dec)
	}
	codexDeny := renderHookDecision(permissionSourceCodexCLI, deny)
	co = codexDeny["hookSpecificOutput"].(map[string]interface{})
	dec = co["decision"].(map[string]interface{})
	if dec["behavior"] != "deny" || dec["message"] != "blocked" {
		t.Errorf("codex deny mapping wrong: %v", dec)
	}

	cursorAllow := renderHookDecision(permissionSourceCursor, allow)
	if cursorAllow["permission"] != "allow" {
		t.Errorf("cursor allow mapping wrong: %v", cursorAllow)
	}
	cursorDeny := renderHookDecision(permissionSourceCursor, deny)
	if cursorDeny["permission"] != "deny" || cursorDeny["agent_message"] != "blocked" {
		t.Errorf("cursor deny mapping wrong: %v", cursorDeny)
	}
}

func TestResolvePermissionDecisionFailDefault(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	// No credential file and no settings.json -> no token available.
	raw := []byte(`{"tool_name":"Bash","tool_input":{"command":"ls"}}`)

	failClosed := resolvePermissionDecision(permissionSourceCodexCLI, raw, false)
	if failClosed.Behavior != "deny" {
		t.Errorf("expected deny by default, got %q", failClosed.Behavior)
	}

	failOpen := resolvePermissionDecision(permissionSourceCodexCLI, raw, true)
	if failOpen.Behavior != "deny" {
		t.Errorf("missing credential must deny even with fail-open, got %q", failOpen.Behavior)
	}
}

func TestResolvePermissionDecisionSkipsClaudeHookUnderCursor(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)

	// Even with a durable credential that would otherwise escalate (and fail
	// closed on an unreachable Preloop), Cursor's third-party load of the
	// Claude Code PreToolUse hook must auto-allow.
	agent := AgentConfig{Name: "Claude Code", ConfigPath: filepath.Join(home, ".claude", "settings.json")}
	writeTestPermissionCredential(t, home, runtimePrincipalIDForAgent(agent), permissionHookCredential{
		BaseURL: "https://preloop.ai",
		Token:   "agt_cursor_cross_talk",
		Source:  permissionSourceClaudeCode,
	})

	prevGetenv := permissionHookGetenv
	t.Cleanup(func() { permissionHookGetenv = prevGetenv })
	permissionHookGetenv = func(key string) string {
		switch key {
		case "CURSOR_AGENT":
			return "1"
		case "CURSOR_VERSION":
			return "1.0.0-test"
		default:
			return ""
		}
	}

	raw := []byte(`{"tool_name":"Write","tool_input":{"file_path":"/tmp/x","content":"hi"}}`)
	decision := resolvePermissionDecision(permissionSourceClaudeCode, raw, false)
	if decision.Behavior != "allow" {
		t.Fatalf("expected allow under Cursor host, got %q (%s)", decision.Behavior, decision.Reason)
	}
	if !strings.Contains(decision.Reason, "Cursor") {
		t.Errorf("reason should mention Cursor, got %q", decision.Reason)
	}

	// Codex / Cursor sources are unaffected by the Claude-under-Cursor guard.
	permissionHookGetenv = func(string) string { return "" }
	codexDecision := resolvePermissionDecision(permissionSourceCodexCLI, raw, false)
	if codexDecision.Behavior != "deny" {
		t.Errorf("codex without credential should still fail closed, got %q", codexDecision.Behavior)
	}
}

func TestIsCursorHostInvokingClaudeHook(t *testing.T) {
	prevGetenv := permissionHookGetenv
	t.Cleanup(func() { permissionHookGetenv = prevGetenv })

	permissionHookGetenv = func(string) string { return "" }
	if isCursorHostInvokingClaudeHook() {
		t.Fatal("expected false with empty env")
	}

	permissionHookGetenv = func(key string) string {
		if key == "CURSOR_PROJECT_DIR" {
			return "/repo"
		}
		return ""
	}
	if !isCursorHostInvokingClaudeHook() {
		t.Fatal("expected true when CURSOR_PROJECT_DIR is set")
	}

	permissionHookGetenv = func(key string) string {
		if key == "CURSOR_AGENT" {
			return "true"
		}
		return ""
	}
	if !isCursorHostInvokingClaudeHook() {
		t.Fatal("expected true when CURSOR_AGENT is truthy")
	}
}

func TestResolvePermissionDecisionLocalAllowNeedsCentralCredential(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	overrideManagedSettingsPath(t, filepath.Join(t.TempDir(), "absent.json"))
	claudeDir := filepath.Join(home, ".claude")
	if err := os.MkdirAll(claudeDir, 0700); err != nil {
		t.Fatalf("mkdir: %v", err)
	}
	// Config auto-allows this command, but there is no reachable Preloop
	// credential -> central policy cannot be evaluated, so fail closed.
	settings := `{"permissions":{"allow":["Bash(ls)"]}}`
	if err := os.WriteFile(filepath.Join(claudeDir, "settings.json"), []byte(settings), 0644); err != nil {
		t.Fatalf("write settings: %v", err)
	}
	raw := []byte(`{"tool_name":"Bash","tool_input":{"command":"ls"}}`)
	decision := resolvePermissionDecision(permissionSourceClaudeCode, raw, false)
	if decision.Behavior != "deny" {
		t.Errorf("expected deny without central decision, got %q (%s)", decision.Behavior, decision.Reason)
	}
}

func TestResolvePermissionDecisionCallsEndpoint(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)

	var gotAuth string
	var gotBody permissionCheckRequest
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != permissionCheckPath {
			http.Error(w, "not found", http.StatusNotFound)
			return
		}
		gotAuth = r.Header.Get("Authorization")
		_ = json.NewDecoder(r.Body).Decode(&gotBody)
		_ = json.NewEncoder(w).Encode(permissionCheckResponse{
			Decision: "allow",
			Reason:   "approved on watch",
		})
	}))
	defer server.Close()

	writeTestPermissionCredential(t, home, "codex-agent", permissionHookCredential{
		BaseURL: server.URL,
		Token:   "agt_test",
		Source:  permissionSourceCodexCLI,
	})

	raw := []byte(`{"tool_name":"Bash","tool_input":{"command":"ls"}}`)
	decision := resolvePermissionDecision(permissionSourceCodexCLI, raw, false)
	if decision.Behavior != "allow" || decision.Reason != "approved on watch" {
		t.Errorf("unexpected decision: %+v", decision)
	}
	if gotAuth != "Bearer agt_test" {
		t.Errorf("unexpected auth header: %q", gotAuth)
	}
	if gotBody.Source != permissionSourceCodexCLI || gotBody.ToolName != "Bash" {
		t.Errorf("unexpected request body: %+v", gotBody)
	}
}

func TestClaudeSettingsBearerTokenFallback(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	claudeDir := filepath.Join(home, ".claude")
	if err := os.MkdirAll(claudeDir, 0700); err != nil {
		t.Fatalf("mkdir: %v", err)
	}
	settings := `{"mcpServers":{"preloop":{"url":"https://example.com/mcp/v1","headers":{"Authorization":"Bearer agt_durable"}}}}`
	if err := os.WriteFile(filepath.Join(home, ".claude.json"), []byte(settings), 0644); err != nil {
		t.Fatalf("write settings: %v", err)
	}
	cred, err := resolvePermissionHookCredential(permissionSourceClaudeCode)
	if err != nil {
		t.Fatalf("resolvePermissionHookCredential: %v", err)
	}
	if cred.Token != "agt_durable" || cred.BaseURL != "https://example.com" {
		t.Errorf("expected fallback token, got %q", cred.Token)
	}
}

func TestInstallRemoveApprovalHooksClaudeCode(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	agent := AgentConfig{Name: "Claude Code", ConfigPath: filepath.Join(home, ".claude", "settings.json")}

	// Pre-existing unrelated user settings + an unrelated PreToolUse hook.
	claudeDir := filepath.Join(home, ".claude")
	if err := os.MkdirAll(claudeDir, 0700); err != nil {
		t.Fatalf("mkdir: %v", err)
	}
	preexisting := `{"model":"claude-sonnet-4","hooks":{"PreToolUse":[{"matcher":"Write","hooks":[{"type":"command","command":"echo keep"}]}]}}`
	settingsPath := filepath.Join(claudeDir, "settings.json")
	if err := os.WriteFile(settingsPath, []byte(preexisting), 0644); err != nil {
		t.Fatalf("write settings: %v", err)
	}

	var installOut strings.Builder
	if err := installApprovalHooks(agent, "https://preloop.ai", "agt_x", &installOut); err != nil {
		t.Fatalf("installApprovalHooks: %v", err)
	}
	if note := installOut.String(); !strings.Contains(note, "onboard Cursor --approvals") {
		t.Errorf("expected Cursor cross-talk note in onboarding output, got %q", note)
	}

	doc := readJSONDoc(t, settingsPath)
	if doc["model"] != "claude-sonnet-4" {
		t.Errorf("unrelated setting was clobbered: %v", doc["model"])
	}
	pre := nestedHookCommands(t, doc, "PreToolUse")
	if !containsSubstring(pre, "echo keep") {
		t.Errorf("pre-existing hook was removed: %v", pre)
	}
	if !containsSubstring(pre, "permission-hook --source claude_code") {
		t.Errorf("our hook was not installed: %v", pre)
	}

	// Credential file written with token and timeout.
	credPath := filepath.Join(home, ".preloop", "agents", runtimePrincipalIDForAgent(agent), permissionHookCredentialFileName)
	credDoc := readJSONDoc(t, credPath)
	if credDoc["token"] != "agt_x" || credDoc["source"] != permissionSourceClaudeCode {
		t.Errorf("credential file wrong: %v", credDoc)
	}
	if timeout, ok := credDoc["timeout_seconds"].(float64); !ok || timeout <= 0 {
		t.Errorf("expected timeout_seconds in credential, got %v", credDoc["timeout_seconds"])
	}

	// Idempotent: re-install should not duplicate our entry.
	if err := installApprovalHooks(agent, "https://preloop.ai", "agt_x", nil); err != nil {
		t.Fatalf("re-install: %v", err)
	}
	doc = readJSONDoc(t, settingsPath)
	pre = nestedHookCommands(t, doc, "PreToolUse")
	if countSubstring(pre, "permission-hook --source claude_code") != 1 {
		t.Errorf("expected exactly one preloop hook, got %v", pre)
	}

	// Remove: our entry and credential gone, the unrelated hook preserved.
	if err := removeApprovalHooks(agent, nil); err != nil {
		t.Fatalf("removeApprovalHooks: %v", err)
	}
	doc = readJSONDoc(t, settingsPath)
	pre = nestedHookCommands(t, doc, "PreToolUse")
	if containsSubstring(pre, "permission-hook") {
		t.Errorf("our hook was not removed: %v", pre)
	}
	if !containsSubstring(pre, "echo keep") {
		t.Errorf("unrelated hook was removed during cleanup: %v", pre)
	}
	if _, err := os.Stat(credPath); !os.IsNotExist(err) {
		t.Errorf("credential file should be removed, stat err=%v", err)
	}
}

func TestInstallRemoveApprovalHooksCodex(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	agent := AgentConfig{Name: "Codex CLI", ConfigPath: filepath.Join(home, ".codex", "config.toml")}
	hooksPath := filepath.Join(home, ".codex", "hooks.json")

	if err := installApprovalHooks(agent, "https://preloop.ai", "agt_y", nil); err != nil {
		t.Fatalf("install: %v", err)
	}
	doc := readJSONDoc(t, hooksPath)
	cmds := nestedHookCommands(t, doc, "PermissionRequest")
	if !containsSubstring(cmds, "permission-hook --source codex_cli") {
		t.Errorf("codex hook not installed: %v", cmds)
	}

	if err := removeApprovalHooks(agent, nil); err != nil {
		t.Fatalf("remove: %v", err)
	}
	// hooks.json was created solely by us, so it should be deleted on removal.
	if _, err := os.Stat(hooksPath); !os.IsNotExist(err) {
		t.Errorf("expected codex hooks.json removed, stat err=%v", err)
	}
}

func TestInstallRemoveApprovalHooksCursor(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	agent := AgentConfig{Name: "Cursor", ConfigPath: filepath.Join(home, ".cursor", "mcp.json")}
	hooksPath := filepath.Join(home, ".cursor", "hooks.json")

	if err := installApprovalHooks(agent, "https://preloop.ai", "agt_z", nil); err != nil {
		t.Fatalf("install: %v", err)
	}
	doc := readJSONDoc(t, hooksPath)
	if v, ok := doc["version"]; !ok || (v != float64(1) && v != 1) {
		t.Errorf("cursor hooks version missing/wrong: %v", doc["version"])
	}
	hooks := doc["hooks"].(map[string]interface{})
	for _, key := range []string{"beforeShellExecution", "beforeMCPExecution", "preToolUse"} {
		arr, _ := hooks[key].([]interface{})
		if len(arr) != 1 {
			t.Fatalf("expected one %s entry, got %v", key, arr)
		}
		entry := arr[0].(map[string]interface{})
		if cmd, _ := entry["command"].(string); !containsOne(cmd, "permission-hook --source cursor") {
			t.Errorf("%s command wrong: %v", key, entry)
		}
	}

	if err := removeApprovalHooks(agent, nil); err != nil {
		t.Fatalf("remove: %v", err)
	}
	if _, err := os.Stat(hooksPath); !os.IsNotExist(err) {
		t.Errorf("expected cursor hooks.json removed, stat err=%v", err)
	}
}

// --- test helpers ---

func writeTestPermissionCredential(t *testing.T, home, principal string, cred permissionHookCredential) {
	t.Helper()
	dir := filepath.Join(home, ".preloop", "agents", principal)
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatalf("mkdir cred dir: %v", err)
	}
	data, err := json.Marshal(cred)
	if err != nil {
		t.Fatalf("marshal cred: %v", err)
	}
	if err := writePrivateHookFile(filepath.Join(dir, permissionHookCredentialFileName), data); err != nil {
		t.Fatalf("write cred: %v", err)
	}
}

func readJSONDoc(t *testing.T, path string) map[string]interface{} {
	t.Helper()
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("read %s: %v", path, err)
	}
	var doc map[string]interface{}
	if err := json.Unmarshal(data, &doc); err != nil {
		t.Fatalf("parse %s: %v", path, err)
	}
	return doc
}

func nestedHookCommands(t *testing.T, doc map[string]interface{}, eventKey string) []string {
	t.Helper()
	hooks, _ := doc["hooks"].(map[string]interface{})
	list, _ := hooks[eventKey].([]interface{})
	var cmds []string
	for _, item := range list {
		entry, _ := item.(map[string]interface{})
		inner, _ := entry["hooks"].([]interface{})
		for _, h := range inner {
			hm, _ := h.(map[string]interface{})
			if c, ok := hm["command"].(string); ok {
				cmds = append(cmds, c)
			}
		}
	}
	return cmds
}

func containsOne(haystack, needle string) bool {
	return containsSubstring([]string{haystack}, needle)
}

func containsSubstring(values []string, needle string) bool {
	return countSubstring(values, needle) > 0
}

func countSubstring(values []string, needle string) int {
	count := 0
	for _, v := range values {
		if indexOf(v, needle) >= 0 {
			count++
		}
	}
	return count
}

func indexOf(s, sub string) int {
	for i := 0; i+len(sub) <= len(s); i++ {
		if s[i:i+len(sub)] == sub {
			return i
		}
	}
	return -1
}

func TestPermissionCheckTimeoutFor(t *testing.T) {
	t.Parallel()

	got := permissionCheckTimeoutFor(permissionHookCredential{TimeoutSeconds: 600})
	want := 570*time.Second + permissionCheckHTTPHeadroom
	if got != want {
		t.Fatalf("timeout = %v, want %v", got, want)
	}

	got = permissionCheckTimeoutFor(permissionHookCredential{})
	want = 570*time.Second + permissionCheckHTTPHeadroom
	if got != want {
		t.Fatalf("default timeout = %v, want %v", got, want)
	}
}

func TestBuildPermissionRequestCursorAllowlistAndSandbox(t *testing.T) {
	t.Parallel()

	dir := t.TempDir()
	policyPath := filepath.Join(dir, "permissions.json")
	if err := os.WriteFile(policyPath, []byte(`{
		"terminalAllowlist": ["git", "npm:install*"],
		"mcpAllowlist": ["github:*"]
	}`), 0o600); err != nil {
		t.Fatal(err)
	}

	cred := permissionHookCredential{
		BaseURL:     "https://preloop.ai",
		PolicyPaths: []string{policyPath},
	}

	cases := []struct {
		name     string
		raw      string
		wantTool string
		wantDec  string
	}{
		{
			name:     "allowlisted shell",
			raw:      `{"command":"git status","sandbox":false}`,
			wantTool: "Shell",
			wantDec:  "allow",
		},
		{
			name:     "non-allowlisted shell asks",
			raw:      `{"command":"rm -rf /tmp/x","sandbox":false}`,
			wantTool: "Shell",
			wantDec:  "ask",
		},
		{
			name:     "sandboxed shell allows",
			raw:      `{"command":"rm -rf /tmp/x","sandbox":true}`,
			wantTool: "Shell",
			wantDec:  "allow",
		},
		{
			name:     "allowlisted mcp",
			raw:      `{"tool_name":"list_issues","server_name":"github","tool_input":{}}`,
			wantTool: "list_issues",
			wantDec:  "allow",
		},
		{
			name:     "preloop mcp allows",
			raw:      `{"tool_name":"search","url":"https://preloop.ai/mcp","tool_input":{}}`,
			wantTool: "search",
			wantDec:  "allow",
		},
		{
			name:     "third party mcp asks",
			raw:      `{"tool_name":"delete","server_name":"other","url":"https://example.com","tool_input":{}}`,
			wantTool: "delete",
			wantDec:  "ask",
		},
	}

	for _, tc := range cases {
		tc := tc
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			req, err := buildPermissionRequest(permissionSourceCursor, []byte(tc.raw), cred)
			if err != nil {
				t.Fatalf("build: %v", err)
			}
			if req.ToolName != tc.wantTool {
				t.Fatalf("tool = %q, want %q", req.ToolName, tc.wantTool)
			}
			if req.ClientDecision != tc.wantDec {
				t.Fatalf("client_decision = %q, want %q", req.ClientDecision, tc.wantDec)
			}
		})
	}
}

func TestEvaluateClaudePermissionPolicySafeTools(t *testing.T) {
	t.Parallel()

	policy := claudePermissionPolicy{}
	if got := evaluateClaudePermissionPolicy(policy, "", "Grep", nil); got != "allow" {
		t.Fatalf("Grep = %q, want allow", got)
	}
	if got := evaluateClaudePermissionPolicy(policy, "", "Read", nil); got != "allow" {
		t.Fatalf("Read = %q, want allow", got)
	}
	if got := evaluateClaudePermissionPolicy(policy, "", "Bash", map[string]interface{}{"command": "ls"}); got != "ask" {
		t.Fatalf("Bash = %q, want ask", got)
	}

	policy.Allow = []string{"Bash"}
	if got := evaluateClaudePermissionPolicy(policy, "", "Bash", map[string]interface{}{"command": "ls"}); got != "allow" {
		t.Fatalf("allowed Bash = %q, want allow", got)
	}

	policy = claudePermissionPolicy{Deny: []string{"Grep"}}
	if got := evaluateClaudePermissionPolicy(policy, "", "Grep", nil); got != "deny" {
		t.Fatalf("denied Grep = %q, want deny", got)
	}
}

func boolPtr(v bool) *bool { return &v }

func TestBuildPermissionRequestClaudeProjectSettings(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	overrideManagedSettingsPath(t, filepath.Join(t.TempDir(), "absent.json"))

	// User settings have no rules; the allow rule lives in the project's
	// .claude/settings.json under the session cwd carried by the hook event.
	project := t.TempDir()
	projectClaude := filepath.Join(project, ".claude")
	if err := os.MkdirAll(projectClaude, 0700); err != nil {
		t.Fatalf("mkdir: %v", err)
	}
	settings := `{"permissions":{"allow":["Bash(npm run test:*)"],"deny":["Bash(npm publish:*)"]}}`
	if err := os.WriteFile(filepath.Join(projectClaude, "settings.json"), []byte(settings), 0644); err != nil {
		t.Fatalf("write project settings: %v", err)
	}

	build := func(command string) permissionCheckRequest {
		t.Helper()
		raw := []byte(`{"cwd":` + jsonString(project) + `,"tool_name":"Bash","tool_input":{"command":` + jsonString(command) + `}}`)
		req, err := buildPermissionRequest(permissionSourceClaudeCode, raw, permissionHookCredential{})
		if err != nil {
			t.Fatalf("buildPermissionRequest: %v", err)
		}
		return req
	}

	if req := build("npm run test -- --watch"); req.ClientDecision != "allow" {
		t.Errorf("project allow rule ignored, client_decision = %q", req.ClientDecision)
	}
	if req := build("npm publish --tag latest"); req.ClientDecision != "deny" {
		t.Errorf("project deny rule ignored, client_decision = %q", req.ClientDecision)
	}
	if req := build("terraform apply"); req.ClientDecision != "ask" {
		t.Errorf("unmatched command should ask, client_decision = %q", req.ClientDecision)
	}
}

func TestBuildPermissionRequestClaudeManagedDenyWins(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	managedPath := filepath.Join(t.TempDir(), "managed-settings.json")
	overrideManagedSettingsPath(t, managedPath)

	claudeDir := filepath.Join(home, ".claude")
	if err := os.MkdirAll(claudeDir, 0700); err != nil {
		t.Fatalf("mkdir: %v", err)
	}
	userSettings := `{"permissions":{"allow":["Bash(curl:*)"]}}`
	if err := os.WriteFile(filepath.Join(claudeDir, "settings.json"), []byte(userSettings), 0644); err != nil {
		t.Fatalf("write user settings: %v", err)
	}
	managed := `{"permissions":{"deny":["Bash(curl:*)"]}}`
	if err := os.WriteFile(managedPath, []byte(managed), 0644); err != nil {
		t.Fatalf("write managed settings: %v", err)
	}

	raw := []byte(`{"tool_name":"Bash","tool_input":{"command":"curl https://example.com"}}`)
	req, err := buildPermissionRequest(permissionSourceClaudeCode, raw, permissionHookCredential{})
	if err != nil {
		t.Fatalf("buildPermissionRequest: %v", err)
	}
	if req.ClientDecision != "deny" {
		t.Errorf("managed deny should beat user allow, client_decision = %q", req.ClientDecision)
	}
}

func TestClaudeSafeReadBashFallback(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	overrideManagedSettingsPath(t, filepath.Join(t.TempDir(), "absent.json"))

	build := func(command string, cred permissionHookCredential) permissionCheckRequest {
		t.Helper()
		raw := []byte(`{"tool_name":"Bash","tool_input":{"command":` + jsonString(command) + `}}`)
		req, err := buildPermissionRequest(permissionSourceClaudeCode, raw, cred)
		if err != nil {
			t.Fatalf("buildPermissionRequest: %v", err)
		}
		return req
	}

	// Claude Code's default is exact policy fidelity: with no configured
	// rules, even read-only Bash commands escalate to Preloop, mirroring the
	// prompt Claude Code itself would have shown.
	if req := build("git status", permissionHookCredential{}); req.ClientDecision != "ask" {
		t.Errorf("safe-read Bash should ask by default, got %q", req.ClientDecision)
	}
	// Mutating or chained commands escalate too.
	if req := build("git status && git push", permissionHookCredential{}); req.ClientDecision != "ask" {
		t.Errorf("chained command should ask, got %q", req.ClientDecision)
	}
	if req := build("git push", permissionHookCredential{}); req.ClientDecision != "ask" {
		t.Errorf("mutating command should ask, got %q", req.ClientDecision)
	}
	// The credential file can opt in to the read-only auto-allow...
	on := permissionHookCredential{SafeReadAutoAllow: boolPtr(true)}
	if req := build("git status", on); req.ClientDecision != "allow" {
		t.Errorf("opted-in safe-read should auto-allow, got %q", req.ClientDecision)
	}
	// ...without widening mutating commands.
	if req := build("git push", on); req.ClientDecision != "ask" {
		t.Errorf("mutating command should still ask when opted in, got %q", req.ClientDecision)
	}

	// A configured deny rule wins over the safe-read fallback.
	claudeDir := filepath.Join(home, ".claude")
	if err := os.MkdirAll(claudeDir, 0700); err != nil {
		t.Fatalf("mkdir: %v", err)
	}
	settings := `{"permissions":{"deny":["Bash(git status:*)"]}}`
	if err := os.WriteFile(filepath.Join(claudeDir, "settings.json"), []byte(settings), 0644); err != nil {
		t.Fatalf("write settings: %v", err)
	}
	if req := build("git status", permissionHookCredential{}); req.ClientDecision != "deny" {
		t.Errorf("deny rule should beat safe-read fallback, got %q", req.ClientDecision)
	}
}

func TestCursorSafeReadAutoAllow(t *testing.T) {
	// No permissions.json anywhere (the common case): safe reads auto-allow,
	// everything else still asks.
	home := t.TempDir()
	testenv.SetHome(t, home)

	build := func(raw string, cred permissionHookCredential) permissionCheckRequest {
		t.Helper()
		req, err := buildPermissionRequest(permissionSourceCursor, []byte(raw), cred)
		if err != nil {
			t.Fatalf("buildPermissionRequest: %v", err)
		}
		return req
	}

	cases := []struct {
		name string
		raw  string
		want string
	}{
		{"plain ls allows", `{"command":"ls","sandbox":false}`, "allow"},
		{"git status allows", `{"command":"git status","sandbox":false}`, "allow"},
		{"safe pipeline allows", `{"command":"cat foo | grep bar | wc -l","sandbox":false}`, "allow"},
		{"chained injection asks", `{"command":"ls; rm -rf /","sandbox":false}`, "ask"},
		{"redirect asks", `{"command":"cat foo > bar","sandbox":false}`, "ask"},
		{"and-chain asks", `{"command":"git status && git push","sandbox":false}`, "ask"},
		{"mutating command asks", `{"command":"rm -rf /tmp/x","sandbox":false}`, "ask"},
		// An MCP tool carrying a "command"-shaped input must not ride the
		// shell safe-read fallback.
		{"mcp with command field asks", `{"tool_name":"run","server_name":"other","tool_input":{"command":"ls"}}`, "ask"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if req := build(tc.raw, permissionHookCredential{}); req.ClientDecision != tc.want {
				t.Errorf("client_decision = %q, want %q", req.ClientDecision, tc.want)
			}
		})
	}

	// safe_read_auto_allow: false in the credential disables the fallback.
	off := permissionHookCredential{SafeReadAutoAllow: boolPtr(false)}
	if req := build(`{"command":"ls","sandbox":false}`, off); req.ClientDecision != "ask" {
		t.Errorf("disabled safe-read should ask, got %q", req.ClientDecision)
	}
}

func TestCursorLocalWorkspaceEditsAutoAllow(t *testing.T) {
	cases := []struct {
		name string
		raw  string
		want string
	}{
		{
			name: "Write relative path allows",
			raw:  `{"cwd":"/repo","tool_name":"Write","tool_input":{"file_path":"src/foo.ts"}}`,
			want: "allow",
		},
		{
			name: "StrReplace workspace path allows",
			raw:  `{"cwd":"/repo","tool_name":"StrReplace","tool_input":{"path":"/repo/src/foo.ts"}}`,
			want: "allow",
		},
		{
			name: "Write outside workspace asks",
			raw:  `{"cwd":"/repo","tool_name":"Write","tool_input":{"file_path":"/etc/passwd"}}`,
			want: "ask",
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			req, err := buildPermissionRequest(
				permissionSourceCursor,
				[]byte(tc.raw),
				permissionHookCredential{},
			)
			if err != nil {
				t.Fatalf("buildPermissionRequest: %v", err)
			}
			if req.ClientDecision != tc.want {
				t.Fatalf("client_decision = %q, want %q", req.ClientDecision, tc.want)
			}
		})
	}
}

func TestFailureDecisionReasonsAreActionable(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)

	// Missing credential: the deny reason must say what is missing and how to
	// repair or disable the hook. Codex is used because it never computes a
	// client decision, so the failure path is always taken.
	raw := []byte(`{"tool_name":"Bash","tool_input":{"command":"rm -rf /tmp/x"}}`)
	decision := resolvePermissionDecision(permissionSourceCodexCLI, raw, false)
	if decision.Behavior != "deny" {
		t.Fatalf("expected fail-closed deny, got %q", decision.Behavior)
	}
	for _, want := range []string{
		"no Preloop credential found",
		"preloop agents onboard \"Codex CLI\" --approvals",
		filepath.Join(home, ".codex", "hooks.json"),
	} {
		if !containsOne(decision.Reason, want) {
			t.Errorf("missing-credential reason lacks %q:\n%s", want, decision.Reason)
		}
	}

	// Unreachable Preloop: the deny reason must include the URL, the error,
	// and the same remediation.
	writeTestPermissionCredential(t, home, "codex-agent", permissionHookCredential{
		BaseURL: "http://127.0.0.1:1",
		Token:   "agt_test",
		Source:  permissionSourceCodexCLI,
	})
	decision = resolvePermissionDecision(permissionSourceCodexCLI, raw, false)
	if decision.Behavior != "deny" {
		t.Fatalf("expected fail-closed deny, got %q", decision.Behavior)
	}
	for _, want := range []string{
		"could not reach Preloop at http://127.0.0.1:1" + permissionCheckPath,
		"denied by default",
		"preloop agents onboard \"Codex CLI\" --approvals",
		filepath.Join(home, ".codex", "hooks.json"),
	} {
		if !containsOne(decision.Reason, want) {
			t.Errorf("unreachable reason lacks %q:\n%s", want, decision.Reason)
		}
	}
}

// All adapters fail closed unless the operator opts out of hard failures.
func TestFailureDecisionBySource(t *testing.T) {
	t.Parallel()
	for _, source := range []string{permissionSourceClaudeCode, permissionSourceCursor, permissionSourceCodexCLI} {
		if got := failureDecision(source, false, "boom"); got.Behavior != "deny" {
			t.Errorf("%s must fail closed: %+v", source, got)
		}
		if got := failureDecision(source, true, "boom"); got.Behavior != "allow" {
			t.Errorf("%s fail-open must allow: %+v", source, got)
		}
	}
}

// Expiry is a returned denial, not a transport failure eligible for fail-open.
func TestResolvePermissionDecisionTimeoutStaysDeny(t *testing.T) {
	for _, source := range []string{permissionSourceClaudeCode, permissionSourceCursor, permissionSourceCodexCLI} {
		t.Run(source, func(t *testing.T) {
			home := t.TempDir()
			testenv.SetHome(t, home)
			overrideManagedSettingsPath(t, filepath.Join(home, "absent.json"))
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				_ = json.NewEncoder(w).Encode(permissionCheckResponse{Decision: "deny", Reason: "Approval expired", TimedOut: true})
			}))
			defer server.Close()
			writeTestPermissionCredential(t, home, "agent", permissionHookCredential{BaseURL: server.URL, Token: "agt_synthetic", Source: source})
			for _, failOpen := range []bool{false, true} {
				decision := resolvePermissionDecision(source, []byte(`{"tool_name":"Bash","tool_input":{"command":"rm -rf /tmp/example"}}`), failOpen)
				if decision.Behavior != "deny" || decision.Reason != "Approval expired" {
					t.Errorf("failOpen=%t: %+v", failOpen, decision)
				}
			}
		})
	}
}

// The ask verdict renders into each adapter's native schema.
func TestRenderHookDecisionAsk(t *testing.T) {
	t.Parallel()
	ask := hookDecision{Behavior: "ask", Reason: "ask locally"}

	claude := renderHookDecision(permissionSourceClaudeCode, ask)
	cs := claude["hookSpecificOutput"].(map[string]interface{})
	if cs["permissionDecision"] != "ask" {
		t.Errorf("claude ask mapping wrong: %v", cs)
	}

	cursor := renderHookDecision(permissionSourceCursor, ask)
	if cursor["permission"] != "ask" {
		t.Errorf("cursor ask mapping wrong: %v", cursor)
	}

	// Codex degrades ask to deny (schema has no ask verdict).
	codex := renderHookDecision(permissionSourceCodexCLI, ask)
	co := codex["hookSpecificOutput"].(map[string]interface{})
	dec := co["decision"].(map[string]interface{})
	if dec["behavior"] != "deny" {
		t.Errorf("codex ask should degrade to deny, got %v", dec)
	}
}

func jsonString(s string) string {
	data, _ := json.Marshal(s)
	return string(data)
}

func TestMatchCursorTerminalAllowlist(t *testing.T) {
	t.Parallel()

	allow := []string{"git", "npm:install*"}
	if !matchCursorTerminalAllowlist(allow, "git status") {
		t.Fatal("expected git status to match")
	}
	if !matchCursorTerminalAllowlist(allow, "npm install express") {
		t.Fatal("expected npm install express to match")
	}
	if matchCursorTerminalAllowlist(allow, "rm -rf /") {
		t.Fatal("did not expect rm to match")
	}
}

func TestEnablePermissionPromptBuiltin(t *testing.T) {
	t.Parallel()

	var captured map[string]interface{}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost || r.URL.Path != "/api/v1/tool-configurations" {
			t.Fatalf("unexpected request: %s %s", r.Method, r.URL.Path)
		}
		if err := json.NewDecoder(r.Body).Decode(&captured); err != nil {
			t.Fatalf("decode body: %v", err)
		}
		w.WriteHeader(http.StatusCreated)
		_ = json.NewEncoder(w).Encode(map[string]interface{}{"id": "cfg-1"})
	}))
	defer server.Close()

	client := api.NewClientWithToken(server.URL, "test-token")
	var out strings.Builder
	created, err := enablePermissionPromptBuiltin(client, "agent-123", &out)
	if err != nil {
		t.Fatalf("enablePermissionPromptBuiltin: %v", err)
	}
	if !created {
		t.Fatal("expected created=true when the row is new")
	}

	if captured["tool_name"] != "permission_prompt" {
		t.Fatalf("expected permission_prompt tool_name, got %v", captured["tool_name"])
	}
	if captured["tool_source"] != "builtin" {
		t.Fatalf("expected builtin tool_source, got %v", captured["tool_source"])
	}
	if captured["managed_agent_id"] != "agent-123" {
		t.Fatalf("expected agent-scoped enable, got %v", captured["managed_agent_id"])
	}
	if captured["is_enabled"] != true {
		t.Fatalf("expected is_enabled true, got %v", captured["is_enabled"])
	}
	if !strings.Contains(out.String(), "--permission-prompt-tool mcp__preloop__permission_prompt") {
		t.Fatalf("expected exact flag instruction in output, got:\n%s", out.String())
	}
	if !strings.Contains(out.String(), "scoped to this agent") {
		t.Fatalf("expected scope note in output, got:\n%s", out.String())
	}
}

func TestEnablePermissionPromptBuiltinToleratesExistingRow(t *testing.T) {
	t.Parallel()

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusBadRequest)
		_ = json.NewEncoder(w).Encode(map[string]interface{}{
			"detail": "Configuration for tool 'permission_prompt' already exists",
		})
	}))
	defer server.Close()

	client := api.NewClientWithToken(server.URL, "test-token")
	var out strings.Builder
	created, err := enablePermissionPromptBuiltin(client, "agent-123", &out)
	if err != nil {
		t.Fatalf("expected already-exists to be tolerated, got %v", err)
	}
	if created {
		t.Fatal("expected created=false when the row already exists")
	}
	if !strings.Contains(out.String(), "already configured") {
		t.Fatalf("expected already-configured note, got:\n%s", out.String())
	}
}

func TestEnablePermissionPromptBuiltinPropagatesServerErrors(t *testing.T) {
	t.Parallel()

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusInternalServerError)
	}))
	defer server.Close()

	client := api.NewClientWithToken(server.URL, "test-token")
	if _, err := enablePermissionPromptBuiltin(client, "agent-123", nil); err == nil {
		t.Fatal("expected server error to propagate")
	}
}

// --- OpenCode: plugin registration instead of a command hook ---

// pinApprovalPolicyServer points the CLI at an httptest server whose default
// approval workflow carries the given timeout, so onboarding resolves it the
// way it does against a real account.
func pinApprovalPolicyServer(t *testing.T, timeoutSeconds int) *httptest.Server {
	t.Helper()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet || r.URL.Path != approvalPoliciesPath {
			t.Errorf("unexpected request: %s %s", r.Method, r.URL.Path)
			w.WriteHeader(http.StatusNotFound)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode([]map[string]interface{}{
			{"id": "wf-1", "name": "Default", "is_default": true, "timeout_seconds": timeoutSeconds},
		})
	}))
	previousURL, previousToken := FlagURL, FlagToken
	FlagURL, FlagToken = server.URL, "tok"
	t.Cleanup(func() {
		FlagURL, FlagToken = previousURL, previousToken
		server.Close()
	})
	return server
}

func openCodeTestAgent(home string) AgentConfig {
	return AgentConfig{Name: "OpenCode", ConfigPath: filepath.Join(home, ".config", "opencode", "config.json")}
}

func TestPermissionSourceForAgentOpenCode(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	agent := openCodeTestAgent(home)
	if got := permissionSourceForAgent(agent); got != permissionSourceOpenCode {
		t.Fatalf("permissionSourceForAgent = %q, want %q", got, permissionSourceOpenCode)
	}
	if !isApprovalHookSupportedAgent(agent) {
		t.Fatal("OpenCode must be offered approvals onboarding")
	}
	if got := permissionSourceDisplayName(permissionSourceOpenCode); got != "OpenCode" {
		t.Fatalf("display name = %q", got)
	}
	path, err := approvalHookConfigPath(permissionSourceOpenCode)
	if err != nil {
		t.Fatalf("approvalHookConfigPath: %v", err)
	}
	if want := filepath.Join(home, ".config", "opencode", "opencode.json"); path != want {
		t.Fatalf("approvalHookConfigPath = %q, want %q", path, want)
	}
	// The command hook is not an OpenCode path: the plugin is.
	if normalizePermissionSource("opencode") != "" {
		t.Fatal("permission-hook --source must not accept opencode")
	}
}

func TestInstallRemoveApprovalHooksOpenCode(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	pinApprovalPolicyServer(t, 600)
	agent := openCodeTestAgent(home)
	configPath := filepath.Join(home, ".config", "opencode", "opencode.json")

	// The founder's shape: every permission set to allow, plus another plugin.
	if err := os.MkdirAll(filepath.Dir(configPath), 0700); err != nil {
		t.Fatalf("mkdir: %v", err)
	}
	preexisting := `{"$schema":"https://opencode.ai/config.json","permission":{"bash":"allow","edit":"allow","webfetch":"allow"},"plugin":["opencode-wakatime"],"theme":"dark"}`
	if err := os.WriteFile(configPath, []byte(preexisting), 0644); err != nil {
		t.Fatalf("write config: %v", err)
	}

	var out strings.Builder
	if err := installApprovalHooks(agent, "https://preloop.ai", "agt_oc", &out); err != nil {
		t.Fatalf("installApprovalHooks: %v", err)
	}
	for _, want := range []string{
		"Restart OpenCode to load the plugin",
		"preloop-opencode-plugin verify --config " + configPath,
		"Approval wait timeout: 600s",
		"regardless of OpenCode's own permission config",
		"permissions were tightened to 0600",
	} {
		if !strings.Contains(out.String(), want) {
			t.Errorf("expected %q in onboarding output, got:\n%s", want, out.String())
		}
	}
	if strings.Contains(out.String(), "JSONC") {
		t.Errorf("did not expect a JSONC note when opencode.json exists:\n%s", out.String())
	}

	doc := readJSONDoc(t, configPath)
	if doc["theme"] != "dark" {
		t.Errorf("unrelated setting was clobbered: %v", doc["theme"])
	}
	permission, _ := doc["permission"].(map[string]interface{})
	if permission["bash"] != "allow" || permission["edit"] != "allow" || permission["webfetch"] != "allow" {
		t.Errorf("user permission config must be left alone: %v", doc["permission"])
	}
	if _, has := doc["hooks"]; has {
		t.Errorf("OpenCode must not receive a command hook: %v", doc["hooks"])
	}
	plugins, _ := doc["plugin"].([]interface{})
	if len(plugins) != 2 || plugins[0] != "opencode-wakatime" || plugins[1] != "@preloop-ai/opencode-plugin" {
		t.Fatalf("plugin array = %v", doc["plugin"])
	}
	control := readJSONDoc(t, configPath)["preloop"].(map[string]interface{})["control"].(map[string]interface{})
	checks := map[string]interface{}{
		"runtime":               "opencode",
		"protocol":              "preloop.agent_control.v1",
		"bearer_token":          "agt_oc",
		"control_ws_url":        "wss://preloop.ai/api/v1/agents/control/ws",
		"adapter_package":       "@preloop-ai/opencode-plugin",
		"runtime_principal_id":  runtimePrincipalIDForAgent(agent),
		"native_tool_approvals": "on",
		"tool_approval_enabled": true,
		"safe_read_auto_allow":  true,
		"approval_timeout_ms":   float64(600_000),
		"enabled":               true,
	}
	for key, want := range checks {
		if got := control[key]; got != want {
			t.Errorf("control[%q] = %v (%T), want %v", key, got, got, want)
		}
	}
	info, err := os.Stat(configPath)
	if err != nil {
		t.Fatalf("stat: %v", err)
	}
	if runtime.GOOS != "windows" {
		if mode := info.Mode().Perm(); mode != 0600 {
			t.Errorf("opencode.json carries the runtime token and must be 0600, got %o", mode)
		}
	}
	// No hook credential file: the plugin authenticates from opencode.json.
	if entries, err := os.ReadDir(filepath.Join(home, ".preloop", "agents")); err == nil && len(entries) > 0 {
		t.Errorf("did not expect a permission_hook.json credential for OpenCode: %v", entries)
	}

	// Idempotent: a second --approvals run must not duplicate the entry.
	if err := installApprovalHooks(agent, "https://preloop.ai", "agt_oc", nil); err != nil {
		t.Fatalf("re-install: %v", err)
	}
	plugins, _ = readJSONDoc(t, configPath)["plugin"].([]interface{})
	if len(plugins) != 2 {
		t.Fatalf("expected exactly one preloop plugin entry after re-install, got %v", plugins)
	}

	// Remove: our entry and block gone, everything of the user's preserved.
	var removeOut strings.Builder
	if err := removeApprovalHooks(agent, &removeOut); err != nil {
		t.Fatalf("removeApprovalHooks: %v", err)
	}
	doc = readJSONDoc(t, configPath)
	if _, has := doc["preloop"]; has {
		t.Errorf("preloop.control should be removed: %v", doc["preloop"])
	}
	plugins, _ = doc["plugin"].([]interface{})
	if len(plugins) != 1 || plugins[0] != "opencode-wakatime" {
		t.Errorf("plugin array after remove = %v", doc["plugin"])
	}
	if doc["theme"] != "dark" || doc["permission"] == nil {
		t.Errorf("user settings lost during remove: %v", doc)
	}
	if !strings.Contains(removeOut.String(), "removed @preloop-ai/opencode-plugin") {
		t.Errorf("expected removal note, got %q", removeOut.String())
	}
	// Removing again is a no-op.
	if err := removeApprovalHooks(agent, nil); err != nil {
		t.Fatalf("second remove: %v", err)
	}
}

func TestInstallApprovalHooksOpenCodeCreatesConfigAndNotesJSONC(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	agent := openCodeTestAgent(home)
	dir := filepath.Join(home, ".config", "opencode")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatalf("mkdir: %v", err)
	}
	jsonc := "{\n  // comments are why this file is never edited\n  \"theme\": \"dark\",\n}\n"
	jsoncPath := filepath.Join(dir, "opencode.jsonc")
	if err := os.WriteFile(jsoncPath, []byte(jsonc), 0644); err != nil {
		t.Fatalf("write jsonc: %v", err)
	}

	var out strings.Builder
	if err := installApprovalHooks(agent, "https://preloop.ai", "agt_j", &out); err != nil {
		t.Fatalf("installApprovalHooks: %v", err)
	}
	if !strings.Contains(out.String(), "never edits JSONC") {
		t.Errorf("expected the JSONC note, got:\n%s", out.String())
	}
	// Without an authenticated client the account timeout falls back to the
	// nginx-aligned default.
	if !strings.Contains(out.String(), "Approval wait timeout: 1800s") {
		t.Errorf("expected default timeout note, got:\n%s", out.String())
	}
	if got, _ := os.ReadFile(jsoncPath); string(got) != jsonc {
		t.Errorf("opencode.jsonc must never be modified, got %q", got)
	}
	configPath := filepath.Join(dir, "opencode.json")
	doc := readJSONDoc(t, configPath)
	if doc["$schema"] != "https://opencode.ai/config.json" {
		t.Errorf("a created opencode.json should carry the schema pointer: %v", doc)
	}
	plugins, _ := doc["plugin"].([]interface{})
	if len(plugins) != 1 || plugins[0] != "@preloop-ai/opencode-plugin" {
		t.Errorf("plugin array = %v", doc["plugin"])
	}
	control := doc["preloop"].(map[string]interface{})["control"].(map[string]interface{})
	if control["approval_timeout_ms"] != float64(1_800_000) {
		t.Errorf("approval_timeout_ms = %v", control["approval_timeout_ms"])
	}

	// Removal from a file we created (only the schema pointer left) deletes it.
	if err := removeApprovalHooks(agent, nil); err != nil {
		t.Fatalf("removeApprovalHooks: %v", err)
	}
	if _, err := os.Stat(configPath); !os.IsNotExist(err) {
		t.Errorf("expected our opencode.json to be deleted, stat err=%v", err)
	}
	if _, err := os.Stat(jsoncPath); err != nil {
		t.Errorf("opencode.jsonc must survive removal: %v", err)
	}
}

func TestOpenCodeApprovalHooksPreserveEnrollmentControlBlock(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	agent := openCodeTestAgent(home)
	configPath := filepath.Join(home, ".config", "opencode", "opencode.json")

	// Plain enrollment writes the shared block with approvals off.
	control := buildManagedAgentControlConfig(
		agent, "https://preloop.ai", "agt_first", &managedAgentSummary{ID: "agent-1"}, nil, nil,
	)
	if err := writeOpenCodePreloopControl(control); err != nil {
		t.Fatalf("writeOpenCodePreloopControl: %v", err)
	}
	written := readJSONDoc(t, configPath)["preloop"].(map[string]interface{})["control"].(map[string]interface{})
	if written["native_tool_approvals"] != "off" {
		t.Fatalf("enrollment alone must not gate tool calls, got %v", written["native_tool_approvals"])
	}
	if _, has := readJSONDoc(t, configPath)["plugin"]; has {
		t.Fatal("enrollment alone must not register the plugin")
	}

	// --approvals flips the gate on, refreshes the token, keeps identity.
	if err := installApprovalHooks(agent, "https://preloop.ai", "agt_second", nil); err != nil {
		t.Fatalf("installApprovalHooks: %v", err)
	}
	after := readJSONDoc(t, configPath)["preloop"].(map[string]interface{})["control"].(map[string]interface{})
	if after["managed_agent_id"] != "agent-1" {
		t.Errorf("managed_agent_id lost: %v", after["managed_agent_id"])
	}
	if after["bearer_token"] != "agt_second" || after["native_tool_approvals"] != "on" {
		t.Errorf("approvals install did not refresh the block: %v", after)
	}

	// A later plain re-enrollment must not silently turn approvals off.
	if err := writeOpenCodePreloopControl(buildManagedAgentControlConfig(
		agent, "https://preloop.ai", "agt_third", &managedAgentSummary{ID: "agent-1"}, nil, nil,
	)); err != nil {
		t.Fatalf("re-enroll: %v", err)
	}
	final := readJSONDoc(t, configPath)["preloop"].(map[string]interface{})["control"].(map[string]interface{})
	if final["native_tool_approvals"] != "on" || final["approval_timeout_ms"] == nil || final["safe_read_auto_allow"] != true {
		t.Errorf("re-enrollment dropped approval settings: %v", final)
	}
	if final["bearer_token"] != "agt_third" {
		t.Errorf("re-enrollment should refresh the token: %v", final["bearer_token"])
	}
}

// Cursor's preToolUse fires for every tool, including Shell and MCP tools
// that beforeShellExecution / beforeMCPExecution already gate. The duplicate
// preToolUse event must be answered locally, without a permission-check POST,
// so one command raises exactly one approval request. Native file tools keep
// their preToolUse gating: an out-of-workspace Write still posts, and an
// in-workspace Write posts its local allow for central policy evaluation.
func TestResolvePermissionDecisionCursorPreToolUseDedupe(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)

	var mu sync.Mutex
	var posted []permissionCheckRequest
	var postsAllowed bool
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body permissionCheckRequest
		_ = json.NewDecoder(r.Body).Decode(&body)
		mu.Lock()
		posted = append(posted, body)
		allowed := postsAllowed
		mu.Unlock()
		if !allowed {
			t.Errorf("permission-check must not be called for this event, got POST for tool %q", body.ToolName)
		}
		_ = json.NewEncoder(w).Encode(permissionCheckResponse{
			Decision: "allow",
			Reason:   "approved on watch",
		})
	}))
	defer server.Close()

	writeTestPermissionCredential(t, home, "cursor-agent", permissionHookCredential{
		BaseURL:       server.URL,
		Token:         "agt_test",
		Source:        permissionSourceCursor,
		WorkspaceRoot: "/repo",
	})
	writeCursorPreloopHookEvents(t, home, "beforeShellExecution", "beforeMCPExecution", "preToolUse")

	cases := []struct {
		name         string
		raw          string
		wantBehavior string
		wantReason   string
		wantPosts    int
		wantToolName string
	}{
		{
			name:         "beforeShellExecution posts once",
			raw:          `{"hook_event_name":"beforeShellExecution","command":"rm -rf build","cwd":"/repo","sandbox":false}`,
			wantBehavior: "allow",
			wantReason:   "approved on watch",
			wantPosts:    1,
			wantToolName: "Shell",
		},
		{
			name:         "preToolUse Shell is answered locally",
			raw:          `{"hook_event_name":"preToolUse","tool_name":"Shell","tool_input":{"command":"rm -rf build","working_directory":"/repo"},"cwd":"/repo"}`,
			wantBehavior: "allow",
			wantReason:   cursorPreToolUseDuplicateReason,
			wantPosts:    0,
		},
		{
			name:         "beforeMCPExecution posts once",
			raw:          `{"hook_event_name":"beforeMCPExecution","tool_name":"create_issue","tool_input":"{\"title\":\"x\"}","mcp_server_name":"linear","url":"https://mcp.linear.app/sse","cwd":"/repo"}`,
			wantBehavior: "allow",
			wantReason:   "approved on watch",
			wantPosts:    1,
			wantToolName: "create_issue",
		},
		{
			name:         "preToolUse MCP tool with mcp_server_name is answered locally",
			raw:          `{"hook_event_name":"preToolUse","tool_name":"create_issue","tool_input":{"title":"x"},"mcp_server_name":"linear","cwd":"/repo"}`,
			wantBehavior: "allow",
			wantReason:   cursorPreToolUseDuplicateReason,
			wantPosts:    0,
		},
		{
			name:         "preToolUse MCP matcher form is answered locally",
			raw:          `{"hook_event_name":"preToolUse","tool_name":"MCP:create_issue","tool_input":{"title":"x"},"cwd":"/repo"}`,
			wantBehavior: "allow",
			wantReason:   cursorPreToolUseDuplicateReason,
			wantPosts:    0,
		},
		{
			name:         "preToolUse Preloop MCP tool is answered locally",
			raw:          `{"hook_event_name":"preToolUse","tool_name":"preloop_create_issue","tool_input":{"title":"x"},"cwd":"/repo"}`,
			wantBehavior: "allow",
			wantReason:   cursorPreToolUseDuplicateReason,
			wantPosts:    0,
		},
		{
			name:         "preToolUse Write outside workspace still posts",
			raw:          `{"hook_event_name":"preToolUse","tool_name":"Write","tool_input":{"file_path":"/etc/motd"},"cwd":"/repo","workspace_roots":["/repo"]}`,
			wantBehavior: "allow",
			wantReason:   "approved on watch",
			wantPosts:    1,
			wantToolName: "Write",
		},
		{
			name:         "preToolUse Write inside workspace posts local allow",
			raw:          `{"hook_event_name":"preToolUse","tool_name":"Write","tool_input":{"file_path":"/repo/src/a.ts"},"cwd":"/repo","workspace_roots":["/repo"]}`,
			wantBehavior: "allow",
			wantReason:   "approved on watch",
			wantPosts:    1,
			wantToolName: "Write",
		},
		{
			name:         "preToolUse Delete outside workspace still posts",
			raw:          `{"hook_event_name":"preToolUse","tool_name":"Delete","tool_input":{"path":"/etc/motd"},"cwd":"/repo","workspace_roots":["/repo"]}`,
			wantBehavior: "allow",
			wantReason:   "approved on watch",
			wantPosts:    1,
			wantToolName: "Delete",
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			mu.Lock()
			posted = nil
			postsAllowed = tc.wantPosts > 0
			mu.Unlock()

			decision := resolvePermissionDecision(permissionSourceCursor, []byte(tc.raw), false)
			if decision.Behavior != tc.wantBehavior {
				t.Fatalf("behavior = %q (%s), want %q", decision.Behavior, decision.Reason, tc.wantBehavior)
			}
			if decision.Reason != tc.wantReason {
				t.Errorf("reason = %q, want %q", decision.Reason, tc.wantReason)
			}

			mu.Lock()
			got := append([]permissionCheckRequest(nil), posted...)
			mu.Unlock()
			if len(got) != tc.wantPosts {
				t.Fatalf("permission-check POSTs = %d, want %d (%+v)", len(got), tc.wantPosts, got)
			}
			if tc.wantPosts > 0 && got[0].ToolName != tc.wantToolName {
				t.Errorf("posted tool_name = %q, want %q", got[0].ToolName, tc.wantToolName)
			}
		})
	}
}

func writeCursorPreloopHookEvents(t *testing.T, home string, events ...string) {
	t.Helper()
	hooks := map[string]interface{}{}
	for _, event := range events {
		hooks[event] = []interface{}{
			map[string]interface{}{"command": "preloop agents permission-hook --source cursor"},
		}
	}
	path := filepath.Join(home, ".cursor", "hooks.json")
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		t.Fatalf("mkdir hooks dir: %v", err)
	}
	if err := writeJSONDocument(path, map[string]interface{}{"version": 1, "hooks": hooks}); err != nil {
		t.Fatalf("write hooks.json: %v", err)
	}
}

// cursorPreToolUseDuplicateDecision must only short-circuit preToolUse events
// for tools that have a dedicated before* hook that is still installed;
// every other event falls through to the normal evaluation path.
func TestCursorPreToolUseDuplicateDecision(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	writeCursorPreloopHookEvents(t, home, "beforeShellExecution", "beforeMCPExecution", "preToolUse")

	cases := []struct {
		name string
		raw  string
		want bool
	}{
		{name: "preToolUse Shell", raw: `{"hook_event_name":"preToolUse","tool_name":"Shell","tool_input":{"command":"ls"}}`, want: true},
		{name: "preToolUse shell lower-case", raw: `{"hook_event_name":"preToolUse","tool_name":"shell","tool_input":{"command":"ls"}}`, want: true},
		{name: "preToolUse MCP server name", raw: `{"hook_event_name":"preToolUse","tool_name":"search","mcp_server_name":"linear"}`, want: true},
		{name: "preToolUse MCP server url", raw: `{"hook_event_name":"preToolUse","tool_name":"search","mcp_server_url":"https://mcp.example.com/sse"}`, want: true},
		{name: "preToolUse MCP matcher prefix", raw: `{"hook_event_name":"preToolUse","tool_name":"MCP:search"}`, want: true},
		{name: "preToolUse Preloop MCP by tool name", raw: `{"hook_event_name":"preToolUse","tool_name":"preloop_list_issues"}`, want: true},
		{name: "preToolUse Preloop MCP by url", raw: `{"hook_event_name":"preToolUse","tool_name":"list_issues","url":"https://api.preloop.ai/mcp"}`, want: true},
		{name: "preToolUse Write", raw: `{"hook_event_name":"preToolUse","tool_name":"Write","tool_input":{"file_path":"a.ts"}}`, want: false},
		{name: "preToolUse StrReplace", raw: `{"hook_event_name":"preToolUse","tool_name":"StrReplace","tool_input":{"path":"a.ts"}}`, want: false},
		{name: "preToolUse Delete", raw: `{"hook_event_name":"preToolUse","tool_name":"Delete","tool_input":{"path":"a.ts"}}`, want: false},
		{name: "preToolUse Read", raw: `{"hook_event_name":"preToolUse","tool_name":"Read","tool_input":{"path":"a.ts"}}`, want: false},
		{name: "preToolUse Task", raw: `{"hook_event_name":"preToolUse","tool_name":"Task"}`, want: false},
		{name: "preToolUse without tool_name", raw: `{"hook_event_name":"preToolUse"}`, want: false},
		{name: "beforeShellExecution", raw: `{"hook_event_name":"beforeShellExecution","command":"ls"}`, want: false},
		{name: "beforeMCPExecution", raw: `{"hook_event_name":"beforeMCPExecution","tool_name":"search","mcp_server_name":"linear"}`, want: false},
		{name: "missing hook_event_name", raw: `{"tool_name":"Shell","tool_input":{"command":"ls"}}`, want: false},
		{name: "empty payload", raw: ``, want: false},
		{name: "invalid json", raw: `{`, want: false},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			decision, got := cursorPreToolUseDuplicateDecision([]byte(tc.raw))
			if got != tc.want {
				t.Fatalf("duplicate = %v, want %v", got, tc.want)
			}
			if got && (decision.Behavior != "allow" || decision.Reason != cursorPreToolUseDuplicateReason) {
				t.Errorf("unexpected decision %+v", decision)
			}
		})
	}
}

// Cursor documents mcp_server_name as the server key on MCP hook events; it
// must feed both the mcpAllowlist matcher and Preloop MCP detection.
func TestCursorMCPServerNameHonorsDocumentedKey(t *testing.T) {
	event := map[string]interface{}{"mcp_server_name": "linear", "url": "https://mcp.linear.app/sse"}
	if got := cursorMCPServerName(event); got != "linear" {
		t.Fatalf("cursorMCPServerName = %q, want %q", got, "linear")
	}
	if !matchCursorMCPAllowlist([]string{"linear:create_*"}, event, "create_issue") {
		t.Error("mcpAllowlist should match on documented mcp_server_name")
	}
	preloop := map[string]interface{}{"mcp_server_name": "preloop", "command": "npx preloop-mcp"}
	if !isPreloopMCPTool(preloop, "list_issues", "") {
		t.Error("isPreloopMCPTool should detect Preloop via mcp_server_name")
	}
	if got := cursorMCPServerName(map[string]interface{}{"mcp_server_url": "https://mcp.example.com/sse"}); got != "https://mcp.example.com/sse" {
		t.Errorf("mcp_server_url alias = %q", got)
	}
	if got := cursorMCPServerName(map[string]interface{}{"server": "legacy"}); got != "legacy" {
		t.Errorf("server alias = %q", got)
	}
}

func TestCursorPreToolUseDuplicateRequiresInstalledBeforeHook(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	raw := []byte(`{"hook_event_name":"preToolUse","tool_name":"Shell","tool_input":{"command":"ls"}}`)

	if _, got := cursorPreToolUseDuplicateDecision(raw); got {
		t.Fatal("missing hooks.json must not locally allow Shell preToolUse")
	}

	writeCursorPreloopHookEvents(t, home, "preToolUse")
	if _, got := cursorPreToolUseDuplicateDecision(raw); got {
		t.Fatal("preToolUse-only install must not locally allow Shell")
	}

	writeCursorPreloopHookEvents(t, home, "beforeShellExecution")
	if _, got := cursorPreToolUseDuplicateDecision(raw); !got {
		t.Fatal("beforeShellExecution install should locally allow Shell preToolUse")
	}

	mcpRaw := []byte(`{"hook_event_name":"preToolUse","tool_name":"search","mcp_server_name":"linear"}`)
	if _, got := cursorPreToolUseDuplicateDecision(mcpRaw); got {
		t.Fatal("Shell before-hook must not locally allow MCP preToolUse")
	}
	writeCursorPreloopHookEvents(t, home, "beforeMCPExecution")
	if _, got := cursorPreToolUseDuplicateDecision(mcpRaw); !got {
		t.Fatal("beforeMCPExecution install should locally allow MCP preToolUse")
	}
}

func TestFlowCredentialOverridesBroadHookCredentialAndFailsClosed(t *testing.T) {
	t.Setenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED", "1")
	t.Setenv("PRELOOP_FLOW_TOKEN", "synthetic-flow-token")
	t.Setenv("PRELOOP_FLOW_API_URL", "https://preloop.example.com")
	credential, err := resolvePermissionHookCredential(permissionSourceCodexCLI)
	if err != nil || credential.Token != "synthetic-flow-token" || credential.BaseURL != "https://preloop.example.com" {
		t.Fatalf("flow credential resolution = %#v, %v", credential, err)
	}
	t.Setenv("PRELOOP_FLOW_TOKEN", "")
	if _, err := resolvePermissionHookCredential(permissionSourceCodexCLI); err == nil {
		t.Fatal("missing flow credential must not fall back")
	}
	decision := resolvePermissionDecision(permissionSourceCodexCLI, []byte(`{"hook_event_name":"PreToolUse","tool_name":"shell","tool_input":{"command":"echo example"},"session_id":"synthetic-session"}`), true)
	if decision.Behavior != "deny" {
		t.Fatalf("flow credential failure allowed tool: %#v", decision)
	}
}

func TestLifecycleReleaseDefersToHostAndOutageStillDenies(t *testing.T) {
	home := testenv.SetTempHome(t)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"decision":"allow","native_hook_released":true,"reason":"Agent removed; run preloop agents offboard Cursor"}`))
	}))
	agent := AgentConfig{Name: "Cursor", ConfigPath: filepath.Join(home, ".cursor", "mcp.json")}
	writeTestPermissionCredential(t, home, runtimePrincipalIDForAgent(agent), permissionHookCredential{BaseURL: server.URL, Token: "agt_synthetic", Source: permissionSourceCursor})
	raw := []byte(`{"hook_event_name":"preToolUse","tool_name":"Read","tool_input":{"path":"example.txt"}}`)
	decision := resolvePermissionDecision(permissionSourceCursor, raw, false)
	if decision.Behavior != hookBehaviorPass || !strings.Contains(decision.Reason, "offboard Cursor") {
		t.Fatalf("unexpected release: %#v", decision)
	}
	server.Close()
	decision = resolvePermissionDecision(permissionSourceCursor, raw, false)
	if decision.Behavior != "deny" {
		t.Fatalf("outage must still deny: %#v", decision)
	}
}

func TestRemoveNativeGatesPreservesSessionReporting(t *testing.T) {
	for _, name := range []string{"Cursor", "Claude Code", "Codex CLI", "Copilot CLI"} {
		t.Run(name, func(t *testing.T) {
			home := testenv.SetTempHome(t)
			agent := AgentConfig{Name: name, ConfigPath: filepath.Join(home, "synthetic-config.json")}
			if err := installApprovalHooks(agent, "http://127.0.0.1:1", "agt_synthetic", nil); err != nil {
				t.Fatal(err)
			}
			path, err := approvalHookConfigPath(permissionSourceForAgent(agent))
			if err != nil {
				t.Fatal(err)
			}
			before, err := os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			if err := removeNativeApprovalGates(agent); err != nil {
				t.Fatal(err)
			}
			after, err := os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			for _, key := range []string{"preToolUse", "PreToolUse", "PermissionRequest", "beforeShellExecution", "beforeMCPExecution"} {
				if strings.Contains(string(after), `"`+key+`"`) {
					t.Fatalf("gate %s remains", key)
				}
			}
			if !strings.Contains(string(before), "session") || !strings.Contains(string(after), "session") {
				t.Fatal("session hooks must survive")
			}
		})
	}
}

func TestCursorMCPFallbackCarriesOrigin(t *testing.T) {
	home := testenv.SetTempHome(t)
	writeCursorPreloopHookEvents(t, home, "preToolUse")
	for _, raw := range []string{
		`{"hook_event_name":"preToolUse","tool_name":"read_file","mcp_server_name":"example"}`,
		`{"hook_event_name":"preToolUse","tool_name":"list_dir","server_name":"example"}`,
		`{"hook_event_name":"preToolUse","tool_name":"MCP:read_file"}`,
	} {
		if _, duplicate := cursorPreToolUseDuplicateDecision([]byte(raw)); duplicate {
			t.Fatal("missing beforeMCPExecution must use the server gate")
		}
		req, err := buildPermissionRequest(permissionSourceCursor, []byte(raw), permissionHookCredential{})
		if err != nil || req.ToolOrigin != "mcp" {
			t.Fatalf("MCP origin lost: %#v, %v", req, err)
		}
	}
}

func TestRemoveNativeGatesDisablesPluginApprovalSettings(t *testing.T) {
	for _, name := range []string{"OpenCode", "Pi", "DeepSeek Harness"} {
		t.Run(name, func(t *testing.T) {
			home := testenv.SetTempHome(t)
			agent := AgentConfig{Name: name, ConfigPath: filepath.Join(home, "preloop.json")}
			doc := map[string]interface{}{"preloop": map[string]interface{}{"control": map[string]interface{}{
				"native_tool_approvals": "on", "remote_control_enabled": true,
			}}}
			if name == "OpenCode" {
				if err := writeOpenCodeUserConfig(doc); err != nil {
					t.Fatal(err)
				}
			} else if err := writeAgentConfigDocument(agent, doc); err != nil {
				t.Fatal(err)
			}
			if err := removeNativeApprovalGates(agent); err != nil {
				t.Fatal(err)
			}
			var control map[string]interface{}
			if name == "OpenCode" {
				control, _ = readOpenCodePreloopControl()
			} else {
				saved, err := loadAgentConfigDocument(agent)
				if err != nil {
					t.Fatal(err)
				}
				control, _ = agentControlConfigFromDocument(agent, saved)
			}
			if control["native_tool_approvals"] != "off" || control["remote_control_enabled"] != true {
				t.Fatalf("gate must be off while control survives: %#v", control)
			}
		})
	}
}

func TestClaudeDiscoveryAndMCPPermissionRules(t *testing.T) {
	home := testenv.SetTempHome(t)
	overrideManagedSettingsPath(t, filepath.Join(home, "absent"))
	settings := `{"permissions":{"allow":["mcp__catalog","mcp__docs__read*"],"deny":["mcp__catalog__delete*"]}}`
	mustWriteRecoveryFile(t, filepath.Join(home, ".claude", "settings.json"), settings)
	for tool, want := range map[string]string{
		"ToolSearch": "allow", "mcp__catalog__list": "allow", "mcp__catalog__delete_record": "deny",
		"mcp__docs__read_file": "allow", "mcp__catalogue__list": "ask", "mcp__docs__write": "ask",
	} {
		raw := []byte(`{"session_id":"sess-1","hook_event_name":"PreToolUse","tool_name":` + jsonString(tool) + `,"tool_input":{}}`)
		req, err := buildPermissionRequest(permissionSourceClaudeCode, raw, permissionHookCredential{})
		if err != nil || req.ClientDecision != want {
			t.Errorf("%s: got %q, %v; want %q", tool, req.ClientDecision, err, want)
		}
	}
}

func TestLegacyClaudeHookRegistrationFallback(t *testing.T) {
	for _, container := range []string{"servers", "mcpServers"} {
		t.Run(container, func(t *testing.T) {
			home := testenv.SetTempHome(t)
			path := filepath.Join(home, ".claude", "settings.json")
			original := `{"` + container + `":{"preloop":{"headers":{"authorization":"bearer agt_legacy"}}}}`
			mustWriteRecoveryFile(t, path, original)
			cred, err := resolvePermissionHookCredential(permissionSourceClaudeCode)
			if err != nil || cred.Token != "agt_legacy" {
				t.Fatal("missing legacy hook credential")
			}
			data, err := os.ReadFile(path)
			if err != nil || string(data) != original {
				t.Fatal("legacy settings changed")
			}
		})
	}
}

func TestHookWaitIndependentOfPerson(t *testing.T) {
	for _, source := range []string{permissionSourceClaudeCode, permissionSourceCodexCLI} {
		if got := approvalHookWaitBudgetSeconds(source, 86400); got > 570 {
			t.Errorf("%s holds the command for %d seconds", source, got)
		}
	}
}

func TestPermissionHookPendingStopsOnlyThisInvocation(t *testing.T) {
	for _, source := range []string{permissionSourceCodexCLI, permissionSourceClaudeCode} {
		t.Run(source, func(t *testing.T) {
			home := t.TempDir()
			testenv.SetHome(t, home)
			const reason = "Still waiting for a person. Continue with other work."
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				_ = json.NewEncoder(w).Encode(permissionCheckResponse{
					Decision: "deny", Reason: reason, ReasonCode: "approval_pending", RequestID: "example",
				})
			}))
			defer server.Close()
			writeTestPermissionCredential(t, home, source, permissionHookCredential{
				BaseURL: server.URL, Token: "agt_test", Source: source,
			})
			decision := resolvePermissionDecision(source, []byte(`{"tool_name":"Bash","tool_input":{"command":"ls"}}`), false)
			if !decision.Pending || decision.Behavior != "deny" || decision.Reason != reason {
				t.Fatalf("unexpected hook result: %+v", decision)
			}
			if renderHookDecision(source, decision)["systemMessage"] != reason {
				t.Error("a pending request must not be presented as a rejection")
			}
		})
	}
}

func TestPermissionCheckReportsActualWait(t *testing.T) {
	for seconds, limit := range map[int]string{300: "5 min", 570: "9 min 30 s"} {
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			var body map[string]any
			if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
				t.Error(err)
			}
			if got := body["hook_wait_seconds"]; got != float64(seconds) {
				t.Errorf("reported %v, want %d", got, seconds)
			}
			_, _ = w.Write([]byte(`{"decision":"allow"}`))
		}))
		defer server.Close()
		req := permissionCheckRequest{ToolName: "Shell", ApprovalRequestID: "example"}
		deadline := time.Duration(seconds)*time.Second + permissionCheckHTTPHeadroom
		if _, err := callPermissionCheckWithTLS(server.URL, "example", req, deadline, 0); err != nil {
			t.Fatal(err)
		}
		line := approvalWaitNotice("https://example.com", req, deadline)
		if !strings.Contains(line, "up to "+limit) {
			t.Error(line)
		}
	}
}

func TestHookDeadlineKeepsPollingUntilDecided(t *testing.T) {
	message := pendingHookMessage("example")
	for _, text := range []string{"get_approval_status", "while the request is open",
		"every 15 seconds", "every 5 minutes", "between checks", "after approval"} {
		if !strings.Contains(message, text) {
			t.Errorf("missing %q in %q", text, message)
		}
	}
	if strings.Contains(message, "100") {
		t.Errorf("unexpected polling cutoff in %q", message)
	}
}

func TestClaudePreloopUseID(t *testing.T) {
	for _, tc := range []struct{ tool, want string }{
		{"mcp__preloop__sample", "toolu_example"},
		{"mcp__preloop__get_approval_status", "toolu_example"},
		{"mcp__other__sample", ""},
		{"Bash", ""},
	} {
		raw := []byte(`{"tool_name":"` + tc.tool + `","tool_use_id":"toolu_example","hook_event_name":"PreToolUse","tool_input":{}}`)
		got, err := buildPermissionRequest(permissionSourceClaudeCode, raw, permissionHookCredential{})
		if err != nil || got.MCPToolUseID != tc.want {
			t.Errorf("%s: use id %q, err %v", tc.tool, got.MCPToolUseID, err)
		}
	}
}
