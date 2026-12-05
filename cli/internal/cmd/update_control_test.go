package cmd

import (
	"bufio"
	"bytes"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func stubSidecarInstallerCalls(t *testing.T) *int {
	t.Helper()
	calls := 0
	orig := agentControlSidecarServiceInstaller
	t.Cleanup(func() { agentControlSidecarServiceInstaller = orig })
	agentControlSidecarServiceInstaller = func(spec agentControlSidecarSpec, _ io.Writer) error {
		calls++
		path := agentControlSidecarServiceFile(spec)
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			return err
		}
		return os.WriteFile(path, []byte("unit"), 0o644)
	}
	return &calls
}

func writeControlConfigForTest(t *testing.T, spec agentControlSidecarSpec) {
	t.Helper()
	path := spec.ConfigPath()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte("{}"), 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestUpdateCreatesMissingSidecarService(t *testing.T) {
	if runtime.GOOS != "darwin" && runtime.GOOS != "linux" {
		t.Skip("launchd/systemd only")
	}
	t.Setenv("HOME", t.TempDir())
	calls := stubSidecarInstallerCalls(t)
	spec := codexAgentControlSidecarSpec()

	// Not onboarded with control: nothing to create.
	if action, err := ensureMissingSidecarService(spec); err != nil || action != "" || *calls != 0 {
		t.Fatalf("created a service without a control config: %q %v %d", action, err, *calls)
	}
	writeControlConfigForTest(t, spec)
	action, err := ensureMissingSidecarService(spec)
	if err != nil || action != "installed service" || *calls != 1 {
		t.Fatalf("missing service not created: %q %v %d", action, err, *calls)
	}
	// Present: left to the regular refresh.
	if action, _ := ensureMissingSidecarService(spec); action != "" || *calls != 1 {
		t.Fatalf("recreated an existing service: %q", action)
	}
}

func TestUpdateHonoursDisabledSidecar(t *testing.T) {
	if runtime.GOOS != "darwin" && runtime.GOOS != "linux" {
		t.Skip("launchd/systemd only")
	}
	t.Setenv("HOME", t.TempDir())
	calls := stubSidecarInstallerCalls(t)
	orig := runSidecarServiceManager
	t.Cleanup(func() { runSidecarServiceManager = orig })
	runSidecarServiceManager = func(string, ...string) error { return nil }
	spec := codexAgentControlSidecarSpec()
	writeControlConfigForTest(t, spec)
	if _, err := ensureMissingSidecarService(spec); err != nil || *calls != 1 {
		t.Fatal("setup failed")
	}
	if err := disableAgentControlSidecarService(spec); err != nil {
		t.Fatal(err)
	}
	if action, _ := ensureMissingSidecarService(spec); action != "" || *calls != 1 {
		t.Fatalf("update re-created a service the user disabled: %q", action)
	}
}

func TestUpdateRegistersOpenCodeWithControl(t *testing.T) {
	doc := map[string]interface{}{"preloop": map[string]interface{}{"control": map[string]interface{}{"url": "https://preloop.example.com"}}}
	if !registerOpenCodeForControl(doc) || !openCodePluginRegistered(doc) {
		t.Fatal("OpenCode with a control block was not registered")
	}
	if registerOpenCodeForControl(doc) {
		t.Fatal("registered twice")
	}
	if registerOpenCodeForControl(map[string]interface{}{}) {
		t.Fatal("registered OpenCode without remote control")
	}
}

func TestUpdateRefreshKeepsSidecar(t *testing.T) {
	opts := agentIntegrationRefreshOptions(installedAgentIntegration{agent: AgentConfig{Name: "Codex CLI"}, state: localEnrollmentState{ControlEnabled: true, Level: "tools"}}, nil, nil, io.Discard)
	if opts.NoSidecar {
		t.Fatal("update refresh still skips the sidecar")
	}
}

func TestUpdateOffersControlToOlderAgents(t *testing.T) {
	older := installedAgentIntegration{agent: AgentConfig{Name: "Codex CLI"}, state: localEnrollmentState{Level: "tools"}}
	for _, tc := range []struct {
		name        string
		entry       installedAgentIntegration
		interactive bool
		answer      string
		want        bool
	}{
		{"accept default", older, true, "\n", true},
		{"decline", older, true, "n\n", false},
		{"non-interactive never changes", older, false, "", false},
		{"already on", installedAgentIntegration{agent: older.agent, state: localEnrollmentState{Level: "tools", ControlEnabled: true}}, true, "\n", false},
		{"native stays untouched", installedAgentIntegration{agent: older.agent, state: localEnrollmentState{Level: "native"}}, true, "\n", false},
		{"unsupported agent", installedAgentIntegration{agent: AgentConfig{Name: "Example Unknown"}, state: localEnrollmentState{Level: "tools"}}, true, "\n", false},
	} {
		var out bytes.Buffer
		got := offerAgentControl(tc.entry, tc.interactive, bufio.NewReader(strings.NewReader(tc.answer)), &out)
		if got != tc.want {
			t.Errorf("%s: offered=%v want %v (%s)", tc.name, got, tc.want, out.String())
		}
	}
}

func TestAgentControlStatusLine(t *testing.T) {
	for _, tc := range []struct {
		remote *managedAgentSummary
		want   string
	}{
		{&managedAgentSummary{ControlOnline: true}, "Codex CLI: remote control online"},
		{&managedAgentSummary{ControlOfflineReason: "sidecar_stopped"}, "Codex CLI: remote control offline (sidecar stopped; run preloop codex sidecar status)"},
		{&managedAgentSummary{ControlOfflineReason: "agent_window_closed"}, "Codex CLI: remote control offline (agent window closed)"},
		{&managedAgentSummary{}, "Codex CLI: remote control offline (not connected)"},
		{nil, "Codex CLI: remote control offline (not registered with this account)"},
	} {
		if got := agentControlStatusLine(AgentConfig{Name: "Codex CLI"}, tc.remote); got != tc.want {
			t.Errorf("got %q want %q", got, tc.want)
		}
	}
}

func TestUpdateRefreshHonoursDisabledSidecar(t *testing.T) {
	if runtime.GOOS != "darwin" && runtime.GOOS != "linux" {
		t.Skip("launchd/systemd only")
	}
	t.Setenv("HOME", t.TempDir())
	stubSidecarInstallerCalls(t)
	orig := runSidecarServiceManager
	t.Cleanup(func() { runSidecarServiceManager = orig })
	runSidecarServiceManager = func(string, ...string) error { return nil }
	for _, tc := range []struct {
		agent string
		spec  agentControlSidecarSpec
	}{
		{"Codex CLI", codexAgentControlSidecarSpec()},
		{"OpenCode", openCodeAgentControlSidecarSpec()},
	} {
		entry := installedAgentIntegration{agent: AgentConfig{Name: tc.agent}, state: localEnrollmentState{ControlEnabled: true, Level: "tools"}}
		if agentIntegrationRefreshOptions(entry, nil, nil, io.Discard).NoSidecar {
			t.Fatalf("%s: refresh skipped an enabled sidecar", tc.agent)
		}
		if err := agentControlSidecarServiceInstaller(tc.spec, io.Discard); err != nil {
			t.Fatal(err)
		}
		if err := disableAgentControlSidecarService(tc.spec); err != nil {
			t.Fatal(err)
		}
		if !agentIntegrationRefreshOptions(entry, nil, nil, io.Discard).NoSidecar {
			t.Fatalf("%s: refresh would re-enable a sidecar the user disabled", tc.agent)
		}
	}
}

func TestOpenCodeApprovalsOnlyBlockIsNotRemoteControl(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	t.Setenv("XDG_CONFIG_HOME", "")
	spec := openCodeAgentControlSidecarSpec()
	write := func(control map[string]interface{}) {
		t.Helper()
		doc := map[string]interface{}{"preloop": map[string]interface{}{"control": control}}
		if err := writeOpenCodeUserConfig(doc); err != nil {
			t.Fatal(err)
		}
	}
	full := map[string]interface{}{"bearer_token": "synthetic", "control_ws_url": "wss://preloop.example.com/ws"}
	write(map[string]interface{}{"bearer_token": "synthetic", "control_ws_url": "wss://preloop.example.com/ws", "remote_control_enabled": false, "native_tool_approvals": true})
	if spec.controlConfigured() {
		t.Fatal("approvals-only block treated as remote control")
	}
	write(map[string]interface{}{"bearer_token": "synthetic", "control_ws_url": "wss://preloop.example.com/ws", "enabled": false})
	if spec.controlConfigured() {
		t.Fatal("disabled block treated as remote control")
	}
	write(map[string]interface{}{"remote_control_enabled": true})
	if spec.controlConfigured() {
		t.Fatal("block without transport treated as remote control")
	}
	write(full)
	if !spec.controlConfigured() {
		t.Fatal("complete control block not recognised")
	}
}
