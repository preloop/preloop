package cmd

import (
	"bytes"
	"encoding/json"
	"io"
	"path/filepath"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
)

// protects=discovery lists the MCP servers Claude Code reads from
// ~/.claude.json and from project .mcp.json files, the same sources as
// agents extensions and agents status --check; fails_when=only settings.json
// is read and discovery prints "No MCP servers configured / managed=0".
func TestClaudeDiscoveryReadsTheSameMCPSourcesAsExtensions(t *testing.T) {
	home := testenv.SetTempHome(t)
	project := filepath.Join(home, "work", "app")
	writeInventoryFixture(t, home, ".claude/settings.json", `{"hooks":{}}`)
	registry := map[string]interface{}{
		"mcpServers": map[string]interface{}{
			"preloop": map[string]interface{}{"type": "http", "url": "https://preloop.example.com/mcp/v1"},
		},
		"projects": map[string]interface{}{
			project: map[string]interface{}{"mcpServers": map[string]interface{}{
				"ref-local": map[string]interface{}{"command": "node", "args": []string{"local.js"}},
			}},
		},
	}
	data, _ := json.Marshal(registry)
	writeInventoryFixture(t, home, ".claude.json", string(data))
	writeInventoryFixture(t, project, ".mcp.json", `{"mcpServers":{"ref-ok":{"command":"node","args":["ok.js"]},"ref-bad":{"type":"http","url":"https://tools.example.com/mcp"}}}`)

	discovered, err := discoverAgentsWithAuth(io.Discard, false, false)
	if err != nil {
		t.Fatal(err)
	}
	var claude *AgentConfig
	for i := range discovered {
		if discovered[i].Name == "Claude Code" {
			claude = &discovered[i]
		}
	}
	if claude == nil {
		t.Fatal("Claude Code not discovered")
	}
	routes := inventoryDiscoveryRoutes(*claude)
	if routes.Managed != 1 || routes.DirectStdio != 2 || routes.DirectRemote != 1 || routes.Completeness != "complete" {
		t.Fatalf("routes %+v, want managed=1 direct stdio=2 direct remote=1", routes)
	}
	if len(claude.MCPServers) != 0 {
		t.Fatalf("servers outside settings.json must not become onboarding imports: %v", claude.MCPServers)
	}
	var out bytes.Buffer
	writeDiscoveredMCPServers(&out, *claude)
	for _, want := range []string{"MCP Servers (4):", "preloop (user, ~/.claude.json)", "ref-local (local, ~/.claude.json)", "ref-ok (project, " + filepath.Join(project, ".mcp.json") + ")"} {
		if !strings.Contains(out.String(), want) {
			t.Fatalf("listing misses %q:\n%s", want, out.String())
		}
	}
	if strings.Contains(out.String(), "No MCP servers configured") {
		t.Fatalf("contradicts the extensions listing:\n%s", out.String())
	}
}
