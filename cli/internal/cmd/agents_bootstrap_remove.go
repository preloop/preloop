package cmd

// Removal of an organization bootstrap: `agents bootstrap --remove`,
// `--opt-out`, and the runner's own response to an offboard frame, a 410 on
// an inventory route or a revoked credential. Each path ends in the same
// place: no service, no runner credential, no state directory, no CLI files
// in ~/.preloop that appeared after the bootstrap, and no binary when the
// bootstrap installed it. Only ~/.preloop/logs/org-bootstrap.jsonl remains
// (and the opt-out marker after an opt-out).

import (
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/config"
	"github.com/preloop/preloop/cli/internal/telemetry"
	"github.com/preloop/preloop/cli/internal/version"
)

// orgRemovalDeps are the service side effects of a removal.
type orgRemovalDeps struct {
	// ownsService reports whether the installed runner service is the one a
	// bootstrap wrote. An attended `runner setup` unit is never touched.
	ownsService func() bool
	stopService func() error
	// removeService deletes the definition. From inside the service it is
	// the last step, because unloading the unit ends this process.
	removeService func(fromService bool) error
}

var orgRemoval = orgRemovalDeps{
	ownsService:   orgBootstrapOwnsService,
	stopService:   func() error { return runnerServiceAction("stop") },
	removeService: removeOrgBootstrapService,
}

// errOptOutRefused is returned when the organization disallows opt-out.
var errOptOutRefused = errors.New("your organization does not allow opting this device out; nothing was changed")

// removeRequestedOrgBootstrap runs only for an explicit local --remove.
// Automatic bootstrap and organization runner frames have no authority over
// a separate attended setup or the user's agent configuration.
func removeRequestedOrgBootstrap(out io.Writer) error {
	a := AgentConfig{Name: "Claude Code", ConfigPath: claudeUserSettingsPath()}
	baseURL := ""
	if state, err := readOrgBootstrapState(); err == nil {
		baseURL = state.URL
	}
	// An unattended MCP-only enrollment is keyed on the user registration.
	for _, path := range []string{a.ConfigPath, claudeMCPPath(a)} {
		candidate := a
		candidate.ConfigPath = path
		state, err := readLocalEnrollmentState(candidate)
		if err != nil && !errors.Is(err, os.ErrNotExist) {
			return err
		}
		if state != nil && state.BackupPath != "" && state.RestoredAt == nil && !state.OffboardArchived {
			fmt.Fprintln(out, "Claude Code has a separate local enrollment. To restore it, run preloop agents offboard \"Claude Code\" --local-only.")
			return removeOrgBootstrapWithBinary(orgStateOffboarded, false, true, out)
		}
	}
	changes, err := orphanedAgentConfig(a, baseURL)
	if err != nil {
		return err
	}
	if err := cleanOrphanedAgentConfig(changes); err != nil {
		return err
	}
	if len(changes) > 0 {
		fmt.Fprintln(out, "Removed orphaned Preloop settings from Claude Code.")
	}
	return removeOrgBootstrap(orgStateOffboarded, false, out)
}

// removeOrgBootstrap removes the bootstrap from this device. kind is the
// status posted: offboarded or opted_out.
func removeOrgBootstrap(kind string, fromService bool, out io.Writer) error {
	return removeOrgBootstrapWithBinary(kind, fromService, false, out)
}

func removeOrgBootstrapWithBinary(kind string, fromService, keepBinary bool, out io.Writer) error {
	started := time.Now()
	dir, err := orgBootstrapDir()
	if err != nil {
		return err
	}
	state, _ := readOrgBootstrapState()
	var client *api.Client
	if state != nil && state.URL != "" && state.DeviceTokenFile != "" {
		if token, err := readDeviceToken(state.DeviceTokenFile); err == nil {
			client = api.NewEnrollmentClient(state.URL, token)
		}
	}
	if kind == orgStateOptedOut {
		if client == nil {
			logOrgBootstrapStep("opt_out", orgStateFailed, "device_token", started)
			return errors.New("could not read the device token to record the opt-out; nothing was changed")
		}
		// Ask first: when the organization disallows opt-out nothing changes.
		if err := postOrgBootstrapStatus(client, orgStateOptedOut, ""); err != nil {
			var apiErr *api.APIError
			if errors.As(err, &apiErr) && apiErr.StatusCode == 403 {
				logOrgBootstrapStep("opt_out", "refused", "forbidden", started)
				return errOptOutRefused
			}
			logOrgBootstrapStep("opt_out", orgStateFailed, orgBootstrapHTTPReason(err), started)
			return fmt.Errorf("could not reach the server to record the opt-out; nothing was changed")
		}
		if err := writeOrgBootstrapOptOutMarker(dir); err != nil {
			logOrgBootstrapStep("opt_out", orgStateFailed, "other", started)
			return err
		}
	}
	owned := orgRemoval.ownsService()
	if owned && !fromService {
		_ = orgRemoval.stopService()
	}
	removedBinary := !keepBinary && removeBootstrapBinary(dir, state)
	if err := clearOrgBootstrapState(dir); err != nil {
		logOrgBootstrapStep("remove", orgStateFailed, "other", started)
		return err
	}
	if state != nil {
		// A state an older CLI wrote has no list: derive it the same way.
		removeOrgBootstrapHomeArtifacts(orgBootstrapHomeArtifacts(state))
	}
	removeOrgClaudeLeftovers(owned)
	if kind == orgStateOffboarded {
		_ = postOrgBootstrapStatus(client, orgStateOffboarded, "")
	}
	reason := ""
	if removedBinary {
		reason = "binary_removed"
	}
	logOrgBootstrapStep("remove", kind, reason, started)
	if owned {
		// Last: from inside the service this ends the process.
		if err := orgRemoval.removeService(fromService); err != nil && !errors.Is(err, os.ErrNotExist) {
			return err
		}
	}
	fmt.Fprintf(out, "Removed the organization bootstrap from this device (%s).\n", strings.ReplaceAll(kind, "_", " ")) //nolint:errcheck
	return nil
}

// writeOrgBootstrapOptOutMarker persists the server's acceptance before any
// local teardown so a failed write leaves the local state available for retry.
func writeOrgBootstrapOptOutMarker(dir string) error {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return fmt.Errorf("could not create the opt-out marker directory: %w", err)
	}
	marker := filepath.Join(dir, orgBootstrapOptOutFile)
	if err := writeFileAtomic(marker, []byte(time.Now().UTC().Format(time.RFC3339)+"\n"), 0o600); err != nil {
		return fmt.Errorf("could not persist the opt-out marker: %w", err)
	}
	return nil
}

// orgBootstrapHomeArtifactNames are the files any CLI run may leave in
// ~/.preloop. The bootstrapped runner and hooks create them; a removal must
// not leave them behind when they were not there before.
var orgBootstrapHomeArtifactNames = []string{config.ClientIDFile, telemetry.CountersFile, version.LastCheckFile}

// absentOrgBootstrapHomeArtifacts lists the artifact names missing from
// ~/.preloop now. Never nil, so a recorded empty list is not recomputed.
func absentOrgBootstrapHomeArtifacts() []string {
	absent := []string{}
	home, err := orgBootstrapConfigDir()
	if err != nil {
		return absent
	}
	for _, name := range orgBootstrapHomeArtifactNames {
		if _, err := os.Lstat(filepath.Join(home, name)); errors.Is(err, os.ErrNotExist) {
			absent = append(absent, name)
		}
	}
	return absent
}

// orgBootstrapMtimeSkew is how far a file mtime may trail the enrollment time
// and still be attributed to the enrolled runner.
const orgBootstrapMtimeSkew = time.Second

// orgBootstrapHomeArtifacts decides which artifacts a removal may delete: the
// recorded list; for a state an older CLI wrote (no list) but that enrolled,
// the artifacts absent or created at or after the enrollment (its runner made
// them); otherwise the ones absent now. Files whose mtime trails the enrollment
// by less than orgBootstrapMtimeSkew still count: Linux stamps mtimes from a
// coarse kernel clock that can lag time.Now() by a few milliseconds.
func orgBootstrapHomeArtifacts(previous *orgBootstrapState) []string {
	if previous != nil && previous.HomeArtifacts != nil {
		return previous.HomeArtifacts
	}
	if previous == nil || previous.EnrolledAt == nil {
		return absentOrgBootstrapHomeArtifacts()
	}
	artifacts := []string{}
	home, err := orgBootstrapConfigDir()
	if err != nil {
		return artifacts
	}
	for _, name := range orgBootstrapHomeArtifactNames {
		info, err := os.Lstat(filepath.Join(home, name))
		if errors.Is(err, os.ErrNotExist) || (err == nil && !info.ModTime().Before(previous.EnrolledAt.Add(-orgBootstrapMtimeSkew))) {
			artifacts = append(artifacts, name)
		}
	}
	return artifacts
}

// removeOrgBootstrapHomeArtifacts deletes the recorded artifacts. Names come
// from the state file, so only the known artifact names are honoured.
func removeOrgBootstrapHomeArtifacts(names []string) {
	home, err := orgBootstrapConfigDir()
	if err != nil {
		return
	}
	for _, name := range names {
		if !slices.Contains(orgBootstrapHomeArtifactNames, name) {
			continue
		}
		_ = os.Remove(filepath.Join(home, name))
	}
}

// clearOrgBootstrapState preserves an opt-out even when the runner is also
// cleaning up after the server ended its session.
func clearOrgBootstrapState(dir string) error {
	// Remove a symlink as a single entry, as RemoveAll would.
	info, err := os.Lstat(dir)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if !info.IsDir() {
		return os.Remove(dir)
	}
	entries, err := os.ReadDir(dir)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	for _, entry := range entries {
		if entry.Name() == orgBootstrapOptOutFile && entry.Type().IsRegular() {
			continue
		}
		if err := os.RemoveAll(filepath.Join(dir, entry.Name())); err != nil {
			return err
		}
	}
	if orgBootstrapOptedOut() {
		return nil
	}
	if err := os.Remove(dir); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	return nil
}

// removeBootstrapBinary deletes the binary only when the bootstrap installed
// it (the marker exists) and the file at the recorded path is still the one
// recorded. A developer's own install is never removed.
func removeBootstrapBinary(dir string, state *orgBootstrapState) bool {
	if state == nil || state.Binary == "" || state.BinarySHA256 == "" {
		return false
	}
	marker, err := os.ReadFile(filepath.Join(dir, orgBootstrapMarkerFile)) //nolint:gosec
	if err != nil {
		return false
	}
	// The marker may name the path it covers; when it does, it must match.
	if named := strings.TrimSpace(string(marker)); named != "" && filepath.Clean(named) != filepath.Clean(state.Binary) {
		return false
	}
	if fileSHA256(state.Binary) != state.BinarySHA256 {
		return false
	}
	return os.Remove(state.Binary) == nil
}

// orgBootstrapOwnsService reads the installed unit and checks for the flag
// only a bootstrap writes.
func orgBootstrapOwnsService() bool {
	var path string
	switch runtime.GOOS {
	case "darwin":
		path = launchdPlistPath()
	case "linux":
		path = systemdUserUnitPath()
	case "windows":
		script, err := windowsRunnerTaskScriptPath()
		if err != nil {
			return false
		}
		path = script
	default:
		return false
	}
	data, err := os.ReadFile(path) //nolint:gosec
	return err == nil && strings.Contains(string(data), orgBootstrapServiceFlag)
}

func removeOrgBootstrapService(fromService bool) error {
	switch runtime.GOOS {
	case "darwin":
		path := launchdPlistPath()
		if !fromService {
			_ = exec.Command("launchctl", "unload", path).Run() //nolint:gosec
			return os.Remove(path)
		}
		if err := os.Remove(path); err != nil {
			return err
		}
		// Removing by label needs no file and stops this process.
		return exec.Command("launchctl", "remove", "ai.preloop.runner").Run()
	case "linux":
		_ = exec.Command("systemctl", "--user", "disable", "preloop-runner.service").Run()
		if err := os.Remove(systemdUserUnitPath()); err != nil {
			return err
		}
		_ = exec.Command("systemctl", "--user", "daemon-reload").Run()
		// A unit that failed earlier stays listed as failed after its file
		// is gone; clear that record too.
		_ = exec.Command("systemctl", "--user", "reset-failed", "preloop-runner.service").Run()
		if fromService {
			return exec.Command("systemctl", "--user", "stop", "preloop-runner.service").Run()
		}
		return nil
	case "windows":
		return removeWindowsScheduledTask()
	}
	return fmt.Errorf("service removal is not implemented on %s", runtime.GOOS)
}

// orgClaudePlugin and orgClaudeMarketplace name the plugin the organization
// block enables ("preloop@preloop").
const (
	orgClaudePlugin      = "preloop"
	orgClaudeMarketplace = "preloop"
)

// removeOrgClaudeLeftovers deletes what the organization's Claude plugin and
// the bootstrap service left outside the bootstrap directory: the plugin's
// cache, data and marketplace checkout under the Claude config directory,
// ~/.preloop/claude-org (host id and the plugin's fallback data directory),
// and, when the bootstrap owned the service, the service log it wrote.
// Claude Code installs the plugin again if the organization still enables it.
// Best effort: a file that cannot be removed does not stop the removal.
func removeOrgClaudeLeftovers(ownedService bool) {
	if dir, err := claudeConfigDir(); err == nil {
		plugins := filepath.Join(dir, "plugins")
		cache := filepath.Join(plugins, "cache", orgClaudeMarketplace)
		_ = os.RemoveAll(filepath.Join(cache, orgClaudePlugin))
		_ = os.Remove(cache) // only when no other plugin of it is cached
		_ = os.RemoveAll(filepath.Join(plugins, "data", orgClaudePlugin+"-"+orgClaudeMarketplace))
		_ = os.RemoveAll(filepath.Join(plugins, "marketplaces", orgClaudeMarketplace))
	}
	base, err := orgBootstrapConfigDir()
	if err != nil {
		return
	}
	_ = os.RemoveAll(filepath.Join(base, "claude-org"))
	if ownedService && runtime.GOOS != "linux" {
		// runnerServiceLogPath creates the directory; name the file directly.
		_ = os.Remove(filepath.Join(base, "runner.log"))
	}
}
