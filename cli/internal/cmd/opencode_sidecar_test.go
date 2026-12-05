package cmd

import (
	"bytes"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func writeOpenCodeControlForTest(t *testing.T, doc string) {
	t.Helper()
	if err := os.MkdirAll(openCodeUserConfigDir(), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(openCodeUserConfigPath(), []byte(doc), 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestOpenCodeOnboardEnablesSidecarService(t *testing.T) {
	if runtime.GOOS != "darwin" && runtime.GOOS != "linux" {
		t.Skip("launchd/systemd only")
	}
	calls := stubCodexSidecarInstaller(t)
	agent := AgentConfig{Name: "OpenCode"}
	var out bytes.Buffer

	// OpenCode config without remote control: no service.
	writeOpenCodeControlForTest(t, `{"plugin": []}`)
	maybeEnableCodexSidecarOnOnboard(agent, managedEnrollmentOptions{}, nil, &out)
	if *calls != 0 {
		t.Fatalf("installed an OpenCode sidecar without remote control: %s", out.String())
	}

	// --approvals only: the plugin refuses to run as a sidecar, so no service.
	writeOpenCodeControlForTest(t, `{"preloop": {"control": {"bearer_token": "synthetic", "control_ws_url": "wss://preloop.example.com/ws", "remote_control_enabled": false}}}`)
	maybeEnableCodexSidecarOnOnboard(agent, managedEnrollmentOptions{}, nil, &out)
	if *calls != 0 {
		t.Fatalf("installed an OpenCode sidecar for an approvals-only block: %s", out.String())
	}

	writeOpenCodeControlForTest(t, `{"preloop": {"control": {"bearer_token": "synthetic", "control_ws_url": "wss://preloop.example.com/ws"}}}`)
	maybeEnableCodexSidecarOnOnboard(agent, managedEnrollmentOptions{}, nil, &out)
	if *calls != 1 || !strings.Contains(out.String(), "OpenCode Agent Control sidecar service enabled (remove with `preloop opencode sidecar disable`") {
		t.Fatalf("OpenCode sidecar not enabled: %d %q", *calls, out.String())
	}
	if filepath.Base(agentControlSidecarServiceFile(openCodeAgentControlSidecarSpec())) == filepath.Base(agentControlSidecarServiceFile(codexAgentControlSidecarSpec())) {
		t.Fatal("OpenCode and Codex share a service file")
	}
}

func TestOpenCodeIsASupervisedSidecar(t *testing.T) {
	found := false
	for _, spec := range sidecarSpecs() {
		if spec.Command == "opencode" && spec.PackageName == openCodePluginPackageName {
			found = true
		}
	}
	if !found {
		t.Fatal("OpenCode is not refreshed and supervised by preloop update")
	}
}

func TestOpenCodeControlInstallRegistersPlugin(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	writeOpenCodeControlForTest(t, `{"preloop": {"control": {"url": "https://preloop.example.com"}}}`)
	changed, err := registerOpenCodeControlPlugin()
	if err != nil || !changed {
		t.Fatalf("not registered: %v %v", changed, err)
	}
	doc, _, err := loadOpenCodeUserConfig()
	if err != nil || !openCodePluginRegistered(doc) {
		t.Fatal("registration not written")
	}
	if changed, err := registerOpenCodeControlPlugin(); err != nil || changed {
		t.Fatal("second registration rewrote the config")
	}
}
