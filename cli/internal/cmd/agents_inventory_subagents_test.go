package cmd

import (
	"crypto/sha256"
	"encoding/hex"
	"os"
	"path/filepath"
	"slices"
	"testing"
)

func fileSHA(t *testing.T, path string) string {
	t.Helper()
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256(data)
	return "sha256:" + hex.EncodeToString(sum[:])
}

// Custom agents and plugin-provided commands and agents each get an inventory
// row with purpose, scope and the hash a runtime check compares.
func TestCustomAgentsAndPluginComponentsAreInventoried(t *testing.T) {
	home := extensionMetadataHome(t)
	project := t.TempDir()
	writeInventoryFixture(t, home, ".claude/agents/helper.md", "---\nname: user-helper\ndescription: Helps with chores\ntools: Read, Grep\n---\nPRIVATE")
	writeInventoryFixture(t, project, ".claude/agents/reviewer.md", "---\nname: reviewer\ndescription: Reviews changes\n---\nPRIVATE")
	writeInventoryFixture(t, project, ".claude/agents/notes.txt", "not an agent")
	writeClaudePlugin(t, home, "kit", "community", "1.0.0")
	base := ".claude/plugins/marketplaces/community/plugins/kit/"
	writeInventoryFixture(t, home, base+"commands/release.md", "---\ndescription: Cut a release\nallowed-tools: Bash\n---\nPRIVATE")
	writeInventoryFixture(t, home, base+"agents/checker.md", "---\nname: strict-checker\ndescription: Checks a change\n---\nPRIVATE")
	exts, codes := collectDisplayExtensions(home, "claude-code", "", false, project)
	if len(codes) > 0 {
		t.Fatalf("errors: %v", codes)
	}
	got := map[string]inventoryExtension{}
	for _, ext := range exts {
		if ext.Kind == "subagent" || ext.Kind == "command" {
			got[ext.Kind+" "+ext.ID] = ext
		}
	}
	want := map[string]struct{ scope, file, description string }{
		"subagent user-helper":        {"user", filepath.Join(home, ".claude/agents/helper.md"), "Helps with chores"},
		"subagent reviewer":           {"project", filepath.Join(project, ".claude/agents/reviewer.md"), "Reviews changes"},
		"command kit:release":         {"user", filepath.Join(home, base, "commands/release.md"), "Cut a release"},
		"subagent kit:strict-checker": {"user", filepath.Join(home, base, "agents/checker.md"), "Checks a change"},
	}
	for key, w := range want {
		ext, ok := got[key]
		if !ok {
			t.Fatalf("missing %s in %v", key, slices.Collect(func(yield func(string) bool) {
				for k := range got {
					if !yield(k) {
						return
					}
				}
			}))
		}
		if ext.Scope != w.scope || ext.ContentHash != fileSHA(t, w.file) || ext.HashStatus != contentHashOK {
			t.Fatalf("%s: scope=%s hash=%s status=%s", key, ext.Scope, ext.ContentHash, ext.HashStatus)
		}
		if ext.Details == nil || ext.Details.Description != w.description {
			t.Fatalf("%s details: %+v", key, ext.Details)
		}
	}
	// The server accepts only its documented invocation grammar.
	for _, key := range []string{"subagent user-helper", "subagent reviewer", "subagent kit:strict-checker"} {
		if got[key].Details.Invocation != "started by the model as a subagent" {
			t.Fatalf("%s invocation: %q", key, got[key].Details.Invocation)
		}
	}
	if tools := got["subagent user-helper"].Details.AllowedTools; !slices.Equal(tools, []string{"Grep", "Read"}) {
		t.Fatalf("agent tools: %v", tools)
	}
	if len(got) != len(want) {
		t.Fatalf("unexpected rows: %d", len(got))
	}
}
