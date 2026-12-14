package cmd

import (
	"bytes"
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/testenv"
	"github.com/spf13/cobra"
)

func TestPermissionHookTLSHandshake(t *testing.T) {
	for _, tc := range []struct {
		name     string
		stalls   int32
		decision string
		failOpen bool
	}{
		{"retry then allow", 1, "allow", false},
		{"retry then deny", 1, "deny", true},
		{"both time out", 2, "deny", false},
		{"timeout stays closed", 2, "deny", true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			home := t.TempDir()
			testenv.SetHome(t, home)
			shortWaitNotice(t)
			out := captureWaitNoticeStderr(t)
			t.Setenv("PRELOOP_HOOK_TIMINGS", "1")
			var handshakes, posts, expires atomic.Int32
			release := make(chan struct{})
			server := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path != permissionCheckPath {
					expires.Add(1)
					http.NotFound(w, r)
					return
				}
				posts.Add(1)
				if r.Method != "POST" || r.Header.Get("Authorization") != "Bearer agt_synthetic" {
					t.Error("wrong request")
				}
				_, _ = io.WriteString(w, `{"decision":"`+tc.decision+`"}`)
			}))
			server.Config.ErrorLog = log.New(io.Discard, "", 0)
			server.TLS = &tls.Config{GetConfigForClient: func(*tls.ClientHelloInfo) (*tls.Config, error) {
				if handshakes.Add(1) <= tc.stalls {
					<-release
				}
				return nil, nil
			}}
			server.StartTLS()
			defer server.Close()
			defer close(release)
			transport := server.Client().Transport.(*http.Transport).Clone()
			transport.TLSHandshakeTimeout = 100 * time.Millisecond
			previous := http.DefaultTransport
			http.DefaultTransport = transport
			defer func() { http.DefaultTransport = previous; transport.CloseIdleConnections() }()
			writeTestPermissionCredential(t, home, "codex-agent", permissionHookCredential{BaseURL: server.URL, Token: "agt_synthetic", Source: permissionSourceCodexCLI, TimeoutSeconds: 300})
			result := resolvePermissionDecision(permissionSourceCodexCLI, []byte(`{"tool_name":"Bash","tool_input":{"command":"sensitive-input"}}`), tc.failOpen)
			if result.Behavior != tc.decision || handshakes.Load() != 2 || posts.Load() != 2-tc.stalls || expires.Load() != 0 {
				t.Fatalf("decision=%+v handshakes=%d posts=%d expires=%d", result, handshakes.Load(), posts.Load(), expires.Load())
			}
			if tc.stalls == 2 && !strings.Contains(result.Reason, "TLS handshake timeout") {
				t.Fatalf("wrong failure: %s", result.Reason)
			}
			msg := out.String()
			for _, key := range []string{"dns=", "tcp=", "tls=", "response=", "attempt=2"} {
				if !strings.Contains(msg, key) {
					t.Errorf("missing %s in %q", key, msg)
				}
			}
			for _, secret := range []string{"waiting for approval", "agt_synthetic", "sensitive-input", server.URL} {
				if strings.Contains(msg, secret) {
					t.Errorf("unexpected diagnostic: %s", msg)
				}
			}
		})
	}
}

func TestPermissionHookNeverReplaysSubmittedPOST(t *testing.T) {
	var posts atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		posts.Add(1)
		http.Redirect(w, r, "/other", http.StatusTemporaryRedirect)
	}))
	defer server.Close()
	_, err := callPermissionCheck(server.URL, "agt_synthetic", permissionCheckRequest{ToolName: "Bash"}, time.Second)
	if err == nil || posts.Load() != 1 {
		t.Fatalf("err=%v posts=%d", err, posts.Load())
	}
}

func TestPermissionHookTLSUntrustedCertificate(t *testing.T) {
	var attempts atomic.Int32
	server := httptest.NewUnstartedServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) { t.Error("unexpected request") }))
	server.Config.ErrorLog = log.New(io.Discard, "", 0)
	server.TLS = &tls.Config{GetConfigForClient: func(*tls.ClientHelloInfo) (*tls.Config, error) { attempts.Add(1); return nil, nil }}
	server.StartTLS()
	defer server.Close()
	_, err := callPermissionCheck(server.URL, "agt_synthetic", permissionCheckRequest{}, time.Second)
	var unavailable *permissionCheckUnavailableError
	if err == nil || attempts.Load() != 1 || errors.As(err, &unavailable) || errors.Is(err, errPermissionWaitExpired) {
		t.Fatalf("untrusted certificate must fail closed once: attempts=%d err=%v", attempts.Load(), err)
	}
}

func TestPermissionHookTLSSharedDeadline(t *testing.T) {
	// Both failures consume the same deadline. A connection timeout must
	// never expire a proposed approval that has not reached the server.
	var attempts atomic.Int32
	server := httptest.NewUnstartedServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) { t.Error("unexpected request") }))
	server.Config.ErrorLog = log.New(io.Discard, "", 0)
	release := make(chan struct{})
	server.TLS = &tls.Config{GetConfigForClient: func(*tls.ClientHelloInfo) (*tls.Config, error) { attempts.Add(1); <-release; return nil, nil }}
	server.StartTLS()
	defer server.Close()
	defer close(release)
	transport := server.Client().Transport.(*http.Transport).Clone()
	transport.TLSHandshakeTimeout = 200 * time.Millisecond
	previous := http.DefaultTransport
	http.DefaultTransport = transport
	defer func() { http.DefaultTransport = previous; transport.CloseIdleConnections() }()
	_, err := callPermissionCheck(server.URL, "agt_synthetic", permissionCheckRequest{}, 320*time.Millisecond)
	if attempts.Load() != 2 || !errors.Is(err, context.DeadlineExceeded) || errors.Is(err, errPermissionWaitExpired) {
		t.Fatalf("expected shared connection deadline: attempts=%d err=%v", attempts.Load(), err)
	}
}

func TestPermissionHookNoRetryAfterWrite(t *testing.T) {
	var posts atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		posts.Add(1)
		conn, _, err := w.(http.Hijacker).Hijack()
		if err != nil {
			t.Error(err)
			return
		}
		_ = conn.Close()
	}))
	defer server.Close()
	_, err := callPermissionCheck(server.URL, "agt_synthetic", permissionCheckRequest{}, time.Second)
	if err == nil || posts.Load() != 1 || errors.Is(err, errPermissionWaitExpired) {
		t.Fatalf("err=%v posts=%d", err, posts.Load())
	}
}

func TestPermissionHookTLSOptions(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	t.Setenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED", "")
	var calls atomic.Int32
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		_, _ = io.WriteString(w, `{"decision":"deny","reason":"server decision"}`)
	}))
	defer server.Close()
	transport := server.Client().Transport.(*http.Transport).Clone()
	transport.TLSHandshakeTimeout = time.Nanosecond
	previous := http.DefaultTransport
	http.DefaultTransport = transport
	defer func() { http.DefaultTransport = previous; transport.CloseIdleConnections() }()
	agent := AgentConfig{Name: "Codex CLI", ConfigPath: filepath.Join(home, "config.toml")}
	path, err := permissionHookCredentialPath(agent)
	if err != nil {
		t.Fatal(err)
	}
	principal := filepath.Base(filepath.Dir(path))
	set := func(seconds int) {
		writeTestPermissionCredential(t, home, principal, permissionHookCredential{Source: permissionSourceCodexCLI, BaseURL: server.URL, Token: "agt_synthetic", TLSHandshakeTimeoutSeconds: &seconds})
	}
	run := func(flag string, want bool) {
		t.Helper()
		cmd := &cobra.Command{}
		cmd.Flags().String("source", "codex_cli", "")
		cmd.Flags().String("credential-file", "", "")
		cmd.Flags().String("tls-handshake-timeout", "", "")
		_ = cmd.Flags().Set("credential-file", path)
		if flag != "" {
			_ = cmd.Flags().Set("tls-handshake-timeout", flag)
		}
		cmd.SetIn(strings.NewReader(`{"tool_name":"Bash","tool_input":{"command":"ls"}}`))
		var out bytes.Buffer
		cmd.SetOut(&out)
		before := calls.Load()
		if err := runAgentsPermissionHook(cmd, nil); err != nil {
			t.Fatal(err)
		}
		if strings.Contains(out.String(), "server decision") != want || (calls.Load() > before) != want || !strings.Contains(out.String(), "deny") {
			t.Fatalf("flag=%s expected request=%v got %s", flag, want, out.String())
		}
		if transport.TLSHandshakeTimeout != time.Nanosecond {
			t.Fatal("mutated shared transport")
		}
	}
	set(3)
	if err = writePermissionHookCredential(agent, permissionSourceCodexCLI, server.URL, "agt_new", 300, nil, ""); err != nil {
		t.Fatal(err)
	}
	run("", true)
	run("0s", false)
	run("invalid", false)
	run("1ns", false)
	set(0)
	run("", false)
	run("3s", true)
	for _, invalid := range []int{0, -1, int(^uint(0) >> 1)} {
		if invalid > 0 && int64(invalid) <= int64((1<<63-1)/time.Second) {
			continue
		}
		set(invalid)
		if err := writePermissionHookCredential(agent, permissionSourceCodexCLI, server.URL, "agt_new", 300, nil, ""); err != nil {
			t.Fatal(err)
		}
		raw, err := os.ReadFile(path)
		var refreshed permissionHookCredential
		if err != nil || json.Unmarshal(raw, &refreshed) != nil || refreshed.TLSHandshakeTimeoutSeconds != nil {
			t.Fatalf("refresh preserved invalid TLS setting %d", invalid)
		}
	}
}

func TestDialTimeoutBlocksWithFailOpen(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	writeTestPermissionCredential(t, home, "codex-agent", permissionHookCredential{Source: permissionSourceCodexCLI, BaseURL: "https://localhost", Token: "agt_synthetic"})
	previous := http.DefaultTransport
	defer func() { http.DefaultTransport = previous }()
	var attempts atomic.Int32
	http.DefaultTransport = &http.Transport{DialContext: func(context.Context, string, string) (net.Conn, error) {
		attempts.Add(1)
		return nil, os.ErrDeadlineExceeded
	}}
	result := resolvePermissionDecision(permissionSourceCodexCLI, []byte(`{"tool_name":"Bash","tool_input":{"command":"ls"}}`), true)
	if result.Behavior != "deny" || attempts.Load() != 1 {
		t.Fatalf("got %s after %d attempts", result.Behavior, attempts.Load())
	}
}
