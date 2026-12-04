package cmd

import (
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"

	"github.com/preloop/preloop/cli/internal/config"
)

// deviceRefFileName remembers a --device-ref given on this machine, so
// onboarding, the runner and every report hash the same identity.
const deviceRefFileName = "device-ref"

// rememberedDeviceRef returns the device reference saved by an earlier
// command: the device-ref file, else the runner's saved reference.
func rememberedDeviceRef() string {
	if dir, err := config.GetConfigDir(); err == nil {
		if data, err := os.ReadFile(filepath.Join(dir, deviceRefFileName)); err == nil {
			if ref := strings.TrimSpace(string(data)); ref != "" && len(ref) <= maxDeviceRefLength {
				return ref
			}
		}
	}
	if state, err := readRunnerState(); err == nil {
		return strings.TrimSpace(state.DeviceRef)
	}
	return ""
}

// rememberDeviceRef saves an explicit device reference for later commands.
// Best effort: a read-only config dir keeps the reference for this run only.
func rememberDeviceRef(ref string) {
	ref = strings.TrimSpace(ref)
	if ref == "" || len(ref) > maxDeviceRefLength || ref == rememberedDeviceRef() {
		return
	}
	dir, err := config.GetConfigDir()
	if err != nil || os.MkdirAll(dir, 0o700) != nil {
		return
	}
	_ = os.WriteFile(filepath.Join(dir, deviceRefFileName), []byte(ref+"\n"), 0o600)
}

// deviceMachineID is the one current-user identity for this machine: an
// explicit device reference, else a remembered one, else the platform machine id or the CLI's fallback id,
// which is created when the config dir is writable.
func deviceMachineID(explicit string) (string, error) {
	if ref := strings.TrimSpace(explicit); ref != "" {
		return ref, nil
	}
	if ref := rememberedDeviceRef(); ref != "" {
		return ref, nil
	}
	return readMachineID()
}

// replacedWorkstationID returns the CLI's own random fallback workstation id
// when a device reference has taken over from it. The report carries it so
// the server can verify the earlier fingerprint belongs to this machine and
// fold that device into the current one. Only the random fallback id is read,
// never the OS machine id, and no state is written.
func replacedWorkstationID(machineID string) string {
	previous, err := machineIDWithFallback(func() string { return "" }, false)
	previous = strings.TrimSpace(previous)
	if err != nil || !fallbackIDPattern.MatchString(previous) || previous == strings.TrimSpace(machineID) {
		return ""
	}
	return previous
}

// fallbackIDPattern matches ids persistedWorkstationID creates.
var fallbackIDPattern = regexp.MustCompile(`^[0-9a-f]{32}$`)

// maxDeviceRefLength bounds a --device-ref so the remembered value is always
// readable back.
const maxDeviceRefLength = 128

// validateDeviceRef refuses a reference that could not be remembered.
func validateDeviceRef(ref string) error {
	if len(strings.TrimSpace(ref)) > maxDeviceRefLength {
		return fmt.Errorf("--device-ref must be at most %d characters", maxDeviceRefLength)
	}
	return nil
}
