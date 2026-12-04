package cmd

import (
	"slices"
	"strings"
	"testing"
)

func withProjectRoots(fake *fakeOnboardRun, roots []string) *[][]string {
	var saved [][]string
	fake.run.findProjectRoots = func([]string) []string { return roots }
	fake.run.saveProjects = func(paths []string) error {
		saved = append(saved, append([]string{}, paths...))
		return nil
	}
	return &saved
}

// protects=the current project is offered in the review, on by default, is
// scanned by this run's report and kept for later reports; fails_when=the
// row is missing, it is off by default, or the root is not saved;
// no_claim=the scan itself (TestUnscannedProjectRootsFindsTheCurrentProject).
func TestOnboardingOffersTheCurrentProjectOnByDefault(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents()[:1], reportSelection(), "", true)
	root := t.TempDir()
	saved := withProjectRoots(fake, []string{root})
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	out := fake.out.String()
	if !strings.Contains(out, "[x] Project "+root+": report its skills, commands, hooks, subagents and MCP servers") {
		t.Fatalf("project row missing:\n%s", out)
	}
	if !slices.Contains(fake.run.reportProjects(), root) {
		t.Fatalf("report does not scan the project: %v", fake.run.reportProjects())
	}
	if len(*saved) != 1 || (*saved)[0][0] != root || fake.reports != 1 {
		t.Fatalf("saved=%v reports=%d", *saved, fake.reports)
	}
}

func TestOnboardingProjectsOffLeavesThemOut(t *testing.T) {
	sel := reportSelection()
	sel.IncludeProjects = false
	fake := newFakeOnboardRun(t, threeAgents()[:1], sel, "", true)
	root := t.TempDir()
	saved := withProjectRoots(fake, []string{root})
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(fake.out.String(), root) {
		t.Fatalf("--include-projects=false still offers the root:\n%s", fake.out.String())
	}
	if len(*saved) != 0 || slices.Contains(fake.run.reportProjects(), root) {
		t.Fatalf("left-out project used: saved=%v", *saved)
	}
	if command, _ := fake.run.againCommand(fake.run.plan()); !strings.Contains(command, "--include-projects=false") {
		t.Fatalf("again command loses the choice: %s", command)
	}
}

func TestOnboardingNoReportOffersNoProjects(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents()[:1], testSelection("tools"), "", true)
	root := t.TempDir()
	saved := withProjectRoots(fake, []string{root})
	if err := fake.run.execute(); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(fake.out.String(), root) || len(*saved) != 0 {
		t.Fatalf("project offered without a report:\n%s", fake.out.String())
	}
}

// protects=a root declined in the edit step stays declined in the repeat
// command; fails_when=the Again command would include and report it.
func TestOnboardingRepeatCommandKeepsADeclinedProject(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents()[:1], reportSelection(), "", true)
	kept, declined := t.TempDir(), t.TempDir()
	withProjectRoots(fake, []string{kept, declined})
	fake.run.sel.projectsExcluded = map[string]bool{declined: true}
	if got := fake.run.includedProjects(); len(got) != 1 || got[0] != kept {
		t.Fatalf("included = %v", got)
	}
	if command, _ := fake.run.againCommand(fake.run.plan()); !strings.Contains(command, "--include-projects=false") {
		t.Fatalf("again command would report the declined root: %s", command)
	}
}

func TestOnboardingEditCanLeaveAProjectOut(t *testing.T) {
	fake := newFakeOnboardRun(t, threeAgents()[:1], reportSelection(), "n\n", false)
	root := t.TempDir()
	withProjectRoots(fake, []string{root})
	fake.run.inventoryReady = true
	if err := (&plainReviewer{run: fake.run}).chooseProjects(); err != nil {
		t.Fatal(err)
	}
	if len(fake.run.includedProjects()) != 0 {
		t.Fatalf("project kept after answering no: %v", fake.run.includedProjects())
	}
	if fake.run.inventoryReady {
		t.Fatal("the report must be prepared again for the new roots")
	}
}
