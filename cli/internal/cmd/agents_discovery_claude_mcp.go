package cmd

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
)

// claudeProjectRootLimit bounds how many project roots discovery reads, as
// the extension inventory does.
const claudeProjectRootLimit = 100

// scopedMCPServer is an MCP server Claude Code reads outside its settings
// file. Scope is user or local (both in ~/.claude.json) or project (.mcp.json).
type scopedMCPServer struct {
	Name   string
	Scope  string
	Source string
	Def    MCPDef
}

// withClaudeScopedMCPServers adds the MCP servers Claude Code reads besides
// its settings file to a discovered Claude Code agent: user and local scope
// in ~/.claude.json, and project scope in the .mcp.json of each project root
// that file lists. These are the sources `agents extensions` and
// `agents status --check` read. They count toward the configured routes and
// are listed, but they are never onboarding imports.
func withClaudeScopedMCPServers(home string, agent AgentConfig) AgentConfig {
	if !isClaudeCodeAgent(agent) {
		return agent
	}
	registryPath := claudeUserConfigPath(agent)
	if filepath.Clean(registryPath) == filepath.Clean(agent.ConfigPath) {
		return agent
	}
	shown := homeRelativeConfigPath(home, registryPath)
	routes := inventoryMCPRoutes{Completeness: "complete"}
	if agent.inventoryRoutes != nil {
		routes = *agent.inventoryRoutes
	}
	seen := map[string]bool{}
	for name := range agent.MCPServers {
		seen["user\x00"+name] = true
	}
	add := func(scope, source string, servers map[string]MCPDef) {
		names := make([]string, 0, len(servers))
		for name := range servers {
			names = append(names, name)
		}
		sort.Strings(names)
		for _, name := range names {
			key := scope + "\x00" + source + "\x00" + name
			if scope == "user" {
				key = "user\x00" + name
			}
			if seen[key] {
				continue
			}
			seen[key] = true
			agent.scopedMCPServers = append(agent.scopedMCPServers, scopedMCPServer{Name: name, Scope: scope, Source: source, Def: servers[name]})
			routes.add(inventoryClassifyRoute(name, servers[name], true))
		}
	}

	data, err := os.ReadFile(registryPath)
	if os.IsNotExist(err) {
		agent.inventoryRoutes = &routes
		return agent
	}
	var registry struct {
		MCPServers json.RawMessage            `json:"mcpServers"`
		Projects   map[string]json.RawMessage `json:"projects"`
	}
	if err != nil || len(data) > inventoryConfigLimit || json.Unmarshal(data, &registry) != nil {
		routes.Completeness = "partial"
		agent.inventoryRoutes = &routes
		return agent
	}
	parse := func(raw json.RawMessage) (map[string]MCPDef, bool) {
		if len(raw) == 0 {
			return nil, true
		}
		servers, err := parseServerMapFromJSON(append([]byte(`{"mcpServers":`), append(raw, '}')...))
		return servers, err == nil
	}
	if servers, ok := parse(registry.MCPServers); ok {
		add("user", shown, servers)
	} else {
		routes.Completeness = "partial"
	}
	roots := make([]string, 0, len(registry.Projects))
	for root := range registry.Projects {
		if filepath.IsAbs(root) && filepath.Clean(root) != filepath.Clean(home) {
			roots = append(roots, root)
		}
	}
	sort.Strings(roots)
	if len(roots) > claudeProjectRootLimit {
		roots = roots[:claudeProjectRootLimit]
		routes.Completeness = "partial"
	}
	for _, root := range roots {
		var local struct {
			MCPServers json.RawMessage `json:"mcpServers"`
		}
		if json.Unmarshal(registry.Projects[root], &local) != nil {
			routes.Completeness = "partial"
		} else if servers, ok := parse(local.MCPServers); ok {
			// Local scope is per project: key and label it by the root.
			add("local", root+" in "+shown, servers)
		} else {
			routes.Completeness = "partial"
		}
		projectFile := filepath.Join(root, ".mcp.json")
		projectData, err := os.ReadFile(projectFile)
		switch {
		case os.IsNotExist(err):
		case err != nil || len(projectData) > inventoryConfigLimit:
			routes.Completeness = "partial"
		default:
			servers, err := parseServerMapFromJSON(projectData)
			if err != nil {
				routes.Completeness = "partial"
				continue
			}
			add("project", projectFile, servers)
		}
	}
	agent.inventoryRoutes = &routes
	return agent
}

// writeDiscoveredMCPServers prints the MCP servers of a discovered agent:
// those in its configuration file and, for Claude Code, those it reads from
// ~/.claude.json and project .mcp.json files, with their scope and file.
func writeDiscoveredMCPServers(w io.Writer, agent AgentConfig) {
	total := discoveredMCPServerCount(agent)
	if total == 0 {
		fmt.Fprintln(w, "     No MCP servers configured") //nolint:errcheck
		return
	}
	fmt.Fprintf(w, "     MCP Servers (%d):\n", total) //nolint:errcheck
	names := make([]string, 0, len(agent.MCPServers))
	for name := range agent.MCPServers {
		names = append(names, name)
	}
	sort.Strings(names)
	for _, name := range names {
		if agent.orgPolicy != nil && agent.orgPolicy.excludesLocalMCP(name, agent.MCPServers[name]) {
			fmt.Fprintf(w, "       - %s (%s)\n", name, excludedByOrg) //nolint:errcheck
		} else {
			fmt.Fprintf(w, "       - %s\n", name) //nolint:errcheck
		}
	}
	for _, server := range agent.scopedMCPServers {
		label := fmt.Sprintf("%s (%s, %s)", server.Name, server.Scope, server.Source)
		if agent.orgPolicy != nil && agent.orgPolicy.excludesLocalMCP(server.Name, server.Def) {
			label += " (" + excludedByOrg + ")"
		}
		fmt.Fprintf(w, "       - %s\n", label) //nolint:errcheck
	}
}

// discoveredMCPServerCount is the number of MCP servers discovery lists for
// an agent, including those Claude Code reads outside its settings file.
func discoveredMCPServerCount(agent AgentConfig) int {
	return len(agent.MCPServers) + len(agent.scopedMCPServers)
}
