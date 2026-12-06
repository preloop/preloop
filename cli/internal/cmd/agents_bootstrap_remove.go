package cmd

// Removal of an organization bootstrap: `agents bootstrap --remove`,
// `--opt-out`, and the runner's own response to an offboard frame, a 410 on
// an inventory route or a revoked credential. Each path ends in the same
// place: no service, no runner credential, no state directory, and no binary
// when the bootstrap installed it. Only ~/.preloop/logs/org-bootstrap.jsonl
// remains (and the opt-out marker after an opt-out).

import (
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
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

// removeOrgBootstrap removes the bootstrap from this device. kind is the
// status posted: offboarded or opted_out.
func removeOrgBootstrap(kind string, fromService bool, out io.Writer) error {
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
	if kind == orgStateOptedOut && client != nil {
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
	}
	owned := orgRemoval.ownsService()
	if owned && !fromService {
		_ = orgRemoval.stopService()
	}
	removedBinary := removeBootstrapBinary(dir, state)
	if err := os.RemoveAll(dir); err != nil {
		logOrgBootstrapStep("remove", orgStateFailed, "other", started)
		return err
	}
	if kind == orgStateOffboarded {
		_ = postOrgBootstrapStatus(client, orgStateOffboarded, "")
	}
	if kind == orgStateOptedOut {
		if err := os.MkdirAll(dir, 0o700); err == nil {
			_ = os.WriteFile(filepath.Join(dir, orgBootstrapOptOutFile), []byte(time.Now().UTC().Format(time.RFC3339)+"\n"), 0o600)
		}
	}
	reason := ""
	if removedBinary {
		reason = "binary_removed"
	}
	logOrgBootstrapStep("remove", kind, reason, started)
	fmt.Fprintf(out, "Removed the organization bootstrap from this device (%s).\n", strings.ReplaceAll(kind, "_", " ")) //nolint:errcheck
	if owned {
		// Last: from inside the service this ends the process.
		if err := orgRemoval.removeService(fromService); err != nil && !errors.Is(err, os.ErrNotExist) {
			return err
		}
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
		if fromService {
			return exec.Command("systemctl", "--user", "stop", "preloop-runner.service").Run()
		}
		return nil
	case "windows":
		return removeWindowsScheduledTask()
	}
	return fmt.Errorf("service removal is not implemented on %s", runtime.GOOS)
}
