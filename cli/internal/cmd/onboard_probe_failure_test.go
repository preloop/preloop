package cmd

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
)

func finishFailedDeferredProbe(result deferredLiveValidationResult) {
	finishDeferredProbe(result, deferredProbeFailure(result))
}

func skipProbeBackoff(t *testing.T) {
	t.Helper()
	previous := liveValidationSleep
	liveValidationSleep = func(time.Duration) {}
	t.Cleanup(func() { liveValidationSleep = previous })
}

// Whatever made the test request fail, an onboarding that did not get an
// answer leaves the agent on the configuration that worked before.
func TestAnyFailedProbeRestoresThePreviousConfiguration(t *testing.T) {
	for _, tc := range []struct {
		name, body, cause, fix string
		status                 int
	}{
		{"throttled", `{"type":"error","error":{"type":"rate_limit_error","message":"Slow down."}}`, "limiting requests right now", "wait a few minutes", 429},
		{"billing", `{"type":"error","error":{"type":"billing_error","message":"Insufficient Balance"}}`, "out of credit or quota", "add credit or quota at the model provider", 402},
		{"provider down", `{"type":"error","error":{"type":"api_error","message":"Upstream unavailable."}}`, "Upstream unavailable", "wait a few minutes", 503},
		{"unknown model", `{"type":"error","error":{"type":"not_found_error","message":"Requested model not found."}}`, "Requested model not found", "choose a model your Preloop account has", 404},
		{"refused", `{"detail":"test route refused"}`, "test route refused", "check the provider credentials Claude Code uses", 403},
	} {
		t.Run(tc.name, func(t *testing.T) {
			skipProbeBackoff(t)
			f := newClaudeSubscriptionFixture(t)
			f.rig.probeStatus, f.rig.probeBody = tc.status, tc.body
			setStdinTerminal(t, true)
			before, err := os.ReadFile(f.home.settings)
			if err != nil {
				t.Fatal(err)
			}
			out, err := runOnboardFixture(t, f, managedEnrollmentOptions{NoAgentControl: true}, "\n\ny\n\n")
			if err == nil {
				t.Fatalf("a failed test request was reported as success:\n%s", out)
			}
			if after, readErr := os.ReadFile(f.home.settings); readErr != nil || !bytes.Equal(before, after) {
				t.Fatal("the previous configuration was not restored")
			}
			message := err.Error()
			if !strings.Contains(message, tc.cause) || !strings.Contains(message, tc.fix) || !strings.Contains(message, `re-run: preloop agents onboard "Claude Code"`) {
				t.Fatalf("message lacks the cause or the next step: %s", message)
			}
			if strings.Contains(message, `{"`) || strings.Contains(message, "API error (") {
				t.Fatalf("raw error shown to a person: %s", message)
			}
			if strings.Contains(out, "✓ Onboarded") {
				t.Fatalf("success claimed:\n%s", out)
			}
			if !strings.Contains(out, "Keep the Preloop configuration anyway?") {
				t.Fatalf("the person was not asked:\n%s", out)
			}
		})
	}
}

func TestFailedProbeConfigurationIsKeptOnlyWhenChosen(t *testing.T) {
	for _, tc := range []struct {
		name  string
		opts  managedEnrollmentOptions
		typed string
		kept  bool
		asked bool
	}{
		{"answered yes", managedEnrollmentOptions{NoAgentControl: true}, "\n\ny\ny\n", true, true},
		{"answered no", managedEnrollmentOptions{NoAgentControl: true}, "\n\ny\nn\n", false, true},
		{"flag", managedEnrollmentOptions{NoAgentControl: true, KeepOnFailure: true}, "\n\ny\n", true, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := newClaudeSubscriptionFixture(t)
			f.rig.probeStatus, f.rig.probeBody = http.StatusForbidden, `{"detail":"test route refused"}`
			setStdinTerminal(t, true)
			before, _ := os.ReadFile(f.home.settings)
			out, err := runOnboardFixture(t, f, tc.opts, tc.typed)
			after, _ := os.ReadFile(f.home.settings)
			if kept := !bytes.Equal(before, after); kept != tc.kept || (err == nil) != tc.kept {
				t.Fatalf("kept=%t err=%v\n%s", kept, err, out)
			}
			if asked := strings.Contains(out, "Keep the Preloop configuration anyway?"); asked != tc.asked {
				t.Fatalf("asked=%t\n%s", asked, out)
			}
			if tc.kept && (strings.Contains(out, "✓ Onboarded") || !strings.Contains(out, "Onboarding incomplete") || !strings.Contains(out, "--live")) {
				t.Fatalf("a kept configuration must read as incomplete and say how to check it:\n%s", out)
			}
			if tc.kept {
				sent := f.rig.sent(http.MethodPost, "/validate")
				if len(sent) == 0 || sent[len(sent)-1]["status"] != "validation_failed" {
					t.Fatalf("console status: %v", sent)
				}
				result, _ := sent[len(sent)-1]["validation_result"].(map[string]interface{})
				if result[liveValidationKeptKey] != true {
					t.Fatalf("the choice was not recorded: %v", result)
				}
			}
		})
	}
}

// Without a terminal nobody can answer, so the safe default applies.
func TestUnattendedFailedProbeRestoresWithoutAsking(t *testing.T) {
	for _, opts := range []managedEnrollmentOptions{{AutoApprove: true}, {SkipConfirmation: true}, {}} {
		var out bytes.Buffer
		setStdinTerminal(t, opts.AutoApprove || opts.SkipConfirmation)
		if keepAfterFailedProbe(AgentConfig{Name: "Pi"}, opts, errors.New("refused"), strings.NewReader("y\n"), &out) || out.Len() != 0 {
			t.Fatalf("opts %+v: %q", opts, out.String())
		}
	}
}

func TestDeferredProbeAsksBeforeUndoing(t *testing.T) {
	for _, keep := range []bool{true, false} {
		var finished error
		agent := AgentConfig{Name: "Codex CLI", deferredProbe: &enrollmentProbeTransaction{
			keep:   func(error) bool { return keep },
			finish: func(failure error) { finished = failure },
		}}
		result := deferredLiveValidationResult{Agent: agent, Err: context.DeadlineExceeded, Outcome: &managedLiveValidationOutcome{
			Attempted: true, ValidationResult: map[string]interface{}{"live_validation_status": "timeout"},
		}}
		finishFailedDeferredProbe(result)
		if (finished == nil) != keep || liveValidationGatewayRolledBack(result.Outcome.ValidationResult) == keep {
			t.Fatalf("keep=%t finished=%v result=%v", keep, finished, result.Outcome.ValidationResult)
		}
		outcomes := []agentOnboardingOutcome{{Agent: agent, Status: agentOnboardingStatusOnboarded}}
		applyLiveValidationOutcomesToSummary(outcomes, []deferredLiveValidationResult{result})
		want, command := agentOnboardingStatusFailed, `preloop agents onboard "Codex CLI"`
		if keep {
			want, command = agentOnboardingStatusPartial, `preloop agents validate "Codex CLI" --live`
		}
		if outcomes[0].Status != want || !strings.Contains(outcomes[0].Reason, command) {
			t.Fatalf("keep=%t outcome=%+v", keep, outcomes[0])
		}
	}
}

func TestLiveValidationFixNamesTheRightSignIn(t *testing.T) {
	err := &api.APIError{StatusCode: 401, Body: `{"detail":"Model credentials could not be refreshed: invalid_grant"}`}
	if got := liveValidationFix("Codex CLI", err); !strings.Contains(got, "codex login") {
		t.Fatal(got)
	}
	if got := liveValidationFix("Claude Code", err); !strings.Contains(got, "claude auth login") {
		t.Fatal(got)
	}
}

// A refresh that got no answer or waits for Claude Code is a 503: the sign-in
// itself is fine, so the advice must not be to replace it.
func TestLiveValidationFixKeepsAWorkingSignIn(t *testing.T) {
	for _, tc := range []struct{ detail, want string }{
		{"Model credentials could not be refreshed. The provider refresh failed; retry later. Your enrollment is preserved.", "wait a few minutes"},
		{"The Claude Code subscription login is being renewed. Retrying shortly may succeed.", "wait a few minutes"},
		{"Preloop is still waiting for the renewed Claude Code login. Open Claude Code on the enrolled machine to renew the local login.", "open Claude Code"},
	} {
		body, _ := json.Marshal(map[string]string{"detail": tc.detail})
		got := liveValidationFix("Claude Code", &api.APIError{StatusCode: 503, Body: string(body)})
		if !strings.Contains(got, tc.want) || strings.Contains(got, "auth login") {
			t.Errorf("%s\nfix = %s", tc.detail, got)
		}
	}
}

// Codex sends its own request but its failures are named, retried and handled
// like everyone else's.
func TestCodexProbeSharesRetryAndClassification(t *testing.T) {
	skipProbeBackoff(t)
	f := newCodexAPIKeyFixture(t)
	calls := 0
	handler := f.rig.server.Config.Handler
	f.rig.server.Config.Handler = http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/openai/v1/responses" {
			calls++
			w.WriteHeader(http.StatusServiceUnavailable)
			_, _ = io.WriteString(w, `{"error":{"message":"Upstream unavailable."}}`)
			return
		}
		handler.ServeHTTP(w, r)
	})
	before, _ := os.ReadFile(f.home.agent.ConfigPath)
	out, err := runOnboardFixture(t, f, managedEnrollmentOptions{NoAgentControl: true, NoSidecar: true, AutoApprove: true}, "")
	after, _ := os.ReadFile(f.home.agent.ConfigPath)
	if err == nil || calls != 3 || !bytes.Equal(before, after) {
		t.Fatalf("calls=%d err=%v restored=%t\n%s", calls, err, bytes.Equal(before, after), out)
	}
	sent := f.rig.sent(http.MethodPost, "/validate")
	result, _ := sent[len(sent)-1]["validation_result"].(map[string]interface{})
	if result["live_validation_status"] != "upstream_transient" {
		t.Fatalf("status: %v", result["live_validation_status"])
	}
}

func TestClaudeDesktopRouteProbe(t *testing.T) {
	for _, tc := range []struct {
		name, models string
		status       int
		wantErr      string
	}{
		{"answers", `{"data":[{"id":"openai/gpt-5"},{"id":"anthropic/claude-sonnet-5-6"}]}`, 200, ""},
		{"refused", `{"data":[{"id":"anthropic/claude-sonnet-5-6"}]}`, 403, "test refusal"},
		{"no model", `{"data":[{"id":"openai/gpt-5"}]}`, 200, "no Claude model"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			posts := 0
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Header.Get("Authorization") != "Bearer agt_SYNTHETIC" {
					t.Error("the probe must use the agent's credential")
				}
				if r.URL.Path == "/anthropic/v1/models" {
					_, _ = io.WriteString(w, tc.models)
					return
				}
				posts++
				body, _ := io.ReadAll(r.Body)
				if !strings.Contains(string(body), "claude-sonnet-5-6") {
					t.Errorf("model: %s", body)
				}
				w.WriteHeader(tc.status)
				_, _ = io.WriteString(w, `{"error":{"message":"test refusal"}}`)
			}))
			defer server.Close()
			err := probeClaudeDesktopRoute(server.URL, "agt_SYNTHETIC")
			if tc.wantErr == "" && (err != nil || posts != 1) {
				t.Fatalf("posts=%d err=%v", posts, err)
			}
			if tc.wantErr != "" && (err == nil || !strings.Contains(err.Error(), tc.wantErr)) {
				t.Fatalf("err=%v", err)
			}
		})
	}
}
