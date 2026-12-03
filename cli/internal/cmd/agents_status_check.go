package cmd

// preloop agents status --check: whether what onboarding set up for an agent
// is in force right now, one line per control, and a non-zero exit when any
// expected control is not. It reads local files and makes two requests (the
// agent's MCP endpoint with its own key, and the account's overlay for this
// device), so it can run as a container healthcheck.

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/user"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/mcpclient"
	"github.com/preloop/preloop/cli/internal/version"
	"github.com/spf13/cobra"
)

// Check states. Only checkFail makes the command exit non-zero.
const (
	checkOK   = "ok"
	checkFail = "fail"
	checkOff  = "off"
	checkWarn = "warn"
)

// statusCheck is one control for one agent.
type statusCheck struct {
	Name   string `json:"name"`
	State  string `json:"state"`
	Detail string `json:"detail"`
}

// agentStatusChecks is the result for one agent.
type agentStatusChecks struct {
	Agent  string        `json:"agent"`
	Level  string        `json:"level,omitempty"`
	Checks []statusCheck `json:"checks"`
}

func (a agentStatusChecks) failed() int {
	count := 0
	for _, check := range a.Checks {
		if check.State == checkFail {
			count++
		}
	}
	return count
}

// statusCheckDeps are the two network probes, replaceable in tests.
type statusCheckDeps struct {
	// probeMCP connects to the agent's MCP endpoint and lists its tools.
	probeMCP func(endpoint, token string) (int, error)
	// overlay fetches the account's overlay for this device; nil, nil when
	// the CLI is not signed in.
	overlay func() (*deviceOverlay, error)
}

func defaultStatusCheckDeps() statusCheckDeps {
	return statusCheckDeps{
		probeMCP: func(endpoint, token string) (int, error) {
			ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
			defer cancel()
			client := mcpclient.New(endpoint, token, 15*time.Second, nil)
			if err := client.Initialize(ctx, "preloop-status-check", version.Version); err != nil {
				return 0, err
			}
			tools, err := client.ListTools(ctx)
			return len(tools), err
		},
		overlay: func() (*deviceOverlay, error) {
			client, err := api.NewClient(FlagToken, FlagURL)
			if err != nil || !client.IsAuthenticated() {
				return nil, nil
			}
			var overlay deviceOverlay
			if err := client.Get(api.RESTPrefix+enforcementOverlayPath+"/device-overlay?platform="+runtime.GOOS, &overlay); err != nil {
				return nil, err
			}
			return &overlay, nil
		},
	}
}

// runAgentsStatusCheck checks the named agent, or every agent onboarded on
// this machine when none is named.
func runAgentsStatusCheck(cmd *cobra.Command, args []string) error {
	asJSON, _ := cmd.Flags().GetBool("json")
	discovered, err := discoverAgents(io.Discard, false)
	if err != nil {
		return err
	}
	var agents []AgentConfig
	if len(args) > 0 {
		agent, err := findDiscoveredAgent(discovered, args[0])
		if err != nil {
			return err
		}
		agents = []AgentConfig{agent}
	} else {
		for _, agent := range discovered {
			if state, err := readLocalEnrollmentState(agent); err == nil && state != nil && state.RestoredAt == nil {
				agents = append(agents, agent)
			}
		}
		if len(agents) == 0 {
			return &exitCodeError{code: 1, message: "no agent is onboarded on this machine; run preloop agents onboard"}
		}
	}
	deps := defaultStatusCheckDeps()
	results := make([]agentStatusChecks, 0, len(agents))
	failed := 0
	for _, agent := range agents {
		state, _ := readLocalEnrollmentState(agent)
		result := checkAgentStatus(agent, state, deps)
		failed += result.failed()
		results = append(results, result)
	}
	out := cmd.OutOrStdout()
	if asJSON {
		enc := json.NewEncoder(out)
		enc.SetIndent("", "  ")
		if err := enc.Encode(results); err != nil {
			return err
		}
	} else {
		for _, result := range results {
			writeAgentStatusChecks(out, result)
		}
	}
	if failed > 0 {
		noun := "controls are"
		if failed == 1 {
			noun = "control is"
		}
		return &exitCodeError{code: 1, message: fmt.Sprintf("%d %s not in force", failed, noun)}
	}
	return nil
}

func writeAgentStatusChecks(out io.Writer, result agentStatusChecks) {
	level := ""
	if result.Level != "" {
		level = " (" + result.Level + ")"
	}
	fmt.Fprintf(out, "%s%s\n", result.Agent, level) //nolint:errcheck
	for _, check := range result.Checks {
		fmt.Fprintf(out, "  %-4s  %-8s %s\n", check.State, check.Name, check.Detail) //nolint:errcheck
	}
}

// checkAgentStatus runs every check for one agent. state is nil when the
// agent was never onboarded here.
func checkAgentStatus(agent AgentConfig, state *localEnrollmentState, deps statusCheckDeps) agentStatusChecks {
	result := agentStatusChecks{Agent: resolveAgentDisplayName(agent)}
	if state == nil || state.RestoredAt != nil {
		result.Checks = append(result.Checks, statusCheck{"onboard", checkFail, "not onboarded on this machine"})
		return result
	}
	result.Level = state.Level
	result.Checks = append(result.Checks, checkAgentHooks(agent, state))
	result.Checks = append(result.Checks, checkAgentMCP(agent, deps))
	if isClaudeCodeAgent(agent) {
		result.Checks = append(result.Checks, checkClaudeOverlay(deps))
	}
	result.Checks = append(result.Checks, checkAgentRouting(agent, state))
	return result
}

// checkAgentHooks: the approval hook is registered in a file the agent
// loads, nothing switches it off, and its credential is present.
func checkAgentHooks(agent AgentConfig, state *localEnrollmentState) statusCheck {
	source := permissionSourceForAgent(agent)
	if source == "" || !isApprovalHookSupportedAgent(agent) {
		return statusCheck{"hooks", checkOff, "no native approval hook for this agent"}
	}
	location := agentApprovalHookLocation(agent, source)
	if source == permissionSourceOpenCode || isExtensionHarness(agent) {
		// Plugin-based gates carry their key in their own control file, not
		// in ~/.preloop/agents/*/permission_hook.json.
		switch {
		case location != "":
			return statusCheck{"hooks", checkOK, "approval gate installed in " + location}
		case previousOnboardingLevel(state) == "native" && strings.Contains(strings.ToLower(agent.Name), "deepseek"):
			return statusCheck{"hooks", checkFail, "the DeepSeek approval plugin is not installed or not configured"}
		case previousOnboardingLevel(state) == "native" && source == permissionSourceOpenCode:
			return statusCheck{"hooks", checkFail, "the OpenCode approval plugin is not installed or not configured"}
		default:
			return statusCheck{"hooks", checkWarn, "the approval plugin is not checked for this agent"}
		}
	}
	credentialErr := error(nil)
	if _, err := resolvePermissionHookCredential(source); err != nil {
		credentialErr = err
	}
	// Only a per-agent hook credential says onboarding installed hooks:
	// for Claude Code the resolver also falls back to the MCP key.
	hookCredentials, _ := loadPermissionHookCredentials(source)
	expected := previousOnboardingLevel(state) == "native" || len(hookCredentials) > 0 || location != ""
	if !expected {
		return statusCheck{"hooks", checkOff, "approval hooks are not part of this setup (level " + state.Level + ")"}
	}
	if location == "" {
		return statusCheck{"hooks", checkFail, "the approval hook is not registered in any settings file the agent loads"}
	}
	if source == permissionSourceClaudeCode {
		if where := claudeSimpleModeSource(); where != "" {
			return statusCheck{"hooks", checkFail, "CLAUDE_CODE_SIMPLE is set in " + where + ", which turns every hook off"}
		}
		if claudeManagedHooksOnly() && !strings.HasPrefix(location, "managed ") {
			return statusCheck{"hooks", checkFail, "managed settings allow only managed hooks, so the hook in " + location + " is ignored; install the managed hook bundle"}
		}
	}
	if credentialErr != nil {
		return statusCheck{"hooks", checkFail, "registered in " + location + " but its credential is missing: " + credentialErr.Error()}
	}
	return statusCheck{"hooks", checkOK, "approval hook registered in " + location}
}

// agentApprovalHookLocation names where the agent's approval gate is
// installed, or "" when it is not. Plugin-based agents report their control
// file; command hooks count only the approval command, not session or
// activity hooks.
func agentApprovalHookLocation(agent AgentConfig, source string) string {
	switch source {
	case permissionSourceClaudeCode:
		return claudeApprovalHookLocation()
	case permissionSourceCodexCLI:
		if codexApprovalInstalled() {
			return "Codex CLI hooks"
		}
		return ""
	case permissionSourceOpenCode:
		if openCodeApprovalInstalled() {
			return "the OpenCode plugin"
		}
		return ""
	case permissionSourceCopilotCLI:
		if installed, err := copilotApprovalHookInstalled(); err == nil && installed {
			return "Copilot CLI hooks"
		}
		return ""
	}
	if strings.Contains(strings.ToLower(agent.Name), "deepseek") {
		if deepSeekApprovalInstalled() {
			return "the DeepSeek plugin"
		}
		return ""
	}
	path, err := approvalHookConfigPath(source)
	if err != nil {
		return ""
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return ""
	}
	text := string(data)
	for {
		index := strings.Index(text, "agents permission-hook --source ")
		if index < 0 {
			return ""
		}
		if approvalHookCommandSource(text[index:]) == source {
			return path
		}
		text = text[index+1:]
	}
}

// claudeSimpleModeSource names where a truthy CLAUDE_CODE_SIMPLE comes from
// (the environment, or the env block of a settings file Claude Code loads),
// or "" when hooks are not switched off that way.
func claudeSimpleModeSource() string {
	if envTruthy(os.Getenv("CLAUDE_CODE_SIMPLE")) {
		return "the environment"
	}
	paths := []string{}
	if dir, err := claudeConfigDir(); err == nil {
		paths = append(paths, filepath.Join(dir, "settings.json"), filepath.Join(dir, "settings.local.json"))
	}
	// A project's .claude settings apply to sessions started in it.
	if cwd, err := os.Getwd(); err == nil {
		paths = append(paths, filepath.Join(cwd, ".claude", "settings.json"), filepath.Join(cwd, ".claude", "settings.local.json"))
	}
	for _, path := range append(paths, claudeManagedSettingsSources()...) {
		doc, err := loadJSONDocumentOrEmpty(path)
		if err != nil {
			continue
		}
		value, _ := asObjectMap(doc["env"])
		if claudeSimpleValueTruthy(value["CLAUDE_CODE_SIMPLE"]) {
			return path
		}
	}
	return ""
}

// claudeApprovalHookLocation names where Claude Code would load the Preloop
// approval hook from: "managed <path>", a user settings path, or "".
func claudeApprovalHookLocation() string {
	if managed := claudeManagedApprovalHookPath(); managed != "" {
		return "managed " + managed
	}
	dir, err := claudeConfigDir()
	if err != nil {
		return ""
	}
	for _, path := range []string{filepath.Join(dir, "settings.json"), filepath.Join(dir, "settings.local.json")} {
		if doc, err := loadJSONDocumentOrEmpty(path); err == nil && claudeHooksHaveApproval(doc) {
			return path
		}
	}
	return ""
}

// claudeManagedHooksOnly reports whether a managed source sets
// allowManagedHooksOnly, which makes Claude Code ignore user hooks.
func claudeManagedHooksOnly() bool {
	for _, path := range claudeManagedSettingsSources() {
		doc, err := loadJSONDocumentOrEmpty(path)
		if err == nil && doc["allowManagedHooksOnly"] == true {
			return true
		}
	}
	return false
}

// checkAgentMCP connects to the managed Preloop MCP entry with the key the
// agent itself uses.
func checkAgentMCP(agent AgentConfig, deps statusCheckDeps) statusCheck {
	endpoint, token := managedMCPEndpointForAgent(agent)
	if endpoint == "" || token == "" {
		return statusCheck{"mcp", checkFail, "no Preloop MCP entry with a key in the agent's configuration"}
	}
	tools, err := deps.probeMCP(endpoint, token)
	if err != nil {
		return statusCheck{"mcp", checkFail, "cannot connect to " + endpoint + ": " + err.Error()}
	}
	return statusCheck{"mcp", checkOK, fmt.Sprintf("connected to %s, %d tools", endpoint, tools)}
}

// managedMCPEndpointForAgent returns the URL and bearer key of the agent's
// "preloop" MCP entry.
func managedMCPEndpointForAgent(agent AgentConfig) (string, string) {
	if server, ok := agent.MCPServers["preloop"]; ok && server.URL != "" {
		if token := extractBearerToken(server); token != "" {
			return server.URL, token
		}
	}
	paths := []string{}
	if isClaudeCodeAgent(agent) {
		paths = append(paths, claudeUserConfigPath(agent))
	}
	paths = append(paths, agent.ConfigPath)
	for _, path := range paths {
		doc, err := loadJSONDocumentOrEmpty(path)
		if err != nil {
			continue
		}
		server, _ := asObjectMap(lookupMCPServerContainer(doc)["preloop"])
		endpoint := firstNonEmptyString(lookupString(server, "url"), lookupString(server, "serverUrl"))
		if token := manualMCPBearer(doc); endpoint != "" && token != "" {
			return endpoint, token
		}
	}
	return "", ""
}

// checkClaudeOverlay compares the managed extension overlay on disk with
// what the account wants for this device, and checks Claude Code can use it.
func checkClaudeOverlay(deps statusCheckDeps) statusCheck {
	target := enforcementTarget(runtime.GOOS)
	current, readErr := os.ReadFile(target)
	present := readErr == nil
	if readErr != nil && !errors.Is(readErr, fs.ErrNotExist) {
		name := "this user"
		if account, err := user.Current(); err == nil {
			name = "uid " + account.Uid
		}
		return statusCheck{"overlay", checkFail, fmt.Sprintf("%s is not readable by %s, so Claude Code ignores it: %v", target, name, readErr)}
	}
	if present {
		keys, err := validateExtensionSettings(string(current))
		if err != nil {
			return statusCheck{"overlay", checkFail, target + " is not an overlay Claude Code can apply: " + err.Error()}
		}
		if slices.Contains(keys, "allowManagedHooksOnly") && claudeManagedApprovalHookPath() == "" {
			return statusCheck{"overlay", checkFail, "allows only managed hooks but no managed settings file registers the Preloop hook"}
		}
	}
	overlay, err := deps.overlay()
	switch {
	case err != nil:
		if present {
			return statusCheck{"overlay", checkWarn, "installed at " + target + "; not compared with the account: " + err.Error()}
		}
		return statusCheck{"overlay", checkWarn, "none installed; the account's overlay could not be fetched: " + err.Error()}
	case overlay == nil:
		if present {
			return statusCheck{"overlay", checkOK, "installed at " + target + " (not signed in, so not compared with the account)"}
		}
		return statusCheck{"overlay", checkOff, "none installed (not signed in, so not compared with the account)"}
	}
	switch overlay.Action {
	case "write":
		if overlay.SettingsJSON == nil || overlay.PolicyRevisionHash == nil {
			return statusCheck{"overlay", checkWarn, "the account sent an incomplete overlay"}
		}
		revision := *overlay.PolicyRevisionHash
		if len(revision) > 12 {
			revision = revision[:12]
		}
		if !present {
			return statusCheck{"overlay", checkFail, "revision " + revision + " is not delivered to " + target + ": " + overlayDeliveryHint()}
		}
		if string(current) != *overlay.SettingsJSON {
			return statusCheck{"overlay", checkFail, target + " is not the account's current revision " + revision + ": " + overlayDeliveryHint()}
		}
		return statusCheck{"overlay", checkOK, "revision " + revision + " delivered to " + target + " and effective"}
	case "remove":
		if present {
			return statusCheck{"overlay", checkWarn, "the account has no enforcement for this device, but " + target + " is installed"}
		}
		return statusCheck{"overlay", checkOff, "no extension enforcement for this device"}
	default:
		reason := "the account's overlay cannot be delivered automatically"
		if overlay.Reason != nil {
			reason = *overlay.Reason
		}
		return statusCheck{"overlay", checkFail, reason}
	}
}

func overlayDeliveryHint() string {
	return "rebuild the image with the current overlay, or deliver it as root with the agent's login: `sudo -E HOME=$HOME preloop agents enforcement sync`"
}

// checkAgentRouting reports whether model calls go through the Preloop
// gateway, and fails when onboarding routed them but the configuration no
// longer does.
func checkAgentRouting(agent AgentConfig, state *localEnrollmentState) statusCheck {
	routed := previousOnboardingLevel(state) == "spend" && !state.ModelRoutingDisabled
	if !routed {
		return statusCheck{"routing", checkOff, "model calls use the agent's own login or key"}
	}
	if !isClaudeCodeAgent(agent) {
		return statusCheck{"routing", checkWarn, "on; the route is not checked for this agent (run preloop agents validate --live)"}
	}
	base := strings.TrimSpace(os.Getenv("ANTHROPIC_BASE_URL"))
	if doc, err := loadAgentConfigDocument(agent); err == nil && base == "" {
		base = lookupString(doc, "env", "ANTHROPIC_BASE_URL")
	}
	if !strings.HasSuffix(strings.TrimRight(base, "/"), "/anthropic") {
		return statusCheck{"routing", checkFail, "onboarded with routing, but ANTHROPIC_BASE_URL does not point at the Preloop gateway"}
	}
	return statusCheck{"routing", checkOK, "on, through " + base}
}
