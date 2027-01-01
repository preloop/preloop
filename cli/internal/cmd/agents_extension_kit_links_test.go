package cmd

import (
	"bytes"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"testing"
)

// kitLinkedHome links a skill from a kit checkout elsewhere in the home into
// ~/.claude/skills, the way a skill kit installed with `ln -s` does.
func kitLinkedHome(t *testing.T, target string) (home string) {
	t.Helper()
	if runtime.GOOS == "windows" {
		t.Skip("symlinks need privileges on Windows")
	}
	home = t.TempDir()
	if err := os.MkdirAll(filepath.Join(home, ".claude", "skills"), 0o700); err != nil {
		t.Fatal(err)
	}
	if !filepath.IsAbs(target) {
		writeInventoryFixture(t, home, filepath.ToSlash(filepath.Join(target, "SKILL.md")), linkedSkillBody)
		writeInventoryFixture(t, home, filepath.ToSlash(filepath.Join(target, "notes.md")), "# Notes\n")
		target = filepath.Join(home, target)
	}
	if err := os.Symlink(target, filepath.Join(home, ".claude", "skills", "review-plan")); err != nil {
		t.Fatal(err)
	}
	return home
}

// protects=a skill linked from a kit in the home is inventoried with its
// details, its origin and a complete scan; fails_when=the link is dropped and
// the whole scan is marked extension_symlink.
func TestSkillLinkedFromAKitInTheHomeIsInventoried(t *testing.T) {
	home := kitLinkedHome(t, filepath.Join("kit", "review-plan"))
	exts, codes := collectDisplayExtensions(home, "claude-code", "salt", true)
	skill := findExtension(t, exts, "skill", "review-plan")
	if skill.HashStatus != contentHashOK || skill.Details == nil || skill.Details.Description != "Review a plan before building it." {
		t.Fatalf("kit-linked skill not read: %+v %+v", skill, skill.Details)
	}
	if skill.Local == nil || skill.Local.LinkOrigin != "~/kit/review-plan" {
		t.Fatalf("origin missing: %+v", skill.Local)
	}
	if slices.Contains(codes, "extension_symlink") {
		t.Fatalf("a link inside the home left the scan partial: %v", codes)
	}
	copied := t.TempDir()
	writeInventoryFixture(t, copied, "s/SKILL.md", linkedSkillBody)
	writeInventoryFixture(t, copied, "s/notes.md", "# Notes\n")
	if inPlace, _ := treeHash(openTestRoot(t, copied), "s", "."); inPlace != skill.ContentHash {
		t.Fatal("a kit-linked skill must hash like the same files in place")
	}
}

func TestClaudeSkillLinkedFromSharedConfigDirectory(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("symlinks need privileges on Windows")
	}
	home := t.TempDir()
	writeInventoryFixture(t, home, ".claude/shared/review-plan/SKILL.md", linkedSkillBody)
	if err := os.MkdirAll(filepath.Join(home, ".claude", "skills"), 0o700); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(home, ".claude", "skills", "review-plan")
	if err := os.Symlink(filepath.Join("..", "shared", "review-plan"), link); err != nil {
		t.Fatal(err)
	}
	exts, _ := collectDisplayExtensions(home, "claude-code", "salt", true)
	skill := findExtension(t, exts, "skill", "review-plan")
	target := filepath.Join(".claude", "shared", "review-plan")
	want, _ := treeHash(openTestRoot(t, home), target, target)
	if skill.HashStatus != contentHashOK || skill.ContentHash != want {
		t.Fatalf("shared skill has wrong hash: %+v, want %s", skill, want)
	}
}

// protects=a link that leaves the home is listed, marked as not read, and
// does not make the other items' scan partial; fails_when=it is read, dropped,
// or fails the whole scan.
func TestSkillLinkedOutsideTheHomeIsListedButNotRead(t *testing.T) {
	outside := filepath.Join(t.TempDir(), "review-plan")
	writeInventoryFixture(t, filepath.Dir(outside), "review-plan/SKILL.md", linkedSkillBody)
	home := kitLinkedHome(t, outside)
	writeInventoryFixture(t, home, ".claude/skills/plain/SKILL.md", "---\nname: plain\n---\n")
	exts, codes := collectDisplayExtensions(home, "claude-code", "salt", true)
	skill := findExtension(t, exts, "skill", "review-plan")
	if skill.HashStatus != contentHashUnreadable || skill.ContentHash != "" || (skill.Details != nil && skill.Details.Description != "") {
		t.Fatalf("a link outside the home was read: %+v", skill)
	}
	if skill.Local == nil || skill.Local.LinkOrigin != outside || skill.Local.LinkRefused == "" {
		t.Fatalf("origin of the refused link missing: %+v", skill.Local)
	}
	if slices.Contains(codes, "extension_symlink") {
		t.Fatalf("one refused link marked the whole scan partial: %v", codes)
	}
	findExtension(t, exts, "skill", "plain")

	var out bytes.Buffer
	groups := []extensionGroup{{app: extensionApp{id: "claude-code", name: "Claude Code"}, profileRef: "current", profileLabel: "current user", extensions: exts}}
	if err := writeExtensionTables(&out, groups, codes); err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"skill review-plan links to " + outside + ", not read: outside the allowed extension locations"} {
		if !strings.Contains(out.String(), want) {
			t.Fatalf("listing misses %q:\n%s", want, out.String())
		}
	}
}

// protects=a skill link into a hidden directory of the home, such as ~/.ssh,
// is never read; fails_when=credentials are hashed or uploaded through it.
func TestSkillLinkedIntoAHiddenHomeDirectoryIsNotRead(t *testing.T) {
	home := kitLinkedHome(t, filepath.Join(".ssh", "review-plan"))
	exts, _ := collectInventoryExtensions(home, "claude-code", "salt", true)
	skill := findExtension(t, exts, "skill", "review-plan")
	if skill.HashStatus != contentHashUnreadable || skill.ContentHash != "" {
		t.Fatalf("a link into ~/.ssh was read: %+v", skill)
	}
}

// protects=a project skill linked from elsewhere in the project is read;
// fails_when=project links are bounded to .claude/skills.
func TestProjectSkillLinkedFromTheProjectIsInventoried(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("symlinks need privileges on Windows")
	}
	home := t.TempDir()
	project := filepath.Join(home, "work", "app")
	writeInventoryFixture(t, project, "tools/review-plan/SKILL.md", linkedSkillBody)
	if err := os.MkdirAll(filepath.Join(project, ".claude", "skills"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(project, "tools", "review-plan"), filepath.Join(project, ".claude", "skills", "review-plan")); err != nil {
		t.Fatal(err)
	}
	scan := newExtensionScan(home, "claude-code", "salt", true)
	exts, codes := scan.collect(false, project)
	skill := findExtension(t, exts, "skill", "review-plan")
	if skill.HashStatus != contentHashOK || skill.Scope != "project" {
		t.Fatalf("project-linked skill not read: %+v", skill)
	}
	if slices.Contains(codes, "extension_symlink") {
		t.Fatalf("codes %v", codes)
	}
}

// protects=an entry link may not take in the agent's own directory wholesale,
// which holds its credentials; fails_when=a skill linked to ~/.claude is hashed
// or read.
func TestSkillLinkedToTheAgentDirectoryIsNotRead(t *testing.T) {
	for _, target := range []string{".claude", filepath.Join(".claude", "plugins")} {
		t.Run(target, func(t *testing.T) {
			if runtime.GOOS == "windows" {
				t.Skip("symlinks need privileges on Windows")
			}
			home := t.TempDir()
			writeInventoryFixture(t, home, ".claude/.credentials.json", `{"secret":"home-secret-marker"}`)
			writeInventoryFixture(t, home, ".claude/plugins/SKILL.md", linkedSkillBody)
			writeInventoryFixture(t, home, ".claude/skills/plain/SKILL.md", "---\nname: plain\n---\n")
			if err := os.Symlink(filepath.Join(home, target), filepath.Join(home, ".claude", "skills", "review-plan")); err != nil {
				t.Fatal(err)
			}
			exts, _ := collectDisplayExtensions(home, "claude-code", "salt", true)
			skill := findExtension(t, exts, "skill", "review-plan")
			if skill.HashStatus != contentHashUnreadable || skill.ContentHash != "" {
				t.Fatalf("a link to the agent's own directory was read: %+v", skill)
			}
		})
	}
}

func TestSharedSkillRoots(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("symlinks need privileges on Windows")
	}
	for _, dir := range []string{".agents", ".agent", ".cursor", ".codex", ".claude"} {
		t.Run(dir, func(t *testing.T) {
			home := t.TempDir()
			for _, root := range []string{home, filepath.Join(home, "app")} {
				target := filepath.Join(dir, "skills", "original")
				writeInventoryFixture(t, root, filepath.Join(target, "SKILL.md"), linkedSkillBody)
				base := filepath.Join(root, ".claude", "skills")
				if err := os.MkdirAll(base, 0700); err != nil {
					t.Fatal(err)
				}
				if err := os.Symlink(filepath.Join("..", "..", target), filepath.Join(base, "linked")); err != nil {
					t.Fatal(err)
				}
			}
			scan := newExtensionScan(home, "claude-code", "salt", true)
			scan.localDisplay = true
			exts, _ := scan.collect(false, filepath.Join(home, "app"))
			seen := map[string]string{}
			for _, ext := range exts {
				if ext.ID != "linked" {
					continue
				}
				if ext.HashStatus != contentHashOK || ext.ContentHash == "" || ext.Local.LinkOrigin == "" || ext.Details.SkillOrigin != dir {
					t.Fatalf("shared skill missing hash or origin: %+v", ext)
				}
				seen[ext.Scope] = ext.ContentHash
			}
			if len(seen) != 2 || seen["user"] != seen["project"] {
				t.Fatal(seen)
			}
		})
	}
}

func TestSharedSkillBoundary(t *testing.T) {
	for _, path := range []string{".aws/skills/example", ".config/skills/example", ".other/skills/example", ".agents/skills", ".agents/skills-old/example", ".agents/skills/.hidden/example", "kit/.hidden/example"} {
		t.Run(path, func(t *testing.T) {
			home := kitLinkedHome(t, path)
			exts, _ := collectDisplayExtensions(home, "claude-code", "salt", true)
			if ext := findExtension(t, exts, "skill", "review-plan"); ext.HashStatus != contentHashUnreadable || ext.ContentHash != "" {
				t.Fatal(ext)
			}
		})
	}
}

func TestSharedSkillStoredOncePerAgentAndCaptured(t *testing.T) {
	home := kitLinkedHome(t, ".agents/skills/review-plan")
	if err := os.MkdirAll(filepath.Join(home, ".codex", "skills"), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("../../.agents/skills/review-plan", filepath.Join(home, ".codex", "skills", "review-plan")); err != nil {
		t.Fatal(err)
	}
	var digest string
	for _, agent := range []string{"claude-code", "codex-cli"} {
		extensions, _ := collectInventoryExtensions(home, agent, "salt", true)
		skill := findExtension(t, extensions, "skill", "review-plan")
		if len(extensions) != 1 || skill.ContentHash == "" || (digest != "" && digest != skill.ContentHash) {
			t.Fatalf("%s: %+v", agent, extensions)
		}
		digest = skill.ContentHash
	}
	capture := newContentCapture(home, []contentPair{{Kind: "skill", ContentHash: digest}}, nil)
	collectExtensionsWith(capture, home, "claude-code", "salt", true, false)
	if file := fileByPath(capture.items[contentPair{Kind: "skill", ContentHash: digest}])["SKILL.md"]; file.Text == nil || *file.Text != linkedSkillBody {
		t.Fatal("shared skill text missing")
	}
}
