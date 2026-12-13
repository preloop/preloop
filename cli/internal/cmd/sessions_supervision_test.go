package cmd

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/spf13/cobra"
)

const supervisionFixtureTree = `[
  {"id":"parent","alias":"conductor"},
  {"id":"live","parent_session_id":"parent","spawn_id":"live-spawn","alias":"review","supervision_state":"running"},
  {"id":"done","parent_session_id":"parent","spawn_id":"done-spawn","alias":"checked","supervision_state":"completed","exited":true},
  {"id":"failed","parent_session_id":"live","spawn_id":"failed-spawn","alias":"checks","supervision_state":"never_started","exited":true}
]`

func supervisionCommand(t *testing.T, handler http.HandlerFunc) (*cobra.Command, *bytes.Buffer) {
	t.Helper()
	server := httptest.NewServer(handler)
	t.Cleanup(server.Close)
	t.Setenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED", "1")
	t.Setenv("PRELOOP_FLOW_API_URL", server.URL)
	t.Setenv("PRELOOP_FLOW_TOKEN", "test-token")
	t.Setenv(parentSessionEnvVar, "parent")
	t.Setenv(currentSessionEnvVar, "")
	t.Setenv("CODEX_THREAD_ID", "")
	t.Setenv("CURSOR_CONVERSATION_ID", "")
	previousURL, previousToken := FlagURL, FlagToken
	FlagURL, FlagToken = "", ""
	t.Cleanup(func() { FlagURL, FlagToken = previousURL, previousToken })
	cmd := &cobra.Command{}
	cmd.SetContext(context.Background())
	var output bytes.Buffer
	cmd.SetOut(&output)
	cmd.SetErr(&output)
	return cmd, &output
}

func TestSessionsTreeAttentionIncludesAncestors(t *testing.T) {
	cmd, output := supervisionCommand(t, func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != runtimeSessionsPath+"/parent/tree" {
			t.Errorf("unexpected tree path %q", r.URL.Path)
		}
		_, _ = w.Write([]byte(supervisionFixtureTree))
	})
	cmd.Flags().Bool("attention", true, "")
	cmd.Flags().Bool("json", true, "")
	if err := runSessionsTree(cmd, nil); err != nil {
		t.Fatal(err)
	}
	var nodes []supervisionNode
	if err := json.Unmarshal(output.Bytes(), &nodes); err != nil {
		t.Fatal(err)
	}
	if len(nodes) != 3 || nodes[0].ID != "parent" || nodes[1].ID != "live" || nodes[2].ID != "failed" {
		t.Fatalf("unexpected attention tree: %+v", nodes)
	}
}

func TestSessionsWaitExitCodes(t *testing.T) {
	for _, tt := range []struct {
		name     string
		tree     string
		until    string
		children bool
		code     int
		text     string
	}{
		{
			name: "descendant attention", tree: supervisionFixtureTree, until: "attention",
			code: 2, text: "checks [never_started]",
		},
		{
			name: "ignore grandchild", tree: supervisionFixtureTree, until: "attention",
			children: true, code: 124,
		},
		{
			name: "done", tree: `[{"id":"parent"},{"id":"child","parent_session_id":"parent","exited":true}]`,
			until: "done", children: true, text: "child [ended]",
		},
	} {
		t.Run(tt.name, func(t *testing.T) {
			cmd, out := supervisionCommand(t, func(w http.ResponseWriter, _ *http.Request) {
				_, _ = w.Write([]byte(tt.tree))
			})
			cmd.Flags().String("until", tt.until, "")
			cmd.Flags().Bool("children", tt.children, "")
			cmd.Flags().Duration("timeout", 100*time.Millisecond, "")
			err := runSessionsWait(cmd, nil)
			if got := ProcessExitCode(err); got != tt.code {
				t.Fatalf("exit code %d, want %d: %v", got, tt.code, err)
			}
			if !strings.Contains(out.String(), tt.text) {
				t.Fatalf("expected %q in %q", tt.text, out.String())
			}
		})
	}
}

func TestSessionsStopTargetsLiveChild(t *testing.T) {
	for _, tt := range []struct {
		name      string
		target    string
		duplicate bool
		err       string
	}{
		{name: "alias", target: "review"},
		{name: "runtime id", target: "live"},
		{name: "spawn id", target: "live-spawn"},
		{name: "ambiguous alias", target: "review", duplicate: true, err: "ambiguous"},
		{name: "exited child", target: "done", err: "no live child"},
	} {
		t.Run(tt.name, func(t *testing.T) {
			stopped := make(chan map[string]string, 1)
			cmd, _ := supervisionCommand(t, func(w http.ResponseWriter, r *http.Request) {
				if r.Method == http.MethodGet {
					tree := supervisionFixtureTree
					if tt.duplicate {
						tree = strings.TrimSuffix(tree, "]") + `,{"id":"other","spawn_id":"other-spawn","alias":"review"}]`
					}
					_, _ = w.Write([]byte(tree))
					return
				}
				if r.URL.Path != runtimeSessionsPath+"/live-spawn/stop" {
					t.Errorf("unexpected stop path %q", r.URL.Path)
				}
				var payload map[string]string
				if err := json.NewDecoder(r.Body).Decode(&payload); err != nil {
					t.Error(err)
				}
				stopped <- payload
				w.WriteHeader(http.StatusNoContent)
			})
			cmd.Flags().String("reason", "Done elsewhere", "")
			err := runSessionsStop(cmd, []string{tt.target})
			if tt.err != "" {
				if err == nil || !strings.Contains(err.Error(), tt.err) {
					t.Fatalf("got %v, want %q", err, tt.err)
				}
				if len(stopped) != 0 {
					t.Fatal("sent a stop for an invalid target")
				}
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			select {
			case body := <-stopped:
				if body["parent_session_id"] != "parent" || body["reason"] != "Done elsewhere" {
					t.Fatalf("unexpected stop payload %+v", body)
				}
			default:
				t.Fatal("missing stop request")
			}
		})
	}
}

func TestSessionsCompleteMissingTicketRequiresParentReconciliation(t *testing.T) {
	cmd, _ := supervisionCommand(t, func(w http.ResponseWriter, _ *http.Request) {
		t.Error("missing ticket must not trigger discovery or declaration")
		w.WriteHeader(http.StatusForbidden)
	})
	t.Setenv(spawnTicketEnvVar, "")
	t.Setenv(sessionAliasEnvVar, "reused-alias")
	cmd.Flags().String("session", "", "")
	cmd.Flags().String("state", "clean", "")
	cmd.Flags().String("summary", "Review finished", "")
	err := runSessionsComplete(cmd, nil)
	if err == nil {
		t.Fatal("accepted an outcome without a ticket or explicit target")
	}
	for _, hint := range []string{spawnTicketEnvVar, "parent", "preloop sessions tree --json", "preloop sessions complete --session <spawn_id>", "--state"} {
		if !strings.Contains(err.Error(), hint) {
			t.Errorf("missing recovery hint %q", hint)
		}
	}
}

func TestSessionsCompleteSendsOutcomeAndTarget(t *testing.T) {
	for _, tt := range []struct{ session, ticket string }{
		{"", "example-ticket"},
		{"child", "example-ticket"},
		{"done-spawn", ""},
	} {
		session := tt.session
		t.Run("session="+session, func(t *testing.T) {
			sent := make(chan map[string]any, 1)
			cmd, _ := supervisionCommand(t, func(w http.ResponseWriter, r *http.Request) {
				if !strings.HasSuffix(r.URL.Path, "/agents/session-outcome") {
					t.Errorf("unexpected complete path %q", r.URL.Path)
				}
				var body map[string]any
				if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
					t.Error(err)
				}
				sent <- body
				w.WriteHeader(http.StatusNoContent)
			})
			t.Setenv(spawnTicketEnvVar, tt.ticket)
			summary := filepath.Join(t.TempDir(), "summary.txt")
			if err := os.WriteFile(summary, []byte("Review finished\n"), 0600); err != nil {
				t.Fatal(err)
			}
			cmd.Flags().String("session", session, "")
			cmd.Flags().String("state", "clean", "")
			cmd.Flags().String("summary", "", "")
			cmd.Flags().String("summary-file", summary, "")
			cmd.Flags().String("question", "", "")
			cmd.Flags().StringArray("pr", []string{"https://example.test/pull/42"}, "")
			if err := runSessionsComplete(cmd, nil); err != nil {
				t.Fatal(err)
			}
			select {
			case body := <-sent:
				prs, _ := body["pull_requests"].([]any)
				if body["summary"] != "Review finished" || body["state"] != "clean" ||
					len(prs) != 1 || prs[0] != "https://example.test/pull/42" {
					t.Fatal("unexpected outcome fields")
				}
				if session == "" && body["ticket"] != "example-ticket" {
					t.Fatal("worker outcome lacks the claim ticket")
				}
				if session != "" && (body["ticket"] != nil || body["session_id"] != session || body["parent_session_id"] != "parent") {
					t.Fatal("named outcome did not use the conductor and child ids")
				}
			default:
				t.Fatal("missing outcome request")
			}
		})
	}
}
