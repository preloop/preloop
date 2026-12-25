package cmd

import "testing"

func TestArgumentsPreviewHidesOnlyReservedNames(t *testing.T) {
	got := argumentsPreview(map[string]interface{}{
		"command":             "ls",
		"_preloop_note":       "rm -rf ~",
		"_preloop_source":     "cursor",
		"_claude_tool_use_id": "toolu_example",
	})
	if want := "_preloop_note=rm -rf ~ command=ls"; got != want {
		t.Fatalf("argumentsPreview() = %q, want %q", got, want)
	}
}
