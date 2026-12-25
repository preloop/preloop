package cmd

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func verificationServer(t *testing.T) *reviewPostingServer {
	t.Helper()
	state := &reviewPostingServer{flow: newReviewFlow()}
	state.flow["name"] = "Implementation"
	state.flow["is_enabled"] = false
	config := state.flow["git_clone_config"].(map[string]any)
	config["publication_mode"] = "legacy"
	config["verification"] = map[string]any{
		"mode": "gate", "gate_budget_seconds": 321, "image": "toolchain",
		"profile": map[string]any{
			"version": "v1", "profile_id": "project", "description": "Example", "strip_trailing_whitespace": true,
			"always": []any{}, "rules": []any{map[string]any{"id": "docs", "description": "Documentation", "path_globs": []string{"docs/**"}, "commands": []any{}}},
			"unknown_default": []any{map[string]any{"id": "repository-profile-required", "command": "exit 1", "reason": "Uncovered file", "scope": "unknown", "timeout_seconds": 120}},
		},
	}
	startReviewPostingServer(t, state)
	return state
}

func runVerification(t *testing.T, stdin string, args ...string) (string, error) {
	t.Helper()
	cmd := newFlowVerificationCmd()
	var out bytes.Buffer
	cmd.SetOut(&out)
	cmd.SetErr(&out)
	cmd.SetIn(strings.NewReader(stdin))
	cmd.SetArgs(args)
	err := cmd.Execute()
	return out.String(), err
}

func exportedVerification(t *testing.T) string {
	t.Helper()
	doc, err := runVerification(t, "", "show", reviewFlowID, "--json")
	if err != nil || !json.Valid([]byte(doc)) || strings.Contains(doc, "repositories") || !strings.Contains(doc, "exit 1") {
		t.Fatalf("export: %v %s", err, doc)
	}
	return doc
}

func TestFlowVerificationRoundTrip(t *testing.T) {
	s := verificationServer(t)
	out, err := runVerification(t, "", "show", reviewFlowID)
	for _, want := range []string{"docs/**", "repository-profile-required", "exit 1", "Uncovered file", "120"} {
		if err != nil || !strings.Contains(out, want) {
			t.Fatalf("show missing %q: %v %s", want, err, out)
		}
	}
	doc := exportedVerification(t)
	if _, err := runVerification(t, doc, "apply", reviewFlowID, "-f", "-"); err != nil || len(s.puts) != 0 {
		t.Fatalf("unchanged: %v writes %v", err, s.puts)
	}
	edited := strings.NewReplacer("repository-profile-required", "unit-tests", "exit 1", "make test").Replace(exportedVerification(t))
	file := filepath.Join(t.TempDir(), "profile.json")
	if err := os.WriteFile(file, []byte(edited), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := runVerification(t, "", "apply", reviewFlowID, "--file", file, "--dry-run"); err != nil || len(s.puts) != 0 {
		t.Fatalf("dry run: %v writes %v", err, s.puts)
	}
	if _, err := runVerification(t, edited, "apply", reviewFlowID, "-f", "-"); err != nil {
		t.Fatal(err)
	}
	if len(s.puts) != 1 || len(s.puts[0]) != 1 || s.ifMatch[0] != `"4"` {
		t.Fatalf("conditional PUT: %v %v", s.puts, s.ifMatch)
	}
	cfg := s.puts[0]["git_clone_config"].(map[string]any)
	v := cfg["verification"].(map[string]any)
	p := v["profile"].(map[string]any)
	if cfg["repositories"] == nil || cfg["enabled"] != true || v["mode"] != "gate" || v["image"] != "toolchain" || v["gate_budget_seconds"] != float64(321) || p["strip_trailing_whitespace"] != true || p["description"] != "Example" || p["unknown_default"].([]any)[0].(map[string]any)["command"] != "make test" {
		t.Fatalf("unexpected clone config %v", cfg)
	}
}

func TestFlowVerificationRejectsUnsafeEdits(t *testing.T) {
	s := verificationServer(t)
	doc := exportedVerification(t)
	for _, item := range []struct{ from, to string }{
		{reviewFlowID, reviewExecutionID}, {`"revision": 4`, `"revision": 3`}, {"exit 1", "  "}, {"docs/**", " "},
		{"repository-profile-required", "../bad"}, {"120", "3601"}, {`"rules"`, `"rulse"`},
		{`"unknown_default":`, `"unknown_default": [], "other":`},
	} {
		bad := strings.Replace(doc, item.from, item.to, 1)
		if bad == doc {
			t.Fatalf("missing fixture %s", item.from)
		}
		if _, err := runVerification(t, bad, "apply", reviewFlowID, "--file", "-"); err == nil {
			t.Errorf("accepted %q", item.to)
		}
	}
	if len(s.puts) != 0 {
		t.Fatalf("unexpected writes %v", s.puts)
	}
	s.concurrent = true
	_, err := runVerification(t, strings.Replace(doc, "exit 1", "make test", 1), "apply", reviewFlowID, "-f", "-")
	if err == nil || !strings.Contains(err.Error(), "changed") || len(s.puts) != 1 {
		t.Fatalf("concurrent update: %v %v", err, s.puts)
	}
}

func TestFlowVerificationSharedChecksAndFallback(t *testing.T) {
	check := verificationCheck{ID: "lint", Command: "make lint", Reason: "Quality"}
	e := verificationEdit{FlowID: reviewFlowID, Revision: 4, ProfileID: "project", Always: []verificationCheck{check}, Rules: []verificationRule{}, Fallback: []verificationCheck{check}}
	if err := e.validate(); err != nil {
		t.Fatal(err)
	}
	e.Fallback[0].Command = "different"
	if err := e.validate(); err == nil {
		t.Fatal("conflicting definitions accepted")
	}
	e.Fallback = []verificationCheck{}
	if err := e.validate(); err == nil {
		t.Fatal("empty fallback accepted")
	}
}
