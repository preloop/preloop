package cmd

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/testenv"
)

const (
	showFlowID = "11111111-2222-4333-8444-555555555555"
	showExecID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
)

type flowShowServer struct {
	metricsStatus int
	lastQuery     string
}

func (s *flowShowServer) handler(t *testing.T) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			t.Errorf("unexpected method %s", r.Method)
		}
		switch r.URL.Path {
		case flowsPath:
			_ = json.NewEncoder(w).Encode([]map[string]any{{"id": showFlowID, "name": "Example reviewer"}})
		case flowsPath + "/" + showFlowID:
			_ = json.NewEncoder(w).Encode(map[string]any{
				"id": showFlowID, "name": "Example reviewer", "description": "Reviews pull requests",
				"is_enabled": true, "agent_type": "codex", "trigger_event_source": "github",
				"trigger_event_types": []string{"pull_request.opened"}, "revision": 3,
				"created_at": "2026-12-01T10:00:00Z", "updated_at": "2026-12-02T10:00:00Z",
			})
		case flowsPath + "/executions":
			s.lastQuery = r.URL.RawQuery
			_ = json.NewEncoder(w).Encode([]map[string]any{{
				"id": showExecID, "flow_id": showFlowID, "status": "SUCCEEDED",
				"start_time": "2026-12-03T09:00:00Z", "end_time": "2026-12-03T09:02:30Z",
				"created_at": "2026-12-03T09:00:00Z",
			}})
		case flowsPath + "/executions/" + showExecID:
			_ = json.NewEncoder(w).Encode(map[string]any{
				"id": showExecID, "flow_id": showFlowID, "flow_name": "Example reviewer",
				"status": "SUCCEEDED", "agent_type": "codex", "model_alias": "example-model",
				"provider_name": "openai", "start_time": "2026-12-03T09:00:00Z",
				"end_time": "2026-12-03T09:02:30Z", "created_at": "2026-12-03T09:00:00Z",
				"updated_at": "2026-12-03T09:02:31Z", "model_output_summary": "Looks good.",
				"token_usage": map[string]any{"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
			})
		case flowsPath + "/executions/" + showExecID + "/metrics":
			if s.metricsStatus != 0 {
				w.WriteHeader(s.metricsStatus)
				_, _ = w.Write([]byte(`{"detail":"nope"}`))
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tool_calls": 7, "api_requests": 4, "estimated_cost": 0.0123,
				"token_usage": map[string]any{"prompt_tokens": 1200, "completion_tokens": 300, "total_tokens": 1500},
			})
		default:
			t.Errorf("unexpected request: %s", r.URL.String())
			http.NotFound(w, r)
		}
	}
}

func runFlowCmd(t *testing.T, s *flowShowServer, cmd *cobra.Command, args ...string) string {
	t.Helper()
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	server := httptest.NewServer(s.handler(t))
	defer server.Close()
	testenv.SetHome(t, t.TempDir())
	oldToken, oldURL := FlagToken, FlagURL
	FlagToken, FlagURL = "tok", server.URL
	defer func() { FlagToken, FlagURL = oldToken, oldURL }()
	var out bytes.Buffer
	cmd.SetOut(&out)
	cmd.SetArgs(args)
	if err := cmd.Execute(); err != nil {
		t.Fatal(err)
	}
	// Collapse tabwriter padding so assertions do not depend on column width.
	return strings.Join(strings.FieldsFunc(out.String(), func(r rune) bool { return r == ' ' }), " ")
}

func TestFlowShowByName(t *testing.T) {
	out := runFlowCmd(t, &flowShowServer{}, newFlowShowCmd(), "Example reviewer")
	for _, want := range []string{showFlowID, "Example reviewer", "Enabled:", "codex", "pull_request.opened", "Revision: 3", "2026-12-01 10:00:00 UTC"} {
		if !strings.Contains(out, want) {
			t.Errorf("output missing %q:\n%s", want, out)
		}
	}
}

func TestFlowShowJSON(t *testing.T) {
	out := runFlowCmd(t, &flowShowServer{}, newFlowShowCmd(), showFlowID, "--json")
	var got map[string]any
	if err := json.Unmarshal([]byte(out), &got); err != nil {
		t.Fatal(err)
	}
	if got["id"] != showFlowID || got["revision"] != float64(3) {
		t.Fatalf("unexpected json: %v", got)
	}
}

func TestFlowExecutionsList(t *testing.T) {
	s := &flowShowServer{}
	out := runFlowCmd(t, s, newFlowExecutionsCmd(), "list", "Example reviewer", "--limit", "5", "--status", "succeeded")
	if !strings.Contains(s.lastQuery, "flow_id="+showFlowID) || !strings.Contains(s.lastQuery, "limit=5") ||
		!strings.Contains(s.lastQuery, "status=SUCCEEDED") {
		t.Fatalf("query = %q", s.lastQuery)
	}
	for _, want := range []string{"STATUS", showExecID, "SUCCEEDED", "2m30s"} {
		if !strings.Contains(out, want) {
			t.Errorf("output missing %q:\n%s", want, out)
		}
	}
}

func TestFlowExecutionShow(t *testing.T) {
	out := runFlowCmd(t, &flowShowServer{}, newFlowExecutionsCmd(), "show", showExecID)
	for _, want := range []string{
		"Example reviewer (" + showFlowID + ")", "SUCCEEDED", "example-model (openai)",
		"2026-12-03 09:00:00 UTC", "2m30s", "1500 total (1200 input, 300 output)",
		"$0.0123", "Model requests: 4", "Tool calls: 7", "Looks good.",
	} {
		if !strings.Contains(out, want) {
			t.Errorf("output missing %q:\n%s", want, out)
		}
	}
}

func TestFlowExecutionShowMetricsUnavailable(t *testing.T) {
	out := runFlowCmd(t, &flowShowServer{metricsStatus: http.StatusNotFound}, newFlowExecutionsCmd(), "show", showExecID)
	if !strings.Contains(out, "2 total (1 input, 1 output)") || !strings.Contains(out, "Estimated cost: unavailable") {
		t.Fatalf("fallback output:\n%s", out)
	}
	if strings.Contains(out, "Tool calls") {
		t.Fatalf("metrics lines printed without metrics:\n%s", out)
	}
}

func TestFlowExecutionShowJSON(t *testing.T) {
	out := runFlowCmd(t, &flowShowServer{}, newFlowExecutionsCmd(), "show", showExecID, "--json")
	var got struct {
		Execution map[string]any `json:"execution"`
		Metrics   map[string]any `json:"metrics"`
	}
	if err := json.Unmarshal([]byte(out), &got); err != nil {
		t.Fatal(err)
	}
	if got.Execution["status"] != "SUCCEEDED" || got.Metrics["estimated_cost"] != 0.0123 {
		t.Fatalf("unexpected json: %s", out)
	}
}

func TestFlowExecutionShowRejectsNonUUID(t *testing.T) {
	cmd := newFlowExecutionsCmd()
	cmd.SetArgs([]string{"show", "not-a-uuid"})
	cmd.SetOut(&bytes.Buffer{})
	cmd.SetErr(&bytes.Buffer{})
	if err := cmd.Execute(); err == nil || !strings.Contains(err.Error(), "UUID") {
		t.Fatalf("err = %v", err)
	}
}
