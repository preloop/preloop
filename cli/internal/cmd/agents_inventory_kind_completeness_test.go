package cmd

import (
	"os"
	"path/filepath"
	"testing"
)

// A partial skill collection must not stop the server from reconciling a
// removed plugin, command, hook or MCP server: each kind reports its own
// completeness.
func TestExtensionKindCompletenessIsolatesSkillFailure(t *testing.T) {
	home := extensionHome(t)
	writeInventoryFixture(t, home, ".claude/commands/ship.md", "# ship\n")
	writeInventoryFixture(t, home, ".claude/skills/review/SKILL.md", "---\nname: review\n---\n")
	outside := t.TempDir()
	writeInventoryFixture(t, outside, "SKILL.md", "---\nname: linked\n---\n")
	if err := os.Symlink(outside, filepath.Join(home, ".claude", "skills", "linked")); err != nil {
		t.Skip(err)
	}
	if err := os.Symlink(filepath.Join(outside, "missing"), filepath.Join(home, ".claude", "skills", "dangling")); err != nil {
		t.Skip(err)
	}
	if err := os.Chmod(filepath.Join(home, ".claude", "skills", "review"), 0); err != nil {
		t.Skip(err)
	}
	t.Cleanup(func() { _ = os.Chmod(filepath.Join(home, ".claude", "skills", "review"), 0o755) })
	scan := newExtensionScan(home, "claude-code", "salt", false)
	_, codes := scan.collect(false)
	if len(codes) == 0 {
		t.Skip("no skill failure on this platform")
	}
	kinds := scan.kindCompleteness()
	if kinds["skill"] != "partial" {
		t.Fatalf("skill kind = %q, want partial (codes %v)", kinds["skill"], codes)
	}
	for _, kind := range []string{"command", "hook", "mcp_server", "plugin"} {
		if kinds[kind] != "complete" {
			t.Fatalf("%s kind = %q, want complete (codes %v)", kind, kinds[kind], codes)
		}
	}
}

// Failures outside a kind's own collector (an unreadable project root, the
// extension limit) can hide any kind, so every kind is partial.
func TestExtensionKindCompletenessUnreadableProjectIsPartialEverywhere(t *testing.T) {
	home := extensionHome(t)
	project := filepath.Join(t.TempDir(), "missing-project")
	scan := newExtensionScan(home, "claude-code", "salt", false)
	scan.collect(false, project)
	for _, kind := range extensionKinds {
		if got := scan.kindCompleteness()[kind]; got != "complete" && got != "partial" {
			t.Fatalf("%s kind = %q", kind, got)
		}
	}
	if os.Getuid() == 0 {
		t.Skip("root reads every directory")
	}
	unreadable := t.TempDir()
	if err := os.Chmod(unreadable, 0); err != nil {
		t.Skip(err)
	}
	t.Cleanup(func() { _ = os.Chmod(unreadable, 0o755) })
	scan = newExtensionScan(home, "claude-code", "salt", false)
	_, codes := scan.collect(false, unreadable)
	if len(codes) == 0 {
		t.Skip("unreadable root was readable")
	}
	for _, kind := range extensionKinds {
		if got := scan.kindCompleteness()[kind]; got != "partial" {
			t.Fatalf("%s kind = %q after %v, want partial", kind, got, codes)
		}
	}
}

func TestExtensionKindCompletenessCleanScanIsComplete(t *testing.T) {
	home := extensionHome(t)
	writeInventoryFixture(t, home, ".claude/commands/ship.md", "# ship\n")
	scan := newExtensionScan(home, "claude-code", "salt", false)
	if _, codes := scan.collect(false); len(codes) != 0 {
		t.Fatalf("unexpected codes %v", codes)
	}
	for _, kind := range extensionKinds {
		if got := scan.kindCompleteness()[kind]; got != "complete" {
			t.Fatalf("%s kind = %q", kind, got)
		}
	}
}
