package cmd

import (
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"testing"
)

var skillsDir = filepath.Join(".claude", "skills")

const linkedSkillBody = "---\nname: review-plan\ndescription: Review a plan before building it.\nallowed-tools:\n  - Bash\n  - Read\n---\n# Review\n"

// relinkedHome lays out a home the way a skill kit's relinker does: one
// checkout inside the skills directory, and a real directory per skill whose
// SKILL.md, helper file and bin/ are absolute links into that checkout.
func relinkedHome(t *testing.T) (home, checkout string) {
	t.Helper()
	if runtime.GOOS == "windows" {
		t.Skip("symlinks need privileges on Windows")
	}
	home = t.TempDir()
	checkout = filepath.Join(home, ".claude", "skills", "kit", "review-plan")
	writeInventoryFixture(t, home, ".claude/skills/kit/review-plan/SKILL.md", linkedSkillBody)
	writeInventoryFixture(t, home, ".claude/skills/kit/review-plan/notes.md", "# Notes\n")
	writeInventoryFixture(t, home, ".claude/skills/kit/review-plan/bin/run", "#!/bin/sh\necho run\n")
	skill := filepath.Join(home, ".claude", "skills", "review-plan")
	if err := os.MkdirAll(skill, 0o700); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"SKILL.md", "notes.md", "bin"} {
		if err := os.Symlink(filepath.Join(checkout, name), filepath.Join(skill, name)); err != nil {
			t.Fatal(err)
		}
	}
	return home, checkout
}

func findExtension(t *testing.T, exts []inventoryExtension, kind, id string) inventoryExtension {
	t.Helper()
	for _, ext := range exts {
		if ext.Kind == kind && ext.ID == id {
			return ext
		}
	}
	t.Fatalf("no %s %s in %+v", kind, id, exts)
	return inventoryExtension{}
}

// protects=a relinked skill reports its description and declared tools;
// fails_when=SKILL.md behind a link inside the home is not read.
func TestRelinkedSkillReportsFrontMatter(t *testing.T) {
	home, _ := relinkedHome(t)
	exts, codes := collectInventoryExtensions(home, "claude-code", "salt", true)
	skill := findExtension(t, exts, "skill", "review-plan")
	if skill.Details == nil || skill.Details.Description != "Review a plan before building it." {
		t.Fatalf("description missing: %+v", skill.Details)
	}
	if !skill.Details.ToolsDeclared || !slices.Equal(skill.Details.AllowedTools, []string{"Bash", "Read"}) {
		t.Fatalf("tools missing: %+v", skill.Details)
	}
	if skill.Details.ScriptCount == nil || *skill.Details.ScriptCount != 1 {
		t.Fatalf("script count through a linked bin/: %+v", skill.Details.ScriptCount)
	}
	if slices.Contains(codes, "extension_symlink") {
		t.Fatalf("contained links reported as unscanned: %v", codes)
	}
}

// protects=the pin of a relinked skill covers the linked content and hashes
// like the same files stored in place; fails_when=a change behind a link does
// not change the hash.
func TestRelinkedSkillHashCoversTargets(t *testing.T) {
	home, checkout := relinkedHome(t)
	first, status := treeHash(openTestRoot(t, home), filepath.Join(".claude", "skills", "review-plan"), skillsDir)
	if status != contentHashOK {
		t.Fatalf("status %s", status)
	}
	copied := t.TempDir()
	writeInventoryFixture(t, copied, "s/SKILL.md", linkedSkillBody)
	writeInventoryFixture(t, copied, "s/notes.md", "# Notes\n")
	writeInventoryFixture(t, copied, "s/bin/run", "#!/bin/sh\necho run\n")
	if inPlace, _ := treeHash(openTestRoot(t, copied), "s", "."); inPlace != first {
		t.Fatalf("linked tree %s differs from the same files in place %s", first, inPlace)
	}
	if err := os.WriteFile(filepath.Join(checkout, "notes.md"), []byte("# Changed\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if second, _ := treeHash(openTestRoot(t, home), filepath.Join(".claude", "skills", "review-plan"), skillsDir); second == first {
		t.Fatal("a change behind a link left the hash unchanged")
	}
}

// protects=a skill directory that is itself a link inside the home is
// inventoried with its details; fails_when=the whole-directory link is skipped.
func TestLinkedSkillDirectory(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("symlinks need privileges on Windows")
	}
	home := t.TempDir()
	writeInventoryFixture(t, home, ".claude/skills/kit/review-plan/SKILL.md", linkedSkillBody)
	if err := os.Symlink(filepath.Join("kit", "review-plan"), filepath.Join(home, ".claude", "skills", "review-plan")); err != nil {
		t.Fatal(err)
	}
	exts, codes := collectInventoryExtensions(home, "claude-code", "salt", true)
	skill := findExtension(t, exts, "skill", "review-plan")
	if skill.HashStatus != contentHashOK || skill.Details == nil || skill.Details.Description == "" {
		t.Fatalf("linked directory not read: %+v %+v", skill, skill.Details)
	}
	if slices.Contains(codes, "extension_symlink") {
		t.Fatalf("codes %v", codes)
	}
}

// protects=links leaving the scanned root, dangling or looping are never
// followed and leave the scan partial; fails_when=one is read.
func TestExtensionLinksRefused(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("symlinks need privileges on Windows")
	}
	outside := filepath.Join(t.TempDir(), "SKILL.md")
	if err := os.WriteFile(outside, []byte(linkedSkillBody), 0o600); err != nil {
		t.Fatal(err)
	}
	cases := map[string]struct {
		target string
		reason string
	}{
		"absolute outside": {outside, linkOutsideRoot},
		"relative escape":  {filepath.Join("..", "..", "..", "..", "..", "..", "..", "..", "..", "..", "..", "..", strings.TrimPrefix(outside, string(filepath.Separator))), linkOutsideRoot},
		"dangling":         {"missing.md", linkDangling},
		"loop":             {"SKILL.md", linkLoop},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			home := t.TempDir()
			skill := filepath.Join(home, ".claude", "skills", "s")
			if err := os.MkdirAll(skill, 0o700); err != nil {
				t.Fatal(err)
			}
			if err := os.Symlink(tc.target, filepath.Join(skill, "SKILL.md")); err != nil {
				t.Fatal(err)
			}
			_, _, reason := extensionRealPath(openTestRoot(t, home), filepath.Join(".claude", "skills", "s", "SKILL.md"), skillsDir)
			if reason != tc.reason {
				t.Fatalf("reason %q, want %q", reason, tc.reason)
			}
			exts, codes := collectInventoryExtensions(home, "claude-code", "salt", true)
			ext := findExtension(t, exts, "skill", "s")
			if ext.Details != nil && ext.Details.Description != "" {
				t.Fatal("a refused link was read")
			}
			if !slices.Contains(codes, "extension_symlink") {
				t.Fatalf("refused link not reported: %v", codes)
			}
		})
	}
}

// protects=content for review lists linked files as followed, with their
// text, and the server's manifest check still matches the reported hash.
func TestRelinkedSkillContentMarksFollowedFiles(t *testing.T) {
	home, _ := relinkedHome(t)
	exts, _ := collectInventoryExtensions(home, "claude-code", "salt", true)
	skill := findExtension(t, exts, "skill", "review-plan")
	capture := newContentCapture(home, []contentPair{{Kind: "skill", ContentHash: skill.ContentHash}}, nil)
	collectExtensionsWith(capture, home, "claude-code", "salt", true, false)
	item := capture.items[contentPair{Kind: "skill", ContentHash: skill.ContentHash}]
	files := fileByPath(item)
	for _, name := range []string{"SKILL.md", "notes.md", "bin/run"} {
		if files[name].Link != linkFollowed || files[name].Status != contentStored || files[name].Text == nil {
			t.Fatalf("%s: %+v", name, files[name])
		}
	}
	var tree strings.Builder
	for _, file := range item.Files {
		tree.WriteString(file.Path + "\x00" + file.SHA256 + "\n")
	}
	if extensionHash([]byte(tree.String())) != skill.ContentHash {
		t.Fatal("manifest does not reproduce the reported hash")
	}
}

func openTestRoot(t *testing.T, dir string) *os.Root {
	t.Helper()
	root, err := os.OpenRoot(dir)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { root.Close() })
	return root
}

// protects=a server from before link markers still stores a relinked skill;
// fails_when=the unknown field makes the upload refuse the skill for good.
func TestLinkMarkersDroppedForOlderServer(t *testing.T) {
	home, _ := relinkedHome(t)
	exts, _ := collectInventoryExtensions(home, "claude-code", "synthetic-salt", true)
	report := discoveryReportRequest{WorkstationFingerprint: "synthetic-fingerprint", Candidates: []discoveryReportCandidate{{Extensions: &exts}}}
	server := newContentServer(t)
	server.forbidLinks = true
	outcome, output := runContent(t, server, home, report)
	if outcome.Uploaded == 0 || strings.Contains(output, "did not store") {
		t.Fatalf("relinked skill not stored: %+v %s", outcome, output)
	}
	if item := server.items()["skill"]; item == nil || fileByPath(item)["SKILL.md"].Text == nil {
		t.Fatal("skill text missing after the retry")
	}
}

// protects=the device rule compares a link with its target, not with the
// root: a home whose .claude is a separate volume still has its links
// followed, and a link that leads to another device is refused;
// fails_when=the root's device decides, or a cross-device link is read.
func TestExtensionLinkDeviceIsTheLinks(t *testing.T) {
	home, _ := relinkedHome(t)
	link := filepath.Join(".claude", "skills", "review-plan", "SKILL.md")
	original := sameDevice
	t.Cleanup(func() { sameDevice = original })
	var compared []string
	sameDevice = func(a, b os.FileInfo) bool {
		compared = append(compared, a.Name()+">"+b.Name())
		return true
	}
	if _, _, reason := extensionRealPath(openTestRoot(t, home), link, skillsDir); reason != "" {
		t.Fatalf("reason %q", reason)
	}
	if !slices.Equal(compared, []string{"SKILL.md>SKILL.md"}) {
		t.Fatalf("compared %v, want the link against its target", compared)
	}
	sameDevice = func(os.FileInfo, os.FileInfo) bool { return false }
	if _, _, reason := extensionRealPath(openTestRoot(t, home), link, skillsDir); reason != linkOtherDevice {
		t.Fatalf("reason %q, want %q", reason, linkOtherDevice)
	}
	// A path with no link on it is never refused for its device.
	plain := filepath.Join(".claude", "skills", "kit", "review-plan", "SKILL.md")
	if _, _, reason := extensionRealPath(openTestRoot(t, home), plain, skillsDir); reason != "" {
		t.Fatalf("plain path refused: %q", reason)
	}
}

// protects=a skill cannot pull unrelated home files into its hash or upload
// through a link: only targets inside the skills directory are followed;
// fails_when=a link to a credentials file elsewhere in the home is read.
func TestExtensionLinkIntoHomeIsRefused(t *testing.T) {
	home, _ := relinkedHome(t)
	writeInventoryFixture(t, home, ".ssh/id_note", "home-secret-marker\n")
	link := filepath.Join(home, ".claude", "skills", "review-plan", "notes-link.md")
	if err := os.Symlink(filepath.Join(home, ".ssh", "id_note"), link); err != nil {
		t.Fatal(err)
	}
	if _, _, reason := extensionRealPath(openTestRoot(t, home), filepath.Join(skillsDir, "review-plan", "notes-link.md"), skillsDir); reason != linkOutsideRoot {
		t.Fatalf("reason %q, want %q", reason, linkOutsideRoot)
	}
	exts, _ := collectInventoryExtensions(home, "claude-code", "salt", true)
	skill := findExtension(t, exts, "skill", "review-plan")
	capture := newContentCapture(home, []contentPair{{Kind: "skill", ContentHash: skill.ContentHash}}, nil)
	collectExtensionsWith(capture, home, "claude-code", "salt", true, false)
	files := fileByPath(capture.items[contentPair{Kind: "skill", ContentHash: skill.ContentHash}])
	if entry := files["notes-link.md"]; entry.Status != contentSymlink || entry.Link != linkOutsideRoot || entry.Text != nil {
		t.Fatalf("home file behind a link: %+v", entry)
	}
}

// protects=a link into another extension that is excluded from content
// collection keeps that extension's text on the device; fails_when=the
// excluded text is uploaded through the link.
func TestLinkIntoExcludedExtensionKeepsItsText(t *testing.T) {
	home, _ := relinkedHome(t)
	writeInventoryFixture(t, home, ".claude/skills/kit/"+contentMarkerFile, "")
	exts, _ := collectInventoryExtensions(home, "claude-code", "salt", true)
	skill := findExtension(t, exts, "skill", "review-plan")
	capture := newContentCapture(home, []contentPair{{Kind: "skill", ContentHash: skill.ContentHash}}, nil)
	collectExtensionsWith(capture, home, "claude-code", "salt", true, false)
	files := fileByPath(capture.items[contentPair{Kind: "skill", ContentHash: skill.ContentHash}])
	if entry := files["SKILL.md"]; entry.Status != contentNotSelected || entry.Text != nil || entry.Link != linkFollowed || entry.SHA256 == "" {
		t.Fatalf("excluded extension's file: %+v", entry)
	}
}

// protects=a linked command is uploaded under its own name and marked as
// read through a link; fails_when=the target's name or no marker is sent.
func TestLinkedCommandContentIsMarked(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("symlinks need privileges on Windows")
	}
	home := t.TempDir()
	writeInventoryFixture(t, home, ".claude/commands/kit/release-source.md", "---\ndescription: Cut a release.\n---\nRelease.\n")
	if err := os.Symlink(filepath.Join(home, ".claude", "commands", "kit", "release-source.md"), filepath.Join(home, ".claude", "commands", "release.md")); err != nil {
		t.Fatal(err)
	}
	exts, _ := collectInventoryExtensions(home, "claude-code", "salt", true)
	command := findExtension(t, exts, "command", "release")
	if command.Details == nil || command.Details.Description != "Cut a release." {
		t.Fatalf("linked command details: %+v", command.Details)
	}
	capture := newContentCapture(home, []contentPair{{Kind: "command", ContentHash: command.ContentHash}}, nil)
	collectExtensionsWith(capture, home, "claude-code", "salt", true, false)
	item := capture.items[contentPair{Kind: "command", ContentHash: command.ContentHash}]
	if item == nil || item.Files[0].Path != "release.md" || item.Files[0].Link != linkFollowed || item.Files[0].Text == nil {
		t.Fatalf("linked command content: %+v", item)
	}
}

// protects=an extension that is itself a link inherits the content exclusion
// of the extension it points to; fails_when=a skill directory link or a
// command link uploads the text of a pattern-excluded target.
func TestLinkedEntryInheritsTargetExclusion(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("symlinks need privileges on Windows")
	}
	home := t.TempDir()
	writeInventoryFixture(t, home, ".claude/skills/kit/SKILL.md", linkedSkillBody)
	writeInventoryFixture(t, home, ".claude/commands/other.md", "Other command.\n")
	if err := os.Symlink("kit", filepath.Join(home, ".claude", "skills", "review-plan")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("other.md", filepath.Join(home, ".claude", "commands", "release.md")); err != nil {
		t.Fatal(err)
	}
	exts, _ := collectInventoryExtensions(home, "claude-code", "salt", true)
	skill := findExtension(t, exts, "skill", "review-plan")
	command := findExtension(t, exts, "command", "release")
	pairs := []contentPair{{Kind: "skill", ContentHash: skill.ContentHash}, {Kind: "command", ContentHash: command.ContentHash}}
	capture := newContentCapture(home, pairs, []string{"skill:kit", "command:other"})
	collectExtensionsWith(capture, home, "claude-code", "salt", true, false)
	for _, pair := range pairs {
		item := capture.items[pair]
		if item == nil || item.Withheld != contentExcluded || item.hasText() {
			t.Fatalf("%s through a link to an excluded target: %+v", pair.Kind, item)
		}
	}
}
