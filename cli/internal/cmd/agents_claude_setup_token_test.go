package cmd

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"os"
	"os/exec"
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
	f := newClaudeSubscriptionFixture(t)
	f.home.agent.RuntimeState = string(agentRuntimeStatePresent)
	real := newRealOnboardRun(t, f, []AgentConfig{f.home.agent}, testSelection("spend"), "", true)
	real.run.single = true
	real.run.base.ClaudeSetupToken = true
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
	if err := agentOnboardingSummaryError(outcomes); err != nil {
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
