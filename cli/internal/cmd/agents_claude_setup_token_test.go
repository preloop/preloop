package cmd

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const syntheticDedicatedToken = "sk-ant-oat01-only-for-the-fake-provider"

func TestClaudeSetupTokenCapturesNativeOutputWithoutPrintingIt(t *testing.T) {
	process := exec.Command(os.Args[0], "-test.run=^TestClaudeSetupTokenSubprocess$")
	process.Env = append(os.Environ(), "PRELOOP_TEST_FAKE_SETUP_TOKEN=1")
	payload, err := captureClaudeSetupToken(process, io.Discard)
	if err != nil {
		t.Fatal(err)
	}
	if payload["access"] != syntheticDedicatedToken || payload["setup_token"] != true || payload["refresh"] != nil {
		t.Fatal("captured credential shape is incorrect")
	}
	if expiry := time.UnixMilli(coerceEpochMillis(payload["expires"])); time.Until(expiry) < claudeSetupTokenYear-time.Minute ||
		time.Until(expiry) > claudeSetupTokenYear+time.Second {
		t.Fatal("captured token expiry does not match the setup-token lifetime")
	}
}

func TestClaudeSetupTokenUsesReportedExpiry(t *testing.T) {
	now := time.Now()
	output := []byte(fmt.Sprintf(`{"access_token":%q,"expires_in":120}`, syntheticDedicatedToken))
	payload, err := parseClaudeSetupToken(output, now)
	if err != nil || coerceEpochMillis(payload["expires"]) != now.Add(2*time.Minute).UnixMilli() {
		t.Fatal("expected the issuer's two-minute expiry")
	}
}

func TestClaudeSetupTokenWithOlderLifetimeOutput(t *testing.T) {
	now := time.Now()
	for _, tc := range []struct {
		banner string
		expiry any
	}{
		{"Your OAuth token", nil},
		{"Your OAuth token (valid for less than a day):", now.Add(24 * time.Hour).UnixMilli()},
	} {
		t.Run(tc.banner, func(t *testing.T) {
			payload, err := parseClaudeSetupToken([]byte(tc.banner+"\n"+syntheticDedicatedToken), now)
			if err != nil || payload["expires"] != tc.expiry {
				t.Fatal("unexpected expiry for the reported lifetime")
			}
		})
	}
}

func TestClaudeSetupTokenSubprocess(t *testing.T) {
	if os.Getenv("PRELOOP_TEST_FAKE_SETUP_TOKEN") != "1" {
		return
	}
	fmt.Fprintln(os.Stdout, "Your OAuth token (valid for 1 year):")
	// The production command keeps both streams on the same private capture.
	fmt.Fprintln(os.Stderr, syntheticDedicatedToken)
	os.Exit(0)
}

func TestOnboardClaudeSetupTokenUsesBrowserOnlyAfterApply(t *testing.T) {
	t.Run("writable", func(t *testing.T) { testOnboardClaudeSetupToken(t, false) })
	t.Run("manual", func(t *testing.T) { testOnboardClaudeSetupToken(t, true) })
}

func seedClaudeEnrollmentCredentialSource(t *testing.T, f onboardFixture, source string) {
	t.Helper()
	backup := filepath.Join(f.home.home, "settings.backup.json")
	mustWriteRecoveryFile(t, backup, "{}")
	if err := saveLocalEnrollmentState(&localEnrollmentState{
		AgentName: f.home.agent.Name, ConfigPath: f.home.agent.ConfigPath,
		BackupPath: backup, ClaudeOAuthCredentialSource: source,
	}); err != nil {
		t.Fatal(err)
	}
}

func testOnboardClaudeSetupToken(t *testing.T, manual bool) {
	t.Helper()
	f := newClaudeSubscriptionFixture(t)
	f.home.agent.RuntimeState = string(agentRuntimeStatePresent)
	seedClaudeEnrollmentCredentialSource(t, f, claudeOAuthSourceKeychain)
	real := newRealOnboardRun(t, f, []AgentConfig{f.home.agent}, testSelection("spend"), "later\n", true)
	real.run.single = true
	real.run.base.ClaudeSetupToken = true
	real.run.base.ForceManual = manual
	real.run.base.SkipLiveValidate = true
	real.run.base.LiveValidate = false
	previous := acquireClaudeSetupToken
	t.Cleanup(func() { acquireClaudeSetupToken = previous })
	calls := 0
	acquireClaudeSetupToken = func(context.Context, io.Reader, io.Writer) (map[string]interface{}, error) {
		calls++
		return parseClaudeSetupToken([]byte("Your OAuth token\n"+syntheticDedicatedToken), time.Now())
	}

	plan := real.run.plan()
	if calls != 0 || len(plan.Agents) != 1 || plan.Agents[0].Blocked != "" {
		t.Fatal("preview was blocked or started browser approval")
	}
	outcomes, _, _ := real.run.apply(plan)
	if manual {
		if len(outcomes) != 1 || outcomes[0].Status != agentOnboardingStatusWaiting {
			t.Fatal("wanted a pending manual setup")
		}
	} else if err := agentOnboardingSummaryError(outcomes); err != nil {
		t.Fatal(err)
	}
	if calls != 1 {
		t.Fatal("setup-token must run once during apply")
	}
	state, err := loadLocalEnrollmentState(f.home.agent)
	if err != nil || state.ClaudeOAuthCredentialSource != claudeOAuthSourceSetupToken {
		t.Fatal("dedicated token custody was not recorded locally")
	}
	settings, err := os.ReadFile(f.home.settings)
	if err != nil || bytes.Contains(settings, []byte(syntheticDedicatedToken)) ||
		strings.Contains(real.out.String(), syntheticDedicatedToken) || os.Getenv(claudeOAuthTokenEnvName) == syntheticDedicatedToken {
		t.Fatal("dedicated token appeared outside the credential upload")
	}
}

func TestReonboardClaudeTracksTheCredentialActuallyUsed(t *testing.T) {
	for _, status := range []string{"active", "error"} {
		t.Run(status, func(t *testing.T) {
			f := newClaudeSubscriptionFixture(t)
			f.home.agent.RuntimeState = string(agentRuntimeStatePresent)
			seedClaudeEnrollmentCredentialSource(t, f, claudeOAuthSourceSetupToken)
			const alias = "anthropic/claude-sonnet-4-5"
			f.rig.models = []map[string]interface{}{{
				"id": "example-subscription", "name": "Claude Sonnet", "provider_name": "anthropic",
				"model_identifier": "claude-sonnet-4-5", "has_api_key": true,
				"credential_type": anthropicClaudeCodeOAuthCredentialType, "credentials_secret_id": "example-secret",
				"credentials_status": status,
				"meta_data":          map[string]interface{}{"gateway": map[string]interface{}{"model_alias": alias, "enabled": true}},
			}}
			sel := testSelection("spend")
			sel.Model = alias
			real := newRealOnboardRun(t, f, []AgentConfig{f.home.agent}, sel, "\n", false)
			real.run.base.SkipLiveValidate = true
			if err := real.run.execute(); err != nil {
				t.Fatal(err)
			}
			state, err := loadLocalEnrollmentState(f.home.agent)
			if err != nil {
				t.Fatal(err)
			}
			want := claudeOAuthSourceSetupToken
			imports := 0
			for _, request := range f.rig.sent(http.MethodPut, "/ai-models/example-subscription") {
				if payload, ok := asObjectMap(request["credential_payload"]); ok {
					imports++
					if payload["access"] == nil || payload["refresh"] != nil {
						t.Fatal("native repair must upload only a fresh access token")
					}
				}
			}
			if status == "error" {
				want = claudeOAuthSourceFile
			}
			if state.ClaudeOAuthCredentialSource != want || (imports == 1) != (status == "error") {
				t.Fatalf("recorded credential source %q with %d uploads, want %q", state.ClaudeOAuthCredentialSource, imports, want)
			}
		})
	}
}

func TestClaudeSetupTokenShowsOnlyCompleteSignInURL(t *testing.T) {
	const authorization = "https://claude.com/cai/oauth/authorize?code=true&client_id=example-client&response_type=code&redirect_uri=https%3A%2F%2Fplatform.claude.com%2Foauth%2Fcode%2Fcallback&scope=user%3Ainference&code_challenge=example-challenge&code_challenge_method=S256&state=example-state"
	var captured, display bytes.Buffer
	sink := &claudeSetupTokenOutput{buffer: &captured, remaining: 4096, display: &display}
	_, _ = io.WriteString(sink, authorization[:100])
	if display.Len() != 0 {
		t.Fatal("printed an incomplete authorization URL")
	}
	_, _ = io.WriteString(sink, authorization[100:]+"&access_token=synthetic-private-value\n")
	_, _ = io.WriteString(sink, "Your OAuth token\n"+syntheticDedicatedToken+"\n")
	if !strings.Contains(display.String(), "https://claude.com/cai/oauth/authorize?") ||
		strings.Contains(display.String(), "synthetic-private-value") ||
		strings.Contains(display.String(), syntheticDedicatedToken) {
		t.Fatal("headless output must contain only the authorization URL")
	}
}

func TestClaudeSetupTokenWarnsBeforeExpiry(t *testing.T) {
	now := time.Now()
	state := &localEnrollmentState{
		ClaudeOAuthCredentialSource:      claudeOAuthSourceSetupToken,
		ClaudeOAuthSyncedServerExpiresMS: now.Add(48 * time.Hour).UnixMilli(),
	}
	if notice := claudeSetupTokenExpiryNotice(state, now); !strings.Contains(notice, "--setup-token") {
		t.Fatal("missing dedicated token renewal warning")
	}
	if notice := claudeSetupTokenExpiryNotice(state, now.Add(-14*24*time.Hour)); notice != "" {
		t.Fatal("warning appeared earlier than fourteen days before expiry")
	}
}

func TestClaudeSetupTokenUnknownExpiryWarnsByAge(t *testing.T) {
	now := time.Now()
	state := &localEnrollmentState{}
	recordClaudeCredentialSource(state, claudeOAuthSourceSetupToken, 0)
	var output bytes.Buffer
	printClaudeSetupTokenExpiry(&output, state)
	if !strings.Contains(output.String(), "expiry unknown") {
		t.Fatal("the setup result must show that expiry is unknown")
	}
	if notice := claudeSetupTokenExpiryNotice(state, now.Add(89*24*time.Hour)); notice != "" {
		t.Fatal("the age warning appeared too early")
	}
	notice := claudeSetupTokenExpiryNotice(state, now.Add(91*24*time.Hour))
	if !strings.Contains(notice, "days old (expiry unknown)") || !strings.Contains(notice, "--setup-token") {
		t.Fatal("the age warning must give the token age and renewal command")
	}
}
