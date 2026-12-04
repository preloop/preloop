package cmd

import (
	"bytes"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/config"
)

// freshnessWorker reports with a fake clock, watch fingerprint and nudge time.
func freshnessWorker(t *testing.T, now time.Time) (*runnerDiscoveryWorker, *string, *time.Time, *int) {
	t.Helper()
	t.Setenv(discoveryReportEnv, "")
	fingerprint, nudge, reports := "a", time.Time{}, 0
	s := newRunnerDiscoverySchedule(now, runnerDiscoveryState{}, func() float64 { return 0 })
	w := &runnerDiscoveryWorker{
		schedule: s,
		fetchPolicy: func(p *runnerDiscoveryPolicy) error {
			*p = runnerDiscoveryPolicy{Enabled: true, Salt: testDiscoverySalt}
			return nil
		},
		report: func(string) (*runnerDiscoveryCoverage, error) {
			reports++
			return &runnerDiscoveryCoverage{Profiles: "current", ProjectRoots: 1, PartialKinds: []string{}}, nil
		},
		watch:  func() string { return fingerprint },
		nudged: func() time.Time { return nudge },
	}
	return w, &fingerprint, &nudge, &reports
}

// A changed project skill is reported within minutes, not at the next daily
// attempt: the runner checks the watched paths every minute.
func TestRunnerDiscoveryReportsChangeWithinMinutes(t *testing.T) {
	now := time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)
	w, fingerprint, _, reports := freshnessWorker(t, now)
	now = w.schedule.NextAttempt
	w.tick(now, config.RunnerDiscoveryConfig{}, nil)
	if *reports != 1 || w.schedule.Trigger != "startup" {
		t.Fatalf("startup report: reports=%d trigger=%q", *reports, w.schedule.Trigger)
	}
	for i := 1; i <= 30; i++ {
		w.tick(now.Add(time.Duration(i)*time.Minute), config.RunnerDiscoveryConfig{}, nil)
	}
	if *reports != 1 {
		t.Fatalf("unchanged disk reported again: %d", *reports)
	}
	changed := now.Add(30*time.Minute + 10*time.Second)
	*fingerprint = "b"
	var reportedAt time.Time
	for i := 0; i < 10 && *reports == 1; i++ {
		reportedAt = changed.Add(time.Duration(i) * time.Minute)
		w.tick(reportedAt, config.RunnerDiscoveryConfig{}, nil)
	}
	if *reports != 2 || w.schedule.Trigger != "change" {
		t.Fatalf("change not reported: reports=%d trigger=%q", *reports, w.schedule.Trigger)
	}
	if delay := reportedAt.Sub(changed); delay > 2*time.Minute {
		t.Fatalf("change reported after %s", delay)
	}
	if next := w.schedule.NextAttempt.Sub(reportedAt); next < 20*time.Hour {
		t.Fatalf("early report did not reset the schedule: next in %s", next)
	}
}

// Repeated saves inside the gap produce one report, not one a minute.
func TestRunnerDiscoveryChangeReportsAreSpaced(t *testing.T) {
	now := time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)
	w, fingerprint, _, reports := freshnessWorker(t, now)
	now = w.schedule.NextAttempt
	w.tick(now, config.RunnerDiscoveryConfig{}, nil)
	for i := 1; i <= 10; i++ {
		*fingerprint = strings.Repeat("c", i)
		w.tick(now.Add(time.Duration(i)*30*time.Second), config.RunnerDiscoveryConfig{}, nil)
	}
	// 5 minutes of saves every 30 s: reports at most every 2 minutes.
	if *reports > 3 {
		t.Fatalf("%d reports in 5 minutes", *reports)
	}
}

// A session start asks for a report when the last one is older than ten
// minutes; a fresh report is enough otherwise.
func TestRunnerDiscoverySessionStartNudge(t *testing.T) {
	now := time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)
	w, _, nudge, reports := freshnessWorker(t, now)
	now = w.schedule.NextAttempt
	w.tick(now, config.RunnerDiscoveryConfig{}, nil)
	*nudge = now.Add(5 * time.Minute)
	w.tick(now.Add(5*time.Minute), config.RunnerDiscoveryConfig{}, nil)
	if *reports != 1 {
		t.Fatal("a session start reported over a fresh report")
	}
	*nudge = now.Add(40 * time.Minute)
	w.tick(now.Add(41*time.Minute), config.RunnerDiscoveryConfig{}, nil)
	if *reports != 2 || w.schedule.Trigger != "session_start" {
		t.Fatalf("session start ignored: reports=%d trigger=%q", *reports, w.schedule.Trigger)
	}
	status := w.schedule.status()
	if status.LastSuccess == nil || status.NextAttempt == nil || status.Coverage.ProjectRoots != 1 || status.Trigger != "session_start" {
		t.Fatalf("status = %+v", status)
	}
}

func TestDiscoveryWatchFingerprintSeesProjectSkillEdit(t *testing.T) {
	home, project := t.TempDir(), t.TempDir()
	skill := filepath.Join(project, ".claude", "skills", "review", "SKILL.md")
	if err := os.MkdirAll(filepath.Dir(skill), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(skill, []byte("one\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	initialTime := time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)
	if err := os.Chtimes(skill, initialTime, initialTime); err != nil {
		t.Fatal(err)
	}
	before := discoveryWatchFingerprint(home, []string{project})
	if before != discoveryWatchFingerprint(home, []string{project}) {
		t.Fatal("fingerprint is not stable")
	}
	// A directory timestamp can change while its entries stay the same.
	if err := os.Chtimes(filepath.Dir(skill), initialTime, initialTime); err != nil {
		t.Fatal(err)
	}
	if before != discoveryWatchFingerprint(home, []string{project}) {
		t.Fatal("directory timestamp changed the fingerprint")
	}
	if before == discoveryWatchFingerprint(home, nil) {
		t.Fatal("adding a root did not change the fingerprint")
	}
	if err := os.WriteFile(skill, []byte("two\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	editTime := initialTime.Add(time.Minute)
	if err := os.Chtimes(skill, editTime, editTime); err != nil {
		t.Fatal(err)
	}
	if before == discoveryWatchFingerprint(home, []string{project}) {
		t.Fatal("edited project skill left the fingerprint unchanged")
	}
}

func TestDiscoverProjectsAddListRemove(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	baked := filepath.Join(t.TempDir(), "image-app")
	t.Setenv(discoveryProjectsEnv, baked+string(os.PathListSeparator)+filepath.Join("relative", "ignored"))
	project := t.TempDir()
	var out bytes.Buffer
	if err := runDiscoverProjects(&out, "add", []string{project}); err != nil {
		t.Fatal(err)
	}
	if err := runDiscoverProjects(&out, "add", []string{filepath.Join(project, "missing")}); err == nil {
		t.Fatal("added a missing directory")
	}
	got := optedInDiscoveryProjects(nil)
	if len(got) != 2 || !slices.Contains(got, project) || !slices.Contains(got, baked) {
		t.Fatalf("opted-in roots = %v", got)
	}
	out.Reset()
	if err := runDiscoverProjects(&out, "list", nil); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), project+"\tsaved") || !strings.Contains(out.String(), baked+"\tconfig or environment") {
		t.Fatalf("list = %q", out.String())
	}
	if err := runDiscoverProjects(&out, "remove", []string{project}); err != nil {
		t.Fatal(err)
	}
	saved, _ := readSavedDiscoveryProjects()
	if len(saved) != 0 {
		t.Fatalf("saved after remove = %v", saved)
	}
}

func TestNudgeRunnerDiscoveryTouchesFileBesideRunnerState(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("PRELOOP_RUNNER_STATE_DIR", dir)
	nudgeRunnerDiscovery()
	if _, err := os.Stat(filepath.Join(dir, discoveryNudgeFile)); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PRELOOP_RUNNER_STATE_DIR", filepath.Join(dir, "absent"))
	nudgeRunnerDiscovery() // no runner state directory: nothing to do, no error
	if _, err := os.Stat(filepath.Join(dir, "absent")); !os.IsNotExist(err) {
		t.Fatal("created a runner state directory")
	}
}
