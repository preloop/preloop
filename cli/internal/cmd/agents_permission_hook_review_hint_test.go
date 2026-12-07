package cmd

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

// TestExtensionReviewHintMatchesServerWording keeps the CLI hook's review
// sentence equal to the one the server puts in the org plugin's deny
// reasons, so both routes word a denial the same way.
func TestExtensionReviewHintMatchesServerWording(t *testing.T) {
	data, err := os.ReadFile(filepath.Join("..", "..", "..", "backend", "tests", "fixtures", "claude_org_plugin", "denial_messages.json"))
	if err != nil {
		t.Fatal(err)
	}
	var messages map[string]string
	if err := json.Unmarshal(data, &messages); err != nil {
		t.Fatal(err)
	}
	if got, want := extensionReviewHintTemplate, messages["review_hint"]; got != want {
		t.Fatalf("review hint drifted from the server:\n got %q\nwant %q", got, want)
	}
	url := "https://example.com/console/settings/compliance/extensions/claude_code/skill/x"
	if got := extensionReviewHint(url); got != "The tool did not run. Ask an administrator to review it in Console > Extensions ("+url+") before asking Claude to retry." {
		t.Fatalf("unexpected hint %q", got)
	}
}
