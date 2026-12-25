package cmd

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
)

func TestExpiredClaudeSubscriptionStopsBeforeEnrollment(t *testing.T) {
	// The Node prerequisite runs first; satisfy it to reach the checks below.
	stubSupportedAgentControlNode(t)
	home := setPreflightTestEnv(t)
	path := filepath.Join(home, ".claude", "settings.json")
	writePreflightFixture(t, path, `{}`)
	writePreflightFixture(t, filepath.Join(home, ".claude", ".credentials.json"), `{"claudeAiOauth":{"accessToken":"sk-ant-oat01-synthetic","refreshToken":"synthetic","expiresAt":1700000000000}}`)
	state, detail := detectClaudeCodeAuthState()
	if state == agentAuthStateReady || !strings.Contains(detail, "Open Claude Code once so it refreshes its login") {
		t.Fatalf("expired login was blessed: %s, %s", state, detail)
	}
	writes := 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			writes++
			w.WriteHeader(500)
			return
		}
		_ = json.NewEncoder(w).Encode([]aiModelResponse{})
	}))
	defer server.Close()
	client, err := api.NewClient("synthetic", server.URL)
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("PRELOOP_URL", server.URL)
	err = executeManagedEnrollment(AgentConfig{Name: "Claude Code", ConfigPath: path}, managedEnrollmentOptions{Client: client, AutoApprove: true})
	if err == nil || !strings.Contains(err.Error(), "Open Claude Code once so it refreshes its login") || writes != 0 {
		t.Fatalf("expected local rejection before mutations; writes=%d err=%v", writes, err)
	}
	data, err := os.ReadFile(path)
	if err != nil || string(data) != `{}` {
		t.Fatal("configuration changed before preflight")
	}
}

func TestClaudeSubscriptionPreflightAcceptsFreshLogin(t *testing.T) {
	home := setPreflightTestEnv(t)
	path := filepath.Join(home, ".claude", "settings.json")
	writePreflightFixture(t, path, `{}`)
	data, _ := json.Marshal(map[string]interface{}{"claudeAiOauth": map[string]interface{}{"accessToken": "sk-ant-oat01-synthetic", "refreshToken": "synthetic", "expiresAt": time.Now().Add(time.Hour).UnixMilli()}})
	writePreflightFixture(t, filepath.Join(home, ".claude", ".credentials.json"), string(data))
	if err := preflightClaudeSubscriptionLogin(AgentConfig{Name: "Claude Code", ConfigPath: path}, managedEnrollmentOptions{}, nil); err != nil {
		t.Fatal(err)
	}
}

func TestUnpinnedClaudeGatewayCanRunValidation(t *testing.T) {
	setPreflightTestEnv(t)
	agent := AgentConfig{Name: "Claude Code"}
	document := map[string]interface{}{"env": map[string]interface{}{
		"ANTHROPIC_BASE_URL": "https://example.com/anthropic", "ANTHROPIC_API_KEY": "synthetic",
	}}
	result := managedMCPAdapterForAgent(agent).ValidateManagedConfig(document, "https://example.com")
	if reason := missingManagedGatewayValidationPrerequisite(result); reason != "" {
		t.Fatal(reason)
	}
}

func TestClaudeOffboardPreflightHonorsRecordedFileWithLockedKeychain(t *testing.T) {
	home := setPreflightTestEnv(t)
	isolateOffboardKeychains(t)
	readClaudeOffboardKeychain = func() (string, error) { t.Fatal("recorded file login must not read Keychain"); return "", nil }
	agent := AgentConfig{Name: "Claude Code", ConfigPath: filepath.Join(home, ".claude", "settings.json")}
	path, err := localEnrollmentStatePath(agent.Name, agent.ConfigPath)
	if err != nil {
		t.Fatal(err)
	}
	writePreflightFixture(t, path, `{"claude_oauth_credential_source":"file"}`)
	writePreflightFixture(t, filepath.Join(home, ".claude", ".credentials.json"), `{"claudeAiOauth":{"accessToken":"sk-ant-oat01-synthetic"}}`)
	server := exportServerForTest(t, http.StatusOK, exportedModelCredential{CredentialType: anthropicClaudeCodeOAuthCredentialType})
	defer server.Close()
	client, err := api.NewClient("synthetic", server.URL)
	if err != nil {
		t.Fatal(err)
	}
	if err := preflightClaudeOffboardStore(client, agent, detailWithModelForTest("model-1")); err != nil {
		t.Fatal(err)
	}
}

func TestClaudeOffboardPreflightRefusesAmbiguousStoreBeforeExport(t *testing.T) {
	setPreflightTestEnv(t)
	isolateOffboardKeychains(t)
	readClaudeOffboardKeychain = func() (string, error) { return "", os.ErrPermission }
	writes := 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			writes++
		}
		_ = json.NewEncoder(w).Encode([]aiModelResponse{{ID: "model-1", CredentialType: anthropicClaudeCodeOAuthCredentialType}})
	}))
	defer server.Close()
	client, err := api.NewClient("synthetic", server.URL)
	if err != nil {
		t.Fatal(err)
	}
	err = preflightClaudeOffboardStore(client, AgentConfig{Name: "Claude Code"}, detailWithModelForTest("model-1"))
	if err == nil || !strings.Contains(err.Error(), "No server credentials were revoked") || writes != 0 {
		t.Fatalf("writes=%d err=%v", writes, err)
	}
}

func TestClaudeOffboardIdenticalFileIsNotRewritten(t *testing.T) {
	home := setPreflightTestEnv(t)
	isolateOffboardKeychains(t)
	path := filepath.Join(home, ".claude", ".credentials.json")
	original := `{"claudeAiOauth":{"accessToken":"synthetic-access","refreshToken":"synthetic-refresh","expiresAt":4102444800000}}`
	writePreflightFixture(t, path, original)
	writeOffboardCredentialStoreFile = func(string, []byte) error { t.Fatal("identical grant must not be rewritten"); return nil }
	_, err := writeClaudeSubscriptionCredential(exportedModelCredential{Access: "synthetic-access", Refresh: "synthetic-refresh", Expires: 4102444800000})
	if err != nil {
		t.Fatal(err)
	}
}

func TestFailedSubscriptionProbeReportsRepairWithoutSuccess(t *testing.T) {
	result := deferredLiveValidationResult{Agent: AgentConfig{Name: "Claude Code"}, Outcome: &managedLiveValidationOutcome{Attempted: true, ValidationResult: map[string]interface{}{"live_validation_status": "credential_repair_required"}}, Err: errors.New("Model credentials could not be refreshed: invalid_grant")}
	var output bytes.Buffer
	printDeferredLiveValidationLine(&output, result)
	if !strings.Contains(output.String(), "rejected the imported subscription login") || !strings.Contains(output.String(), `preloop agents reconnect "Claude Code" --from-local`) || strings.Contains(output.String(), "Onboarded") || strings.Contains(output.String(), "ANTHROPIC_API_KEY") {
		t.Fatal(output.String())
	}
	if liveValidationOutcomeInconclusive(result.Outcome) || deferredLiveValidationPersistStatus(result.Outcome) != "validation_failed" {
		t.Fatal("a rejected login is a definitive failure")
	}
	outcomes := []agentOnboardingOutcome{{Agent: result.Agent, Status: agentOnboardingStatusOnboarded, Reason: "onboarding completed"}}
	applyLiveValidationOutcomesToSummary(outcomes, []deferredLiveValidationResult{result})
	if outcomes[0].Status == agentOnboardingStatusOnboarded || strings.Contains(outcomes[0].Reason, "onboarding completed") {
		t.Fatalf("misleading summary: %#v", outcomes[0])
	}
}

func TestSkippedGatewayProbeDoesNotBlessEnrollment(t *testing.T) {
	result := deferredLiveValidationResult{Agent: AgentConfig{Name: "Claude Code"}, Outcome: &managedLiveValidationOutcome{ValidationResult: map[string]interface{}{"live_validation_skip_reason": "gateway token missing"}}}
	outcomes := []agentOnboardingOutcome{{Agent: result.Agent, Status: agentOnboardingStatusOnboarded}}
	applyLiveValidationOutcomesToSummary(outcomes, []deferredLiveValidationResult{result})
	if outcomes[0].Status == agentOnboardingStatusOnboarded || !strings.Contains(outcomes[0].Reason, "gateway token missing") || deferredLiveValidationPersistStatus(result.Outcome) == "validated" {
		t.Fatalf("skipped probe was blessed: %#v", outcomes)
	}
}

func TestReonboardFailedAccountClaudeSelectionRetainsLocalRepair(t *testing.T) {
	home := setPreflightTestEnv(t)
	writePreflightFixture(t, filepath.Join(home, ".claude", ".credentials.json"), `{"claudeAiOauth":{"accessToken":"sk-ant-oat01-synthetic","refreshToken":"synthetic-fresh","expiresAt":4102444800000}}`)
	for _, status := range []string{"active", "error", "revoked"} {
		for _, noImport := range []bool{false, true} {
			selected := &aiModelResponse{ProviderName: "anthropic", ModelIdentifier: "claude-haiku-5-5", CredentialType: anthropicClaudeCodeOAuthCredentialType, CredentialsStatus: status, HasAPIKey: true}
			result := enrollmentSelectedUpstream(AgentConfig{Name: "Claude Code"}, nil, "anthropic/claude-haiku-5-5", selected, managedEnrollmentOptions{NoCredentialImport: noImport})
			want := status != "active" && !noImport
			if (len(result.CredentialPayload) > 0) != want {
				t.Fatalf("status=%s noImport=%v did not preserve repair/healthy custody", status, noImport)
			}
			if want && validateCredentialCustody([]credentialCustody{gatewayCredentialCustody(result)}, managedEnrollmentOptions{AutoApprove: true}) == nil {
				t.Fatal("repair bypassed subscription-transfer consent")
			}
		}
	}
}

func TestClaudeOffboardFilePreflightCanRecreateMissingLogin(t *testing.T) {
	home := setPreflightTestEnv(t)
	if err := preflightClaudeCredentialFile(); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(home, ".claude", ".credentials.json")
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatal("preflight wrote the credential file")
	}
	writePreflightFixture(t, path, "malformed")
	if err := preflightClaudeCredentialFile(); err == nil {
		t.Fatal("malformed existing credential document must stop before export")
	}
}

func TestExpiredClaudeCacheDoesNotBlockUnrelatedCredentialSelection(t *testing.T) {
	home := setPreflightTestEnv(t)
	path := filepath.Join(home, ".claude", "settings.json")
	writePreflightFixture(t, path, `{}`)
	writePreflightFixture(t, filepath.Join(home, ".claude", ".credentials.json"), `{"claudeAiOauth":{"accessToken":"sk-ant-oat01-synthetic","refreshToken":"synthetic","expiresAt":1700000000000}}`)
	agent := AgentConfig{Name: "Claude Code", ConfigPath: path}
	if err := preflightClaudeSubscriptionLogin(agent, managedEnrollmentOptions{NoCredentialImport: true}, nil); err != nil {
		t.Fatalf("no-import selection was blocked by an unused cache: %v", err)
	}
	writePreflightFixture(t, filepath.Join(home, ".claude.json"), `{"primaryApiKey":"synthetic-api-key"}`)
	if err := preflightClaudeSubscriptionLogin(agent, managedEnrollmentOptions{}, nil); err != nil {
		t.Fatalf("configured API key was blocked by an unused cache: %v", err)
	}
	if state, detail := detectClaudeCodeAuthState(); state != agentAuthStateReady {
		t.Fatalf("configured API key should determine readiness: %s %s", state, detail)
	}
}

func TestClaudeOffboardPreservesLoginOnKeychainFailure(t *testing.T) {
	for _, malformed := range []bool{false, true} {
		t.Run(map[bool]string{true: "malformed", false: "write-denied"}[malformed], func(t *testing.T) {
			f := newOffboardRecoveryFixture(t, "claude")
			stubClaudeBinary(t)
			readClaudeOffboardKeychain = func() (string, error) {
				if malformed {
					return `[]`, nil
				}
				return `{"claudeAiOauth":{"accessToken":"synthetic"}}`, nil
			}
			writeClaudeOffboardKeychain = func(blob string) error {
				if malformed {
					t.Fatal("malformed document reached write probe")
				}
				if blob == `{"claudeAiOauth":{"accessToken":"synthetic"}}` {
					t.Fatal("preflight overwrote a local login")
				}
				return os.ErrPermission
			}
			_, err := runRecoveryOffboard(t, f)
			wantExports := 1
			if malformed {
				wantExports = 0
			}
			if err == nil || f.exports != wantExports || f.archives != 0 {
				t.Fatalf("err=%v exports=%d archives=%d", err, f.exports, f.archives)
			}
		})
	}
}

func TestClaudeFreshInstallWithoutSettingsCanPlanOnboarding(t *testing.T) {
	// The Node prerequisite runs first; satisfy it to reach the checks below.
	stubSupportedAgentControlNode(t)
	home := setPreflightTestEnv(t)
	path := filepath.Join(home, ".claude", "settings.json")
	writePreflightFixture(t, filepath.Join(home, ".claude.json"), `{"primaryApiKey":"synthetic-api-key"}`)
	writes := 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			writes++
			w.WriteHeader(500)
			return
		}
		_ = json.NewEncoder(w).Encode([]aiModelResponse{})
	}))
	defer server.Close()
	t.Setenv("PRELOOP_URL", server.URL)
	client := api.NewClientWithToken(server.URL, "synthetic")
	var err error
	captureStdout(t, func() error {
		err = executeManagedEnrollment(AgentConfig{Name: "Claude Code", ConfigPath: path}, managedEnrollmentOptions{Client: client, DryRun: true, AutoApprove: true})
		return nil
	})
	if err != nil || writes != 0 {
		t.Fatalf("fresh planning failed: %v, writes=%d", err, writes)
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatal("dry-run created settings")
	}
}

func TestExpiredClaudeCacheDoesNotBlockSelectedAccountModel(t *testing.T) {
	home := setPreflightTestEnv(t)
	path := filepath.Join(home, ".claude", "settings.json")
	writePreflightFixture(t, path, `{}`)
	writePreflightFixture(t, filepath.Join(home, ".claude", ".credentials.json"), `{"claudeAiOauth":{"accessToken":"sk-ant-oat01-synthetic","refreshToken":"synthetic","expiresAt":1700000000000}}`)
	selected := &aiModelResponse{ProviderName: "openai", HasAPIKey: true, CredentialsStatus: "active"}
	if err := preflightClaudeSubscriptionLogin(AgentConfig{Name: "Claude Code", ConfigPath: path}, managedEnrollmentOptions{}, selected); err != nil {
		t.Fatal(err)
	}
}

func TestSubscriptionValidationDistinguishesTerminalAndTransientRefresh(t *testing.T) {
	for _, name := range []string{"Claude Code", "Codex CLI"} {
		agent := AgentConfig{Name: name}
		for _, code := range []string{"invalid_grant", "refresh_token_reused", "revoked", "token_revoked", "refresh_token_expired", "invalid_refresh_token"} {
			err := &api.APIError{StatusCode: 401, Body: "Model credentials could not be refreshed: " + code}
			if !isTerminalSubscriptionValidationError(agent, err) {
				t.Fatalf("%s %s not classified", name, code)
			}
			outcome := &managedLiveValidationOutcome{Attempted: true, ValidationResult: map[string]interface{}{"live_validation_status": "credential_repair_required"}}
			if deferredLiveValidationPersistStatus(outcome) != "validation_failed" {
				t.Fatal("terminal rejection is a failed validation")
			}
			var out bytes.Buffer
			printDeferredLiveValidationLine(&out, deferredLiveValidationResult{Agent: agent, Outcome: outcome, Err: err})
			if !strings.Contains(out.String(), subscriptionReconnectCommand(agent)) {
				t.Fatal(out.String())
			}
		}
		err := &api.APIError{StatusCode: 502, Body: "Model credentials could not be refreshed. The provider refresh failed; retry later. Your enrollment is preserved."}
		if isTerminalSubscriptionValidationError(agent, err) {
			t.Fatal("transient failure requires no credential replacement")
		}
		var out bytes.Buffer
		printDeferredLiveValidationLine(&out, deferredLiveValidationResult{Agent: agent, Outcome: &managedLiveValidationOutcome{Attempted: true, ValidationResult: map[string]interface{}{"live_validation_status": "upstream_transient"}}, Err: err})
		if strings.Contains(out.String(), "agents reconnect") {
			t.Fatal(out.String())
		}
	}
}

func TestClaudeSubscriptionStoreSelection(t *testing.T) {
	if runtime.GOOS != "darwin" {
		t.Skip("only macOS uses the Claude Keychain")
	}
	for _, tc := range []struct {
		name           string
		file, keychain time.Duration
		want           string
		refreshNeeded  bool
	}{
		{"stale file and valid Keychain", -time.Hour, time.Hour, claudeOAuthSourceKeychain, false},
		{"valid file and no Keychain", time.Hour, 0, claudeOAuthSourceFile, false},
		{"both valid, file expires later", 2 * time.Hour, time.Hour, claudeOAuthSourceFile, false},
		{"both expired with refresh token", -2 * time.Hour, -time.Hour, claudeOAuthSourceKeychain, true},
		{"neither present", 0, 0, "", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			home := setPreflightTestEnv(t)
			dir := filepath.Join(home, "custom-claude")
			t.Setenv("CLAUDE_CONFIG_DIR", dir)
			path := filepath.Join(dir, "settings.json")
			writePreflightFixture(t, path, `{}`)
			now := time.Now()
			blob := func(offset time.Duration) string {
				if offset == 0 {
					return ""
				}
				return fmt.Sprintf(`{"claudeAiOauth":{"accessToken":"sk-ant-oat01-synthetic","refreshToken":"synthetic","expiresAt":%d}}`, now.Add(offset).UnixMilli())
			}
			if tc.file != 0 {
				writePreflightFixture(t, filepath.Join(dir, ".credentials.json"), blob(tc.file))
			}
			writePreflightFixture(t, filepath.Join(dir, "keychain.json"), blob(tc.keychain))
			t.Setenv("PATH", dir+string(os.PathListSeparator)+os.Getenv("PATH"))
			shim := filepath.Join(dir, "security")
			if err := os.WriteFile(shim, []byte("#!/bin/sh\ncat "+filepath.Join(dir, "keychain.json")+"\n"), 0o700); err != nil {
				t.Fatal(err)
			}

			credential, _ := resolveClaudeOAuthCredential()
			if credential == nil && tc.want != "" || credential != nil && credential.Source != tc.want {
				t.Fatal("the resolver selected the wrong login store")
			}
			state, detail := detectClaudeCodeAuthState()
			err := preflightClaudeSubscriptionLogin(AgentConfig{Name: "Claude Code", ConfigPath: path}, managedEnrollmentOptions{}, nil)
			switch {
			case tc.refreshNeeded:
				instruction := "Open Claude Code once so it refreshes its login, then rerun"
				if state != agentAuthStateUnknown || !strings.Contains(detail, instruction) ||
					err == nil || !strings.Contains(err.Error(), instruction) || !strings.Contains(err.Error(), "Keychain") {
					t.Fatalf("expected refresh guidance for Keychain, got %s, %s, %v", state, detail, err)
				}
			case tc.want == "":
				if state != agentAuthStateNotLoggedIn || err != nil {
					t.Fatalf("expected no login, got %s, %s, %v", state, detail, err)
				}
			default:
				if state != agentAuthStateReady || err != nil {
					t.Fatalf("expected usable login, got %s, %s, %v", state, detail, err)
				}
			}
		})
	}
}

func TestClaudeAliasFallbackIsIdentifiedAsAnEstimate(t *testing.T) {
	home := setPreflightTestEnv(t)
	path := filepath.Join(home, ".claude", "settings.json")
	writePreflightFixture(t, path, `{"model":"sonnet"}`)
	upstream, err := parseClaudeManagedGatewayUpstream(AgentConfig{Name: "Claude Code", ConfigPath: path})
	if err != nil || upstream == nil {
		t.Fatalf("expected a fallback model, got %v", err)
	}
	notes := strings.Join(upstream.Notes, "\n")
	if strings.Contains(notes, "to current Anthropic model") || !strings.Contains(notes, "best guess") {
		t.Fatalf("fallback was not disclosed: %s", notes)
	}
	plan := describeEnrollmentPlan(&enrollmentPlanState{
		agent:    AgentConfig{Name: "Claude Code", ConfigPath: path},
		upstream: upstream,
		mcp:      managedMCPEnrollmentPlan{ManagedModelAlias: upstream.ManagedModelAlias},
	})
	if !strings.Contains(strings.Join(plan.PlanLines, " "), "best guess") {
		t.Fatal("the setup review hides the unverified model estimate")
	}
}
