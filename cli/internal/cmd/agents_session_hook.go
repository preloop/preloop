package cmd

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/config"
	"github.com/preloop/preloop/cli/internal/version"
)

// Session lineage and spawn-time id handoff for hook-governed agents (#1045).
//
// A conductor that starts workers with `claude -p ... &` knows a pid and
// nothing else. This hook runs at SessionStart and on the first
// UserPromptSubmit and:
//
//   - registers the run with Preloop, naming the session that spawned it
//     (PRELOOP_PARENT_SESSION_ID, inherited through the shell), so the
//     default send_note scope reaches it;
//   - exports PRELOOP_PARENT_SESSION_ID=<this run's id> through
//     CLAUDE_ENV_FILE, so whatever this run spawns records it as parent;
//   - writes ~/.preloop/sessions/<external_session_id>.json with the
//     runtime session id, for a spawner that chose the id (claude
//     --session-id) or can read it from the transcript name;
//   - prints `preloop runtime_session_id=<id>` once to stderr in
//     non-interactive mode;
//   - sends the first prompt once, so the server can set a redacted title.
//
// Everything here is best effort. A failure is logged to stderr and the hook
// exits 0: lineage is a convenience, and it must never block a session.

// agentSessionStartPath is the backend endpoint the hook registers with.
const agentSessionStartPath = api.RESTPrefix + "/agents/session-start"

// parentSessionEnvVar carries the runtime session id of the spawning run.
const parentSessionEnvVar = "PRELOOP_PARENT_SESSION_ID"
const sessionAliasEnvVar = "PRELOOP_SESSION_ALIAS"
const currentSessionEnvVar = "PRELOOP_CURRENT_SESSION_ID"

// sessionHookHTTPTimeout bounds the one request the hook makes.
const sessionHookHTTPTimeout = 5 * time.Second

// sessionHookTimeoutSeconds is the host-side timeout written into settings.
const sessionHookTimeoutSeconds = 10

// sessionHookEvents are the Claude Code events wired to the session hook.
var sessionHookEvents = []string{"SessionStart", "UserPromptSubmit"}

var sessionFileIDPattern = regexp.MustCompile(`^[A-Za-z0-9_.:\-]{1,200}$`)

var agentsSessionHookCmd = &cobra.Command{
	Use:    "session",
	Short:  "Record session lineage and the runtime session id (SessionStart hook)",
	Hidden: true,
	Args:   cobra.NoArgs,
	RunE:   runAgentsSessionHook,
}

func init() {
	agentsPermissionHookCmd.AddCommand(agentsSessionHookCmd)
	agentsSessionHookCmd.Flags().String("source", permissionSourceClaudeCode, "agent source, e.g. claude_code")
}

type sessionHookEvent struct {
	HookEventName  string `json:"hook_event_name"`
	SessionID      string `json:"session_id"`
	ConversationID string `json:"conversation_id"`
	Cwd            string `json:"cwd"`
	Prompt         string `json:"prompt"`
	TranscriptPath string `json:"transcript_path"`
}

type sessionStartRequest struct {
	SpawnTicket     string `json:"spawn_ticket,omitempty"`
	ControlOwned    bool   `json:"control_owned"`
	SessionID       string `json:"session_id"`
	Source          string `json:"source,omitempty"`
	Cwd             string `json:"cwd,omitempty"`
	ParentSessionID string `json:"parent_session_id,omitempty"`
	FirstPrompt     string `json:"first_prompt,omitempty"`
	Alias           string `json:"alias,omitempty"`
	// Repository is the repository identity observed from cwd, so answers
	// to questions asked in this repository can be delivered here.
	Repository *repositoryIdentity `json:"repository,omitempty"`
}

type sessionStartResponse struct {
	RuntimeSessionID string `json:"runtime_session_id"`
	ParentSessionID  string `json:"parent_session_id"`
	StartedAt        string `json:"started_at"`
	Alias            string `json:"alias"`
	// HumanItemAnswers is the rendered text of the answers to this user's
	// questions from this repository that no session picked up yet. The
	// backend sends it only when there are some.
	HumanItemAnswers string `json:"human_item_answers"`
}

// sessionHandoffFile is ~/.preloop/sessions/<external_session_id>.json.
type sessionHandoffFile struct {
	RuntimeSessionID  string `json:"runtime_session_id"`
	ExternalSessionID string `json:"external_session_id"`
	ParentSessionID   string `json:"parent_session_id,omitempty"`
	StartedAt         string `json:"started_at,omitempty"`
	AgentKind         string `json:"agent_kind"`
	Cwd               string `json:"cwd,omitempty"`
	Alias             string `json:"alias,omitempty"`
	TitleSent         bool   `json:"title_sent,omitempty"`
}

func sessionHandoffDir() (string, error) {
	base, err := config.GetConfigDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(base, "sessions"), nil
}

func sessionHandoffPath(externalID string) (string, error) {
	if !sessionFileIDPattern.MatchString(externalID) || strings.Contains(externalID, "..") {
		return "", fmt.Errorf("unusable session id")
	}
	dir, err := sessionHandoffDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(dir, externalID+".json"), nil
}

func readSessionHandoff(externalID string) (sessionHandoffFile, bool) {
	path, err := sessionHandoffPath(externalID)
	if err != nil {
		return sessionHandoffFile{}, false
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return sessionHandoffFile{}, false
	}
	var file sessionHandoffFile
	if json.Unmarshal(raw, &file) != nil {
		return sessionHandoffFile{}, false
	}
	return file, true
}

func writeSessionHandoff(file sessionHandoffFile) error {
	path, err := sessionHandoffPath(file.ExternalSessionID)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	raw, err := json.MarshalIndent(file, "", "  ")
	if err != nil {
		return err
	}
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, append(raw, '\n'), 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// sessionHookNonInteractive reports whether the harness runs headless
// (`claude -p` sets CLAUDE_CODE_ENTRYPOINT=sdk-cli; Codex exec has no TTY).
func sessionHookNonInteractive() bool {
	switch strings.TrimSpace(os.Getenv("CLAUDE_CODE_ENTRYPOINT")) {
	case "sdk-cli", "sdk-ts", "sdk-py":
		return true
	}
	return false
}

// appendClaudeEnvExport exports the run's own id to its child processes.
// Claude Code sources CLAUDE_ENV_FILE before every Bash command it runs.
func appendClaudeEnvExport(runtimeSessionID string, externalIDs ...string) error {
	path := strings.TrimSpace(os.Getenv("CLAUDE_ENV_FILE"))
	if path == "" {
		return nil
	}
	if !sessionFileIDPattern.MatchString(runtimeSessionID) {
		return fmt.Errorf("unusable runtime session id")
	}
	f, err := os.OpenFile(path, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	defer f.Close() //nolint:errcheck
	if len(externalIDs) > 0 && sessionFileIDPattern.MatchString(externalIDs[0]) {
		if _, err := fmt.Fprintf(f, "export PRELOOP_CURRENT_SESSION_ID=%s\n", externalIDs[0]); err != nil {
			return err
		}
	}
	_, err = fmt.Fprintf(f, "export %s=%s\n", parentSessionEnvVar, runtimeSessionID)
	return err
}

func postSessionStart(cred permissionHookCredential, req sessionStartRequest) (sessionStartResponse, error) {
	body, err := json.Marshal(req)
	if err != nil {
		return sessionStartResponse{}, err
	}
	url := strings.TrimRight(cred.BaseURL, "/") + agentSessionStartPath
	httpReq, err := http.NewRequest(http.MethodPost, url, bytes.NewReader(body))
	if err != nil {
		return sessionStartResponse{}, err
	}
	httpReq.Header.Set("Content-Type", "application/json")
	httpReq.Header.Set("Accept", "application/json")
	version.SetClientIdentityHeaders(httpReq.Header)
	httpReq.Header.Set("Authorization", "Bearer "+cred.Token)
	resp, err := (&http.Client{Timeout: sessionHookHTTPTimeout}).Do(httpReq)
	if err != nil {
		return sessionStartResponse{}, err
	}
	defer resp.Body.Close() //nolint:errcheck
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 64*1024))
	if err != nil {
		return sessionStartResponse{}, err
	}
	if resp.StatusCode == http.StatusUpgradeRequired && req.Source == permissionSourceClaudeCode {
		return sessionStartResponse{}, errClaudeOAuthVersionMismatch
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return sessionStartResponse{}, fmt.Errorf("API error (status %d)", resp.StatusCode)
	}
	var decoded sessionStartResponse
	if err := json.Unmarshal(raw, &decoded); err != nil {
		return sessionStartResponse{}, err
	}
	if decoded.RuntimeSessionID == "" {
		return sessionStartResponse{}, fmt.Errorf("response carried no runtime_session_id")
	}
	return decoded, nil
}

func runAgentsSessionHook(cmd *cobra.Command, _ []string) error {
	started := time.Now()
	errOut := cmd.ErrOrStderr()
	source := normalizePermissionSource(mustFlagString(cmd, "source"))
	if source == "" {
		source = permissionSourceClaudeCode
	}
	if source == permissionSourceClaudeCode && isCursorHostInvokingClaudeHook() {
		return nil
	}
	raw, err := io.ReadAll(io.LimitReader(cmd.InOrStdin(), 1<<20))
	if err != nil {
		fmt.Fprintf(errOut, "preloop session hook: %v\n", err)
		return nil
	}
	var event sessionHookEvent
	if json.Unmarshal(raw, &event) != nil {
		return nil
	}
	if source == permissionSourceCursor && event.HookEventName == "" {
		event.HookEventName = "sessionStart"
		if strings.TrimSpace(event.Prompt) != "" {
			event.HookEventName = "beforeSubmitPrompt"
		}
	}
	if event.SessionID == "" {
		event.SessionID = hookEventSessionID(raw)
	}
	if strings.TrimSpace(event.SessionID) == "" {
		return nil
	}
	externalID := strings.TrimSpace(hookEventSessionID(raw))
	if !sessionFileIDPattern.MatchString(externalID) {
		return nil
	}
	// The local subscription login may have rotated while no session ran.
	// Reconcile before the first model call (the host waits for this hook),
	// but after registration and notes, inside what is left of the budget.
	// Best effort: never touches stdout or the hook result.
	isPrompt := strings.EqualFold(event.HookEventName, "UserPromptSubmit") || strings.EqualFold(event.HookEventName, "beforeSubmitPrompt")
	if !isPrompt {
		// A session start in a sandbox is when its project is in use: ask a
		// running runner for a fresh discovery report. One small write.
		nudgeRunnerDiscovery()
	}
	var additionalContext, compatibilityNotice string
	if !sessionHookRegisterOnly(cmd) {
		defer func() {
			notice := runSessionSubscriptionSync(source, started, isPrompt)
			if remaining := sessionSubscriptionSyncBudget - time.Since(started); notice == "" &&
				source == permissionSourceCodexCLI && remaining >= time.Second {
				notice = codexSignInNotice(event, remaining)
			}
			if compatibilityNotice != "" {
				notice = compatibilityNotice
			}
			writeSessionHookOutput(cmd.OutOrStdout(), event.HookEventName, additionalContext, notice)
		}()
	}
	existing, haveFile := readSessionHandoff(externalID)
	// Only the first UserPromptSubmit carries the title; later prompts cost
	// one stat. A prompt with no text is ignored too.
	hasPrompt := strings.TrimSpace(event.Prompt) != ""
	needsRegistration := !isPrompt || (hasPrompt && !(haveFile && existing.TitleSent))
	carriesNotes := !sessionHookRegisterOnly(cmd) && sessionEventCarriesNotes(source, event.HookEventName)
	if isPrompt && !needsRegistration && !carriesNotes {
		return nil
	}

	cred, credErr := resolvePermissionHookCredential(source)
	if credErr != nil {
		return nil
	}
	sessionRepo := sessionRepository(event.Cwd, isPrompt)
	registered := false
	itemAnswers := ""
	if needsRegistration {
		req := sessionStartRequest{
			SpawnTicket:     os.Getenv(spawnTicketEnvVar),
			ControlOwned:    os.Getenv("PRELOOP_CONTROL_OWNED") == "1",
			SessionID:       externalID,
			Source:          source,
			Cwd:             strings.TrimSpace(event.Cwd),
			ParentSessionID: strings.TrimSpace(os.Getenv(parentSessionEnvVar)),
			Alias:           strings.TrimSpace(os.Getenv(sessionAliasEnvVar)),
			Repository:      sessionRepo,
		}
		if isPrompt {
			req.FirstPrompt = event.Prompt
		}
		resp, err := postSessionStart(cred, req)
		if err != nil {
			if errors.Is(err, errClaudeOAuthVersionMismatch) {
				compatibilityNotice = err.Error()
			}
			fmt.Fprintf(errOut, "preloop session hook: could not register the session: %v\n", err)
		} else {
			registered = true
			itemAnswers = resp.HumanItemAnswers
			file := sessionHandoffFile{
				RuntimeSessionID:  resp.RuntimeSessionID,
				ExternalSessionID: externalID,
				ParentSessionID:   resp.ParentSessionID,
				StartedAt:         resp.StartedAt,
				AgentKind:         source,
				Cwd:               req.Cwd,
				Alias:             resp.Alias,
				TitleSent:         isPrompt || (haveFile && existing.TitleSent),
			}
			if err := writeSessionHandoff(file); err != nil {
				fmt.Fprintf(errOut, "preloop session hook: could not write the session file: %v\n", err)
			}
			if !isPrompt {
				resetStopBlocks(externalID)
				if resp.Alias != "" && (!haveFile || existing.Alias != resp.Alias) {
					fmt.Fprintf(errOut, "preloop session_alias=%s\n", resp.Alias)
				}
				if err := appendClaudeEnvExport(resp.RuntimeSessionID, externalID); err != nil {
					fmt.Fprintf(errOut, "preloop session hook: could not export %s: %v\n", parentSessionEnvVar, err)
				}
				if sessionHookNonInteractive() && !(haveFile && existing.RuntimeSessionID == resp.RuntimeSessionID) {
					fmt.Fprintf(errOut, "preloop runtime_session_id=%s\n", resp.RuntimeSessionID)
				}
			}
		}
	}
	// Notes ride the same event. At SessionStart a note sent before the run
	// started reaches the model before its first tool call. Every
	// UserPromptSubmit claims too: for an idle terminal session the
	// operator's next prompt is the only point a note can arrive, so it rides
	// that prompt as additional context.
	// The permission-hook fallback registers lineage only. Claiming notes
	// here would mark them delivered before SessionStart and write a second
	// JSON document onto the permission decision's stdout.
	if carriesNotes && (isPrompt || registered) {
		noteEvent := noteEventSessionStart
		if isPrompt {
			noteEvent = noteEventUserPromptSubmit
		}
		additionalContext = claimNotesForHookInRepo(cred, externalID, noteEvent, sessionRepo)
	}
	// Answers to this user's questions ride the registration response. They
	// reach the model the way notes do; the notes pull may carry the same
	// answers, and each is shown once.
	if carriesNotes {
		additionalContext = mergeHumanItemAnswers(additionalContext, itemAnswers)
	}
	if !isPrompt && source == permissionSourceClaudeCode && !sessionHookRegisterOnly(cmd) {
		if warning := askBridgeSessionWarning(); warning != "" {
			fmt.Fprintln(errOut, warning) //nolint:errcheck
			if compatibilityNotice == "" {
				// Shown to the person, not the model.
				compatibilityNotice = warning
			}
		}
	}
	return nil
}

var humanItemAnswerBlock = regexp.MustCompile(`(?s)<preloop-answer\b.*?</preloop-answer>`)

// humanItemAckHint is added when an answer text does not already say how to
// acknowledge it. The backend's text names the item id itself.
const humanItemAckHint = "When you have taken an answer into account, run `preloop needs ack <id>` " +
	"with the item id from that answer (`preloop needs` lists them)."

// mergeHumanItemAnswers appends the session-start answers to the notes
// context, leaving out every answer the notes text already carries.
func mergeHumanItemAnswers(notes, answers string) string {
	answers = strings.TrimSpace(answers)
	if answers == "" {
		return notes
	}
	blocks := humanItemAnswerBlock.FindAllString(answers, -1)
	if len(blocks) == 0 {
		blocks = []string{answers}
	}
	fresh := make([]string, 0, len(blocks))
	for _, block := range blocks {
		if !strings.Contains(notes, block) {
			fresh = append(fresh, block)
		}
	}
	if len(fresh) == 0 {
		return notes
	}
	text := strings.Join(fresh, "\n\n")
	if !strings.Contains(text, "preloop needs ack") {
		text += "\n\n" + humanItemAckHint
	}
	if notes == "" {
		return text
	}
	return notes + "\n\n" + text
}

// sessionRepository resolves the repository only at session start; a prompt
// must not pay for a git call.
func sessionRepository(cwd string, isPrompt bool) *repositoryIdentity {
	if isPrompt {
		return nil
	}
	return resolveRepositoryIdentity(cwd)
}

func sessionHookRegisterOnly(cmd *cobra.Command) bool {
	flag := cmd.Flags().Lookup("register-only")
	if flag == nil {
		return false
	}
	value, err := cmd.Flags().GetBool("register-only")
	return err == nil && value
}

// Register on the first permission event as well for hosts which do not emit
// a SessionStart event. The handoff makes subsequent tool calls local reads.
func registerSpawnFromPermissionHook(source string, raw []byte) {
	if os.Getenv(sessionAliasEnvVar) == "" && os.Getenv(parentSessionEnvVar) == "" {
		return
	}
	externalID := hookEventSessionID(raw)
	if externalID == "" {
		return
	}
	file, exists := readSessionHandoff(externalID)
	if exists && (os.Getenv(sessionAliasEnvVar) == "" || file.Alias != "") {
		return
	}
	event := sessionHookEvent{HookEventName: "SessionStart", SessionID: externalID, Cwd: hookEventFieldFromRaw(raw, "cwd")}
	payload, err := json.Marshal(event)
	if err != nil {
		return
	}
	command := &cobra.Command{}
	command.Flags().String("source", source, "")
	command.Flags().Bool("register-only", true, "")
	command.SetIn(bytes.NewReader(payload))
	command.SetOut(io.Discard)
	command.SetErr(os.Stderr)
	_ = runAgentsSessionHook(command, nil)
}

// writeSessionAdditionalContext emits the harness JSON that puts a pending
// note into the model's context at SessionStart or UserPromptSubmit. Both
// events accept hookSpecificOutput.additionalContext; the event name must
// match the event that fired.
func sessionEventCarriesNotes(source, event string) bool {
	switch source {
	case permissionSourceClaudeCode, permissionSourceCodexCLI:
		return strings.EqualFold(event, "SessionStart") || strings.EqualFold(event, "UserPromptSubmit")
	case permissionSourceCursor:
		return strings.EqualFold(event, "sessionStart")
	default:
		return false
	}
}

func writeSessionAdditionalContext(out io.Writer, hookEventName, text string) {
	writeSessionHookOutput(out, hookEventName, text, "")
}

func writeSessionHookOutput(out io.Writer, hookEventName, text, notice string) {
	if text == "" && notice == "" {
		return
	}
	if hookEventName == "sessionStart" {
		data, err := json.Marshal(map[string]string{"additional_context": text})
		if err == nil {
			fmt.Fprintln(out, string(data))
		} //nolint:errcheck
		return
	}
	name := "SessionStart"
	if strings.EqualFold(strings.TrimSpace(hookEventName), "UserPromptSubmit") {
		name = "UserPromptSubmit"
	}
	payload := map[string]interface{}{}
	if text != "" {
		payload["hookSpecificOutput"] = map[string]interface{}{
			"hookEventName":     name,
			"additionalContext": text,
		}
	}
	if notice != "" {
		payload["systemMessage"] = notice
		if name == "UserPromptSubmit" && notice == errClaudeOAuthVersionMismatch.Error() {
			payload["continue"] = false
			payload["stopReason"] = notice
		}
	}
	data, err := json.Marshal(payload)
	if err != nil {
		return
	}
	fmt.Fprintln(out, string(data)) //nolint:errcheck
}

// sessionSubscriptionSyncBudget is the share of the 10 s host timeout the
// session hook may spend, end to end, before it must exit.
const sessionSubscriptionSyncBudget = 8 * time.Second

// sessionSubscriptionSyncMax caps the sync itself on the session path.
const sessionSubscriptionSyncMax = 4 * time.Second

// sessionSubscriptionSyncs counts running syncs, including one whose hook
// stopped waiting. The hook process exits without it; tests wait for it before
// they restore what a sync reads.
var sessionSubscriptionSyncs sync.WaitGroup

// runSessionSubscriptionSync runs the subscription sync with a deadline of
// whatever remains of the session hook budget (at most
// sessionSubscriptionSyncMax, unless a new Codex login waits). When the
// deadline passes the hook returns and the next hook retries; every write the
// sync makes is atomic, and an unsaved stamp only means the next pass
// reconciles again.
func runSessionSubscriptionSync(source string, started time.Time, prompt bool) (notice string) {
	defer func() {
		if notice == codexOAuthNotSentText {
			_ = startCodexLoginUpload()
		}
	}()
	budget := sessionSubscriptionSyncBudget - time.Since(started)
	// This prompt fails unless Preloop gets the new Codex login: a slow answer is
	// then worth all the time the hook has. A login that only a person restores
	// keeps the cap, so that time is left to say so and start the sign-in.
	codexPending, codexUnsent := false, false
	if source == permissionSourceCodexCLI {
		codexPending, codexUnsent = codexLoginPending()
	}
	late := ""
	if codexUnsent {
		late = codexOAuthNotSentText
	}
	if budget > sessionSubscriptionSyncMax && !codexUnsent {
		budget = sessionSubscriptionSyncMax
	}
	if budget < time.Second {
		return late
	}
	ctx, cancel := context.WithTimeout(context.Background(), budget)
	defer cancel()
	done := make(chan string, 1)
	var sent atomic.Bool
	sessionSubscriptionSyncs.Go(func() {
		var notice string
		if codexPending {
			notice = syncCodexOAuthBeforePrompt(budget, codexUnsent)
			sent.Store(notice == "")
		} else {
			notice = maybeSyncSubscriptionOAuthFromHook(source, prompt)
		}
		if !prompt && ctx.Err() == nil && os.Getenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED") != "1" {
			switch {
			case source == permissionSourceClaudeCode && os.Getenv("PRELOOP_CLAUDE_RECOVERY_ACTIVE") == "":
				if agent, state, ok := claudeEnrollmentForHook(); ok && claudePinSyncAllowed(state, notice, time.Now()) {
					syncClaudeReleasePins(ctx, agent, state)
				}
			case source == permissionSourceCodexCLI:
				if agent, state, ok := codexEnrollmentForPermissionHook(); ok {
					syncCodexReleaseModel(ctx, agent, state)
				}
			}
		}
		done <- notice
	})
	select {
	case notice := <-done:
		return notice
	case <-ctx.Done():
		if sent.Load() {
			return ""
		}
		return late
	}
}
