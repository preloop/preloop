package cmd

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"reflect"
	"runtime"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/config"
)

// permissionHookCredentialFileName is the per-agent file written under
// ~/.preloop/agents/<runtime_principal>/ during --approvals onboarding.
const permissionHookCredentialFileName = "permission_hook.json"

// permissionHookCommandMarker uniquely identifies hook entries this CLI owns,
// so install is idempotent and offboard removes only our entries.
const permissionHookCommandMarker = "agents permission-hook"

// usageHookCommandMarker identifies the Cursor usage/session hook entries
// installed by onboarding, kept distinct from the permission hook marker so
// each set is upserted and removed independently.
const usageHookCommandMarker = "usage hook"

// cursorUsageHookTimeoutSeconds bounds each usage hook process. The hook
// posts once with a 3s client timeout and is fail-open, so 5s is ample.
const cursorUsageHookTimeoutSeconds = 5

// cursorUsageHookEvents are the Cursor hook events wired to
// `preloop usage hook --from cursor`. beforeSubmitPrompt is included only
// so the first prompt line can become the session title; the command never
// posts for it and ignores the prompt otherwise.
var cursorUsageHookEvents = []string{
	"sessionStart",
	"sessionEnd",
	"subagentStart",
	"subagentStop",
	"stop",
	"preCompact",
	"beforeSubmitPrompt",
}

// approvalHookTimeoutSeconds is the legacy fallback name kept for callers that
// still reference a constant; prefer resolveApprovalHookTimeoutSeconds().
const approvalHookTimeoutSeconds = defaultApprovalHookTimeoutSeconds

// permissionSourceForAgent maps a discovered agent to its permission-check
// source, or "" if the agent is not supported by the local hook adapters.
func permissionSourceForAgent(agent AgentConfig) string {
	if isExtensionHarness(agent) {
		return runtimeSessionSourceTypeForAgent(agent.Name)
	}
	switch {
	case isClaudeCodeAgent(agent):
		return permissionSourceClaudeCode
	case isCodexCLIAgent(agent):
		return permissionSourceCodexCLI
	case strings.EqualFold(strings.TrimSpace(agent.Name), "Cursor"):
		return permissionSourceCursor
	case strings.EqualFold(strings.TrimSpace(agent.Name), "Copilot CLI"):
		return permissionSourceCopilotCLI
	case isDevinAgent(agent):
		return permissionSourceDevinCLI
	case isOpenCodeAgent(agent):
		return permissionSourceOpenCode
	default:
		return ""
	}
}

func isApprovalHookSupportedAgent(agent AgentConfig) bool {
	return permissionSourceForAgent(agent) != ""
}

func permissionHookAgentsDir() (string, error) {
	baseDir, err := config.GetConfigDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(baseDir, "agents"), nil
}

func permissionHookCredentialPath(agent AgentConfig) (string, error) {
	dir, err := permissionHookAgentsDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(dir, runtimePrincipalIDForAgent(agent), permissionHookCredentialFileName), nil
}

// approvalHookConfigPathOverrides redirects a source's hook configuration to
// a staged copy. Manual setup uses it to compute the hooks block for a file
// it cannot write; it is empty otherwise.
var approvalHookConfigPathOverrides = map[string]string{}

// approvalHookConfigPath returns the agent-specific hook configuration file for
// the given source.
func approvalHookConfigPath(source string) (string, error) {
	if override := approvalHookConfigPathOverrides[source]; override != "" {
		return override, nil
	}
	if source == permissionSourceCopilotCLI {
		return copilotPreloopHooksPath()
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	switch source {
	case permissionSourceDevinCLI:
		return devinConfigPath("config.json")
	case permissionSourceClaudeCode:
		return filepath.Join(claudeConfigHome(), "settings.json"), nil
	case permissionSourceCodexCLI:
		return filepath.Join(codexConfigHome(), "hooks.json"), nil
	case permissionSourceCursor:
		return filepath.Join(home, ".cursor", "hooks.json"), nil
	case permissionSourceOpenCode:
		// No command hook: the plugin registration and its preloop.control
		// block live in OpenCode's user config.
		return filepath.Join(home, ".config", "opencode", openCodeUserConfigFileName), nil
	default:
		return "", fmt.Errorf("unsupported approval hook source %q", source)
	}
}

// hookExecutablePath names the running binary; tests replace it.
var hookExecutablePath = os.Executable

// preloopExecutableForHooks returns an absolute path to this binary so hook
// commands keep working regardless of the agent's PATH. It falls back to
// "preloop" if the executable path cannot be resolved.
func preloopExecutableForHooks() string {
	exe, err := hookExecutablePath()
	if err != nil {
		return "preloop"
	}
	if resolved, err := filepath.EvalSymlinks(exe); err == nil {
		exe = resolved
	}
	if strings.TrimSpace(exe) == "" {
		return "preloop"
	}
	return exe
}

// codexHookExecutable quotes the executable for Codex's default hook shell.
// Windows uses COMSPEC /C (not PowerShell); POSIX uses SHELL -lc. Refuse
// expansion and control characters rather than trusting an ambiguous path.
func codexHookExecutable(goos, executable string) (string, error) {
	if executable == "" || strings.ContainsAny(executable, "\r\n\"';&|`$<>%!^") {
		return "", fmt.Errorf("Codex hook executable path contains unsupported shell characters; install Preloop at a plain path and onboard again")
	}
	if goos == "windows" {
		return "\"" + executable + "\"", nil
	}
	return "'" + executable + "'", nil
}

func executableForApprovalHookSource(source string) string {
	executable := preloopExecutableForHooks()
	if source == permissionSourceClaudeCode {
		return claudeHookExecutable()
	}
	if source == permissionSourceCodexCLI {
		// installApprovalHooks validates before writing credentials or hooks.
		quoted, _ := codexHookExecutable(runtime.GOOS, executable)
		return quoted
	}
	return executable
}

// sessionHookCommand is the SessionStart / UserPromptSubmit hook (#1045).
// It is a subcommand of permission-hook so the same ownership marker finds
// and removes it.
func sessionHookCommand(source string) string {
	return fmt.Sprintf("%s agents permission-hook session --source %s", executableForApprovalHookSource(source), source)
}

const claudeSubscriptionToolHookMarker = "agents subscription-sync"

var claudeSubscriptionToolHookEvents = []string{"PreToolUse", "PostToolUse", "PostToolUseFailure"}

// Install all subscription hooks in one write and retain any approval hook
// alongside the sync-only tool hooks.
func installClaudeSubscriptionHooks(path string) error {
	doc, err := loadJSONDocumentOrEmpty(path)
	if err != nil {
		return err
	}
	return applyClaudeSubscriptionHooks(path, doc)
}

func applyClaudeSubscriptionHooks(path string, doc map[string]interface{}) error {
	if !addClaudeSubscriptionHooks(doc) {
		return nil
	}
	return writeJSONDocument(path, doc)
}

// addClaudeSubscriptionHooks adds the subscription hooks to doc in memory
// and reports whether anything changed.
func addClaudeSubscriptionHooks(doc map[string]interface{}) bool {
	hooks := ensureObjectChild(doc, "hooks")
	changed := false
	for _, event := range sessionHookEvents {
		changed = setClaudeSubscriptionHook(hooks, event, permissionHookCommandMarker, sessionHookCommand(permissionSourceClaudeCode)) || changed
	}
	for _, event := range claudeSubscriptionToolHookEvents {
		command := claudeHookExecutable() + " " + claudeSubscriptionToolHookMarker
		if event != "PreToolUse" {
			command += " --after-tool"
		}
		changed = setClaudeSubscriptionHook(hooks, event, claudeSubscriptionToolHookMarker, command) || changed
	}
	return changed
}

func setClaudeSubscriptionHook(hooks map[string]interface{}, event, marker, command string) bool {
	list := asArrayValue(hooks[event])
	entry := map[string]interface{}{
		"matcher": "",
		"hooks": []interface{}{map[string]interface{}{
			"type": "command", "command": command, "timeout": float64(sessionHookTimeoutSeconds),
		}},
	}
	next := append(stripNestedEntriesMatching(list, marker), entry)
	if reflect.DeepEqual(list, next) {
		return false
	}
	hooks[event] = next
	return true
}

func claudeHookExecutable() string {
	return claudeHookExecutableFor(runtime.GOOS, preloopExecutableForHooks())
}

// claudeHookExecutableFor quotes the executable for Claude Code on one OS.
func claudeHookExecutableFor(goos, executable string) string {
	if goos == "windows" {
		return `"` + executable + `"`
	}
	return shellQuoteArg(executable)
}

// claudeSubscriptionHooksRepaired reports whether loading state keeps the
// subscription hooks in the agent's settings (see repairClaudeSubscriptionHooks).
func claudeSubscriptionHooksRepaired(state *localEnrollmentState) bool {
	return state != nil && len(state.ConfigWriteFiles) == 0 && strings.EqualFold(state.AgentName, claudeCodeSubscriptionAgentName) &&
		!state.OffboardArchived && state.RestoredAt == nil && claudeSubscriptionRoutingEnabled(state)
}

func repairClaudeSubscriptionHooks(state *localEnrollmentState) error {
	if !claudeSubscriptionHooksRepaired(state) {
		return nil
	}
	path, err := approvalHookConfigPath(permissionSourceClaudeCode)
	if err != nil {
		return err
	}
	if filepath.Clean(path) != filepath.Clean(state.ConfigPath) {
		// An enrollment can refer to a non-default Claude settings file.
		path = state.ConfigPath
	}
	doc, exists, err := loadJSONDocumentIfExists(path)
	if err != nil || !exists {
		return err
	}
	if !urlPointsAtPreloop(lookupString(doc, "env", "ANTHROPIC_BASE_URL"), state.ManagedServerURL) {
		return nil
	}
	return applyClaudeSubscriptionHooks(path, doc)
}

func claudeSubscriptionRoutingEnabled(state *localEnrollmentState) bool {
	return !state.ModelRoutingDisabled &&
		urlPointsAtPreloop(lookupString(state.ManagedConfig, "env", "ANTHROPIC_BASE_URL"), state.ManagedServerURL)
}

// stopHookCommand is the Stop hook that delivers a note before a headless run
// exits (#1551). It carries the same permission-hook ownership marker.
func stopHookCommand(source string) string {
	return fmt.Sprintf("%s agents permission-hook stop --source %s", executableForApprovalHookSource(source), source)
}

// sessionEndHookCommand is the SessionEnd hook that fails notes whose only
// session ended (#1551). Same ownership marker as the others.
func sessionEndHookCommand(source string) string {
	return fmt.Sprintf("%s agents permission-hook session-end --source %s", executableForApprovalHookSource(source), source)
}

// noteLifecycleHookEvents are the Claude Code events wired to the
// note-delivery hooks beyond SessionStart/UserPromptSubmit. They are owned by
// the same marker, so onboarding rewrites and offboarding removes them.
var noteLifecycleHookEvents = []string{"Stop", "SessionEnd"}

func approvalHookCommand(source string) string {
	return fmt.Sprintf("%s agents permission-hook --source %s", executableForApprovalHookSource(source), source)
}

// resolveApprovalHookTimeoutSeconds returns the account default workflow
// timeout when reachable, otherwise defaultApprovalHookTimeoutSeconds.
func resolveApprovalHookTimeoutSeconds() int {
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil || !client.IsAuthenticated() {
		return defaultApprovalHookTimeoutSeconds
	}
	var policies []ApprovalWorkflow
	if err := client.Get(approvalPoliciesPath, &policies); err != nil {
		return defaultApprovalHookTimeoutSeconds
	}
	for _, policy := range policies {
		if policy.IsDefault && policy.TimeoutSeconds > 0 {
			return policy.TimeoutSeconds
		}
	}
	for _, policy := range policies {
		if policy.TimeoutSeconds > 0 {
			return policy.TimeoutSeconds
		}
	}
	return defaultApprovalHookTimeoutSeconds
}

// discoverAgentPolicyPaths returns native policy file paths for the agent
// source so onboard can record them and the hook can re-read them later.
func discoverAgentPolicyPaths(source string, workspaceRoot string) []string {
	home, err := os.UserHomeDir()
	if err != nil {
		return nil
	}
	switch source {
	case permissionSourceCursor:
		roots := []string{}
		if workspaceRoot != "" {
			roots = append(roots, workspaceRoot)
		}
		if cwd, cwdErr := os.Getwd(); cwdErr == nil && cwd != "" {
			roots = append(roots, cwd)
		}
		return discoverCursorPermissionPolicyPaths(roots)
	case permissionSourceClaudeCode:
		paths := []string{
			filepath.Join(home, ".claude", "settings.json"),
			filepath.Join(home, ".claude", "settings.local.json"),
		}
		if workspaceRoot != "" {
			paths = append(paths,
				filepath.Join(workspaceRoot, ".claude", "settings.json"),
				filepath.Join(workspaceRoot, ".claude", "settings.local.json"),
			)
		}
		return append(paths, claudeManagedSettingsPath())
	case permissionSourceCodexCLI:
		return []string{filepath.Join(home, ".codex", "config.toml")}
	default:
		return nil
	}
}

func workspaceRootForAgent(agent AgentConfig) string {
	if cwd, err := os.Getwd(); err == nil && strings.TrimSpace(cwd) != "" {
		return cwd
	}
	if strings.TrimSpace(agent.ConfigPath) == "" {
		return ""
	}
	abs, err := filepath.Abs(agent.ConfigPath)
	if err != nil {
		return ""
	}
	return filepath.Dir(abs)
}

// Preserve an existing valid explicit cap when refreshing credentials/deadlines.
// Legacy account-workflow snapshots are indistinguishable from operator caps, so
// re-onboard does not raise the wait to 24h. Operators raise it by setting
// timeout_seconds in permission_hook.json (then re-onboard so the host deadline
// matches).
func existingApprovalHookWaitBudget(agent AgentConfig) int {
	path, err := permissionHookCredentialPath(agent)
	if err == nil {
		data, readErr := os.ReadFile(path)
		if readErr == nil {
			var existing permissionHookCredential
			if json.Unmarshal(data, &existing) == nil && existing.TimeoutSeconds > 0 && existing.TimeoutSeconds <= maxApprovalWorkflowTimeoutSeconds {
				return existing.TimeoutSeconds
			}
		}
	}
	return maxApprovalWorkflowTimeoutSeconds
}

// installApprovalHooks writes the per-agent credential file and registers the
// native pre-tool hook for the agent. It is idempotent: re-running replaces our
// existing entries rather than duplicating them.
// codexHookTrustNote tells the user to trust the hook in Codex. Codex skips
// an untrusted hook without a word in headless runs, so the remote control
// sidecar refuses prompts until the hook is trusted.
const codexHookTrustNote = "  Action needed: open codex, run /hooks and trust the Preloop hooks; until then Codex skips them and Preloop refuses remote Codex prompts."

func installApprovalHooks(agent AgentConfig, baseURL, token string, out io.Writer) error {
	if isExtensionHarness(agent) {
		return installHarnessApprovals(agent, baseURL, token)
	}
	source := permissionSourceForAgent(agent)
	if source == "" {
		return nil
	}
	if source == permissionSourceCodexCLI {
		if _, err := codexHookExecutable(runtime.GOOS, preloopExecutableForHooks()); err != nil {
			return err
		}
	}
	if strings.TrimSpace(token) == "" {
		return fmt.Errorf("cannot install approval hook without a durable credential token")
	}
	if source == permissionSourceOpenCode {
		// OpenCode has no hook command to install: the runtime plugin gates
		// tool calls from inside OpenCode, so onboarding registers the plugin
		// and writes its preloop.control settings instead.
		return installOpenCodeApprovalPlugin(agent, baseURL, token, out)
	}

	timeoutSeconds := existingApprovalHookWaitBudget(agent)
	hostTimeoutSeconds := approvalHookHostTimeoutSeconds(source, timeoutSeconds)
	workspaceRoot := workspaceRootForAgent(agent)
	policyPaths := discoverAgentPolicyPaths(source, workspaceRoot)

	if err := writePermissionHookCredential(
		agent, source, baseURL, token, timeoutSeconds, policyPaths, workspaceRoot,
	); err != nil {
		return err
	}

	command := approvalHookCommand(source)
	configPath, err := approvalHookConfigPath(source)
	if err != nil {
		return err
	}

	// The host renders this while the command is still running. Its hook
	// configuration is static, so link to the signed-in pending list.
	waitMessage := approvalHookWaitMessage(baseURL)

	switch source {
	case permissionSourceDevinCLI:
		for _, event := range []string{"PreToolUse", "PermissionRequest"} {
			if err := upsertNestedCommandHook(configPath, event, "", command, hostTimeoutSeconds); err != nil {
				return err
			}
		}
		for _, event := range sessionHookEvents {
			if err := upsertNestedCommandHook(configPath, event, "", sessionHookCommand(source), sessionHookTimeoutSeconds); err != nil {
				return err
			}
		}
	case permissionSourceClaudeCode:
		if managed := claudeManagedApprovalHookPath(); managed != "" {
			// The image or device owner installed the hook in managed
			// settings. A second user hook would gate every tool call twice,
			// and the user file may be read-only: write the credential only.
			if out != nil {
				fmt.Fprintf(out, "  Approval hook: already in managed settings (%s); user settings left unchanged.\n", managed) //nolint:errcheck
			}
			return nil
		}
		// statusMessage replaces Claude Code's "running PreToolUse hook"
		// spinner text while an approval is held.
		if err := upsertNestedCommandHookWithStatus(configPath, "PreToolUse", "*", command, hostTimeoutSeconds, waitMessage); err != nil {
			return err
		}
		// Claude Code's own prompts, which a PreToolUse allow does not answer.
		if err := syncClaudePromptHook(agent, configPath, waitMessage); err != nil {
			return err
		}
		// Typed slash commands never reach PreToolUse; UserPromptExpansion
		// checks them before their body expands. A Claude Code that does not
		// know the event ignores every hook in the file, so it is written only
		// for a version that has it and removed otherwise.
		if claudeCodeSupportsPromptExpansionHook() {
			if err := upsertNestedCommandHook(configPath, claudePromptExpansionEvent, "", command, hostTimeoutSeconds); err != nil {
				return err
			}
		} else if err := removeNestedCommandHook(configPath, claudePromptExpansionEvent, false); err != nil {
			return err
		}
		// Lineage and the spawn-time id handoff (#1045): SessionStart
		// registers the run and exports its id to child processes, and the
		// first UserPromptSubmit sends the prompt the list title is cut from.
		sessionCommand := sessionHookCommand(source)
		for _, event := range sessionHookEvents {
			if err := upsertNestedCommandHook(configPath, event, "", sessionCommand, sessionHookTimeoutSeconds); err != nil {
				return err
			}
		}
		// Note delivery for headless runs (#1551): Stop rescues a note sent
		// after the last tool call, SessionEnd fails notes the run never got.
		if err := upsertNestedCommandHook(configPath, "Stop", "", stopHookCommand(source), sessionHookTimeoutSeconds); err != nil {
			return err
		}
		if err := upsertNestedCommandHook(configPath, "SessionEnd", "", sessionEndHookCommand(source), sessionHookTimeoutSeconds); err != nil {
			return err
		}
		// Agent state (tool ends, waits for input): fail-open, 5 s.
		for _, hook := range activityHookEvents {
			if err := upsertNestedCommandHook(configPath, hook.event, hook.matcher, activityHookCommand(source), activityHookTimeoutSeconds); err != nil {
				return err
			}
		}
	case permissionSourceCodexCLI:
		for _, hook := range []struct{ event, command string }{
			{"Stop", stopHookCommand(source)},
			{"SessionEnd", sessionEndHookCommand(source)},
		} {
			if err := upsertNestedCommandHook(configPath, hook.event, "", hook.command, sessionHookTimeoutSeconds); err != nil {
				return err
			}
		}
		for _, event := range sessionHookEvents {
			if err := upsertNestedCommandHook(configPath, event, "", sessionHookCommand(source), sessionHookTimeoutSeconds); err != nil {
				return err
			}
		}
		// Independent gates: central rules before execution, then remote
		// handling of any permission prompt Codex's own policy still requires.
		if err := upsertNestedCommandHookWithStatus(configPath, "PreToolUse", "*", command+" --hook-event PreToolUse", hostTimeoutSeconds, waitMessage); err != nil {
			return err
		}
		if err := upsertNestedCommandHookWithStatus(configPath, "PermissionRequest", "*", command, hostTimeoutSeconds, waitMessage); err != nil {
			return err
		}
	case permissionSourceCursor:
		for _, hook := range []struct{ event, command string }{
			{"stop", stopHookCommand(source)},
			{"sessionEnd", sessionEndHookCommand(source)},
		} {
			if err := upsertFlatCommandHook(configPath, []string{hook.event}, hook.command, sessionHookTimeoutSeconds); err != nil {
				return err
			}
		}
		if err := upsertFlatCommandHook(configPath, []string{"sessionStart", "beforeSubmitPrompt"}, sessionHookCommand(source), sessionHookTimeoutSeconds); err != nil {
			return err
		}
		// beforeShellExecution / beforeMCPExecution cover terminal + MCP.
		// preToolUse is required for native file tools (Write / StrReplace /
		// Edit) — the path that Claude Code's PreToolUse was incorrectly
		// gating when Cursor loaded ~/.claude/settings.json as third-party.
		if err := upsertFlatCommandHook(
			configPath,
			[]string{"beforeShellExecution", "beforeMCPExecution", "preToolUse"},
			command,
			hostTimeoutSeconds,
		); err != nil {
			return err
		}
	case permissionSourceCopilotCLI:
		for _, hook := range []struct{ event, command string }{
			{"sessionStart", "session"}, {"sessionEnd", "session-end"},
		} {
			if err := upsertCopilotHookEvent(hook.event, copilotHookInvocationFor(runtime.GOOS, "agents permission-hook "+hook.command+" --source "+source), sessionHookTimeoutSeconds); err != nil {
				return err
			}
		}
		// One Preloop-owned file under ~/.copilot/hooks/; re-onboard replaces
		// only our preToolUse entry and leaves any usage lifecycle entries.
		// The invocation is per OS (PowerShell quoting on Windows).
		if err := upsertCopilotHookEvent(
			"preToolUse",
			copilotApprovalHookCommand(),
			hostTimeoutSeconds,
		); err != nil {
			return err
		}
	}

	if out != nil {
		fmt.Fprintf(out, "  Mobile approvals: installed %s hook (%s)\n", source, configPath)                                                                                                           //nolint:errcheck
		fmt.Fprintf(out, "  Approval wait budget: %ds (host hook timeout: %ds; configured budget: %ds).\n", approvalHookWaitBudgetSeconds(source, timeoutSeconds), hostTimeoutSeconds, timeoutSeconds) //nolint:errcheck
		fmt.Fprintln(out, "  Central policy: checks local allows; denies on unavailable or expired approval (no local prompt fallback).")                                                              //nolint:errcheck
		printAgentPolicySummary(out, source, policyPaths, workspaceRoot)
		if source == permissionSourceClaudeCode {
			fmt.Fprintln(out, "  Operator notes: SessionStart, Stop and SessionEnd hooks installed for headless runs.") //nolint:errcheck
			// Cursor loads ~/.claude/settings.json as third-party hooks; the
			// permission-hook auto-allows under Cursor so this install cannot
			// accidentally gate Cursor Agent. Spell that out so operators know
			// how to govern Cursor separately.
			fmt.Fprintln(out, "  Note: Cursor may load this Claude Code hook as a third-party config.")               //nolint:errcheck
			fmt.Fprintln(out, "        Preloop auto-allows those Cursor invocations so Cursor Agent is not blocked.") //nolint:errcheck
			fmt.Fprintln(out, "        To govern Cursor itself, run: preloop agents onboard Cursor --approvals")      //nolint:errcheck
		}
		if source == permissionSourceCodexCLI {
			fmt.Fprintln(out, codexHookTrustNote) //nolint:errcheck
		}
		if source == permissionSourceCursor {
			fmt.Fprintln(out, "  Note: Cursor reliably enforces only DENY from a hook; an allow may be overridden by Cursor's in-app allowlist.") //nolint:errcheck
		}
	}
	return nil
}

// enablePermissionPromptBuiltin flips the permission_prompt builtin on for
// exactly the agent being onboarded. The tool is default-disabled
// account-wide because it is only useful to headless Claude Code runs and
// would otherwise cost every MCP client of the account tools/list context
// (issue #128), so approvals onboarding creates an agent-scoped
// ToolConfiguration row instead of an account-wide one.
//
// A 400 from the create endpoint means a row for this exact scope already
// exists (idempotent re-onboarding); an explicit operator disable is
// deliberately not overridden. The returned bool reports whether the row was
// created by this call, so quiet callers can print only on a real change.
func enablePermissionPromptBuiltin(client *api.Client, managedAgentID string, out io.Writer) (bool, error) {
	if client == nil || strings.TrimSpace(managedAgentID) == "" {
		return false, nil
	}
	payload := map[string]interface{}{
		"tool_name":        "permission_prompt",
		"tool_source":      "builtin",
		"account_id":       "", // derived server-side from the authenticated session
		"is_enabled":       true,
		"managed_agent_id": managedAgentID,
	}
	var response map[string]interface{}
	err := client.Post(api.RESTPrefix+"/tool-configurations", payload, &response)
	alreadyConfigured := err != nil && api.IsStatus(err, http.StatusBadRequest)
	if err != nil && !alreadyConfigured {
		return false, fmt.Errorf("failed to enable the permission_prompt builtin: %w", err)
	}
	if out != nil {
		if alreadyConfigured {
			fmt.Fprintln(out, "  Headless approvals: permission_prompt builtin already configured for this agent") //nolint:errcheck
		} else {
			fmt.Fprintln(out, "  Headless approvals: enabled the permission_prompt builtin (scoped to this agent only)") //nolint:errcheck
		}
		fmt.Fprintln(out, "  For headless (claude -p) runs, route permission prompts through Preloop with:")      //nolint:errcheck
		fmt.Fprintln(out, "    claude -p --permission-prompt-tool mcp__preloop__permission_prompt \"your task\"") //nolint:errcheck
	}
	return !alreadyConfigured, nil
}

func printAgentPolicySummary(out io.Writer, source string, policyPaths []string, workspaceRoot string) {
	if out == nil {
		return
	}
	switch source {
	case permissionSourceCursor:
		policy, err := loadCursorPermissionPolicy(policyPaths)
		if err != nil {
			fmt.Fprintf(out, "  Mobile approvals: failed to load Cursor policy: %v\n", err) //nolint:errcheck
			return
		}
		fmt.Fprintln(out, "  Mobile approvals: loaded Cursor policy") //nolint:errcheck
		for _, line := range summarizeCursorPermissionPolicy(policy, policyPaths) {
			fmt.Fprintf(out, "    %s\n", line) //nolint:errcheck
		}
	case permissionSourceClaudeCode:
		policy, err := loadClaudePermissionPolicy(workspaceRoot)
		if err != nil {
			fmt.Fprintf(out, "  Mobile approvals: failed to load Claude policy: %v\n", err) //nolint:errcheck
			return
		}
		fmt.Fprintln(out, "  Mobile approvals: loaded Claude Code policy")      //nolint:errcheck
		fmt.Fprintf(out, "    allow: %d, deny: %d, ask: %d, defaultMode: %s\n", //nolint:errcheck
			len(policy.Allow), len(policy.Deny), len(policy.Ask),
			firstNonEmptyString(policy.DefaultMode, "(unset)"),
		)
	case permissionSourceCodexCLI:
		fmt.Fprintln(out, "  Central native rules: Codex PreToolUse; mobile host prompts: PermissionRequest (independent gates)") //nolint:errcheck
	}
}

// removeNativeApprovalGates makes re-onboarding without --approvals explicit,
// while retaining session reporting, notes and unrelated user hooks.
func removeNativeApprovalGates(agent AgentConfig) error {
	if isExtensionHarness(agent) {
		doc, err := loadAgentConfigDocument(agent)
		if err != nil {
			return err
		}
		control, ok := agentControlConfigFromDocument(agent, doc)
		if !ok {
			return nil
		}
		control["native_tool_approvals"] = "off"
		return writeAgentConfigDocument(agent, doc)
	}
	if isOpenCodeAgent(agent) {
		doc, existed, err := loadOpenCodeUserConfig()
		if err != nil || !existed {
			return err
		}
		control, ok := openCodeControlBlock(doc)
		if !ok {
			return nil
		}
		control["native_tool_approvals"] = openCodeNativeToolApprovalsOff
		return writeOpenCodeUserConfig(doc)
	}
	source := permissionSourceForAgent(agent)
	switch source {
	case permissionSourceClaudeCode, permissionSourceCodexCLI, permissionSourceCursor, permissionSourceCopilotCLI, permissionSourceDevinCLI:
	default:
		return nil
	}
	path, err := approvalHookConfigPath(source)
	if err != nil {
		return err
	}
	switch source {
	case permissionSourceCursor:
		return removeFlatCommandHook(path, []string{"beforeShellExecution", "beforeMCPExecution", "preToolUse"}, true)
	case permissionSourceCopilotCLI:
		return removeFlatCommandHook(path, []string{"preToolUse"}, true)
	default:
		for _, event := range []string{"PreToolUse", "PermissionRequest"} {
			if err := removeNestedCommandHook(path, event, source == permissionSourceCodexCLI); err != nil {
				return err
			}
		}
	}
	return nil
}

// removeApprovalHooks removes our hook entries and the per-agent credential
// file. It is safe to call even when nothing was installed.
func removeApprovalHooks(agent AgentConfig, out io.Writer) error {
	if isExtensionHarness(agent) {
		return removeHarnessPlugin(agent)
	}
	source := permissionSourceForAgent(agent)
	if source == "" {
		return nil
	}
	if source == permissionSourceOpenCode {
		return removeOpenCodeApprovalPlugin(agent, out)
	}

	configPath, err := approvalHookConfigPath(source)
	if err != nil {
		return err
	}

	switch source {
	case permissionSourceDevinCLI:
		for _, event := range append([]string{"PreToolUse", "PermissionRequest"}, sessionHookEvents...) {
			if err := removeNestedCommandHook(configPath, event, false); err != nil {
				return err
			}
		}
	case permissionSourceClaudeCode:
		if err := removeHumanItems(); err != nil {
			return err
		}
		// settings.json holds unrelated user settings, so never delete the file.
		for _, event := range []string{"PreToolUse", claudePromptHookEvent, claudePromptExpansionEvent} {
			if err := removeNestedCommandHook(configPath, event, false); err != nil {
				return err
			}
		}
		for _, event := range claudeSubscriptionToolHookEvents {
			if err := removeNestedCommandHookMarked(configPath, event, claudeSubscriptionToolHookMarker, false); err != nil {
				return err
			}
		}
		for _, event := range sessionHookEvents {
			if err := removeNestedCommandHook(configPath, event, false); err != nil {
				return err
			}
		}
		for _, event := range append(append([]string{}, noteLifecycleHookEvents...), activityHookEventNames()...) {
			if err := removeNestedCommandHook(configPath, event, false); err != nil {
				return err
			}
		}
	case permissionSourceCodexCLI:
		for _, event := range append(append([]string{}, sessionHookEvents...), noteLifecycleHookEvents...) {
			if err := removeNestedCommandHook(configPath, event, false); err != nil {
				return err
			}
		}
		if err := removeNestedCommandHook(configPath, "PreToolUse", true); err != nil {
			return err
		}
		if err := removeNestedCommandHook(configPath, "PermissionRequest", true); err != nil {
			return err
		}
	case permissionSourceCursor:
		if err := removeFlatCommandHook(
			configPath,
			[]string{"beforeShellExecution", "beforeMCPExecution", "preToolUse", "sessionStart", "beforeSubmitPrompt", "stop", "sessionEnd"},
			true,
		); err != nil {
			return err
		}
		// Offboarding removes the usage/session hooks installed alongside.
		if err := removeCursorUsageHooks(agent, out); err != nil {
			return err
		}
	case permissionSourceCopilotCLI:
		// Single Preloop-owned file: delete it entirely (approvals + usage).
		if err := removeCopilotPreloopHooks(out); err != nil {
			return err
		}
	}

	if err := removePermissionHookCredential(agent); err != nil {
		return err
	}
	if out != nil {
		fmt.Fprintf(out, "  Mobile approvals: removed %s hook\n", source) //nolint:errcheck
	}
	return nil
}

// cursorUsageHookCommand is the hooks.json command for the usage hook. The
// opt-in flag is persisted in the command itself so the choice survives
// without a credential file.
func cursorUsageHookCommand(storeTranscript bool) string {
	command := fmt.Sprintf("%s usage hook --from cursor", preloopExecutableForHooks())
	if storeTranscript {
		command += " --store-transcript"
	}
	return command
}

// installCursorUsageHooks wires `preloop usage hook` into Cursor's
// lifecycle events so conversations are stored as runtime sessions with a
// transcript-derived token estimate. Idempotent: re-running replaces our
// entries. Non-Cursor agents are a no-op.
func installCursorUsageHooks(agent AgentConfig, storeTranscript bool, out io.Writer) error {
	if permissionSourceForAgent(agent) != permissionSourceCursor {
		return nil
	}
	configPath, err := approvalHookConfigPath(permissionSourceCursor)
	if err != nil {
		return err
	}
	if err := upsertFlatCommandHookMarked(
		configPath,
		cursorUsageHookEvents,
		cursorUsageHookCommand(storeTranscript),
		cursorUsageHookTimeoutSeconds,
		usageHookCommandMarker,
	); err != nil {
		return err
	}
	if err := setPermissionHookCredentialStoreTranscript(agent, storeTranscript); err != nil {
		return err
	}
	if out != nil {
		fmt.Fprintf(out, "  Usage hooks: installed Cursor session and token-estimate hooks (%s)\n", configPath) //nolint:errcheck
		if storeTranscript {
			fmt.Fprintln(out, "  Transcript storage: on (transcript text is shipped as session activities)") //nolint:errcheck
		} else {
			fmt.Fprintln(out, "  Transcript storage: off (counts, title and a short summary only; re-run with --store-transcript to opt in)") //nolint:errcheck
		}
	}
	return nil
}

// removeCursorUsageHooks removes the usage hook entries installed by
// installCursorUsageHooks, leaving any other entries (including our
// permission hooks) untouched.
func removeCursorUsageHooks(agent AgentConfig, out io.Writer) error {
	if permissionSourceForAgent(agent) != permissionSourceCursor {
		return nil
	}
	configPath, err := approvalHookConfigPath(permissionSourceCursor)
	if err != nil {
		return err
	}
	if err := removeFlatCommandHookMarked(configPath, cursorUsageHookEvents, usageHookCommandMarker, true); err != nil {
		return err
	}
	if out != nil {
		fmt.Fprintln(out, "  Usage hooks: removed Cursor session and token-estimate hooks") //nolint:errcheck
	}
	return nil
}

// copilotPreloopHooksFileName is the single Preloop-owned Copilot CLI hook
// file. Re-onboard replaces this file's entries; offboard deletes only it.
const copilotPreloopHooksFileName = "preloop.json"

// copilotUsageHookEvents are Copilot CLI lifecycle events wired to
// `preloop usage hook --from copilot`. agentStop maps to ingest `response`.
var copilotUsageHookEvents = []string{
	"sessionStart",
	"sessionEnd",
	"subagentStart",
	"subagentStop",
	"agentStop",
}

// copilotHooksDir returns ~/.copilot/hooks, or $COPILOT_HOME/hooks when set.
func copilotHooksDir() (string, error) {
	if home := strings.TrimSpace(os.Getenv("COPILOT_HOME")); home != "" {
		return filepath.Join(home, "hooks"), nil
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(home, ".copilot", "hooks"), nil
}

func copilotPreloopHooksPath() (string, error) {
	dir, err := copilotHooksDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(dir, copilotPreloopHooksFileName), nil
}

func copilotUsageHookCommand() string {
	return copilotHookInvocationFor(runtime.GOOS, "usage hook --from copilot")
}

// copilotApprovalHookCommand is the Copilot CLI preToolUse entry. It carries
// the same "agents permission-hook" marker approvalHookCommand uses, in the
// per-OS invocation form Copilot hook entries need.
func copilotApprovalHookCommand() string {
	return copilotHookInvocationFor(
		runtime.GOOS, "agents permission-hook --source "+permissionSourceCopilotCLI,
	)
}

// copilotHookInvocationFor renders a preloop invocation for a Copilot hook
// entry on one OS. The Windows entry runs under PowerShell, where a bare
// path containing spaces (C:\Program Files\...) would not parse, so the
// executable is single-quoted and invoked with the call operator.
func copilotHookInvocationFor(goos, args string) string {
	exe := preloopExecutableForHooks()
	if goos == "windows" {
		return fmt.Sprintf("& '%s' %s", strings.ReplaceAll(exe, "'", "''"), args)
	}
	return fmt.Sprintf("%s %s", exe, args)
}

// copilotCommandHookEntry builds one Copilot hooks-reference command object
// for the OS this runner is on.
func copilotCommandHookEntry(command string, timeoutSec int) map[string]interface{} {
	return copilotCommandHookEntryFor(runtime.GOOS, command, timeoutSec)
}

// copilotCommandHookEntryFor builds one Copilot hooks-reference command
// object. POSIX hosts keep the documented bash-shaped entry. Windows hosts
// get a powershell entry, because Copilot never executes the bash key there
// and the hooks would silently not run.
func copilotCommandHookEntryFor(goos, command string, timeoutSec int) map[string]interface{} {
	entry := map[string]interface{}{"type": "command"}
	if goos == "windows" {
		entry["powershell"] = command
	} else {
		entry["bash"] = command
	}
	if timeoutSec > 0 {
		entry["timeoutSec"] = timeoutSec
	}
	return entry
}

// upsertCopilotHookEvent replaces the Preloop-owned list for one event key in
// ~/.copilot/hooks/preloop.json, creating the file when missing. Other event
// keys (and any sibling hook files) are left alone.
func upsertCopilotHookEvent(eventKey, bash string, timeoutSec int) error {
	path, err := copilotPreloopHooksPath()
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		return fmt.Errorf("failed to create Copilot hooks directory: %w", err)
	}
	doc, err := loadJSONDocumentOrEmpty(path)
	if err != nil {
		return err
	}
	doc["version"] = 1
	hooks := ensureObjectChild(doc, "hooks")
	// Lifecycle events also carry usage hooks. Replace only this command family.
	marker := "usage hook"
	if strings.Contains(bash, "permission-hook") {
		marker = "permission-hook"
	}
	entries, _ := hooks[eventKey].([]interface{})
	kept := make([]interface{}, 0, len(entries)+1)
	for _, raw := range entries {
		entry, _ := raw.(map[string]interface{})
		command, _ := entry["bash"].(string)
		if command == "" {
			command, _ = entry["powershell"].(string)
		}
		if !strings.Contains(command, marker) {
			kept = append(kept, raw)
		}
	}
	hooks[eventKey] = append(kept, copilotCommandHookEntry(bash, timeoutSec))
	return writeJSONDocument(path, doc)
}

// installCopilotUsageHooks wires `preloop usage hook --from copilot` into
// Copilot CLI lifecycle events. Idempotent. Installed even when --approvals
// is off (same split as Cursor). Non-Copilot agents are a no-op.
func installCopilotUsageHooks(agent AgentConfig, out io.Writer) error {
	if permissionSourceForAgent(agent) != permissionSourceCopilotCLI {
		return nil
	}
	command := copilotUsageHookCommand()
	for _, key := range copilotUsageHookEvents {
		if err := upsertCopilotHookEvent(key, command, cursorUsageHookTimeoutSeconds); err != nil {
			return err
		}
	}
	if out != nil {
		path, err := copilotPreloopHooksPath()
		if err != nil {
			return err
		}
		fmt.Fprintf(out, "  Usage hooks: installed Copilot CLI session hooks (%s)\n", path) //nolint:errcheck
	}
	return nil
}

// removeCopilotPreloopHooks deletes the Preloop-owned Copilot hook file only.
func removeCopilotPreloopHooks(out io.Writer) error {
	path, err := copilotPreloopHooksPath()
	if err != nil {
		return err
	}
	if err := os.Remove(path); err != nil && !os.IsNotExist(err) {
		return fmt.Errorf("failed to remove Copilot hooks file %s: %w", path, err)
	}
	// Best-effort: drop an empty hooks directory we created.
	_ = os.Remove(filepath.Dir(path))
	if out != nil {
		fmt.Fprintln(out, "  Hooks: removed Copilot CLI Preloop hooks file") //nolint:errcheck
	}
	return nil
}

// setPermissionHookCredentialStoreTranscript records the transcript opt-in
// in the per-agent credential file when one exists (approvals onboarding
// writes it). Without a credential file the hooks.json command carries the
// flag, so a missing file is not an error.
func setPermissionHookCredentialStoreTranscript(agent AgentConfig, storeTranscript bool) error {
	path, err := permissionHookCredentialPath(agent)
	if err != nil {
		return err
	}
	data, err := os.ReadFile(path)
	if err != nil {
		if os.IsNotExist(err) {
			return nil
		}
		return fmt.Errorf("failed to read permission hook credential: %w", err)
	}
	var cred permissionHookCredential
	if err := json.Unmarshal(data, &cred); err != nil {
		return fmt.Errorf("failed to parse permission hook credential: %w", err)
	}
	cred.StoreTranscript = &storeTranscript
	encoded, err := json.MarshalIndent(cred, "", "  ")
	if err != nil {
		return fmt.Errorf("failed to encode permission hook credential: %w", err)
	}
	if err := writePrivateHookFile(path, encoded); err != nil {
		return fmt.Errorf("failed to write permission hook credential: %w", err)
	}
	return nil
}

func approvalHookBaseURL(baseURL string) string {
	if trimmed := strings.TrimRight(strings.TrimSpace(baseURL), "/"); trimmed != "" {
		return trimmed
	}
	return config.DefaultAPIURL
}

func approvalHookWaitMessage(baseURL string) string {
	return "Waiting for approval in Preloop: " + approvalHookBaseURL(baseURL) + "/console/approvals"
}

func writePermissionHookCredential(
	agent AgentConfig,
	source, baseURL, token string,
	timeoutSeconds int,
	policyPaths []string,
	workspaceRoot string,
) error {
	path, err := permissionHookCredentialPath(agent)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		return fmt.Errorf("failed to create permission hook directory: %w", err)
	}
	if timeoutSeconds <= 0 {
		timeoutSeconds = defaultApprovalHookTimeoutSeconds
	}
	// Cursor's real allowlist lives in opaque IDE state, so without the
	// read-only auto-allow an absent permissions.json would turn every "ls"
	// into a blocking approval. Claude Code's policy is fully readable from
	// its settings files, so the hook mirrors it exactly: every call the
	// agent itself would prompt for is routed to Preloop as an approval
	// request — no hook-side widening. Users can flip the flag by hand.
	safeReadAutoAllow := source == permissionSourceCursor
	cred := permissionHookCredential{
		BaseURL:           approvalHookBaseURL(baseURL),
		Token:             token,
		Source:            source,
		RuntimePrincipal:  runtimePrincipalIDForAgent(agent),
		ConfigPath:        agent.ConfigPath,
		TimeoutSeconds:    timeoutSeconds,
		PolicyPaths:       policyPaths,
		WorkspaceRoot:     workspaceRoot,
		SafeReadAutoAllow: &safeReadAutoAllow,
	}
	// A credential refresh must preserve this profile's connection budget and
	// the operator's choice about Claude Code's own prompts.
	var existing permissionHookCredential
	if data, readErr := os.ReadFile(path); readErr == nil {
		if json.Unmarshal(data, &existing) != nil || existing.Source != source {
			existing = permissionHookCredential{}
		}
		if existing.TLSHandshakeTimeoutSeconds != nil && validTLSSeconds(*existing.TLSHandshakeTimeoutSeconds) {
			cred.TLSHandshakeTimeoutSeconds = existing.TLSHandshakeTimeoutSeconds
		}
	}
	cred.NoClaudePrompts = source == permissionSourceClaudeCode && claudePromptsDisabled(existing.NoClaudePrompts)
	data, err := json.MarshalIndent(cred, "", "  ")
	if err != nil {
		return fmt.Errorf("failed to encode permission hook credential: %w", err)
	}
	if err := writePrivateHookFile(path, data); err != nil {
		return fmt.Errorf("failed to write permission hook credential: %w", err)
	}
	return nil
}

func removePermissionHookCredential(agent AgentConfig) error {
	path, err := permissionHookCredentialPath(agent)
	if err != nil {
		return err
	}
	if err := os.Remove(path); err != nil && !os.IsNotExist(err) {
		return fmt.Errorf("failed to remove permission hook credential: %w", err)
	}
	// Clean up the now-empty per-agent directory (best effort).
	_ = os.Remove(filepath.Dir(path))
	return nil
}

// upsertNestedCommandHook installs a matcher/hooks-shaped command hook (used by
// Claude Code PreToolUse and Codex PermissionRequest), replacing any existing
// Preloop entry under eventKey.
func upsertNestedCommandHook(path, eventKey, matcher, command string, timeoutSeconds int) error {
	return upsertNestedCommandHookWithStatus(path, eventKey, matcher, command, timeoutSeconds, "")
}

// upsertNestedCommandHookWithStatus is upsertNestedCommandHook with an
// optional statusMessage, which Claude Code shows while the hook runs.
func upsertNestedCommandHookWithStatus(path, eventKey, matcher, command string, timeoutSeconds int, statusMessage string) error {
	doc, err := loadJSONDocumentOrEmpty(path)
	if err != nil {
		return err
	}
	hooks := ensureObjectChild(doc, "hooks")
	list := stripPreloopNestedEntries(asArrayValue(hooks[eventKey]))

	inner := map[string]interface{}{
		"type":    "command",
		"command": command,
	}
	if timeoutSeconds > 0 {
		inner["timeout"] = timeoutSeconds
	}
	if statusMessage != "" {
		inner["statusMessage"] = statusMessage
	}
	entry := map[string]interface{}{
		"matcher": matcher,
		"hooks":   []interface{}{inner},
	}
	hooks[eventKey] = append(list, entry)
	return writeJSONDocument(path, doc)
}

func removeNestedCommandHook(path, eventKey string, deleteFileIfEmpty bool) error {
	return removeNestedCommandHookMarked(path, eventKey, permissionHookCommandMarker, deleteFileIfEmpty)
}

func removeNestedCommandHookMarked(path, eventKey, marker string, deleteFileIfEmpty bool) error {
	doc, existed, err := loadJSONDocumentIfExists(path)
	if err != nil || !existed {
		return err
	}
	hooks, ok := asObjectMap(doc["hooks"])
	if !ok {
		return nil
	}
	list := stripNestedEntriesMatching(asArrayValue(hooks[eventKey]), marker)
	if len(list) == 0 {
		delete(hooks, eventKey)
	} else {
		hooks[eventKey] = list
	}
	if len(hooks) == 0 {
		delete(doc, "hooks")
	}
	return finalizeHookDocument(path, doc, deleteFileIfEmpty)
}

// upsertFlatCommandHook installs flat {"command": ...} entries (used by Cursor),
// replacing any existing Preloop permission-hook entries for each event key.
func upsertFlatCommandHook(path string, eventKeys []string, command string, timeoutSeconds int) error {
	return upsertFlatCommandHookMarked(path, eventKeys, command, timeoutSeconds, permissionHookCommandMarker)
}

// upsertFlatCommandHookMarked is upsertFlatCommandHook for an arbitrary
// ownership marker: only entries whose command contains marker are
// replaced, so the permission and usage hook sets never clobber each other.
func upsertFlatCommandHookMarked(path string, eventKeys []string, command string, timeoutSeconds int, marker string) error {
	doc, err := loadJSONDocumentOrEmpty(path)
	if err != nil {
		return err
	}
	if _, ok := doc["version"]; !ok {
		doc["version"] = 1
	}
	hooks := ensureObjectChild(doc, "hooks")
	for _, key := range eventKeys {
		list := stripFlatEntriesMatching(asArrayValue(hooks[key]), marker)
		entry := map[string]interface{}{"command": command}
		if timeoutSeconds > 0 {
			entry["timeout"] = timeoutSeconds
		}
		hooks[key] = append(list, entry)
	}
	return writeJSONDocument(path, doc)
}

func removeFlatCommandHook(path string, eventKeys []string, deleteFileIfEmpty bool) error {
	return removeFlatCommandHookMarked(path, eventKeys, permissionHookCommandMarker, deleteFileIfEmpty)
}

func removeFlatCommandHookMarked(path string, eventKeys []string, marker string, deleteFileIfEmpty bool) error {
	doc, existed, err := loadJSONDocumentIfExists(path)
	if err != nil || !existed {
		return err
	}
	hooks, ok := asObjectMap(doc["hooks"])
	if !ok {
		return nil
	}
	for _, key := range eventKeys {
		list := stripFlatEntriesMatching(asArrayValue(hooks[key]), marker)
		if len(list) == 0 {
			delete(hooks, key)
		} else {
			hooks[key] = list
		}
	}
	if len(hooks) == 0 {
		delete(doc, "hooks")
		// A lone version marker is meaningless without hooks.
		delete(doc, "version")
	}
	return finalizeHookDocument(path, doc, deleteFileIfEmpty)
}

func finalizeHookDocument(path string, doc map[string]interface{}, deleteFileIfEmpty bool) error {
	if deleteFileIfEmpty && len(doc) == 0 {
		if err := os.Remove(path); err != nil && !os.IsNotExist(err) {
			return fmt.Errorf("failed to remove empty hook config %s: %w", path, err)
		}
		return nil
	}
	return writeJSONDocument(path, doc)
}

// stripPreloopNestedEntries drops Preloop-owned commands from a matcher/hooks
// list, removing any matcher entry whose inner hooks become empty.
func stripPreloopNestedEntries(list []interface{}) []interface{} {
	return stripNestedEntriesMatching(list, permissionHookCommandMarker)
}

func stripNestedEntriesMatching(list []interface{}, marker string) []interface{} {
	out := make([]interface{}, 0, len(list))
	for _, item := range list {
		entry, ok := asObjectMap(item)
		if !ok {
			out = append(out, item)
			continue
		}
		inner := stripFlatEntriesMatching(asArrayValue(entry["hooks"]), marker)
		if len(inner) == 0 {
			// Drop the whole matcher entry only if it originally had hooks and
			// they were all ours; otherwise preserve a matcher with no hooks.
			if _, hadHooks := entry["hooks"]; hadHooks {
				continue
			}
		}
		if len(inner) == len(asArrayValue(entry["hooks"])) {
			out = append(out, entry)
			continue
		}
		copied := make(map[string]interface{}, len(entry))
		for key, value := range entry {
			copied[key] = value
		}
		copied["hooks"] = inner
		out = append(out, copied)
	}
	return out
}

func stripPreloopFlatEntries(list []interface{}) []interface{} {
	return stripFlatEntriesMatching(list, permissionHookCommandMarker)
}

func stripFlatEntriesMatching(list []interface{}, marker string) []interface{} {
	out := make([]interface{}, 0, len(list))
	for _, item := range list {
		entry, ok := asObjectMap(item)
		if !ok {
			out = append(out, item)
			continue
		}
		// Cursor uses command; Copilot uses bash or powershell.
		command := firstStringField(entry, "command", "bash", "powershell")
		if strings.Contains(command, marker) {
			continue
		}
		out = append(out, item)
	}
	return out
}

func ensureObjectChild(doc map[string]interface{}, key string) map[string]interface{} {
	if child, ok := asObjectMap(doc[key]); ok {
		return child
	}
	child := map[string]interface{}{}
	doc[key] = child
	return child
}

func asArrayValue(value interface{}) []interface{} {
	if arr, ok := value.([]interface{}); ok {
		return arr
	}
	return nil
}

func loadJSONDocumentOrEmpty(path string) (map[string]interface{}, error) {
	doc, existed, err := loadJSONDocumentIfExists(path)
	if err != nil {
		return nil, err
	}
	if !existed {
		return map[string]interface{}{}, nil
	}
	return doc, nil
}

func loadJSONDocumentIfExists(path string) (map[string]interface{}, bool, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		if os.IsNotExist(err) {
			return map[string]interface{}{}, false, nil
		}
		return nil, false, fmt.Errorf("failed to read %s: %w", path, err)
	}
	if len(strings.TrimSpace(string(data))) == 0 {
		return map[string]interface{}{}, true, nil
	}
	if filepath.Base(filepath.Dir(path)) == "devin" && filepath.Base(path) == "config.json" {
		doc, err := loadDevinDocument(path)
		return doc, true, err
	}
	var doc map[string]interface{}
	if err := json.Unmarshal(data, &doc); err != nil {
		return nil, false, fmt.Errorf("failed to parse %s: %w", path, err)
	}
	if doc == nil {
		doc = map[string]interface{}{}
	}
	return doc, true, nil
}
