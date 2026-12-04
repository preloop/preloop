package cmd

import (
	"bytes"
	"strings"
	"testing"
)

func TestRefreshKeepsTheModelWithinAllowedModels(t *testing.T) {
	choices := []gatewayModelChoice{
		{Alias: "preloop/example/fast"},
		{Alias: "preloop/example/allowed-b"},
		{Alias: "preloop/example/allowed-a", Inferred: true},
	}
	allowed := []string{"preloop/example/allowed-a", "preloop/example/allowed-b"}
	for _, tc := range []struct {
		name, latest, want, says string
		choices                  []gatewayModelChoice
	}{
		{"allowed latest model is kept", "preloop/example/allowed-b", "preloop/example/allowed-b", "", choices},
		{"prefers the model in use", "preloop/example/fast", "preloop/example/allowed-a", "the model it uses now", choices},
		{"else an allowed model", "preloop/example/fast", "preloop/example/allowed-b", "an allowed model", choices[:2]},
		{"none allowed: says so", "preloop/example/fast", "preloop/example/fast", "kept preloop/example/fast", choices[:1]},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var notes bytes.Buffer
			got := keepSelectionAllowed(managedModelSelection{Alias: tc.latest, Choices: tc.choices}, allowed, &notes)
			if got.Alias != tc.want || !strings.Contains(notes.String(), tc.says) {
				t.Fatalf("alias = %q, notes = %q", got.Alias, notes.String())
			}
			if tc.says == "" && notes.Len() != 0 {
				t.Fatalf("unexpected note %q", notes.String())
			}
		})
	}
}
