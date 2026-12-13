package cmd

import (
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/testenv"
)

func TestCustomCodexControl(t *testing.T) {
	if runtime.GOOS != "darwin" && runtime.GOOS != "linux" {
		t.Skip("requires service manager support")
	}
	const id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
	const other = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
	for _, tc := range []string{"success", "wrong-key", "different-mcp", "different-server", "wrong-kind", "existing-unit", "existing-config", "standard-source"} {
		t.Run(tc, func(t *testing.T) {
			home := t.TempDir()
			testenv.SetHome(t, home)
			t.Setenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED", "")
			profile := filepath.Join(home, "profile & test")
			t.Setenv("CODEX_HOME", profile)
			if err := os.MkdirAll(profile, 0700); err != nil {
				t.Fatal(err)
			}
			write := func(path, body string) {
				if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
					t.Fatal(err)
				}
				if err := os.WriteFile(path, []byte(body), 0600); err != nil {
					t.Fatal(err)
				}
			}
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method != "GET" {
					t.Error("unexpected enrollment mutation")
					w.WriteHeader(400)
					return
				}
				switch r.URL.Path {
				case api.RESTPrefix + "/agents/" + id:
					kind, source := "codex", "custom"
					if tc == "wrong-kind" {
						kind = "claude_code"
					}
					if tc == "standard-source" {
						source = "codex"
					}
					fmt.Fprintf(w, `{"agent":{"id":%q,"agent_kind":%q,"session_source_type":%q,"session_source_id":"profile-one","lifecycle_state":"active"}}`, id, kind, source)
				case api.RESTPrefix + "/agents/enrollment/identity":
					bound := other
					if r.Header.Get("Authorization") == "Bearer profile-key" && tc != "wrong-key" {
						bound = id
					}
					fmt.Fprintf(w, `{"agent_id":%q}`, bound)
				default:
					t.Errorf("unexpected path %s", r.URL.Path)
					w.WriteHeader(404)
				}
			}))
			defer server.Close()
			base := server.URL
			if tc == "different-server" {
				base = "https://example.com"
			}
			cred := filepath.Join(home, "private.json")
			write(cred, fmt.Sprintf(`{"source":"codex_cli","base_url":%q,"token":"profile-key"}`, base))
			cfg := ""
			if tc == "different-mcp" {
				cfg = `[mcp_servers.preloop.http_headers]
Authorization="Bearer other-key"`
			}
			write(filepath.Join(profile, "config.toml"), cfg)
			standard := filepath.Join(home, ".codex", "preloop-control.json")
			write(standard, "unchanged")
			spec := codexAgentControlSidecarSpec()
			if tc == "existing-unit" {
				write(agentControlSidecarServiceFile(spec), "other service")
			}
			if tc == "existing-config" {
				write(spec.ConfigPath(), `{"managed_agent_id":"other"}`)
			}
			install := agentControlSidecarServiceInstaller
			t.Cleanup(func() { agentControlSidecarServiceInstaller = install })
			installed := false
			agentControlSidecarServiceInstaller = func(s agentControlSidecarSpec, _ io.Writer) error {
				installed = true
				env := agentControlSidecarServiceEnvFor(s)
				if !strings.Contains(renderAgentControlSidecarSystemd(s, "preloop", env), systemdQuote("CODEX_HOME="+profile)) || !strings.Contains(renderAgentControlSidecarLaunchd(s, "preloop", env), "<key>CODEX_HOME</key><string>"+xmlEscapeAttr(profile)+"</string>") {
					t.Error("service lost profile")
				}
				return nil
			}
			err := enableCustomCodexControl(api.NewClientWithToken(server.URL, "operator"), id, cred, io.Discard)
			if data, _ := os.ReadFile(standard); string(data) != "unchanged" {
				t.Fatal("default profile changed")
			}
			if tc != "success" {
				if err == nil || installed {
					t.Fatal("unexpected install")
				}
				if tc != "existing-config" {
					if _, err := os.Stat(spec.ConfigPath()); !os.IsNotExist(err) {
						t.Fatal("wrote control config")
					}
				}
				return
			}
			if err != nil || !installed {
				t.Fatalf("install: %v", err)
			}
			control, ok := readPreloopControlFile(spec.ConfigPath())
			if !ok || control["managed_agent_id"] != id || control["runtime_principal_id"] != "profile-one" || control["runtime"] != "codex" || control["codex_home"] != profile || control["bearer_token"] != "profile-key" {
				t.Fatal("incorrect binding")
			}
		})
	}
}

func TestCustomCodexControlRefresh(t *testing.T) {
	spec := codexAgentControlSidecarSpec()
	daemon, install, _ := stubCodexEnable(t, nil)
	unit := agentControlSidecarServiceFile(spec)
	if unit == "" {
		t.Skip("requires service manager support")
	}
	home := filepath.Join(t.TempDir(), "custom & work")
	env := agentControlSidecarServiceEnv{CodexHome: home}
	body := renderAgentControlSidecarSystemd(spec, "preloop", env)
	if runtime.GOOS == "darwin" {
		body = renderAgentControlSidecarLaunchd(spec, "preloop", env)
	}
	if err := os.MkdirAll(filepath.Dir(unit), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(unit, []byte(body), 0600); err != nil {
		t.Fatal(err)
	}
	codexSidecarAppServerDaemon = true
	for _, wrong := range []string{"", "relative", home + "-other", home + "/../sibling"} {
		t.Setenv("CODEX_HOME", wrong)
		if err := runCodexSidecarEnable(codexSidecarEnableCmd, nil); err == nil || !strings.Contains(err.Error(), "CODEX_HOME") {
			t.Fatalf("accepted %q: %v", wrong, err)
		}
	}
	if *daemon != 0 || *install != 0 {
		t.Fatal("modified service before verifying profile")
	}
	t.Setenv("CODEX_HOME", home)
	if err := checkCodexServiceHome(spec); err != nil {
		t.Fatal(err)
	}
}
