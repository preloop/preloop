package cmd

import (
	"encoding/json"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/config"
)

// withoutPlatformMachineID stands in for a container that has no
// /etc/machine-id, so the CLI must fall back to its own workstation id.
func withoutPlatformMachineID(t *testing.T) {
	t.Helper()
	oldReader, oldInventory := readMachineID, readInventoryMachineID
	readMachineID = func() (string, error) { return machineIDWithFallback(func() string { return "" }, true) }
	readInventoryMachineID = func() (string, error) { return machineIDWithFallback(func() string { return "" }, false) }
	t.Cleanup(func() { readMachineID, readInventoryMachineID = oldReader, oldInventory })
}

// A current-user report in a container without a platform machine id writes
// the workstation id to the writable config dir instead of asking for
// --device-ref, and later reports reuse it.
func TestCurrentUserReportCreatesWorkstationIdentityWhenWritable(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	withoutPlatformMachineID(t)

	first, _, err := collectDiscoveryInventoryReport("salt", "", "", false)
	if err != nil {
		t.Fatalf("report failed although the config dir is writable: %v", err)
	}
	dir, err := config.GetConfigDir()
	if err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(dir, workstationIDFileName)); err != nil {
		t.Fatalf("workstation id not persisted: %v", err)
	}
	second, _, err := collectDiscoveryInventoryReport("salt", "", "", false)
	if err != nil {
		t.Fatal(err)
	}
	if first.WorkstationFingerprint == "" || first.WorkstationFingerprint != second.WorkstationFingerprint {
		t.Fatalf("fingerprint not stable: %q vs %q", first.WorkstationFingerprint, second.WorkstationFingerprint)
	}
}

// When the config dir cannot be written, the report still asks for
// --device-ref rather than failing silently.
func TestCurrentUserReportAsksForDeviceRefWhenStateIsReadOnly(t *testing.T) {
	if runtime.GOOS == "windows" || os.Geteuid() == 0 {
		t.Skip("directory permission bits do not make the directory read-only here")
	}
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	withoutPlatformMachineID(t)
	if err := os.Chmod(home, 0o500); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.Chmod(home, 0o700) }) //nolint:errcheck

	_, _, err := collectDiscoveryInventoryReport("salt", "", "", false)
	if err == nil || !strings.Contains(err.Error(), "--device-ref") {
		t.Fatalf("expected a --device-ref hint, got %v", err)
	}
}

// One container, one device: a --device-ref given to a report is remembered,
// and onboarding links, runner registration and later reports all hash it.
func TestDeviceRefIsSharedByOnboardingRunnerAndReports(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	t.Setenv("PRELOOP_RUNNER_STATE_DIR", "")
	withoutPlatformMachineID(t)

	// Onboarding ran first and created the fallback id.
	fallback, err := readMachineID()
	if err != nil {
		t.Fatal(err)
	}
	rememberDeviceRef("rig-device") // agents discover --report --device-ref
	withRef, _, err := collectDiscoveryInventoryReport("salt", "rig-device", "", false)
	if err != nil {
		t.Fatal(err)
	}
	want := workstationFingerprint("salt", "rig-device")
	if withRef.WorkstationFingerprint != want {
		t.Fatalf("report fingerprint = %q", withRef.WorkstationFingerprint)
	}
	if withRef.ReplacesWorkstationID != fallback {
		t.Fatalf("report must carry the fallback id it replaces, got %q", withRef.ReplacesWorkstationID)
	}
	id, err := deviceMachineID("")
	if err != nil || id != "rig-device" {
		t.Fatalf("remembered device ref = %q, %v", id, err)
	}
	later, _, err := collectDiscoveryInventoryReport("salt", "", "", false)
	if err != nil || later.WorkstationFingerprint != want {
		t.Fatalf("later report fingerprint = %q, %v", later.WorkstationFingerprint, err)
	}
}

// Without a device ref nothing is replaced.
func TestReportWithoutDeviceRefReplacesNothing(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	withoutPlatformMachineID(t)
	report, _, err := collectDiscoveryInventoryReport("salt", "", "", false)
	if err != nil || report.ReplacesWorkstationID != "" {
		t.Fatalf("replaces = %q, %v", report.ReplacesWorkstationID, err)
	}
}

// A server from before device reconciliation still receives the report.
func TestDiscoveryReportRetriesWithoutReplacedFingerprintOnOlderServer(t *testing.T) {
	var bodies []map[string]any
	client := fakePostClient(func(body any) error {
		raw, _ := json.Marshal(body)
		var m map[string]any
		_ = json.Unmarshal(raw, &m)
		bodies = append(bodies, m)
		if _, ok := m["replaces_workstation_id"]; ok {
			return &api.APIError{StatusCode: 422, Body: `{"detail":[{"loc":["body","replaces_workstation_id"],"type":"extra_forbidden"}]}`}
		}
		return nil
	})
	var resp discoveryReportResponse
	report := discoveryReportRequest{ReplacesWorkstationID: "ab", Evidence: &inventoryReportEvidence{SchemaVersion: 6}}
	if err := postInventoryReport(client, report, &resp); err != nil {
		t.Fatal(err)
	}
	if len(bodies) != 2 {
		t.Fatalf("bodies=%d", len(bodies))
	}
}

// A --device-ref too long to remember is refused rather than used once.
func TestOverlongDeviceRefIsRefused(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	if err := validateDeviceRef(strings.Repeat("d", maxDeviceRefLength+1)); err == nil {
		t.Fatal("overlong device ref accepted")
	}
	if err := validateDeviceRef(strings.Repeat("d", maxDeviceRefLength)); err != nil {
		t.Fatal(err)
	}
	ref := strings.Repeat("d", maxDeviceRefLength)
	rememberDeviceRef(ref)
	if got := rememberedDeviceRef(); got != ref {
		t.Fatalf("remembered %q", got)
	}
}
