package cmd

import (
	"bytes"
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
