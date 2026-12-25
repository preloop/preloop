package cmd

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/testenv"
	"log"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"testing"
	"time"
)

// protects: native Claude profile and unchanged plan label / fails_when: credential
// fields escape the allowlist / no_claim: OS keychain availability.
func TestClaudeDeviceIdentity(t *testing.T) {
	testenv.SetHome(t, t.TempDir())
	if err := os.WriteFile(filepath.Join(os.Getenv("HOME"), ".claude.json"), []byte(`{"oauthAccount":{"emailAddress":"jane.doe@example.com","organizationName":"Example Team"}}`), 0600); err != nil {
		t.Fatal(err)
	}
	cred := parseClaudeOAuthCredentialBlob(`{"claudeAiOauth":{"accessToken":"sk-ant-oat01-fixture-access","refreshToken":"fixture-refresh","subscriptionType":"Team Plus"}}`, 0)
	if cred == nil {
		t.Fatal("missing fixture credential")
	}
	hint := cred.identityHint()
	if hint == nil || hint.Email != "jane.doe@example.com" || hint.PlanLabel != "Team Plus" || hint.Source != "claude_local_config" {
		t.Fatal("wrong Claude identity labels")
	}
	raw, err := json.Marshal(hint)
	if err != nil || strings.Contains(string(raw), "fixture-") || strings.Contains(string(raw), "Example Team") {
		t.Fatal("credential material in identity hint")
	}
}

// protects: optional Codex app-server and token allowlist / fails_when: claims
// require an installed binary or token fields escape / no_claim: JWT authentication.
func TestCodexDeviceClaims(t *testing.T) {
	useFixtureAccountReader(t)
	t.Setenv("PATH", t.TempDir())
	claims := base64.RawURLEncoding.EncodeToString([]byte(`{"email":"jane.doe@example.com","https://api.openai.com/auth":{"chatgpt_plan_type":"pro"}}`))
	raw, _ := json.Marshal(map[string]any{"tokens": map[string]string{"access_token": "fixture-access", "refresh_token": "fixture-refresh", "id_token": "fixture." + claims + ".signature"}})
	cred := parseCodexOAuthCredentialBlob(raw, 0)
	hint := cred.identityHint()
	if hint == nil || hint.Email != "jane.doe@example.com" || hint.PlanLabel != "pro" || hint.Source != "codex_token_claims" {
		t.Fatal("missing identity from the ID token")
	}
	wire, _ := json.Marshal(hint)
	if strings.Contains(string(wire), "fixture") || strings.Contains(string(wire), claims) {
		t.Fatal("unexpected credential data")
	}
}

// protects: a silent account/read does not block onboarding / fails_when: the
// response or a subprocess holds the pipe past the deadline / no_claim: provider availability.
func TestCodexHintTimeout(t *testing.T) {
	useFixtureAccountReader(t)
	if runtime.GOOS == "windows" {
		t.Skip("POSIX fake app-server")
	}
	bin := t.TempDir()
	t.Setenv("PATH", bin)
	if err := os.WriteFile(filepath.Join(bin, "codex"), []byte("#!/bin/sh\nexec /bin/sleep 15\n"), 0700); err != nil {
		t.Fatal(err)
	}
	started := time.Now()
	if hint := (&codexOAuthCredential{}).identityHint(); hint != nil {
		t.Fatal("invented a device label")
	}
	if elapsed := time.Since(started); elapsed < 2*time.Second || elapsed > 5*time.Second {
		t.Fatalf("app-server deadline: %s", elapsed)
	}
}

// protects: retry just the optional hint on older servers / fails_when: an echoed
// validation input leaks or a payload error retries / no_claim: transport retries.
func TestIdentityHintCompatibility(t *testing.T) {
	for _, field := range []string{"credential_identity_hint", "credential_payload"} {
		t.Run(field, func(t *testing.T) {
			calls := 0
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				calls++
				var body map[string]any
				if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
					t.Error(err)
				}
				if _, hasHint := body["credential_identity_hint"]; hasHint != (calls == 1) {
					t.Error("wrong wire hint")
				}
				if calls == 1 {
					w.WriteHeader(422)
					fmt.Fprintf(w, `{"detail":[{"loc":["body",%q],"msg":"Extra inputs are not permitted","input":"fixture-refresh","type":"extra_forbidden"}]}`, field)
					return
				}
				fmt.Fprint(w, "{}")
			}))
			defer server.Close()
			err := putModelWithHint(api.NewClientWithToken(server.URL, ""), api.RESTPrefix+"/ai-models/fixture", map[string]any{"credential_payload": map[string]string{"access": "fixture-access"}}, &credentialIdentityHint{Email: "jane.doe@example.com", Source: "claude_local_config"}, &aiModelResponse{})
			if field == "credential_identity_hint" {
				if err != nil || calls != 2 {
					t.Error("optional field was not retried")
				}
			} else if err == nil || calls != 1 || strings.Contains(err.Error(), "fixture-refresh") {
				t.Error("unsafe credential validation failure")
			}
		})
	}
}

// protects: documented account/read exchange / fails_when: fallback reads an
// API-key account or refreshes tokens / no_claim: provider availability.
func TestDeviceAccountRead(t *testing.T) {
	useFixtureAccountReader(t)
	if runtime.GOOS == "windows" {
		t.Skip("POSIX fake app-server")
	}
	data, err := os.ReadFile("testdata/subscriptions/GetAccountResponse.json")
	if err != nil {
		t.Fatal(err)
	}
	var schema struct {
		Definitions struct {
			Account struct {
				OneOf []struct {
					Title    string
					Required []string
				}
			}
		}
	}
	if json.Unmarshal(data, &schema) != nil {
		t.Fatal("unreadable schema fixture")
	}
	var required []string
	for _, kind := range schema.Definitions.Account.OneOf {
		if kind.Title == "ChatgptAccount" {
			required = kind.Required
		}
	}
	for _, key := range []string{"email", "planType", "type"} {
		if !slices.Contains(required, key) {
			t.Fatalf("%s missing from generated schema", key)
		}
	}
	bin := t.TempDir()
	t.Setenv("PATH", bin)
	fake := `#!/bin/sh
IFS= read -r line || exit 1
case "$line" in *'"method":"initialize"'*) ;; *) exit 1 ;; esac
echo '{"id":1,"result":{}}'
IFS= read -r line || exit 1
IFS= read -r line || exit 1
case "$line" in *'"method":"account/read"'*'"refreshToken":false'*) ;; *) exit 1 ;; esac
echo '{"id":2,"result":{"account":{"type":"chatgpt","email":"jane.doe@example.com","planType":"pro","workspaceName":"Example Team"},"requiresOpenaiAuth":true}}'
`
	if err := os.WriteFile(filepath.Join(bin, "codex"), []byte(fake), 0700); err != nil {
		t.Fatal(err)
	}
	hint := (&codexOAuthCredential{}).identityHint()
	if hint == nil || hint.Email != "jane.doe@example.com" || hint.PlanLabel != "pro" || hint.Source != "codex_app_server" {
		t.Fatal("wrong app-server labels")
	}
}

// protects: the Claude onboarding request and operator-facing output / fails_when:
// the fixture login loses its device hint or logs credential fields / no_claim: live OAuth.
func TestClaudeOnboardingUploadsDeviceHint(t *testing.T) {
	home := testenv.SetHome(t, t.TempDir())
	dir := filepath.Join(home, ".claude")
	t.Setenv("CLAUDE_CONFIG_DIR", dir)
	for _, key := range []string{"ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_OAUTH_TOKEN"} {
		t.Setenv(key, "")
	}
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	for path, body := range map[string]string{
		filepath.Join(home, ".claude.json"):     `{"oauthAccount":{"emailAddress":"jane.doe@example.com"}}`,
		filepath.Join(dir, "settings.json"):     `{"model":"claude-sonnet-4-5"}`,
		filepath.Join(dir, ".credentials.json"): `{"claudeAiOauth":{"accessToken":"sk-ant-oat01-fixture-a","refreshToken":"fixture-refresh","expiresAt":4102444800000,"subscriptionType":"team"}}`,
	} {
		if err := os.WriteFile(path, []byte(body), 0600); err != nil {
			t.Fatal(err)
		}
	}
	agent := AgentConfig{Name: "Claude Code", ConfigPath: filepath.Join(dir, "settings.json")}
	upstream, err := parseClaudeManagedGatewayUpstream(agent)
	if err != nil || upstream == nil {
		t.Fatal("missing fixture upstream")
	}
	writes := []recordedAIModelWrite{}
	server := newClaudeFamilyLineageServer(t, nil, &writes)
	defer server.Close()
	_, notes, err := syncManagedGatewayAIModel(api.NewClientWithToken(server.URL, ""), &managedAgentSummary{ID: "agent-a"}, agent, upstream, server.URL+"/openai/v1")
	if err != nil || len(writes) != 1 {
		t.Fatal("missing model upload")
	}
	hint, ok := writes[0].Body["credential_identity_hint"].(map[string]any)
	if !ok || hint["email"] != "jane.doe@example.com" || hint["plan_label"] != "team" {
		t.Fatal("wrong wire labels")
	}
	labels, _ := json.Marshal(hint)
	public := string(labels) + strings.Join(upstream.Notes, " ") + strings.Join(notes, " ")
	for _, secret := range []string{"sk-ant-oat01-fixture-a", "fixture-refresh"} {
		if strings.Contains(public, secret) {
			t.Fatal("credential was printed")
		}
	}
}

func useFixtureAccountReader(t *testing.T) {
	t.Helper()
	previous := codexAccountReader
	codexAccountReader = readCodexAccount
	t.Cleanup(func() { codexAccountReader = previous })
}

// protects: full enrollment with missing or silent app-server and secret-free
// output / fails_when: upload stalls, leaks or loses claims / no_claim: live OAuth.
func TestCodexEnrollWithOptionalAccountReader(t *testing.T) {
	for _, silent := range []bool{false, true} {
		t.Run(fmt.Sprintf("silent=%t", silent), func(t *testing.T) {
			if silent && runtime.GOOS == "windows" {
				t.Skip("POSIX fake app-server")
			}
			f := newCodexAPIKeyFixture(t)
			stubAgentControlInstalled(t)
			setStdinTerminal(t, true)
			useFixtureAccountReader(t)
			bin := t.TempDir()
			t.Setenv("PATH", bin)
			t.Setenv("CODEX_HOME", filepath.Join(f.home.home, ".codex"))
			claims := `{"email":"jane.doe@example.com","https://api.openai.com/auth":{"chatgpt_plan_type":"pro"}}`
			if silent {
				claims = `{"email":"jane.doe@example.com"}`
				mustWriteRecoveryFile(t, filepath.Join(bin, "codex"), "#!/bin/sh\nexec /bin/sleep 15\n")
				if err := os.Chmod(filepath.Join(bin, "codex"), 0700); err != nil {
					t.Fatal(err)
				}
			}
			id := "fixture." + base64.RawURLEncoding.EncodeToString([]byte(claims)) + ".signature"
			access, refresh := "fixture-access-private", "fixture-refresh-private"
			raw, _ := json.Marshal(map[string]any{"auth_mode": "chatgpt", "tokens": map[string]string{"access_token": access, "refresh_token": refresh, "id_token": id, "account_id": "billing-fixture"}})
			mustWriteRecoveryFile(t, filepath.Join(f.home.home, ".codex", "auth.json"), string(raw))
			var logs bytes.Buffer
			old := log.Writer()
			log.SetOutput(&logs)
			defer log.SetOutput(old)
			stderr, err := os.CreateTemp(t.TempDir(), "stderr")
			if err != nil {
				t.Fatal(err)
			}
			previous := os.Stderr
			os.Stderr = stderr
			defer func() { os.Stderr = previous; stderr.Close() }()
			reads := 0
			codexAccountReader = func() *credentialIdentityHint {
				reads++
				return readCodexAccount()
			}
			started := time.Now()
			output, runErr := runOnboardFixture(t, f, managedEnrollmentOptions{NoSidecar: true}, "\n\ny\n")
			elapsed := time.Since(started)
			var hint map[string]any
			for _, body := range f.rig.sent(http.MethodPost, "/ai-models") {
				if value, ok := body["credential_identity_hint"].(map[string]any); ok {
					hint = value
				}
			}
			wire, _ := json.Marshal(hint)
			captured := output + logs.String() + string(mustReadFile(t, stderr.Name())) + string(wire)
			for _, value := range []string{access, refresh, id} {
				if strings.Contains(captured, value) {
					t.Fatal("credential escaped into hint or output")
				}
			}
			if runErr != nil || !strings.Contains(output, "Onboarded Codex CLI") || len(f.rig.enrollments) == 0 {
				t.Fatalf("enrollment failed (error %T, models %d, enrolled %d, hint %t)", runErr, len(f.rig.models), len(f.rig.enrollments), hint != nil)
			}
			if hint["source"] != "codex_token_claims" || hint["email"] != "jane.doe@example.com" || (!silent && hint["plan_label"] != "pro") {
				t.Fatal("claims not sent")
			}
			if !silent && reads != 0 {
				t.Fatal("complete claims triggered app-server")
			}
			if silent && (reads != 1 || elapsed < 2*time.Second || elapsed > 5*time.Second) {
				t.Fatalf("silent app-server enrollment took %s", elapsed)
			}
		})
	}
}
