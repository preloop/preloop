package cmd

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/testenv"
	"github.com/spf13/cobra"
)

func profileHookResult(t *testing.T, path string) string {
	t.Helper()
	cmd := &cobra.Command{}
	cmd.Flags().String("source", "codex_cli", "")
	cmd.Flags().String("hook-event", "PreToolUse", "")
	cmd.Flags().String("credential-file", "", "")
	if err := cmd.Flags().Set("credential-file", path); err != nil {
		t.Fatal(err)
	}
	cmd.SetIn(strings.NewReader(`{"tool_name":"Bash","tool_input":{"command":"ls"},"session_id":"same-session"}`))
	var out bytes.Buffer
	cmd.SetOut(&out)
	if err := runAgentsPermissionHook(cmd, nil); err != nil {
		t.Fatal(err)
	}
	return out.String()
}

func TestPermissionHookCredentialFile(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	t.Setenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED", "")
	var calls, acks, wrong atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer selected" {
			wrong.Add(1)
		}
		if strings.HasSuffix(r.URL.Path, "/notes/ack") {
			acks.Add(1)
			return
		}
		calls.Add(1)
		_ = json.NewEncoder(w).Encode(map[string]any{"decision": "deny", "reason": "selected-policy", "operator_note": `<operator-note id="123">text</operator-note>`})
	}))
	defer server.Close()
	cred := permissionHookCredential{Source: permissionSourceCodexCLI, Token: "selected", BaseURL: server.URL, TimeoutSeconds: 300}
	path := filepath.Join(home, "selected.json")
	write := func(c permissionHookCredential) {
		b, _ := json.Marshal(c)
		if err := writePrivateHookFile(path, b); err != nil {
			t.Fatal(err)
		}
	}
	write(cred)
	other := cred
	other.Token = "ambient"
	writeTestPermissionCredential(t, home, "other", other)
	defaultNoteRoute.spoolOperatorNote(permissionSourceCodexCLI, "same-session", "unrelated note")
	if _, err := setApprovalsPause("", time.Hour); err != nil {
		t.Fatal(err)
	}
	got := profileHookResult(t, path)
	if !strings.Contains(got, "selected-policy") || strings.Contains(got, "unrelated note") || wrong.Load() != 0 || calls.Load() != 1 || acks.Load() != 1 {
		t.Fatalf("unbound hook: %s requests=%d receipts=%d wrong=%d", got, calls.Load(), acks.Load(), wrong.Load())
	}
	if len(defaultNoteRoute.drainOperatorNoteSpool(permissionSourceCodexCLI, "same-session", "")) != 1 {
		t.Fatal("drained ambient notes")
	}
	reject := func(p string) {
		t.Helper()
		got := profileHookResult(t, p)
		if !strings.Contains(got, `"permissionDecision":"deny"`) || strings.Contains(got, "selected-policy") || calls.Load() != 1 || acks.Load() != 1 || wrong.Load() != 0 {
			t.Fatalf("failed to isolate invalid profile: %s", got)
		}
	}
	reject("")
	reject("relative.json")
	reject(path + ".missing")
	if runtime.GOOS != "windows" {
		if err := os.Symlink(path, path+".link"); err != nil {
			t.Fatal(err)
		}
		reject(path + ".link")
		if err := os.Chmod(path, 0644); err != nil {
			t.Fatal(err)
		}
		reject(path)
		if err := os.Chmod(path, 0600); err != nil {
			t.Fatal(err)
		}
	}
	for _, bad := range []permissionHookCredential{
		{Source: permissionSourceClaudeCode, Token: "selected", BaseURL: server.URL},
		{Source: permissionSourceCodexCLI, BaseURL: server.URL},
		{Source: permissionSourceCodexCLI, Token: "selected", BaseURL: "http://example.com"},
	} {
		write(bad)
		reject(path)
	}
	write(cred)
	t.Setenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED", "1")
	reject(path)
}

func TestProfileNoteSurvivesTokenRotation(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	path := filepath.Join(home, "profile.json")
	route := func(token string) permissionRoute {
		b, _ := json.Marshal(permissionHookCredential{Token: token, Source: permissionSourceCodexCLI, BaseURL: "https://localhost"})
		if err := writePrivateHookFile(path, b); err != nil {
			t.Fatal(err)
		}
		r, err := pinnedPermissionRoute(path, permissionSourceCodexCLI)
		if err != nil {
			t.Fatal(err)
		}
		return r
	}
	route("original").spoolOperatorNote(permissionSourceCodexCLI, "session", "pending note")
	notes := route("rotated").drainOperatorNoteSpool(permissionSourceCodexCLI, "session", "")
	if len(notes) != 1 || notes[0] != "pending note" {
		t.Fatalf("lost pending note after rotation: %v", notes)
	}
}
