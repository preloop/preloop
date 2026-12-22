package cmd

import (
	"bytes"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/testenv"
	"github.com/spf13/cobra"
)

const (
	claudeSyncLocalAccess   = "sk-ant-oat01-local-must-not-print"
	claudeSyncLocalRefresh  = "sk-ant-ort01-local-must-not-print"
	claudeSyncServerAccess  = "sk-ant-oat01-server-must-not-print"
	claudeSyncServerRefresh = "sk-ant-ort01-server-must-not-print"
	claudeSyncLocalExpires  = int64(1893456000000)
	claudeSyncServerExpires = int64(1893500000000)
)

type claudeSyncFixture struct {
	t        *testing.T
	home     string
	credPath string
	agent    AgentConfig
	server   *httptest.Server

	mu            sync.Mutex
	requests      []string
	puts          []map[string]interface{}
	marker        map[string]interface{}
	markerStatus  int
	listStatus    int
	exportsTaken  int
	exportPurpose string
	beforeExport  func()
	rejectPush    bool
	splitSecrets  bool
	rejectRelease bool
}

func newClaudeSyncFixture(t *testing.T) *claudeSyncFixture {
	t.Helper()
	home := testenv.SetTempHome(t)
	previousWorker := startClaudeOAuthRenewalWorker
	startClaudeOAuthRenewalWorker = func(string) error { return nil }
	t.Cleanup(func() { startClaudeOAuthRenewalWorker = previousWorker })
	prevKeychain := readClaudeKeychainBlobForSync
	readClaudeKeychainBlobForSync = func() (string, error) { return "", nil }
	prevOffboard := readClaudeOffboardKeychain
	readClaudeOffboardKeychain = func() (string, error) { return "", nil }
	t.Cleanup(func() {
		readClaudeKeychainBlobForSync = prevKeychain
		readClaudeOffboardKeychain = prevOffboard
	})
	configPath := filepath.Join(home, ".claude", "settings.json")
	if err := os.MkdirAll(filepath.Dir(configPath), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(configPath, []byte("{}"), 0o600); err != nil {
		t.Fatal(err)
	}
	f := &claudeSyncFixture{
		t:          t,
		home:       home,
		credPath:   filepath.Join(home, ".claude", ".credentials.json"),
		agent:      AgentConfig{Name: "Claude Code", ConfigPath: configPath},
		listStatus: http.StatusOK,
	}
	f.marker = map[string]interface{}{
		"credential_type":    anthropicClaudeCodeOAuthCredentialType,
		"expires":            claudeSyncLocalExpires,
		"last_refresh":       "2026-01-01T00:00:00Z",
		"credentials_status": "active",
	}
	f.writeLocal(claudeSyncLocalAccess, claudeSyncLocalRefresh, claudeSyncLocalExpires)
	if err := saveLocalEnrollmentState(&localEnrollmentState{
		ManagedServerURL: "https://example.com/mcp/v1", ManagedConfig: map[string]interface{}{"env": map[string]interface{}{"ANTHROPIC_BASE_URL": "https://example.com/api/v1/anthropic"}},
		AgentName:  f.agent.Name,
		ConfigPath: f.agent.ConfigPath,
	}); err != nil {
		t.Fatal(err)
	}
	f.server = httptest.NewServer(http.HandlerFunc(f.handle))
	t.Cleanup(f.server.Close)
	t.Cleanup(setCodexSyncFlags(t, f.server.URL))
	return f
}

func (f *claudeSyncFixture) writeLocal(access, refresh string, expires int64) {
	f.t.Helper()
	document := map[string]interface{}{
		"claudeAiOauth": map[string]interface{}{
			"accessToken":      access,
			"refreshToken":     refresh,
			"expiresAt":        expires,
			"scopes":           []string{"user:inference"},
			"subscriptionType": "max",
		},
	}
	data, _ := json.Marshal(document)
	if err := os.WriteFile(f.credPath, data, 0o600); err != nil {
		f.t.Fatal(err)
	}
	// Move mtime forward so the cheap stat path sees a rewrite.
	future := time.Now().Add(time.Second)
	_ = os.Chtimes(f.credPath, future, future)
}

func (f *claudeSyncFixture) opusSecret() string {
	if f.splitSecrets {
		return "secret-claude-split"
	}
	return "secret-claude"
}

func (f *claudeSyncFixture) stampSynced(expires int64) {
	f.t.Helper()
	state := f.state()
	state.ClaudeOAuthSyncedLocalExpiresMS = expires
	state.ClaudeOAuthSyncedServerExpiresMS = expires
	if err := saveLocalEnrollmentState(state); err != nil {
		f.t.Fatal(err)
	}
}

func (f *claudeSyncFixture) state() *localEnrollmentState {
	f.t.Helper()
	state, err := loadLocalEnrollmentState(f.agent)
	if err != nil {
		f.t.Fatal(err)
	}
	return state
}

func (f *claudeSyncFixture) requestLog() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]string(nil), f.requests...)
}

func (f *claudeSyncFixture) handle(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.requests = append(f.requests, r.Method+" "+r.URL.Path)
	w.Header().Set("Content-Type", "application/json")
	switch {
	case r.Method == http.MethodGet && r.URL.Path == "/api/v1/version":
		_ = json.NewEncoder(w).Encode(map[string]string{
			"server_version":     "1.1.0-rc.8",
			"min_client_version": "1.1.0-rc.8",
			"max_client_version": "1.1.0-rc.8",
		})
	case r.Method == http.MethodPost && r.URL.Path == "/anthropic/v1/messages/count_tokens":
		var body struct {
			Model string `json:"model"`
		}
		if json.NewDecoder(r.Body).Decode(&body) != nil || body.Model != "anthropic/claude-opus-5-6" || r.Header.Get("x-api-key") != "synthetic" {
			f.t.Error("wrong route probe")
		}
		if f.rejectRelease {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		_, _ = w.Write([]byte(`{"input_tokens":1}`))
	case r.Method == http.MethodGet && r.URL.Path == "/api/v1/agents":
		_ = json.NewEncoder(w).Encode(managedAgentListResponse{Items: []managedAgentSummary{{
			ID:                "agent-claude-1",
			DisplayName:       "Claude Code",
			SessionSourceType: runtimeSessionSourceTypeForAgent("Claude Code"),
			SessionSourceID:   runtimePrincipalIDForAgent(f.agent),
			LifecycleState:    "active",
		}}})
	case r.Method == http.MethodGet && r.URL.Path == "/api/v1/ai-models":
		if f.listStatus != http.StatusOK {
			w.WriteHeader(f.listStatus)
			_, _ = w.Write([]byte(`{"detail":"boom"}`))
			return
		}
		codex := codexSyncModel("model-codex", "Codex row", "secret-codex", "agent-claude-1")
		_ = json.NewEncoder(w).Encode([]aiModelResponse{
			{
				ID: "model-sonnet", Name: "Example Sonnet", CredentialType: anthropicClaudeCodeOAuthCredentialType,
				CredentialsSecretID: "secret-claude", MetaData: map[string]interface{}{"managed_agent_id": "agent-claude-1"},
			},
			{
				ID: "model-opus", Name: "Example Opus", CredentialType: anthropicClaudeCodeOAuthCredentialType,
				CredentialsSecretID: f.opusSecret(), MetaData: map[string]interface{}{"managed_agent_id": "agent-claude-1"},
			},
			codex,
		})
	case r.Method == http.MethodGet && strings.HasSuffix(r.URL.Path, "/credentials/marker"):
		if f.markerStatus != 0 {
			w.WriteHeader(f.markerStatus)
			return
		}
		_ = json.NewEncoder(w).Encode(f.marker)
	case r.Method == http.MethodPost && strings.HasSuffix(r.URL.Path, "/credentials/export"):
		f.exportsTaken++
		f.exportPurpose = r.URL.Query().Get("purpose")
		if f.beforeExport != nil {
			f.beforeExport()
		}
		_ = json.NewEncoder(w).Encode(map[string]interface{}{
			"credential_type": anthropicClaudeCodeOAuthCredentialType,
			"access":          claudeSyncServerAccess,
			"refresh":         claudeSyncServerRefresh,
			"expires":         f.marker["expires"],
		})
	case r.Method == http.MethodPut && strings.HasPrefix(r.URL.Path, "/api/v1/ai-models/"):
		var body map[string]interface{}
		_ = json.NewDecoder(r.Body).Decode(&body)
		body["_path"] = r.URL.Path
		f.puts = append(f.puts, body)
		if f.rejectPush {
			w.WriteHeader(http.StatusBadRequest)
			_ = json.NewEncoder(w).Encode(map[string]any{"detail": body["credential_payload"]})
			return
		}
		_ = json.NewEncoder(w).Encode(aiModelResponse{ID: strings.TrimPrefix(r.URL.Path, "/api/v1/ai-models/")})
	default:
		http.Error(w, "unexpected", http.StatusNotFound)
	}
}

func TestClaudeOAuthHookDropsLegacyRefreshWithoutRequestingRenewal(t *testing.T) {
	f := newClaudeSyncFixture(t)
	expires := time.Now().Add(8 * time.Minute).UnixMilli()
	f.writeLocal(claudeSyncLocalAccess, claudeSyncLocalRefresh, expires)
	f.stampSynced(expires)
	f.marker["expires"] = expires
	f.marker["has_refresh_token"] = true
	out := captureStdout(t, func() error { maybeSyncClaudeOAuthFromHook(false); return nil })
	if out != "" || f.exportsTaken != 0 || len(f.puts) != 1 {
		t.Fatal("wanted one access-only update and no server renewal")
	}
	payload, _ := f.puts[0]["credential_payload"].(map[string]any)
	if payload["access"] != claudeSyncLocalAccess || payload["refresh"] != nil {
		t.Fatal("the legacy refresh grant was not removed")
	}
}

func TestClaudeOAuthSessionHooksUseNativeRotationForAccessOnlyCopies(t *testing.T) {
	f := newClaudeSyncFixture(t)
	expires := time.Now().Add(-time.Minute).UnixMilli()
	f.writeLocal(claudeSyncLocalAccess, claudeSyncLocalRefresh, expires)
	f.stampSynced(expires)
	f.marker["expires"] = expires
	f.marker["has_refresh_token"] = false
	f.marker["credentials_status"] = "error"
	if err := installClaudeSubscriptionHooks(f.agent.ConfigPath); err != nil {
		t.Fatal(err)
	}
	for _, event := range []string{"SessionStart", "UserPromptSubmit"} {
		doc, err := loadJSONDocumentOrEmpty(f.agent.ConfigPath)
		if err != nil || !strings.Contains(compactJSON(lookupValue(doc, "hooks", event)), "permission-hook session") {
			t.Fatalf("%s is missing from approval-free onboarding", event)
		}
	}
	runSessionHook(t, map[string]interface{}{"hook_event_name": "SessionStart", "session_id": "example-session"})
	if f.exportsTaken != 0 || len(f.puts) != 0 {
		t.Fatal("session start tried to renew the expiring native login")
	}

	// The native process still has the old pair at UserPromptSubmit. Publish
	// its rotation when the prompt hook next reads the same store.
	state := f.state()
	state.ClaudeOAuthCredentialSource = claudeOAuthSourceKeychain
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	reads := 0
	readClaudeKeychainBlobForSync = func() (string, error) {
		reads++
		if reads == 1 {
			return claudeKeychainBlob(claudeSyncLocalAccess, claudeSyncLocalRefresh, expires), nil
		}
		return claudeKeychainBlob(claudeSyncServerAccess, claudeSyncServerRefresh, claudeSyncServerExpires), nil
	}
	runSessionHook(t, map[string]interface{}{"hook_event_name": "UserPromptSubmit", "session_id": "example-session", "prompt": "say ok"})
	if f.exportsTaken != 0 || len(f.puts) != 1 {
		t.Fatal("prompt hook did not repair the dead server copy from native rotation")
	}
	payload, _ := f.puts[0]["credential_payload"].(map[string]interface{})
	if payload["access"] != claudeSyncServerAccess || payload["refresh"] != nil {
		t.Fatal("prompt hook must update the access token without copying the native refresh grant")
	}
}

func TestClaudeOAuthSyncAfterToolSpansExpiry(t *testing.T) {
	for _, event := range []string{"PostToolUse", "PostToolUseFailure"} {
		t.Run(event, func(t *testing.T) {
			f := newClaudeSyncFixture(t)
			expires := time.Now().Add(-time.Minute).UnixMilli()
			f.writeLocal(claudeSyncLocalAccess, claudeSyncLocalRefresh, expires)
			f.stampSynced(expires)
			f.marker["expires"] = expires
			f.marker["has_refresh_token"] = false
			if err := os.WriteFile(f.agent.ConfigPath, []byte(`{"env":{"ANTHROPIC_BASE_URL":"https://example.com/api/v1/anthropic"}}`), 0o600); err != nil {
				t.Fatal(err)
			}
			if err := repairClaudeSubscriptionHooks(f.state()); err != nil {
				t.Fatal(err)
			}
			doc, err := loadJSONDocumentOrEmpty(f.agent.ConfigPath)
			if err != nil {
				t.Fatal(err)
			}

			// A single long tool returned after expiry. Claude's renewed
			// login is already local and no new prompt or tool will run.
			f.writeLocal(claudeSyncServerAccess, claudeSyncServerRefresh, claudeSyncServerExpires)
			if strings.Contains(compactJSON(lookupValue(doc, "hooks", event)), claudeSubscriptionToolHookMarker+" --after-tool") {
				cmd := &cobra.Command{}
				cmd.Flags().Bool("after-tool", true, "")
				cmd.SetIn(strings.NewReader(`{"hook_event_name":"` + event + `","tool_name":"Bash"}`))
				var output bytes.Buffer
				cmd.SetOut(&output)
				if err := runClaudeSubscriptionToolHook(cmd, nil); err != nil || output.Len() != 0 {
					t.Fatal("tool completion hook must finish without a tool decision")
				}
			}
			if len(f.puts) != 1 || f.exportsTaken != 0 {
				t.Fatal("the next model request would still see the expired login")
			}
			payload, _ := f.puts[0]["credential_payload"].(map[string]any)
			if payload["access"] != claudeSyncServerAccess || payload["refresh"] != nil {
				t.Fatal("tool completion must publish only the renewed access token")
			}
		})
	}
}

func TestClaudeOAuthVersionRejectionIsVisibleInHook(t *testing.T) {
	f := newClaudeSyncFixture(t)
	f.listStatus = http.StatusUpgradeRequired
	var stdout bytes.Buffer
	cmd := &cobra.Command{}
	cmd.SetIn(strings.NewReader(`{"hook_event_name":"UserPromptSubmit","session_id":"example-session"}`))
	cmd.SetOut(&stdout)
	cmd.SetErr(&bytes.Buffer{})
	cmd.Flags().String("source", permissionSourceClaudeCode, "")
	if err := runAgentsSessionHook(cmd, nil); err != nil {
		t.Fatal(err)
	}
	var result map[string]interface{}
	if json.Unmarshal(stdout.Bytes(), &result) != nil || result["systemMessage"] != errClaudeOAuthVersionMismatch.Error() {
		t.Fatal("version rejection did not produce the user-visible warning")
	}
	if result["continue"] != false || result["stopReason"] != result["systemMessage"] || len(f.puts) != 0 {
		t.Fatal("compatibility refusal needs to reach the headless client")
	}
}

func TestClaudeOAuthHookPushesNewerLocalPairWithoutLoggingTokens(t *testing.T) {
	f := newClaudeSyncFixture(t)
	f.stampSynced(claudeSyncLocalExpires - 1000)
	f.marker["expires"] = claudeSyncLocalExpires - 1000
	f.marker["has_refresh_token"] = true
	f.rejectPush = true
	var logged error
	previousLog := logClaudeOAuthSyncFailure
	logClaudeOAuthSyncFailure = func(err error) { logged = err }
	t.Cleanup(func() { logClaudeOAuthSyncFailure = previousLog })

	out := captureStdout(t, func() error { maybeSyncClaudeOAuthFromHook(false); return nil })

	if out != "" || logged == nil || !strings.Contains(logged.Error(), "HTTP 400") {
		t.Fatal("hook did not report the failed push safely")
	}
	if strings.Contains(logged.Error(), claudeSyncLocalAccess) ||
		strings.Contains(logged.Error(), claudeSyncLocalRefresh) {
		t.Fatal("hook logged credential material from the API error")
	}
	if len(f.puts) != 1 {
		t.Fatal("hook did not push the newer local pair")
	}
	payload, _ := f.puts[0]["credential_payload"].(map[string]any)
	if payload["access"] != claudeSyncLocalAccess || payload["refresh"] != nil {
		t.Fatal("push must carry only the newer local access token")
	}
}

func TestClaudeOAuthHookKeepsLocalLoginChangedDuringExport(t *testing.T) {
	f := newClaudeSyncFixture(t)
	f.stampSynced(claudeSyncLocalExpires)
	f.marker["expires"] = claudeSyncServerExpires
	f.marker["has_refresh_token"] = true
	f.beforeExport = func() {
		f.writeLocal(claudeSyncLocalAccess, "synthetic-native-refresh", claudeSyncServerExpires+1000)
	}

	maybeSyncClaudeOAuthFromHook(false)

	bundle, err := evaluateClaudeOAuthLocalBundle(f.state(), true, false)
	if err != nil || bundle.Credential == nil || bundle.Credential.ExpiresAtMS != claudeSyncServerExpires+1000 {
		t.Fatal("pull overwrote a local login created while the request was in flight")
	}
}

func TestClaudeOAuthSyncDoesNotPushWhenMarkerReadFails(t *testing.T) {
	f := newClaudeSyncFixture(t)
	f.stampSynced(claudeSyncLocalExpires - 1000)
	f.markerStatus = http.StatusServiceUnavailable

	if _, err := syncClaudeOAuthCredentials(f.agent, f.state(), false); err == nil {
		t.Fatal("expected a marker error")
	}
	if len(f.puts) != 0 {
		t.Fatal("hook replaced the stored grant without a marker")
	}
}

func TestClaudeLocalBundleParseAndCompare(t *testing.T) {
	cred := parseClaudeOAuthCredentialBlob(
		`{"claudeAiOauth":{"accessToken":"sk-ant-oat01-x","refreshToken":"r","expiresAt":1893456000000,"scopes":["a"],"subscriptionType":"max"}}`,
		0,
	)
	if cred == nil || cred.ExpiresAtMS != 1893456000000 || cred.RefreshToken != "r" {
		t.Fatalf("parse = %+v", cred)
	}
	cases := []struct {
		local, synced int64
		want          bool
	}{
		{100, 0, true},
		{100, 100, false},
		{101, 100, true},
		{99, 100, false},
	}
	for _, tc := range cases {
		if got := claudeLocalBundleNewer(tc.local, tc.synced); got != tc.want {
			t.Fatalf("claudeLocalBundleNewer(%d,%d)=%v", tc.local, tc.synced, got)
		}
	}
	marker := codexOAuthServerMarker{Expires: 200}
	if !claudeServerMarkerNewer(marker, &localEnrollmentState{ClaudeOAuthSyncedServerExpiresMS: 150}, 300) {
		t.Fatal("stamped server expiry must be the reference")
	}
	if claudeServerMarkerNewer(marker, &localEnrollmentState{}, 300) {
		t.Fatal("without a stamp the local expiry is the reference")
	}
}

func TestNewestClaudeOAuthMarkerSkipsDeadAndForeignRows(t *testing.T) {
	best := newestClaudeOAuthMarker([]codexOAuthServerMarker{
		{ModelID: "dead", CredentialType: anthropicClaudeCodeOAuthCredentialType, Expires: 900, CredentialsStatus: "error"},
		{ModelID: "codex", CredentialType: openaiCodexOAuthCredentialType, Expires: 800},
		{ModelID: "old", CredentialType: anthropicClaudeCodeOAuthCredentialType, Expires: 100},
		{ModelID: "live", CredentialType: anthropicClaudeCodeOAuthCredentialType, Expires: 500},
	})
	if best == nil || best.ModelID != "live" {
		t.Fatalf("best = %+v", best)
	}
}

func TestClaudeOAuthSyncPushesNewerLocalLoginOncePerSecret(t *testing.T) {
	f := newClaudeSyncFixture(t)
	outcome, err := syncClaudeOAuthCredentials(f.agent, f.state(), false)
	if err != nil {
		t.Fatalf("sync: %v", err)
	}
	if outcome.Direction != claudeOAuthSyncDirectionPush || len(outcome.Updated) != 2 {
		t.Fatalf("outcome = %+v", outcome)
	}
	if len(f.puts) != 1 {
		t.Fatalf("expected one PUT for the shared secret, got %d", len(f.puts))
	}
	put := f.puts[0]
	if put["credential_type"] != anthropicClaudeCodeOAuthCredentialType || put["_path"] != "/api/v1/ai-models/model-sonnet" {
		t.Fatalf("put = %v", put)
	}
	payload, _ := put["credential_payload"].(map[string]interface{})
	if payload["refresh"] != nil || int64(payload["expires"].(float64)) != claudeSyncLocalExpires {
		t.Fatalf("payload did not carry the local login")
	}
	state := f.state()
	if state.ClaudeOAuthSyncedLocalExpiresMS != claudeSyncLocalExpires ||
		state.ClaudeOAuthSyncedServerExpiresMS != claudeSyncLocalExpires ||
		state.ClaudeOAuthSyncedFileMtimeNS == 0 || state.ClaudeOAuthServerCheckedAt == "" {
		t.Fatalf("stamps not recorded: %+v", state)
	}
	if text := formatClaudeOAuthSyncOutcome(outcome); strings.Contains(text, claudeSyncLocalRefresh) ||
		strings.Contains(text, claudeSyncLocalAccess) || !strings.Contains(text, "Example Opus") {
		t.Fatalf("format = %q", text)
	}

	before := len(f.requestLog())
	again, err := syncClaudeOAuthCredentials(f.agent, f.state(), false)
	if err != nil || !again.Unchanged {
		t.Fatalf("second sync = %+v, %v", again, err)
	}
	if after := len(f.requestLog()); after != before {
		t.Fatalf("unchanged login with no marker check due made %d requests", after-before)
	}
}

func TestClaudeOAuthSyncPullsNewerServerLoginPreservingFields(t *testing.T) {
	f := newClaudeSyncFixture(t)
	state := f.state()
	state.ClaudeOAuthSyncedLocalExpiresMS = claudeSyncLocalExpires
	state.ClaudeOAuthSyncedServerExpiresMS = claudeSyncLocalExpires
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	f.marker["expires"] = claudeSyncServerExpires

	outcome, err := syncClaudeOAuthCredentials(f.agent, f.state(), false)
	if err != nil {
		t.Fatalf("sync: %v", err)
	}
	wantPath, _ := filepath.EvalSymlinks(f.credPath)
	if outcome.Direction != claudeOAuthSyncDirectionPull || outcome.Destination != wantPath {
		t.Fatalf("outcome = %+v", outcome)
	}
	if len(f.puts) != 1 {
		t.Fatal("a pull must remove the legacy server refresh grant")
	}
	payload, _ := f.puts[0]["credential_payload"].(map[string]any)
	if payload["access"] != claudeSyncServerAccess || payload["refresh"] != nil {
		t.Fatal("a pull must confirm the new access token only")
	}
	data, _ := os.ReadFile(f.credPath)
	var document map[string]map[string]interface{}
	_ = json.Unmarshal(data, &document)
	oauth := document["claudeAiOauth"]
	if oauth["accessToken"] != claudeSyncServerAccess || oauth["refreshToken"] != claudeSyncServerRefresh ||
		int64(oauth["expiresAt"].(float64)) != claudeSyncServerExpires {
		t.Fatalf("local login not replaced")
	}
	if oauth["subscriptionType"] != "max" || oauth["scopes"] == nil {
		t.Fatalf("pull dropped fields Preloop does not hold: %v", oauth)
	}
	after := f.state()
	if after.ClaudeOAuthSyncedServerExpiresMS != claudeSyncServerExpires ||
		after.ClaudeOAuthSyncedLocalExpiresMS != claudeSyncServerExpires {
		t.Fatalf("stamps not advanced: %+v", after)
	}
	if text := formatClaudeOAuthSyncOutcome(outcome); strings.Contains(text, claudeSyncServerRefresh) {
		t.Fatalf("format printed token material: %q", text)
	}
}

func TestClaudeOAuthSyncNeverPullsWithoutLocalLogin(t *testing.T) {
	f := newClaudeSyncFixture(t)
	if err := os.Remove(f.credPath); err != nil {
		t.Fatal(err)
	}
	f.marker["expires"] = claudeSyncServerExpires
	outcome, err := syncClaudeOAuthCredentials(f.agent, f.state(), false)
	if err != nil || !outcome.Unchanged {
		t.Fatalf("outcome = %+v, %v", outcome, err)
	}
	if _, err := syncClaudeOAuthCredentials(f.agent, f.state(), true); err == nil ||
		!strings.Contains(err.Error(), `preloop agents reconnect "Claude Code"`) {
		t.Fatalf("manual sync did not explain recovery: %v", err)
	}
	if len(f.requestLog()) != 0 {
		t.Fatalf("no local login must mean no API call: %v", f.requestLog())
	}
	if _, err := os.Stat(f.credPath); !os.IsNotExist(err) {
		t.Fatal("a pull wrote a login onto a single-holder host")
	}
}

func TestClaudeOAuthSyncSkipsErroredServerCopy(t *testing.T) {
	f := newClaudeSyncFixture(t)
	state := f.state()
	state.ClaudeOAuthSyncedLocalExpiresMS = claudeSyncLocalExpires
	state.ClaudeOAuthSyncedServerExpiresMS = claudeSyncLocalExpires
	_ = saveLocalEnrollmentState(state)
	f.marker["expires"] = claudeSyncServerExpires
	f.marker["credentials_status"] = "error"
	outcome, err := syncClaudeOAuthCredentials(f.agent, f.state(), false)
	if err != nil || outcome.Direction != "" || f.exportsTaken != 0 {
		t.Fatalf("errored copy must never overwrite the local login: %+v %v", outcome, err)
	}
}

func TestClaudeOAuthSyncFailureBacksOffAndKeepsStamp(t *testing.T) {
	f := newClaudeSyncFixture(t)
	f.listStatus = http.StatusInternalServerError
	if _, err := syncClaudeOAuthCredentials(f.agent, f.state(), false); err == nil {
		t.Fatal("expected a push failure")
	}
	state := f.state()
	if state.ClaudeOAuthSyncLastAttempt == "" || state.ClaudeOAuthSyncedLocalExpiresMS != 0 {
		t.Fatalf("failure must set back-off and leave the stamp: %+v", state)
	}
	before := len(f.requestLog())
	if _, err := syncClaudeOAuthCredentials(f.agent, f.state(), false); err != nil {
		t.Fatalf("back-off pass returned %v", err)
	}
	if len(f.requestLog()) != before {
		t.Fatal("back-off pass made an API call")
	}
}

func TestClaudeOAuthHookSyncNeverWritesStdout(t *testing.T) {
	f := newClaudeSyncFixture(t)
	f.listStatus = http.StatusInternalServerError
	logged := 0
	prevLog := logClaudeOAuthSyncFailure
	logClaudeOAuthSyncFailure = func(err error) {
		if strings.Contains(err.Error(), claudeSyncLocalRefresh) {
			t.Errorf("logged token material")
		}
		logged++
	}
	t.Cleanup(func() { logClaudeOAuthSyncFailure = prevLog })
	out := captureStdout(t, func() error { maybeSyncClaudeOAuthFromHook(false); return nil })
	if out != "" || logged != 1 {
		t.Fatalf("stdout=%q logged=%d", out, logged)
	}
}

func stubSubscriptionHookSyncs(t *testing.T) (*int, *int) {
	t.Helper()
	codex, claude := 0, 0
	prevCodex, prevClaude := syncCodexOAuthFromHook, syncClaudeOAuthFromHook
	syncCodexOAuthFromHook = func() { codex++ }
	syncClaudeOAuthFromHook = func(bool) string { claude++; return "" }
	t.Cleanup(func() {
		syncCodexOAuthFromHook = prevCodex
		syncClaudeOAuthFromHook = prevClaude
	})
	return &codex, &claude
}

func TestSessionHookRunsSubscriptionSyncForBothSources(t *testing.T) {
	testenv.SetHome(t, t.TempDir())
	codex, claude := stubSubscriptionHookSyncs(t)
	for _, tc := range []struct {
		source, event string
	}{
		{permissionSourceClaudeCode, "SessionStart"},
		{permissionSourceClaudeCode, "UserPromptSubmit"},
		{permissionSourceCodexCLI, "SessionStart"},
	} {
		raw, _ := json.Marshal(map[string]interface{}{"hook_event_name": tc.event, "session_id": "ext-sync"})
		var stdout bytes.Buffer
		agentsSessionHookCmd.SetIn(bytes.NewReader(raw))
		agentsSessionHookCmd.SetOut(&stdout)
		agentsSessionHookCmd.SetErr(&bytes.Buffer{})
		if err := agentsSessionHookCmd.Flags().Set("source", tc.source); err != nil {
			t.Fatal(err)
		}
		if err := runAgentsSessionHook(agentsSessionHookCmd, nil); err != nil {
			t.Fatalf("session hook returned %v", err)
		}
		if stdout.Len() != 0 {
			t.Fatalf("session hook stdout = %q", stdout.String())
		}
	}
	_ = agentsSessionHookCmd.Flags().Set("source", permissionSourceClaudeCode)
	if *claude != 2 || *codex != 1 {
		t.Fatalf("claude=%d codex=%d", *claude, *codex)
	}
}

func TestSubscriptionHookSyncSkipsFlowCredentialRuns(t *testing.T) {
	codex, claude := stubSubscriptionHookSyncs(t)
	t.Setenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED", "1")
	maybeSyncSubscriptionOAuthFromHook(permissionSourceClaudeCode, false)
	maybeSyncSubscriptionOAuthFromHook(permissionSourceCodexCLI, false)
	if *codex != 0 || *claude != 0 {
		t.Fatalf("flow run synced: claude=%d codex=%d", *claude, *codex)
	}
	t.Setenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED", "")
	maybeSyncSubscriptionOAuthFromHook(permissionSourceClaudeCode, false)
	maybeSyncSubscriptionOAuthFromHook(permissionSourceCodexCLI, false)
	maybeSyncSubscriptionOAuthFromHook(permissionSourceCursor, false)
	if *codex != 1 || *claude != 1 {
		t.Fatalf("dispatch: claude=%d codex=%d", *claude, *codex)
	}
}

func TestSyncCredentialsDispatchesClaudeCode(t *testing.T) {
	f := newClaudeSyncFixture(t)
	if err := os.WriteFile(filepath.Join(f.home, ".claude.json"), []byte("{}"), 0o600); err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	cmd := &cobra.Command{}
	cmd.SetOut(&out)
	if err := runAgentsSyncCredentials(cmd, []string{"Claude Code"}); err != nil {
		t.Fatalf("sync-credentials Claude Code: %v", err)
	}
	text := out.String()
	if !strings.Contains(text, "Pushed the local Claude Code login") || strings.Count(text, "\n") != 1 ||
		strings.Contains(text, claudeSyncLocalRefresh) {
		t.Fatalf("output = %q", text)
	}
	if len(f.puts) != 1 {
		t.Fatalf("puts = %d", len(f.puts))
	}
	err := runAgentsSyncCredentials(&cobra.Command{}, []string{"Cursor"})
	if err == nil || !strings.Contains(err.Error(), "Codex CLI and Claude Code") {
		t.Fatalf("refusal = %v", err)
	}
}

func TestClaudeOAuthSyncConflictLaterExpiryWins(t *testing.T) {
	t.Run("server wins", func(t *testing.T) {
		f := newClaudeSyncFixture(t)
		f.stampSynced(claudeSyncLocalExpires - 1000)
		f.marker["expires"] = claudeSyncServerExpires
		outcome, err := syncClaudeOAuthCredentials(f.agent, f.state(), false)
		if err != nil || outcome.Direction != claudeOAuthSyncDirectionPull || !outcome.Conflict || len(f.puts) != 1 {
			t.Fatalf("outcome = %+v, %v, puts=%d", outcome, err, len(f.puts))
		}
	})
	t.Run("local wins", func(t *testing.T) {
		f := newClaudeSyncFixture(t)
		f.stampSynced(claudeSyncLocalExpires - 2000)
		f.marker["expires"] = claudeSyncLocalExpires - 1000
		outcome, err := syncClaudeOAuthCredentials(f.agent, f.state(), false)
		if err != nil || outcome.Direction != claudeOAuthSyncDirectionPush || !outcome.Conflict || f.exportsTaken != 0 {
			t.Fatalf("outcome = %+v, %v, exports=%d", outcome, err, f.exportsTaken)
		}
	})
}

func claudeKeychainBlob(access, refresh string, expires int64) string {
	data, _ := json.Marshal(map[string]interface{}{"claudeAiOauth": map[string]interface{}{
		"accessToken": access, "refreshToken": refresh, "expiresAt": expires,
		"scopes": []string{"user:inference"}, "subscriptionType": "max",
	}})
	return string(data)
}

func useFakeClaudeKeychain(t *testing.T, blob *string) {
	t.Helper()
	prevSync, prevRead, prevWrite := readClaudeKeychainBlobForSync, readClaudeOffboardKeychain, writeClaudeOffboardKeychain
	readClaudeKeychainBlobForSync = func() (string, error) { return *blob, nil }
	readClaudeOffboardKeychain = func() (string, error) { return *blob, nil }
	writeClaudeOffboardKeychain = func(next string) error { *blob = next; return nil }
	t.Cleanup(func() {
		readClaudeKeychainBlobForSync, readClaudeOffboardKeychain, writeClaudeOffboardKeychain = prevSync, prevRead, prevWrite
	})
}

func TestClaudeOAuthSyncKeychainPushAndPull(t *testing.T) {
	f := newClaudeSyncFixture(t)
	_ = os.Remove(f.credPath)
	blob := claudeKeychainBlob(claudeSyncLocalAccess, claudeSyncLocalRefresh, claudeSyncLocalExpires)
	useFakeClaudeKeychain(t, &blob)

	outcome, err := syncClaudeOAuthCredentials(f.agent, f.state(), false)
	if err != nil || outcome.Direction != claudeOAuthSyncDirectionPush || len(f.puts) != 1 {
		t.Fatalf("keychain push = %+v, %v", outcome, err)
	}
	payload, _ := f.puts[0]["credential_payload"].(map[string]interface{})
	if payload["refresh"] != nil {
		t.Fatal("push did not carry the Keychain login")
	}

	state := f.state()
	state.ClaudeOAuthServerCheckedAt = ""
	_ = saveLocalEnrollmentState(state)
	f.marker["expires"] = claudeSyncServerExpires
	outcome, err = syncClaudeOAuthCredentials(f.agent, f.state(), false)
	if err != nil || outcome.Direction != claudeOAuthSyncDirectionPull || outcome.Destination != "the macOS Keychain" {
		t.Fatalf("keychain pull = %+v, %v", outcome, err)
	}
	cred := parseClaudeOAuthCredentialBlob(blob, 0)
	if cred == nil || cred.RefreshToken != claudeSyncServerRefresh || cred.ExpiresAtMS != claudeSyncServerExpires {
		t.Fatal("Keychain login not replaced")
	}
	if !strings.Contains(blob, "subscriptionType") {
		t.Fatal("pull dropped Keychain fields")
	}
	if _, err := os.Stat(f.credPath); !os.IsNotExist(err) {
		t.Fatal("a Keychain pull wrote a credentials file")
	}
}

func TestClaudeOAuthSyncRefusesSplitSecrets(t *testing.T) {
	f := newClaudeSyncFixture(t)
	f.splitSecrets = true
	_, err := syncClaudeOAuthCredentials(f.agent, f.state(), false)
	if err == nil || !strings.Contains(err.Error(), "reconnect") {
		t.Fatalf("split secrets = %v", err)
	}
	if len(f.puts) != 0 || f.exportsTaken != 0 {
		t.Fatal("a split enrollment was synced")
	}
}

func TestClaudeOAuthLocalReadFailureHonoursBackoff(t *testing.T) {
	f := newClaudeSyncFixture(t)
	if err := os.Remove(f.credPath); err != nil {
		t.Fatal(err)
	}
	reads := 0
	prev := readClaudeKeychainBlobForSync
	readClaudeKeychainBlobForSync = func() (string, error) {
		reads++
		return "", errors.New("keychain locked")
	}
	t.Cleanup(func() { readClaudeKeychainBlobForSync = prev })
	if _, err := syncClaudeOAuthCredentials(f.agent, f.state(), false); err == nil {
		t.Fatal("expected a read failure")
	}
	if _, err := syncClaudeOAuthCredentials(f.agent, f.state(), false); err != nil {
		t.Fatalf("back-off pass returned %v", err)
	}
	if reads != 1 || len(f.requestLog()) != 0 {
		t.Fatalf("reads=%d requests=%v", reads, f.requestLog())
	}
}

func TestClaudeOAuthToolHookWarnsWhenKeychainIsUnavailable(t *testing.T) {
	f := newClaudeSyncFixture(t)
	f.stampSynced(time.Now().Add(-time.Minute).UnixMilli())
	state := f.state()
	state.ClaudeOAuthCredentialSource = claudeOAuthSourceKeychain
	markClaudeFileSynced(t, f, state) // the file predates the last sync
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	readClaudeKeychainBlobForSync = func() (string, error) { return "", errors.New("keychain locked") }
	var output bytes.Buffer
	cmd := &cobra.Command{}
	cmd.Flags().Bool("after-tool", true, "")
	cmd.SetIn(strings.NewReader(`{"hook_event_name":"PostToolUse"}`))
	cmd.SetOut(&output)
	if err := runClaudeSubscriptionToolHook(cmd, nil); err != nil {
		t.Fatal(err)
	}
	var result map[string]string
	if err := json.Unmarshal(output.Bytes(), &result); err != nil ||
		len(result) != 1 || result["systemMessage"] != errClaudeOAuthKeychain.Error() {
		t.Fatal("expected the Keychain recovery message with no tool decision")
	}
	if len(f.requestLog()) != 0 {
		t.Fatal("a locked enrolled Keychain must not trigger a sync from the fallback file")
	}
}

func TestClaudeOAuthManualSyncCanReadKeychainAfterHookTimeout(t *testing.T) {
	f := newClaudeSyncFixture(t)
	state := f.state()
	state.ClaudeOAuthCredentialSource = claudeOAuthSourceKeychain
	readClaudeKeychainBlobForSync = func() (string, error) {
		return "", errors.New("timed out")
	}
	readClaudeOffboardKeychain = func() (string, error) {
		return claudeKeychainBlob(claudeSyncLocalAccess, claudeSyncLocalRefresh, claudeSyncLocalExpires), nil
	}
	if _, err := syncClaudeOAuthCredentials(f.agent, state, true); err != nil || len(f.puts) != 1 {
		t.Fatal("manual sync must use the interactive Keychain reader")
	}
}

func TestClaudeOAuthSupersededWorkerSkipsKeychain(t *testing.T) {
	f := newClaudeSyncFixture(t)
	state := f.state()
	state.ClaudeOAuthWatchStartedAt = "2026-01-02T00:00:00Z"
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	readClaudeKeychainBlobForSync = func() (string, error) {
		t.Error("superseded worker read Keychain")
		return "", nil
	}
	if err := runClaudeOAuthRenewalWorker("2026-01-01T00:00:00Z"); err != nil {
		t.Fatal(err)
	}
}

func TestSessionSubscriptionSyncHonoursDeadline(t *testing.T) {
	release := make(chan struct{})
	exited := make(chan struct{}, 1)
	prev := syncClaudeOAuthFromHook
	syncClaudeOAuthFromHook = func(bool) string {
		defer func() { exited <- struct{}{} }()
		<-release
		return ""
	}
	// Cleanups run last-in first-out: the abandoned sync goroutine is
	// released and has returned before the seam is restored, so the
	// restore does not race the goroutine's read of the seam.
	t.Cleanup(func() { syncClaudeOAuthFromHook = prev })
	t.Cleanup(func() {
		close(release)
		select {
		case <-exited:
		case <-time.After(5 * time.Second):
			t.Error("sync goroutine never reached syncClaudeOAuthFromHook")
		}
	})
	begin := time.Now()
	runSessionSubscriptionSync(permissionSourceClaudeCode, time.Now().Add(-(sessionSubscriptionSyncBudget - 1500*time.Millisecond)), false)
	if elapsed := time.Since(begin); elapsed > 3*time.Second {
		t.Fatalf("sync ignored the remaining budget: %s", elapsed)
	}
	begin = time.Now()
	runSessionSubscriptionSync(permissionSourceClaudeCode, time.Now().Add(-sessionSubscriptionSyncBudget), false)
	if time.Since(begin) > 100*time.Millisecond {
		t.Fatal("an exhausted budget still ran the sync")
	}
}

func TestClaudeOAuthSyncRecoversAfterSplitIsMerged(t *testing.T) {
	f := newClaudeSyncFixture(t)
	f.stampSynced(claudeSyncLocalExpires)
	f.splitSecrets = true
	state := f.state()
	state.ClaudeOAuthSyncModelIDs = []string{"model-sonnet", "model-opus"}
	_ = saveLocalEnrollmentState(state)
	if _, err := syncClaudeOAuthCredentials(f.agent, f.state(), false); err == nil {
		t.Fatal("expected a split refusal")
	}
	// Reconnect merged the rows onto one secret; the back-off has expired.
	f.splitSecrets = false
	state = f.state()
	state.ClaudeOAuthSyncLastAttempt = ""
	state.ClaudeOAuthServerCheckedAt = ""
	_ = saveLocalEnrollmentState(state)
	outcome, err := syncClaudeOAuthCredentials(f.agent, f.state(), false)
	if err != nil || !outcome.Unchanged {
		t.Fatalf("merged enrollment still refused: %+v, %v", outcome, err)
	}
	after := f.state()
	if len(after.ClaudeOAuthSyncModelIDs) != 1 || after.ClaudeOAuthServerCheckedAt == "" {
		t.Fatalf("cached ids not refreshed: %+v", after.ClaudeOAuthSyncModelIDs)
	}
}

func TestClaudeOAuthSyncCredentialSource(t *testing.T) {
	for _, tc := range []struct {
		name, enrolled                     string
		locked, pull, failWrite, wantError bool
	}{
		{name: "enrolled_file_push", enrolled: claudeOAuthSourceFile, locked: true},
		{name: "enrolled_file_pull", enrolled: claudeOAuthSourceFile, locked: true, pull: true},
		{name: "legacy_file_fallback_push", locked: true},
		{name: "legacy_file_fallback_pull", locked: true, pull: true},
		{name: "file_wins_over_other_keychain", enrolled: claudeOAuthSourceFile, pull: true},
		{name: "enrolled_keychain_stays_locked", enrolled: claudeOAuthSourceKeychain, locked: true, wantError: true},
		{name: "file_write_failure", enrolled: claudeOAuthSourceFile, locked: true, pull: true, failWrite: true, wantError: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := newClaudeSyncFixture(t)
			state := f.state()
			state.ClaudeOAuthCredentialSource = tc.enrolled
			state.ClaudeOAuthSyncedLocalExpiresMS = claudeSyncLocalExpires
			state.ClaudeOAuthSyncedServerExpiresMS = claudeSyncLocalExpires
			if err := saveLocalEnrollmentState(state); err != nil {
				t.Fatal(err)
			}
			if tc.pull {
				f.marker["expires"] = claudeSyncServerExpires
			}
			before, err := os.ReadFile(f.credPath)
			if err != nil {
				t.Fatal(err)
			}
			keychainReads := 0
			read := func() (string, error) {
				keychainReads++
				if tc.locked {
					return "", errors.New("synthetic locked keychain")
				}
				return claudeKeychainBlob("sk-ant-oat01-unrelated", "unrelated", claudeSyncServerExpires), nil
			}
			readClaudeKeychainBlobForSync, readClaudeOffboardKeychain = read, read
			oldWrite, oldFile := writeClaudeOffboardKeychain, writeOffboardCredentialStoreFile
			t.Cleanup(func() { writeClaudeOffboardKeychain, writeOffboardCredentialStoreFile = oldWrite, oldFile })
			writeClaudeOffboardKeychain = func(string) error { t.Fatal("file recovery must not write Keychain"); return nil }
			if tc.failWrite {
				writeOffboardCredentialStoreFile = func(string, []byte) error { return errors.New("synthetic write failure") }
			}
			outcome, syncErr := syncClaudeOAuthCredentials(f.agent, state, true)
			if tc.wantError {
				if syncErr == nil {
					t.Fatal("expected recovery failure")
				}
				after, readErr := os.ReadFile(f.credPath)
				if readErr != nil || !bytes.Equal(before, after) {
					t.Fatal("failed sync changed local login")
				}
				if len(f.puts) != 0 {
					t.Fatal("failed recovery pushed a different login")
				}
				return
			}
			if syncErr != nil {
				t.Fatalf("sync failed: %v", syncErr)
			}
			if tc.enrolled == claudeOAuthSourceFile && keychainReads != 0 {
				t.Fatal("file enrollment accessed Keychain")
			}
			if f.state().ClaudeOAuthCredentialSource != claudeOAuthSourceFile {
				t.Fatal("sync did not retain the selected source")
			}
			if tc.pull {
				after, readErr := os.ReadFile(f.credPath)
				if readErr != nil || outcome.Direction != claudeOAuthSyncDirectionPull || !bytes.Contains(after, []byte(claudeSyncServerRefresh)) || !bytes.Contains(after, []byte("subscriptionType")) {
					t.Fatal("file pull did not preserve the live login and metadata")
				}
			} else {
				if len(f.puts) != 1 {
					t.Fatal("expected one shared credential update")
				}
				payload, _ := f.puts[0]["credential_payload"].(map[string]interface{})
				if payload["refresh"] != nil {
					t.Fatal("pushed the wrong local login")
				}
			}
		})
	}
}

func TestClaudeOAuthLegacyLockedKeychainRejectsInvalidFile(t *testing.T) {
	f := newClaudeSyncFixture(t)
	if err := os.WriteFile(f.credPath, []byte("invalid"), 0600); err != nil {
		t.Fatal(err)
	}
	readClaudeKeychainBlobForSync = func() (string, error) { return "", errors.New("locked") }
	if _, err := syncClaudeOAuthCredentials(f.agent, f.state(), true); err == nil {
		t.Fatal("invalid fallback file accepted")
	}
	if len(f.requestLog()) != 0 {
		t.Fatal("invalid fallback reached server")
	}
}

func TestClaudeOAuthHookDoesNotSelectFileWhenLegacyKeychainIsLocked(t *testing.T) {
	f := newClaudeSyncFixture(t)
	state := f.state()
	state.ClaudeOAuthSyncedLocalExpiresMS = claudeSyncLocalExpires
	state.ClaudeOAuthSyncedServerExpiresMS = claudeSyncLocalExpires
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	// A newer but unrelated file must not replace a legacy enrollment's login.
	f.writeLocal("sk-ant-oat01-unrelated", "unrelated-refresh", claudeSyncServerExpires)
	before, err := os.ReadFile(f.credPath)
	if err != nil {
		t.Fatal(err)
	}
	readClaudeKeychainBlobForSync = func() (string, error) { return "", errors.New("locked") }
	if _, err := syncClaudeOAuthCredentials(f.agent, state, false); err == nil || !strings.Contains(err.Error(), "sync-credentials") {
		t.Fatal("hook must request explicit source selection")
	}
	if len(f.requestLog()) != 0 || f.state().ClaudeOAuthCredentialSource != "" {
		t.Fatal("hook selected or uploaded an unverified fallback")
	}
	after, err := os.ReadFile(f.credPath)
	if err != nil || !bytes.Equal(before, after) {
		t.Fatal("hook changed the fallback file")
	}
	// Unlocking resumes the original source instead of staying on that file.
	readClaudeKeychainBlobForSync = func() (string, error) {
		return claudeKeychainBlob(claudeSyncLocalAccess, claudeSyncLocalRefresh, claudeSyncLocalExpires), nil
	}
	state = f.state()
	state.ClaudeOAuthSyncLastAttempt = ""
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	if _, err := syncClaudeOAuthCredentials(f.agent, state, false); err != nil {
		t.Fatalf("unlocked sync: %v", err)
	}
	if len(f.puts) != 0 || f.exportsTaken != 0 || f.state().ClaudeOAuthCredentialSource != claudeOAuthSourceKeychain {
		t.Fatal("unlock did not resume the original Keychain login")
	}
}

func TestGovernanceOnlyClaudeHookSkipsLogin(t *testing.T) {
	f := newClaudeSyncFixture(t)
	state := f.state()
	state.ManagedConfig = map[string]interface{}{}
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	previous := readClaudeKeychainBlobForSync
	readClaudeKeychainBlobForSync = func() (string, error) { t.Error("governance hook opened Keychain"); return "", nil }
	t.Cleanup(func() { readClaudeKeychainBlobForSync = previous })
	maybeSyncClaudeOAuthFromHook(false)
	if len(f.requestLog()) != 0 {
		t.Fatal("governance hook contacted model API")
	}
}

func markClaudeFileSynced(t *testing.T, f *claudeSyncFixture, state *localEnrollmentState) {
	t.Helper()
	info, err := os.Stat(f.credPath)
	if err != nil {
		t.Fatal(err)
	}
	state.ClaudeOAuthSyncedFileMtimeNS = info.ModTime().UnixNano()
}

func TestClaudePinSyncSetupTokenAgeAndExpiry(t *testing.T) {
	now := time.Now()
	state := &localEnrollmentState{ClaudeOAuthCredentialSource: claudeOAuthSourceSetupToken, AppliedAt: now.Add(-100 * 24 * time.Hour)}
	notice := claudeSetupTokenExpiryNotice(state, now)
	if notice == "" || !claudePinSyncAllowed(state, notice, now) {
		t.Fatal("age reminder blocked release check")
	}
	state.ClaudeOAuthSyncedServerExpiresMS = now.Add(-time.Hour).UnixMilli()
	if claudePinSyncAllowed(state, claudeSetupTokenExpiryNotice(state, now), now) {
		t.Fatal("expired token allowed a release check")
	}
}

func TestClaudeSessionStartUpdatesEnrolledPins(t *testing.T) {
	f := newClaudeSyncFixture(t)
	state := f.state()
	state.PinModelFamilies = true
	state.ClaudeOAuthCredentialSource = claudeOAuthSourceSetupToken
	state.ClaudeOAuthSyncedServerExpiresMS = time.Now().Add(24 * time.Hour).UnixMilli()
	reminder := claudeSetupTokenExpiryNotice(state, time.Now())
	if reminder == "" {
		t.Fatal("expected an advisory expiry reminder")
	}
	previous := syncClaudeOAuthFromHook
	defer func() { syncClaudeOAuthFromHook = previous }()
	notice := reminder
	syncClaudeOAuthFromHook = func(bool) string { return notice }
	state.ManagedServerURL = f.server.URL + "/mcp/v1"
	state.ManagedConfig = map[string]interface{}{
		"model": "opus",
		"env": map[string]interface{}{
			"ANTHROPIC_BASE_URL":           f.server.URL + "/anthropic",
			"ANTHROPIC_DEFAULT_OPUS_MODEL": "anthropic/claude-opus-5-5",
		},
	}
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	local, err := deepCopyMap(state.ManagedConfig)
	if err != nil {
		t.Fatal(err)
	}
	local["env"].(map[string]interface{})["ANTHROPIC_API_KEY"] = "synthetic"
	local["env"].(map[string]interface{})["ANTHROPIC_MODEL"] = "claude-opus-5-4"
	if err := writeAgentConfigDocument(f.agent, local); err != nil {
		t.Fatal(err)
	}
	catalog := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(`{"data":[{"id":"claude-opus-5-6"}]}`))
	}))
	defer catalog.Close()
	oldURL, oldToken := anthropicModelsURL, claudeLiveAccessToken
	anthropicModelsURL = catalog.URL
	claudeLiveAccessToken = func() string { return "synthetic" }
	defer func() { anthropicModelsURL, claudeLiveAccessToken = oldURL, oldToken }()
	// An unregistered release on a gateway with autoregistration disabled
	// returns 404. Keep the known pin until the route becomes available.
	for i, prompt := range []bool{true, false, false, false} {
		f.mu.Lock()
		f.rejectRelease = i == 1
		f.mu.Unlock()
		notice = reminder
		if i == 2 {
			notice = errClaudeOAuthKeychain.Error()
		}
		if got := runSessionSubscriptionSync(permissionSourceClaudeCode, time.Now(), prompt); got != notice {
			t.Fatal("session notice was lost")
		}
		doc, err := loadAgentConfigDocument(f.agent)
		if err != nil {
			t.Fatal(err)
		}
		want := "anthropic/claude-opus-5-6"
		if i < 3 {
			want = "anthropic/claude-opus-5-5"
		}
		saved := f.state().ManagedConfig
		if saved["env"].(map[string]interface{})["ANTHROPIC_MODEL"] != nil {
			t.Fatal("session start claimed a local override")
		}
		for _, check := range []map[string]interface{}{doc, saved} {
			env, _ := asObjectMap(check["env"])
			if check["model"] != "opus" || env["ANTHROPIC_DEFAULT_OPUS_MODEL"] != want {
				t.Errorf("expected managed pin %s with native selector", want)
			}
		}
	}
}

func TestSessionStartSharesProbeDeadlineAcrossClaudePins(t *testing.T) {
	f := newClaudeSyncFixture(t)
	slowStarted := make(chan struct{})
	slowCancelled := make(chan struct{})
	gateway := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodGet {
			_, _ = w.Write([]byte(`{"data":[{"id":"claude-opus-5-6"},{"id":"claude-sonnet-5-6"},{"id":"claude-haiku-5-6"}]}`))
			return
		}
		var body struct {
			Model string `json:"model"`
		}
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			t.Error(err)
			return
		}
		switch body.Model {
		case "anthropic/claude-opus-5-6":
			close(slowStarted)
			select {
			case <-r.Context().Done():
				close(slowCancelled)
			case <-time.After(4 * time.Second):
				t.Error("probe was not cancelled")
			}
		case "anthropic/claude-sonnet-5-6":
			select {
			case <-slowStarted:
				_, _ = w.Write([]byte(`{"input_tokens":1}`))
			case <-r.Context().Done():
				t.Error("successful probe starved")
			}
		default:
			w.WriteHeader(http.StatusForbidden)
		}
	}))
	defer gateway.Close()
	state := f.state()
	state.ManagedServerURL = gateway.URL + "/mcp/v1"
	state.ManagedConfig = map[string]interface{}{"env": map[string]interface{}{
		"ANTHROPIC_BASE_URL":             gateway.URL + "/anthropic",
		"ANTHROPIC_DEFAULT_OPUS_MODEL":   "anthropic/claude-opus-5-5",
		"ANTHROPIC_DEFAULT_SONNET_MODEL": "anthropic/claude-sonnet-5-5",
		"ANTHROPIC_CUSTOM_MODEL_OPTION":  "anthropic/claude-sonnet-5-5",
		"ANTHROPIC_DEFAULT_HAIKU_MODEL":  "anthropic/claude-haiku-5-5",
	}}
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	state.ManagedConfig["env"].(map[string]interface{})["ANTHROPIC_API_KEY"] = "synthetic"
	if err := writeAgentConfigDocument(f.agent, state.ManagedConfig); err != nil {
		t.Fatal(err)
	}
	oldURL, oldToken, oldSync := anthropicModelsURL, claudeLiveAccessToken, syncClaudeOAuthFromHook
	defer func() { anthropicModelsURL, claudeLiveAccessToken, syncClaudeOAuthFromHook = oldURL, oldToken, oldSync }()
	anthropicModelsURL = gateway.URL
	claudeLiveAccessToken = func() string { return "synthetic" }
	syncClaudeOAuthFromHook = func(bool) string { return "" }
	started := time.Now()
	remaining := 1500 * time.Millisecond
	runSessionSubscriptionSync(permissionSourceClaudeCode, started.Add(remaining-sessionSubscriptionSyncBudget), false)
	if elapsed := time.Since(started); elapsed > remaining+150*time.Millisecond {
		t.Fatalf("hook exceeded budget: %s", elapsed)
	}
	select {
	case <-slowCancelled:
	case <-time.After(time.Second):
		t.Fatal("slow probe outlived hook")
	}
	doc, err := loadAgentConfigDocument(f.agent)
	if err != nil {
		t.Fatal(err)
	}
	for _, check := range []map[string]interface{}{doc, f.state().ManagedConfig} {
		env, _ := asObjectMap(check["env"])
		if env["ANTHROPIC_DEFAULT_OPUS_MODEL"] != "anthropic/claude-opus-5-5" ||
			env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] != "anthropic/claude-haiku-5-5" ||
			env["ANTHROPIC_DEFAULT_SONNET_MODEL"] != "anthropic/claude-sonnet-5-6" ||
			env["ANTHROPIC_CUSTOM_MODEL_OPTION"] != "anthropic/claude-sonnet-5-6" {
			t.Error("only confirmed pins should advance together")
		}
	}
}
