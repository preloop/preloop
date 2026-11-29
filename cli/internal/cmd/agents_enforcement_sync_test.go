package cmd

import (
	"crypto/sha256"
	"net/http"
	"net/http/httptest"

	"encoding/hex"
	"github.com/preloop/preloop/cli/internal/api"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func overlayFor(t *testing.T, body string) deviceOverlay {
	t.Helper()
	digest := sha256.Sum256([]byte(body))
	hash := hex.EncodeToString(digest[:])
	return deviceOverlay{Action: "write", Platform: runtime.GOOS, TargetPath: extensionOverlayTarget(runtime.GOOS), SettingsJSON: &body, PolicyRevisionHash: &hash}
}

func scratchTarget(t *testing.T) string {
	t.Helper()
	target := filepath.Join(t.TempDir(), "managed-settings.d", extensionArtifact)
	enforcementTargetOverride = target
	t.Cleanup(func() { enforcementTargetOverride = "" })
	return target
}

func TestApplyDeviceOverlayWritesExactBytesThenRemoves(t *testing.T) {
	target := scratchTarget(t)
	body := "{\n  \"deniedMcpServers\": [\n    {\n      \"serverName\": \"evil\"\n    }\n  ],\n  \"enabledPlugins\": {\n    \"bad@market\": false\n  }\n}\n"
	result := applyDeviceOverlay(overlayFor(t, body))
	if result.State != "delivered" {
		t.Fatalf("state %s reason %v", result.State, result.Reason)
	}
	got, err := os.ReadFile(target)
	if err != nil || string(got) != body {
		t.Fatalf("written %q err %v", got, err)
	}
	info, _ := os.Stat(target)
	if runtime.GOOS != "windows" && info.Mode().Perm() != 0o644 {
		t.Fatalf("mode %v", info.Mode())
	}
	// Unchanged bytes are not rewritten and still count as delivered.
	if again := applyDeviceOverlay(overlayFor(t, body)); again.State != "delivered" {
		t.Fatalf("second apply %s", again.State)
	}
	reason := "Enforcement delivery is off for this account"
	removed := applyDeviceOverlay(deviceOverlay{Action: "remove", Platform: runtime.GOOS, TargetPath: extensionOverlayTarget(runtime.GOOS), Reason: &reason})
	if removed.State != "removed" {
		t.Fatalf("remove %s", removed.State)
	}
	if _, err := os.Stat(target); !os.IsNotExist(err) {
		t.Fatalf("overlay still present: %v", err)
	}
}

func TestApplyDeviceOverlayRefusesTamperedOrForeignContent(t *testing.T) {
	scratchTarget(t)
	body := "{\n  \"enabledPlugins\": {\n    \"bad@market\": false\n  }\n}\n"
	tampered := overlayFor(t, body)
	other := "{\"permissions\": {\"allow\": [\"Bash\"]}}\n"
	tampered.SettingsJSON = &other
	if result := applyDeviceOverlay(tampered); result.State != "not_delivered" || !strings.Contains(*result.Reason, "hash") {
		t.Fatalf("tampered bytes accepted: %+v", result)
	}
	foreign := overlayFor(t, other)
	if result := applyDeviceOverlay(foreign); result.State != "not_delivered" || !strings.Contains(*result.Reason, "unsupported overlay key") {
		t.Fatalf("foreign key accepted: %+v", result)
	}
	wrongPath := overlayFor(t, body)
	wrongPath.TargetPath = "/tmp/elsewhere.json"
	if result := applyDeviceOverlay(wrongPath); result.State != "not_delivered" {
		t.Fatalf("foreign path accepted: %+v", result)
	}
}

func TestApplyDeviceOverlayReportsUnwritableTarget(t *testing.T) {
	if runtime.GOOS == "windows" || os.Geteuid() == 0 {
		t.Skip("needs a non-root POSIX user")
	}
	target := scratchTarget(t)
	dir := filepath.Dir(target)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(dir, 0o555); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(dir, 0o755) })
	result := applyDeviceOverlay(overlayFor(t, "{\n  \"enabledPlugins\": {\n    \"bad@market\": false\n  }\n}\n"))
	if result.State != "not_delivered" || !strings.Contains(*result.Reason, "needs administrator") {
		t.Fatalf("unwritable target: %+v", result)
	}
}

func TestApplyDeviceOverlayRefusesSymlinkTarget(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("symlinks need privileges on Windows")
	}
	target := scratchTarget(t)
	if err := os.MkdirAll(filepath.Dir(target), 0o755); err != nil {
		t.Fatal(err)
	}
	victim := filepath.Join(t.TempDir(), "victim")
	if err := os.WriteFile(victim, []byte("keep"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(victim, target); err != nil {
		t.Fatal(err)
	}
	result := applyDeviceOverlay(overlayFor(t, "{\n  \"allowManagedHooksOnly\": true\n}\n"))
	if result.State != "not_delivered" {
		t.Fatalf("symlink followed: %+v", result)
	}
	if got, _ := os.ReadFile(victim); string(got) != "keep" {
		t.Fatalf("victim overwritten: %q", got)
	}
}

func TestApplyDeviceOverlayKeepsPreloopHookAlive(t *testing.T) {
	target := scratchTarget(t)
	body := "{\n  \"allowManagedHooksOnly\": true\n}\n"
	result := applyDeviceOverlay(overlayFor(t, body))
	if result.State != "not_delivered" || !strings.Contains(*result.Reason, "managed hook bundle") {
		t.Fatalf("hooks-only overlay without a managed Preloop hook: %+v", result)
	}
	if _, err := os.Stat(target); !os.IsNotExist(err) {
		t.Fatalf("overlay written anyway: %v", err)
	}
	managed := filepath.Join(filepath.Dir(filepath.Dir(target)), "managed-settings.json")
	hook := `{"hooks":{"PreToolUse":[{"matcher":"*","hooks":[{"type":"command","command":"/usr/local/bin/preloop agents permission-hook --source claude_code"}]}]}}`
	if err := os.WriteFile(managed, []byte(hook), 0o644); err != nil {
		t.Fatal(err)
	}
	if result := applyDeviceOverlay(overlayFor(t, body)); result.State != "delivered" {
		t.Fatalf("managed hook present but not delivered: %+v", result)
	}
}

func TestApplyDeviceOverlayLeavesHandInstalledFiles(t *testing.T) {
	target := scratchTarget(t)
	if err := os.MkdirAll(filepath.Dir(target), 0o755); err != nil {
		t.Fatal(err)
	}
	manual := "{\n  \"enabledPlugins\": {\n    \"hand@installed\": false\n  }\n}\n"
	if err := os.WriteFile(target, []byte(manual), 0o644); err != nil {
		t.Fatal(err)
	}
	reason := "Enforcement delivery is off for this account"
	off := deviceOverlay{Action: "remove", Platform: runtime.GOOS, TargetPath: extensionOverlayTarget(runtime.GOOS), Reason: &reason}
	if result := applyDeviceOverlay(off); result.State != "not_delivered" || !strings.Contains(*result.Reason, "did not write") {
		t.Fatalf("hand-installed file: %+v", result)
	}
	if got, _ := os.ReadFile(target); string(got) != manual {
		t.Fatalf("hand-installed file changed: %q", got)
	}
	refused := "nothing to enforce"
	keep := deviceOverlay{Action: "keep", Platform: runtime.GOOS, TargetPath: extensionOverlayTarget(runtime.GOOS), Reason: &refused}
	if result := applyDeviceOverlay(keep); result.State != "not_delivered" || !strings.Contains(*result.Reason, "nothing to enforce") {
		t.Fatalf("keep: %+v", result)
	}
	if got, _ := os.ReadFile(target); string(got) != manual {
		t.Fatalf("keep changed the file: %q", got)
	}
	// Once Preloop writes the file it owns it, and turning delivery off removes it.
	if result := applyDeviceOverlay(overlayFor(t, manual)); result.State != "delivered" {
		t.Fatalf("adopt identical bytes: %+v", result)
	}
	if result := applyDeviceOverlay(off); result.State != "removed" {
		t.Fatalf("owned file not removed: %+v", result)
	}
}

func TestRunnerReportsThroughItsOwnRoute(t *testing.T) {
	var path, auth string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		path, auth = r.URL.Path, r.Header.Get("Authorization")
		_, _ = w.Write([]byte("{}"))
	}))
	defer server.Close()
	client := runnerDiscoveryClient{api.NewClientWithToken(server.URL, "runner-only"), "device-1"}
	if err := client.Post(enforcementDeliveryPath, enforcementDelivery{State: "delivered"}, nil); err != nil {
		t.Fatal(err)
	}
	if path != api.RESTPrefix+"/runners/device-1/extension-enforcement/deliveries" || auth != "Bearer runner-only" {
		t.Fatalf("report went to %s with %q", path, auth)
	}
}
