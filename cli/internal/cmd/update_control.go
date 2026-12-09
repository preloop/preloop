package cmd

import (
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
)

// sidecarDisabledMarker records that the user ran `sidecar disable`, so
// `preloop update` does not bring the service back.
func (spec agentControlSidecarSpec) disabledMarkerPath() string {
	return filepath.Join(filepath.Dir(spec.socketPath()), spec.ServiceSlug+".disabled")
}

// controlConfigured reports whether onboarding wrote this sidecar's control
// config. OpenCode shares its user config with OpenCode itself, so there it
// is the preloop.control block, not the file.
func (spec agentControlSidecarSpec) controlConfigured() bool {
	if spec.Command == "opencode" {
		control, ok := readOpenCodePreloopControl()
		return ok && openCodeRemoteControlOn(control)
	}
	_, err := os.Stat(spec.ConfigPath())
	return err == nil
}

// openCodeRemoteControlOn reports whether a preloop.control block can run
// the sidecar: it carries the transport and does not turn remote control
// off. An --approvals-only block has remote_control_enabled false, and the
// plugin exits on startup for it, so a service would only restart-loop.
func openCodeRemoteControlOn(control map[string]interface{}) bool {
	if control["remote_control_enabled"] == false || control["enabled"] == false {
		return false
	}
	return strings.TrimSpace(lookupString(control, "bearer_token")) != "" &&
		strings.TrimSpace(lookupString(control, "control_ws_url")) != ""
}

// disableAgentControlSidecarService removes the service and remembers that
// the user turned it off.
func disableAgentControlSidecarService(spec agentControlSidecarSpec) error {
	if err := os.MkdirAll(filepath.Dir(spec.disabledMarkerPath()), 0o700); err != nil {
		return err
	}
	if err := os.WriteFile(spec.disabledMarkerPath(), nil, 0o600); err != nil {
		return err
	}
	return removeAgentControlSidecarService(spec)
}

// ensureMissingSidecarService installs the sidecar service for an agent
// onboarded with remote control whose service file is gone (an older CLI
// never installed it, or it was deleted by hand). A user who ran
// `sidecar disable` keeps it off.
func ensureMissingSidecarService(spec agentControlSidecarSpec) (string, error) {
	path := agentControlSidecarServiceFile(spec)
	if path == "" {
		return "", nil
	}
	if _, err := os.Stat(path); err == nil {
		return "", nil
	}
	if !spec.controlConfigured() {
		return "", nil
	}
	if _, err := os.Stat(spec.disabledMarkerPath()); err == nil {
		return "", nil
	}
	if err := agentControlSidecarServiceInstaller(spec, io.Discard); err != nil {
		return "", fmt.Errorf("background service not installed (%w)", err)
	}
	return "installed service", nil
}

// registerOpenCodeForControl registers the Preloop plugin in an OpenCode
// config that has a remote control block but lost (or never had) the plugin
// entry. It reports whether doc changed.
func registerOpenCodeForControl(doc map[string]interface{}) bool {
	if _, ok := openCodeControlBlock(doc); !ok {
		return false
	}
	return ensureOpenCodePluginRegistered(doc)
}
