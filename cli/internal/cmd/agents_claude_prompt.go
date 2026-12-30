package cmd

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"os/signal"
	"path/filepath"
	"reflect"
	"regexp"
	"slices"
	"strings"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
)

// Claude Code runs PermissionRequest when it is about to ask a person itself:
// after PreToolUse, and also in bypassPermissions mode for the few checks no
// mode skips (removals of critical paths, commands its parser cannot read).
// A PreToolUse allow does not answer those prompts, and a prompt raised by a
// background subagent waits without a time limit.
//
// This hook asks the same question in Preloop. In the foreground the local
// prompt is open next to it and the first answer wins. For a background
// subagent Claude Code runs the hook first and shows its prompt only when the
// hook ends without a decision, so until then only Preloop can answer. The
// hook passes on a person's answer, an explicit deny, and an answer the server
// marks as given by the account's setting for these prompts. Anything else (no
// answer, an outage, an allow rule, a remembered approval, an AI review) is no
// decision, which leaves the question to the local prompt.

const (
	claudePromptHookEvent = "PermissionRequest"
	// claudePromptsCapability is the `preloop update` question for setups that
	// predate this hook.
	claudePromptsCapability = "claude_prompts"
	// claudeSkipRemovalPromptEnv turns off Claude Code's removal prompt in
	// bypass mode. Claude Code ignores it while any PermissionRequest hook is
	// installed.
	claudeSkipRemovalPromptEnv = "CLAUDE_CODE_EVEN_MORE_DANGEROUSLY_SKIP_PERMISSIONS"
	// claudePromptTailBytes bounds how much of a transcript is searched for
	// the pending call. The call was written just before the hook started.
	claudePromptTailBytes = 8 << 20
	// A prompt can outlive its hook. Leave time to report the handoff.
	claudePromptWaitSeconds = claudeCodeHookHostTimeoutCapSeconds - approvalHookProcessHeadroomSeconds
	claudePromptHostTimeout = claudePromptWaitSeconds + approvalHookProcessHeadroomSeconds
)

// claudePromptPollInterval is how often the transcript is checked for a local
// answer; tests shorten it.
var claudePromptPollInterval = 2 * time.Second

// noClaudePromptsChoice is --no-claude-prompts when it was given on the
// command line. Nil keeps the choice stored in permission_hook.json.
var noClaudePromptsChoice *bool

// claudePromptWait bounds one held check; tests shorten it.
var claudePromptWait = claudePromptWaitSeconds*time.Second + permissionCheckHTTPHeadroom

var claudeAgentIDPattern = regexp.MustCompile(`^[A-Za-z0-9_-]{1,128}$`)

// isClaudePromptHook reports whether this invocation answers Claude Code's own
// prompt, from the installed handler or from the event itself.
func isClaudePromptHook(source, hookEvent string, raw []byte) bool {
	return source == permissionSourceClaudeCode &&
		(hookEvent == claudePromptHookEvent || hookEventFieldFromRaw(raw, "hook_event_name") == claudePromptHookEvent)
}

func claudePromptHookCommand() string {
	return approvalHookCommand(permissionSourceClaudeCode) + " --hook-event " + claudePromptHookEvent
}

// noClaudePromptDecision leaves Claude Code's local prompt in charge.
func noClaudePromptDecision(message string) hookDecision {
	return hookDecision{Behavior: hookBehaviorPass, SystemMessage: message}
}

// resolveClaudePrompt asks Preloop to answer Claude Code's prompt.
func (route permissionRoute) resolveClaudePrompt(raw []byte) hookDecision {
	var event map[string]interface{}
	if json.Unmarshal(raw, &event) != nil || firstStringField(event, "hook_event_name") != claudePromptHookEvent {
		return noClaudePromptDecision("")
	}
	tool := firstStringField(event, "tool_name")
	switch {
	case tool == "", tool == askUserBuiltinTool, tool == "ExitPlanMode", isPreloopMCPTool(event, tool, ""):
		// A question or a plan needs its own form, not Approve or Deny, and
		// Preloop's own tools are decided by Preloop when they run.
		return noClaudePromptDecision("")
	case isCursorHostInvokingClaudeHook():
		return noClaudePromptDecision("")
	case sessionHookNonInteractive(), os.Getenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED") == "1", permissionHookFlowExecutionID() != "":
		// Print mode, the Agent SDK and flow runs show no prompt: Claude Code
		// denies at once and tells the model how to rephrase. Keep that.
		return noClaudePromptDecision("")
	}
	if takeHandedBack(raw) {
		return noClaudePromptDecision("")
	}
	if route.pinned == nil {
		if _, paused := pausedPermissionDecision(permissionSourceClaudeCode); paused {
			return noClaudePromptDecision("")
		}
	}

	cred, err := route.credential(permissionSourceClaudeCode)
	if err != nil || strings.TrimSpace(cred.Token) == "" {
		return noClaudePromptDecision("Preloop could not forward this prompt: this agent is not signed in. Answer it here.")
	}
	if route.tlsTimeout == 0 && cred.TLSHandshakeTimeoutSeconds != nil && validTLSSeconds(*cred.TLSHandshakeTimeoutSeconds) {
		route.tlsTimeout = time.Duration(*cred.TLSHandshakeTimeoutSeconds) * time.Second
	}
	req, err := buildPermissionRequest(permissionSourceClaudeCode, raw, cred)
	if err != nil {
		return noClaudePromptDecision("")
	}
	// Local rules already had their say. Claude Code is asking regardless.
	req.ClientDecision = "ask"
	req.AcceptsPromptAnswers = true
	req.AcceptsUpdatedInput = acceptsUpdatedInput(permissionSourceClaudeCode, event, req)
	req.AgentReasoning = claudePromptReason(event)
	attachClaudeDefinitionHash(&req)
	req.ApprovalRequestID = newApprovalRequestID()

	baseURL := approvalHookBaseURL(cred.BaseURL)
	deadline := claudePromptWait
	type checkResult struct {
		resp permissionCheckResponse
		err  error
	}
	checked := make(chan checkResult, 1)
	go func() {
		resp, err := callPermissionCheckWithTLS(baseURL, cred.Token, req, deadline, route.tlsTimeout)
		checked <- checkResult{resp, err}
	}()
	stop := make(chan struct{})
	defer close(stop)

	local := watchClaudePromptLocally(event, stop)
	stopped := make(chan os.Signal, 1)
	signal.Notify(stopped, os.Interrupt, syscall.SIGTERM)
	defer signal.Stop(stopped)
	var result checkResult
	select {
	case result = <-checked:
	case <-local.answered:
		closeClaudePromptApproval(baseURL, cred.Token, req.ApprovalRequestID, local.id())
		return noClaudePromptDecision("")
	case <-stopped:
		// Claude Code ends the hook when the person answers No, or leaves.
		closeClaudePromptApproval(baseURL, cred.Token, req.ApprovalRequestID, local.id())
		return noClaudePromptDecision("")
	}
	if result.err == nil {
		if id := local.id(); result.resp.TimedOut && id != "" {
			// Claude Code asks next. Naming the call lets the server see from
			// the PostToolUse report whether it ran.
			expireApprovalOnServer(baseURL, cred.Token, req.ApprovalRequestID, 0, id, false)
		}
		return withChangedInput(claudePromptDecision(result.resp), raw, req.AcceptsUpdatedInput,
			result.resp.UpdatedInput, result.resp.ArgumentChangesNote)
	}
	waited := 0
	if errors.Is(result.err, errPermissionWaitExpired) {
		waited = claudePromptWaitSeconds
	}
	// A decision that landed before the handoff still counts.
	last := expireApprovalOnServer(baseURL, cred.Token, req.ApprovalRequestID, waited, local.id(), req.AcceptsUpdatedInput)
	if last.Status == "pending" {
		message := "Still waiting for a person. Continue with other work. Check get_approval_status(request_id='" + req.ApprovalRequestID + "') before retrying."
		return hookDecision{Behavior: "deny", Pending: true, Reason: message, SystemMessage: message}
	}
	if last.ApprovalOutcome != nil && (last.Status == "approved" || last.Status == "declined") {
		decision := "deny"
		if last.Status == "approved" {
			decision = "allow"
		}
		return withChangedInput(claudePromptDecision(permissionCheckResponse{
			Decision: decision, Reason: last.Comment, DecidedBy: last.DecidedBy,
			RequestID: req.ApprovalRequestID, ApprovalOutcome: last.ApprovalOutcome,
		}), raw, req.AcceptsUpdatedInput, last.UpdatedInput, last.ArgumentChangesNote)
	}
	if errors.Is(result.err, errPermissionWaitExpired) {
		return noClaudePromptDecision("Nobody answered this prompt in Preloop in time. Answer it here.")
	}
	return noClaudePromptDecision("Preloop could not be reached for this prompt. Answer it here.")
}

// claudePromptDecision maps the server's answer. A person can allow, or what
// the account's setting names; a person or an explicit deny rule can deny.
func claudePromptDecision(resp permissionCheckResponse) hookDecision {
	pass := noClaudePromptDecision("")
	if resp.OperatorNote != nil {
		pass.OperatorNote = strings.TrimSpace(*resp.OperatorNote)
	}
	if resp.ReasonCode == "claude_code_prompts_old_cli" {
		pass.SystemMessage = strings.TrimSpace(resp.Reason)
	}
	if resp.NativeHookReleased || resp.Parked {
		return pass
	}
	if resp.ReasonCode == "approval_pending" {
		return hookDecision{Behavior: "deny", Pending: true, Reason: resp.Reason, SystemMessage: resp.Reason, OperatorNote: pass.OperatorNote}
	}
	if resp.TimedOut {
		pass.SystemMessage = "Nobody answered this prompt in Preloop in time. Answer it here."
		return pass
	}
	status := ""
	if resp.ApprovalOutcome != nil {
		status = resp.ApprovalOutcome.Status
	}
	behavior := ""
	settled := promptAnsweredBySetting[resp.PromptAnsweredBy]
	switch {
	case resp.Decision == "allow" && settled != "":
		return hookDecision{Behavior: "allow", OperatorNote: pass.OperatorNote,
			SystemMessage: settled, ApprovalOutcome: resp.ApprovalOutcome}
	case resp.Decision == "allow" && status == "approved" && decidedByPerson(resp.ApprovalOutcome):
		behavior = "allow"
	case resp.Decision == "deny" && status == "declined" && decidedByPerson(resp.ApprovalOutcome):
		behavior = "deny"
	case resp.Decision == "deny" && resp.RequestID == "" && resp.ReasonCode == "":
		// An explicit deny rule. A reason code marks a setup problem instead.
		behavior = "deny"
	default:
		return pass
	}
	reason := strings.TrimSpace(resp.Reason)
	if reason == "" && behavior == "deny" {
		reason = "Denied via Preloop."
	}
	return hookDecision{
		Behavior: behavior, Reason: reason, OperatorNote: pass.OperatorNote,
		SystemMessage: approvalDecidedMessage(behavior, resp), ApprovalOutcome: resp.ApprovalOutcome,
	}
}

// promptAnsweredBySetting maps the server's exact prompt_answered_by values to
// what the terminal shows. A value this CLI does not know answers nothing.
var promptAnsweredBySetting = map[string]string{
	"rule":         "Approved by a Preloop rule. Nobody was asked.",
	"ai_review":    "Approved in Preloop by AI review. Nobody was asked.",
	"auto_approve": "Approved automatically by a setting in Preloop. Nobody was asked.",
}

// decidedByPerson rejects every decision nobody looked at, and those whose
// approver the server could not name.
func decidedByPerson(outcome *approvalOutcome) bool {
	if outcome == nil || outcome.AutoApprovedReason != "" {
		return false
	}
	switch strings.TrimSpace(outcome.DecidedBy) {
	case "", "AI review", "policy", "Preloop (approval timeout)", "Unknown approver":
		return false
	}
	return true
}

// claudePromptReason tells the approver who is asking. The event does not
// carry the warning Claude Code shows in the terminal, so none is invented.
func claudePromptReason(event map[string]interface{}) string {
	reason := "Claude Code asked for confirmation before running this."
	if agentType := firstStringField(event, "agent_type"); agentType != "" {
		reason = fmt.Sprintf("Claude Code asked for confirmation before its %s subagent runs this.", agentType)
	}
	reason += " Its reason is shown only in the terminal, so check the whole call."
	if description := stringField(coerceToolInput(event["tool_input"]), "description"); description != "" {
		reason += " The agent describes it as: " + description
	}
	return reason
}

// writeClaudePromptDecision renders the PermissionRequest schema. No decision
// is an object without hookSpecificOutput. Suggested or updated permissions
// are never returned: an answer covers this one call.
func writeClaudePromptDecision(out io.Writer, decision hookDecision) error {
	payload := map[string]interface{}{}
	if decision.Behavior == "allow" || decision.Behavior == "deny" {
		inner := map[string]interface{}{"behavior": decision.Behavior}
		if decision.Behavior == "deny" {
			inner["message"] = decision.Reason
		}
		if decision.InputChanged && decision.Behavior == "allow" {
			inner["updatedInput"] = decision.UpdatedInput
		}
		payload["hookSpecificOutput"] = map[string]interface{}{"hookEventName": claudePromptHookEvent, "decision": inner}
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

// closeClaudePromptApproval expires an approval that was answered locally. The
// approval may still be being created, so a refusal is retried briefly.
func closeClaudePromptApproval(baseURL, token, approvalID, toolUseID string) {
	for attempt := 0; attempt < 5; attempt++ {
		if attempt > 0 {
			time.Sleep(time.Second)
		}
		if expireApprovalOnServer(baseURL, token, approvalID, 0, toolUseID, false).Status != "" {
			return
		}
	}
}

// claudePromptWatch follows the call a prompt is about in the transcript.
type claudePromptWatch struct {
	answered chan struct{}
	toolUse  atomic.Value
}

// id is Claude Code's id of the call, or "" while it is not known for certain.
func (w *claudePromptWatch) id() string {
	id, _ := w.toolUse.Load().(string)
	return id
}

// watchClaudePromptLocally closes answered once the transcript holds a result for
// the call this prompt is about: a local answer, or Claude Code's own
// countdown. Claude Code does not stop the hook in either case. The channel
// stays open when the transcript cannot be read or does not show the call.
func watchClaudePromptLocally(event map[string]interface{}, stop <-chan struct{}) *claudePromptWatch {
	watch := &claudePromptWatch{answered: make(chan struct{})}
	path := claudePromptTranscript(event)
	if path == "" {
		return watch
	}
	go func() {
		ticker := time.NewTicker(claudePromptPollInterval)
		defer ticker.Stop()
		scan := claudeTranscriptScan{path: path, uses: map[string]claudeToolUse{}}
		id := ""
		for {
			scan.advance()
			if id == "" {
				id = scan.pendingCall(firstStringField(event, "tool_name"), event["tool_input"])
				watch.toolUse.Store(id)
			} else if scan.uses[id].done {
				close(watch.answered)
				return
			}
			select {
			case <-stop:
				return
			case <-ticker.C:
			}
		}
	}()
	return watch
}

// claudePromptTranscript is the transcript the pending call is written to. A
// subagent writes its own file next to the session's.
func claudePromptTranscript(event map[string]interface{}) string {
	path := firstStringField(event, "transcript_path")
	agentID := firstStringField(event, "agent_id")
	if path == "" || agentID == "" {
		return path
	}
	if !claudeAgentIDPattern.MatchString(agentID) {
		return ""
	}
	return filepath.Join(strings.TrimSuffix(path, ".jsonl"), "subagents", "agent-"+agentID+".jsonl")
}

type claudeToolUse struct {
	name  string
	input interface{}
	done  bool
}

// claudeTranscriptScan reads a growing transcript once, line by line.
type claudeTranscriptScan struct {
	path   string
	offset int64
	opened bool
	rest   []byte
	uses   map[string]claudeToolUse
	order  []string
}

func (s *claudeTranscriptScan) advance() {
	file, err := os.Open(s.path)
	if err != nil {
		return
	}
	defer file.Close() //nolint:errcheck
	if !s.opened {
		if info, err := file.Stat(); err == nil && info.Size() > claudePromptTailBytes {
			s.offset = info.Size() - claudePromptTailBytes
		}
		s.opened = true
	}
	if _, err := file.Seek(s.offset, io.SeekStart); err != nil {
		return
	}
	data, _ := io.ReadAll(file)
	s.offset += int64(len(data))
	data = append(s.rest, data...)
	for {
		line, after, complete := bytes.Cut(data, []byte("\n"))
		if !complete {
			s.rest = append([]byte(nil), data...)
			return
		}
		s.read(line)
		data = after
	}
}

func (s *claudeTranscriptScan) read(line []byte) {
	var entry struct {
		Message struct {
			Content json.RawMessage `json:"content"`
		} `json:"message"`
	}
	var blocks []struct {
		Type      string      `json:"type"`
		ID        string      `json:"id"`
		Name      string      `json:"name"`
		Input     interface{} `json:"input"`
		ToolUseID string      `json:"tool_use_id"`
	}
	if json.Unmarshal(line, &entry) != nil || json.Unmarshal(entry.Message.Content, &blocks) != nil {
		return
	}
	for _, block := range blocks {
		switch block.Type {
		case "tool_use":
			s.uses[block.ID] = claudeToolUse{name: block.Name, input: block.Input}
			s.order = append(s.order, block.ID)
		case "tool_result":
			if use, known := s.uses[block.ToolUseID]; known {
				use.done = true
				s.uses[block.ToolUseID] = use
			}
		}
	}
}

// pendingCall returns the one unanswered call with this tool and input, or ""
// while there is none or more than one: closing the wrong approval would hide
// a question that is still open.
func (s *claudeTranscriptScan) pendingCall(name string, input interface{}) string {
	found := ""
	for _, id := range s.order {
		use := s.uses[id]
		if use.done || use.name != name || !reflect.DeepEqual(use.input, input) {
			continue
		}
		if found != "" {
			return ""
		}
		found = id
	}
	return found
}

// claudePromptsDisabled is the effective choice for an agent: the flag of this
// run, else what an earlier onboarding stored.
func claudePromptsDisabled(stored bool) bool {
	if noClaudePromptsChoice != nil {
		return *noClaudePromptsChoice
	}
	return stored
}

// syncClaudePromptHook installs or removes the PermissionRequest hook to match
// the stored choice. Other tools' hooks on the event are kept.
func syncClaudePromptHook(agent AgentConfig, configPath, waitMessage string) error {
	if noClaudePromptsChoice != nil && !*noClaudePromptsChoice && declinedOnboardingCapability(agent, claudePromptsCapability) {
		// An explicit opt-in replaces an earlier "don't ask again".
		if err := setOnboardingCapabilityDeclined(agent, claudePromptsCapability, false); err != nil {
			return err
		}
	}
	if claudePromptsOptedOut(agent) {
		return removeNestedCommandHook(configPath, claudePromptHookEvent, false)
	}
	return upsertNestedCommandHookWithStatus(configPath, claudePromptHookEvent, "*", claudePromptHookCommand(),
		claudePromptHostTimeout, waitMessage)
}

// claudePromptsOptedOut honours --no-claude-prompts and a "don't ask again"
// given to `preloop update`.
func claudePromptsOptedOut(agent AgentConfig) bool {
	if declinedOnboardingCapability(agent, claudePromptsCapability) {
		return true
	}
	path, err := permissionHookCredentialPath(agent)
	if err != nil {
		return false
	}
	data, err := os.ReadFile(path)
	var cred permissionHookCredential
	return err == nil && json.Unmarshal(data, &cred) == nil && cred.NoClaudePrompts
}

// claudePromptHookInstalled reports whether the user settings carry our
// PermissionRequest hook.
func claudePromptHookInstalled() bool {
	path, err := approvalHookConfigPath(permissionSourceClaudeCode)
	if err != nil {
		return false
	}
	doc, existed, err := loadJSONDocumentIfExists(path)
	if err != nil || !existed {
		return false
	}
	hooks, _ := asObjectMap(doc["hooks"])
	return strings.Contains(compactJSON(hooks[claudePromptHookEvent]), permissionHookCommandMarker)
}

// claudePromptHookMissing reports a setup with approval hooks in the user
// settings that predates this hook, or lost it, without an opt-out.
func claudePromptHookMissing(agent AgentConfig) bool {
	return isClaudeCodeAgent(agent) && nativeApprovalGatesInstalled(agent) &&
		!claudePromptHookInstalled() && !claudePromptsOptedOut(agent)
}

// claudePromptRoute is the part of the approval readiness that decides whether
// and how long Preloop asks.
type claudePromptRoute struct {
	Enforced *bool `json:"enforced"`
	// Prompts is "ask", "rules", "auto" or "terminal", and empty on a server
	// that follows Enforced for these prompts.
	Prompts        string `json:"claude_code_prompts"`
	PromptsSource  string `json:"claude_code_prompts_source"`
	RouteName      string `json:"route_name"`
	RouteID        string `json:"route_id"`
	WorkflowName   string `json:"workflow_name"`
	WorkflowID     string `json:"workflow_id"`
	TimeoutSeconds int    `json:"timeout_seconds"`
	// IssueCodes says what the server found missing. Older servers name a
	// route they would create, so a name alone is not a route.
	IssueCodes []string `json:"issue_codes"`
}

// usable reports whether a route exists that can hold a prompt.
func (r claudePromptRoute) usable() bool {
	return firstNonEmptyString(r.RouteID, r.WorkflowID) != "" &&
		!slices.Contains(r.IssueCodes, "approval_route_missing") &&
		!slices.Contains(r.IssueCodes, "approval_unavailable")
}

// writeClaudePromptRoute says whether forwarded prompts will be asked, which
// route decides, how long it waits, and where to change that.
func writeClaudePromptRoute(out io.Writer, client *api.Client, baseURL, agentID string) {
	say := func(format string, args ...interface{}) {
		fmt.Fprintf(out, "  "+format+"\n", args...) //nolint:errcheck
	}
	base := strings.TrimRight(baseURL, "/")
	path := api.RESTPrefix + "/account/approval-readiness"
	settings := base + "/console/agents"
	if agentID != "" {
		path += "?agent_id=" + url.QueryEscape(agentID)
		settings += "/" + url.PathEscape(agentID) + "?tab=tools"
	}
	var route claudePromptRoute
	if client == nil || !client.IsAuthenticated() || client.Get(path, &route) != nil || route.Enforced == nil {
		say("The native approvals setting and the approval route could not be checked. Sign in with `preloop auth login` and run `preloop agents status \"Claude Code\"`.")
		return
	}
	decides := map[string]string{
		"agent":   "the setting on this agent decides",
		"account": "the account default decides",
	}[route.PromptsSource]
	if decides == "" {
		decides = "nothing is set, and asking is the default"
	}
	change := "\"Claude Code's own prompts\" at " + settings
	if route.Prompts == "terminal" {
		say("Not asked in Preloop: %s. The prompt stays in the terminal unless one of your rules requires approval. To be asked, change %s", decides, change)
		return
	}
	if route.Prompts == "" && !*route.Enforced {
		say("Not asked in Preloop: this server follows the native approvals setting, which is off. The prompt stays in the terminal unless one of your rules requires approval. Update the server, or turn native approvals on at %s", settings)
		return
	}
	if route.Prompts == "auto" {
		say("Approved automatically: %s. Nobody is asked, and each one is recorded in Preloop. A deny rule still refuses, and a rule that requires approval still asks a person. To be asked, change %s", decides, change)
		return
	}
	if !slices.Contains([]string{"", "ask", "rules"}, route.Prompts) {
		say("The setting in Preloop is %q, which this CLI does not know, so the prompt may stay in the terminal. Run `preloop update`. %s", route.Prompts, "Change "+change)
		return
	}
	name := firstNonEmptyString(route.RouteName, route.WorkflowName)
	id := firstNonEmptyString(route.RouteID, route.WorkflowID)
	if route.Prompts == "rules" {
		say("Your rules answer first: an allow rule you wrote, or an AI review on the approval route that approves, answers the prompt. Everything else asks a person.")
	}
	if !route.usable() {
		say("Not asked in Preloop: no approval route is set up, so the prompt stays in the terminal. Add one at %s/console/inbox/approval-routes?edit_workflow=new", base)
		return
	}
	timeout := route.TimeoutSeconds
	if timeout <= 0 {
		timeout = 300
	}
	window := approvalWaitDuration(timeout)
	if timeout >= 7200 && timeout%3600 == 0 {
		window = fmt.Sprintf("%d h", timeout/3600)
	}
	asked := "Asked in Preloop."
	if route.Prompts == "rules" {
		asked = "The rest is asked in Preloop."
	}
	say(asked+" Approval route: %s, timeout %s. After that the approval expires and Claude Code asks in the terminal.", firstNonEmptyString(name, id), window)
	if route.Prompts != "" {
		say("Why: %s. Change %s", decides, change)
	}
	if !*route.Enforced {
		say("Native approvals are off. That still approves other calls automatically and does not affect these prompts.")
	}
	say("Until then a background agent's prompt can be answered only in Preloop, not in the terminal.")
	say("Change the timeout at %s/console/inbox/approval-routes?edit_workflow=%s (12 hours = 43200 seconds). It applies to every approval on that route.", base, url.QueryEscape(id))
}

// printClaudePromptStatus is the `agents status` section for Claude Code's own
// prompts. It prints nothing when approval hooks are not installed.
func printClaudePromptStatus(out io.Writer, agent AgentConfig, client *api.Client, agentID string) {
	if !isClaudeCodeAgent(agent) || !nativeApprovalGatesInstalled(agent) {
		return
	}
	base := ""
	if client != nil {
		base = client.BaseURL()
	}
	if !claudePromptHookInstalled() {
		fmt.Fprintf(out, "Claude Code's own prompts: terminal only, PermissionRequest hook not installed. To also ask in Preloop, run:\n  %s\n", approvalsEnableCommand(agent)) //nolint:errcheck
		return
	}
	fmt.Fprintln(out, "Claude Code's own prompts: PermissionRequest hook installed") //nolint:errcheck
	writeClaudePromptRoute(out, client, base, agentID)
}

// printClaudePromptNotice says what the new hook does and what it switches
// off, at the moment it is installed.
func printClaudePromptNotice(out io.Writer, agent AgentConfig, client *api.Client, baseURL, agentID string) {
	if out == nil || !isClaudeCodeAgent(agent) || !claudePromptHookInstalled() {
		return
	}
	effect := "has no effect while this hook is installed"
	if value := strings.TrimSpace(os.Getenv(claudeSkipRemovalPromptEnv)); value != "" && value != "0" {
		effect = "is set here and stops working while this hook is installed: Claude Code asks about dangerous removals again"
	}
	fmt.Fprintf(out, "  The hook for Claude Code's own prompts is installed. %s %s. To keep these prompts in the terminal only: %s --no-claude-prompts\n", //nolint:errcheck
		claudeSkipRemovalPromptEnv, effect, approvalsEnableCommand(agent))
	writeClaudePromptRoute(out, client, baseURL, agentID)
}
