package cmd

// Project roots in the onboarding review. Claude Code lists only projects
// it has run in, so a project-scope skill in a fresh sandbox or a new clone
// is not inventoried until its root is included. The review offers the
// current project, and any project an installed plugin names, as rows that
// are on by default; an included root is saved for every later report from
// this device, as 'preloop agents discover projects add' does.

import (
	"fmt"

	"github.com/preloop/preloop/cli/internal/config"
)

// projectCandidates are the project roots the review offers. They are
// looked up once per run, and only when the run sends a report.
func (r *onboardRun) projectCandidates() []string {
	if !r.sel.ReportExtensions || !r.sel.IncludeProjects || r.base.DryRun {
		return nil
	}
	if !r.projectRootsReady {
		r.projectRootsReady = true
		if r.findProjectRoots != nil {
			cfg, _ := config.Load()
			r.projectRoots = r.findProjectRoots(optedInDiscoveryProjects(cfg))
		}
	}
	return r.projectRoots
}

// declinedProjects reports whether the person left out an offered root.
func (r *onboardRun) declinedProjects() bool {
	for _, path := range r.projectCandidates() {
		if r.sel.projectsExcluded[path] {
			return true
		}
	}
	return false
}

// includedProjects are the offered roots the person kept.
func (r *onboardRun) includedProjects() []string {
	if !r.sel.IncludeProjects {
		return nil
	}
	var out []string
	for _, path := range r.projectCandidates() {
		if !r.sel.projectsExcluded[path] {
			out = append(out, path)
		}
	}
	return out
}

// reportProjects are the roots the onboarding report scans: those already
// opted in on this device and those kept in the review.
func (r *onboardRun) reportProjects() []string {
	cfg, _ := config.Load()
	return normalizeDiscoveryProjects(append(optedInDiscoveryProjects(cfg), r.includedProjects()...))
}

// showProjectRows prints one review row per offered project root.
func (r *onboardRun) showProjectRows() {
	for _, path := range r.projectCandidates() {
		label := "Project " + extensionDisplayText(path)
		if r.sel.IncludeProjects && !r.sel.projectsExcluded[path] {
			fmt.Fprintf(r.output, "  [x] %s: report its skills, commands, hooks, subagents and MCP servers, now and in later reports\n", label) //nolint:errcheck
			continue
		}
		r.skippedLine(label, "Left out of the extension report")
	}
}

// chooseProjects asks about each offered root during an edit.
func (p *plainReviewer) chooseProjects() error {
	r := p.run
	if !r.sel.ReportExtensions {
		return nil
	}
	for _, path := range r.projectCandidates() {
		current := r.sel.IncludeProjects && !r.sel.projectsExcluded[path]
		keep, err := p.askYesNo("Report the skills, commands, hooks, subagents and MCP servers of project "+extensionDisplayText(path)+"?", current)
		if err != nil {
			return err
		}
		if keep == current {
			continue
		}
		if r.sel.projectsExcluded == nil {
			r.sel.projectsExcluded = map[string]bool{}
		}
		r.sel.projectsExcluded[path] = !keep
		if keep {
			r.sel.IncludeProjects = true
		}
		// The prepared report was scanned with the old set of roots.
		r.inventoryReady = false
	}
	return nil
}

// saveIncludedProjects keeps the included roots for later reports from this
// device. A failure is reported and never fails the run.
func (r *onboardRun) saveIncludedProjects() {
	included := r.includedProjects()
	if len(included) == 0 || r.saveProjects == nil {
		return
	}
	if err := r.saveProjects(included); err != nil {
		r.emit(stepEvent{Agent: machineStepName, Step: "projects", Status: stepStatusSkipped, Detail: "project roots not saved for later reports: " + firstErrorLine(err) + "; run: " + addProjectsCommand(included)})
		return
	}
	r.emit(stepEvent{Agent: machineStepName, Step: "projects", Status: stepStatusOK, Detail: "later reports include " + displayPaths(included)})
}

// saveDiscoveryProjects adds roots to the ones saved on this device.
func saveDiscoveryProjects(paths []string) error {
	saved, err := readSavedDiscoveryProjects()
	if err != nil {
		return err
	}
	next := normalizeDiscoveryProjects(append(saved, paths...))
	return writeSavedDiscoveryProjects(next)
}
