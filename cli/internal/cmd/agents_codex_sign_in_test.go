package cmd

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const (
	codexEndedSince = "2026-01-02T03:04:05+00:00"
	codexLoginID    = "00000000-0000-4000-8000-00000000000a"
)

// endServerLogin makes Preloop's copy one that only a sign-in restores.
func (f *codexPullFixture) endServerLogin(expiresMS int64) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.marker["credentials_status"] = "error"
	f.marker["expires"] = expiresMS
	f.marker["login_id"] = codexLoginID
	f.marker["sign_in_required_since"] = codexEndedSince
}

func (f *codexPullFixture) useLocalExpiry(at time.Time) {
	f.localAccess = codexTestJWT(f.t, map[string]interface{}{"exp": at.Unix()})
	f.authPath = f.writeAuth(codexPullLocalLastRefresh)
}

func codexTranscript(t *testing.T, source string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "rollout.jsonl")
	line, _ := json.Marshal(map[string]any{"type": "session_meta", "payload": map[string]any{"source": source}})
	if err := os.WriteFile(path, append(line, '\n'), 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

type codexSignInSeams struct {
	workers, browsers int
}

func stubCodexSignIn(t *testing.T, browser bool) *codexSignInSeams {
	t.Helper()
	for _, name := range []string{"PRELOOP_CONTROL_OWNED", "PRELOOP_FLOW_CREDENTIAL_REQUIRED", parentSessionEnvVar} {
		t.Setenv(name, "")
	}
	seams := &codexSignInSeams{}
	worker, login, has, pause := startCodexSignInWorker, runCodexBrowserSignIn, codexHostHasBrowser, codexSignInPollPause
	startCodexSignInWorker = func() error { seams.workers++; return nil }
	runCodexBrowserSignIn = func(context.Context) error { seams.browsers++; return nil }
	codexHostHasBrowser = func() bool { return browser }
	codexSignInPollPause = func(codexSignInAttempt) time.Duration { return time.Millisecond }
	t.Cleanup(func() {
		startCodexSignInWorker, runCodexBrowserSignIn, codexHostHasBrowser, codexSignInPollPause = worker, login, has, pause
	})
	return seams
}

func TestEndedServerLoginIsRepairedFromANewerLocalLogin(t *testing.T) {
	f := newCodexPullFixture(t)
	// The stamp says this login was sent already, so nothing looks new.
	f.endServerLogin((codexPullLocalExpSeconds - 86400) * 1000)
	state := f.saveState(codexPullLocalLastRefresh, codexPullLocalExpSeconds*1000, "")
	outcome, err := syncCodexOAuthCredentials(f.agent, state, false)
	if err != nil || outcome.Direction != codexOAuthDirectionPush || len(f.putBodies) != 1 {
		t.Fatalf("outcome %+v err %v puts %d", outcome, err, len(f.putBodies))
	}
	if f.reload().CodexOAuthSignInSince != "" {
		t.Fatal("a repaired login still asks for a person")
	}
}

func TestExpiredLocalLoginPullsWhateverTheStampSays(t *testing.T) {
	f := newCodexPullFixture(t)
	f.useLocalExpiry(time.Now().Add(-48 * time.Hour))
	state := f.saveState(codexPullLocalLastRefresh, codexPullServerExpSeconds*1000, "")
	outcome, err := syncCodexOAuthCredentials(f.agent, state, false)
	if err != nil || outcome.Direction != codexOAuthDirectionPull {
		t.Fatalf("outcome %+v err %v", outcome, err)
	}
}

func TestEndedOnBothSidesStartsOneBrowserPerLapse(t *testing.T) {
	f := newCodexPullFixture(t)
	seams := stubCodexSignIn(t, true)
	f.useLocalExpiry(time.Now().Add(-48 * time.Hour))
	f.endServerLogin(time.Now().Add(-48 * time.Hour).UnixMilli())
	state := f.saveState(codexPullLocalLastRefresh, 1, "")
	if _, err := syncCodexOAuthCredentials(f.agent, state, false); err != nil {
		t.Fatal(err)
	}
	if len(f.putBodies) != 0 || f.reload().CodexOAuthSignInSince != codexEndedSince {
		t.Fatalf("puts %d state %q", len(f.putBodies), f.reload().CodexOAuthSignInSince)
	}

	for _, source := range []string{"exec", "mcp", ""} {
		notice := codexSignInNotice(sessionHookEvent{TranscriptPath: codexTranscript(t, source)}, time.Second)
		if !strings.Contains(notice, "Run codex login, then") || seams.workers != 0 {
			t.Fatalf("source %q: %q, workers %d", source, notice, seams.workers)
		}
	}
	t.Setenv("PRELOOP_CONTROL_OWNED", "1")
	event := sessionHookEvent{TranscriptPath: codexTranscript(t, "cli")}
	codexSignInNotice(event, time.Second)
	if seams.workers != 0 {
		t.Fatal("a session controlled from elsewhere opened a browser")
	}
	t.Setenv("PRELOOP_CONTROL_OWNED", "")

	if notice := codexSignInNotice(event, time.Second); !strings.Contains(notice, "browser is opening") {
		t.Fatal(notice)
	}
	if notice := codexSignInNotice(event, time.Second); !strings.Contains(notice, "Finish the sign-in") {
		t.Fatal(notice)
	}
	// Abandoned: say how to do it by hand, and leave the browser alone.
	attempt, _ := readCodexSignIn()
	attempt.StartedAt = attempt.StartedAt.Add(-time.Hour)
	if err := writeCodexSignIn(attempt); err != nil {
		t.Fatal(err)
	}
	if notice := codexSignInNotice(event, time.Second); !strings.Contains(notice, "Run codex login, then") {
		t.Fatal(notice)
	}
	if seams.workers != 1 {
		t.Fatalf("workers = %d, want 1", seams.workers)
	}
	// A later lapse is a new failure.
	state = f.reload()
	state.CodexOAuthSignInSince = "2026-02-02T00:00:00+00:00"
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	codexSignInNotice(event, time.Second)
	if seams.workers != 2 {
		t.Fatalf("workers = %d, want 2", seams.workers)
	}
}

func TestBrowserSignInIsUploaded(t *testing.T) {
	f := newCodexPullFixture(t)
	seams := stubCodexSignIn(t, true)
	f.useLocalExpiry(time.Now().Add(-48 * time.Hour))
	f.endServerLogin(time.Now().Add(-48 * time.Hour).UnixMilli())
	f.saveState(codexPullLocalLastRefresh, 1, "")
	if err := writeCodexSignIn(codexSignInAttempt{LoginID: codexLoginID, Since: codexEndedSince, Browser: true}); err != nil {
		t.Fatal(err)
	}
	runCodexBrowserSignIn = func(context.Context) error {
		seams.browsers++
		f.localAccess = codexTestJWT(t, map[string]interface{}{"exp": codexPullLocalExpSeconds})
		f.writeAuth(time.Now().UTC().Format(time.RFC3339Nano))
		return nil
	}
	if err := runCodexSignInWorker(context.Background()); err != nil {
		t.Fatal(err)
	}
	if seams.browsers != 1 || len(f.putBodies) != 1 || f.reload().CodexOAuthSignInSince != "" {
		t.Fatalf("browsers %d puts %d", seams.browsers, len(f.putBodies))
	}
	if _, left := readCodexSignIn(); left {
		t.Fatal("a finished sign-in left its record")
	}
}

func TestHostWithoutABrowserShowsACodeAndPulls(t *testing.T) {
	f := newCodexPullFixture(t)
	seams := stubCodexSignIn(t, false)
	f.useLocalExpiry(time.Now().Add(-48 * time.Hour))
	f.endServerLogin(time.Now().Add(-48 * time.Hour).UnixMilli())
	state := f.saveState(codexPullLocalLastRefresh, 1, "")
	if _, err := syncCodexOAuthCredentials(f.agent, state, false); err != nil {
		t.Fatal(err)
	}
	checks := 0
	base := "/api/v1/account/subscriptions/logins/" + codexLoginID + "/sign-in"
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case base:
			_ = json.NewEncoder(w).Encode(map[string]any{
				"verification_url": "https://auth.example.com/codex/device", "user_code": "ABCD-12345",
				"interval": 5, "expires_at": time.Now().Add(15 * time.Minute), "handle": "opaque-handle",
			})
		case base + "/check":
			checks++
			if checks < 2 {
				_, _ = w.Write([]byte(`{"status":"pending"}`))
				return
			}
			f.mu.Lock()
			f.marker["credentials_status"], f.marker["sign_in_required_since"] = "active", nil
			f.marker["expires"] = codexPullServerExpSeconds * 1000
			f.mu.Unlock()
			_, _ = w.Write([]byte(`{"status":"done"}`))
		default:
			f.handle(w, r)
		}
	}))
	t.Cleanup(server.Close)
	t.Cleanup(setCodexSyncFlags(t, server.URL))

	event := sessionHookEvent{TranscriptPath: codexTranscript(t, "cli")}
	for range 2 {
		notice := codexSignInNotice(event, 2*time.Second)
		if !strings.Contains(notice, "https://auth.example.com/codex/device") || !strings.Contains(notice, "ABCD-12345") {
			t.Fatal(notice)
		}
	}
	if seams.workers != 1 || seams.browsers != 0 {
		t.Fatalf("workers %d browsers %d", seams.workers, seams.browsers)
	}
	if err := runCodexSignInWorker(context.Background()); err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(f.authPath)
	if err != nil {
		t.Fatal(err)
	}
	tokens, _ := readJSONDocument(t, data)["tokens"].(map[string]interface{})
	if checks != 2 || tokens["access_token"] != f.serverAccess || f.reload().CodexOAuthSignInSince != "" {
		t.Fatalf("checks %d, pulled %v", checks, tokens["access_token"] == f.serverAccess)
	}
}

func TestFailedWorkerStartFallsBackToTheCommand(t *testing.T) {
	f := newCodexPullFixture(t)
	stubCodexSignIn(t, true)
	state := f.saveState(codexPullLocalLastRefresh, 1, "")
	state.CodexOAuthSignInSince, state.CodexOAuthSignInLoginID = codexEndedSince, codexLoginID
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	startCodexSignInWorker = func() error { return errors.New("no process") }
	notice := codexSignInNotice(sessionHookEvent{TranscriptPath: codexTranscript(t, "cli")}, time.Second)
	if _, left := readCodexSignIn(); left || !strings.Contains(notice, "Run codex login, then") {
		t.Fatalf("%q, record left %v", notice, left)
	}
}

func TestKeeperHoldsCodexRunsUntilTheLoginIsRepaired(t *testing.T) {
	f := newCodexPullFixture(t)
	previousHints, previousInventory := runnerHarnessHints, runnerInventory
	runnerHarnessHints = &harnessRuntimeHints{}
	runnerInventory = newRunnerInventoryPublisher(func() harnessInventory { return harnessInventory{} })
	t.Cleanup(func() { runnerHarnessHints, runnerInventory, codexSignInHeld = previousHints, previousInventory, false })
	f.useLocalExpiry(time.Now().Add(-48 * time.Hour))
	f.endServerLogin(time.Now().Add(-48 * time.Hour).UnixMilli())
	f.saveState(codexPullLocalLastRefresh, 1, "")

	ctx, stop := context.WithCancel(context.Background())
	nudge, seen, ended := make(chan struct{}, 1), make(chan bool, 4), make(chan struct{})
	go func() {
		defer close(ended)
		keepCodexLogin(ctx, nudge, func(needed bool) { holdCodexRuns(needed); seen <- needed })
	}()
	if !<-seen {
		t.Fatal("the keeper did not notice the ended login")
	}
	if held, _ := runnerHarnessHints.snapshot(hostExecHarnessCodex); !held {
		t.Fatal("Codex runs are not held")
	}
	f.mu.Lock()
	f.marker["credentials_status"], f.marker["sign_in_required_since"] = "active", nil
	f.marker["expires"] = codexPullServerExpSeconds * 1000
	f.mu.Unlock()
	nudge <- struct{}{}
	if <-seen {
		t.Fatal("the keeper kept asking after the repair")
	}
	if held, _ := runnerHarnessHints.snapshot(hostExecHarnessCodex); held {
		t.Fatal("Codex runs stay held after the repair")
	}
	stop()
	<-ended
	// A run that failed as signed out is not cleared by the keeper.
	runnerHarnessHints.markSignedOut(hostExecHarnessCodex, true)
	holdCodexRuns(false)
	if held, _ := runnerHarnessHints.snapshot(hostExecHarnessCodex); !held {
		t.Fatal("the keeper cleared a mark it did not set")
	}
}

func TestHostWithoutALocalLoginLearnsThatASignInIsNeeded(t *testing.T) {
	f := newCodexPullFixture(t)
	seams := stubCodexSignIn(t, true)
	f.endServerLogin(time.Now().Add(-48 * time.Hour).UnixMilli())
	state := f.saveState(codexPullLocalLastRefresh, 1, "")
	if err := os.Remove(f.authPath); err != nil {
		t.Fatal(err)
	}
	if _, err := syncCodexOAuthCredentials(f.agent, state, false); err != nil {
		t.Fatal(err)
	}
	if f.reload().CodexOAuthSignInSince != codexEndedSince {
		t.Fatal("a host without a login did not notice")
	}
	// Codex's own browser sign-in would put a login on this host.
	codexSignInNotice(sessionHookEvent{TranscriptPath: codexTranscript(t, "cli")}, time.Second)
	if attempt, ok := readCodexSignIn(); seams.workers != 0 || (ok && attempt.Browser) {
		t.Fatal("a browser sign-in was started")
	}
	if _, err := os.Stat(f.authPath); !os.IsNotExist(err) || len(f.putBodies) != 0 || f.exportsServed != 0 {
		t.Fatal("a login was written or sent")
	}
}

// Preloop believes its expired copy is active until somebody asks for it. The
// prompt that finds out must say so, not the one after it.
func TestFirstPromptLearnsThatBothCopiesEnded(t *testing.T) {
	f := newCodexPullFixture(t)
	expired := time.Now().Add(-24 * time.Hour)
	f.useLocalExpiry(expired)
	f.marker["expires"] = expired.UnixMilli()
	f.exportStatus = http.StatusBadGateway
	f.onExport = func() {
		f.marker["credentials_status"] = "error"
		f.marker["login_id"] = codexLoginID
		f.marker["sign_in_required_since"] = codexEndedSince
	}
	// The last check was a moment ago, when the login still worked.
	state := f.saveState(codexPullLocalLastRefresh, expired.UnixMilli(), time.Now().UTC().Format(time.RFC3339Nano))
	if _, err := syncCodexOAuthCredentials(f.agent, state, false); err == nil {
		t.Fatal("the failed export was not reported")
	}
	if got := f.reload().CodexOAuthSignInSince; got != codexEndedSince {
		t.Fatalf("sign-in needed since %q", got)
	}
}

// Plain codex login is enough: the next prompt uploads it at once, also right
// after a failed check and with no second command.
func TestCodexLoginAloneRepairsTheNextPrompt(t *testing.T) {
	f := newCodexPullFixture(t)
	expired := time.Now().Add(-24 * time.Hour)
	f.useLocalExpiry(expired)
	f.endServerLogin(expired.UnixMilli())
	state := f.saveState(codexPullLocalLastRefresh, expired.UnixMilli(), time.Now().UTC().Format(time.RFC3339Nano))
	state.CodexOAuthSignInSince = codexEndedSince
	state.CodexOAuthSyncLastAttempt = time.Now().Add(-time.Second).UTC().Format(time.RFC3339Nano)
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	if _, err := syncCodexOAuthCredentials(f.agent, f.reload(), false); err != nil || len(f.requestLog()) != 0 {
		t.Fatalf("the pause after a failure was ignored: %v %v", err, f.requestLog())
	}

	f.localAccess = codexTestJWT(t, map[string]interface{}{"exp": time.Now().Add(240 * time.Hour).Unix()})
	f.writeAuth(time.Now().UTC().Format(time.RFC3339Nano))
	outcome, err := syncCodexOAuthCredentials(f.agent, f.reload(), false)
	if err != nil || outcome.Direction != codexOAuthDirectionPush || len(f.putBodies) != 1 {
		t.Fatalf("outcome %+v err %v puts %d", outcome, err, len(f.putBodies))
	}
	if f.reload().CodexOAuthSignInSince != "" {
		t.Fatal("the repaired login still asks for a person")
	}
}

// A sign-in in the console is picked up by the next prompt, not minutes later.
func TestConsoleSignInReachesTheNextPrompt(t *testing.T) {
	f := newCodexPullFixture(t)
	expired := time.Now().Add(-24 * time.Hour)
	f.useLocalExpiry(expired)
	state := f.saveState(codexPullLocalLastRefresh, expired.UnixMilli(), time.Now().UTC().Format(time.RFC3339Nano))
	state.CodexOAuthSignInSince = codexEndedSince
	outcome, err := syncCodexOAuthCredentials(f.agent, state, false)
	if err != nil || outcome.Direction != codexOAuthDirectionPull {
		t.Fatalf("outcome %+v err %v", outcome, err)
	}
}

// The lid closed four days after the sign-in. Preloop renewed meanwhile, and
// waking up only fetches that login: nothing is uploaded and nobody is asked.
func TestLaptopThatSleptPullsTheRenewedLogin(t *testing.T) {
	for _, days := range []int{3, 12} {
		t.Run(fmt.Sprintf("%d days", days), func(t *testing.T) {
			f := newCodexPullFixture(t)
			localExpiry := time.Now().AddDate(0, 0, 10-4-days)
			f.useLocalExpiry(localExpiry)
			state := f.saveState(codexPullLocalLastRefresh, localExpiry.UnixMilli(), time.Now().AddDate(0, 0, -days).UTC().Format(time.RFC3339Nano))
			outcome, err := syncCodexOAuthCredentials(f.agent, state, false)
			if err != nil || outcome.Direction != codexOAuthDirectionPull || len(f.putBodies) != 0 {
				t.Fatalf("outcome %+v err %v puts %d", outcome, err, len(f.putBodies))
			}
			if f.reload().CodexOAuthSignInSince != "" {
				t.Fatal("a person was asked")
			}
		})
	}
}

// codex login signs out first, so a local login that works is never replaced
// by a browser that opens on its own.
func TestWorkingLocalLoginOpensNoBrowser(t *testing.T) {
	f := newCodexPullFixture(t)
	seams := stubCodexSignIn(t, true)
	state := f.saveState(codexPullLocalLastRefresh, 1, "")
	state.CodexOAuthSignInSince, state.CodexOAuthSignInLoginID = codexEndedSince, codexLoginID
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	notice := codexSignInNotice(sessionHookEvent{TranscriptPath: codexTranscript(t, "cli")}, time.Second)
	if seams.workers != 0 || !strings.Contains(notice, "Run codex login") {
		t.Fatalf("workers %d notice %q", seams.workers, notice)
	}
}

// newCodexLogin is the state right after codex login: Preloop's copy ended, and
// a check failed a moment ago in another session.
func (f *codexPullFixture) newCodexLogin() {
	f.t.Helper()
	expired := time.Now().Add(-24 * time.Hour)
	f.endServerLogin(expired.UnixMilli())
	state := f.saveState(codexPullLocalLastRefresh, expired.UnixMilli(), time.Now().UTC().Format(time.RFC3339Nano))
	f.localAccess = codexTestJWT(f.t, map[string]interface{}{"exp": time.Now().Add(240 * time.Hour).Unix()})
	f.writeAuth(time.Now().UTC().Format(time.RFC3339Nano))
	// Ensure the simulated sign-in advances the file timestamp even on a
	// filesystem that records both writes in the same clock tick.
	rewritten := time.Unix(0, state.CodexOAuthSyncedAuthMtimeNS).Add(time.Second)
	if err := os.Chtimes(f.authPath, rewritten, rewritten); err != nil {
		f.t.Fatal(err)
	}
	state.CodexOAuthSyncLastAttempt = time.Now().Add(time.Second).UTC().Format(time.RFC3339Nano)
	if err := saveLocalEnrollmentState(state); err != nil {
		f.t.Fatal(err)
	}
}

// A slow model list used up the three seconds of one request, and the failure
// then kept every other session from trying for a minute.
func TestPromptUploadsANewLoginDespiteASlowAnswerAndAnEarlierFailure(t *testing.T) {
	f := newCodexPullFixture(t)
	f.newCodexLogin()
	f.listDelay = codexOAuthSyncAttemptTimeout + 500*time.Millisecond
	notice, finished := runSessionSubscriptionSync(permissionSourceCodexCLI, time.Now(), true)
	waitForCodexSignInTestSync(t, finished)
	if notice != "" {
		t.Fatalf("notice %q", notice)
	}
	if len(f.putBodies) != 1 || f.reload().CodexOAuthSignInSince != "" {
		t.Fatalf("uploads %d", len(f.putBodies))
	}
}

// When Preloop cannot be reached, the person hears that and is not told to
// sign in again: the login on this machine works.
func TestPromptSaysThatTheNewLoginWasNotSent(t *testing.T) {
	for name, stop := range map[string]func(*codexPullFixture) time.Time{
		"unreachable": func(f *codexPullFixture) time.Time { f.server.Close(); return time.Now() },
		"slow": func(f *codexPullFixture) time.Time {
			f.listDelay = 5 * time.Second
			return time.Now().Add(-(sessionSubscriptionSyncBudget - 1500*time.Millisecond))
		},
		"no time left": func(*codexPullFixture) time.Time { return time.Now().Add(-sessionSubscriptionSyncBudget) },
	} {
		t.Run(name, func(t *testing.T) {
			f := newCodexPullFixture(t)
			f.newCodexLogin()
			uploads, previous := 0, startCodexLoginUpload
			startCodexLoginUpload = func() error { uploads++; return nil }
			defer func() { startCodexLoginUpload = previous }()
			notice, finished := runSessionSubscriptionSync(permissionSourceCodexCLI, stop(f), true)
			waitForCodexSignInTestSync(t, finished)
			if notice != codexOAuthNotSentText || uploads != 1 {
				t.Fatalf("notice %q, uploads started %d", notice, uploads)
			}
		})
	}
}

// The upload that outlives the hook also ignores the pause after a failure.
func TestLateUploadFinishesTheSync(t *testing.T) {
	f := newCodexPullFixture(t)
	f.newCodexLogin()
	if err := runCodexLoginUpload(); err != nil || len(f.putBodies) != 1 {
		t.Fatalf("err %v uploads %d", err, len(f.putBodies))
	}
}

// A tool call does not wait for Preloop: it keeps the pause after a failure.
func TestToolCallKeepsThePauseAfterAFailure(t *testing.T) {
	f := newCodexPullFixture(t)
	f.newCodexLogin()
	maybeSyncSubscriptionOAuthFromHook(permissionSourceCodexCLI, false)
	if len(f.requestLog()) != 0 {
		t.Fatalf("requests %v", f.requestLog())
	}
}

// When only a person can restore the login, a stalled Preloop must leave time
// to say so and to start the sign-in.
func TestStalledCheckLeavesTimeForTheSignInNotice(t *testing.T) {
	f := newCodexPullFixture(t)
	expired := time.Now().Add(-24 * time.Hour)
	f.useLocalExpiry(expired)
	state := f.saveState(codexPullLocalLastRefresh, expired.UnixMilli(), time.Now().UTC().Format(time.RFC3339Nano))
	state.CodexOAuthSignInSince = codexEndedSince
	state.CodexOAuthSyncModelIDs = nil
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	f.listDelay = 20 * time.Second
	started := time.Now()
	_, finished := runSessionSubscriptionSync(permissionSourceCodexCLI, started, true)
	left := sessionSubscriptionSyncBudget - time.Since(started)
	waitForCodexSignInTestSync(t, finished)
	if left < codexSignInStartTimeout-time.Second {
		t.Fatalf("%s left for the notice", left)
	}
}

// The hook may return before its worker. Join it before restoring package
// globals or deleting the temporary enrollment used by the worker.
func waitForCodexSignInTestSync(t *testing.T, finished <-chan struct{}) {
	t.Helper()
	if finished != nil {
		<-finished
	}
}
