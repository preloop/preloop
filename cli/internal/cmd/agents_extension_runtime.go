package cmd

// Runtime checks of the skill, command or subagent a Claude Code call
// invokes. The hook resolves the definition Claude Code would load from disk
// and hashes it exactly as inventory does, so Preloop can compare it with the
// hashes a lead approved. Claude Code only runs the copy on disk: a changed
// definition is denied until its new hash is reviewed, never swapped for the
// approved copy.
//
// Typed slash commands never reach PreToolUse. Claude Code 2.1.116 added the
// UserPromptExpansion event, which fires before a typed command's body is
// expanded and can block it. Older builds ignore every hook in a settings file
// that names an event they do not know, so the event is only installed when
// the installed Claude Code is new enough.

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
)

// claudeCodeFirstPromptExpansionVersion is the first Claude Code build with
// the UserPromptExpansion hook event.
const claudeCodeFirstPromptExpansionVersion = "2.1.116"

const claudePromptExpansionEvent = "UserPromptExpansion"

// claudeCodeVersionAtLeast reports whether version is at least minimum. An
// empty or unparsable version is treated as older.
func claudeCodeVersionAtLeast(version, minimum string) bool {
	version = strings.TrimSpace(version)
	if idx := strings.IndexAny(version, "-+ "); idx >= 0 {
		version = version[:idx]
	}
	key := modelVersionSortKey(version)
	if version == "" || len(key) == 0 {
		return false
	}
	return compareVersionSortKeys(key, modelVersionSortKey(minimum)) >= 0
}

// claudeCodeSupportsPromptExpansionHook reports whether the installed Claude
// Code can run a UserPromptExpansion hook without discarding the others.
func claudeCodeSupportsPromptExpansionHook() bool {
	return claudeCodeVersionAtLeast(claudeCodeInstalledVersion(), claudeCodeFirstPromptExpansionVersion)
}

// claudeDefinition is the on-disk definition a call invokes.
type claudeDefinition struct {
	Kind, ID, Scope, Hash, Status string
}

// claudeCallTarget returns the definition kinds, in Claude Code's lookup
// order, and the name a Skill, SlashCommand or Agent call invokes.
func claudeCallTarget(toolName string, input map[string]interface{}) ([]string, string) {
	switch toolName {
	case "Skill", "SlashCommand":
		name := firstNonEmptyString(stringField(input, "skill"), stringField(input, "command"))
		name = strings.TrimPrefix(strings.TrimSpace(name), "/")
		if fields := strings.Fields(name); len(fields) > 0 {
			return []string{"skill", "command"}, fields[0]
		}
	case "Agent", "Task":
		if name := strings.TrimSpace(stringField(input, "subagent_type")); name != "" {
			return []string{"subagent"}, name
		}
	}
	return nil, ""
}

// resolveClaudeDefinition finds the definition Claude Code would load for a
// name and hashes it as inventory does. A plugin definition is named
// "plugin:name". For the same name, a personal skill wins over a project
// skill, and a project command or agent wins over a personal one.
func resolveClaudeDefinition(home, projectDir string, kinds []string, name string) (claudeDefinition, bool) {
	if name == "" || len(name) > 128 || strings.ContainsAny(name, `/\`) || strings.Contains(name, "..") || home == "" {
		return claudeDefinition{}, false
	}
	scan := newExtensionScan(home, "claude-code", "", true)
	scan.want = name
	scan.hashOnly = true
	found := []inventoryExtension{}
	plugin := strings.Contains(name, ":")
	if root := scan.open(home); root != nil {
		if plugin {
			settings := root.document(filepath.Join(".claude", "settings.json"))
			overrides := claudeProjectPluginOverrides(scan, projectDir, home)
			for _, ext := range root.claudePlugins(root.extensionEnabled(settings), false) {
				if ext.Scope == "project" {
					// A project or local install applies only to its own project.
					if path := scan.projectPaths[ext.ProjectRefHash]; projectDir == "" || !sameDirectory(path, projectDir) {
						continue
					}
				} else if value, ok := overrides[ext.ID]; ok {
					ext.Enabled = "false"
					if value {
						ext.Enabled = "true"
					}
				}
				if ext.Enabled == "false" {
					continue
				}
				for _, bundled := range ext.Bundled {
					bundled.Scope = "plugin"
					found = append(found, bundled)
				}
			}
		} else {
			root.localFiles(filepath.Join(".claude", "skills"), "user", "", true)
			root.localFiles(filepath.Join(".claude", "commands"), "user", "", false)
			root.localAgents(filepath.Join(".claude", "agents"), "user", "")
		}
		root.root.Close()
	}
	if !plugin && projectDir != "" && filepath.IsAbs(projectDir) && !sameDirectory(home, projectDir) {
		if project := scan.open(projectDir); project != nil {
			project.localFiles(filepath.Join(".claude", "skills"), "project", "", true)
			project.localFiles(filepath.Join(".claude", "commands"), "project", "", false)
			project.localAgents(filepath.Join(".claude", "agents"), "project", "")
			project.root.Close()
		}
	}
	found = append(found, scan.extensions...)
	for _, kind := range kinds {
		order := []string{"plugin", "project", "user"}
		if kind == "skill" {
			order = []string{"plugin", "user", "project"}
		}
		for _, scope := range order {
			for _, ext := range found {
				if ext.Kind == kind && ext.ID == name && ext.Scope == scope {
					return claudeDefinition{Kind: kind, ID: name, Scope: scope, Hash: ext.ContentHash, Status: ext.HashStatus}, true
				}
			}
		}
	}
	return claudeDefinition{}, false
}

// claudeProjectPluginOverrides is the project's enabledPlugins map, with the
// local settings file applied over the shared one.
func claudeProjectPluginOverrides(scan *extensionScan, projectDir, home string) map[string]bool {
	overrides := map[string]bool{}
	if projectDir == "" || !filepath.IsAbs(projectDir) || sameDirectory(home, projectDir) {
		return overrides
	}
	project := scan.open(projectDir)
	if project == nil {
		return overrides
	}
	defer project.root.Close()
	for _, file := range []string{"settings.json", "settings.local.json"} {
		for id, value := range project.extensionEnabled(project.document(filepath.Join(".claude", file))) {
			overrides[id] = value
		}
	}
	return overrides
}

func sameDirectory(a, b string) bool {
	left, errLeft := os.Stat(a)
	right, errRight := os.Stat(b)
	return errLeft == nil && errRight == nil && os.SameFile(left, right)
}

// claudeProjectDir is the project Claude Code loads definitions from: the
// directory it names for hooks, else the event's working directory.
func claudeProjectDir(cwd string) string {
	if dir := strings.TrimSpace(os.Getenv("CLAUDE_PROJECT_DIR")); dir != "" {
		return dir
	}
	return strings.TrimSpace(cwd)
}

// attachClaudeDefinitionHash adds the invoked definition's hash, or why it
// has none, to a Claude Code permission request. Ordinary tools are left as
// they are, and nothing is added when no definition is found.
func attachClaudeDefinitionHash(req *permissionCheckRequest) {
	kinds, name := claudeCallTarget(req.ToolName, req.ToolInput)
	if len(kinds) == 0 {
		return
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return
	}
	def, ok := resolveClaudeDefinition(home, claudeProjectDir(req.Cwd), kinds, name)
	if !ok {
		return
	}
	if def.Hash != "" && def.Status == contentHashOK {
		req.ExtensionContentHash = def.Hash
		req.ExtensionContentKind = def.Kind
		return
	}
	if def.Status == contentHashTooLarge || def.Status == contentHashUnreadable {
		req.ExtensionContentStatus = def.Status
		req.ExtensionContentKind = def.Kind
	}
}

// promptExpansionEvent is the part of a UserPromptExpansion event the gate
// reads.
type promptExpansionEvent struct {
	HookEventName string `json:"hook_event_name"`
	ExpansionType string `json:"expansion_type"`
	CommandName   string `json:"command_name"`
}

// claudePromptExpansionCommand returns the command a typed slash command
// expands, or "" for any other event or expansion.
func claudePromptExpansionCommand(raw []byte) (string, bool) {
	var event promptExpansionEvent
	if json.Unmarshal(raw, &event) != nil || event.HookEventName != claudePromptExpansionEvent {
		return "", false
	}
	name := strings.TrimPrefix(strings.TrimSpace(event.CommandName), "/")
	if event.ExpansionType != "slash_command" || name == "" || strings.ContainsAny(name, " \t\n") {
		return "", true
	}
	return name, true
}

// writePromptExpansionDecision answers a UserPromptExpansion event: nothing
// lets the command expand, a block stops it before the model sees its body.
func writePromptExpansionDecision(out io.Writer, decision hookDecision) error {
	if decision.Behavior != "deny" {
		return nil
	}
	reason := strings.TrimSpace(decision.Reason)
	if reason == "" {
		reason = "Blocked by Preloop."
	}
	data, err := json.Marshal(map[string]string{"decision": "block", "reason": reason})
	if err != nil {
		return err
	}
	_, err = fmt.Fprintln(out, string(data))
	return err
}
