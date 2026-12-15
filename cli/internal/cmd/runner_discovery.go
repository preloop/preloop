package cmd

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math/rand/v2"
	"net"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync/atomic"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/config"
)

type runnerDiscoveryState struct {
	RunnerID        string    `json:"runner_id"`
	Server          string    `json:"server"`
	LastRun         time.Time `json:"last_run,omitempty"`
	LastSuccess     time.Time `json:"last_success,omitempty"`
	NextAttempt     time.Time `json:"next_attempt"`
	FailureReason   string    `json:"failure_reason,omitempty"`
	HTTPStatus      int       `json:"http_status,omitempty"`
	Result          string    `json:"result"`
	Failures        int       `json:"failures"`
	IntervalSeconds int       `json:"interval_seconds,omitempty"`
	// WatchFingerprint summarizes the watched extension paths at the last
	// successful report; a different value triggers an early report.
	WatchFingerprint string `json:"watch_fingerprint,omitempty"`
	// Trigger says what started the last attempt: startup, schedule, change
	// or session_start.
	Trigger  string                   `json:"trigger,omitempty"`
	Coverage *runnerDiscoveryCoverage `json:"coverage,omitempty"`
}

// runnerDiscoveryCoverage is what the last successful report scanned.
type runnerDiscoveryCoverage struct {
	// Profiles is "current" (the runner's own profile) or "all_users".
	Profiles     string   `json:"profiles"`
	ProjectRoots int      `json:"project_roots"`
	PartialKinds []string `json:"partial_kinds"`
}

// runnerDiscoveryStatus is the heartbeat's view of the schedule, so the
// console can show the last successful scan and the next attempt.
type runnerDiscoveryStatus struct {
	Result          string                   `json:"result"`
	LastSuccess     *time.Time               `json:"last_success,omitempty"`
	NextAttempt     *time.Time               `json:"next_attempt,omitempty"`
	IntervalSeconds int                      `json:"interval_seconds,omitempty"`
	Trigger         string                   `json:"trigger,omitempty"`
	Coverage        *runnerDiscoveryCoverage `json:"coverage,omitempty"`
}

// Early reports wait at least this long after the previous attempt, so an
// editor saving repeatedly produces one report, not one a minute.
const runnerDiscoveryEarlyGap = 2 * time.Minute

// A session start asks for a report when the last one is older than this.
const runnerDiscoverySessionFreshness = 10 * time.Minute

type runnerDiscoverySchedule struct {
	runnerDiscoveryState
	random func() float64
}

func newRunnerDiscoverySchedule(now time.Time, saved runnerDiscoveryState, random func() float64) *runnerDiscoverySchedule {
	s := &runnerDiscoverySchedule{runnerDiscoveryState: saved, random: random}
	startup := now.Add(30*time.Second + time.Duration(random()*float64(270*time.Second)))
	if s.NextAttempt.Before(startup) {
		s.NextAttempt = startup
	}
	return s
}

func runnerDiscoveryEnvironmentDisabled() bool {
	switch strings.ToLower(strings.TrimSpace(os.Getenv(discoveryReportEnv))) {
	case "0", "false", "no", "off":
		return true
	}
	return false
}

func runnerDiscoveryInterval(local string, policy int) time.Duration {
	interval, err := time.ParseDuration(local)
	if err != nil {
		interval = 24 * time.Hour
	}
	if policy > 0 {
		interval = time.Duration(policy) * time.Second
	}
	if interval < time.Hour {
		interval = time.Hour
	}
	if interval > 7*24*time.Hour {
		interval = 7 * 24 * time.Hour
	}
	return interval
}

func (s *runnerDiscoverySchedule) due(now time.Time, interval time.Duration) bool {
	return !now.Before(s.NextAttempt) && (s.LastSuccess.IsZero() || now.Sub(s.LastSuccess) >= interval*9/10)
}

// Wake for a due report between the usual policy/configuration polls.
func (s *runnerDiscoverySchedule) pollDelay(now time.Time) time.Duration {
	if until := s.NextAttempt.Sub(now); until > 0 && until < time.Minute {
		return until
	}
	return time.Minute
}

func (s *runnerDiscoverySchedule) completed(now time.Time, interval time.Duration, err error) {
	s.LastRun = now
	s.FailureReason, s.HTTPStatus = "", 0
	if err == nil {
		s.LastSuccess, s.Failures, s.Result = now, 0, "reported"
		s.IntervalSeconds = int(interval / time.Second)
		s.NextAttempt = now.Add(runnerDiscoveryJitter(interval, s.random()))
		return
	}
	s.Failures++
	s.Result = "failed; retry scheduled"
	s.FailureReason, s.HTTPStatus = runnerDiscoveryFailureReason(err)
	delay := time.Minute * time.Duration(1<<min(s.Failures-1, 6))
	if delay >= time.Hour {
		delay = time.Duration(float64(time.Hour) * (0.8 + 0.2*s.random()))
	} else {
		delay = time.Duration(float64(delay) * (1 + 0.2*s.random()))
	}
	s.NextAttempt = now.Add(delay)
}

// Only fixed diagnostics leave the machine. Validation bodies can include the
// rejected input, and transport errors can include a server URL or a local path.
func runnerDiscoveryFailureReason(err error) (string, int) {
	var apiErr *api.APIError
	if errors.As(err, &apiErr) {
		var body struct {
			Detail json.RawMessage `json:"detail"`
		}
		_ = json.Unmarshal([]byte(apiErr.Body), &body)
		var reason string
		var fields []struct {
			Msg string `json:"msg"`
		}
		if json.Unmarshal(body.Detail, &reason) != nil && json.Unmarshal(body.Detail, &fields) == nil && len(fields) > 0 {
			reason = strings.TrimPrefix(fields[0].Msg, "Value error, ")
		}
		switch reason {
		case candidateMismatchReason, "Profile completeness and error must agree",
			"Version 3 candidates must match evidence application contexts",
			"Candidate extensions must match application extensions",
			"Report must describe this runner's device", "Collection window is in the future",
			"Runner lacks report_discovery capability", "Automatic discovery disabled",
			"Invalid runner credentials", "Runner discovery unavailable":
			return reason, apiErr.StatusCode
		}
		return "Discovery request rejected", apiErr.StatusCode
	}
	var netErr net.Error
	if errors.As(err, &netErr) {
		return "Could not reach the discovery service", 0
	}
	switch err.Error() {
	case "extension content incomplete; retry scheduled":
		return "Extension content upload incomplete", 0
	case "discovery privacy salt unavailable":
		return "Discovery privacy salt unavailable", 0
	case "could not determine workstation identity without writing state; supply --device-ref",
		"could not determine workstation identity: the Preloop config directory is not writable; supply --device-ref":
		return "Workstation identity unavailable", 0
	}
	return "Discovery collection or reporting failed", 0
}

type runnerDiscoveryFailure struct {
	Reason      string    `json:"reason"`
	HTTPStatus  int       `json:"http_status,omitempty"`
	NextAttempt time.Time `json:"next_attempt"`
}

var lastRunnerDiscoveryFailure atomic.Pointer[runnerDiscoveryFailure]

var lastRunnerDiscoveryStatus atomic.Pointer[runnerDiscoveryStatus]

func (state runnerDiscoveryState) status() *runnerDiscoveryStatus {
	if state.Result == "" {
		return nil
	}
	status := &runnerDiscoveryStatus{Result: state.Result, IntervalSeconds: state.IntervalSeconds, Trigger: state.Trigger, Coverage: state.Coverage}
	if !state.LastSuccess.IsZero() {
		last := state.LastSuccess
		status.LastSuccess = &last
	}
	if !state.NextAttempt.IsZero() && (state.Result == "reported" || state.Failures > 0) {
		next := state.NextAttempt
		status.NextAttempt = &next
	}
	return status
}

func (state runnerDiscoveryState) failure() *runnerDiscoveryFailure {
	if state.Result != "failed; retry scheduled" {
		return nil
	}
	reason := state.FailureReason
	if reason == "" {
		reason = "Discovery collection or reporting failed"
	}
	return &runnerDiscoveryFailure{Reason: reason, HTTPStatus: state.HTTPStatus, NextAttempt: state.NextAttempt}
}

func runnerDiscoveryJitter(interval time.Duration, random float64) time.Duration {
	return max(time.Hour, min(7*24*time.Hour, time.Duration(float64(interval)*(0.9+0.2*random))))
}

type runnerDiscoveryPolicy struct {
	Enabled         bool   `json:"enabled"`
	IntervalSeconds int    `json:"interval_seconds"`
	Salt            string `json:"salt"`
}

// This adapter confines the runner credential to its own reporting routes.
// The shared serializer retains downgrade handling and all privacy controls.
type runnerDiscoveryClient struct {
	client   *api.Client
	runnerID string
}

// runnerRouteSuffix maps a runner GET to its /runners/{id}/ route, or "".
func runnerRouteSuffix(path string) string {
	route, query, _ := strings.Cut(path, "?")
	if route != runnerOverlayPath {
		return ""
	}
	suffix := "extension-enforcement/device-overlay"
	if query != "" {
		suffix += "?" + query
	}
	return suffix
}

// Get reads a runner-credential route; only the device overlay is one.
func (c runnerDiscoveryClient) Get(path string, result interface{}) error {
	suffix := runnerRouteSuffix(path)
	if suffix == "" {
		return fmt.Errorf("unsupported runner discovery route")
	}
	return c.client.Get(api.RESTPrefix+"/runners/"+c.runnerID+"/"+suffix, result)
}

func (c runnerDiscoveryClient) Post(path string, body interface{}, result interface{}) error {
	suffix := ""
	switch path {
	case discoveryReportPath:
		suffix = "discovery-reports"
	case contentMissingPath:
		suffix = "extension-content/missing"
	case contentUploadPath:
		suffix = "extension-content"
	case enforcementDeliveryPath:
		suffix = "extension-enforcement/deliveries"
	default:
		return fmt.Errorf("unsupported runner discovery route")
	}
	return c.client.Post(api.RESTPrefix+"/runners/"+c.runnerID+"/"+suffix, body, result)
}

func runnerDiscoveryStatePath() (string, error) {
	path, err := runnerStatePath()
	if err != nil {
		return "", err
	}
	return filepath.Join(filepath.Dir(path), "runner-discovery.json"), nil
}

func readRunnerDiscoveryState() runnerDiscoveryState {
	var state runnerDiscoveryState
	path, err := runnerDiscoveryStatePath()
	if err == nil {
		if data, err := os.ReadFile(path); err == nil {
			_ = json.Unmarshal(data, &state)
		}
	}
	return state
}

func saveRunnerDiscoveryState(state runnerDiscoveryState) error {
	path, err := runnerDiscoveryStatePath()
	if err != nil {
		return err
	}
	data, err := json.MarshalIndent(state, "", "  ")
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		return err
	}
	file, err := os.CreateTemp(filepath.Dir(path), ".runner-discovery-*")
	if err != nil {
		return err
	}
	defer os.Remove(file.Name())
	if _, err = file.Write(data); err != nil {
		file.Close()
		return err
	}
	if err = file.Close(); err != nil {
		return err
	}
	return os.Rename(file.Name(), path)
}

func runRunnerDiscoveryReport(client runnerDiscoveryClient, salt, deviceRef string, projects []string) (*runnerDiscoveryCoverage, error) {
	allUsers := inventoryProfiles.Elevated()
	coverage := &runnerDiscoveryCoverage{Profiles: "current", PartialKinds: []string{}}
	if allUsers {
		// Profile scans read each user's own registry only; explicit roots
		// would mix one user's project into another's profile.
		coverage.Profiles, projects = "all_users", nil
	}
	coverage.ProjectRoots = len(projects)
	report, _, err := collectDiscoveryInventoryReport(salt, deviceRef, client.client.BaseURL(), allUsers, projects...)
	if err != nil {
		return nil, err
	}
	partial := map[string]bool{}
	if report.Evidence != nil {
		for _, app := range report.Evidence.Applications {
			for kind, state := range app.KindCompleteness {
				if state != "complete" {
					partial[kind] = true
				}
			}
		}
	}
	for kind := range partial {
		coverage.PartialKinds = append(coverage.PartialKinds, kind)
	}
	sort.Strings(coverage.PartialKinds)
	// A salt rotation also updates the next heartbeat's device identity. If the
	// server still has the old fingerprint, this attempt fails closed and the
	// retry follows the heartbeat, without using an operator login.
	runnerFingerprint.Store(report.WorkstationFingerprint)
	_, content, err := sendInventoryReportWithContent(client, os.Stderr, report, salt, allUsers, nil, nil)
	if err == nil && content.Failed {
		return nil, errors.New("extension content incomplete; retry scheduled")
	}
	if err != nil {
		return nil, err
	}
	return coverage, nil
}

// runnerDiscoveryWorker separates the clock and I/O so tests can advance days
// without sleeping or running a service. Policy failures stop collection.
type runnerDiscoveryWorker struct {
	schedule    *runnerDiscoverySchedule
	policy      runnerDiscoveryPolicy
	nextPolicy  time.Time
	fetchPolicy func(*runnerDiscoveryPolicy) error
	report      func(string) (*runnerDiscoveryCoverage, error)
	// watch fingerprints the watched extension paths; nil disables early
	// reports. nudged returns when a session last started (zero if never).
	watch  func() string
	nudged func() time.Time
}

// earlyTrigger names why a report should run before its schedule, or "".
func (w *runnerDiscoveryWorker) earlyTrigger(now time.Time) (string, string) {
	s := w.schedule
	if w.watch == nil || s.LastRun.IsZero() || s.Failures > 0 || now.Sub(s.LastRun) < runnerDiscoveryEarlyGap {
		return "", ""
	}
	fingerprint := w.watch()
	if s.WatchFingerprint != "" && fingerprint != s.WatchFingerprint {
		return "change", fingerprint
	}
	if w.nudged != nil {
		if started := w.nudged(); started.After(s.LastRun) && now.Sub(s.LastSuccess) >= runnerDiscoverySessionFreshness {
			return "session_start", fingerprint
		}
	}
	return "", fingerprint
}

func (w *runnerDiscoveryWorker) tick(now time.Time, cfg config.RunnerDiscoveryConfig, configErr error) {
	s := w.schedule
	if configErr != nil {
		s.Result = "configuration unavailable; collection skipped"
		return
	}
	if (cfg.Enabled != nil && !*cfg.Enabled) || runnerDiscoveryEnvironmentDisabled() {
		s.Result = "disabled on device"
		return
	}
	interval := runnerDiscoveryInterval(cfg.Interval, w.policy.IntervalSeconds)
	if !now.Before(w.nextPolicy) {
		err := w.fetchPolicy(&w.policy)
		if err == nil && w.policy.Enabled && len(w.policy.Salt) < 32 {
			err = errors.New("discovery privacy salt unavailable")
		}
		if err != nil {
			s.completed(now, interval, err)
			w.nextPolicy = s.NextAttempt
			w.policy.Enabled = false
			return
		}
		w.nextPolicy = now.Add(5 * time.Minute)
		if !w.policy.Enabled {
			s.Result = "disabled by account policy"
		}
	}
	if !w.policy.Enabled {
		if s.Failures == 0 {
			s.Result = "disabled by account policy"
		}
		return
	}
	interval = runnerDiscoveryInterval(cfg.Interval, w.policy.IntervalSeconds)
	if !s.LastSuccess.IsZero() && s.Failures == 0 && s.IntervalSeconds != int(interval/time.Second) {
		s.NextAttempt = s.LastSuccess.Add(runnerDiscoveryJitter(interval, s.random()))
		s.IntervalSeconds = int(interval / time.Second)
	}
	trigger, fingerprint := w.earlyTrigger(now)
	if trigger == "" && !s.due(now, interval) {
		return
	}
	if trigger == "" {
		trigger = "schedule"
		if s.LastRun.IsZero() {
			trigger = "startup"
		}
	}
	if fingerprint == "" && w.watch != nil {
		fingerprint = w.watch()
	}
	// Fingerprint before collecting, so an edit during the scan triggers
	// another report rather than being absorbed into this one.
	coverage, err := w.report(w.policy.Salt)
	s.Trigger = trigger
	s.completed(now, interval, err)
	if err == nil {
		s.WatchFingerprint, s.Coverage = fingerprint, coverage
	}
}

func startRunnerDiscovery(state *runnerState) func() {
	if runnerOnce.registersEphemeral() {
		return func() {}
	}
	server, err := runnerControlPlaneURL()
	if err != nil {
		return func() {}
	}
	client := runnerDiscoveryClient{api.NewClientWithToken(server, state.Token), state.ID}
	saved := readRunnerDiscoveryState()
	if saved.RunnerID != state.ID || saved.Server != server {
		saved = runnerDiscoveryState{RunnerID: state.ID, Server: server}
	}
	lastRunnerDiscoveryFailure.Store(saved.failure())
	lastRunnerDiscoveryStatus.Store(saved.status())
	now := time.Now().UTC()
	startupFraction := rand.Float64()
	schedule := newRunnerDiscoverySchedule(now, saved, func() float64 { return startupFraction })
	schedule.random = rand.Float64
	startupAt := now.Add(30*time.Second + time.Duration(startupFraction*float64(270*time.Second)))
	worker := runnerDiscoveryWorker{
		schedule: schedule,
		fetchPolicy: func(policy *runnerDiscoveryPolicy) error {
			err := client.client.Get(api.RESTPrefix+"/runners/"+state.ID+"/discovery-policy", policy)
			observeOrgRunnerAnswer(err)
			return err
		},
		report: func(salt string) (*runnerDiscoveryCoverage, error) {
			cfg, _ := config.Load()
			coverage, err := runRunnerDiscoveryReport(client, salt, state.DeviceRef, optedInDiscoveryProjects(cfg))
			observeOrgRunnerAnswer(err)
			return coverage, err
		},
		watch: func() string {
			home, err := os.UserHomeDir()
			if err != nil {
				return ""
			}
			cfg, _ := config.Load()
			return discoveryWatchFingerprint(home, optedInDiscoveryProjects(cfg))
		},
		nudged: func() time.Time {
			path, err := discoveryNudgePath()
			if err != nil {
				return time.Time{}
			}
			info, err := os.Stat(path)
			if err != nil {
				return time.Time{}
			}
			return info.ModTime().UTC()
		},
	}
	if saved.Failures > 0 {
		worker.nextPolicy = schedule.NextAttempt
	}
	stop := make(chan struct{})
	go func() {
		timer := time.NewTimer(time.Until(startupAt))
		defer timer.Stop()
		for {
			select {
			case <-stop:
				return
			case <-timer.C:
			}
			cfg, loadErr := config.Load()
			local := config.RunnerDiscoveryConfig{}
			if cfg != nil {
				local = cfg.Runner.Discovery
			}
			worker.tick(time.Now().UTC(), local, loadErr)
			if schedule.runnerDiscoveryState != saved {
				lastRunnerDiscoveryFailure.Store(schedule.failure())
				lastRunnerDiscoveryStatus.Store(schedule.status())
				if saveRunnerDiscoveryState(schedule.runnerDiscoveryState) == nil {
					saved = schedule.runnerDiscoveryState
				}
			}
			timer.Reset(schedule.pollDelay(time.Now()))
		}
	}()
	return func() { close(stop) }
}

func printRunnerDiscoveryStatus(out io.Writer) {
	state := readRunnerDiscoveryState()
	result := state.Result
	cfg, err := config.Load()
	if runnerDiscoveryEnvironmentDisabled() || (err == nil && cfg.Runner.Discovery.Enabled != nil && !*cfg.Runner.Discovery.Enabled) {
		result = "disabled on device"
	}
	if result == "" {
		result = "not run yet"
	}
	fmt.Fprintf(out, "discovery: %s\n", result)
	if result == state.Result {
		if failure := state.failure(); failure != nil {
			fmt.Fprintf(out, "discovery_reason: %s", failure.Reason)
			if failure.HTTPStatus != 0 {
				fmt.Fprintf(out, " (HTTP %d)", failure.HTTPStatus)
			}
			fmt.Fprintln(out)
			fmt.Fprintf(out, "discovery_next_attempt: %s\n", failure.NextAttempt.Format(time.RFC3339))
		}
	}
	if !state.LastRun.IsZero() {
		fmt.Fprintf(out, "discovery_last_run: %s\n", state.LastRun.Format(time.RFC3339))
	}
	if !state.LastSuccess.IsZero() {
		fmt.Fprintf(out, "discovery_last_success: %s\n", state.LastSuccess.Format(time.RFC3339))
	}
	if status := state.status(); result == state.Result && status != nil && status.NextAttempt != nil && state.Failures == 0 {
		fmt.Fprintf(out, "discovery_next_attempt: %s\n", status.NextAttempt.Format(time.RFC3339))
	}
	if state.Trigger != "" {
		fmt.Fprintf(out, "discovery_last_trigger: %s\n", state.Trigger)
	}
	if c := state.Coverage; c != nil {
		scope := "current user profile"
		if c.Profiles == "all_users" {
			scope = "all user profiles"
		}
		fmt.Fprintf(out, "discovery_coverage: %s, %d project root(s)", scope, c.ProjectRoots)
		if len(c.PartialKinds) > 0 {
			fmt.Fprintf(out, "; incomplete: %s", strings.Join(c.PartialKinds, ", "))
		}
		fmt.Fprintln(out)
	}
	if projects := optedInDiscoveryProjects(cfg); len(projects) == 0 {
		fmt.Fprintln(out, "Include a project's skills and hooks: preloop agents discover projects add <dir>")
	}
	fmt.Fprintln(out, "Turn off discovery: set runner.discovery.enabled: false in your Preloop config.")
}
