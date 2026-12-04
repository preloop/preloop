package cmd

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

// projectWithSkill makes a project root holding one Claude project skill.
func projectWithSkill(t *testing.T) string {
	t.Helper()
	project := t.TempDir()
	skill := filepath.Join(project, ".claude", "skills", "review-check", "SKILL.md")
	if err := os.MkdirAll(filepath.Dir(skill), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(skill, []byte("---\nname: review-check\ndescription: test\n---\nbody\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	resolved, err := filepath.EvalSymlinks(project)
	if err != nil {
		t.Fatal(err)
	}
	return resolved
}

func TestUnscannedProjectRootsFindsTheCurrentProject(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	if err := os.MkdirAll(filepath.Join(home, ".claude"), 0o755); err != nil {
		t.Fatal(err)
	}
	project := projectWithSkill(t)
	t.Chdir(project)

	if got := unscannedProjectRoots(nil); !slices.Contains(got, project) {
		t.Fatalf("expected %s among unscanned roots, got %v", project, got)
	}
	if got := unscannedProjectRoots([]string{project}); slices.Contains(got, project) {
		t.Fatalf("an included root must not be listed again, got %v", got)
	}
	t.Chdir(home)
	if got := unscannedProjectRoots(nil); slices.Contains(got, project) {
		t.Fatalf("outside the project it must not be listed, got %v", got)
	}
}

// discover --report from inside a project scans it and names the command
// that keeps it in every report.
func TestDiscoverReportFromAProjectIncludesIt(t *testing.T) {
	setupDiscoveryHome(t)
	t.Setenv(discoveryReportEnv, "")
	server, rec := newDiscoveryServer(t)
	useDiscoveryServer(t, server.URL)
	project := projectWithSkill(t)
	original := unscannedProjectRoots
	unscannedProjectRoots = func([]string) []string {
		return []string{project}
	}
	t.Cleanup(func() { unscannedProjectRoots = original })

	cmd := newDiscoverTestCmd(t, "--no-onboard-prompt", "--report")
	out := captureStdout(t, func() error { return runAgentsDiscover(cmd, nil) })

	if !rec.seen(discoveryReportPath) {
		t.Fatalf("expected a report; calls=%v", rec.paths)
	}
	if !strings.Contains(out, "Also scanned for project skills, commands, hooks, subagents and MCP servers: "+project) {
		t.Fatalf("output = %q", out)
	}
	if !strings.Contains(out, addProjectsCommand([]string{project})) {
		t.Fatalf("output must name the command that keeps it: %q", out)
	}
}

// A project not yet scanned is named with the command that includes it, and
// once included it is listed without --project.
func TestExtensionsListNamesAndThenScansAnIncludedProject(t *testing.T) {
	home := extensionHome(t)
	if err := os.MkdirAll(filepath.Join(home, ".claude"), 0o755); err != nil {
		t.Fatal(err)
	}
	project := projectWithSkill(t)
	t.Chdir(project)

	stdout, stderr, _ := runExtensions(t, "list")
	all := stdout + stderr
	if !strings.Contains(all, addProjectsCommand([]string{project})) {
		t.Fatalf("partial note must name the exact command: %s", all)
	}
	if strings.Contains(all, "review-check") {
		t.Fatalf("project skill listed before the project was included: %s", all)
	}

	var out strings.Builder
	if err := runDiscoverProjects(&out, "add", []string{"."}); err != nil {
		t.Fatal(err)
	}
	stdout, stderr, _ = runExtensions(t, "list")
	all = stdout + stderr
	if !strings.Contains(all, "review-check") || strings.Contains(all, "extension_project_unscanned") {
		t.Fatalf("included project skill missing or still partial: %s", all)
	}
}

// A root included through one path stays scanned when the shell reaches it
// through another (a symlink, or /tmp against /private/tmp on macOS).
func TestExtensionsTreatsAnAliasOfAnIncludedProjectAsScanned(t *testing.T) {
	home := extensionHome(t)
	if err := os.MkdirAll(filepath.Join(home, ".claude"), 0o755); err != nil {
		t.Fatal(err)
	}
	project := projectWithSkill(t)
	alias := filepath.Join(t.TempDir(), "work")
	if err := os.Symlink(project, alias); err != nil {
		t.Skip("symlinks unavailable")
	}
	t.Chdir(project)
	var out strings.Builder
	if err := runDiscoverProjects(&out, "add", []string{"."}); err != nil {
		t.Fatal(err)
	}
	t.Chdir(alias)
	t.Setenv("PWD", alias)

	stdout, stderr, _ := runExtensions(t, "list")
	all := stdout + stderr
	if !strings.Contains(all, "review-check") || strings.Contains(all, "extension_project_unscanned") {
		t.Fatalf("aliased included project reported unscanned: %s", all)
	}
	if strings.Contains(all, "roots in ~/.claude.json and --project only") {
		t.Fatalf("coverage note must mention saved roots: %s", all)
	}
}
