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
	payload, err := captureClaudeSetupToken(process)
	if err != nil {
		t.Fatal(err)
	}
	if payload["access"] != syntheticDedicatedToken || payload["setup_token"] != true || payload["refresh"] != nil {
		t.Fatal("captured credential shape is incorrect")
	}
	if expiry := time.UnixMilli(coerceEpochMillis(payload["expires"])); time.Until(expiry) < claudeSetupTokenLifetime-time.Minute ||
		time.Until(expiry) > claudeSetupTokenLifetime {
		t.Fatal("captured token expiry does not match the setup-token lifetime")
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
