package cmd

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
)

const (
	reviewFlowID      = "11111111-2222-4333-8444-555555555555"
	reviewExecutionID = "22222222-3333-4444-8555-666666666666"
)

type reviewPostingServer struct {
	refinalize []map[string]any
	flow       map[string]any
	puts       []map[string]any
	posts      int
	record     map[string]any
	publish    func(w http.ResponseWriter)
	putStatus  int
	ifMatch    []string
	// concurrent makes the flow change on the server between the CLI's read
	// and its write, as another editor would.
	concurrent bool
	// trackerType is served for GET /trackers/t1 when set.
	trackerType string
}

func newReviewFlow() map[string]any {
	return map[string]any{
		"id":              reviewFlowID,
		"revision":        4,
		"name":            "Reviewer",
		"validate_result": true,
		"result_schema": map[string]any{
			"type":     "object",
			"required": []any{"verdict"},
			"properties": map[string]any{
				"verdict": map[string]any{"type": "string", "enum": []any{"pass", "fail"}},
			},
		},
		"git_clone_config": map[string]any{
			"enabled":          true,
			"publication_mode": "read_only",
			"repositories":     []any{map[string]any{"tracker_id": "t1", "identifier": "acme/api"}},
		},
	}
}

func startReviewPostingServer(t *testing.T, state *reviewPostingServer) {
	t.Helper()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path == "/api/v1/openapi.json":
			_, _ = w.Write([]byte(`{"components":{"schemas":{"GitCloneConfig":{"properties":{"platform_review":{}}}}}}`))
		case r.URL.Path == "/api/v1/flows/"+reviewFlowID && r.Method == http.MethodGet:
			_ = json.NewEncoder(w).Encode(state.flow)
		case r.URL.Path == "/api/v1/flows/"+reviewFlowID && r.Method == http.MethodPut:
			var body map[string]any
			_ = json.NewDecoder(r.Body).Decode(&body)
			state.puts = append(state.puts, body)
			state.ifMatch = append(state.ifMatch, r.Header.Get("If-Match"))
			if state.concurrent {
				w.Header().Set("ETag", `"5"`)
				w.WriteHeader(http.StatusPreconditionFailed)
				_, _ = w.Write([]byte(`{"detail":{"code":"flow_revision_mismatch","message":"The flow changed since it was read.","current_revision":5}}`))
				return
			}
			if state.putStatus != 0 {
				w.WriteHeader(state.putStatus)
				_, _ = w.Write([]byte(`{"detail":"platform_review requires a result_schema with validate_result on: only a validated result is posted"}`))
				return
			}
			state.flow["git_clone_config"] = body["git_clone_config"]
			_ = json.NewEncoder(w).Encode(state.flow)
		case r.URL.Path == "/api/v1/trackers/t1" && state.trackerType != "":
			_ = json.NewEncoder(w).Encode(map[string]any{"id": "t1", "tracker_type": state.trackerType})
		case r.URL.Path == "/api/v1/flows/executions/"+reviewExecutionID && r.Method == http.MethodGet:
			_ = json.NewEncoder(w).Encode(map[string]any{"status": "SUCCEEDED", "platform_review": state.record})
		case r.URL.Path == "/api/v1/flows/executions/"+reviewExecutionID+"/refinalize" && r.Method == http.MethodPost:
			var body map[string]any
			_ = json.NewDecoder(r.Body).Decode(&body)
			state.refinalize = append(state.refinalize, body)
			_ = json.NewEncoder(w).Encode(map[string]any{"eligible": true, "digest": strings.Repeat("a", 64), "outcome": "preview"})
		case r.URL.Path == "/api/v1/flows/executions/"+reviewExecutionID+"/platform-review" && r.Method == http.MethodPost:
			state.posts++
			if state.publish != nil {
				state.publish(w)
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"execution_id": reviewExecutionID, "platform_review": state.record})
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

func runReviewPosting(t *testing.T, args ...string) (string, error) {
	t.Helper()
	cmd := newFlowReviewPostingCmd()
	var out bytes.Buffer
	cmd.SetOut(&out)
	cmd.SetErr(&out)
	cmd.SetArgs(args)
	err := cmd.Execute()
	return out.String(), err
}

func TestReviewPostingEnableWritesOnlyTheBlock(t *testing.T) {
	state := &reviewPostingServer{flow: newReviewFlow()}
	startReviewPostingServer(t, state)

	out, err := runReviewPosting(t, "enable", reviewFlowID, "--state", "pass=success", "--state", "fail=failure", "--incomplete-state", "error")
	if err != nil {
		t.Fatalf("enable: %v\n%s", err, out)
	}
	if len(state.puts) != 1 {
		t.Fatalf("puts = %d", len(state.puts))
	}
	if len(state.puts[0]) != 1 {
		t.Fatalf("PUT must carry only git_clone_config, got %v", state.puts[0])
	}
	// The write is conditional on the revision the CLI read.
	if state.ifMatch[0] != `"4"` {
		t.Fatalf("If-Match = %q, want the read revision", state.ifMatch[0])
	}
	config := state.puts[0]["git_clone_config"].(map[string]any)
	if config["publication_mode"] != "read_only" || config["repositories"] == nil {
		t.Fatalf("other git_clone_config keys lost: %v", config)
	}
	block := config["platform_review"].(map[string]any)
	status := block["status"].(map[string]any)
	if block["enabled"] != true || status["context"] != "preloop/review" || status["incomplete_state"] != "error" {
		t.Fatalf("block = %v", block)
	}
	states := status["verdict_states"].(map[string]any)
	if states["pass"] != "success" || states["fail"] != "failure" {
		t.Fatalf("verdict_states = %v", states)
	}
	if !strings.Contains(out, "Posting is on") || !strings.Contains(out, "fail -> failure") {
		t.Fatalf("output = %q", out)
	}
}

func TestReviewPostingEnableRefusesAnUnmappedVerdictBeforeSaving(t *testing.T) {
	state := &reviewPostingServer{flow: newReviewFlow()}
	startReviewPostingServer(t, state)

	_, err := runReviewPosting(t, "enable", reviewFlowID, "--state", "pass=success")
	if err == nil || !strings.Contains(err.Error(), "no commit status for verdict fail") {
		t.Fatalf("err = %v", err)
	}
	_, err = runReviewPosting(t, "enable", reviewFlowID, "--state", "maybe=success", "--state", "pass=success", "--state", "fail=failure")
	if err == nil || !strings.Contains(err.Error(), `verdict "maybe" is not in the result schema`) {
		t.Fatalf("err = %v", err)
	}
	_, err = runReviewPosting(t, "enable", reviewFlowID, "--state", "pass=green")
	if err == nil || !strings.Contains(err.Error(), "success, failure or error") {
		t.Fatalf("err = %v", err)
	}
	if len(state.puts) != 0 {
		t.Fatalf("nothing should be saved, got %d puts", len(state.puts))
	}
}

func TestReviewPostingEnableReviewOnly(t *testing.T) {
	state := &reviewPostingServer{flow: newReviewFlow()}
	startReviewPostingServer(t, state)

	if out, err := runReviewPosting(t, "enable", reviewFlowID, "--no-status"); err != nil {
		t.Fatalf("enable: %v\n%s", err, out)
	}
	block := state.puts[0]["git_clone_config"].(map[string]any)["platform_review"].(map[string]any)
	if _, ok := block["status"]; ok || block["enabled"] != true {
		t.Fatalf("block = %v", block)
	}
}

func TestReviewPostingServerRefusalIsReadable(t *testing.T) {
	state := &reviewPostingServer{flow: newReviewFlow(), putStatus: http.StatusUnprocessableEntity}
	startReviewPostingServer(t, state)

	_, err := runReviewPosting(t, "enable", reviewFlowID, "--no-status")
	if err == nil || !strings.Contains(err.Error(), "flow not saved: platform_review requires a result_schema") {
		t.Fatalf("err = %v", err)
	}
}

func TestReviewPostingSetStatesAndDisableKeepTheMapping(t *testing.T) {
	flow := newReviewFlow()
	flow["git_clone_config"].(map[string]any)["platform_review"] = map[string]any{
		"enabled": true,
		"action":  "comment",
		"status": map[string]any{
			"context":          "preloop/review",
			"verdict_states":   map[string]any{"pass": "success", "fail": "failure"},
			"incomplete_state": nil,
		},
		"verdict_actions": nil,
	}
	state := &reviewPostingServer{flow: flow}
	startReviewPostingServer(t, state)

	if out, err := runReviewPosting(t, "set-states", reviewFlowID, "--state", "fail=error", "--status-context", "ci/review"); err != nil {
		t.Fatalf("set-states: %v\n%s", err, out)
	}
	block := state.puts[0]["git_clone_config"].(map[string]any)["platform_review"].(map[string]any)
	status := block["status"].(map[string]any)
	if status["context"] != "ci/review" || status["verdict_states"].(map[string]any)["fail"] != "error" {
		t.Fatalf("status = %v", status)
	}
	if _, ok := block["verdict_actions"]; ok {
		t.Fatalf("null verdict_actions should be dropped: %v", block)
	}

	out, err := runReviewPosting(t, "disable", reviewFlowID)
	if err != nil {
		t.Fatalf("disable: %v", err)
	}
	block = state.puts[1]["git_clone_config"].(map[string]any)["platform_review"].(map[string]any)
	if block["enabled"] != false || block["status"] == nil {
		t.Fatalf("disable must keep the mapping: %v", block)
	}
	if !strings.Contains(out, "Posting is off") {
		t.Fatalf("output = %q", out)
	}
}

func TestReviewPostingSetStatesNeedsAnEnabledBlock(t *testing.T) {
	state := &reviewPostingServer{flow: newReviewFlow()}
	startReviewPostingServer(t, state)

	_, err := runReviewPosting(t, "set-states", reviewFlowID, "--state", "fail=error")
	if err == nil || !strings.Contains(err.Error(), "review-posting enable") {
		t.Fatalf("err = %v", err)
	}
}

func TestReviewPostingShowListsMissingPrerequisites(t *testing.T) {
	flow := newReviewFlow()
	flow["validate_result"] = false
	state := &reviewPostingServer{flow: flow}
	startReviewPostingServer(t, state)

	out, err := runReviewPosting(t, "show", reviewFlowID)
	if err != nil {
		t.Fatalf("show: %v", err)
	}
	for _, want := range []string{"Posting:  off", "[missing] result validation on", "[ok] required verdict enum", "Commit statuses: Read and write"} {
		if !strings.Contains(out, want) {
			t.Fatalf("output lacks %q:\n%s", want, out)
		}
	}
	out, err = runReviewPosting(t, "show", reviewFlowID, "--json")
	if err != nil {
		t.Fatalf("show --json: %v", err)
	}
	var parsed map[string]any
	if err := json.Unmarshal([]byte(out), &parsed); err != nil {
		t.Fatalf("json: %v\n%s", err, out)
	}
	if parsed["flow_id"] != reviewFlowID || len(parsed["missing"].([]any)) != 1 {
		t.Fatalf("parsed = %v", parsed)
	}
}

func TestReviewPostingShowStatesFindingFields(t *testing.T) {
	flow := newReviewFlow()
	flow["result_schema"].(map[string]any)["properties"] = map[string]any{
		"verdict": map[string]any{"type": "string", "enum": []any{"pass", "fail"}},
		"findings": map[string]any{
			"type": "array",
			"items": map[string]any{
				"type": "object",
				"properties": map[string]any{
					"severity": map[string]any{"type": "string"},
					"problem":  map[string]any{"type": "string"},
					"evidence": map[string]any{"type": "string"},
					"fix":      map[string]any{"type": "string"},
					"location": map[string]any{"type": "string"},
				},
			},
		},
	}
	state := &reviewPostingServer{flow: flow}
	startReviewPostingServer(t, state)

	out, err := runReviewPosting(t, "show", reviewFlowID)
	if err != nil {
		t.Fatalf("show: %v", err)
	}
	for _, want := range []string{"problem: text", "evidence: labelled block", "fix: labelled block", "location: location"} {
		if !strings.Contains(out, want) {
			t.Fatalf("output lacks %q:\n%s", want, out)
		}
	}
	if strings.Contains(out, "no text field") {
		t.Fatalf("a problem field must not warn:\n%s", out)
	}

	bare := newReviewFlow()
	bare["result_schema"].(map[string]any)["properties"] = map[string]any{
		"verdict": map[string]any{"type": "string", "enum": []any{"pass", "fail"}},
		"findings": map[string]any{
			"type": "array",
			"items": map[string]any{
				"type": "object",
				"properties": map[string]any{
					"severity": map[string]any{"type": "string"},
					"meta":     map[string]any{"type": "object"},
				},
			},
		},
	}
	startReviewPostingServer(t, &reviewPostingServer{flow: bare})
	out, err = runReviewPosting(t, "show", reviewFlowID)
	if err != nil {
		t.Fatalf("show: %v", err)
	}
	if !strings.Contains(out, "no text field") || !strings.Contains(out, "meta: labelled block") {
		t.Fatalf("output = %s", out)
	}

	wrapped := newReviewFlow()
	wrapped["result_schema"].(map[string]any)["properties"] = map[string]any{
		"verdict": map[string]any{"type": "string", "enum": []any{"pass", "fail"}},
		"findings": map[string]any{
			"type": "array",
			"items": map[string]any{
				"allOf": []any{
					map[string]any{
						"type": "object",
						"properties": map[string]any{
							"problem": map[string]any{"type": "string"},
						},
					},
				},
			},
		},
	}
	startReviewPostingServer(t, &reviewPostingServer{flow: wrapped})
	out, err = runReviewPosting(t, "show", reviewFlowID)
	if err != nil {
		t.Fatalf("show: %v", err)
	}
	if !strings.Contains(out, "problem: text") || strings.Contains(out, "no text field") {
		t.Fatalf("allOf item was not read:\n%s", out)
	}

	undeclared := newReviewFlow()
	undeclared["result_schema"].(map[string]any)["properties"] = map[string]any{
		"verdict":  map[string]any{"type": "string", "enum": []any{"pass", "fail"}},
		"findings": map[string]any{"type": "array"},
	}
	startReviewPostingServer(t, &reviewPostingServer{flow: undeclared})
	out, err = runReviewPosting(t, "show", reviewFlowID)
	if err != nil {
		t.Fatalf("show: %v", err)
	}
	if !strings.Contains(out, "does not declare any") || strings.Contains(out, "no text field") {
		t.Fatalf("a findings array without an item schema must not warn:\n%s", out)
	}
}

func TestReviewPostingStatusPrintsTheRecord(t *testing.T) {
	state := &reviewPostingServer{
		flow: newReviewFlow(),
		record: map[string]any{
			"status":         "skipped",
			"reason":         "head_moved",
			"review":         "skipped",
			"review_reason":  "head_moved",
			"commit_status":  "failure",
			"status_context": "preloop/review",
			"head_sha":       strings.Repeat("a", 40),
			"commit_url":     "https://github.com/acme/api/commit/" + strings.Repeat("a", 40),
		},
	}
	startReviewPostingServer(t, state)

	out, err := runReviewPosting(t, "status", reviewExecutionID)
	if err != nil {
		t.Fatalf("status: %v", err)
	}
	for _, want := range []string{"Publication: skipped", "newer commit", "Review:      skipped", "preloop/review = failure https://github.com/acme/api/commit/"} {
		if !strings.Contains(out, want) {
			t.Fatalf("output lacks %q:\n%s", want, out)
		}
	}
	if _, err := runReviewPosting(t, "status", "not-a-uuid"); err == nil {
		t.Fatal("non-UUID execution id must be refused")
	}
}

func TestReviewPostingStatusWithoutTheOptIn(t *testing.T) {
	state := &reviewPostingServer{flow: newReviewFlow()}
	startReviewPostingServer(t, state)

	out, err := runReviewPosting(t, "status", reviewExecutionID)
	if err != nil || !strings.Contains(out, "does not post reviews") {
		t.Fatalf("out = %q err = %v", out, err)
	}
}

func TestReviewPostingPublishPostsAndExplainsARefusal(t *testing.T) {
	state := &reviewPostingServer{
		flow:   newReviewFlow(),
		record: map[string]any{"status": "posted", "review": "posted", "review_action": "comment", "review_url": "https://github.com/acme/api/pull/7#pullrequestreview-1"},
	}
	startReviewPostingServer(t, state)

	out, err := runReviewPosting(t, "publish", reviewExecutionID)
	if err != nil {
		t.Fatalf("publish: %v", err)
	}
	if state.posts != 1 || !strings.Contains(out, "posted as comment https://github.com/acme/api/pull/7") {
		t.Fatalf("posts = %d output = %q", state.posts, out)
	}

	state.publish = func(w http.ResponseWriter) {
		w.WriteHeader(http.StatusConflict)
		_, _ = w.Write([]byte(`{"detail":{"code":"execution_not_finished","message":"Nothing can be published for this execution"}}`))
	}
	_, err = runReviewPosting(t, "publish", reviewExecutionID)
	if err == nil || !strings.Contains(err.Error(), "nothing was published (execution_not_finished): the run has not finished") {
		t.Fatalf("err = %v", err)
	}
}

func TestVerdictEnumOfAppliesTheServerValueRule(t *testing.T) {
	schema := func(values ...any) map[string]any {
		return map[string]any{
			"required":   []any{"verdict"},
			"properties": map[string]any{"verdict": map[string]any{"type": "string", "enum": values}},
		}
	}
	if got := verdictEnumOf(schema("pass", "fail")); len(got) != 2 {
		t.Fatalf("got %v", got)
	}
	for _, bad := range []any{"pass!", "PASS/FAIL", strings.Repeat("a", 65), ""} {
		if got := verdictEnumOf(schema("pass", bad)); got != nil {
			t.Fatalf("%q accepted: %v", bad, got)
		}
	}
}

func TestReviewPostingRefusesToOverwriteAConcurrentChange(t *testing.T) {
	state := &reviewPostingServer{flow: newReviewFlow(), concurrent: true}
	startReviewPostingServer(t, state)

	_, err := runReviewPosting(t, "enable", reviewFlowID, "--state", "pass=success", "--state", "fail=failure")
	if err == nil {
		t.Fatal("a stale write must fail")
	}
	for _, want := range []string{"changed since it was read", "revision 5", "nothing was saved"} {
		if !strings.Contains(err.Error(), want) {
			t.Fatalf("err = %v, want %q", err, want)
		}
	}
	if len(state.puts) != 1 || state.ifMatch[0] != `"4"` {
		t.Fatalf("puts = %d, If-Match = %v", len(state.puts), state.ifMatch)
	}
}

func TestReviewPostingWithoutARevisionStaysUnconditional(t *testing.T) {
	flow := newReviewFlow()
	delete(flow, "revision") // a server that predates revisions
	state := &reviewPostingServer{flow: flow}
	startReviewPostingServer(t, state)

	if _, err := runReviewPosting(t, "enable", reviewFlowID, "--state", "pass=success", "--state", "fail=failure"); err != nil {
		t.Fatalf("enable: %v", err)
	}
	if state.ifMatch[0] != "" {
		t.Fatalf("If-Match = %q, want none", state.ifMatch[0])
	}
}

func TestEventRunStatusPrintsSource(t *testing.T) {
	state := &reviewPostingServer{
		flow: newReviewFlow(),
		record: map[string]any{
			"status":        "pending",
			"source":        "tracker_event",
			"reason":        "installation_suspended",
			"review":        "skipped",
			"review_reason": "admission_revoked",
		},
	}
	startReviewPostingServer(t, state)

	out, err := runReviewPosting(t, "status", reviewExecutionID)
	if err != nil {
		t.Fatalf("status: %v", err)
	}
	for _, want := range []string{
		"Started by a pull request event",
		"the GitHub App installation is suspended",
		"the run is no longer admitted to the flow",
	} {
		if !strings.Contains(out, want) {
			t.Fatalf("output lacks %q:\n%s", want, out)
		}
	}
	if got := reviewReasonText("no_review_binding"); got != "this run has no review binding" {
		t.Fatalf("no_review_binding text = %q", got)
	}
	if got := reviewReasonText("admission_revoked"); got != "the run is no longer admitted to the flow" {
		t.Fatalf("admission_revoked text = %q", got)
	}
}

func TestReviewPostingStatusNamesAnIncompleteReview(t *testing.T) {
	state := &reviewPostingServer{
		flow: newReviewFlow(),
		record: map[string]any{
			"status":        "status_only",
			"reason":        "run_not_succeeded",
			"review":        "incomplete",
			"review_action": "comment",
			"review_url":    "https://github.com/acme/api/pull/7#pullrequestreview-1",
			"commit_status": "error",
		},
	}
	startReviewPostingServer(t, state)

	out, err := runReviewPosting(t, "status", reviewExecutionID)
	if err != nil {
		t.Fatalf("status: %v", err)
	}
	want := "posted as incomplete, not counted as a review https://github.com/acme/api/pull/7#pullrequestreview-1"
	if !strings.Contains(out, want) || strings.Contains(out, "posted as comment") {
		t.Fatalf("output lacks %q:\n%s", want, out)
	}
}

func TestReviewPostingEvidenceFlag(t *testing.T) {
	state := &reviewPostingServer{flow: newReviewFlow()}
	startReviewPostingServer(t, state)

	if _, err := runReviewPosting(t, "enable", reviewFlowID, "--no-status", "--evidence", "sometimes"); err == nil || !strings.Contains(err.Error(), "--evidence must be any, captured or complete") {
		t.Fatalf("err = %v", err)
	}
	if len(state.puts) != 0 {
		t.Fatalf("unknown evidence must not be saved: %v", state.puts)
	}

	out, err := runReviewPosting(t, "enable", reviewFlowID, "--no-status", "--evidence", "captured")
	if err != nil {
		t.Fatalf("enable: %v\n%s", err, out)
	}
	block := state.puts[0]["git_clone_config"].(map[string]any)["platform_review"].(map[string]any)
	if _, ok := block["status"]; ok || block["evidence"] != "captured" || block["enabled"] != true {
		t.Fatalf("block = %v", block)
	}
	if !strings.Contains(out, "Evidence: captured") {
		t.Fatalf("output = %q", out)
	}

	out, err = runReviewPosting(t, "set-states", reviewFlowID, "--evidence", "complete")
	if err != nil {
		t.Fatalf("set-states: %v\n%s", err, out)
	}
	block = state.puts[1]["git_clone_config"].(map[string]any)["platform_review"].(map[string]any)
	if _, ok := block["status"]; ok || block["evidence"] != "complete" {
		t.Fatalf("evidence-only set-states invented a status: %v", block)
	}

	out, err = runReviewPosting(t, "show", reviewFlowID)
	if err != nil || !strings.Contains(out, "Evidence: complete") {
		t.Fatalf("show = %q err = %v", out, err)
	}

	state.record = map[string]any{
		"status":        "skipped",
		"reason":        "evidence_incomplete",
		"review":        "skipped",
		"review_reason": "evidence_incomplete",
		"tool_evidence": map[string]any{
			"gateway_requests":     2,
			"missing_records":      1,
			"records":              1,
			"incomplete_records":   0,
			"masking_only_records": 0,
			"masking_by_rule":      map[string]any{},
		},
	}
	out, err = runReviewPosting(t, "status", reviewExecutionID)
	if err != nil {
		t.Fatalf("status: %v", err)
	}
	for _, want := range []string{
		"not complete enough",
		"Tool evidence: 2 model requests, 1 missing, 1 records, 0 incomplete, 0 incomplete only because a credential was masked",
	} {
		if !strings.Contains(out, want) {
			t.Fatalf("output lacks %q:\n%s", want, out)
		}
	}
}

const (
	postingProjectA = "11111111-2222-4333-8444-555555555555"
	postingProjectB = "66666666-7777-4888-9999-000000000000"
)

func scopedReviewFlow() map[string]any {
	flow := newReviewFlow()
	flow["trigger_project_ids"] = []any{postingProjectA, postingProjectB}
	return flow
}

func savedBlock(t *testing.T, state *reviewPostingServer) map[string]any {
	t.Helper()
	return state.puts[len(state.puts)-1]["git_clone_config"].(map[string]any)["platform_review"].(map[string]any)
}

func TestReviewPostingProjectsEnableChangeAndClear(t *testing.T) {
	state := &reviewPostingServer{flow: scopedReviewFlow()}
	startReviewPostingServer(t, state)

	out, err := runReviewPosting(t, "enable", reviewFlowID, "--no-status", "--project", strings.ToUpper(postingProjectA))
	if err != nil {
		t.Fatalf("enable: %v\n%s", err, out)
	}
	if ids := savedBlock(t, state)["project_ids"].([]any); len(ids) != 1 || ids[0] != postingProjectA {
		t.Fatalf("project_ids = %v", ids)
	}
	if !strings.Contains(out, "Projects: limited to 1 of 2") {
		t.Fatalf("output = %q", out)
	}
	if len(state.puts[0]) != 1 {
		t.Fatalf("PUT must carry only git_clone_config, got %v", state.puts[0])
	}

	out, err = runReviewPosting(t, "set-projects", reviewFlowID, "--project", postingProjectA, "--project", postingProjectB)
	if err != nil {
		t.Fatalf("set-projects: %v\n%s", err, out)
	}
	block := savedBlock(t, state)
	if ids := block["project_ids"].([]any); len(ids) != 2 || block["enabled"] != true {
		t.Fatalf("block = %v", block)
	}

	out, err = runReviewPosting(t, "set-projects", reviewFlowID, "--all")
	if err != nil {
		t.Fatalf("set-projects --all: %v\n%s", err, out)
	}
	if _, ok := savedBlock(t, state)["project_ids"]; ok {
		t.Fatalf("--all must clear the list: %v", savedBlock(t, state))
	}
	if !strings.Contains(out, "Projects: all 2 of the flow") {
		t.Fatalf("output = %q", out)
	}
}

func TestReviewPostingProjectsRefusedBeforeSaving(t *testing.T) {
	state := &reviewPostingServer{flow: scopedReviewFlow()}
	startReviewPostingServer(t, state)

	stranger := "99999999-2222-4333-8444-555555555555"
	_, err := runReviewPosting(t, "enable", reviewFlowID, "--no-status", "--project", stranger)
	if err == nil || !strings.Contains(err.Error(), stranger) || !strings.Contains(err.Error(), "trigger_project_ids") {
		t.Fatalf("err = %v", err)
	}
	_, err = runReviewPosting(t, "enable", reviewFlowID, "--no-status", "--project", postingProjectA, "--project", postingProjectA)
	if err == nil || !strings.Contains(err.Error(), "more than once") {
		t.Fatalf("err = %v", err)
	}
	_, err = runReviewPosting(t, "set-projects", reviewFlowID, "--project", postingProjectA)
	if err == nil || !strings.Contains(err.Error(), "posting is not on") {
		t.Fatalf("err = %v", err)
	}
	_, err = runReviewPosting(t, "set-projects", reviewFlowID)
	if err == nil || !strings.Contains(err.Error(), "--project") {
		t.Fatalf("err = %v", err)
	}
	if len(state.puts) != 0 {
		t.Fatalf("nothing should be saved, got %d puts", len(state.puts))
	}
}

func TestReviewPostingDisableClearsTheProjectList(t *testing.T) {
	flow := scopedReviewFlow()
	config := flow["git_clone_config"].(map[string]any)
	config["platform_review"] = map[string]any{"enabled": true, "project_ids": []any{postingProjectA}}
	state := &reviewPostingServer{flow: flow}
	startReviewPostingServer(t, state)

	out, err := runReviewPosting(t, "disable", reviewFlowID)
	if err != nil {
		t.Fatalf("disable: %v\n%s", err, out)
	}
	block := savedBlock(t, state)
	if _, ok := block["project_ids"]; ok || block["enabled"] != false {
		t.Fatalf("block = %v", block)
	}
	if !strings.Contains(out, "project list was cleared") {
		t.Fatalf("output = %q", out)
	}
}

func TestReviewPostingShowsTheProjectScope(t *testing.T) {
	flow := scopedReviewFlow()
	config := flow["git_clone_config"].(map[string]any)
	config["platform_review"] = map[string]any{"enabled": true, "project_ids": []any{postingProjectB}}
	state := &reviewPostingServer{flow: flow}
	startReviewPostingServer(t, state)

	out, err := runReviewPosting(t, "show", reviewFlowID)
	if err != nil {
		t.Fatalf("show: %v\n%s", err, out)
	}
	if !strings.Contains(out, "Projects: limited to 1 of 2") || !strings.Contains(out, postingProjectB) {
		t.Fatalf("output = %q", out)
	}
	if reviewReasonText("project_not_in_posting_scope") == "project not in posting scope" {
		t.Fatal("the refusal reason needs its own text")
	}
}

func TestReviewPostingEnableWithoutProjectKeepsTheStoredList(t *testing.T) {
	flow := scopedReviewFlow()
	config := flow["git_clone_config"].(map[string]any)
	config["platform_review"] = map[string]any{"enabled": false}
	state := &reviewPostingServer{flow: flow}
	startReviewPostingServer(t, state)
	if out, err := runReviewPosting(t, "enable", reviewFlowID, "--no-status"); err != nil {
		t.Fatalf("enable: %v\n%s", err, out)
	}
	if _, ok := savedBlock(t, state)["project_ids"]; ok {
		t.Fatalf("a flow without a list must post for every project: %v", savedBlock(t, state))
	}
	config = state.flow["git_clone_config"].(map[string]any)
	config["platform_review"] = map[string]any{"enabled": true, "project_ids": []any{postingProjectA}}
	if out, err := runReviewPosting(t, "enable", reviewFlowID, "--no-status"); err != nil {
		t.Fatalf("enable: %v\n%s", err, out)
	}
	if ids, _ := savedBlock(t, state)["project_ids"].([]any); len(ids) != 1 || ids[0] != postingProjectA {
		t.Fatalf("a stored list must be kept: %v", savedBlock(t, state))
	}
	cmd := newFlowReviewPostingCmd()
	enable, _, _ := cmd.Find([]string{"enable"})
	if help := enable.Flags().Lookup("project").Usage; !strings.Contains(help, "stored list is kept") {
		t.Fatalf("help = %q", help)
	}
}

func TestReviewPostingRecoveryDeadline(t *testing.T) {
	state := &reviewPostingServer{
		flow: newReviewFlow(),
		record: map[string]any{
			"status": "pending",
			"reason": "awaiting_sweep",
			"due_at": "2026-01-01T12:00:00Z",
		},
	}
	startReviewPostingServer(t, state)
	out, err := runReviewPosting(t, "status", reviewExecutionID)
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"automatic recovery", "Due at:      2026-01-01T12:00:00Z"} {
		if !strings.Contains(out, want) {
			t.Fatalf("output lacks %q:\n%s", want, out)
		}
	}
	for code, want := range map[string]string{
		"manual_publish_required":   "manual posting",
		"explicit_publish_required": "outside automatic recovery",
	} {
		if text := reviewReasonText(code); !strings.Contains(text, want) {
			t.Fatalf("%s text = %q, want %q", code, text, want)
		}
	}
}

func TestReviewPostingRefinalizePreviewAndApply(t *testing.T) {
	state := &reviewPostingServer{}
	startReviewPostingServer(t, state)
	out, err := runReviewPosting(t, "refinalize", reviewExecutionID)
	if err != nil {
		t.Fatalf("preview: %v %s", err, out)
	}
	if len(state.refinalize) != 1 || state.refinalize[0]["dry_run"] != true {
		t.Fatalf("preview body: %v", state.refinalize)
	}
	if !strings.Contains(out, `"eligible": true`) {
		t.Fatalf("preview output: %s", out)
	}
	_, err = runReviewPosting(t, "refinalize", reviewExecutionID, "--apply")
	if err == nil || len(state.refinalize) != 1 {
		t.Fatal("apply without preview digest must not make a request")
	}
	_, err = runReviewPosting(t, "refinalize", reviewExecutionID, "--apply", "--expected-digest", strings.Repeat("a", 64))
	if err != nil {
		t.Fatal(err)
	}
	if state.refinalize[1]["dry_run"] != false || state.refinalize[1]["expected_digest"] != strings.Repeat("a", 64) {
		t.Fatalf("apply body: %v", state.refinalize[1])
	}
}

func TestReviewPostingShowFlagsANonGitHubTrackerUpFront(t *testing.T) {
	state := &reviewPostingServer{flow: newReviewFlow(), trackerType: "gitlab"}
	startReviewPostingServer(t, state)

	out, err := runReviewPosting(t, "show", reviewFlowID)
	if err != nil {
		t.Fatalf("show: %v\n%s", err, out)
	}
	if !strings.Contains(out, "[missing] GitHub repositories") || !strings.Contains(out, "gitlab tracker") {
		t.Fatalf("the provider incompatibility is not shown: %q", out)
	}
	if strings.Contains(out, "[check in GitHub]") {
		t.Fatalf("a GitLab flow was sent to GitHub permissions: %q", out)
	}

	out, err = runReviewPosting(t, "show", reviewFlowID, "--json")
	if err != nil {
		t.Fatalf("show --json: %v\n%s", err, out)
	}
	if !strings.Contains(out, "supports GitHub repositories only") {
		t.Fatalf("json missing list lacks the provider reason: %q", out)
	}
}

func TestReviewPostingShowPassesAGitHubTracker(t *testing.T) {
	state := &reviewPostingServer{flow: newReviewFlow(), trackerType: "github"}
	startReviewPostingServer(t, state)

	out, err := runReviewPosting(t, "show", reviewFlowID)
	if err != nil {
		t.Fatalf("show: %v\n%s", err, out)
	}
	if !strings.Contains(out, "[ok] GitHub repositories") || !strings.Contains(out, "[check in GitHub]") {
		t.Fatalf("output = %q", out)
	}
}
