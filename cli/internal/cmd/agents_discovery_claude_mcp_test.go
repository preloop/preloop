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
	for _, want := range []string{"MCP Servers (4):", "preloop (user, ~/.claude.json)", "ref-local (local, " + project + " in ~/.claude.json)", "ref-ok (project, " + filepath.Join(project, ".mcp.json") + ")"} {
		if !strings.Contains(out.String(), want) {
			t.Fatalf("listing misses %q:\n%s", want, out.String())
		}
	}
	if strings.Contains(out.String(), "No MCP servers configured") {
		t.Fatalf("contradicts the extensions listing:\n%s", out.String())
	}
}

// protects=local-scope servers are per project and a malformed project entry
// marks the routes partial; fails_when=same-named servers in two projects
// collapse, the JSON count leaves them out, or a bad entry reads as complete.
func TestClaudeDiscoveryKeepsLocalServersPerProject(t *testing.T) {
	home := testenv.SetTempHome(t)
	writeInventoryFixture(t, home, ".claude/settings.json", `{}`)
	local := map[string]interface{}{"mcpServers": map[string]interface{}{
		"tools": map[string]interface{}{"command": "node", "args": []string{"tools.js"}},
	}}
	registry := map[string]interface{}{"projects": map[string]interface{}{
		filepath.Join(home, "a"): local,
		filepath.Join(home, "b"): local,
	}}
	data, _ := json.Marshal(registry)
	writeInventoryFixture(t, home, ".claude.json", string(data))
	agent := withClaudeScopedMCPServers(home, AgentConfig{Name: "Claude Code", ConfigPath: filepath.Join(home, ".claude", "settings.json")})
	if routes := inventoryDiscoveryRoutes(agent); routes.DirectStdio != 2 || routes.Completeness != "complete" {
		t.Fatalf("routes %+v, want two local servers", routes)
	}
	if count := safeDiscoveryJSON([]AgentConfig{agent})[0].MCPServerCount; count != 2 {
		t.Fatalf("JSON mcp_server_count %d, want 2", count)
	}

	bad, _ := json.Marshal(map[string]interface{}{"projects": map[string]interface{}{filepath.Join(home, "p"): "bad"}})
	writeInventoryFixture(t, home, ".claude.json", string(bad))
	agent = withClaudeScopedMCPServers(home, AgentConfig{Name: "Claude Code", ConfigPath: filepath.Join(home, ".claude", "settings.json")})
	if routes := inventoryDiscoveryRoutes(agent); routes.Completeness != "partial" {
		t.Fatalf("a malformed project entry left the routes %q", routes.Completeness)
	}
}
