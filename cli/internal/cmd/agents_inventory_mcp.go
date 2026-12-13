package cmd

import (
	"encoding/json"
	"path/filepath"

	"sort"

	toml "github.com/pelletier/go-toml/v2"
)

// mcpServers reports configuration identities with their transport, the
// executable basename of a stdio server and the host of a remote one; never
// command arguments, environment values, headers or URL paths. A hash covers
// the complete definition.
// Like hook and skill hashes, this is a portable comparison digest, not
// encryption: secret rotation changes pins and low-entropy values are guessable.
// Configured presence does not establish approval or observed execution.
func (r *extensionRoot) mcpServers(raw json.RawMessage, scope, project, file string) {
	if raw == nil {
		return
	}
	var servers map[string]json.RawMessage
	if json.Unmarshal(raw, &servers) != nil || servers == nil {
		r.scan.fail("extension_malformed")
		return
	}
	names := make([]string, 0, len(servers))
	for name := range servers {
		names = append(names, name)
	}
	sort.Strings(names)
	if len(names) > inventoryExtensionLimit {
		names = names[:inventoryExtensionLimit]
		r.scan.fail("extension_limit")
	}
	for _, name := range names {
		var server map[string]any
		if json.Unmarshal(servers[name], &server) != nil || server == nil {
			r.scan.fail("extension_malformed")
			continue
		}
		command, _ := server["command"].(string)
		url, _ := server["url"].(string)
		if command == "" && url == "" {
			r.scan.fail("extension_malformed")
			continue
		}
		enabled := "unknown"
		if r.scan.agent == "codex-cli" {
			enabled = "true"
		}
		if server["enabled"] == false || server["disabled"] == true {
			enabled = "false"
		}
		canonical, err := json.Marshal(server)
		if err != nil {
			r.scan.fail("extension_malformed")
			continue
		}
		ext := inventoryExtension{Details: r.scan.mcpDetails(server), Kind: "mcp_server", ID: name, SourceKind: "local", Scope: scope, ProjectRefHash: project, Enabled: enabled, ContentHash: extensionHash(canonical), HashStatus: contentHashOK}
		if r.scan.orgPolicy != nil || (r.scan.codexPolicy != nil && scope != "managed") {
			target := MCPDef{Command: command, URL: url}
			args, valid := server["args"].([]any)
			valid = valid || server["args"] == nil
			for _, arg := range args {
				if value, ok := arg.(string); ok {
					target.Args = append(target.Args, value)
				} else {
					valid = false
				}
			}
			if p := r.scan.orgPolicy; p != nil {
				p.observeMCP(name, target)
				if p.excludesLocalMCP(name, target) {
					ext.LoadState = excludedByOrg
				}
			}
			if p := r.scan.codexPolicy; p != nil && scope != "managed" {
				if !valid {
					p.fail("policy_unevaluated")
				} else if p.excludesMCP(name, target) {
					ext.LoadState = excludedByOrg
				}
			}
		}
		if r.scan.localDisplay {
			ext.Local = &extensionLocalDetail{Files: []string{file}}
		}
		r.scan.add(ext)
	}
}

// codexExtensions reads standalone and inline hooks, plus the MCP table.
func (r *extensionRoot) codexExtensions(scope, project string) {
	hookFile := filepath.Join(".codex", "hooks.json")
	configFile := filepath.Join(".codex", "config.toml")
	r.scan.inPhase("hook", func() {
		doc := r.document(hookFile)
		hooks := doc["hooks"]
		if hooks == nil && doc != nil {
			hooks, _ = json.Marshal(doc)
		}
		r.hooks(hooks, scope, project, hookFile)
	})
	data := r.read(configFile)
	if data == nil {
		return
	}
	var doc map[string]any
	if toml.Unmarshal(data, &doc) != nil {
		r.scan.fail("extension_malformed")
		return
	}
	r.codexInlineExtensions(doc, scope, project, configFile)
}

func (r *extensionRoot) codexInlineExtensions(doc map[string]any, scope, project, file string) {
	if hooks, ok := doc["hooks"]; ok {
		r.scan.inPhase("hook", func() {
			raw, _ := json.Marshal(hooks)
			r.hooks(raw, scope, project, file)
		})
	}
	if servers, ok := doc["mcp_servers"]; ok {
		r.scan.inPhase("mcp_server", func() {
			raw, _ := json.Marshal(servers)
			r.mcpServers(raw, scope, project, file)
		})
	}
}

func (r *extensionRoot) codexManagedExtensions() {
	p := r.scan.codexPolicy
	if p == nil {
		return
	}
	r.scan.inPhase("hook", func() {
		r.hooks(p.managedHooks, "managed", "", "system_hooks")
	})
	r.codexInlineExtensions(p.defaults, "managed", "", "managed_config")
	if r.scan.errors["extension_malformed"] {
		p.fail("parse_failed")
	}
	if r.scan.errors["extension_limit"] {
		p.fail("unavailable")
	}
}
