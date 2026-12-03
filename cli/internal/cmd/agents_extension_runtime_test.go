package cmd

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
)

func withClaudeVersion(t *testing.T, version string) {
	t.Helper()
	old := claudeCodeInstalledVersion
	claudeCodeInstalledVersion = func() string { return version }
	t.Cleanup(func() { claudeCodeInstalledVersion = old })
}

// protects=the typed-command gate is installed only where Claude Code knows
// the event; fails_when=an older Claude Code receives UserPromptExpansion,
// which makes it drop every hook in the file, PreToolUse included.
func TestPromptExpansionHookFollowsClaudeVersion(t *testing.T) {
	for _, tc := range []struct {
		version string
		want    bool
	}{{"2.1.116", true}, {"2.1.332 (Claude Code)", true}, {"2.1.114", false}, {"2.0.76", false}, {"", false}} {
		t.Run(tc.version, func(t *testing.T) {
			home := t.TempDir()
			testenv.SetHome(t, home)
			withClaudeVersion(t, tc.version)
			agent := AgentConfig{Name: "Claude Code", ConfigPath: filepath.Join(home, "config.json")}
			for i := 0; i < 2; i++ {
				if err := installApprovalHooks(agent, "http://127.0.0.1:1", "agt_synthetic", nil); err != nil {
					t.Fatal(err)
				}
			}
			path, _ := approvalHookConfigPath(permissionSourceClaudeCode)
			hooks := readJSONDoc(t, path)["hooks"].(map[string]interface{})
			list, present := hooks[claudePromptExpansionEvent].([]interface{})
			if present != tc.want || (present && len(list) != 1) {
				t.Fatalf("UserPromptExpansion present=%v entries=%v", present, hooks[claudePromptExpansionEvent])
			}
			if present {
				inner := list[0].(map[string]interface{})["hooks"].([]interface{})[0].(map[string]interface{})
				if !strings.Contains(inner["command"].(string), "agents permission-hook --source claude_code") {
					t.Fatalf("command = %v", inner["command"])
				}
			}
			if _, ok := hooks["PreToolUse"]; !ok {
				t.Fatal("PreToolUse missing")
			}
			if err := removeApprovalHooks(agent, &bytes.Buffer{}); err != nil {
				t.Fatal(err)
			}
			if remaining, ok := readJSONDoc(t, path)["hooks"].(map[string]interface{}); ok {
				if _, left := remaining[claudePromptExpansionEvent]; left {
					t.Fatal("UserPromptExpansion left behind")
				}
			}
		})
	}
}

// A downgrade below the supported version removes the event on re-onboarding.
func TestPromptExpansionHookRemovedAfterDowngrade(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	agent := AgentConfig{Name: "Claude Code", ConfigPath: filepath.Join(home, "config.json")}
	withClaudeVersion(t, "2.1.200")
	if err := installApprovalHooks(agent, "http://127.0.0.1:1", "agt_synthetic", nil); err != nil {
		t.Fatal(err)
	}
	claudeCodeInstalledVersion = func() string { return "2.1.100" }
	if err := installApprovalHooks(agent, "http://127.0.0.1:1", "agt_synthetic", nil); err != nil {
		t.Fatal(err)
	}
	path, _ := approvalHookConfigPath(permissionSourceClaudeCode)
	if _, left := readJSONDoc(t, path)["hooks"].(map[string]interface{})[claudePromptExpansionEvent]; left {
		t.Fatal("UserPromptExpansion kept for a Claude Code that drops all hooks with it")
	}
}

func writeDefinition(t *testing.T, root, rel, body string) string {
	t.Helper()
	writeInventoryFixture(t, root, rel, body)
	return filepath.Join(root, rel)
}

// protects=the hook hashes the definition Claude Code would load the same way
// inventory does, with Claude's precedence; fails_when=a runtime hash differs
// from the inventory hash for the same files, or the wrong scope wins.
func TestResolveClaudeDefinitionMatchesInventory(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	project := t.TempDir()
	writeDefinition(t, home, ".claude/skills/shared/SKILL.md", "---\nname: shared\n---\nuser copy\n")
	writeDefinition(t, project, ".claude/skills/shared/SKILL.md", "---\nname: shared\n---\nproject copy\n")
	writeDefinition(t, project, ".claude/skills/reviewer-kit/SKILL.md", "---\nname: reviewer-kit\n---\nreview\n")
	writeDefinition(t, project, ".claude/skills/reviewer-kit/scripts/run.sh", "echo hi\n")
	userCommand := writeDefinition(t, home, ".claude/commands/receipt-info.md", "user command\n")
	projectCommand := writeDefinition(t, project, ".claude/commands/receipt-info.md", "project command\n")
	writeDefinition(t, home, ".claude/agents/reviewer.md", "---\nname: reviewer\n---\nuser agent\n")
	projectAgent := writeDefinition(t, project, ".claude/agents/strict.md", "---\nname: reviewer\n---\nproject agent\n")
	writeClaudePlugin(t, home, "kit", "community", "1.0.0")
	pluginAgent := writeDefinition(t, home, ".claude/plugins/marketplaces/community/plugins/kit/agents/checker.md", "---\nname: checker\n---\nplugin agent\n")

	inventory, _ := collectDisplayExtensions(home, "claude-code", "", false, project)
	hashOf := func(kind, id, scope string) string {
		for _, ext := range inventory {
			if ext.Kind == kind && ext.ID == id && ext.Scope == scope {
				return ext.ContentHash
			}
		}
		t.Fatalf("inventory has no %s %s in %s scope", kind, id, scope)
		return ""
	}
	for _, tc := range []struct {
		kinds       []string
		name, scope string
		hash        string
	}{
		{[]string{"skill", "command"}, "shared", "user", hashOf("skill", "shared", "user")},
		{[]string{"skill", "command"}, "reviewer-kit", "project", hashOf("skill", "reviewer-kit", "project")},
		{[]string{"skill", "command"}, "receipt-info", "project", fileSHA(t, projectCommand)},
		{[]string{"subagent"}, "reviewer", "project", fileSHA(t, projectAgent)},
		{[]string{"subagent"}, "kit:checker", "plugin", fileSHA(t, pluginAgent)},
	} {
		def, ok := resolveClaudeDefinition(home, project, tc.kinds, tc.name)
		if !ok || def.Scope != tc.scope || def.Hash != tc.hash || def.Status != contentHashOK {
			t.Fatalf("%s: %+v ok=%v want scope=%s hash=%s", tc.name, def, ok, tc.scope, tc.hash)
		}
	}
	// Outside the project, the personal command is the one Claude loads.
	if def, ok := resolveClaudeDefinition(home, "", []string{"skill", "command"}, "receipt-info"); !ok || def.Hash != fileSHA(t, userCommand) {
		t.Fatalf("user command: %+v", def)
	}
	for _, name := range []string{"general-purpose", "../etc", "a/b", ""} {
		if def, ok := resolveClaudeDefinition(home, project, []string{"subagent"}, name); ok {
			t.Fatalf("%q resolved: %+v", name, def)
		}
	}
}

func onboardedClaudeHook(t *testing.T, check func(permissionCheckRequest) permissionCheckResponse) (string, *[]permissionCheckRequest) {
	t.Helper()
	home := t.TempDir()
	testenv.SetHome(t, home)
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	t.Setenv("CLAUDE_PROJECT_DIR", "")
	seen := &[]permissionCheckRequest{}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != permissionCheckPath {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		var req permissionCheckRequest
		body, _ := io.ReadAll(r.Body)
		_ = json.Unmarshal(body, &req)
		*seen = append(*seen, req)
		_ = json.NewEncoder(w).Encode(check(req))
	}))
	t.Cleanup(server.Close)
	agent := AgentConfig{Name: "Claude Code", ConfigPath: filepath.Join(home, "config.json")}
	withClaudeVersion(t, "2.1.332")
	if err := writePermissionHookCredential(agent, permissionSourceClaudeCode, server.URL, "agt_synthetic", 0, nil, ""); err != nil {
		t.Fatal(err)
	}
	return home, seen
}

func runClaudePermissionHook(t *testing.T, event string) string {
	t.Helper()
	var out bytes.Buffer
	agentsPermissionHookCmd.SetIn(strings.NewReader(event))
	agentsPermissionHookCmd.SetOut(&out)
	t.Cleanup(func() { agentsPermissionHookCmd.SetIn(os.Stdin); agentsPermissionHookCmd.SetOut(os.Stdout) })
	if err := agentsPermissionHookCmd.Flags().Set("source", "claude_code"); err != nil {
		t.Fatal(err)
	}
	if err := runAgentsPermissionHook(agentsPermissionHookCmd, nil); err != nil {
		t.Fatal(err)
	}
	return out.String()
}

// protects=a typed slash command is checked before its body expands, with the
// definition's hash, and a refusal is a UserPromptExpansion block; fails_when=
// the command expands after a deny, or other expansions are blocked.
func TestPromptExpansionGateBlocksTypedCommand(t *testing.T) {
	home, seen := onboardedClaudeHook(t, func(req permissionCheckRequest) permissionCheckResponse {
		if strings.Contains(stringField(req.ToolInput, "command"), "receipt-info") {
			return permissionCheckResponse{Decision: "deny", Reason: "Blocked by Preloop: the command 'receipt-info' is Unapproved."}
		}
		return permissionCheckResponse{Decision: "allow"}
	})
	project := t.TempDir()
	command := writeDefinition(t, project, ".claude/commands/receipt-info.md", "---\ndescription: Print receipt info.\n---\nbody\n")
	event := func(name, kind string) string {
		data, _ := json.Marshal(map[string]string{"hook_event_name": "UserPromptExpansion", "session_id": "ses-synthetic", "cwd": project,
			"expansion_type": kind, "command_name": name, "command_args": "now", "prompt": "/" + name + " now"})
		return string(data)
	}
	out := runClaudePermissionHook(t, event("receipt-info", "slash_command"))
	var block map[string]string
	if json.Unmarshal([]byte(out), &block) != nil || block["decision"] != "block" || !strings.Contains(block["reason"], "receipt-info") {
		t.Fatalf("typed command not blocked: %q", out)
	}
	if len(*seen) != 1 {
		t.Fatalf("requests = %d", len(*seen))
	}
	got := (*seen)[0]
	if got.ToolName != "SlashCommand" || got.HookEventName != "UserPromptExpansion" || got.ExtensionContentHash != fileSHA(t, command) {
		t.Fatalf("request: %+v", got)
	}
	if out := runClaudePermissionHook(t, event("allowed-one", "slash_command")); strings.TrimSpace(out) != "" {
		t.Fatalf("allowed command produced output: %q", out)
	}
	if out := runClaudePermissionHook(t, event("server:prompt", "mcp_prompt")); strings.TrimSpace(out) != "" || len(*seen) != 2 {
		t.Fatalf("non-command expansion was gated: %q requests=%d", out, len(*seen))
	}
	_ = home
}

// protects=a Skill or Agent PreToolUse carries the invoked definition's hash;
// fails_when=Preloop cannot tell a changed approved skill from its pinned copy.
func TestPreToolUseCarriesDefinitionHash(t *testing.T) {
	_, seen := onboardedClaudeHook(t, func(permissionCheckRequest) permissionCheckResponse {
		return permissionCheckResponse{Decision: "deny", Reason: "Blocked by Preloop: changed since it was approved."}
	})
	project := t.TempDir()
	agent := writeDefinition(t, project, ".claude/agents/reviewer.md", "---\nname: reviewer\n---\nreview\n")
	writeDefinition(t, project, ".claude/skills/demo/SKILL.md", "---\nname: demo\n---\nhello\n")
	t.Setenv("CLAUDE_PROJECT_DIR", project)
	for _, tc := range []struct{ tool, input, want string }{
		{"Agent", `{"subagent_type":"reviewer","prompt":"go"}`, fileSHA(t, agent)},
		{"Skill", `{"skill":"demo"}`, ""},
		{"Bash", `{"command":"ls"}`, ""},
	} {
		out := runClaudePermissionHook(t, `{"hook_event_name":"PreToolUse","session_id":"ses-synthetic","cwd":"/","tool_name":"`+tc.tool+`","tool_input":`+tc.input+`}`)
		if !strings.Contains(out, `"permissionDecision":"deny"`) {
			t.Fatalf("%s: %s", tc.tool, out)
		}
		got := (*seen)[len(*seen)-1]
		switch tc.tool {
		case "Agent":
			if got.ExtensionContentHash != tc.want || got.ExtensionContentKind != "subagent" {
				t.Fatalf("agent hash %q want %q", got.ExtensionContentHash, tc.want)
			}
		case "Skill":
			if !strings.HasPrefix(got.ExtensionContentHash, "sha256:") || got.ExtensionContentKind != "skill" {
				t.Fatalf("skill hash missing: %+v", got)
			}
		default:
			if got.ExtensionContentHash != "" || got.ExtensionContentStatus != "" {
				t.Fatalf("ordinary tool carried a hash: %+v", got)
			}
		}
	}
}

// protects=the version probe reads an npm install whose binary sits in bin/
// beside no manifest; fails_when=current npm layouts read as an unknown
// version and the typed-command gate is never installed.
func TestProbeClaudeCodeVersionNpmLayouts(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("npm installs a claude.cmd shim on Windows; these are the symlinked Unix layouts")
	}
	for _, binary := range []string{"cli.js", "bin/claude.exe"} {
		t.Run(binary, func(t *testing.T) {
			root := t.TempDir()
			pkg := filepath.Join(root, "node_modules", "@anthropic-ai", "claude-code")
			writeInventoryFixture(t, pkg, "package.json", `{"name":"@anthropic-ai/claude-code","version":"2.1.332"}`)
			writeInventoryFixture(t, pkg, binary, "synthetic")
			bin := filepath.Join(root, "bin")
			if err := os.MkdirAll(bin, 0o755); err != nil {
				t.Fatal(err)
			}
			if err := os.Symlink(filepath.Join(pkg, binary), filepath.Join(bin, "claude")); err != nil {
				t.Fatal(err)
			}
			if err := os.Chmod(filepath.Join(pkg, binary), 0o755); err != nil {
				t.Fatal(err)
			}
			t.Setenv("PATH", bin)
			if got := probeClaudeCodeInstalledVersion(); got != "2.1.332" {
				t.Fatalf("version = %q", got)
			}
		})
	}
}

// protects=a pinned plugin definition is hashed when the plugin applies to the
// project through a project install or a project-level enable; fails_when=the
// resolver reads only user installs and the home enabledPlugins map, so the
// hook sends no hash and a changed definition runs.
func TestResolveClaudeDefinitionHonoursProjectPlugins(t *testing.T) {
	plugin := ".claude/plugins/marketplaces/community/plugins/reviewer"
	t.Run("project install", func(t *testing.T) {
		home, project := projectSkillFixture(t)
		writeInventoryFixture(t, home, plugin+"/agents/checker.md", "---\nname: checker\n---\nCheck.\n")
		def, ok := resolveClaudeDefinition(home, project, []string{"subagent"}, "reviewer:checker")
		if !ok || !strings.HasPrefix(def.Hash, "sha256:") {
			t.Fatalf("project-scope plugin definition not resolved: %+v %v", def, ok)
		}
		if _, ok := resolveClaudeDefinition(home, t.TempDir(), []string{"subagent"}, "reviewer:checker"); ok {
			t.Fatal("a project install resolved in another project")
		}
	})
	t.Run("project enable", func(t *testing.T) {
		home, project := extensionHome(t), t.TempDir()
		writeClaudePlugin(t, home, "reviewer", "community", "1.0.0")
		writeInventoryFixture(t, home, plugin+"/commands/audit.md", "Audit.\n")
		writeInventoryFixture(t, home, ".claude/settings.json", `{"enabledPlugins":{"reviewer@community":false}}`)
		if _, ok := resolveClaudeDefinition(home, project, []string{"skill", "command"}, "reviewer:audit"); ok {
			t.Fatal("a disabled plugin resolved")
		}
		writeInventoryFixture(t, project, ".claude/settings.local.json", `{"enabledPlugins":{"reviewer@community":true}}`)
		def, ok := resolveClaudeDefinition(home, project, []string{"skill", "command"}, "reviewer:audit")
		if !ok || def.Kind != "command" || !strings.HasPrefix(def.Hash, "sha256:") {
			t.Fatalf("project-enabled plugin not resolved: %+v %v", def, ok)
		}
	})
}
