package cmd

// `preloop agents plugin-hook <event>` is the CLI layer of the Preloop
// organization plugin. The plugin's hook scripts exec it once the state file
// says the device is enrolled; it then answers the hooks in place of the
// plugin's shell layer, with the same decisions and the same output, except
// that a pinned skill, command or subagent is hashed when it is called rather
// than trusted from the last report.
//
// Hook output reaches the model or the user, so this command prints only the
// hook's answer: a deny on PreToolUse or UserPromptExpansion, and the
// organization notice once on SessionStart. Everything else goes to the
// bootstrap log. Errors are never printed and the exit status is always 0:
// a crashed hook would otherwise let the call through or block the session.

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/version"
)

// Plugin hook events. refresh is the detached child the other events start.
const (
	pluginHookSessionStart = "session-start"
	pluginHookPreToolUse   = "pre-tool-use"
	pluginHookConfigChange = "config-change"
	pluginHookRefresh      = "refresh"
	// pluginHookProbe answers the shim's question "do you have the engine?".
	pluginHookProbe = "probe"
)

// pluginHookEngineVersion is recorded in the state file; the probe prints
// pluginHookProbeAnswer. Both change only when the shim contract changes.
const (
	pluginHookEngineVersion = "v1"
	pluginHookProbeAnswer   = "preloop-plugin-hook v1"
)

const (
	pluginHookPolicyFile    = "policy.json"
	pluginHookDecisionsFile = "decisions.json"
	pluginHookRunFile       = "plugin-hook.json"
	pluginHookLockFile      = "refresh.lock"
	pluginHookInputLimit    = 1 << 20
	pluginHookDecisionLimit = 4 << 20
	// pluginHookReportEvery is how old the last report may be before a
	// session start sends another when nothing watched changed.
	pluginHookReportEvery = 15 * time.Minute
	// pluginHookConfigEvery throttles reports started by ConfigChange.
	pluginHookConfigEvery = 60 * time.Second
	// pluginHookLayer marks decisions made by this layer in the log and in
	// debug output, as against "plugin" for the shell layer.
	pluginHookLayer = "cli"

	pluginHookClosedReason  = "Preloop could not check this extension against your organization's policy."
	pluginHookUnknownReason = "Not approved by your organization."
	pluginHookDefaultReason = "Blocked by your organization's Preloop policy."
)

// pluginHookPolicy is the policy part of the plugin report response, cached in
// ~/.preloop/org-bootstrap/policy.json.
type pluginHookPolicy struct {
	LocalSetup      *orgLocalSetupTarget `json:"local_setup,omitempty"`
	Discovery       *bool                `json:"discovery"`
	FailMode        string               `json:"fail_mode"`
	DecisionMaxAgeS int                  `json:"decision_max_age_s"`
	UnknownPolicy   string               `json:"unknown_policy"`
	Notice          struct {
		Pending bool   `json:"pending"`
		OrgName string `json:"org_name"`
		Mode    string `json:"mode"`
	} `json:"notice"`
	FetchedAt time.Time `json:"fetched_at"`
}

// pluginHookEntry is one line of the JSON decision set (#2865).
type pluginHookEntry struct {
	Kind         string   `json:"kind"`
	ID           string   `json:"id"`
	Decision     string   `json:"decision"`
	Reason       string   `json:"reason"`
	Pins         []string `json:"pins"`
	ContentScope *string  `json:"content_scope"`
}

// pluginHookDecisions is ~/.preloop/org-bootstrap/decisions.json: the JSON
// decision set as served, with its ETag and when it was last confirmed.
type pluginHookDecisions struct {
	Schema    string `json:"schema"`
	Revision  string `json:"revision"`
	Unknown   string `json:"unknown"`
	Truncated bool   `json:"truncated"`
	// UndecidedLocal is "deny" under Block: a call that resolves to a local
	// skill, command or subagent definition no entry names is denied, so a
	// definition installed since the last report is blocked on first use.
	UndecidedLocal string            `json:"undecided_local,omitempty"`
	Entries        []pluginHookEntry `json:"entries"`
	ETag           string            `json:"etag,omitempty"`
	FetchedAt      time.Time         `json:"fetched_at"`

	index map[string][]int
}

// pluginHookRun is ~/.preloop/org-bootstrap/plugin-hook.json: the throttles.
type pluginHookRun struct {
	LastReport       time.Time `json:"last_report"`
	Fingerprint      string    `json:"fingerprint,omitempty"`
	LastConfigChange time.Time `json:"last_config_change"`
}

// pluginHookEnv is what a hook reads from its process environment.
type pluginHookEnv struct {
	ExpectedEvent string // registered event passed by the shim
	Home          string
	Dir           string // ~/.preloop/org-bootstrap
	PluginData    string // CLAUDE_PLUGIN_DATA, the shell layer's cache
	PluginRoot    string // CLAUDE_PLUGIN_ROOT, holds the strict marker
	URL           string // the instance the block names
	Now           time.Time
}

// pluginHookDeps are the side effects tests replace.
type pluginHookDeps struct {
	// spawn starts the detached refresh child.
	spawn func(trigger, project string) error
	// report sends one discovery report with the runner credential.
	report func(state *orgBootstrapState, project string) error
	// fingerprint summarizes the watched extension directories.
	fingerprint func(home, project string) string
	// resolve hashes the definition a call invokes, as inventory does.
	resolve func(home, projectDir string, kinds []string, name string) (claudeDefinition, bool)
	// remove offboards the device when the server says so.
	remove func() error
	// httpClient fetches the policy and the decision set.
	httpClient *http.Client
}

var pluginHook = defaultPluginHookDeps()

func defaultPluginHookDeps() pluginHookDeps {
	return pluginHookDeps{
		spawn:       spawnPluginHookRefresh,
		report:      sendPluginHookReport,
		fingerprint: pluginHookFingerprint,
		resolve:     resolveClaudeDefinition,
		remove:      func() error { return removeOrgBootstrap(orgStateOffboarded, false, io.Discard) },
		httpClient:  &http.Client{Timeout: 20 * time.Second},
	}
}

var agentsPluginHookCmd = &cobra.Command{
	Use:    "plugin-hook <session-start|pre-tool-use|config-change>",
	Short:  "Answer a Preloop organization plugin hook (called by the plugin)",
	Hidden: true,
	Long: `Answer a hook of the Preloop organization plugin for Claude Code. The
plugin's hook scripts call this once the device is enrolled; it reads the
hook JSON on stdin.

  session-start   print the organization notice once, then refresh the
                  policy, the decision set and (when due) the inventory in
                  a detached process; returns at once
  pre-tool-use    allow or deny a Skill, SlashCommand, Agent, Task or MCP
                  call, or a typed slash command, from the cached decision
                  set; makes no network call
  config-change   start the same detached refresh, at most once a minute

Nothing but the hook's answer is printed and the exit status is always 0.
Steps are logged to ~/.preloop/logs/org-bootstrap.jsonl.`,
	Args:          cobra.ExactArgs(1),
	SilenceErrors: true,
	SilenceUsage:  true,
	RunE:          runAgentsPluginHook,
}

func init() {
	flags := agentsPluginHookCmd.Flags()
	flags.String("trigger", "", "refresh only: session_start or config_change")
	flags.String("project", "", "refresh only: the project directory of the session")
	_ = flags.MarkHidden("trigger")
	_ = flags.MarkHidden("project")
	agentsCmd.AddCommand(agentsPluginHookCmd)
}

func isPluginHookCommand(cmd *cobra.Command) bool {
	return cmd == agentsPluginHookCmd
}

func runAgentsPluginHook(cmd *cobra.Command, args []string) error {
	cmd.SilenceErrors, cmd.Root().SilenceErrors = true, true
	env, err := currentPluginHookEnv()
	if err != nil {
		return nil
	}
	out := cmd.OutOrStdout()
	switch args[0] {
	case pluginHookPreToolUse:
		input, _ := io.ReadAll(io.LimitReader(cmd.InOrStdin(), pluginHookInputLimit))
		runPluginHookPreToolUse(env, pluginHook, input, out)
	case pluginHookSessionStart:
		input, _ := io.ReadAll(io.LimitReader(cmd.InOrStdin(), pluginHookInputLimit))
		runPluginHookSessionStart(env, pluginHook, input, out)
	case pluginHookConfigChange:
		input, _ := io.ReadAll(io.LimitReader(cmd.InOrStdin(), pluginHookInputLimit))
		runPluginHookConfigChange(env, pluginHook, input)
	case pluginHookProbe:
		fmt.Fprintln(out, pluginHookProbeAnswer) //nolint:errcheck
		refreshPluginHookBinary()
	case pluginHookRefresh:
		trigger, _ := cmd.Flags().GetString("trigger")
		project, _ := cmd.Flags().GetString("project")
		runPluginHookRefresh(env, pluginHook, trigger, project)
	default:
		// An event this build does not know is not this layer's to answer.
		logPluginHook("event", "unknown", "", time.Time{})
	}
	return nil
}

func currentPluginHookEnv() (pluginHookEnv, error) {
	home, err := os.UserHomeDir()
	if err != nil {
		return pluginHookEnv{}, err
	}
	dir, err := orgBootstrapDir()
	if err != nil {
		return pluginHookEnv{}, err
	}
	return pluginHookEnv{
		ExpectedEvent: os.Getenv("PRELOOP_PLUGIN_HOOK_EVENT"),
		Home:          home,
		Dir:           dir,
		PluginData:    os.Getenv("CLAUDE_PLUGIN_DATA"),
		PluginRoot:    os.Getenv("CLAUDE_PLUGIN_ROOT"),
		URL:           strings.TrimRight(os.Getenv("CLAUDE_PLUGIN_OPTION_URL"), "/"),
		Now:           time.Now(),
	}, nil
}

// logPluginHook writes one log line marked with this layer.
func logPluginHook(step, result, reason string, started time.Time) {
	logOrgBootstrapLine(step, result, reason, pluginHookLayer, started)
}

// refreshPluginHookBinary records this binary in an enrolled state file when
// it is the one the state names, so the shim stops probing after a replace
// by `preloop update` or the runner's self-update.
func refreshPluginHookBinary() {
	state, err := readOrgBootstrapState()
	if err != nil || state.State != orgStateEnrolled || state.Binary == "" {
		return
	}
	binary, err := os.Executable()
	if err != nil {
		return
	}
	if resolved, err := filepath.EvalSymlinks(binary); err == nil {
		binary = resolved
	}
	if !sameDirectory(binary, state.Binary) {
		return
	}
	recordOrgBootstrapHookBinary(state)
	if writeOrgBootstrapState(state) == nil {
		logPluginHook("probe", "recorded", "", time.Time{})
	}
}

// --- PreToolUse and UserPromptExpansion ----------------------------------

// pluginHookCall is the part of the hook input the decision reads.
type pluginHookCall struct {
	HookEventName string         `json:"hook_event_name"`
	ToolName      string         `json:"tool_name"`
	ToolInput     map[string]any `json:"tool_input"`
	ExpansionType string         `json:"expansion_type"`
	CommandName   string         `json:"command_name"`
	Cwd           string         `json:"cwd"`
}

// pluginHookName is the invoked name as the server's call_target reads it:
// surrounding whitespace trimmed, leading slashes dropped, first word only.
func pluginHookName(value string) string {
	name := strings.TrimLeft(strings.TrimSpace(value), "/")
	if fields := strings.Fields(name); len(fields) > 0 {
		return fields[0]
	}
	return ""
}

// pluginHookTarget returns the extension kinds and id a call invokes, as
// preloop.services.extension_runtime_deny.call_target does; no kinds for a
// call that names no extension.
func pluginHookTarget(call pluginHookCall) ([]string, string) {
	switch call.HookEventName {
	case claudePromptExpansionEvent:
		if call.ExpansionType != "slash_command" {
			return nil, ""
		}
		if id := pluginHookName(call.CommandName); id != "" {
			return []string{"skill", "command"}, id
		}
	case "PreToolUse":
		switch tool := call.ToolName; {
		case tool == "Skill" || tool == "SlashCommand":
			name := stringField(call.ToolInput, "skill")
			if name == "" {
				name = stringField(call.ToolInput, "command")
			}
			if id := pluginHookName(name); id != "" {
				return []string{"skill", "command"}, id
			}
		case tool == "Agent" || tool == "Task":
			if id := strings.TrimSpace(stringField(call.ToolInput, "subagent_type")); id != "" {
				return []string{"subagent"}, id
			}
		case strings.HasPrefix(tool, "mcp__"):
			server, _, _ := strings.Cut(strings.TrimPrefix(tool, "mcp__"), "__")
			// A plugin's bundled server is governed through its plugin.
			if server != "" && !strings.HasPrefix(server, "plugin_") {
				return []string{"mcp_server"}, server
			}
		}
	}
	return nil, ""
}

// pluginHookVerdict is a decision and the reason shown with a deny.
type pluginHookVerdict struct {
	Deny   bool
	Reason string
	// Code is the fixed log reason: matched, unknown, unchecked, pin,
	// undecided.
	Code string
}

// runPluginHookPreToolUse answers one call. It reads only local files.
func runPluginHookPreToolUse(env pluginHookEnv, deps pluginHookDeps, input []byte, out io.Writer) {
	started := env.Now
	var call pluginHookCall
	parsed := json.Unmarshal(input, &call) == nil
	// A strict hook must answer in its registered event's format even when
	// stdin is malformed, missing the event, or names a different one.
	if env.ExpectedEvent != "" {
		parsed = parsed && call.HookEventName == env.ExpectedEvent
		call.HookEventName = env.ExpectedEvent
	}
	verdict := evaluatePluginHookCall(env, deps, call, parsed)
	if verdict.Code == "" {
		return
	}
	result := "allow"
	if verdict.Deny {
		result = "deny"
		writePluginHookDeny(out, call.HookEventName, verdict.Reason)
	}
	logPluginHook("pre_tool_use", result, verdict.Code, started)
	if os.Getenv("PRELOOP_HOOK_DEBUG") == "1" {
		// Claude Code shows a hook's stderr only in debug mode.
		fmt.Fprintf(os.Stderr, "preloop layer=%s decision=%s reason=%s\n", pluginHookLayer, result, verdict.Code) //nolint:errcheck
	}
}

// evaluatePluginHookCall mirrors the shell layer's pre-tool-use script step
// by step. A zero Code means the call is not this hook's concern.
func evaluatePluginHookCall(env pluginHookEnv, deps pluginHookDeps, call pluginHookCall, parsed bool) pluginHookVerdict {
	policy := loadPluginHookPolicy(env)
	if policy != nil && policy.Discovery != nil && !*policy.Discovery {
		return pluginHookVerdict{}
	}
	// An attended `preloop agents onboard` already governs this device.
	if pluginHookAttendedHooksPresent(env.Home) {
		return pluginHookVerdict{}
	}
	unchecked := func() pluginHookVerdict {
		if pluginHookFailMode(env, policy) == "closed" {
			return pluginHookVerdict{Deny: true, Reason: pluginHookClosedReason, Code: "unchecked"}
		}
		return pluginHookVerdict{Code: "unchecked"}
	}
	if !parsed || call.HookEventName == "" {
		return unchecked()
	}
	kinds, id := pluginHookTarget(call)
	if len(kinds) == 0 || id == "" {
		return pluginHookVerdict{}
	}
	decisions := loadPluginHookDecisions(env, policy)
	if decisions == nil {
		return unchecked()
	}
	var allowed []pluginHookEntry
	for _, entry := range decisions.lookup(kinds, id) {
		if entry.Decision == "deny" {
			reason := strings.TrimSpace(entry.Reason)
			if reason == "" {
				reason = pluginHookDefaultReason
			}
			return pluginHookVerdict{Deny: true, Reason: reason, Code: "matched"}
		}
		if entry.Decision == "allow" {
			allowed = append(allowed, entry)
		}
	}
	if len(allowed) > 0 {
		for _, entry := range allowed {
			if reason, ok := pluginHookPinCheck(env, deps, call, entry, policy); !ok {
				return pluginHookVerdict{Deny: true, Reason: reason, Code: "pin"}
			}
		}
		return pluginHookVerdict{Code: "matched"}
	}
	if decisions.Truncated {
		return unchecked()
	}
	// Only a complete set can say nobody decided on a name: a truncated one
	// may have cut that name's plain allow.
	if decisions.UndecidedLocal == "deny" {
		if reason, ok := pluginHookUndecidedLocal(env, deps, call, kinds, id); ok {
			return pluginHookVerdict{Deny: true, Reason: reason, Code: "undecided"}
		}
	}
	if decisions.Unknown == "deny" {
		return pluginHookVerdict{Deny: true, Reason: pluginHookUnknownReason, Code: "unknown"}
	}
	return pluginHookVerdict{Code: "unknown"}
}

// pluginHookUndecidedLabels name each kind as
// preloop.services.extension_runtime_deny.KIND_LABELS does.
var pluginHookUndecidedLabels = map[string]string{"skill": "skill", "command": "command", "subagent": "custom subagent"}

// pluginHookUndecidedLocal reports whether a call no entry names resolves to a
// skill, command or subagent definition on disk, which under Block is an
// undecided extension the device has not reported yet. Names with no local
// definition (built-ins such as general-purpose or /help) and definitions a
// plugin provides ("plugin:name", governed through the plugin) are left to the
// unknown policy. The reason matches the server's undecided wording.
func pluginHookUndecidedLocal(env pluginHookEnv, deps pluginHookDeps, call pluginHookCall, kinds []string, id string) (string, bool) {
	if strings.Contains(id, ":") || deps.resolve == nil {
		return "", false
	}
	project := claudeProjectDir(call.Cwd)
	for _, kind := range kinds {
		label, ok := pluginHookUndecidedLabels[kind]
		if !ok {
			continue
		}
		if _, found := pluginHookDefinitionHash(env, deps, project, kind, id); found {
			return "Blocked by Preloop: the " + label + " '" + id + "' has not been reviewed for this account yet, and this account blocks extensions nobody has approved.", true
		}
	}
	return "", false
}

// pluginHookPinCheck hashes the definition an allowed, pinned entry names and
// compares it with the pins. Entries without a content condition pass. MCP
// servers and plugins have no single definition to hash at call time; their
// pins were checked by the server against the last report, and both
// decision set formats carry that verdict.
func pluginHookPinCheck(env pluginHookEnv, deps pluginHookDeps, call pluginHookCall, entry pluginHookEntry, policy *pluginHookPolicy) (string, bool) {
	exact := entry.ContentScope != nil && *entry.ContentScope == "exact"
	if len(entry.Pins) == 0 && !exact {
		return "", true
	}
	switch entry.Kind {
	case "skill", "command", "subagent":
	default:
		return "", true
	}
	reason := "Content changed since approval by " + pluginHookOrgName(policy)
	project := claudeProjectDir(call.Cwd)
	def, ok := pluginHookDefinitionHash(env, deps, project, entry.Kind, entry.ID)
	if !ok || def.Status != contentHashOK || def.Hash == "" {
		return reason, false
	}
	if slices.Contains(entry.Pins, def.Hash) {
		return "", true
	}
	return reason, false
}

func pluginHookOrgName(policy *pluginHookPolicy) string {
	if policy != nil {
		if name := strings.TrimSpace(policy.Notice.OrgName); name != "" {
			return name
		}
	}
	return "your organization"
}

// writePluginHookDeny prints the deny in the event's format, byte for byte
// what the shell layer prints.
func writePluginHookDeny(out io.Writer, event, reason string) {
	var payload any
	if event == claudePromptExpansionEvent {
		payload = struct {
			Decision string `json:"decision"`
			Reason   string `json:"reason"`
		}{"block", reason}
	} else {
		type specific struct {
			HookEventName            string `json:"hookEventName"`
			PermissionDecision       string `json:"permissionDecision"`
			PermissionDecisionReason string `json:"permissionDecisionReason"`
		}
		payload = struct {
			HookSpecificOutput specific `json:"hookSpecificOutput"`
		}{specific{"PreToolUse", "deny", reason}}
	}
	var buf bytes.Buffer
	encoder := json.NewEncoder(&buf)
	encoder.SetEscapeHTML(false)
	if encoder.Encode(payload) == nil {
		_, _ = out.Write(buf.Bytes())
	}
}

// pluginHookFailMode is the cached policy's fail mode; without one, closed
// for the preloop-strict build (its marker file) and open otherwise.
func pluginHookFailMode(env pluginHookEnv, policy *pluginHookPolicy) string {
	if policy != nil && (policy.FailMode == "open" || policy.FailMode == "closed") {
		return policy.FailMode
	}
	if env.PluginRoot != "" {
		if _, err := os.Stat(filepath.Join(env.PluginRoot, "strict")); err == nil {
			return "closed"
		}
	}
	return "open"
}

// pluginHookLifecycleHookMarkers start the lifecycle hooks an attended
// onboard writes, and keeps when approval hooks are off: `session` (also
// `session-end`), `stop` and `activity`. They decide nothing about
// extensions, so they do not count as attended.
var pluginHookLifecycleHookMarkers = [][]byte{
	[]byte("agents permission-hook session"),
	[]byte("agents permission-hook stop"),
	[]byte("agents permission-hook activity"),
}

// pluginHookAttendedHooksPresent mirrors the shell layer's cli_hooks_present:
// user or managed settings already hold an `agents permission-hook` approval
// hook. The lifecycle hooks alone do not count.
func pluginHookAttendedHooksPresent(home string) bool {
	paths := []string{
		filepath.Join(claudeStatusDir(home), "settings.json"),
		"/Library/Application Support/ClaudeCode/managed-settings.json",
		"/etc/claude-code/managed-settings.json",
	}
	if programFiles := os.Getenv("ProgramFiles"); programFiles != "" {
		paths = append(paths, filepath.Join(programFiles, "ClaudeCode", "managed-settings.json"))
	}
	for _, path := range paths {
		data, err := os.ReadFile(path) //nolint:gosec
		if err != nil {
			continue
		}
		for _, marker := range pluginHookLifecycleHookMarkers {
			data = bytes.ReplaceAll(data, marker, nil)
		}
		if bytes.Contains(data, []byte(permissionHookCommandMarker)) {
			return true
		}
	}
	return false
}

// --- caches ----------------------------------------------------------------

// loadPluginHookPolicy reads this layer's policy, else the shell layer's
// flattened copy in the plugin data directory, so the first sessions after
// the hand-over keep the organization's fail mode.
func loadPluginHookPolicy(env pluginHookEnv) *pluginHookPolicy {
	var policy pluginHookPolicy
	if readPluginHookJSON(filepath.Join(env.Dir, pluginHookPolicyFile), &policy) == nil {
		return &policy
	}
	if env.PluginData == "" {
		return nil
	}
	var flat struct {
		Discovery       *bool  `json:"discovery"`
		FailMode        string `json:"fail_mode"`
		DecisionMaxAgeS int    `json:"decision_max_age_s"`
		UnknownPolicy   string `json:"unknown_policy"`
		NoticePending   bool   `json:"notice_pending"`
		OrgName         string `json:"org_name"`
		NoticeMode      string `json:"notice_mode"`
		DecisionsAt     int64  `json:"decisions_at"`
	}
	if readPluginHookJSON(filepath.Join(env.PluginData, "policy.json"), &flat) != nil {
		return nil
	}
	policy = pluginHookPolicy{Discovery: flat.Discovery, FailMode: flat.FailMode, DecisionMaxAgeS: flat.DecisionMaxAgeS, UnknownPolicy: flat.UnknownPolicy}
	policy.Notice.Pending, policy.Notice.OrgName = flat.NoticePending, flat.OrgName
	policy.Notice.Mode = flat.NoticeMode
	if flat.DecisionsAt > 0 {
		policy.FetchedAt = time.Unix(flat.DecisionsAt, 0)
	}
	return &policy
}

// loadPluginHookDecisions returns a decision set young enough to use, or nil.
// This layer's JSON set comes first; the shell layer's tab-separated set is
// the fallback until the first refresh.
func loadPluginHookDecisions(env pluginHookEnv, policy *pluginHookPolicy) *pluginHookDecisions {
	if policy == nil || policy.DecisionMaxAgeS <= 0 {
		return nil
	}
	maxAge := time.Duration(policy.DecisionMaxAgeS) * time.Second
	var decisions pluginHookDecisions
	if readPluginHookJSON(filepath.Join(env.Dir, pluginHookDecisionsFile), &decisions) == nil && decisions.Schema == "preloop.decisions.v1" {
		if env.Now.Sub(decisions.FetchedAt) > maxAge {
			return nil
		}
		decisions.buildIndex()
		return &decisions
	}
	if env.PluginData == "" || policy.FetchedAt.IsZero() || env.Now.Sub(policy.FetchedAt) > maxAge {
		return nil
	}
	return readPluginTSVDecisions(filepath.Join(env.PluginData, "decisions.tsv"))
}

// readPluginTSVDecisions parses the shell layer's tab-separated set.
func readPluginTSVDecisions(path string) *pluginHookDecisions {
	data, err := os.ReadFile(path) //nolint:gosec
	if err != nil {
		return nil
	}
	lines := strings.Split(strings.TrimRight(string(data), "\n"), "\n")
	if len(lines) == 0 || !strings.HasPrefix(lines[0], "#preloop.decisions.v1") {
		return nil
	}
	decisions := &pluginHookDecisions{Schema: "preloop.decisions.v1", Unknown: "allow"}
	for _, field := range strings.Split(lines[0], "\t")[1:] {
		key, value, _ := strings.Cut(field, "=")
		switch key {
		case "revision":
			decisions.Revision = value
		case "unknown":
			decisions.Unknown = value
		case "truncated":
			decisions.Truncated = value == "1"
		}
	}
	for _, line := range lines[1:] {
		parts := strings.SplitN(line, "\t", 4)
		if len(parts) < 3 {
			continue
		}
		entry := pluginHookEntry{Kind: parts[0], ID: parts[1], Decision: parts[2]}
		if len(parts) == 4 {
			entry.Reason = parts[3]
		}
		decisions.Entries = append(decisions.Entries, entry)
	}
	decisions.buildIndex()
	return decisions
}

func (d *pluginHookDecisions) buildIndex() {
	d.index = make(map[string][]int, len(d.Entries))
	for i, entry := range d.Entries {
		key := entry.Kind + "\x00" + entry.ID
		d.index[key] = append(d.index[key], i)
	}
}

// lookup returns the entries for id under any of kinds, in kinds order.
func (d *pluginHookDecisions) lookup(kinds []string, id string) []pluginHookEntry {
	var found []pluginHookEntry
	for _, kind := range kinds {
		for _, i := range d.index[kind+"\x00"+id] {
			found = append(found, d.Entries[i])
		}
	}
	return found
}

func readPluginHookJSON(path string, target any) error {
	data, err := os.ReadFile(path) //nolint:gosec
	if err != nil {
		return err
	}
	return json.Unmarshal(data, target)
}

func writePluginHookJSON(path string, value any) error {
	data, err := json.Marshal(value)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	return writeFileAtomic(path, append(data, '\n'), 0o600)
}

// --- SessionStart and ConfigChange -----------------------------------------

// runPluginHookSessionStart prints the notice once and starts the refresh.
// It makes no network call and waits for nothing.
func runPluginHookSessionStart(env pluginHookEnv, deps pluginHookDeps, input []byte, out io.Writer) {
	started := env.Now
	writePluginHookNotice(env, loadPluginHookPolicy(env), out)
	var call pluginHookCall
	_ = json.Unmarshal(input, &call)
	if err := deps.spawn("session_start", claudeProjectDir(call.Cwd)); err != nil {
		logPluginHook("session_start", "failed", "spawn", started)
		return
	}
	logPluginHook("session_start", "ok", "", started)
}

// writePluginHookNotice shows the organization notice once per org and mode,
// keyed in the plugin data directory exactly as the shell layer keys it, so
// a notice shown by either layer is not shown again by the other.
func writePluginHookNotice(env pluginHookEnv, policy *pluginHookPolicy, out io.Writer) {
	if policy == nil || (!policy.Notice.Pending && policy.LocalSetup == nil) || env.PluginData == "" || headlessClaudeSession() {
		return
	}
	if os.MkdirAll(env.PluginData, 0o700) != nil {
		return
	}
	marker := filepath.Join(env.PluginData, "notice-shown")
	key := policy.Notice.Mode + ":" + policy.Notice.OrgName
	if policy.LocalSetup != nil {
		key += ":local_setup:" + policy.LocalSetup.ConnectionID
	}
	if shown, err := os.ReadFile(marker); err == nil && string(shown) == key { //nolint:gosec
		return
	}
	url := env.URL
	if url == "" {
		if state, err := readOrgBootstrapState(); err == nil {
			url = state.URL
		}
	}
	message := "Your organization (" + policy.Notice.OrgName + ") uses Preloop to inventory AI agents and their extensions on this device."
	if policy.Notice.Mode == "auto" {
		message += " A small background service is being installed for your user account. Details and opt-out: " + url + "/docs/org-device"
	}
	if policy.LocalSetup != nil {
		message += " Your organization enables Preloop tool approvals and Agent Control on verified devices. Setup uses your signed-in Preloop account. If needed, run preloop login and restart Claude Code. Run preloop claude for remote control."
	}
	if os.WriteFile(marker, []byte(key), 0o600) != nil {
		return
	}
	var buf bytes.Buffer
	encoder := json.NewEncoder(&buf)
	encoder.SetEscapeHTML(false)
	if encoder.Encode(map[string]string{"systemMessage": message}) == nil {
		_, _ = out.Write(buf.Bytes())
	}
}

// headlessClaudeSession reports a run nobody reads a notice in: `claude -p`
// and the Agent SDK set CLAUDE_CODE_ENTRYPOINT to sdk-*. The shell layer
// applies the same rule, so such a run leaves the notice for the first
// interactive session instead of marking it shown.
func headlessClaudeSession() bool {
	return strings.HasPrefix(os.Getenv("CLAUDE_CODE_ENTRYPOINT"), "sdk-")
}

// runPluginHookConfigChange starts the refresh at most once a minute.
func runPluginHookConfigChange(env pluginHookEnv, deps pluginHookDeps, input []byte) {
	path := filepath.Join(env.Dir, pluginHookRunFile)
	var run pluginHookRun
	_ = readPluginHookJSON(path, &run)
	if !run.LastConfigChange.IsZero() && env.Now.Sub(run.LastConfigChange) < pluginHookConfigEvery {
		logPluginHook("config_change", "throttled", "", time.Time{})
		return
	}
	run.LastConfigChange = env.Now.UTC()
	if writePluginHookJSON(path, run) != nil {
		return
	}
	var call pluginHookCall
	_ = json.Unmarshal(input, &call)
	if err := deps.spawn("config_change", claudeProjectDir(call.Cwd)); err != nil {
		logPluginHook("config_change", "failed", "spawn", env.Now)
		return
	}
	logPluginHook("config_change", "ok", "", env.Now)
}

// spawnPluginHookRefresh starts `plugin-hook refresh` detached from the hook:
// its own session, no stdio, outliving Claude Code's wait on the hook.
func spawnPluginHookRefresh(trigger, project string) error {
	binary, err := os.Executable()
	if err != nil {
		return err
	}
	args := []string{"agents", "plugin-hook", pluginHookRefresh, "--trigger", trigger}
	if project != "" {
		args = append(args, "--project", project)
	}
	child := exec.Command(binary, args...) //nolint:gosec
	// Never run setup from a project directory with project-local npm settings.
	home, err := os.UserHomeDir()
	if err != nil {
		return err
	}
	child.Dir = home
	child.Stdin, child.Stdout, child.Stderr = nil, nil, nil
	child.SysProcAttr = pluginHookDetachAttr()
	if err := child.Start(); err != nil {
		return err
	}
	return child.Process.Release()
}

// --- the detached refresh ---------------------------------------------------

// runPluginHookRefresh refreshes the policy and the decision set and, when
// due, sends a discovery report. One refresh runs at a time.
func runPluginHookRefresh(env pluginHookEnv, deps pluginHookDeps, trigger, project string) {
	started := time.Now()
	if os.MkdirAll(env.Dir, 0o700) != nil {
		return
	}
	release, busy, err := tryOrgBootstrapLock(filepath.Join(env.Dir, pluginHookLockFile))
	if err != nil || busy {
		logPluginHook("refresh", "in_progress", "", started)
		return
	}
	defer release()
	state, err := readOrgBootstrapState()
	if err != nil || state.State != orgStateEnrolled || state.URL == "" {
		logPluginHook("refresh", orgStateSkipped, "not_enrolled", started)
		return
	}
	if trigger != "config_change" {
		trigger = "session_start"
	}

	discovery := true
	stepStart := time.Now()
	if token, err := readDeviceToken(state.DeviceTokenFile); err != nil {
		logPluginHook("policy", orgStateFailed, "device_token", stepStart)
	} else {
		policy, action, err := fetchPluginHookPolicy(env.Dir, state.URL, token, trigger)
		switch {
		case err != nil:
			logPluginHook("policy", orgStateFailed, orgBootstrapHTTPReason(err), stepStart)
		case action == "remove":
			logPluginHook("policy", "remove", "", stepStart)
			if err := deps.remove(); err != nil {
				logPluginHook("remove", orgStateFailed, "other", stepStart)
			}
			return
		default:
			logPluginHook("policy", "ok", "", stepStart)
			discovery = policy.Discovery == nil || *policy.Discovery
			if discovery && trigger == "session_start" && policy.LocalSetup != nil && !headlessClaudeSession() {
				// Run after inventory, under the same per-profile refresh lock.
				defer completeOrgLocalSetup(env, state, *policy.LocalSetup)
			}
			stepStart = time.Now()
			if !discovery {
				_ = os.Remove(filepath.Join(env.Dir, pluginHookDecisionsFile))
				logPluginHook("decisions", "cleared", "discovery_off", stepStart)
			} else if result, err := fetchPluginHookDecisions(env, deps, state.URL, token); err != nil {
				logPluginHook("decisions", orgStateFailed, orgBootstrapHTTPReason(err), stepStart)
			} else {
				logPluginHook("decisions", result, "", stepStart)
			}
		}
	}
	if !discovery {
		return
	}

	runPath := filepath.Join(env.Dir, pluginHookRunFile)
	var run pluginHookRun
	_ = readPluginHookJSON(runPath, &run)
	fingerprint := deps.fingerprint(env.Home, project)
	due := trigger == "config_change" || run.LastReport.IsZero() ||
		time.Since(run.LastReport) >= pluginHookReportEvery || fingerprint != run.Fingerprint
	if !due {
		logPluginHook("report", "not_due", "", time.Time{})
		return
	}
	stepStart = time.Now()
	if err := deps.report(state, project); err != nil {
		logPluginHook("report", orgStateFailed, orgBootstrapHTTPReason(err), stepStart)
		return
	}
	// Re-read: a ConfigChange may have stamped the file meanwhile.
	_ = readPluginHookJSON(runPath, &run)
	run.LastReport, run.Fingerprint = time.Now().UTC(), fingerprint
	_ = writePluginHookJSON(runPath, run)
	logPluginHook("report", "ok", "", stepStart)
}

// pluginHookReportResponse is the part of the plugin report response used.
type pluginHookReportResponse struct {
	Policy    pluginHookPolicy `json:"policy"`
	Bootstrap struct {
		Action string `json:"action"`
	} `json:"bootstrap"`
}

// fetchPluginHookPolicy posts the plugin report with no extensions (the CLI
// layer reports through the runner) and caches the policy it answers with.
// Every kind is marked failed so the report can never prove a removal.
func fetchPluginHookPolicy(dir, baseURL, token, trigger string) (*pluginHookPolicy, string, error) {
	body := map[string]any{
		"schema":         "preloop.plugin-report.v1",
		"plugin_version": "cli-" + version.Version,
		"trigger":        trigger,
		"kind_completeness": map[string]string{
			"skill": "failed", "command": "failed", "subagent": "failed",
			"plugin": "failed", "hook": "failed", "mcp_server": "failed",
		},
		"extensions": []any{},
	}
	if session := os.Getenv("CLAUDE_CODE_SESSION_ID"); session != "" && len(session) <= 64 {
		body["session_id"] = session
	}
	if len(version.Version) > 28 {
		body["plugin_version"] = "cli"
	}
	client := api.NewEnrollmentClient(baseURL, token)
	var response pluginHookReportResponse
	if err := client.Post(api.RESTPrefix+"/claude-org/devices/report", body, &response); err != nil {
		return nil, "", err
	}
	policy := response.Policy
	policy.FetchedAt = time.Now().UTC()
	if err := writePluginHookJSON(filepath.Join(dir, pluginHookPolicyFile), policy); err != nil {
		return nil, "", err
	}
	return &policy, response.Bootstrap.Action, nil
}

// fetchPluginHookDecisions refreshes decisions.json with the cached ETag and
// returns "updated" or "not_modified".
func fetchPluginHookDecisions(env pluginHookEnv, deps pluginHookDeps, baseURL, token string) (string, error) {
	path := filepath.Join(env.Dir, pluginHookDecisionsFile)
	var cached pluginHookDecisions
	haveCached := readPluginHookJSON(path, &cached) == nil && cached.Schema == "preloop.decisions.v1"
	req, err := http.NewRequest(http.MethodGet, baseURL+api.RESTPrefix+"/claude-org/devices/decisions", nil)
	if err != nil {
		return "", err
	}
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("Accept", "application/json")
	version.SetClientIdentityHeaders(req.Header)
	if haveCached && cached.ETag != "" {
		req.Header.Set("If-None-Match", cached.ETag)
	}
	resp, err := deps.httpClient.Do(req)
	if err != nil {
		return "", err
	}
	defer resp.Body.Close() //nolint:errcheck
	switch {
	case resp.StatusCode == http.StatusNotModified && haveCached:
		cached.FetchedAt = time.Now().UTC()
		return "not_modified", writePluginHookJSON(path, cached)
	case resp.StatusCode != http.StatusOK:
		return "", &api.APIError{StatusCode: resp.StatusCode}
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, pluginHookDecisionLimit+1))
	if err != nil {
		return "", err
	}
	if len(data) > pluginHookDecisionLimit {
		return "", errors.New("decision set too large")
	}
	var fresh pluginHookDecisions
	if err := json.Unmarshal(data, &fresh); err != nil || fresh.Schema != "preloop.decisions.v1" {
		return "", errors.New("invalid decision set")
	}
	fresh.ETag = resp.Header.Get("ETag")
	fresh.FetchedAt = time.Now().UTC()
	return "updated", writePluginHookJSON(path, fresh)
}

// pluginHookFingerprint is the runner's watch fingerprint (names, sizes and
// mtimes of the watched extension directories) for home and the project.
func pluginHookFingerprint(home, project string) string {
	var projects []string
	if project != "" && filepath.IsAbs(project) {
		projects = []string{project}
	}
	return discoveryWatchFingerprint(home, projects)
}

// sendPluginHookReport sends one discovery report for this user and the
// session's project with the bootstrap's runner credential.
func sendPluginHookReport(state *orgBootstrapState, project string) error {
	if err := useOrgBootstrapRunnerState(); err != nil {
		return err
	}
	runner, err := readRunnerState()
	if err != nil || runner.ID == "" || runner.Token == "" {
		return errors.New("no runner credential")
	}
	client := runnerDiscoveryClient{api.NewClientWithToken(state.URL, runner.Token), runner.ID}
	var policy runnerDiscoveryPolicy
	if err := client.client.Get(api.RESTPrefix+"/runners/"+runner.ID+"/discovery-policy", &policy); err != nil {
		return err
	}
	if !policy.Enabled {
		return nil
	}
	if len(policy.Salt) < 32 {
		return errors.New("discovery privacy salt unavailable")
	}
	var projects []string
	if project != "" && filepath.IsAbs(project) {
		projects = []string{project}
	}
	_, err = runRunnerDiscoveryReport(client, policy.Salt, runner.DeviceRef, projects)
	return err
}
