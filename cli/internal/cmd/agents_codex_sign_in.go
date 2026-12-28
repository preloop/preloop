package cmd

// Restore a Codex login that only a person can restore, in one step.
//
// Preloop reports on the rotation marker when its copy of the ChatGPT login
// ended. The sync first tries to repair that from this machine's own login.
// When neither copy works, the next session a person opens in Codex says so
// and starts the sign-in: Codex's own browser sign-in, or a code to enter on
// OpenAI's page when this host has no browser. A detached worker then brings
// both copies onto the new login.
//
// One lapse starts one browser. Flow runs, exec runs and sessions that Preloop
// controls from elsewhere have nobody in front of them and never start one.

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/config"
)

const (
	codexSignInFile         = "codex-sign-in.json"
	codexSignInExpiredText  = "Codex sign-in expired."
	codexSignInManualText   = "Run codex login, then send your prompt again."
	codexSignInBrowserWait  = 10 * time.Minute
	codexSignInStartTimeout = 4 * time.Second
	codexLoginKeepInterval  = time.Minute
	codexOAuthUploadTimeout = 30 * time.Second
)

// codexSignInAttempt is ~/.preloop/codex-sign-in.json: the one sign-in
// started for the current lapse. The handle is opaque and carries no token.
type codexSignInAttempt struct {
	LoginID         string    `json:"login_id"`
	Since           string    `json:"since"`
	Browser         bool      `json:"browser"`
	StartedAt       time.Time `json:"started_at"`
	VerificationURL string    `json:"verification_url,omitempty"`
	UserCode        string    `json:"user_code,omitempty"`
	Interval        int       `json:"interval,omitempty"`
	ExpiresAt       time.Time `json:"expires_at,omitempty"`
	Handle          string    `json:"handle,omitempty"`
}

func init() {
	agentsCmd.AddCommand(&cobra.Command{
		Use:              "codex-sign-in",
		Hidden:           true,
		Args:             cobra.NoArgs,
		PersistentPreRun: func(cmd *cobra.Command, _ []string) { initializeCommandSelection(cmd) },
		RunE: func(cmd *cobra.Command, _ []string) error {
			return runCodexSignInWorker(cmd.Context())
		},
	}, &cobra.Command{
		Use:              "codex-login-upload",
		Hidden:           true,
		Args:             cobra.NoArgs,
		PersistentPreRun: func(cmd *cobra.Command, _ []string) { initializeCommandSelection(cmd) },
		RunE: func(*cobra.Command, []string) error {
			return runCodexLoginUpload()
		},
	})
}

// These seams keep tests away from browsers, OpenAI and detached processes.
var (
	startCodexSignInWorker = func() error { return startCodexWorker("codex-sign-in") }
	startCodexLoginUpload  = func() error { return startCodexWorker("codex-login-upload") }
	runCodexBrowserSignIn  = defaultRunCodexBrowserSignIn
	codexHostHasBrowser    = defaultCodexHostHasBrowser
	codexSignInPollPause   = func(attempt codexSignInAttempt) time.Duration {
		return time.Duration(max(attempt.Interval, 1)) * time.Second
	}
)

func defaultCodexHostHasBrowser() bool {
	if isSSHSession() {
		return false
	}
	if runtime.GOOS == "linux" {
		return os.Getenv("DISPLAY") != "" || os.Getenv("WAYLAND_DISPLAY") != ""
	}
	return true
}

// codexSessionHasPerson reports whether somebody opened this session at this
// machine. Codex writes how it was started on the transcript's first line.
// Anything unknown counts as nobody.
func codexSessionHasPerson(transcriptPath string) bool {
	if os.Getenv("PRELOOP_CONTROL_OWNED") == "1" || os.Getenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED") == "1" ||
		strings.TrimSpace(os.Getenv(parentSessionEnvVar)) != "" || strings.TrimSpace(transcriptPath) == "" {
		return false
	}
	file, err := os.Open(transcriptPath)
	if err != nil {
		return false
	}
	defer file.Close() //nolint:errcheck
	line, err := bufio.NewReader(io.LimitReader(file, 1<<20)).ReadBytes('\n')
	if err != nil && !errors.Is(err, io.EOF) {
		return false
	}
	var meta struct {
		Type    string `json:"type"`
		Payload struct {
			Source any `json:"source"`
		} `json:"payload"`
	}
	if json.Unmarshal(line, &meta) != nil || meta.Type != "session_meta" {
		return false
	}
	return meta.Payload.Source == "cli" || meta.Payload.Source == "vscode"
}

func codexSignInPath() (string, error) {
	dir, err := config.GetConfigDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(dir, codexSignInFile), nil
}

func readCodexSignIn() (codexSignInAttempt, bool) {
	var attempt codexSignInAttempt
	path, err := codexSignInPath()
	if err != nil {
		return attempt, false
	}
	data, err := os.ReadFile(path)
	if err != nil || json.Unmarshal(data, &attempt) != nil {
		return attempt, false
	}
	return attempt, true
}

func writeCodexSignIn(attempt codexSignInAttempt) error {
	path, err := codexSignInPath()
	if err != nil {
		return err
	}
	data, err := json.Marshal(attempt)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	return writeFileAtomically(path, data, 0o600, ".codex-sign-in-*.json")
}

func removeCodexSignIn() {
	if path, err := codexSignInPath(); err == nil {
		_ = os.Remove(path)
	}
}

// codexSignInNotice tells the person that the login ended and starts the
// sign-in for this lapse. It returns "" while the login works.
func codexSignInNotice(event sessionHookEvent, budget time.Duration) string {
	if os.Getenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED") == "1" {
		return ""
	}
	_, state, ok := codexEnrollmentForPermissionHook()
	if !ok || state.CodexOAuthSignInSince == "" {
		return ""
	}
	manual := codexSignInExpiredText + " " + codexSignInManualText
	if !codexSessionHasPerson(event.TranscriptPath) {
		return manual
	}
	path, err := codexSignInPath()
	if err != nil {
		return manual
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return manual
	}
	release, busy, err := tryOrgBootstrapLock(path + ".lock")
	if err != nil || busy {
		return manual
	}
	defer release()
	attempt, started := readCodexSignIn()
	started = started && attempt.LoginID == state.CodexOAuthSignInLoginID && attempt.Since == state.CodexOAuthSignInSince
	now := time.Now().UTC()
	switch {
	case started && attempt.Browser:
		if now.Sub(attempt.StartedAt) < codexSignInBrowserWait {
			return codexSignInExpiredText + " Finish the sign-in in your browser, then send your prompt again."
		}
		return manual
	case started && now.Before(attempt.ExpiresAt):
		return codexSignInCodeText(attempt)
	}
	bundle := evaluateCodexOAuthLocalBundle(state, true)
	if bundle.Credential != nil && bundle.Credential.ExpiresAtMS > now.UnixMilli() {
		// codex login signs out first. A local login that still works is not
		// thrown away without asking.
		return manual
	}
	attempt = codexSignInAttempt{LoginID: state.CodexOAuthSignInLoginID, Since: state.CodexOAuthSignInSince, StartedAt: now}
	// Codex's own sign-in stores a login on this machine. A host that keeps
	// none uses the code, which only renews Preloop's copy.
	if codexHostHasBrowser() && bundle.Credential != nil {
		// Recorded first: a second session must not open a second browser.
		attempt.Browser = true
		if writeCodexSignIn(attempt) != nil {
			return manual
		}
		if startCodexSignInWorker() != nil {
			removeCodexSignIn()
			return manual
		}
		return codexSignInExpiredText + " Your browser is opening so you can sign in again. Then send your prompt again."
	}
	if attempt.LoginID == "" || requestCodexSignInCode(&attempt, budget) != nil || writeCodexSignIn(attempt) != nil {
		return manual
	}
	if startCodexSignInWorker() != nil {
		removeCodexSignIn()
		return manual
	}
	return codexSignInCodeText(attempt)
}

func codexSignInCodeText(attempt codexSignInAttempt) string {
	return fmt.Sprintf(
		"%s Open %s and enter the code %s. Then send your prompt again.",
		codexSignInExpiredText, attempt.VerificationURL, attempt.UserCode,
	)
}

func codexSignInEndpoint(loginID string) string {
	return api.RESTPrefix + "/account/subscriptions/logins/" + url.PathEscape(loginID) + "/sign-in"
}

func requestCodexSignInCode(attempt *codexSignInAttempt, budget time.Duration) error {
	client, err := newCodexOAuthSyncClient()
	if err != nil {
		return err
	}
	if client == nil || !client.IsAuthenticated() {
		return errors.New("run preloop login")
	}
	client.SetTimeout(min(budget, codexSignInStartTimeout))
	if err := client.Post(codexSignInEndpoint(attempt.LoginID), nil, attempt); err != nil {
		return err
	}
	if attempt.UserCode == "" || attempt.Handle == "" || attempt.VerificationURL == "" {
		return errors.New("the server returned no code")
	}
	return nil
}

// startCodexWorker runs one hidden agents command that outlives the hook.
func startCodexWorker(command string) error {
	executable, err := os.Executable()
	if err != nil {
		return err
	}
	args := []string{"agents", command}
	if cfgFile != "" {
		args = append(args, "--config", cfgFile)
	}
	child := exec.Command(executable, args...) //nolint:gosec
	child.SysProcAttr = pluginHookDetachAttr()
	child.Env = os.Environ()
	for key, value := range map[string]string{
		config.EnvToken: FlagToken, config.EnvURL: FlagURL,
		config.EnvProfile: FlagProfile, config.EnvAccount: FlagAccount,
	} {
		if value != "" {
			child.Env = append(child.Env, key+"="+value)
		}
	}
	if err := child.Start(); err != nil {
		return err
	}
	return child.Process.Release()
}

// defaultRunCodexBrowserSignIn runs Codex's own sign-in, which opens the
// browser and stores the login where Codex keeps it on this machine.
func defaultRunCodexBrowserSignIn(ctx context.Context) error {
	binary, err := lookupHostExecBinary("codex")
	if err != nil {
		return err
	}
	return exec.CommandContext(ctx, binary, "login").Run() //nolint:gosec
}

// runCodexSignInWorker waits for the person and then syncs both copies: a
// browser sign-in is pushed to Preloop, a code sign-in is pulled from it.
func runCodexSignInWorker(ctx context.Context) error {
	attempt, ok := readCodexSignIn()
	if !ok {
		return nil
	}
	if ctx == nil {
		ctx = context.Background()
	}
	agent, state, ok := codexEnrollmentForPermissionHook()
	if !ok {
		return nil
	}
	if attempt.Browser {
		ctx, cancel := context.WithTimeout(ctx, codexSignInBrowserWait)
		defer cancel()
		if err := runCodexBrowserSignIn(ctx); err != nil {
			return fmt.Errorf("codex sign-in did not finish: %w", err)
		}
	} else if err := waitForCodexSignInCode(ctx, attempt); err != nil {
		return err
	}
	// The hook may have saved other stamps while the person signed in.
	if latest, err := loadLocalEnrollmentState(agent); err == nil {
		state = latest
	}
	soleHolder := !attempt.Browser && evaluateCodexOAuthLocalBundle(state, true).Credential == nil
	if soleHolder {
		state.CodexOAuthServerCheckedAt = ""
	}
	if _, err := syncCodexOAuthCredentials(agent, state, !soleHolder); err != nil {
		return err
	}
	removeCodexSignIn()
	return nil
}

// runCodexLoginUpload finishes a sync the prompt hook had no time left for.
// Codex retries a failed request for several seconds, so the same prompt can
// still succeed.
func runCodexLoginUpload() error {
	agent, state, ok := codexEnrollmentForPermissionHook()
	if !ok {
		return nil
	}
	_, err := syncCodexOAuthCredentialsWith(agent, state, codexOAuthSyncOptions{
		beforePrompt: true, timeout: codexOAuthUploadTimeout,
	})
	return err
}

func waitForCodexSignInCode(ctx context.Context, attempt codexSignInAttempt) error {
	client, err := newCodexOAuthSyncClient()
	if err != nil {
		return err
	}
	if client == nil {
		return errors.New("run preloop login")
	}
	for time.Now().Before(attempt.ExpiresAt) {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(codexSignInPollPause(attempt)):
		}
		var answer struct {
			Status string `json:"status"`
		}
		err := client.Post(codexSignInEndpoint(attempt.LoginID)+"/check", map[string]string{"handle": attempt.Handle}, &answer)
		if err == nil && answer.Status == "done" {
			return nil
		}
		if api.IsStatus(err, 409) || api.IsStatus(err, 404) || api.IsStatus(err, 403) {
			return err
		}
	}
	return errors.New("the sign-in code expired")
}

// keepCodexLogin syncs the login once a minute for as long as a service runs,
// so a laptop that wakes up repairs itself before anybody opens Codex. The
// sync throttles its own requests. after sees whether a person is needed.
func keepCodexLogin(ctx context.Context, nudge <-chan struct{}, after func(signInNeeded bool)) {
	ticker := time.NewTicker(codexLoginKeepInterval)
	defer ticker.Stop()
	lastFailure := ""
	pass := func(force bool) {
		defer func() {
			if recovered := recover(); recovered != nil {
				logCodexOAuthSyncFailure(fmt.Errorf("internal error: %v", recovered))
			}
		}()
		agent, state, ok := codexEnrollmentForPermissionHook()
		if !ok {
			return
		}
		if force {
			state.CodexOAuthServerCheckedAt = ""
		}
		failure := ""
		if _, err := syncCodexOAuthCredentialsWith(agent, state, codexOAuthSyncOptions{timeout: codexOAuthKeeperTimeout}); err != nil {
			failure = err.Error()
			// Offline for hours is one line, not one per minute.
			if failure != lastFailure {
				logCodexOAuthSyncFailure(err)
			}
		}
		lastFailure = failure
		if after != nil {
			after(state.CodexOAuthSignInSince != "")
		}
	}
	pass(false)
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			pass(false)
		case <-nudge:
			pass(true)
		}
	}
}

// codexLoginNudge asks the runner's keeper to look again after a failed run.
var codexLoginNudge = make(chan struct{}, 1)

func nudgeCodexLogin() {
	select {
	case codexLoginNudge <- struct{}{}:
	default:
	}
}

// codexSignInHeld remembers that the keeper, and not a run, marked the
// harness signed out, so only the keeper's own mark is cleared by it.
var codexSignInHeld bool

// holdCodexRuns reports Codex as signed out while a person is needed. Preloop
// then queues Codex runs with that reason and starts them after the repair.
func holdCodexRuns(signInNeeded bool) {
	switch {
	case signInNeeded:
		codexSignInHeld = true
		noteHarnessSignedOut(hostExecHarnessCodex)
	case codexSignInHeld:
		codexSignInHeld = false
		runnerHarnessHints.markSignedOut(hostExecHarnessCodex, false)
		runnerInventory.invalidate()
	}
}
