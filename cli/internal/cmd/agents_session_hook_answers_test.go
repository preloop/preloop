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
	testAnswerOne = `<preloop-answer item="item-1">` + "\n" +
		`<operator-note id="item-item-1" from="Dana" auth="preloop">` + "\n" +
		"Answer to your question 'Ship on Friday?' (answered in Preloop by Dana):\nb\n</operator-note>\n" +
		"When you have taken this answer into account, run `preloop needs ack item-1`.\n</preloop-answer>"
	testAnswerTwo = `<preloop-answer item="item-2">` + "\n" +
		"Answer to your question 'Which region?' (default applied):\neu\n" +
		"When you have taken this answer into account, run `preloop needs ack item-2`.\n</preloop-answer>"
)

// answersHookServer serves session-start and the notes pull with the given
// texts, and records the repository each call carried.
func answersHookServer(t *testing.T, sessionAnswers, notesText string) (*httptest.Server, *[]map[string]interface{}) {
	t.Helper()
	bodies := &[]map[string]interface{}{}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]interface{}
		_ = json.NewDecoder(r.Body).Decode(&body)
		body["_path"] = r.URL.Path
		*bodies = append(*bodies, body)
		switch r.URL.Path {
		case agentSessionStartPath:
			resp := map[string]interface{}{
				"runtime_session_id": "11111111-2222-3333-4444-555555555555",
				"started_at":         "2026-12-05T09:00:00+00:00",
				"created":            true,
			}
			if sessionAnswers != "" {
				resp["human_item_answers"] = sessionAnswers
			}
			_ = json.NewEncoder(w).Encode(resp)
		case agentNotesPendingPath:
			if notesText == "" {
				_, _ = w.Write([]byte(`{"notes":[],"text":null,"channel_event":null}`))
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]interface{}{"notes": []interface{}{}, "text": notesText})
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(srv.Close)
	return srv, bodies
}

// sessionStartContext runs the SessionStart hook and returns the
// additionalContext it hands the model ("" when it wrote none).
func sessionStartContext(t *testing.T, srv *httptest.Server, cwd string) string {
	t.Helper()
	home := t.TempDir()
	testenv.SetHome(t, home)
	withHumanItemsPaths(t, inProcessSelfTest)
	writeTestPermissionCredential(t, home, "claude_machine", permissionHookCredential{
		BaseURL: srv.URL,
		Token:   "agt_session",
		Source:  permissionSourceClaudeCode,
	})
	raw, _ := json.Marshal(map[string]interface{}{
		"hook_event_name": "SessionStart",
		"session_id":      "sess-answers",
		"cwd":             cwd,
	})
	var stdout bytes.Buffer
	agentsSessionHookCmd.SetIn(bytes.NewReader(raw))
	agentsSessionHookCmd.SetErr(&bytes.Buffer{})
	agentsSessionHookCmd.SetOut(&stdout)
	if err := agentsSessionHookCmd.Flags().Set("source", permissionSourceClaudeCode); err != nil {
		t.Fatal(err)
	}
	if err := runAgentsSessionHook(agentsSessionHookCmd, nil); err != nil {
		t.Fatal(err)
	}
	if strings.TrimSpace(stdout.String()) == "" {
		return ""
	}
	var decoded struct {
		HookSpecificOutput struct {
			HookEventName     string `json:"hookEventName"`
			AdditionalContext string `json:"additionalContext"`
		} `json:"hookSpecificOutput"`
	}
	if err := json.Unmarshal(stdout.Bytes(), &decoded); err != nil {
		t.Fatalf("hook output is not one JSON document: %v\n%s", err, stdout.String())
	}
	if decoded.HookSpecificOutput.AdditionalContext != "" && decoded.HookSpecificOutput.HookEventName != "SessionStart" {
		t.Fatalf("event name: %q", decoded.HookSpecificOutput.HookEventName)
	}
	return decoded.HookSpecificOutput.AdditionalContext
}

func TestSessionStartSurfacesHumanItemAnswers(t *testing.T) {
	srv, _ := answersHookServer(t, testAnswerOne+"\n\n"+testAnswerTwo, "")
	got := sessionStartContext(t, srv, "")
	for _, want := range []string{
		"Ship on Friday?", "Which region?",
		"`preloop needs ack item-1`", "`preloop needs ack item-2`",
	} {
		if !strings.Contains(got, want) {
			t.Errorf("additional context lacks %q:\n%s", want, got)
		}
	}
}

func TestSessionStartWithoutAnswersWritesNoContext(t *testing.T) {
	srv, _ := answersHookServer(t, "", "")
	if got := sessionStartContext(t, srv, ""); got != "" {
		t.Fatalf("context without notes or answers: %q", got)
	}
}

func TestSessionStartShowsEachAnswerOnceBesideNotes(t *testing.T) {
	note := `<operator-note id="n1" from="Dana" auth="preloop">` + "\nrebase first\n</operator-note>"
	// The notes pull already carries answer one; session start carries both.
	srv, _ := answersHookServer(t, testAnswerOne+"\n\n"+testAnswerTwo, note+"\n\n"+testAnswerOne)
	got := sessionStartContext(t, srv, "")
	if !strings.HasPrefix(got, note) {
		t.Fatalf("the note must come first:\n%s", got)
	}
	for item, want := range map[string]int{"item-1": 1, "item-2": 1} {
		if n := strings.Count(got, `<preloop-answer item="`+item+`">`); n != want {
			t.Errorf("answer %s appears %d times, want %d:\n%s", item, n, want, got)
		}
	}
}

func TestSessionStartSendsRepositoryForAnswerMatching(t *testing.T) {
	isolateGit(t)
	dir := t.TempDir()
	initGitRepo(t, dir)
	srv, bodies := answersHookServer(t, "", "")
	sessionStartContext(t, srv, dir)
	seen := map[string]bool{}
	for _, body := range *bodies {
		path, _ := body["_path"].(string)
		repo, _ := body["repository"].(map[string]interface{})
		if repo == nil {
			t.Errorf("%s carried no repository", path)
			continue
		}
		if repo["no_remote"] != true || repo["toplevel"] == "" {
			t.Errorf("%s repository: %v", path, repo)
		}
		seen[path] = true
	}
	if !seen[agentSessionStartPath] || !seen[agentNotesPendingPath] {
		t.Fatalf("calls seen: %v", seen)
	}
}

func TestMergeHumanItemAnswers(t *testing.T) {
	if got := mergeHumanItemAnswers("notes", "  "); got != "notes" {
		t.Fatalf("empty answers changed the notes: %q", got)
	}
	// A text the backend did not wrap still reaches the model, with the
	// acknowledgement instruction added.
	got := mergeHumanItemAnswers("", "Answer: yes")
	if !strings.Contains(got, "Answer: yes") || !strings.Contains(got, "preloop needs ack <id>") {
		t.Fatalf("unwrapped answer: %q", got)
	}
	if got := mergeHumanItemAnswers(testAnswerOne, testAnswerOne); got != testAnswerOne {
		t.Fatalf("duplicate answer not dropped: %q", got)
	}
}
