package cmd

import (
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"testing"
)

// With approval_policy="never", Codex refuses any MCP tool it would prompt
// for. A flow's writes to its own records must be pre-approved, and nothing
// else may be.
func TestCodexHostExecPreApprovesOnlyFlowOwnWrites(t *testing.T) {
	installCodexHostHook(t)
	previous := FlagURL
	FlagURL = "https://preloop.example.com"
	t.Cleanup(func() { FlagURL = previous })
	job := map[string]any{"prompt": "task"}
	args, _, _, _, err := prepareCodexHostExecSandbox(hostExecProfile{Executable: "codex"}, job, t.TempDir(), t.TempDir(), "token", false)
	if err != nil {
		t.Fatal(err)
	}
	var approved []string
	for _, arg := range args {
		if strings.HasSuffix(arg, `.approval_mode="approve"`) {
			approved = append(approved, arg)
		}
	}
	want := []string{
		`mcp_servers.preloop-flow.tools.put_flow_state.approval_mode="approve"`,
		`mcp_servers.preloop-flow.tools.propose_flow_change.approval_mode="approve"`,
	}
	if !slices.Equal(approved, want) {
		t.Fatalf("pre-approved tools = %v, want %v", approved, want)
	}
	if !slices.Contains(args, `approval_policy="never"`) {
		t.Fatalf("approval policy changed: %v", args)
	}

	args, _, _, _, err = prepareCodexHostExecSandbox(hostExecProfile{Executable: "codex"}, job, t.TempDir(), t.TempDir(), "", false)
	if err != nil {
		t.Fatal(err)
	}
	for _, arg := range args {
		if strings.Contains(arg, "approval_mode") {
			t.Fatalf("approval without an MCP server: %v", args)
		}
	}
}

// The runner's list must match the backend's READ_ONLY_SANDBOX_FLOW_WRITES.
func TestCodexFlowOwnWriteToolsMatchBackend(t *testing.T) {
	source, err := os.ReadFile(filepath.Join("..", "..", "..", "backend", "preloop", "tools", "builtin_defs.py"))
	if err != nil {
		t.Skip("backend source not available:", err)
	}
	block := regexp.MustCompile(`(?s)READ_ONLY_SANDBOX_FLOW_WRITES[^=]*=\s*\((.*?)\)`).FindSubmatch(source)
	if block == nil {
		t.Fatal("READ_ONLY_SANDBOX_FLOW_WRITES not found")
	}
	var backend []string
	for _, m := range regexp.MustCompile(`"([a-z_]+)"`).FindAllSubmatch(block[1], -1) {
		backend = append(backend, string(m[1]))
	}
	if !slices.Equal(backend, codexFlowOwnWriteTools) {
		t.Fatalf("runner %v, backend %v", codexFlowOwnWriteTools, backend)
	}
}
