package cmd

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"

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
	if err := applyHumanItemsSetting(true, &out); err != nil {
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

	if err := applyHumanItemsSetting(false, io.Discard); err != nil {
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
