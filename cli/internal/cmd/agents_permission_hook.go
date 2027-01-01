package cmd

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptrace"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/config"
	"github.com/preloop/preloop/cli/internal/version"
)

// Permission sources understood by the shared hook subcommand. These map onto
// the `source` field of the frozen permission-check API contract.
const (
	permissionSourceDevinCLI   = "devin_cli"
	permissionSourceClaudeCode = "claude_code"
	permissionSourceCodexCLI   = "codex_cli"
	permissionSourceCursor     = "cursor"
	// permissionSourceCopilotCLI is GitHub Copilot CLI's user-level hooks
	// (~/.copilot/hooks/preloop.json). Native tools skip the MCP firewall;
	// preToolUse routes them through permission-check.
	permissionSourceCopilotCLI = "copilot_cli"
	// permissionSourceOpenCode is sent by the OpenCode runtime plugin's
	// tool.execute.before gate, not by this CLI's permission-hook command:
	// onboarding registers the plugin instead of writing a command hook.
	permissionSourceOpenCode = "opencode"
)

// defaultApprovalHookTimeoutSeconds is the legacy OpenCode onboarding fallback.
// Command hooks use the maximum supported workflow budget below.
const defaultApprovalHookTimeoutSeconds = 1800

// A native rule can select a workflow that differs from the account default.
// Keep the client alive for the supported maximum; the server owns expiry.
const maxApprovalWorkflowTimeoutSeconds = 86400

// The host must give the HTTP client time to receive and render its result.
const approvalHookProcessHeadroomSeconds = 30

// claudeCodeHookHostTimeoutCapSeconds is Claude Code's default hook timeout.
// A held approval hook must finish on its own deadline before the host (or a
// proxy holding the same request) gives up, so Claude Code waits are capped.
const claudeCodeHookHostTimeoutCapSeconds = 600

// approvalHookExpirePathFormat reports that a hook stopped waiting.
const approvalHookExpirePathFormat = api.RESTPrefix + "/approvals/%s/expire"

// approvalHookWaitBudgetSeconds is how long the hook waits for a decision,
// before the HTTP headroom. The hook's own deadline is this plus
// permissionCheckHTTPHeadroom, and the host timeout adds
// approvalHookProcessHeadroomSeconds on top, so the hook always ends first.
func approvalHookWaitBudgetSeconds(_ string, configured int) int {
	limit := claudeCodeHookHostTimeoutCapSeconds - approvalHookProcessHeadroomSeconds
	if configured <= 0 || configured > limit {
		return limit
	}
	return configured
}

// approvalHookHostTimeoutSeconds is the timeout written into the host's hook
// entry: the wait budget plus process headroom, which is larger than the
// HTTP headroom, so the hook's own deadline always comes first.
func approvalHookHostTimeoutSeconds(source string, configured int) int {
	return approvalHookWaitBudgetSeconds(source, configured) + approvalHookProcessHeadroomSeconds
}

// permissionCheckHTTPHeadroom lets a pending response reach the client.
const permissionCheckHTTPHeadroom = 15 * time.Second

// permissionCheckPath is the validated backend endpoint that resolves a native
// tool-permission prompt into an allow/deny decision (blocking for human
// approval when required).
const permissionCheckPath = api.RESTPrefix + "/agents/permission-check"

// permissionCheckRequest is the request body for permissionCheckPath. Only
// tool_name is required by the backend; everything else is optional context.
type permissionCheckRequest struct {
	ToolOrigin    string                 `json:"tool_origin,omitempty"`
	HookEventName string                 `json:"hook_event_name,omitempty"`
	Source        string                 `json:"source"`
	ToolName      string                 `json:"tool_name"`
	ToolInput     map[string]interface{} `json:"tool_input,omitempty"`
	MCPToolUseID  string                 `json:"mcp_tool_use_id,omitempty"`
	SessionID     string                 `json:"session_id,omitempty"`
	Model         string                 `json:"model,omitempty"`
	Cwd           string                 `json:"cwd,omitempty"`
	Repository    *repositoryIdentity    `json:"repository,omitempty"`
	// GitBranch is the branch checked out in Cwd, sent only with a git push so
	// a push that names no branch can be linked to its pull request. It is not
	// part of Repository, which older servers accept with fixed keys only.
	GitBranch       string `json:"git_branch,omitempty"`
	AgentReasoning  string `json:"agent_reasoning,omitempty"`
	ClientDecision  string `json:"client_decision,omitempty"`
	EvaluationPhase string `json:"evaluation_phase,omitempty"`
	// FlowExecutionID names the persistent flow execution this session runs
	// for (PRELOOP_FLOW_EXECUTION_ID, set by the Agent Control sidecar). The
	// backend applies that flow's approval policy to this session only.
	FlowExecutionID string `json:"flow_execution_id,omitempty"`
	// ApprovalRequestID is the id the hook proposes for an approval this call
	// creates, so it can report when the hook stops waiting.
	ApprovalRequestID string `json:"approval_request_id,omitempty"`
	HookWaitSeconds   int    `json:"hook_wait_seconds,omitempty"`
	// AcceptsPromptAnswers says this CLI reads prompt_answered_by, so a setting
	// may answer Claude Code's own prompt without a person.
	AcceptsPromptAnswers bool `json:"accepts_prompt_answers,omitempty"`
	// AcceptsLocalPrompt says a person sits at the agent and this CLI can put
	// an unanswered call to the agent's own prompt (acceptsLocalPrompt).
	AcceptsLocalPrompt bool `json:"accepts_local_prompt,omitempty"`
	// AcceptsUpdatedInput says this answer can replace the input of this call,
	// so a person may correct it before approving (acceptsUpdatedInput).
	AcceptsUpdatedInput bool `json:"accepts_updated_input,omitempty"`
	// ExtensionContentHash is the inventory hash of the skill, command or
	// subagent a Claude Code call invokes, resolved on this device. With
	// runtime denial on, Preloop denies an approved definition whose hash was
	// never pinned. ExtensionContentStatus says why a found definition has no
	// hash (too_large or unreadable).
	ExtensionContentHash   string `json:"extension_content_hash,omitempty"`
	ExtensionContentStatus string `json:"extension_content_status,omitempty"`
	// ExtensionContentKind is the kind of the definition that was hashed: a
	// skill and a command can share a name.
	ExtensionContentKind string `json:"extension_content_kind,omitempty"`
}

// permissionCheckResponse is the (blocking) response from permissionCheckPath.
type permissionCheckResponse struct {
	NativeHookReleased bool    `json:"native_hook_released,omitempty"`
	Decision           string  `json:"decision"`
	Reason             string  `json:"reason"`
	RequestID          string  `json:"request_id"`
	OperatorNote       *string `json:"operator_note,omitempty"`
	// TimedOut distinguishes unanswered approval expiry from explicit denial.
	// Both remain deny unless AskLocally is set too.
	TimedOut bool `json:"timed_out,omitempty"`
	// AskLocally, only with TimedOut, hands the call to the agent's own prompt:
	// the account never chose what an unanswered approval means.
	AskLocally bool `json:"ask_locally,omitempty"`
	// DecidedBy names who decided a held approval (username, "AI review" or
	// "policy"); empty when no approval was involved.
	DecidedBy       string           `json:"decided_by,omitempty"`
	ApprovalOutcome *approvalOutcome `json:"approval_outcome,omitempty"`
	// Parked marks an unattended flow run paused on approval RequestID. It is
	// always a deny: the command must not run until the run resumes.
	Parked bool `json:"parked,omitempty"`
	// ReviewURL is the console page of the extension behind an extension
	// denial, which creates no approval request.
	ReviewURL string `json:"review_url,omitempty"`
	// ReasonCode marks an answer that is a setup problem rather than a rule or
	// a person's decision, for example approval_unavailable.
	ReasonCode string `json:"reason_code,omitempty"`
	// PromptAnsweredBy says what the account's setting let answer Claude Code's
	// own prompt instead of a person; empty for every other decision.
	PromptAnsweredBy string `json:"prompt_answered_by,omitempty"`
	// UpdatedInput is the complete input to run instead of the reported one,
	// kept as text so that no number is rounded.
	UpdatedInput        json.RawMessage `json:"updated_input,omitempty"`
	ArgumentChangesNote string          `json:"argument_changes_note,omitempty"`
}

// approvalOutcome is the Preloop decision, separate from the native tool result.
type approvalOutcome struct {
	AutoApprovedReason string `json:"auto_approved_reason,omitempty"`
	Required           bool   `json:"required"`
	RequestID          string `json:"request_id"`
	Status             string `json:"status"`
	DecidedBy          string `json:"decided_by,omitempty"`
	ResolvedAt         string `json:"resolved_at,omitempty"`
	WaitedSeconds      *int   `json:"waited_seconds,omitempty"`
	Comment            string `json:"comment,omitempty"`
	Reason             string `json:"reason,omitempty"`
	// ChangedArguments is set when a person corrected the call: these values
	// were approved, and the call the agent sent was not.
	ChangedArguments   []changedArgument `json:"changed_arguments,omitempty"`
	ArgumentsChangedBy string            `json:"arguments_changed_by,omitempty"`
}

// changedArgument is one corrected argument of an approved call.
type changedArgument struct {
	Name    string          `json:"name"`
	Value   json.RawMessage `json:"value,omitempty"`
	Removed bool            `json:"removed,omitempty"`
}

// hookDecision is the normalized outcome the adapter maps into each agent's
// native hook response format.
//
// Central enforcement returns allow or deny. "ask" is used only for an approval
// nobody answered on an account that never chose what that means.
type hookDecision struct {
	UpdatedInput map[string]interface{}
	// InputChanged says a person corrected the call. UpdatedInput is then what
	// was approved, and the answer must never allow without it.
	InputChanged bool
	Behavior     string // "allow", "deny", or "ask"
	Reason       string
	// OperatorNote is the rendered operator-note block this response carries
	// back to the model, empty on the (overwhelmingly common) turn with no
	// pending note. See agents_permission_hook_notes.go for the per-harness
	// field it lands in.
	OperatorNote string
	// OutcomeNote is the outcome of a held approval, for the one agent that
	// asked. Unlike an operator note it never goes to the rest of the session.
	OutcomeNote     string
	ApprovalOutcome *approvalOutcome
	// SystemMessage is shown to the terminal user (not the model): who
	// decided a Preloop approval the call waited on.
	SystemMessage string
	Pending       bool
	Parked        bool
	// ReviewURL points a denial at the extension's console page instead of
	// Approvals; set only for extension denials.
	ReviewURL string
	// CredentialRetired is a denial because the hook's own key or agent is
	// gone, so there is no request to review in Approvals.
	CredentialRetired bool
}

// permissionHookCredential is the small per-agent file written at onboarding
// time so the hook can authenticate without re-deriving the durable token.
type permissionHookCredential struct {
	BaseURL                    string   `json:"base_url"`
	Token                      string   `json:"token"`
	Source                     string   `json:"source"`
	RuntimePrincipal           string   `json:"runtime_principal,omitempty"`
	ConfigPath                 string   `json:"config_path,omitempty"`
	TimeoutSeconds             int      `json:"timeout_seconds,omitempty"`
	TLSHandshakeTimeoutSeconds *int     `json:"tls_handshake_timeout_seconds,omitempty"`
	PolicyPaths                []string `json:"policy_paths,omitempty"`
	WorkspaceRoot              string   `json:"workspace_root,omitempty"`
	// SafeReadAutoAllow gates the built-in read-only shell command allowlist
	// (isSafeReadShellCommand) that auto-allows would-ask calls like "ls" or
	// "git status". Written by onboarding; a missing field means enabled so
	// pre-existing credential files keep the fatigue fix.
	SafeReadAutoAllow *bool `json:"safe_read_auto_allow,omitempty"`
	// StoreTranscript opts the Cursor usage hook into shipping transcript
	// text (as runtime session activities) in addition to the token counts,
	// titles and short summaries it ships by default. Written by
	// `preloop agents onboard Cursor --store-transcript`; the hook command's
	// own --store-transcript flag has the same effect.
	StoreTranscript *bool `json:"store_transcript,omitempty"`
	// NoClaudePrompts keeps Claude Code's own permission prompts in the
	// terminal only (--no-claude-prompts). PreToolUse approvals are unaffected.
	NoClaudePrompts bool `json:"no_claude_prompts,omitempty"`
}

// safeReadAutoAllowEnabled reports whether the built-in read-only command
// allowlist should auto-allow would-ask shell calls.
//
// The default (credential absent or field unset) is per adapter, decided at
// the call site: ON for Cursor, whose real allowlist lives in opaque IDE
// state — without the fallback an absent permissions.json would turn every
// "ls" into a blocking approval. OFF for Claude Code: its permission policy
// is fully readable from settings files, so the hook mirrors it exactly — a
// read-only command the agent would have prompted for must reach Preloop as
// an approval request, not be silently widened into an allow.
func (cred permissionHookCredential) safeReadAutoAllowEnabled(defaultOn bool) bool {
	if cred.SafeReadAutoAllow != nil {
		return *cred.SafeReadAutoAllow
	}
	return defaultOn
}

var agentsPermissionHookCmd = &cobra.Command{
	Use:    "permission-hook",
	Short:  "Bridge a native agent tool-permission prompt to Preloop approvals",
	Hidden: true,
	Long: `Reads a native agent permission hook event on STDIN, asks Preloop whether the
tool call should be allowed (blocking for human approval on mobile/watch when
required), and writes the agent-specific decision JSON to STDOUT.

This command is installed automatically by 'preloop agents onboard --approvals'
and is not intended to be run by hand.`,
	RunE: runAgentsPermissionHook,
}

func init() {
	agentsCmd.AddCommand(agentsPermissionHookCmd)
	agentsPermissionHookCmd.Flags().String(
		"source",
		"",
		"agent source: claude_code, codex_cli, cursor, copilot_cli, or devin_cli",
	)
	agentsPermissionHookCmd.Flags().String("tls-handshake-timeout", "", "per-attempt TLS duration (e.g. 15s), overriding the credential setting")
	agentsPermissionHookCmd.Flags().String("credential-file", "", "use only this absolute path to a private permission_hook.json for this source")
	agentsPermissionHookCmd.Flags().Bool("require-flow-credential", false, "require execution-scoped flow credentials and fail closed")
	agentsPermissionHookCmd.Flags().String("hook-event", "", "event this handler is installed for: PreToolUse or PermissionRequest for Codex (default PermissionRequest), PermissionRequest for Claude Code's own prompts")
	agentsPermissionHookCmd.Flags().Bool(
		"fail-open",
		false,
		"allow eligible transport failures or HTTP 5xx only, never timeouts, authentication failures, invalid responses, denials or pinned profiles",
	)
}

func runAgentsPermissionHook(cmd *cobra.Command, args []string) error {
	requireFlow, _ := cmd.Flags().GetBool("require-flow-credential")
	if requireFlow {
		if err := os.Setenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED", "1"); err != nil {
			return err
		}
	}
	source := normalizePermissionSource(mustFlagString(cmd, "source"))
	failOpen, _ := cmd.Flags().GetBool("fail-open")
	if source == "" {
		return fmt.Errorf("--source must be one of claude_code, codex_cli, cursor, copilot_cli, devin_cli")
	}

	hookEvent := mustFlagString(cmd, "hook-event")
	validHookEvent := hookEvent == "" ||
		source == permissionSourceCodexCLI && (hookEvent == "PreToolUse" || hookEvent == "PermissionRequest") ||
		source == permissionSourceClaudeCode && hookEvent == claudePromptHookEvent
	if !validHookEvent {
		return fmt.Errorf("--hook-event is only supported for Codex PreToolUse or PermissionRequest, and Claude Code PermissionRequest")
	}
	// Codex and Claude Code refresh their subscription logins on their own.
	// Reconcile the local bundle with Preloop's copy before deciding. A sync
	// error is logged once and does not change this decision or the stamp.
	var route permissionRoute
	var routeErr error
	var subscriptionNotice string
	if cmd.Flags().Changed("credential-file") {
		route, routeErr = pinnedPermissionRoute(mustFlagString(cmd, "credential-file"), source)
		failOpen = false
	} else if source != permissionSourceClaudeCode || hookEvent != claudePromptHookEvent {
		// PreToolUse ran the sync for this call a moment ago.
		subscriptionNotice = maybeSyncSubscriptionOAuthFromHook(source, false)
	}
	if routeErr == nil && cmd.Flags().Changed("tls-handshake-timeout") {
		value, err := time.ParseDuration(mustFlagString(cmd, "tls-handshake-timeout"))
		if err != nil || value <= 0 {
			routeErr = errors.New("--tls-handshake-timeout requires a positive duration such as 15s")
		} else {
			route.tlsTimeout = value
		}
	}
	decide := func(raw []byte) hookDecision {
		if isClaudePromptHook(source, hookEvent, raw) {
			if routeErr != nil {
				return noClaudePromptDecision("")
			}
			return route.resolveClaudePrompt(raw)
		}
		if routeErr != nil {
			return failureDecision(source, false, routeErr.Error())
		}
		return route.resolvePermissionDecision(source, raw, failOpen)
	}
	// The event is needed to route an operator note: Cursor serves all three
	// of its hooks from one command, so only the payload names the event.
	var eventRaw []byte
	writeDecision := func(decision hookDecision) error {
		if subscriptionNotice != "" {
			decision.SystemMessage = strings.TrimSpace(decision.SystemMessage + " " + subscriptionNotice)
		}
		if !decision.InputChanged && (decision.Behavior == "allow" || decision.Behavior == hookBehaviorPass) {
			decision.UpdatedInput = callerLineageInput(eventRaw)
		}
		event := hookEventNameForOperatorNotes(source, hookEvent, eventRaw)
		claudePrompt := isClaudePromptHook(source, hookEvent, eventRaw)
		if decision.ApprovalOutcome != nil {
			data, err := json.Marshal(decision.ApprovalOutcome)
			if err != nil {
				return err
			}
			block := approvalOutcomeHeading + ":\n" + string(data)
			switch {
			case (source == permissionSourceCodexCLI || claudePrompt) && event == "PermissionRequest" && decision.Behavior == "deny":
				// The host reads PermissionRequest's message only on a denial.
				decision.Reason += "\n\n" + block
			case source == permissionSourceClaudeCode, source == permissionSourceCodexCLI, source == permissionSourceCursor:
				// Non-carrying events use the session spool. The next carrying
				// PreToolUse of the same agent hands the decision to the model.
				decision.OutcomeNote = block
			}
		}
		if routeErr == nil {
			decision = route.applyOperatorNoteDelivery(decision, source, event, eventRaw)
		}
		var writeErr error
		if claudePrompt {
			writeErr = writeClaudePromptDecision(cmd.OutOrStdout(), decision)
		} else if source == permissionSourceCodexCLI && hookEvent == "PreToolUse" {
			writeErr = writeCodexPreToolUseDecision(cmd.OutOrStdout(), decision)
		} else {
			writeErr = writeHookDecision(cmd.OutOrStdout(), source, decision)
		}
		if writeErr == nil && decision.OperatorNote != "" {
			route.sendNoteReceipt(source, hookEventSessionID(eventRaw), decision.OperatorNote, "")
		}
		return writeErr
	}
	raw, err := io.ReadAll(cmd.InOrStdin())
	if err != nil {
		if hookEvent == claudePromptHookEvent && source == permissionSourceClaudeCode {
			return writeDecision(noClaudePromptDecision(""))
		}
		return writeDecision(failureDecision(source, false, "failed to read hook event from stdin"))
	}
	eventRaw = raw
	if source == permissionSourceClaudeCode {
		if name, isExpansion := claudePromptExpansionCommand(raw); isExpansion {
			// Typed slash commands answer in UserPromptExpansion's own format and
			// carry no notes. Any other expansion is left to Claude Code.
			if name == "" {
				return nil
			}
			return writePromptExpansionDecision(cmd.OutOrStdout(), decide(raw))
		}
	}
	if source == permissionSourceCodexCLI {
		var event map[string]interface{}
		if err := json.Unmarshal(raw, &event); err != nil {
			return writeDecision(failureDecision(source, false, "invalid hook event JSON"))
		}
		if event == nil {
			return writeDecision(failureDecision(source, false, "hook event must be an object"))
		}
		actual := firstStringField(event, "hook_event_name")
		expected := firstNonEmptyString(hookEvent, "PermissionRequest")
		if actual != "" && actual != expected {
			return writeDecision(failureDecision(source, false, "hook event does not match installed handler"))
		}
		// The installed handler fixes the phase even if an event omits its name.
		// Everything else keeps its exact text: decoding would round long numbers.
		var fields map[string]json.RawMessage
		if err := json.Unmarshal(raw, &fields); err != nil {
			return writeDecision(failureDecision(source, false, "invalid hook event JSON"))
		}
		fields["hook_event_name"] = json.RawMessage(strconv.Quote(expected))
		raw, err = json.Marshal(fields)
		if err != nil {
			return writeDecision(failureDecision(source, false, "invalid hook event"))
		}
		eventRaw = raw
	}
	return writeDecision(decide(raw))
}

func mustFlagString(cmd *cobra.Command, name string) string {
	value, _ := cmd.Flags().GetString(name)
	return value
}

// permissionHookGetenv is the env lookup used by host detection. Tests swap
// this to inject Cursor/Claude runtime signals without mutating the process.
var permissionHookGetenv = os.Getenv

// isCursorHostInvokingClaudeHook reports whether this process is Cursor's hook
// runner executing a Claude Code PreToolUse entry loaded as a third-party
// hook from ~/.claude/settings.json.
//
// Cursor documents that hook scripts receive CURSOR_PROJECT_DIR / CURSOR_VERSION
// (and often CURSOR_TRACE_ID). Cursor Agent also sets CURSOR_AGENT=1. Claude
// Code's own hook runner does not set those variables, so their presence is a
// reliable "this is Cursor, not Claude Code" signal.
func isCursorHostInvokingClaudeHook() bool {
	if envTruthy(permissionHookGetenv("CURSOR_AGENT")) {
		return true
	}
	for _, key := range []string{
		"CURSOR_VERSION",
		"CURSOR_PROJECT_DIR",
		"CURSOR_TRACE_ID",
		"CURSOR_CONVERSATION_ID",
	} {
		if strings.TrimSpace(permissionHookGetenv(key)) != "" {
			return true
		}
	}
	return false
}

func envTruthy(value string) bool {
	switch strings.ToLower(strings.TrimSpace(value)) {
	case "1", "true", "yes", "on":
		return true
	default:
		return false
	}
}

// resolvePermissionDecision maps the stdin event to a permission-check request,
// calls the endpoint, and returns the normalized decision. On any hard failure
// it returns the configured safe default (deny, or allow when --fail-open),
// except that local deny remains terminal without a network request.
func resolvePermissionDecision(source string, raw []byte, failOpen bool) hookDecision {
	return (permissionRoute{}).resolvePermissionDecision(source, raw, failOpen)
}

func (route permissionRoute) resolvePermissionDecision(source string, raw []byte, failOpen bool) hookDecision {
	if os.Getenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED") == "1" {
		failOpen = false
	}
	// Cursor loads ~/.claude/settings.json PreToolUse hooks as third-party
	// hooks (Settings → Rules → Include third-party configs). A Claude Code
	// --approvals install must not gate Cursor Agent; Cursor is governed only
	// via `preloop agents onboard Cursor --approvals` (~/.cursor/hooks.json).
	if source == permissionSourceClaudeCode && isCursorHostInvokingClaudeHook() {
		return hookDecision{
			Behavior: "allow",
			Reason: "Skipped Claude Code approval hook under Cursor; " +
				"onboard Cursor with --approvals to govern Cursor tool calls.",
		}
	}

	// Ambient pauses, spawn registration and subscription sync belong to
	// the default enrollment. They must not affect a separate profile.
	if route.pinned == nil {
		if decision, paused := pausedPermissionDecision(source); paused {
			return decision
		}
		registerSpawnFromPermissionHook(source, raw)
	}

	// Cursor's preToolUse fires for every tool, including Shell and MCP tools
	// that beforeShellExecution / beforeMCPExecution already gate. Answer the
	// duplicate locally so one command raises exactly one approval request.
	if source == permissionSourceCursor {
		if decision, ok := cursorPreToolUseDuplicateDecision(raw); ok {
			return decision
		}
	}

	req, err := buildPermissionRequest(source, raw, permissionHookCredential{})
	if err != nil {
		return failureDecision(source, false, err.Error())
	}
	if strings.TrimSpace(req.ToolName) == "" {
		return failureDecision(source, false, "hook event did not identify a tool")
	}

	cred, err := route.credential(source)
	if err != nil || strings.TrimSpace(cred.Token) == "" {
		if os.Getenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED") == "1" {
			return failureDecision(source, false, "Execution-scoped flow credential is unavailable")
		}
		// Re-evaluate with empty cred for Cursor (still honors sandbox/allowlist
		// from local policy files) before falling back.
		req, _ = buildPermissionRequest(source, raw, permissionHookCredential{})
		return clientFallbackDecision(req, source, false, fmt.Sprintf(
			"no Preloop credential found for %s (expected under ~/.preloop/agents/). %s",
			permissionSourceDisplayName(source),
			permissionHookRemediation(source),
		))
	}

	// Rebuild with credential so Cursor can detect Preloop MCP by base URL and
	// prefer onboarded policy paths when present.
	req, err = buildPermissionRequest(source, raw, cred)
	if err != nil {
		return failureDecision(source, false, err.Error())
	}

	// A local deny is terminal. Local allow is context for central native rules,
	// which may deny or require approval even when the host would allow.
	switch strings.ToLower(strings.TrimSpace(req.ClientDecision)) {
	case "deny":
		return clientFallbackDecision(req, source, failOpen, "")
	}

	baseURL := strings.TrimSpace(cred.BaseURL)
	if baseURL == "" {
		baseURL = config.DefaultAPIURL
	}

	if source == permissionSourceClaudeCode {
		attachClaudeDefinitionHash(&req)
	}
	req.ApprovalRequestID = newApprovalRequestID()
	var event map[string]interface{}
	if json.Unmarshal(raw, &event) == nil {
		req.AcceptsUpdatedInput = acceptsUpdatedInput(source, event, req)
		if route.pinned == nil {
			req.AcceptsLocalPrompt = acceptsLocalPrompt(source, event)
		}
	}
	deadline := permissionHookDeadline(cred)
	if route.tlsTimeout == 0 && cred.TLSHandshakeTimeoutSeconds != nil {
		seconds := *cred.TLSHandshakeTimeoutSeconds
		if !validTLSSeconds(seconds) {
			return failureDecision(source, false, "invalid tls_handshake_timeout_seconds in permission hook credential")
		}
		route.tlsTimeout = time.Duration(seconds) * time.Second
	}
	resp, err := callPermissionCheckWithTLS(baseURL, cred.Token, req, deadline, route.tlsTimeout)
	if err != nil && errors.Is(err, errPermissionWaitExpired) && req.ApprovalRequestID != "" {
		decision, askLocally := hookDeadlineDecision(baseURL, cred.Token, req, raw, deadline)
		if askLocally && req.AcceptsLocalPrompt {
			return handedBackDecision(source, raw)
		}
		return decision
	}
	if err != nil {
		if route.pinned != nil {
			return failureDecision(source, false, fmt.Sprintf("permission check failed for --credential-file: %v", err))
		}
		var retired *permissionCredentialRetiredError
		if errors.As(err, &retired) && os.Getenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED") != "1" {
			return retiredCredentialDecision(source, req.SessionID, retired)
		}
		var unavailable *permissionCheckUnavailableError
		return clientFallbackDecision(req, source, failOpen && errors.As(err, &unavailable), fmt.Sprintf(
			"could not reach Preloop at %s: %v. %s",
			strings.TrimRight(baseURL, "/")+permissionCheckPath,
			err,
			permissionHookRemediation(source),
		))
	}

	if resp.ReasonCode == "approval_pending" {
		return hookDecision{Behavior: "deny", Reason: resp.Reason, SystemMessage: resp.Reason, Pending: true}
	}
	if resp.AskLocally && resp.TimedOut && resp.Decision == "deny" && req.AcceptsLocalPrompt {
		return handedBackDecision(source, raw)
	}

	if resp.NativeHookReleased && resp.Decision == "allow" && os.Getenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED") != "1" {
		return releasedHookDecision(source, req.SessionID, resp)
	}

	behavior := "deny"
	if strings.EqualFold(strings.TrimSpace(resp.Decision), "allow") {
		behavior = "allow"
	}
	reason := strings.TrimSpace(resp.Reason)
	// Returned denials, including approval expiry, are never downgraded to
	// local ask or widened by --fail-open.
	if reason == "" {
		if behavior == "allow" {
			reason = "Approved via Preloop."
		} else {
			reason = "Denied via Preloop."
		}
	}
	// Non-carrying responses remain claimed until a carrying hook writes them.
	// The block still travels with the decision whether the call was allowed or denied.
	note := ""
	if resp.OperatorNote != nil {
		note = strings.TrimSpace(*resp.OperatorNote)
	}
	return withChangedInput(hookDecision{
		Behavior:        behavior,
		Reason:          reason,
		OperatorNote:    note,
		SystemMessage:   approvalDecidedMessage(behavior, resp),
		ApprovalOutcome: resp.ApprovalOutcome,
		Parked:          resp.Parked,
		ReviewURL:       strings.TrimSpace(resp.ReviewURL),
	}, raw, req.AcceptsUpdatedInput, resp.UpdatedInput, resp.ArgumentChangesNote)
}

// approvalWaitNoticeDelay is how long a permission check may take before the
// hook tells the developer it is waiting on a person; tests shorten it.
var approvalWaitNoticeDelay = 3 * time.Second

// startApprovalWaitNotice prints, once the check has been held for
// approvalWaitNoticeDelay, what is waiting, where to approve it and when it
// times out. Without it a held call (in `claude -p` especially) just hangs.
// The returned stop function cancels a notice not yet printed.
func startApprovalWaitNotice(baseURL string, req permissionCheckRequest, deadline time.Duration) func() {
	if req.ApprovalRequestID == "" {
		return func() {}
	}
	timer := time.AfterFunc(approvalWaitNoticeDelay, func() {
		_, _ = fmt.Fprintln(permissionHookStderr, approvalWaitNotice(baseURL, req, deadline))
	})
	return func() { timer.Stop() }
}

// approvalWaitNotice reports the budget sent on this attempt. The route may
// close sooner, and the HTTP and process margins are not decision time.
func approvalWaitNotice(baseURL string, req permissionCheckRequest, deadline time.Duration) string {
	seconds := req.HookWaitSeconds
	if seconds <= 0 {
		seconds = hookWaitSeconds(deadline)
	}
	return fmt.Sprintf(
		"Preloop: %s is waiting for approval. Approve or deny it at %s/console/approval/%s. This call waits up to %s. It stops waiting sooner if the request closes. You can still answer while the request is open.",
		strings.TrimSpace(req.ToolName), strings.TrimRight(baseURL, "/"), req.ApprovalRequestID, approvalWaitDuration(seconds),
	)
}

// Round up fractional seconds so building the request does not cost a second.
func hookWaitSeconds(deadline time.Duration) int {
	remaining := deadline - permissionCheckHTTPHeadroom
	return max(1, min(int((remaining+time.Second-1)/time.Second), claudeCodeHookHostTimeoutCapSeconds-approvalHookProcessHeadroomSeconds))
}

// pendingHookMessage mirrors the server instructions when only the deadline
// report reached us. A status read cannot execute a native call.
func pendingHookMessage(id string) string {
	return fmt.Sprintf("Still waiting for a person. Keep checking get_approval_status(request_id='%s') while the request is open. "+
		"Poll every 15 seconds for the first 5 minutes after the request, every minute until 1 hour, then every 5 minutes. "+
		"Continue with other work between checks if there is any. Check once at the deadline if still pending. "+
		"This call did not run. Only after approval, retry the exact same tool call once in this session.", id)
}

// approvalWaitDuration renders a wait as seconds under two minutes, else minutes.
func approvalWaitDuration(seconds int) string {
	if seconds < 120 {
		return fmt.Sprintf("%d s", seconds)
	}
	if seconds%60 != 0 {
		return fmt.Sprintf("%d min %d s", seconds/60, seconds%60)
	}
	return fmt.Sprintf("%d min", seconds/60)
}

// approvalDecidedMessage tells the terminal who decided a held approval.
func approvalDecidedMessage(behavior string, resp permissionCheckResponse) string {
	if resp.Parked {
		return "Paused in Preloop: waiting for approval " + strings.TrimSpace(resp.RequestID)
	}
	by := strings.TrimSpace(resp.DecidedBy)
	if by == "" || resp.TimedOut {
		return ""
	}
	if behavior == "allow" {
		return "Approved in Preloop by " + by
	}
	message := "Denied in Preloop by " + by
	if comment := strings.TrimSpace(resp.Reason); comment != "" && !strings.HasPrefix(comment, "Approval ") {
		message += ": " + comment
	}
	return message
}

// newApprovalRequestID returns a random UUIDv4, or "" if randomness fails.
func newApprovalRequestID() string {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		return ""
	}
	b[6] = (b[6] & 0x0f) | 0x40
	b[8] = (b[8] & 0x3f) | 0x80
	return fmt.Sprintf("%x-%x-%x-%x-%x", b[0:4], b[4:6], b[6:8], b[8:10], b[10:16])
}

// permissionHookDeadline is the hook's own wait deadline; tests shorten it.
var permissionHookDeadline = permissionCheckTimeoutFor

// approvalExpireTimeout bounds the expire call made after the deadline.
var approvalExpireTimeout = 5 * time.Second

// hookDeadlineDecision reports the end of the wait. Only a settled decision
// can allow this command. A pending response leaves it for a later retry.
// The second result indicates a handoff to the agent's own prompt.
func hookDeadlineDecision(baseURL, token string, req permissionCheckRequest, raw []byte, deadline time.Duration) (hookDecision, bool) {
	approvalID := req.ApprovalRequestID
	base := strings.TrimRight(baseURL, "/")
	waited := int((deadline - permissionCheckHTTPHeadroom) / time.Second)
	if waited < 0 {
		waited = 0
	}
	if waited > maxApprovalWorkflowTimeoutSeconds {
		waited = maxApprovalWorkflowTimeoutSeconds
	}
	expired := expireApprovalOnServer(base, token, approvalID, waited, "", req.AcceptsUpdatedInput)
	switch expired.Status {
	case "pending":
		message := pendingHookMessage(approvalID)
		return hookDecision{Behavior: "deny", Reason: message, SystemMessage: message, Pending: true}, false
	case "approved", "declined":
		// Answered just before the expiry: the decision wins.
		behavior := "deny"
		reason := firstNonEmptyString(strings.TrimSpace(expired.Comment), "Denied via Preloop.")
		if expired.Status == "approved" {
			behavior = "allow"
			reason = firstNonEmptyString(strings.TrimSpace(expired.Comment), "Approved via Preloop.")
		}
		resp := permissionCheckResponse{Decision: behavior, Reason: strings.TrimSpace(expired.Comment), DecidedBy: expired.DecidedBy}
		return withChangedInput(
			hookDecision{Behavior: behavior, Reason: reason, SystemMessage: approvalDecidedMessage(behavior, resp), ApprovalOutcome: expired.ApprovalOutcome},
			raw, req.AcceptsUpdatedInput, expired.UpdatedInput, expired.ArgumentChangesNote,
		), false
	}
	short := approvalID
	if len(short) > 8 {
		short = short[:8]
	}
	minutes := int((deadline + 30*time.Second) / time.Minute)
	if minutes < 1 {
		minutes = 1
	}
	return hookDecision{
		Behavior:        "deny",
		ApprovalOutcome: expired.ApprovalOutcome,
		Reason: fmt.Sprintf(
			"Preloop approval %s was not answered within %d min (open it at %s/console/approval/%s)",
			short, minutes, base, approvalID,
		),
	}, expired.Status == "expired" && expired.AskLocally
}

// approvalExpireResult is the approval as the expire call left it.
type approvalExpireResult struct {
	Status          string           `json:"status"`
	Comment         string           `json:"approver_comment"`
	DecidedBy       string           `json:"decided_by"`
	AskLocally      bool             `json:"ask_locally,omitempty"`
	ApprovalOutcome *approvalOutcome `json:"approval_outcome,omitempty"`
	// UpdatedInput is set when the decision that landed first corrected the call.
	UpdatedInput        json.RawMessage `json:"updated_input,omitempty"`
	ArgumentChangesNote string          `json:"argument_changes_note,omitempty"`
}

// expireApprovalOnServer reports the hook deadline and returns the current
// status, including pending. Errors return a zero result.
func expireApprovalOnServer(baseURL, token, approvalID string, waitedSeconds int, toolUseID string, acceptsUpdatedInput bool) approvalExpireResult {
	fields := map[string]interface{}{"reason": "hook_deadline", "waited_seconds": waitedSeconds}
	if acceptsUpdatedInput {
		fields["accepts_updated_input"] = true
	}
	if toolUseID != "" && len(toolUseID) <= 200 {
		fields["tool_use_id"] = toolUseID // ignored by older servers
	}
	body, _ := json.Marshal(fields)
	httpReq, err := http.NewRequest(http.MethodPost, baseURL+fmt.Sprintf(approvalHookExpirePathFormat, url.PathEscape(approvalID)), bytes.NewReader(body))
	if err != nil {
		return approvalExpireResult{}
	}
	httpReq.Header.Set("Content-Type", "application/json")
	httpReq.Header.Set("Accept", "application/json")
	version.SetClientIdentityHeaders(httpReq.Header)
	httpReq.Header.Set("Authorization", "Bearer "+token)
	resp, err := (&http.Client{Timeout: approvalExpireTimeout}).Do(httpReq)
	if err != nil {
		return approvalExpireResult{}
	}
	defer resp.Body.Close() //nolint:errcheck
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return approvalExpireResult{}
	}
	var decoded approvalExpireResult
	// A corrected call carries its complete input, for example a whole file.
	if json.NewDecoder(io.LimitReader(resp.Body, 1<<26)).Decode(&decoded) != nil {
		return approvalExpireResult{}
	}
	return decoded
}

// cursorPreToolUseDuplicateReason is the allow reason for a Cursor preToolUse
// event whose tool a dedicated before* hook already gates.
const cursorPreToolUseDuplicateReason = "Handled by beforeShellExecution/beforeMCPExecution"

// cursorPreToolUseDuplicateDecision returns an immediate local allow when a
// Cursor preToolUse event targets a tool that beforeShellExecution or
// beforeMCPExecution already gates (Shell, or any MCP tool), and that
// before* hook is still present in ~/.cursor/hooks.json. If the operator
// removed the before* entries, this returns false so preToolUse posts
// normally instead of fail-opening. Onboarding installs all three together.
func cursorPreToolUseDuplicateDecision(raw []byte) (hookDecision, bool) {
	if len(bytes.TrimSpace(raw)) == 0 {
		return hookDecision{}, false
	}
	var event map[string]interface{}
	if err := json.Unmarshal(raw, &event); err != nil {
		return hookDecision{}, false
	}
	if !strings.EqualFold(firstStringField(event, "hook_event_name"), "preToolUse") {
		return hookDecision{}, false
	}
	if !cursorToolHasDedicatedBeforeHook(event, firstStringField(event, "tool_name")) {
		return hookDecision{}, false
	}
	if !cursorPreloopBeforeHookInstalled(cursorDedicatedBeforeHookEvent(event, firstStringField(event, "tool_name"))) {
		return hookDecision{}, false
	}
	return hookDecision{Behavior: "allow", Reason: cursorPreToolUseDuplicateReason}, true
}

// cursorDedicatedBeforeHookEvent is the Cursor before* event that already
// gates this tool, or empty when preToolUse is the only hook for it.
func cursorDedicatedBeforeHookEvent(event map[string]interface{}, toolName string) string {
	trimmed := strings.TrimSpace(toolName)
	if strings.EqualFold(trimmed, "Shell") {
		return "beforeShellExecution"
	}
	if strings.HasPrefix(strings.ToLower(trimmed), "mcp:") {
		return "beforeMCPExecution"
	}
	if firstStringField(event, cursorMCPServerNameKeys...) != "" {
		return "beforeMCPExecution"
	}
	if isPreloopMCPTool(event, trimmed, "") {
		return "beforeMCPExecution"
	}
	return ""
}

// cursorPreloopBeforeHookInstalled is true when ~/.cursor/hooks.json still
// has a Preloop command for eventKey. Without that hook, answering preToolUse
// locally would skip gating entirely.
func cursorPreloopBeforeHookInstalled(eventKey string) bool {
	if eventKey == "" {
		return false
	}
	path, err := approvalHookConfigPath(permissionSourceCursor)
	if err != nil {
		return false
	}
	doc, existed, err := loadJSONDocumentIfExists(path)
	if err != nil || !existed {
		return false
	}
	hooks, ok := asObjectMap(doc["hooks"])
	if !ok {
		return false
	}
	for _, item := range asArrayValue(hooks[eventKey]) {
		entry, ok := asObjectMap(item)
		if !ok {
			continue
		}
		command, _ := entry["command"].(string)
		if strings.Contains(command, permissionHookCommandMarker) {
			return true
		}
	}
	return false
}

// cursorToolHasDedicatedBeforeHook reports whether Cursor fires a dedicated
// before* hook for this tool: beforeShellExecution for Shell, and
// beforeMCPExecution for MCP tools. An MCP tool is recognized when the event
// names an MCP server (mcp_server_name and its aliases), when the tool uses
// Cursor's MCP:<tool_name> matcher form, or when it targets the Preloop MCP.
func cursorToolHasDedicatedBeforeHook(event map[string]interface{}, toolName string) bool {
	return cursorDedicatedBeforeHookEvent(event, toolName) != ""
}

// permissionCheckTimeoutFor returns the HTTP client timeout for a blocking
// permission-check call: workflow timeout + headroom.
func permissionCheckTimeoutFor(cred permissionHookCredential) time.Duration {
	seconds := approvalHookWaitBudgetSeconds(cred.Source, cred.TimeoutSeconds)
	return time.Duration(seconds)*time.Second + permissionCheckHTTPHeadroom
}

// clientFallbackDecision preserves local deny on any failure; otherwise the
// default is closed unless the operator explicitly enabled --fail-open.
func clientFallbackDecision(
	req permissionCheckRequest, source string, failOpen bool, reason string,
) hookDecision {
	switch strings.ToLower(strings.TrimSpace(req.ClientDecision)) {
	case "deny":
		return hookDecision{Behavior: "deny", Reason: "Denied by the agent's own configuration."}
	default:
		return failureDecision(source, failOpen, reason)
	}
}

// failureDecision fails closed when Preloop cannot decide. --fail-open is an
// explicit availability-failure opt-out, never an override of a returned deny.
// Callers pass true only after classifying an eligible transport/HTTP 5xx error.
func failureDecision(source string, failOpen bool, reason string) hookDecision {
	if failOpen {
		return hookDecision{
			Behavior: "allow",
			Reason:   "Preloop approval hook fail-open enabled: " + reason,
		}
	}

	return hookDecision{
		Behavior: "deny",
		Reason:   "Preloop approval hook denied by default: " + reason,
	}
}

// permissionSourceDisplayName maps a permission source onto the agent name the
// onboard/offboard commands accept, for actionable error messages.
func permissionSourceDisplayName(source string) string {
	switch source {
	case permissionSourceDevinCLI:
		return "Devin"
	case permissionSourceClaudeCode:
		return "Claude Code"
	case permissionSourceCodexCLI:
		return "Codex CLI"
	case permissionSourceCursor:
		return "Cursor"
	case permissionSourceCopilotCLI:
		return "Copilot CLI"
	case permissionSourceOpenCode:
		return "OpenCode"
	default:
		return source
	}
}

// permissionHookRemediation tells the user exactly how to repair the approval
// hook or disable it, for use in fail-closed deny reasons.
func permissionHookRemediation(source string) string {
	remediation := fmt.Sprintf(
		"To keep working, run `%s` (resumes automatically in %s). "+
			"To repair: re-run `preloop agents onboard %q --approvals`",
		approvalsPauseCommand,
		defaultPauseLabel,
		permissionSourceDisplayName(source),
	)
	if configPath, err := approvalHookConfigPath(source); err == nil {
		remediation += fmt.Sprintf(
			", or remove the Preloop hook from %s to disable approvals",
			configPath,
		)
	}
	return remediation + "."
}

// buildPermissionRequest maps an agent-specific stdin event onto the shared
// permission-check request. cred is optional but lets Cursor detect Preloop MCP
// by base URL and prefer onboarded policy paths.
func buildPermissionRequest(
	source string,
	raw []byte,
	cred permissionHookCredential,
) (permissionCheckRequest, error) {
	var event map[string]interface{}
	if len(bytes.TrimSpace(raw)) > 0 {
		if err := json.Unmarshal(raw, &event); err != nil {
			return permissionCheckRequest{}, fmt.Errorf("invalid hook event JSON: %w", err)
		}
	}

	req := permissionCheckRequest{Source: source}
	req.HookEventName = firstStringField(event, "hook_event_name")
	req.SessionID = hookEventSessionID(raw)
	if source == permissionSourceClaudeCode && req.HookEventName == "PreToolUse" && isPreloopMCPTool(event, firstStringField(event, "tool_name"), "") {
		if id := firstStringField(event, "tool_use_id"); len(id) <= 200 {
			req.MCPToolUseID = id
		}
	}
	req.Model = firstStringField(event, "model", "model_name")
	if source == permissionSourceCodexCLI && req.Model == "" {
		req.Model = codexPermissionModel(req.SessionID, firstStringField(event, "transcript_path", "rollout_path"), firstStringField(event, "turn_id"))
	}
	req.Cwd = firstStringField(event, "cwd")
	req.FlowExecutionID = permissionHookFlowExecutionID()
	if source == permissionSourceDevinCLI && req.Cwd == "" {
		req.Cwd = os.Getenv("DEVIN_PROJECT_DIR")
	}
	// Repository identity is a trusted observation of the hook's own cwd, never
	// of the caller-supplied tool arguments: MCP paths are untrusted.
	req.Repository = resolveRepositoryIdentity(req.Cwd)

	switch source {
	case permissionSourceDevinCLI:
		req.ToolName = firstStringField(event, "tool_name")
		req.ToolInput = coerceToolInput(event["tool_input"])
		req.ClientDecision = "ask"
	case permissionSourceClaudeCode:
		if name, isExpansion := claudePromptExpansionCommand(raw); isExpansion {
			// A typed slash command: only its extension decision applies.
			if name != "" {
				req.ToolName = "SlashCommand"
				req.ToolInput = map[string]interface{}{"command": "/" + name}
				req.ClientDecision = "allow"
			}
			break
		}
		req.ToolName = firstStringField(event, "tool_name")
		req.ToolInput = coerceToolInput(event["tool_input"])
		// Claude's PreToolUse fires on *every* call, so we honor the user's own
		// config and only escalate the would-ask cases to Preloop.
		req.ClientDecision = claudePermissionClientDecision(event, req, cred)
	case permissionSourceCodexCLI:
		req.ToolName = firstStringField(event, "tool_name")
		req.ToolInput = coerceToolInput(event["tool_input"])
		// PreToolUse is a central rules gate before Codex makes its own
		// permission decision. Never claim client allow from its invocation.
		// PermissionRequest retains automatic remote escalation separately.
		if firstStringField(event, "hook_event_name") == "PreToolUse" {
			req.EvaluationPhase = "pre_tool_use"
		}
	case permissionSourceCursor:
		// beforeMCPExecution carries tool_name + tool_input; beforeShellExecution
		// carries a bare shell command with no tool name.
		if toolName := firstStringField(event, "tool_name"); toolName != "" {
			req.ToolName = toolName
			req.ToolInput = coerceToolInput(event["tool_input"])
		} else if command := firstStringField(event, "command"); command != "" {
			req.ToolName = "Shell"
			req.ToolInput = map[string]interface{}{"command": command}
		}
		if req.HookEventName == "beforeMCPExecution" || cursorDedicatedBeforeHookEvent(event, req.ToolName) == "beforeMCPExecution" {
			req.ToolOrigin = "mcp"
		}
		// Cursor before* hooks fire on every shell/MCP call; evaluate the
		// agent's native permissions.json (+ sandbox) so only would-prompt
		// calls escalate to Preloop.
		req.ClientDecision = cursorPermissionClientDecision(event, req, cred)
	case permissionSourceCopilotCLI:
		// Prefer camelCase (toolName / toolArgs); accept the PascalCase VS Code
		// form (tool_name / tool_input) when the hook file uses PreToolUse.
		req.ToolName = firstStringField(event, "toolName", "tool_name")
		if _, hasArgs := event["toolArgs"]; hasArgs {
			req.ToolInput = coerceToolInput(event["toolArgs"])
		} else {
			req.ToolInput = coerceToolInput(event["tool_input"])
		}
	}

	req.GitBranch = pushedGitBranch(req)

	req.AgentReasoning = firstNonEmptyString(
		stringField(req.ToolInput, "description"),
		firstStringField(event, "agent_reasoning"),
	)
	return req, nil
}

// cursorPermissionClientDecision computes allow/ask from Cursor's permissions
// files and the hook event (sandbox, MCP URL). Errors loading policy fall
// through to "ask".
func cursorPermissionClientDecision(
	event map[string]interface{},
	req permissionCheckRequest,
	cred permissionHookCredential,
) string {
	roots := workspaceRootsFromEvent(event)
	if cred.WorkspaceRoot != "" {
		roots = append([]string{cred.WorkspaceRoot}, roots...)
	}
	paths := cred.PolicyPaths
	if len(paths) == 0 {
		paths = discoverCursorPermissionPolicyPaths(roots)
	}
	policy, err := loadCursorPermissionPolicy(paths)
	if err != nil {
		return "ask"
	}
	decision := evaluateCursorPermissionPolicy(
		policy,
		req.ToolName,
		req.ToolInput,
		event,
		cred.BaseURL,
	)
	// Cursor keeps its real allowlist in IDE state, so an absent/empty
	// permissions.json would otherwise turn every "ls" into a blocking
	// approval. Auto-allow obviously read-only shell commands unless
	// onboarding disabled it (default ON for Cursor). Shell calls only — an
	// MCP tool_input may carry an unrelated "command" field.
	if decision == "ask" && cred.safeReadAutoAllowEnabled(true) &&
		strings.EqualFold(strings.TrimSpace(req.ToolName), "Shell") {
		if command := stringField(req.ToolInput, "command"); isSafeReadShellCommand(command) {
			return "allow"
		}
	}
	return decision
}

// claudePermissionClientDecision computes the client_decision Claude Code's own
// config would reach for this call, merging user, project (from the hook
// event's cwd), and enterprise managed settings. Errors loading the policy fall
// back to "ask" (escalate), which is the safe choice.
func claudePermissionClientDecision(
	event map[string]interface{},
	req permissionCheckRequest,
	cred permissionHookCredential,
) string {
	policy, err := loadClaudePermissionPolicy(req.Cwd)
	if err != nil {
		return "ask"
	}
	mode := firstStringField(event, "permission_mode")
	decision := evaluateClaudePermissionPolicy(policy, mode, req.ToolName, req.ToolInput)
	// Claude Code's own policy is fully readable, so the mirror defaults to
	// exact fidelity (default OFF): a read-only Bash command the agent would
	// have prompted for is routed to Preloop as an approval request instead
	// of being widened into a hook-side allow. Operators who prefer fewer
	// approvals can set safe_read_auto_allow=true in permission_hook.json.
	if decision == "ask" && cred.safeReadAutoAllowEnabled(false) &&
		strings.EqualFold(strings.TrimSpace(req.ToolName), "Bash") {
		if command := stringField(req.ToolInput, "command"); isSafeReadShellCommand(command) {
			return "allow"
		}
	}
	return decision
}

// coerceToolInput normalizes a hook event's tool_input into an object map.
// Cursor encodes tool_input as a JSON string, so we attempt to decode it; a
// non-object value is wrapped under a "value" key.
func coerceToolInput(value interface{}) map[string]interface{} {
	switch typed := value.(type) {
	case nil:
		return nil
	case map[string]interface{}:
		return typed
	case string:
		trimmed := strings.TrimSpace(typed)
		if trimmed == "" {
			return nil
		}
		var decoded map[string]interface{}
		if err := json.Unmarshal([]byte(trimmed), &decoded); err == nil {
			return decoded
		}
		return map[string]interface{}{"value": typed}
	default:
		return map[string]interface{}{"value": typed}
	}
}

func firstStringField(event map[string]interface{}, keys ...string) string {
	for _, key := range keys {
		if value, ok := event[key].(string); ok {
			if trimmed := strings.TrimSpace(value); trimmed != "" {
				return trimmed
			}
		}
	}
	return ""
}

// permissionCheckUnavailableError is the only failure eligible for fail-open.
// Authentication, validation, protocol and malformed response errors stay closed.
type permissionCheckUnavailableError struct{ err error }

func (e *permissionCheckUnavailableError) Error() string { return e.err.Error() }
func (e *permissionCheckUnavailableError) Unwrap() error { return e.err }
func permissionTransportError(err error) error {
	original := err
	var requestError *url.Error
	if errors.As(err, &requestError) {
		err = requestError.Err
	}
	var networkError net.Error
	if errors.As(err, &networkError) || errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF) {
		return &permissionCheckUnavailableError{err: original}
	}
	return original
}

// permissionCheckBusyRetries is how many times a check is sent again after the
// server answered 503 with Retry-After. Without such an answer nothing is
// retried, and after the last one the 503 is handled as before.
const permissionCheckBusyRetries = 2

// permissionCheckBusyWaitCap bounds the wait the server may ask for.
const permissionCheckBusyWaitCap = 5 * time.Second

// permissionCheckBusyWaitUnit is the unit of Retry-After; tests shorten it.
var permissionCheckBusyWaitUnit = time.Second

// permissionCheckBusyWait reports whether the server declared itself briefly
// unable to decide, and how long to wait before asking again. Only a 503 that
// carries Retry-After counts: the server sends it when it could not get to the
// decision, never with a decision. Any other status, a 503 from a proxy
// included, keeps its meaning.
func permissionCheckBusyWait(resp *http.Response) (time.Duration, bool) {
	if resp.StatusCode != http.StatusServiceUnavailable {
		return 0, false
	}
	header := strings.TrimSpace(resp.Header.Get("Retry-After"))
	if header == "" {
		return 0, false
	}
	seconds, err := strconv.Atoi(header)
	if err != nil || seconds < 1 {
		seconds = 1
	}
	wait := time.Duration(seconds) * permissionCheckBusyWaitUnit
	if limit := permissionCheckBusyWaitCap; wait > limit {
		wait = limit
	}
	return wait, true
}

// callPermissionCheck POSTs the request to the permission-check endpoint with a
// long timeout (the endpoint blocks for human approval). A dedicated client is
// used because the shared api.Client enforces a short 30s timeout.
func callPermissionCheck(
	baseURL, token string,
	req permissionCheckRequest,
	timeout time.Duration,
) (permissionCheckResponse, error) {
	return callPermissionCheckWithTLS(baseURL, token, req, timeout, 0)
}

func callPermissionCheckWithTLS(baseURL, token string, req permissionCheckRequest, timeout, tlsTimeout time.Duration) (permissionCheckResponse, error) {
	if timeout <= 0 {
		timeout = permissionCheckTimeoutFor(permissionHookCredential{})
	}
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	deadline, _ := ctx.Deadline()
	// A 307/308 redirect could otherwise replay the submitted POST.
	client := &http.Client{CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	if tlsTimeout > 0 {
		base, ok := http.DefaultTransport.(*http.Transport)
		if !ok {
			return permissionCheckResponse{}, errors.New("cannot configure permission hook TLS transport")
		}
		transport := base.Clone()
		transport.TLSHandshakeTimeout = tlsTimeout
		client.Transport = transport
		defer transport.CloseIdleConnections()
	}
	endpoint := strings.TrimRight(baseURL, "/") + permissionCheckPath
	var resp *http.Response
	busyRetries := 0
	for attempt := 1; ; attempt++ {
		req.HookWaitSeconds = hookWaitSeconds(time.Until(deadline))
		body, err := json.Marshal(req)
		if err != nil {
			return permissionCheckResponse{}, fmt.Errorf("failed to encode request: %w", err)
		}
		var phase permissionAttempt
		trace := phase.trace(func() func() { return startApprovalWaitNotice(baseURL, req, time.Until(deadline)) })
		httpReq, err := http.NewRequestWithContext(httptrace.WithClientTrace(ctx, trace), http.MethodPost, endpoint, bytes.NewReader(body))
		if err != nil {
			return permissionCheckResponse{}, fmt.Errorf("failed to create request: %w", err)
		}
		httpReq.Header.Set("Content-Type", "application/json")
		httpReq.Header.Set("Accept", "application/json")
		version.SetClientIdentityHeaders(httpReq.Header)
		httpReq.Header.Set("Authorization", "Bearer "+token)
		resp, err = client.Do(httpReq)
		retry, err := phase.finish(ctx, attempt, err)
		if retry && attempt == 1 {
			continue
		}
		if err != nil {
			return permissionCheckResponse{}, fmt.Errorf("request failed: %w", err)
		}
		wait, busy := permissionCheckBusyWait(resp)
		if !busy || busyRetries >= permissionCheckBusyRetries || time.Until(deadline) <= wait {
			break
		}
		// The server answered that it could not look just now and when to ask
		// again. Asking again is still its decision; giving up here would
		// turn a pause of seconds into a denied tool call.
		busyRetries++
		_ = resp.Body.Close()
		time.Sleep(wait)
	}
	defer resp.Body.Close() //nolint:errcheck

	// A returned HTTP denial is authoritative even when its body is broken.
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		if retired := retiredCredentialError(resp); retired != nil {
			return permissionCheckResponse{}, retired
		}
		statusErr := fmt.Errorf("API error (status %d)", resp.StatusCode)
		if resp.StatusCode >= 500 && resp.StatusCode < 600 {
			return permissionCheckResponse{}, &permissionCheckUnavailableError{err: statusErr}
		}
		return permissionCheckResponse{}, statusErr
	}
	responseBody, err := io.ReadAll(resp.Body)
	if err != nil {
		return permissionCheckResponse{}, fmt.Errorf("failed to read permission response: %w", err)
	}

	// Decode only canonical documented fields. Unknown fields remain forward
	// compatible; aliases must not overwrite an authoritative canonical deny.
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(responseBody, &fields); err != nil {
		return permissionCheckResponse{}, fmt.Errorf("failed to decode response: %w", err)
	}
	var decoded permissionCheckResponse
	destinations := map[string]interface{}{
		"decision": &decoded.Decision, "reason": &decoded.Reason, "timed_out": &decoded.TimedOut, "ask_locally": &decoded.AskLocally,
		"request_id": &decoded.RequestID, "operator_note": &decoded.OperatorNote,
		"decided_by": &decoded.DecidedBy, "parked": &decoded.Parked,
		"native_hook_released": &decoded.NativeHookReleased,
		"review_url":           &decoded.ReviewURL,
		"approval_outcome":     &decoded.ApprovalOutcome,
		"reason_code":          &decoded.ReasonCode,
		"prompt_answered_by":   &decoded.PromptAnsweredBy,

		"updated_input": &decoded.UpdatedInput, "argument_changes_note": &decoded.ArgumentChangesNote,
	}
	for name, destination := range destinations {
		raw, present := fields[name]
		if !present {
			continue
		}
		if (name == "decision" || name == "reason" || name == "timed_out") && bytes.Equal(bytes.TrimSpace(raw), []byte("null")) {
			return permissionCheckResponse{}, fmt.Errorf("invalid null permission response field: %s", name)
		}
		if err := json.Unmarshal(raw, destination); err != nil {
			return permissionCheckResponse{}, fmt.Errorf("invalid permission response field %s: %w", name, err)
		}
	}
	if decoded.Decision != "allow" && decoded.Decision != "deny" {
		return permissionCheckResponse{}, fmt.Errorf("invalid permission response decision")
	}
	if decoded.TimedOut && decoded.Decision == "allow" {
		return permissionCheckResponse{}, fmt.Errorf("invalid permission response: expired approval cannot allow")
	}
	if decoded.Parked && decoded.Decision == "allow" {
		return permissionCheckResponse{}, fmt.Errorf("invalid permission response: parked run cannot allow")
	}
	return decoded, nil
}

// A central allow clears only our veto. Empty output leaves Codex's native
// permissions intact, unlike a PermissionRequest allow that approves its prompt.
//
// An operator note rides additionalContext on the same hookSpecificOutput,
// which Codex delivers to the model whether or not the hook blocks the call.
func writeCodexPreToolUseDecision(out io.Writer, decision hookDecision) error {
	payload := map[string]interface{}{}
	if decision.Behavior != "allow" && decision.Behavior != hookBehaviorPass {
		payload["hookSpecificOutput"] = map[string]interface{}{
			"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": decision.Reason,
		}
	}
	if decision.OperatorNote != "" || decision.UpdatedInput != nil {
		specific, ok := payload["hookSpecificOutput"].(map[string]interface{})
		if !ok {
			specific = map[string]interface{}{"hookEventName": "PreToolUse"}
			payload["hookSpecificOutput"] = specific
		}
		if decision.OperatorNote != "" {
			specific["additionalContext"] = decision.OperatorNote
		}
		if decision.UpdatedInput != nil {
			specific["updatedInput"] = decision.UpdatedInput
		}
		if decision.InputChanged {
			// Codex takes a new input only together with an allow.
			specific["permissionDecision"] = "allow"
		}
	}
	if decision.SystemMessage != "" {
		payload["systemMessage"] = decision.SystemMessage
	}
	data, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	_, err = fmt.Fprintln(out, string(data))
	return err
}

// writeHookDecision renders the normalized decision into the agent-specific
// hook response format and writes it to out.
func writeHookDecision(out io.Writer, source string, decision hookDecision) error {
	payload := renderHookDecision(source, decision)
	if decision.UpdatedInput != nil {
		if source == permissionSourceClaudeCode {
			specific, ok := payload["hookSpecificOutput"].(map[string]interface{})
			if !ok {
				specific = map[string]interface{}{"hookEventName": "PreToolUse"}
				payload["hookSpecificOutput"] = specific
			}
			specific["updatedInput"] = decision.UpdatedInput
		} else if source == permissionSourceCursor && decision.InputChanged {
			payload["updated_input"] = decision.UpdatedInput
		} else if source == permissionSourceCursor {
			payload["updatedInput"] = decision.UpdatedInput
		} else if source == permissionSourceDevinCLI && decision.InputChanged {
			payload["hookSpecificOutput"] = map[string]interface{}{
				"hookEventName": "PreToolUse", "updatedInput": decision.UpdatedInput,
			}
		}
	}
	data, err := json.Marshal(payload)
	if err != nil {
		return fmt.Errorf("failed to encode hook decision: %w", err)
	}
	_, err = fmt.Fprintln(out, string(data))
	return err
}

// renderHookDecision builds the agent-specific decision object.
//
//   - Claude Code: PreToolUse hookSpecificOutput with permissionDecision.
//     Supports "ask" natively: the agent shows its own local prompt.
//   - Codex CLI:   PermissionRequest hookSpecificOutput with decision.behavior
//     (deny carries a message). This follows the current official Codex hooks
//     schema; see the deviation note in the onboarding code. No "ask" verdict
//     exists, so a normalized "ask" degrades to deny with the reason attached.
//   - Cursor: {"permission": ...} accepting allow/deny/ask. Cursor reliably
//     enforces "deny" as a veto; "allow" is best-effort because Cursor's
//     in-app allowlist can still override it.
func renderHookDecision(source string, decision hookDecision) map[string]interface{} {
	allow := decision.Behavior == "allow"
	ask := decision.Behavior == "ask"
	if decision.Behavior == hookBehaviorPass {
		payload := renderPassHookDecision(source, decision)
		if source == permissionSourceClaudeCode && decision.SystemMessage != "" && decision.SystemMessage != decision.Reason {
			payload["systemMessage"] = strings.TrimSpace(decision.Reason + " " + decision.SystemMessage)
		}
		return payload
	}
	switch source {
	case permissionSourceDevinCLI:
		if allow {
			return map[string]interface{}{"decision": "approve"}
		}
		return map[string]interface{}{"decision": "block", "reason": decision.Reason}
	case permissionSourceClaudeCode:
		behavior := "deny"
		if allow {
			behavior = "allow"
		}
		if ask {
			behavior = "ask"
		}
		specific := map[string]interface{}{
			"hookEventName":            "PreToolUse",
			"permissionDecision":       behavior,
			"permissionDecisionReason": decision.Reason,
		}
		if decision.OperatorNote != "" {
			specific["additionalContext"] = decision.OperatorNote
		}
		payload := map[string]interface{}{"hookSpecificOutput": specific}
		message := decision.SystemMessage
		if behavior == "deny" && !decision.Parked && !decision.Pending {
			if message == "" {
				message = "Denied by Preloop."
			}
			if reason := strings.TrimSpace(decision.Reason); reason != "" && !strings.Contains(message, reason) {
				message += " " + reason
			}
			if decision.ReviewURL != "" {
				message += " " + extensionReviewHint(decision.ReviewURL)
			} else if !decision.CredentialRetired {
				message += " The tool did not run. Check the tool permission or review the request in Console > Approvals before asking Claude to retry."
			}
		}
		if message != "" {
			payload["systemMessage"] = message
		}
		return payload
	case permissionSourceCodexCLI:
		inner := map[string]interface{}{}
		if allow {
			inner["behavior"] = "allow"
		} else {
			inner["behavior"] = "deny"
			inner["message"] = decision.Reason
		}
		payload := map[string]interface{}{
			"hookSpecificOutput": map[string]interface{}{
				"hookEventName": "PermissionRequest",
				"decision":      inner,
			},
		}
		if decision.SystemMessage != "" {
			payload["systemMessage"] = decision.SystemMessage
		}
		return payload
	case permissionSourceCursor:
		payload := map[string]interface{}{}
		switch {
		case allow:
			// Best-effort: Cursor may still override an allow via its own
			// in-app allowlist. Deny is the only reliably enforced verdict.
			payload["permission"] = "allow"
		case ask:
			// Cursor's hook schema accepts "ask": surface Cursor's own
			// permission prompt instead of hard-denying.
			payload["permission"] = "ask"
			payload["user_message"] = decision.Reason
		default:
			payload["permission"] = "deny"
			payload["agent_message"] = decision.Reason
			payload["user_message"] = decision.Reason
		}
		// Only preToolUse reaches the model, and the caller has already made
		// sure a note is carried by that event alone.
		if decision.OperatorNote != "" {
			payload["additional_context"] = decision.OperatorNote
		}
		return payload
	case permissionSourceCopilotCLI:
		// Copilot preToolUse decision object (hooks reference): distinct from
		// Cursor's {"permission": ...} schema.
		if allow {
			return map[string]interface{}{"permissionDecision": "allow"}
		}
		behavior := "deny"
		if ask {
			behavior = "ask"
		}
		payload := map[string]interface{}{"permissionDecision": behavior}
		if decision.Reason != "" {
			payload["permissionDecisionReason"] = decision.Reason
		}
		return payload
	default:
		return map[string]interface{}{"permission": "deny"}
	}
}

// renderPassHookDecision answers without a verdict, so the agent falls back
// to its own permission handling. Devin requires a decision, so it approves.
func renderPassHookDecision(source string, decision hookDecision) map[string]interface{} {
	switch source {
	case permissionSourceDevinCLI:
		return map[string]interface{}{"decision": "approve"}
	case permissionSourceClaudeCode:
		if decision.Reason == "" {
			return map[string]interface{}{}
		}
		return map[string]interface{}{"systemMessage": decision.Reason}
	default:
		return map[string]interface{}{}
	}
}

func normalizePermissionSource(source string) string {
	switch strings.ToLower(strings.TrimSpace(source)) {
	case permissionSourceDevinCLI, "devin", "devin cli", "devin-cli":
		return permissionSourceDevinCLI
	case permissionSourceClaudeCode, "claude code", "claude-code":
		return permissionSourceClaudeCode
	case permissionSourceCodexCLI, "codex", "codex cli", "codex-cli":
		return permissionSourceCodexCLI
	case permissionSourceCursor:
		return permissionSourceCursor
	case permissionSourceCopilotCLI, "copilot", "copilot cli", "copilot-cli", "github copilot cli":
		return permissionSourceCopilotCLI
	default:
		return ""
	}
}

var flowExecutionIDPattern = regexp.MustCompile(`^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$`)

// permissionHookFlowExecutionID returns PRELOOP_FLOW_EXECUTION_ID when it is
// a UUID, else "".
func permissionHookFlowExecutionID() string {
	value := strings.TrimSpace(permissionHookGetenv("PRELOOP_FLOW_EXECUTION_ID"))
	if flowExecutionIDPattern.MatchString(value) {
		return value
	}
	return ""
}

// resolvePermissionHookCredential locates the per-agent credential file for the
// given source. When multiple agents of the same source are onboarded the most
// recently written file wins. For Claude Code, if no per-agent file is found we
// try the user MCP registration, then the registration written by older CLIs.
func resolvePermissionHookCredential(source string) (permissionHookCredential, error) {
	if os.Getenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED") == "1" {
		token, baseURL := strings.TrimSpace(os.Getenv("PRELOOP_FLOW_TOKEN")), strings.TrimSpace(os.Getenv("PRELOOP_FLOW_API_URL"))
		parsed, err := url.Parse(baseURL)
		if token == "" || err != nil || parsed.Host == "" || (parsed.Scheme != "https" && parsed.Scheme != "http") {
			return permissionHookCredential{}, fmt.Errorf("execution-scoped flow credential is incomplete")
		}
		return permissionHookCredential{BaseURL: baseURL, Token: token, Source: source}, nil
	}
	creds, err := loadPermissionHookCredentials(source)
	if err != nil {
		return permissionHookCredential{}, err
	}
	if len(creds) > 0 {
		return creds[0], nil
	}
	if source == permissionSourceClaudeCode {
		agent := AgentConfig{ConfigPath: filepath.Join(claudeConfigHome(), "settings.json")}
		doc, err := loadJSONDocument(claudeUserConfigPath(agent))
		if err == nil {
			token := manualMCPBearer(doc)
			endpoint := lookupString(doc, "mcpServers", "preloop", "url")
			if baseURL, ok := strings.CutSuffix(endpoint, "/mcp/v1"); ok && token != "" && baseURL != "" {
				return permissionHookCredential{Token: token, BaseURL: baseURL, Source: source}, nil
			}
		}
		// Older enrollments stored the fallback credential only in settings.
		if token, ok := legacyClaudeSettingsBearerToken(); ok {
			baseURL, err := resolveConfiguredAPIURL()
			if err != nil || strings.TrimSpace(baseURL) == "" {
				baseURL = config.DefaultAPIURL
			}
			return permissionHookCredential{Token: token, BaseURL: baseURL, Source: source}, nil
		}
	}
	return permissionHookCredential{}, fmt.Errorf("no permission hook credential found for source %q", source)
}

// loadPermissionHookCredentials reads every per-agent permission_hook.json under
// ~/.preloop/agents/*/ matching the requested source, newest first.
func loadPermissionHookCredentials(source string) ([]permissionHookCredential, error) {
	dir, err := permissionHookAgentsDir()
	if err != nil {
		return nil, err
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		if os.IsNotExist(err) {
			return nil, nil
		}
		return nil, err
	}

	type scored struct {
		cred    permissionHookCredential
		modTime time.Time
	}
	var matches []scored
	for _, entry := range entries {
		if !entry.IsDir() {
			continue
		}
		path := filepath.Join(dir, entry.Name(), permissionHookCredentialFileName)
		info, statErr := os.Stat(path)
		if statErr != nil {
			continue
		}
		data, readErr := os.ReadFile(path)
		if readErr != nil {
			continue
		}
		var cred permissionHookCredential
		if json.Unmarshal(data, &cred) != nil {
			continue
		}
		if !strings.EqualFold(strings.TrimSpace(cred.Source), source) {
			continue
		}
		if strings.TrimSpace(cred.Token) == "" {
			continue
		}
		matches = append(matches, scored{cred: cred, modTime: info.ModTime()})
	}
	sort.SliceStable(matches, func(i, j int) bool {
		return matches[i].modTime.After(matches[j].modTime)
	})
	out := make([]permissionHookCredential, 0, len(matches))
	for _, m := range matches {
		out = append(out, m.cred)
	}
	return out, nil
}

// legacyClaudeSettingsBearerToken reads registrations written by older CLIs.
func legacyClaudeSettingsBearerToken() (string, bool) {
	_, err := os.UserHomeDir()
	if err != nil {
		return "", false
	}
	doc, err := loadJSONDocument(filepath.Join(claudeConfigHome(), "settings.json"))
	if err != nil {
		return "", false
	}
	for _, containerKey := range []string{"servers", "mcpServers"} {
		container, ok := asObjectMap(doc[containerKey])
		if !ok {
			continue
		}
		server, ok := asObjectMap(container["preloop"])
		if !ok {
			continue
		}
		headers, ok := asObjectMap(server["headers"])
		if !ok {
			continue
		}
		for key, value := range headers {
			if !strings.EqualFold(key, "authorization") {
				continue
			}
			text, ok := value.(string)
			if !ok {
				continue
			}
			trimmed := strings.TrimSpace(text)
			if strings.HasPrefix(strings.ToLower(trimmed), "bearer ") {
				trimmed = strings.TrimSpace(trimmed[7:])
			}
			if trimmed != "" {
				return trimmed, true
			}
		}
	}
	return "", false
}

// extensionReviewHintTemplate is the server's review_hint wording
// (preloop.services.extension_runtime_deny.MESSAGES). The org plugin carries
// the same sentence inside its deny reasons, so a test pins both to
// backend/tests/fixtures/claude_org_plugin/denial_messages.json.
const extensionReviewHintTemplate = "The tool did not run. Ask an administrator to review it in Console > Extensions ({url}) before asking Claude to retry."

// extensionReviewHint tells the developer where an administrator decides on
// the extension behind a denial.
func extensionReviewHint(url string) string {
	return strings.Replace(extensionReviewHintTemplate, "{url}", url, 1)
}
