package cmd

import (
	"bytes"
	"errors"
	"fmt"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/spf13/cobra"
)

// Scenarios observed with native Claude Code against a loopback gateway.

func runClaudeToolHookEvent(t *testing.T, event string) {
	t.Helper()
	cmd := &cobra.Command{}
	cmd.Flags().Bool("after-tool", event != "PreToolUse", "")
	cmd.SetIn(strings.NewReader(`{"hook_event_name":"` + event + `","tool_name":"Bash"}`))
	cmd.SetOut(&bytes.Buffer{})
	if err := runClaudeSubscriptionToolHook(cmd, nil); err != nil {
		t.Fatal(err)
	}
}

// One tool call outlives the login. Claude Code renews only after the
// PostToolUse hook has returned, then retries its next model request. The
// detached watcher must publish the renewal while those retries run.
func TestClaudeScenarioSingleToolCallSpansExpiry(t *testing.T) {
	f := newClaudeSyncFixture(t)
	expires := time.Now().Add(2 * time.Second).UnixMilli()
	f.writeLocal(claudeSyncLocalAccess, claudeSyncLocalRefresh, expires)
	f.stampSynced(expires)
	f.marker["expires"] = expires
	f.marker["has_refresh_token"] = false
	var started []string
	startClaudeOAuthRenewalWorker = func(startedAt string) error {
		started = append(started, startedAt)
		return nil
	}

	runClaudeToolHookEvent(t, "PreToolUse") // login still valid for the tool
	time.Sleep(2500 * time.Millisecond)     // the tool runs past expiry
	runClaudeToolHookEvent(t, "PostToolUse")
	if len(f.puts) != 0 || len(started) != 1 {
		t.Fatalf("after-tool hook must start one watcher: puts=%d started=%d", len(f.puts), len(started))
	}
	renewed := time.Now().Add(8 * time.Hour).UnixMilli()
	go func() {
		time.Sleep(1500 * time.Millisecond) // native renewal after the hook returned
		f.writeLocal("sk-ant-oat01-synthetic-renewed", "sk-ant-ort01-synthetic-renewed", renewed)
	}()
	if err := runClaudeOAuthRenewalWorker(started[0]); err != nil {
		t.Fatal(err)
	}
	if len(f.puts) != 1 {
		t.Fatalf("watcher did not publish the renewal: %v", f.requestLog())
	}
	payload, _ := f.puts[0]["credential_payload"].(map[string]any)
	if payload["access"] != "sk-ant-oat01-synthetic-renewed" || payload["refresh"] != nil {
		t.Fatal("watcher must publish only the renewed access token")
	}
}

// Tool calls every few seconds across a native renewal ahead of expiry: the
// first pre-tool hook after the renewal publishes it, once.
func TestClaudeScenarioToolCadenceAcrossRenewal(t *testing.T) {
	f := newClaudeSyncFixture(t)
	expires := time.Now().Add(4 * time.Minute).UnixMilli()
	f.writeLocal(claudeSyncLocalAccess, claudeSyncLocalRefresh, expires)
	f.stampSynced(expires)
	f.marker["expires"] = expires
	f.marker["has_refresh_token"] = false
	startClaudeOAuthRenewalWorker = func(string) error { return nil }
	for i := 0; i < 6; i++ {
		if i == 3 {
			f.writeLocal("sk-ant-oat01-synthetic-renewed", "sk-ant-ort01-synthetic-renewed", time.Now().Add(8*time.Hour).UnixMilli())
		}
		runClaudeToolHookEvent(t, "PreToolUse")
		runClaudeToolHookEvent(t, "PostToolUse")
	}
	if len(f.puts) != 1 {
		t.Fatalf("want exactly one publish, got %d", len(f.puts))
	}
}

// Observed on macOS: a headless Claude Code started from an SSH session
// cannot write the login Keychain, so it saves the renewed login to
// ~/.claude/.credentials.json. The hooks must publish that renewal while
// the enrollment keeps the Keychain as its store.
func TestClaudeScenarioKeychainRenewalSavedToFile(t *testing.T) {
	f := newClaudeSyncFixture(t)
	expired := time.Now().Add(-time.Minute).UnixMilli()
	_ = os.Remove(f.credPath)
	f.stampSynced(expired)
	f.marker["expires"] = expired
	f.marker["has_refresh_token"] = false
	state := f.state()
	state.ClaudeOAuthCredentialSource = claudeOAuthSourceKeychain
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	for _, locked := range []bool{false, true} {
		readClaudeKeychainBlobForSync = func() (string, error) {
			if locked {
				return "", errors.New("User interaction is not allowed")
			}
			return claudeKeychainBlob(claudeSyncLocalAccess, claudeSyncLocalRefresh, expired), nil
		}
		renewed := time.Now().Add(8 * time.Hour).UnixMilli()
		if locked {
			renewed += 1000
		}
		access := fmt.Sprintf("sk-ant-oat01-synthetic-file-%v", locked)
		f.writeLocal(access, "sk-ant-ort01-synthetic-file", renewed)
		runClaudeToolHookEvent(t, "PreToolUse")
		payload := map[string]any{}
		if len(f.puts) > 0 {
			payload, _ = f.puts[len(f.puts)-1]["credential_payload"].(map[string]any)
		}
		if payload["access"] != access || payload["refresh"] != nil {
			t.Fatalf("locked=%v: renewal saved to the file was not published: %v", locked, f.requestLog())
		}
		if f.state().ClaudeOAuthCredentialSource != claudeOAuthSourceKeychain {
			t.Fatal("the enrolled store must stay the Keychain")
		}
	}
}

// The detached watcher keeps polling a locked Keychain and publishes a
// renewal that Claude saves to the credentials file after the hook returned.
func TestClaudeScenarioWatcherFollowsFileWhileKeychainLocked(t *testing.T) {
	f := newClaudeSyncFixture(t)
	expired := time.Now().Add(-time.Minute).UnixMilli()
	_ = os.Remove(f.credPath)
	f.stampSynced(expired)
	f.marker["expires"] = expired
	f.marker["has_refresh_token"] = false
	state := f.state()
	state.ClaudeOAuthCredentialSource = claudeOAuthSourceKeychain
	state.ClaudeOAuthWatchStartedAt = time.Now().UTC().Format(time.RFC3339Nano)
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	calls := 0
	readClaudeKeychainBlobForSync = func() (string, error) {
		calls++
		if calls == 1 {
			return claudeKeychainBlob(claudeSyncLocalAccess, claudeSyncLocalRefresh, expired), nil
		}
		return "", errors.New("User interaction is not allowed")
	}
	go func() {
		time.Sleep(2 * time.Second)
		f.writeLocal("sk-ant-oat01-synthetic-watched", "sk-ant-ort01-synthetic-watched", time.Now().Add(8*time.Hour).UnixMilli())
	}()
	if err := runClaudeOAuthRenewalWorker(state.ClaudeOAuthWatchStartedAt); err != nil {
		t.Fatal(err)
	}
	if len(f.puts) != 1 {
		t.Fatalf("watcher did not publish the file renewal: %v", f.requestLog())
	}
	payload, _ := f.puts[0]["credential_payload"].(map[string]any)
	if payload["access"] != "sk-ant-oat01-synthetic-watched" || payload["refresh"] != nil {
		t.Fatal("watcher must publish only the renewed access token")
	}
	if f.state().ClaudeOAuthCredentialSource != claudeOAuthSourceKeychain {
		t.Fatal("the enrolled store must stay the Keychain")
	}
}
