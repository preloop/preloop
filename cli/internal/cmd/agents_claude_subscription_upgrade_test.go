package cmd

import (
	"bytes"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/version"
	"github.com/spf13/cobra"
)

func expiredClaudeSyncFixture(t *testing.T, hasRefresh bool) (*claudeSyncFixture, int64) {
	t.Helper()
	f := newClaudeSyncFixture(t)
	expired := time.Now().Add(-time.Minute).UnixMilli()
	f.writeLocal(claudeSyncLocalAccess, claudeSyncLocalRefresh, expired)
	f.stampSynced(expired)
	f.marker["expires"] = expired
	f.marker["has_refresh_token"] = hasRefresh
	return f, expired
}

func TestClaudeLegacyEnrollmentRepairsHooksBeforeNextPrompt(t *testing.T) {
	f, _ := expiredClaudeSyncFixture(t, false)
	// rc.7 recorded the managed route but installed no hooks by default.
	if err := os.WriteFile(f.agent.ConfigPath, []byte(`{"env":{"ANTHROPIC_BASE_URL":"https://example.com/api/v1/anthropic"}}`), 0o600); err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 2; i++ {
		_ = f.state() // The first command to load the existing enrollment repairs it.
	}
	settings, err := os.ReadFile(f.agent.ConfigPath)
	if err != nil {
		t.Fatal(err)
	}
	for _, event := range []string{"SessionStart", "UserPromptSubmit", "PreToolUse"} {
		if bytes.Count(settings, []byte(`"`+event+`"`)) != 1 {
			t.Fatalf("legacy enrollment needs one %s hook", event)
		}
	}
	f.writeLocal("sk-ant-oat01-synthetic-rotated", claudeSyncLocalRefresh, time.Now().Add(8*time.Hour).UnixMilli())
	cmd := &cobra.Command{}
	cmd.Flags().String("source", permissionSourceClaudeCode, "")
	cmd.SetIn(strings.NewReader(`{"hook_event_name":"UserPromptSubmit","session_id":"fixture-session"}`))
	cmd.SetOut(&bytes.Buffer{})
	if err := runAgentsSessionHook(cmd, nil); err != nil {
		t.Fatal(err)
	}
	if len(f.puts) != 1 {
		t.Fatal("the first prompt did not sync the renewed login")
	}
}

func TestClaudeSlowNativeRenewalSyncsOnSamePrompt(t *testing.T) {
	f, _ := expiredClaudeSyncFixture(t, false)
	done := make(chan struct{})
	go func() {
		defer close(done)
		time.Sleep(1500 * time.Millisecond)
		f.writeLocal("sk-ant-oat01-synthetic-rotated", claudeSyncLocalRefresh, time.Now().Add(8*time.Hour).UnixMilli())
	}()
	maybeSyncClaudeOAuthFromHook(true)
	<-done
	if len(f.puts) != 1 {
		t.Fatal("the prompt returned before the native renewal synced")
	}
}

func TestClaudeSimultaneousEqualExpiryDropsLegacyRefresh(t *testing.T) {
	f, _ := expiredClaudeSyncFixture(t, true)
	expiry := time.Now().Add(8 * time.Hour).Truncate(time.Second).UnixMilli()
	f.marker["expires"] = expiry
	f.writeLocal("sk-ant-oat01-synthetic-rotated", claudeSyncLocalRefresh, expiry)
	outcome, err := syncClaudeOAuthCredentials(f.agent, nil, false)
	if err != nil || len(f.puts) != 1 || f.exportsTaken != 0 {
		t.Fatal("expected one access-only update and no export for equal-expiry copies")
	}
	if outcome.Conflict {
		t.Fatal("the sync must not report that the local copy had a later expiry")
	}
	payload, _ := f.puts[0]["credential_payload"].(map[string]any)
	if payload["access"] != "sk-ant-oat01-synthetic-rotated" || payload["refresh"] != nil {
		t.Fatal("equal-expiry sync must ask the server to discard its legacy refresh grant")
	}
}

func TestClaudePostUpdateSetupRepairsLegacyHooksWithoutApproval(t *testing.T) {
	f := newClaudeSyncFixture(t)
	settings := []byte(`{"env":{"ANTHROPIC_BASE_URL":"https://example.com/api/v1/anthropic"},"hooks":{"PreToolUse":[{"hooks":[{"type":"command","command":"example-user-hook"}]}]}}`)
	if err := os.WriteFile(f.agent.ConfigPath, settings, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := repairUpdatedClaudeEnrollment(&cobra.Command{}); err != nil {
		t.Fatal(err)
	}
	doc, err := loadJSONDocument(f.agent.ConfigPath)
	if err != nil {
		t.Fatal(err)
	}
	preTool := compactJSON(lookupValue(doc, "hooks", "PreToolUse"))
	if !strings.Contains(preTool, claudeSubscriptionToolHookMarker) ||
		!strings.Contains(preTool, "example-user-hook") || nativeApprovalGatesInstalled(f.agent) {
		t.Fatal("automatic repair needs to retain user hooks while leaving approvals off")
	}
	for _, event := range []string{"PostToolUse", "PostToolUseFailure"} {
		if !strings.Contains(compactJSON(lookupValue(doc, "hooks", event)), claudeSubscriptionToolHookMarker+" --after-tool") {
			t.Fatalf("automatic repair did not install the %s subscription hook", event)
		}
	}
}

func TestClaudeSubscriptionSyncWorksOutsideEnrollmentVersionRange(t *testing.T) {
	f, expiry := expiredClaudeSyncFixture(t, true)
	oldVersion := version.Version
	version.Version = "1.1.0-rc.7"
	t.Cleanup(func() { version.Version = oldVersion })
	if err := checkInstanceCompatibility(f.server.URL); err == nil || !strings.Contains(err.Error(), "outside this instance's supported range") {
		t.Fatal("the instance should still refuse this CLI for gated operations")
	}
	f.marker["expires"] = expiry + int64(3600000)
	if notice := maybeSyncClaudeOAuthFromHook(true); notice != "" || f.exportsTaken != 1 || len(f.puts) != 1 {
		t.Fatal("the older CLI must be able to pull and acknowledge a newer login")
	}
	f.marker["expires"] = expiry + int64(3600000)
	f.marker["has_refresh_token"] = false
	f.writeLocal("sk-ant-oat01-synthetic-next", claudeSyncLocalRefresh, expiry+int64(7200000))
	if notice := maybeSyncClaudeOAuthFromHook(true); notice != "" || len(f.puts) != 2 {
		t.Fatal("the older CLI must also be able to push a locally renewed login")
	}
}

func TestFreshClaudeApprovalOptOutKeepsSubscriptionSyncHooks(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	f.home.agent.RuntimeState = string(agentRuntimeStatePresent)
	sel, _, err := onboardSelectionFromFlags(selectionFlagsCommand(t, "--no-approvals", "--no-runner", "--no-report-extensions"), nil)
	if err != nil {
		t.Fatal(err)
	}
	real := newRealOnboardRun(t, f, []AgentConfig{f.home.agent}, sel, strings.Repeat("\n", 8), false)
	real.run.single = true
	real.run.base.SkipLiveValidate = true
	real.run.base.LiveValidate = false
	if err := real.run.execute(); err != nil {
		t.Fatal(err)
	}
	doc, err := loadJSONDocument(f.home.settings)
	if err != nil {
		t.Fatal(err)
	}
	for _, event := range append([]string{"SessionStart", "UserPromptSubmit"}, claudeSubscriptionToolHookEvents...) {
		if len(asArrayValue(lookupValue(doc, "hooks", event))) != 1 {
			t.Fatalf("subscription sync needs one %s hook", event)
		}
	}
	if nativeApprovalGatesInstalled(f.home.agent) {
		t.Fatal("approval opt-out must leave approval hooks off")
	}
}

func TestClaudeLegacyEnrollmentFilenameWaitsForNativeRenewal(t *testing.T) {
	f, expiry := expiredClaudeSyncFixture(t, false)
	current, err := localEnrollmentStatePath(f.agent.Name, f.agent.ConfigPath)
	if err != nil {
		t.Fatal(err)
	}
	legacy, err := legacyLocalEnrollmentStatePath(f.agent)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(current, legacy); err != nil {
		t.Fatal(err)
	}
	local := &claudeOAuthCredential{ExpiresAtMS: expiry}
	readClaudeKeychainBlobForSync = func() (string, error) {
		return claudeKeychainBlob("sk-ant-oat01-synthetic-rotated", claudeSyncLocalRefresh, expiry+3_600_000), nil
	}
	rotated := waitForClaudeNativeRotation(f.state(), claudeOAuthLocalBundle{
		Credential: local, Source: claudeOAuthSourceKeychain,
	}, time.Second)
	if rotated.Credential == nil || rotated.Credential.ExpiresAtMS <= expiry {
		t.Fatal("a legacy state filename must keep the renewal wait active")
	}
}
