package cmd

import (
	"bytes"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
)

func TestToolsOnboardNeverStartsClaude(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("uses a Unix executable fixture")
	}
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 needed for the rotating-client stub")
	}
	stub, err := os.ReadFile("testdata/subscription/claude")
	if err != nil {
		t.Fatal(err)
	}
	for _, approvals := range []bool{false, true} {
		name := "mcp-only"
		if approvals {
			name = "governance-only"
		}
		t.Run(name, func(t *testing.T) {
			f := newClaudeSubscriptionFixture(t)
			originalRead := readClaudeCredentialFile
			readClaudeCredentialFile = func(string) ([]byte, error) {
				t.Fatal("tools-only onboarding read the subscription store")
				return nil, nil
			}
			t.Cleanup(func() { readClaudeCredentialFile = originalRead })
			f.home.agent.RuntimeState = string(agentRuntimeStatePresent)
			sel := testSelection("tools")
			if approvals {
				sel = testSelection("native")
			}
			real := newRealOnboardRun(t, f, []AgentConfig{f.home.agent}, sel, "", true)
			real.run.namedSelection = true
			bin := t.TempDir()
			script := bytes.Replace(stub, []byte("/usr/bin/env python3"), []byte(python), 1)
			if err := os.WriteFile(filepath.Join(bin, "claude"), script, 0700); err != nil {
				t.Fatal(err)
			}
			t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
			store := filepath.Join(f.home.home, ".claude", ".credentials.json")
			before := strings.Replace(syntheticClaudeSubscriptionLogin, "4102444800000", "1", 1)
			mustWriteRecoveryFile(t, store, before)
			var uses atomic.Int32
			issuer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				uses.Add(1)
				http.Error(w, `{"error":"invalid_grant"}`, http.StatusBadRequest)
			}))
			defer issuer.Close()
			starts := filepath.Join(bin, "starts")
			t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
			t.Setenv("TEST_SUBSCRIPTION_TOKEN_URL", issuer.URL)
			t.Setenv("TEST_CLAUDE_STARTS", starts)
			t.Setenv("TEST_CLAUDE_STORE", store)
			t.Setenv("TEST_CLAUDE_TIME_MS", "2")
			if err := real.run.execute(); err != nil {
				t.Fatal(err)
			}
			after, err := os.ReadFile(store)
			if err != nil || string(after) != before || uses.Load() != 0 {
				t.Error("onboard touched the expired subscription")
			}
			if _, err := os.Stat(starts); !os.IsNotExist(err) {
				t.Error("onboard started Claude")
			}
		})
	}
}

func TestClaudeHookSyncWithModelRoutingDisabled(t *testing.T) {
	f := newClaudeSyncFixture(t)
	state := f.state()
	state.ModelRoutingDisabled = true
	readClaudeKeychainBlobForSync = func() (string, error) {
		t.Fatal("routing-disabled sync read the local login")
		return "", nil
	}
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	maybeSyncClaudeOAuthFromHook(false)
	if len(f.requests) != 0 {
		t.Fatal("routing-disabled hook contacted the credential API")
	}
}

func TestClaudeUserRegistrationClearsShadowingProjectEntries(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	root := t.TempDir()
	t.Chdir(root)
	root, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	user := filepath.Join(home, ".claude.json")
	mustWriteRecoveryFile(t, user, `{"projects":{`+strconv.Quote(root)+`:{"mcpServers":{"preloop":{},"local-other":{}}}}}`)
	project := filepath.Join(root, ".mcp.json")
	mustWriteRecoveryFile(t, project, `{"mcpServers":{"preloop":{},"project-other":{}}}`)
	agent := AgentConfig{Name: "Claude Code", ConfigPath: user}
	if err := syncClaudeCodeManagedMCPServer(agent, "https://example.com", "synthetic"); err != nil {
		t.Fatal(err)
	}
	doc, err := loadJSONDocument(user)
	if err != nil || lookupValue(doc, "projects", root, "mcpServers", "preloop") != nil || lookupValue(doc, "projects", root, "mcpServers", "local-other") == nil || lookupValue(doc, "mcpServers", "preloop") == nil {
		t.Fatal("user or local scope is incorrect")
	}
	projectDoc, err := loadJSONDocument(project)
	if err != nil || lookupValue(projectDoc, "mcpServers", "preloop") != nil || lookupValue(projectDoc, "mcpServers", "project-other") == nil {
		t.Fatal("project scope is incorrect")
	}
}

func TestClaudeUserRegistrationSurvivesProjectCleanupErrors(t *testing.T) {
	for _, tt := range []string{"malformed", "read-only"} {
		t.Run(tt, func(t *testing.T) {
			project := t.TempDir()
			t.Chdir(project)
			path := filepath.Join(project, ".mcp.json")
			body := "{"
			if tt == "read-only" {
				body = `{"mcpServers":{"preloop":{}}}`
			}
			mustWriteRecoveryFile(t, path, body)
			if tt == "read-only" {
				t.Cleanup(func() { _ = os.Chmod(path, 0600) })
				if err := os.Chmod(path, 0444); err != nil {
					t.Fatal(err)
				}
			}
			user := filepath.Join(t.TempDir(), ".claude.json")
			agent := AgentConfig{Name: "Claude Code", ConfigPath: user}
			for _, token := range []string{"synthetic", ""} {
				if err := updateClaudeUserMCPRegistration(agent, "https://example.com", token); err != nil {
					t.Fatal(err)
				}
				doc, err := loadJSONDocument(user)
				if err != nil || (lookupValue(doc, "mcpServers", "preloop") != nil) != (token != "") {
					t.Fatal("incorrect user registration")
				}
			}
			if after, err := os.ReadFile(path); err != nil || string(after) != body {
				t.Fatal("project configuration was modified")
			}
		})
	}
}
