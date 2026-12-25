package cmd

import (
	"encoding/json"
	"os"
	"slices"
	"testing"
)

func TestReleaseVectors(t *testing.T) {
	data, err := os.ReadFile("../../../backend/tests/fixtures/model_release_vectors.json")
	if err != nil {
		t.Fatal(err)
	}
	var vectors []struct {
		ID, Provider string
		Family       *string
		Version      []int
		Prerelease   bool
	}
	if err := json.Unmarshal(data, &vectors); err != nil {
		t.Fatal(err)
	}
	if len(vectors) < 30 {
		t.Fatalf("expected the shared vectors, got %d", len(vectors))
	}
	for _, vector := range vectors {
		got := parseModelRelease(vector.Provider, vector.ID)
		if vector.Family == nil {
			if got != nil {
				t.Errorf("%s/%s must not parse, got %+v", vector.Provider, vector.ID, got)
			}
			continue
		}
		if got == nil || got.Family != *vector.Family || got.Prerelease != vector.Prerelease ||
			!slices.Equal(got.Version, vector.Version) {
			t.Errorf("%s/%s = %+v, want %s %v", vector.Provider, vector.ID, got, *vector.Family, vector.Version)
		}
	}
}

func TestClaudePinRankingIgnoresContextMarkerAndPreview(t *testing.T) {
	opus := claudeModelFamilies[0]
	for _, tc := range []struct {
		name, want string
		aliases    []string
	}{
		{
			"context marker is not a version part", "anthropic/claude-opus-6",
			[]string{"anthropic/claude-opus-5-6[1m]", "anthropic/claude-opus-6"},
		},
		{
			"marker does not outrank the plain form", "anthropic/claude-opus-6",
			[]string{"anthropic/claude-opus-6[1m]", "anthropic/claude-opus-6"},
		},
		{
			"previews are left out", "anthropic/claude-opus-5-6",
			[]string{"anthropic/claude-opus-5-7-preview", "anthropic/claude-opus-5-6"},
		},
		{"only a preview", "", []string{"anthropic/claude-opus-5-7-preview"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if got := newestAuthorizedFamilyAlias(opus, tc.aliases); got != tc.want {
				t.Errorf("newest = %q, want %q", got, tc.want)
			}
		})
	}
	if got := selectHighestClaudeModelAlias("opus", []string{"claude-opus-5-6", "claude-opus-5-7-preview", "claude-opus-5-5[1m]"}); got != "anthropic/claude-opus-5-6" {
		t.Errorf("live list pick = %q", got)
	}
	models := []aiModelResponse{
		{ProviderName: "anthropic", ModelIdentifier: "claude-opus-5-5[1m]", Name: "Claude 9000"},
		{ProviderName: "anthropic", ModelIdentifier: "claude-opus-5-6", Name: "Opus"},
	}
	if got := resolveClaudeSelectionGatewayModelAlias("opus", models, nil); got != "anthropic/claude-opus-5-6" {
		t.Errorf("catalog pick = %q", got)
	}
}
