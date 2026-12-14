package cmd

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/testenv"
)

const precheckFlowID = "11111111-2222-4333-8444-555555555555"

// precheckServer answers the flow lookup, the dry run with reply, and records
// the trigger request.
func precheckServer(t *testing.T, reply map[string]any, trigger map[string]any, gotQuery *string) {
	t.Helper()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path == "/api/v1/flows":
			_ = json.NewEncoder(w).Encode([]flowSummaryResponse{{ID: precheckFlowID, Name: "Shepherd"}})
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/flows/"+precheckFlowID+"/precheck/evaluate":
			_ = json.NewEncoder(w).Encode(reply)
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/flows/"+precheckFlowID+"/trigger":
			if gotQuery != nil {
				*gotQuery = r.URL.RawQuery
			}
			_ = json.NewEncoder(w).Encode(trigger)
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(server.Close)
	testenv.SetHome(t, t.TempDir())
	oldToken, oldURL := FlagToken, FlagURL
	FlagToken, FlagURL = "tok", server.URL
	t.Cleanup(func() { FlagToken, FlagURL = oldToken, oldURL })
}

func runPrecheck(t *testing.T, asJSON bool) (string, error) {
	t.Helper()
	cmd := newFlowPrecheckCmd()
	if asJSON {
		if err := cmd.Flags().Set("json", "true"); err != nil {
			t.Fatal(err)
		}
	}
	var out bytes.Buffer
	cmd.SetOut(&out)
	err := runFlowPrecheck(cmd, []string{"Shepherd"})
	return out.String(), err
}

func TestFlowPrecheckRunExitsZeroAndListsItems(t *testing.T) {
	precheckServer(t, map[string]any{
		"action":  "run",
		"summary": "1 open pull request needs attention",
		"document": map[string]any{
			"decision": "run",
			"governor": "exempt",
			"checks": map[string]any{
				"stale_prs": map[string]any{
					"matched": true, "count": 1, "truncated": false,
					"items": []any{map[string]any{
						"number": 101, "title": "Fix login redirect",
						"url":     "https://example.com/acme/app/pull/101",
						"reasons": []any{"failing_checks"},
					}},
				},
				"main_red": map[string]any{"matched": false, "count": 0, "items": []any{}},
			},
		},
	}, nil, nil)

	out, err := runPrecheck(t, false)
	if err != nil {
		t.Fatalf("run must exit 0, got %v", err)
	}
	for _, want := range []string{
		"Decision: run",
		"Summary: 1 open pull request needs attention",
		"Governor: exempt",
		"stale_prs (matched, 1 found)",
		"#101  Fix login redirect  [failing_checks]  https://example.com/acme/app/pull/101",
		"main_red (no match, 0 found)",
	} {
		if !strings.Contains(out, want) {
			t.Fatalf("output missing %q:\n%s", want, out)
		}
	}
}

func TestFlowPrecheckSkipExitsThree(t *testing.T) {
	precheckServer(t, map[string]any{
		"action": "skip", "reason": "unchanged", "summary": "Unchanged since the last run",
		"document": map[string]any{"decision": "skip", "checks": map[string]any{}},
	}, nil, nil)

	out, err := runPrecheck(t, false)
	if code := ProcessExitCode(err); code != 3 {
		t.Fatalf("skip must exit 3, got %d (%v)", code, err)
	}
	if !strings.Contains(out, "Decision: skip (unchanged)") {
		t.Fatalf("output = %q", out)
	}
}

func TestFlowPrecheckFailureExitsOne(t *testing.T) {
	precheckServer(t, map[string]any{
		"action": "fail", "summary": "x", "failure_category": "precheck_failed",
		"error_message": "pre-check 'stale_prs' failed: server_error: 502",
		"document":      map[string]any{"decision": "fail"},
	}, nil, nil)

	out, err := runPrecheck(t, true)
	if code := ProcessExitCode(err); code != 1 {
		t.Fatalf("failure must exit 1, got %d (%v)", code, err)
	}
	var decoded map[string]any
	if jsonErr := json.Unmarshal([]byte(out), &decoded); jsonErr != nil {
		t.Fatalf("--json output is not JSON: %v\n%s", jsonErr, out)
	}
	if decoded["action"] != "fail" || decoded["failure_category"] != "precheck_failed" {
		t.Fatalf("decoded = %#v", decoded)
	}
}

func setTriggerFlags(t *testing.T, values map[string]string) {
	t.Helper()
	for name, value := range values {
		if err := flowTriggerCmd.Flags().Set(name, value); err != nil {
			t.Fatal(err)
		}
	}
	t.Cleanup(func() {
		_ = flowTriggerCmd.Flags().Set("no-precheck", "false")
		_ = flowTriggerCmd.Flags().Set("wait", "false")
		_ = flowTriggerCmd.Flags().Set("payload", "")
		_ = flowTriggerCmd.Flags().Set("runner", "")
	})
}

func TestFlowTriggerNoPrecheckSendsSkipPrecheck(t *testing.T) {
	var query string
	precheckServer(t, nil, map[string]any{"id": "exec-1", "status": "PENDING"}, &query)
	setTriggerFlags(t, map[string]string{
		"no-precheck": "true", "wait": "false", "payload": "", "runner": "",
	})
	flowTriggerCmd.SetOut(&bytes.Buffer{})
	if err := runFlowTrigger(flowTriggerCmd, []string{"Shepherd"}); err != nil {
		t.Fatalf("runFlowTrigger: %v", err)
	}
	if query != "skip_precheck=true" {
		t.Fatalf("query = %q", query)
	}
}

func TestFlowTriggerWithoutNoPrecheckSendsNoQuery(t *testing.T) {
	query := "unset"
	precheckServer(t, nil, map[string]any{"id": "exec-1", "status": "PENDING"}, &query)
	setTriggerFlags(t, map[string]string{"wait": "false", "payload": "", "runner": ""})
	flowTriggerCmd.SetOut(&bytes.Buffer{})
	if err := runFlowTrigger(flowTriggerCmd, []string{"Shepherd"}); err != nil {
		t.Fatalf("runFlowTrigger: %v", err)
	}
	if query != "" {
		t.Fatalf("query = %q", query)
	}
}

func TestFlowTriggerSkippedWithWaitExitsZeroWithoutPolling(t *testing.T) {
	precheckServer(t, nil, map[string]any{
		"id": "exec-s", "status": "SKIPPED",
		"precheck": map[string]any{"decision": "skip", "reason": "nothing_to_do", "skip_count": 4},
	}, nil)
	setTriggerFlags(t, map[string]string{"wait": "true", "payload": "", "runner": ""})
	var out bytes.Buffer
	flowTriggerCmd.SetOut(&out)
	// The server answers 404 for the execution, so any poll would fail.
	if err := runFlowTrigger(flowTriggerCmd, []string{"Shepherd"}); err != nil {
		t.Fatalf("a skipped run must exit 0, got %v", err)
	}
	want := "Execution exec-s was skipped by the pre-check (nothing_to_do); no agent ran. Skipped 4 times in a row."
	if !strings.Contains(out.String(), want) {
		t.Fatalf("output = %q", out.String())
	}
}

func TestWaitForExecutionTreatsSkippedAsSuccess(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.Contains(r.URL.Path, "/logs") {
			_ = json.NewEncoder(w).Encode(flowLogsResponse{Source: "database"})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"id": "exec-k", "status": "SKIPPED",
			"precheck": map[string]any{"reason": "unchanged"},
		})
	}))
	defer server.Close()
	oldSleep := flowSleep
	flowSleep = func(time.Duration) {}
	t.Cleanup(func() { flowSleep = oldSleep })

	var out bytes.Buffer
	client := api.NewClientWithToken(server.URL, "tok")
	if err := waitForExecution(client, "exec-k", time.Minute, &out); err != nil {
		t.Fatalf("SKIPPED must end the wait successfully, got %v", err)
	}
	if !strings.Contains(out.String(), "skipped by the pre-check (unchanged)") {
		t.Fatalf("output = %q", out.String())
	}
}

func TestFlowPrecheckRendersAGovernorHold(t *testing.T) {
	precheckServer(t, map[string]any{
		"action":  "skip",
		"reason":  "held",
		"summary": "Held by bot_pr_cap: 8 open pull requests, cap 6",
		"document": map[string]any{
			"decision": "skip",
			"reason":   "held",
			"governor": map[string]any{
				"held_by": "bot_pr_cap", "rule_type": "open_pull_requests",
				"measured": 8, "threshold": 6, "repository": "acme/app",
			},
			"governor_rules": map[string]any{
				"main_red":   map[string]any{"matched": false, "count": 0},
				"bot_pr_cap": map[string]any{"matched": true, "count": 8},
			},
			"checks": map[string]any{},
		},
	}, nil, nil)

	out, err := runPrecheck(t, false)
	if err == nil {
		t.Fatal("a held skip must exit non-zero like any skip")
	}
	for _, want := range []string{
		"Decision: skip (held)",
		"Governor: held by bot_pr_cap (8, threshold 6) on acme/app",
		"Governor rule bot_pr_cap (matched, 8 found)\nGovernor rule main_red (no match, 0 found)",
	} {
		if !strings.Contains(out, want) {
			t.Fatalf("output missing %q:\n%s", want, out)
		}
	}
}

func TestSkippedLineNamesTheGovernorRule(t *testing.T) {
	line := skippedLine("exec-1", map[string]any{
		"reason":     "held",
		"skip_count": float64(5),
		"governor": map[string]any{
			"held_by": "main_red", "measured": "failing", "repository": "acme/app",
		},
	})
	want := "Execution exec-1 was held by the account governor rule main_red (failing) on acme/app; no agent ran. Held 5 ticks in a row."
	if line != want {
		t.Fatalf("got %q, want %q", line, want)
	}
	plain := skippedLine("exec-2", map[string]any{"reason": "nothing_to_do"})
	if !strings.Contains(plain, "skipped by the pre-check (nothing_to_do)") {
		t.Fatalf("a plain skip changed: %q", plain)
	}
}
