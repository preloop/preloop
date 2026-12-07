package cmd

import (
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/api"
)

func offboardStoreClientForTest(t *testing.T) *api.Client {
	t.Helper()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			t.Errorf("preflight must not write: %s %s", r.Method, r.URL.Path)
		}
		_ = json.NewEncoder(w).Encode([]aiModelResponse{{ID: "model-1", CredentialType: anthropicClaudeCodeOAuthCredentialType}})
	}))
	t.Cleanup(server.Close)
	client, err := api.NewClient("synthetic", server.URL)
	if err != nil {
		t.Fatal(err)
	}
	return client
}

// An enrollment without a recorded store and a Keychain that this session
// cannot reach (security exit 36) must say which store it checked and why.
func TestClaudeOffboardPreflightNamesUnreachableKeychain(t *testing.T) {
	setPreflightTestEnv(t)
	isolateOffboardKeychains(t)
	readClaudeOffboardKeychain = func() (string, error) {
		return "", claudeKeychainReadError(36)
	}
	err := preflightClaudeOffboardStore(offboardStoreClientForTest(t), AgentConfig{Name: "Claude Code"}, detailWithModelForTest("model-1"))
	if err == nil {
		t.Fatal("expected refusal")
	}
	message := err.Error()
	for _, want := range []string{
		`macOS Keychain item "Claude Code-credentials"`,
		"did not record",
		"not reachable from this session",
		"No server credentials were revoked",
		"security unlock-keychain",
	} {
		if !strings.Contains(message, want) {
			t.Errorf("message lacks %q: %s", want, message)
		}
	}
	for _, stale := range []string{"unavailable or unknown", "explicit file selection"} {
		if strings.Contains(message, stale) {
			t.Errorf("message still contains %q: %s", stale, message)
		}
	}
}

func TestClaudeOffboardPreflightNamesRecordedKeychainWithoutItem(t *testing.T) {
	home := setPreflightTestEnv(t)
	isolateOffboardKeychains(t)
	agent := AgentConfig{Name: "Claude Code", ConfigPath: filepath.Join(home, ".claude", "settings.json")}
	if err := saveLocalEnrollmentState(&localEnrollmentState{AgentName: agent.Name, ConfigPath: agent.ConfigPath, ClaudeOAuthCredentialSource: claudeOAuthSourceKeychain}); err != nil {
		t.Fatal(err)
	}
	readClaudeOffboardKeychain = func() (string, error) { return "", nil }
	err := preflightClaudeOffboardStore(offboardStoreClientForTest(t), agent, detailWithModelForTest("model-1"))
	if err == nil || !strings.Contains(err.Error(), "recorded the macOS Keychain") || !strings.Contains(err.Error(), "no such Keychain item") {
		t.Fatalf("err=%v", err)
	}
}

func TestClaudeOffboardPreflightNamesUnwritableRecordedFile(t *testing.T) {
	home := setPreflightTestEnv(t)
	isolateOffboardKeychains(t)
	agent := AgentConfig{Name: "Claude Code", ConfigPath: filepath.Join(home, ".claude", "settings.json")}
	if err := saveLocalEnrollmentState(&localEnrollmentState{AgentName: agent.Name, ConfigPath: agent.ConfigPath, ClaudeOAuthCredentialSource: claudeOAuthSourceFile}); err != nil {
		t.Fatal(err)
	}
	writePreflightFixture(t, filepath.Join(home, ".claude", ".credentials.json"), `not json`)
	err := preflightClaudeOffboardStore(offboardStoreClientForTest(t), agent, detailWithModelForTest("model-1"))
	if err == nil || !strings.Contains(err.Error(), "the credentials file ") || !strings.Contains(err.Error(), "recorded the credentials file") {
		t.Fatalf("err=%v", err)
	}
}

func TestClaudeOffboardPreflightNamesUnrecognizedRecordedStore(t *testing.T) {
	home := setPreflightTestEnv(t)
	isolateOffboardKeychains(t)
	agent := AgentConfig{Name: "Claude Code", ConfigPath: filepath.Join(home, ".claude", "settings.json")}
	if err := saveLocalEnrollmentState(&localEnrollmentState{AgentName: agent.Name, ConfigPath: agent.ConfigPath, ClaudeOAuthCredentialSource: "future-store"}); err != nil {
		t.Fatal(err)
	}
	readClaudeOffboardKeychain = func() (string, error) { t.Fatal("unrecognized store must not be guessed"); return "", nil }
	err := preflightClaudeOffboardStore(offboardStoreClientForTest(t), agent, detailWithModelForTest("model-1"))
	if err == nil || !strings.Contains(err.Error(), `"future-store"`) || !strings.Contains(err.Error(), "preloop update") {
		t.Fatalf("err=%v", err)
	}
}

func TestClaudeKeychainReadErrorExplainsExitCodes(t *testing.T) {
	cases := map[int]string{
		36:  "not reachable from this session",
		51:  "denied",
		128: "cancelled",
		25:  "security exit 25",
	}
	for code, want := range cases {
		err := claudeKeychainReadError(code)
		if !strings.Contains(err.Error(), want) || !strings.HasPrefix(err.Error(), "cannot read active Claude Code keychain") {
			t.Errorf("exit %d: %v", code, err)
		}
	}
	if errors.Is(claudeKeychainReadError(36), os.ErrNotExist) {
		t.Fatal("locked Keychain must not read as a missing item")
	}
}

func TestClaudeOffboardStoreErrorEndsWithoutPeriod(t *testing.T) {
	err := offboardStoreError(claudeOAuthSourceKeychain, "why", errors.New("cause"), "Retry.")
	if strings.HasSuffix(err.Error(), ".") {
		t.Fatalf("the offboard command appends a sentence; got %q", err.Error())
	}
}
