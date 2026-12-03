package cmd

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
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

// A home that cannot be opened lists nothing, so no kind may claim to be
// complete: the server would otherwise remove every row of that profile.
func TestExtensionKindCompletenessMissingHomeIsPartialEverywhere(t *testing.T) {
	scan := newExtensionScan(filepath.Join(t.TempDir(), "missing-home"), "claude-code", "salt", false)
	if _, codes := scan.collect(false); len(codes) == 0 {
		t.Fatal("missing home looked complete")
	}
	for _, kind := range extensionKinds {
		if got := scan.kindCompleteness()[kind]; got != "partial" {
			t.Fatalf("%s kind = %q for a missing home, want partial", kind, got)
		}
	}
}

// Errors recorded without a kind fail closed, whichever code path set them.
func TestExtensionKindCompletenessUnattributedErrorsFailClosed(t *testing.T) {
	scan := newExtensionScan(t.TempDir(), "claude-code", "salt", false)
	scan.errors["extension_unreadable"] = true
	for _, kind := range extensionKinds {
		if got := scan.kindCompleteness()[kind]; got != "partial" {
			t.Fatalf("%s kind = %q with an unattributed error", kind, got)
		}
	}
}

// Reports carry the per-kind claims; a server from before them rejects the
// field once and receives the same report without it.
func TestKindCompletenessOnTheWireAndOlderServerRetry(t *testing.T) {
	scan := inventoryEnvelope{Completeness: "partial", Apps: []inventoryApp{{
		AppID: "claude-code", Presence: "present", Completeness: "partial", Extensions: []inventoryExtension{},
		KindCompleteness: map[string]string{"command": "complete", "hook": "complete", "mcp_server": "complete", "plugin": "complete", "skill": "partial"},
	}}}
	report := buildAllUsersReport("salt", "machine", "observation", scan, time.Now())
	if len(report.Evidence.Applications) != 1 || report.Evidence.Applications[0].KindCompleteness["skill"] != "partial" {
		t.Fatalf("report dropped kind_completeness: %+v", report.Evidence.Applications)
	}
	var bodies []map[string]any
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]any
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			t.Error(err)
		}
		bodies = append(bodies, body)
		if len(bodies) == 1 {
			w.WriteHeader(422)
			fmt.Fprint(w, `{"detail":[{"loc":["body","evidence","applications",0,"kind_completeness"],"type":"extra_forbidden"}]}`)
			return
		}
		fmt.Fprint(w, `{"received":1}`)
	}))
	defer server.Close()
	if err := postInventoryReport(api.NewClientWithToken(server.URL, "synthetic-token"), report, &discoveryReportResponse{}); err != nil {
		t.Fatal(err)
	}
	if len(bodies) != 2 {
		t.Fatalf("%d requests, want 2", len(bodies))
	}
	app := func(body map[string]any) map[string]any {
		return body["evidence"].(map[string]any)["applications"].([]any)[0].(map[string]any)
	}
	if _, ok := app(bodies[0])["kind_completeness"]; !ok {
		t.Fatal("first request did not carry kind_completeness")
	}
	if _, ok := app(bodies[1])["kind_completeness"]; ok {
		t.Fatal("retry still carried kind_completeness")
	}
	if report.Evidence.Applications[0].KindCompleteness == nil {
		t.Fatal("retry mutated the caller's report")
	}
}
