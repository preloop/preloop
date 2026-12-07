package cmd

import (
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"testing"
)

// The Preloop organization plugin skips the same housekeeping skill folders;
// both suites read this fixture so the two layers agree.
const skillExclusionsFile = "../../../runtime-plugins/claude-org-governance/tests/skill-exclusions/cases.json"

type skillExclusionCases struct {
	ExcludedNames []string `json:"excluded_names"`
	Cases         []struct {
		Name     string `json:"name"`
		Excluded bool   `json:"excluded"`
	} `json:"cases"`
}

func readSkillExclusions(t *testing.T) skillExclusionCases {
	t.Helper()
	data, err := os.ReadFile(skillExclusionsFile)
	if err != nil {
		t.Fatal(err)
	}
	var cases skillExclusionCases
	if err := json.Unmarshal(data, &cases); err != nil {
		t.Fatal(err)
	}
	return cases
}

func TestSkillExclusionsMatchSharedFixture(t *testing.T) {
	cases := readSkillExclusions(t)
	names := slices.Sorted(slices.Values(housekeepingSkillDirs))
	want := slices.Sorted(slices.Values(cases.ExcludedNames))
	if !slices.Equal(names, want) {
		t.Fatalf("housekeepingSkillDirs = %v, fixture lists %v", names, want)
	}
	for _, c := range cases.Cases {
		if got := skillDirExcluded(c.Name); got != c.Excluded {
			t.Errorf("skillDirExcluded(%q) = %v, want %v", c.Name, got, c.Excluded)
		}
	}
}

func TestInventorySkipsHousekeepingSkillFolders(t *testing.T) {
	cases := readSkillExclusions(t)
	home := t.TempDir()
	for _, c := range cases.Cases {
		for _, rel := range []string{"SKILL.md", filepath.Join("nested", "SKILL.md")} {
			path := filepath.Join(home, ".claude", "skills", c.Name, rel)
			if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(path, []byte("Skill"), 0o644); err != nil {
				t.Fatal(err)
			}
		}
	}
	extensions, _ := collectDisplayExtensions(home, "claude-code", "salt", true)
	got := map[string]bool{}
	for _, ext := range extensions {
		if ext.Kind == "skill" {
			got[ext.ID] = true
		}
	}
	for _, c := range cases.Cases {
		if got[c.Name] == c.Excluded {
			t.Errorf("skill %q reported=%v, want excluded=%v", c.Name, got[c.Name], c.Excluded)
		}
	}
}
