package cmd

import (
	"os"
	"path/filepath"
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
			if ref := strings.TrimSpace(string(data)); ref != "" && len(ref) <= 128 {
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
	if ref == "" || ref == rememberedDeviceRef() {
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

// replacedMachineFingerprint returns the fingerprint of the CLI's own
// fallback workstation id when a device reference has taken over from it, so
// the server can fold that device into the current one. Only the random
// fallback id is read, never the OS machine id, and no state is written.
func replacedMachineFingerprint(salt, machineID string) string {
	previous, err := machineIDWithFallback(func() string { return "" }, false)
	previous = strings.TrimSpace(previous)
	if err != nil || previous == "" || previous == strings.TrimSpace(machineID) {
		return ""
	}
	return workstationFingerprint(salt, previous)
}
