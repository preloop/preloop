//go:build unix

package cmd

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/spf13/cobra"
)

func TestSupervisedSpawnReportsProcessExit(t *testing.T) {
	exits := make(chan map[string]int, 1)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path == spawnAPIPath:
			_, _ = w.Write([]byte(`{"id":"spawn-example","ticket":"worker-ticket"}`))
		case strings.HasSuffix(r.URL.Path, "/heartbeat"):
			_, _ = w.Write([]byte(`{"stop_requested":false}`))
		case strings.HasSuffix(r.URL.Path, "/exit"):
			var facts map[string]int
			if err := json.NewDecoder(r.Body).Decode(&facts); err != nil {
				t.Error(err)
			}
			exits <- facts
			w.WriteHeader(http.StatusNoContent)
		default:
			t.Errorf("unexpected path: %s", r.URL.Path)
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer server.Close()
	t.Setenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED", "1")
	t.Setenv("PRELOOP_FLOW_API_URL", server.URL)
	t.Setenv("PRELOOP_FLOW_TOKEN", "test-token")
	t.Setenv(parentSessionEnvVar, "parent-runtime")
	t.Setenv(currentSessionEnvVar, "")
	t.Setenv("CODEX_THREAD_ID", "")
	t.Setenv("CURSOR_CONVERSATION_ID", "")

	command := &cobra.Command{}
	command.SetContext(context.Background())
	for _, name := range []string{"session", "alias", "task", "harness", "model"} {
		command.Flags().String(name, "", "")
	}
	var out bytes.Buffer
	command.SetOut(&out)
	command.SetErr(&out)
	err := runSupervisedSpawn(command, []string{"sh", "-c", `printf '%s|%s' "$PRELOOP_PARENT_SESSION_ID" "$PRELOOP_SPAWN_TICKET"; exit 7`})
	if code := ProcessExitCode(err); code != 7 {
		t.Fatalf("exit status = %d, want 7 (error %v)", code, err)
	}
	if got := out.String(); got != "parent-runtime|worker-ticket" {
		t.Fatalf("unexpected worker environment: %s", got)
	}
	select {
	case facts := <-exits:
		if facts["exit_code"] != 7 {
			t.Fatalf("unexpected exit report: %v", facts)
		}
	default:
		t.Fatal("supervisor returned without reporting exit")
	}
}

func TestRemoteSpawnUsesControllerLineage(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path == spawnAPIPath+"/handoff":
			var handoff map[string]string
			if err := json.NewDecoder(r.Body).Decode(&handoff); err != nil {
				t.Error(err)
			}
			if handoff["handoff"] != "example-transfer" {
				t.Error("remote supervisor did not carry the controller's transfer")
			}
			_, _ = w.Write([]byte(`{"id":"spawn-example","ticket":"worker-ticket","parent_session_id":"controller","alias":"remote-worker"}`))
		case strings.HasSuffix(r.URL.Path, "/heartbeat"):
			_, _ = w.Write([]byte(`{"stop_requested":false}`))
		case strings.HasSuffix(r.URL.Path, "/exit"):
			w.WriteHeader(http.StatusNoContent)
		default:
			t.Errorf("unexpected path: %s", r.URL.Path)
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer server.Close()
	t.Setenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED", "1")
	t.Setenv("PRELOOP_FLOW_API_URL", server.URL)
	t.Setenv("PRELOOP_FLOW_TOKEN", "test-token")
	t.Setenv(supervisorHandoffEnvVar, "example-transfer")
	t.Setenv(parentSessionEnvVar, "")
	t.Setenv(currentSessionEnvVar, "")
	t.Setenv("CODEX_THREAD_ID", "")
	t.Setenv("CURSOR_CONVERSATION_ID", "")

	command := &cobra.Command{}
	command.SetContext(context.Background())
	for _, name := range []string{"session", "alias", "task", "harness", "model"} {
		command.Flags().String(name, "", "")
	}
	var out bytes.Buffer
	command.SetOut(&out)
	command.SetErr(&out)
	err := runSupervisedSpawn(command, []string{"sh", "-c", `printf '%s|%s|%s' "$PRELOOP_PARENT_SESSION_ID" "$PRELOOP_SESSION_ALIAS" "${PRELOOP_SUPERVISOR_HANDOFF:-unset}"`})
	if err != nil {
		t.Fatal(err)
	}
	if got := out.String(); got != "controller|remote-worker|unset" {
		t.Fatalf("unexpected worker environment: %s", got)
	}
}

func TestSpawnFallsBackToLineageOnServerWithoutSupervision(t *testing.T) {
	for _, status := range []int{http.StatusMethodNotAllowed, http.StatusNotFound} {
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.URL.Path != spawnAPIPath {
				t.Errorf("unexpected path: %s", r.URL.Path)
			}
			w.WriteHeader(status)
			_, _ = w.Write([]byte(`{"detail":"` + http.StatusText(status) + `"}`))
		}))
		t.Setenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED", "1")
		t.Setenv("PRELOOP_FLOW_API_URL", server.URL)
		t.Setenv("PRELOOP_FLOW_TOKEN", "test-token")
		t.Setenv(parentSessionEnvVar, "parent-runtime")
		t.Setenv(currentSessionEnvVar, "")
		t.Setenv("CODEX_THREAD_ID", "")
		t.Setenv("CURSOR_CONVERSATION_ID", "")

		command := &cobra.Command{}
		command.SetContext(context.Background())
		for _, name := range []string{"session", "alias", "task", "harness", "model"} {
			command.Flags().String(name, "", "")
		}
		_ = command.Flags().Set("alias", "example-task")
		var out, errOut bytes.Buffer
		command.SetOut(&out)
		command.SetErr(&errOut)
		err := runSupervisedSpawn(command, []string{"sh", "-c", `printf '%s|%s|%s' "$PRELOOP_PARENT_SESSION_ID" "$PRELOOP_SESSION_ALIAS" "$PRELOOP_SPAWN_TICKET"; exit 3`})
		server.Close()
		if code := ProcessExitCode(err); code != 3 {
			t.Fatalf("status %d: exit = %d, want 3 (error %v)", status, code, err)
		}
		if got := out.String(); got != "parent-runtime|example-task|" {
			t.Fatalf("status %d: unexpected worker environment: %s", status, got)
		}
		if !strings.Contains(errOut.String(), "unsupervised") {
			t.Fatalf("status %d: no fallback notice: %q", status, errOut.String())
		}
	}
}

func TestSpawnStillFailsOnOtherSupervisionErrors(t *testing.T) {
	for _, refusal := range []struct {
		status int
		detail string
	}{{http.StatusForbidden, "Forbidden"}, {http.StatusNotFound, "Runtime session not found"}} {
		t.Run(refusal.detail, func(t *testing.T) { assertSpawnRefused(t, refusal.status, refusal.detail) })
	}
}

func assertSpawnRefused(t *testing.T, status int, detail string) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(status)
		_, _ = w.Write([]byte(`{"detail":"` + detail + `"}`))
	}))
	defer server.Close()
	t.Setenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED", "1")
	t.Setenv("PRELOOP_FLOW_API_URL", server.URL)
	t.Setenv("PRELOOP_FLOW_TOKEN", "test-token")
	t.Setenv(parentSessionEnvVar, "parent-runtime")
	t.Setenv(currentSessionEnvVar, "")
	t.Setenv("CODEX_THREAD_ID", "")
	t.Setenv("CURSOR_CONVERSATION_ID", "")
	command := &cobra.Command{}
	command.SetContext(context.Background())
	for _, name := range []string{"session", "alias", "task", "harness", "model"} {
		command.Flags().String(name, "", "")
	}
	var out bytes.Buffer
	command.SetOut(&out)
	command.SetErr(&out)
	err := runSupervisedSpawn(command, []string{"sh", "-c", "echo started"})
	if err == nil || strings.Contains(out.String(), "started") {
		t.Fatalf("worker must not start when supervision is refused: %v %q", err, out.String())
	}
}
