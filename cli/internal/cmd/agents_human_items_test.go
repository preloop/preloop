package cmd

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/askbridge"
)

type humanItemsPaths struct{ mcp, settings, state string }

func withHumanItemsPaths(t *testing.T, selfTest func(string) error) humanItemsPaths {
	t.Helper()
	dir := t.TempDir()
	p := humanItemsPaths{
		mcp:      filepath.Join(dir, ".claude.json"),
		settings: filepath.Join(dir, ".claude", "settings.json"),
		state:    filepath.Join(dir, ".preloop", "agents", humanItemsStateFile),
	}
	if err := os.MkdirAll(filepath.Dir(p.settings), 0o700); err != nil {
		t.Fatal(err)
	}
	oldMCP, oldSettings, oldState, oldTest := claudeUserMCPConfigPath, claudeUserSettingsPath, humanItemsStatePath, askBridgeSelfTest
	claudeUserMCPConfigPath = func() string { return p.mcp }
	claudeUserSettingsPath = func() string { return p.settings }
	humanItemsStatePath = func() string { return p.state }
	askBridgeSelfTest = selfTest
	t.Cleanup(func() {
		claudeUserMCPConfigPath, claudeUserSettingsPath, humanItemsStatePath, askBridgeSelfTest = oldMCP, oldSettings, oldState, oldTest
	})
	return p
}

// inProcessSelfTest runs the real handshake against the real bridge server
// over pipes, without spawning a process.
func inProcessSelfTest(string) error {
	inR, inW := io.Pipe()
	outR, outW := io.Pipe()
	go func() {
		_ = serveAskBridge(context.Background(), unconfiguredBackend{reason: "x"}, inR, outW, askbridge.Options{})
		_ = outW.Close()
	}()
	defer inW.Close() //nolint:errcheck
	return askBridgeHandshake(inW, outR)
}

func writeHIJSON(t *testing.T, path, body string) {
	t.Helper()
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
}

func readHIDoc(t *testing.T, path string) map[string]interface{} {
	t.Helper()
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var doc map[string]interface{}
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	return doc
}

func TestAskBridgeHandshakeAgainstRealServer(t *testing.T) {
	if err := inProcessSelfTest(""); err != nil {
		t.Fatalf("self-test against the real bridge: %v", err)
	}
}

func TestAskBridgeHandshakeRejectsWrongProtocol(t *testing.T) {
	in := strings.NewReader(`{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2026-07-28"}}` + "\n")
	if err := askBridgeHandshake(io.Discard, in); err == nil || !strings.Contains(err.Error(), "2025-11-25") {
		t.Fatalf("want protocol error, got %v", err)
	}
}

func TestInstallAndRemoveHumanItems(t *testing.T) {
	p := withHumanItemsPaths(t, inProcessSelfTest)
	writeHIJSON(t, p.mcp, `{"mcpServers":{"preloop":{"type":"http","url":"https://preloop.example.com/mcp/v1","headers":{"Authorization":"Bearer x"}},"other":{"command":"x"}}}`)
	writeHIJSON(t, p.settings, `{"statusLine":{"type":"command","command":"my-status"},"permissions":{"deny":["Bash(rm:*)"]}}`)

	var out bytes.Buffer
	if err := applyHumanItemsSetting(humanItemsAccount{Known: true, Enabled: true}, false, &out); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "enabled") {
		t.Fatalf("output: %s", out.String())
	}
	mcp := readHIDoc(t, p.mcp)
	servers := mcp["mcpServers"].(map[string]interface{})
	bridge := servers["preloop-ask"].(map[string]interface{})
	if bridge["type"] != "stdio" || bridge["args"].([]interface{})[0] != "mcp-bridge" {
		t.Fatalf("bridge entry: %v", bridge)
	}
	if servers["preloop"].(map[string]interface{})["headers"].(map[string]interface{})["X-Preloop-Ask-User"] != "bridge" {
		t.Fatal("ask-user header missing")
	}
	if _, ok := servers["other"]; !ok {
		t.Fatal("unrelated server dropped")
	}
	settings := readHIDoc(t, p.settings)
	deny := settings["permissions"].(map[string]interface{})["deny"].([]interface{})
	if len(deny) != 2 || deny[1] != "AskUserQuestion" {
		t.Fatalf("deny: %v", deny)
	}
	if settings["statusLine"].(map[string]interface{})["command"] != "my-status" {
		t.Fatal("statusLine overwritten")
	}

	if err := applyHumanItemsSetting(humanItemsAccount{Known: true}, false, io.Discard); err != nil {
		t.Fatal(err)
	}
	mcp = readHIDoc(t, p.mcp)
	servers = mcp["mcpServers"].(map[string]interface{})
	if _, ok := servers["preloop-ask"]; ok {
		t.Fatal("bridge entry not removed")
	}
	if _, ok := servers["preloop"].(map[string]interface{})["headers"].(map[string]interface{})["X-Preloop-Ask-User"]; ok {
		t.Fatal("header not removed")
	}
	settings = readHIDoc(t, p.settings)
	deny = settings["permissions"].(map[string]interface{})["deny"].([]interface{})
	if len(deny) != 1 || deny[0] != "Bash(rm:*)" {
		t.Fatalf("deny after removal: %v", deny)
	}
}

func TestRemoveKeepsUserOwnedAskUserDeny(t *testing.T) {
	p := withHumanItemsPaths(t, inProcessSelfTest)
	writeHIJSON(t, p.mcp, `{}`)
	writeHIJSON(t, p.settings, `{"permissions":{"deny":["AskUserQuestion"]}}`)
	if err := installHumanItems(io.Discard); err != nil {
		t.Fatal(err)
	}
	if err := removeHumanItems(); err != nil {
		t.Fatal(err)
	}
	deny := readHIDoc(t, p.settings)["permissions"].(map[string]interface{})["deny"].([]interface{})
	if len(deny) != 1 {
		t.Fatalf("user's own deny was removed: %v", deny)
	}
}

func TestInstallHumanItemsSelfTestFailureChangesNothing(t *testing.T) {
	p := withHumanItemsPaths(t, func(string) error { return errors.New("bridge did not answer") })
	before := `{"mcpServers":{}}`
	writeHIJSON(t, p.mcp, before)
	var out bytes.Buffer
	if err := installHumanItems(&out); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "Warning") || !strings.Contains(out.String(), "self-test failed") {
		t.Fatalf("no warning: %s", out.String())
	}
	if raw, _ := os.ReadFile(p.mcp); string(raw) != before {
		t.Fatalf("file changed: %s", raw)
	}
	if _, err := os.Stat(p.settings); !os.IsNotExist(err) {
		t.Fatal("settings created")
	}
}

func TestInstallHumanItemsReadOnlyChangesNothing(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root ignores file modes")
	}
	p := withHumanItemsPaths(t, inProcessSelfTest)
	writeHIJSON(t, p.mcp, `{}`)
	writeHIJSON(t, p.settings, `{}`)
	if err := os.Chmod(p.settings, 0o400); err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	if err := installHumanItems(&out); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "read-only") {
		t.Fatalf("no read-only warning: %s", out.String())
	}
	if raw, _ := os.ReadFile(p.mcp); string(raw) != `{}` {
		t.Fatalf(".claude.json changed: %s", raw)
	}
}

func TestAskBridgeSessionWarning(t *testing.T) {
	p := withHumanItemsPaths(t, func(string) error { return errors.New("exec format error") })
	writeHIJSON(t, p.mcp, `{}`)
	if w := askBridgeSessionWarning(); w != "" {
		t.Fatalf("warning without a bridge: %s", w)
	}
	writeHIJSON(t, p.mcp, `{"mcpServers":{"preloop-ask":{"type":"stdio","command":"/nonexistent/preloop","args":["mcp-bridge"]}}}`)
	w := askBridgeSessionWarning()
	if !strings.Contains(w, "self-test") || !strings.Contains(w, "--human-items") {
		t.Fatalf("warning: %q", w)
	}
	askBridgeSelfTest = inProcessSelfTest
	if w := askBridgeSessionWarning(); w != "" {
		t.Fatalf("warning with a healthy bridge: %s", w)
	}
}

func TestRemoveHumanItemsSkipsMalformedFiles(t *testing.T) {
	p := withHumanItemsPaths(t, inProcessSelfTest)
	writeHIJSON(t, p.mcp, `{not json`)
	writeHIJSON(t, p.settings, `{not json`)
	if err := removeHumanItems(); err != nil {
		t.Fatalf("malformed config blocked removal: %v", err)
	}
}

func readinessClient(t *testing.T, status int, body string) *api.Client {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != api.RESTPrefix+"/account/approval-readiness" {
			http.NotFound(w, r)
			return
		}
		w.WriteHeader(status)
		fmt.Fprint(w, body) //nolint:errcheck
	}))
	t.Cleanup(srv.Close)
	return api.NewClientWithToken(srv.URL, "test-token")
}

func TestFetchHumanItemsAccountReadsApprovalReadiness(t *testing.T) {
	for _, tc := range []struct {
		name   string
		status int
		body   string
		want   humanItemsAccount
	}{
		{"enabled", 200, `{"enforced":true,"human_items":{"enabled":true,"terminal_answers":true,"auto_defaults":true}}`, humanItemsAccount{Known: true, Enabled: true}},
		{"disabled", 200, `{"enforced":true,"human_items":{"enabled":false,"terminal_answers":true,"auto_defaults":true}}`, humanItemsAccount{Known: true}},
		{"older backend without the field", 200, `{"enforced":true}`, humanItemsAccount{}},
		{"call refused", 403, `{"detail":"forbidden"}`, humanItemsAccount{}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if got := fetchHumanItemsAccount(readinessClient(t, tc.status, tc.body)); got != tc.want {
				t.Fatalf("got %+v, want %+v", got, tc.want)
			}
		})
	}
	if got := fetchHumanItemsAccount(nil); got != (humanItemsAccount{}) {
		t.Fatalf("nil client: %+v", got)
	}
}

func bridgeRegistered(t *testing.T, path string) bool {
	t.Helper()
	servers, _ := readHIDoc(t, path)["mcpServers"].(map[string]interface{})
	_, ok := servers["preloop-ask"]
	return ok
}

func TestHumanItemsGateFollowsTheAccount(t *testing.T) {
	const withBridge = `{"mcpServers":{"preloop-ask":{"type":"stdio","command":"x","args":["mcp-bridge"]}}}`
	for _, tc := range []struct {
		name      string
		account   humanItemsAccount
		requested bool
		start     string
		installed bool
		says      string
	}{
		{"account on, no flag: installed", humanItemsAccount{Known: true, Enabled: true}, false, `{}`, true, "enabled"},
		{"account on, flag: installed", humanItemsAccount{Known: true, Enabled: true}, true, `{}`, true, "enabled"},
		{"account off, flag: refused with a reason", humanItemsAccount{Known: true}, true, `{}`, false, "this account does not have human items turned on"},
		{"account off, flag: an earlier install is removed", humanItemsAccount{Known: true}, true, withBridge, false, "--human-items cannot turn it on"},
		{"account off, no flag: removed quietly", humanItemsAccount{Known: true}, false, withBridge, false, ""},
		{"unknown, flag: nothing changes, says why", humanItemsAccount{}, true, withBridge, true, "could not read whether this account has human items enabled"},
		{"unknown, no flag: nothing changes", humanItemsAccount{}, false, withBridge, true, ""},
		{"unknown, flag, not installed: stays off", humanItemsAccount{}, true, `{}`, false, "not changed"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			p := withHumanItemsPaths(t, inProcessSelfTest)
			writeHIJSON(t, p.mcp, tc.start)
			writeHIJSON(t, p.settings, `{}`)
			var out bytes.Buffer
			if err := applyHumanItemsSetting(tc.account, tc.requested, &out); err != nil {
				t.Fatal(err)
			}
			if got := bridgeRegistered(t, p.mcp); got != tc.installed {
				t.Fatalf("bridge registered = %v, want %v", got, tc.installed)
			}
			if tc.says == "" && out.Len() != 0 {
				t.Fatalf("unexpected output: %s", out.String())
			}
			if !strings.Contains(out.String(), tc.says) {
				t.Fatalf("output %q lacks %q", out.String(), tc.says)
			}
		})
	}
}

// TestOnboardHumanItemsEndToEnd drives the onboarding step from a fake
// approval-readiness response through the real bridge self-test to the
// Claude Code files on disk.
func TestOnboardHumanItemsEndToEnd(t *testing.T) {
	const withBridge = `{"mcpServers":{"preloop":{"type":"http","url":"https://preloop.example.com/mcp/v1","headers":{}},"preloop-ask":{"type":"stdio","command":"x","args":["mcp-bridge"]}}}`
	const plain = `{"mcpServers":{"preloop":{"type":"http","url":"https://preloop.example.com/mcp/v1","headers":{}}}}`
	for _, tc := range []struct {
		name      string
		status    int
		body      string
		start     string
		installed bool
		denied    bool
	}{
		{"account on", 200, `{"human_items":{"enabled":true}}`, plain, true, true},
		{"account off removes an earlier install", 200, `{"human_items":{"enabled":false}}`, withBridge, false, false},
		{"readiness unreadable leaves things alone", 500, `not json`, withBridge, true, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			p := withHumanItemsPaths(t, inProcessSelfTest)
			writeHIJSON(t, p.mcp, tc.start)
			writeHIJSON(t, p.settings, `{}`)
			client := readinessClient(t, tc.status, tc.body)
			if err := onboardHumanItems(client, false, io.Discard); err != nil {
				t.Fatal(err)
			}
			if got := bridgeRegistered(t, p.mcp); got != tc.installed {
				t.Fatalf("bridge registered = %v, want %v", got, tc.installed)
			}
			preloop := readHIDoc(t, p.mcp)["mcpServers"].(map[string]interface{})["preloop"].(map[string]interface{})
			_, header := preloop["headers"].(map[string]interface{})[askUserHeaderName]
			if header != tc.denied {
				t.Fatalf("ask-user header = %v, want %v", header, tc.denied)
			}
			perms, _ := readHIDoc(t, p.settings)["permissions"].(map[string]interface{})
			if got := containsAnyString(asArrayValue(perms["deny"]), askUserBuiltinTool); got != tc.denied {
				t.Fatalf("AskUserQuestion denied = %v, want %v", got, tc.denied)
			}
		})
	}
}
