package cmd

import (
	"bufio"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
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

// sidecarDisabledByUser reports whether the user ran `sidecar disable` for
// the agent's sidecar; the update refresh must not reinstall it then.
func sidecarDisabledByUser(agent AgentConfig) bool {
	for _, spec := range sidecarSpecs() {
		if spec.Command == agentControlSidecarCommand(agent) {
			_, err := os.Stat(spec.disabledMarkerPath())
			return err == nil
		}
	}
	return false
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

// offerAgentControl asks whether to turn remote control on for an agent
// onboarded before it was on by default. Native setups and agents without
// a control channel are not asked; non-interactive updates change nothing.
func offerAgentControl(
	entry installedAgentIntegration, interactive bool, input *bufio.Reader, output io.Writer,
) bool {
	if !interactive || entry.state.ControlEnabled || !supportsAgentControlChannel(entry.agent) {
		return false
	}
	if previousOnboardingLevel(&entry.state) == "native" {
		return false
	}
	line, _ := promptForTextInput(input, output, fmt.Sprintf(
		"Enable remote control for %s (prompts from the console and mobile)? [Y/n] ",
		resolveAgentDisplayName(entry.agent)))
	line = strings.TrimSpace(line)
	return line == "" || strings.EqualFold(line, "y") || strings.EqualFold(line, "yes")
}

var agentControlOfflineReasons = map[string]string{
	"not_installed":       "plugin not installed; run preloop update",
	"plugin_outdated":     "plugin outdated; run preloop update",
	"agent_window_closed": "agent window closed",
	"never_connected":     "never connected",
	"disconnected":        "disconnected",
}

// agentControlStatusLine is the one line `preloop update` prints per agent
// with remote control: online, or offline with the server's reason.
func agentControlStatusLine(agent AgentConfig, remote *managedAgentSummary) string {
	name := resolveAgentDisplayName(agent)
	if remote == nil {
		return name + ": remote control offline (not registered with this account)"
	}
	if remote.ControlOnline {
		return name + ": remote control online"
	}
	reason := agentControlOfflineReasons[remote.ControlOfflineReason]
	switch {
	case remote.ControlOfflineReason == "sidecar_stopped":
		reason = "sidecar stopped"
		if command := agentControlSidecarCommand(agent); command != "" {
			reason += "; run preloop " + command + " sidecar status"
		}
	case reason == "" && remote.ControlOfflineReason != "":
		reason = strings.ReplaceAll(remote.ControlOfflineReason, "_", " ")
	case reason == "":
		reason = "not connected"
	}
	return name + ": remote control offline (" + reason + ")"
}

func agentControlSidecarCommand(agent AgentConfig) string {
	switch runtimeSessionSourceTypeForAgent(agent.Name) {
	case "claude_code":
		return "claude"
	case "codex":
		return "codex"
	case "opencode":
		return "opencode"
	default:
		return ""
	}
}

// printAgentControlStatus prints agentControlStatusLine for each agent with
// remote control enabled, from a fresh server listing.
func printAgentControlStatus(managed []managedAgentSummary, agents []AgentConfig, output io.Writer) {
	if len(agents) == 0 {
		return
	}
	fmt.Fprintln(output, "\nRemote control") //nolint:errcheck
	for _, agent := range agents {
		fmt.Fprintln(output, "  "+agentControlStatusLine(agent, findManagedAgentForDiscovered(managed, agent))) //nolint:errcheck
	}
}

// reportAgentControlStatus prints the remote control line for every
// refreshed agent that has control enabled now (including ones the user
// just turned on). A failed listing is reported once instead of per agent.
var reportAgentControlStatus = func(client *api.Client, entries []installedAgentIntegration, output io.Writer) {
	var agents []AgentConfig
	for _, entry := range entries {
		state, err := loadLocalEnrollmentState(entry.agent)
		if err == nil && state.ControlEnabled && supportsAgentControlChannel(entry.agent) {
			agents = append(agents, entry.agent)
		}
	}
	if len(agents) == 0 {
		return
	}
	managed, err := listManagedAgents(client)
	if err != nil {
		fmt.Fprintf(output, "\nRemote control status unavailable: %v\n", err) //nolint:errcheck
		return
	}
	printAgentControlStatus(managed, agents, output)
}
