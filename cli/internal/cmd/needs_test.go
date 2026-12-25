package cmd

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/askbridge"
)

func fakeItemsServer(t *testing.T, body string, calls *int32) *httptest.Server {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(calls, 1)
		if r.Header.Get("Authorization") != "Bearer agent-token" {
			w.WriteHeader(http.StatusUnauthorized)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprint(w, body) //nolint:errcheck
	}))
	t.Cleanup(srv.Close)
	return srv
}

func withNeedsBackend(t *testing.T, baseURL string) {
	t.Helper()
	old := needsBackend
	needsBackend = func() (*askbridge.HTTPBackend, error) {
		return &askbridge.HTTPBackend{BaseURL: baseURL, Token: "agent-token"}, nil
	}
	t.Cleanup(func() { needsBackend = old })
}

func TestNeedsCountUsesCacheForSixtySeconds(t *testing.T) {
	var calls int32
	srv := fakeItemsServer(t, `{"items":[{"id":"a","status":"pending","tool_name":"ask_user","requested_at":"2026-01-01T00:00:00Z","answer":null},{"id":"b","status":"approved","tool_name":"ask_user","requested_at":"2026-01-01T00:00:00Z","answer":"yes"}]}`, &calls)
	withNeedsBackend(t, srv.URL)
	cache := filepath.Join(t.TempDir(), "needs-count.json")
	old := needsCountCachePath
	needsCountCachePath = func() string { return cache }
	t.Cleanup(func() { needsCountCachePath = old })

	now := time.Date(2026, 1, 1, 12, 0, 0, 0, time.UTC)
	var out bytes.Buffer
	writeNeedsCount(&out, now)
	if out.String() != "⚑ 1 need you · 1 answered" {
		t.Fatalf("segment: %q", out.String())
	}
	for _, offset := range []time.Duration{time.Second, 59 * time.Second} {
		out.Reset()
		writeNeedsCount(&out, now.Add(offset))
		if out.String() != "⚑ 1 need you · 1 answered" {
			t.Fatalf("cached segment: %q", out.String())
		}
	}
	if calls != 1 {
		t.Fatalf("API called %d times inside the cache window", calls)
	}
	writeNeedsCount(&out, now.Add(61*time.Second))
	if calls != 2 {
		t.Fatalf("cache not refreshed after 60s: %d calls", calls)
	}
}

func TestNeedsCountFailureStillStampsCache(t *testing.T) {
	var calls int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(&calls, 1)
		w.WriteHeader(http.StatusBadGateway)
	}))
	t.Cleanup(srv.Close)
	withNeedsBackend(t, srv.URL)
	cache := filepath.Join(t.TempDir(), "needs-count.json")
	old := needsCountCachePath
	needsCountCachePath = func() string { return cache }
	t.Cleanup(func() { needsCountCachePath = old })
	now := time.Now()
	var out bytes.Buffer
	writeNeedsCount(&out, now)
	writeNeedsCount(&out, now.Add(10*time.Second))
	if calls != 1 || out.String() != "" {
		t.Fatalf("calls=%d out=%q", calls, out.String())
	}
}

func TestRenderNeeds(t *testing.T) {
	yes := "yes"
	items := []askbridge.ItemState{
		{ID: "11111111-0000-0000-0000-000000000001", Status: "pending", Question: "Ship the release?", Options: []string{"yes", "no"}, Urgency: "today", DueAt: ""},
		{ID: "11111111-0000-0000-0000-000000000002", Status: "approved", Question: "Use the staging bucket?", Answer: &yes},
	}
	var out bytes.Buffer
	renderNeeds(&out, items, "github.com/example/repo")
	got := out.String()
	for _, want := range []string{"ID", "Ship the release?", "a) yes", "b) no", "answer: yes", "preloop answer <id>"} {
		if !strings.Contains(got, want) {
			t.Fatalf("missing %q in:\n%s", want, got)
		}
	}
	out.Reset()
	renderNeeds(&out, nil, "github.com/example/repo")
	if !strings.Contains(out.String(), "--all") {
		t.Fatalf("empty output: %s", out.String())
	}
}

func TestAnswerDecisionBody(t *testing.T) {
	opts := []string{"ship", "wait"}
	cases := []struct {
		in   string
		want map[string]any
	}{
		{"b", map[string]any{"approved": true, "selected_option": "wait"}},
		{"A", map[string]any{"approved": true, "selected_option": "ship"}},
		{"wait", map[string]any{"approved": true, "selected_option": "wait"}},
		{"c", map[string]any{"approved": true, "answer_text": "c"}},
		{"after the freeze", map[string]any{"approved": true, "answer_text": "after the freeze"}},
	}
	for _, tc := range cases {
		got, _ := json.Marshal(answerDecisionBody(tc.in, opts))
		want, _ := json.Marshal(tc.want)
		if string(got) != string(want) {
			t.Errorf("%q: got %s want %s", tc.in, got, want)
		}
	}
	got, _ := json.Marshal(answerDecisionBody("a", nil))
	if !strings.Contains(string(got), `"answer_text":"a"`) {
		t.Errorf("letter without options: %s", got)
	}
}

type fakeDecisionClient struct {
	options map[string][]string
	forms   map[string]bool
	calls   map[string]bool
	posts   []string
	bodies  []map[string]any
}

func (f *fakeDecisionClient) Get(path string, result interface{}) error {
	id := path[strings.LastIndex(path, "/")+1:]
	opts, ok := f.options[id]
	if !ok {
		return fmt.Errorf("API error (status 404)")
	}
	args := map[string]any{"options": opts}
	if f.forms[id] {
		args["input_schema"] = map[string]any{"type": "object"}
	}
	raw, _ := json.Marshal(map[string]any{"tool_args": args, "is_question": !f.calls[id]})
	return json.Unmarshal(raw, result)
}

func (f *fakeDecisionClient) Post(path string, body, _ interface{}) error {
	f.posts = append(f.posts, path)
	f.bodies = append(f.bodies, body.(map[string]any))
	return nil
}

func TestAnswerPairsUsesDecisionEndpoint(t *testing.T) {
	client := &fakeDecisionClient{options: map[string][]string{"id-1": {"ship", "wait"}, "id-2": nil}}
	var out bytes.Buffer
	err := answerPairs(&out, client, []string{"id-1", "a", "id-2", "free text", "id-3", "b"})
	if err == nil || !strings.Contains(err.Error(), "1 of 3") {
		t.Fatalf("err: %v", err)
	}
	if len(client.posts) != 2 || client.posts[0] != "/api/v1/approval-requests/id-1/decide" {
		t.Fatalf("posts: %v", client.posts)
	}
	if client.bodies[0]["selected_option"] != "ship" || client.bodies[1]["answer_text"] != "free text" {
		t.Fatalf("bodies: %v", client.bodies)
	}
	if !strings.Contains(out.String(), "✓ id-1 answered: ship") || !strings.Contains(out.String(), "✗ id-3") {
		t.Fatalf("output: %s", out.String())
	}
}

// An answer approves the request, so "no" to a call would let it run.
func TestAnswerPairsRefusesACall(t *testing.T) {
	client := &fakeDecisionClient{
		options: map[string][]string{"call-1": {"yes", "no"}},
		calls:   map[string]bool{"call-1": true},
	}
	var out bytes.Buffer
	if err := answerPairs(&out, client, []string{"call-1", "no"}); err == nil {
		t.Fatal("want an error for a call")
	}
	if len(client.posts) != 0 {
		t.Fatalf("a call was answered: %v", client.posts)
	}
	if !strings.Contains(out.String(), "not a question") {
		t.Fatalf("output: %s", out.String())
	}
}

// repo_key_for in backend/preloop/services/human_items.py is the other side
// of repoKey. The vectors below were computed with Python's hashlib exactly
// as that function does (sha256 of the stripped top-level path, 32 hex).
func TestRepoKeyMatchesBackendDerivation(t *testing.T) {
	for _, tc := range []struct {
		name string
		repo *repositoryIdentity
		want string
	}{
		{"remote", &repositoryIdentity{Remote: "github.com/Acme/Widgets", Toplevel: "/srv/work/widgets"}, "github.com/Acme/Widgets"},
		{"no remote", &repositoryIdentity{Toplevel: "/srv/work/widgets", NoRemote: true}, "local:a52ceca32beb2e58cbcfa6e4e99168de"},
		{"no remote, padded path with a space", &repositoryIdentity{Toplevel: " /Users/a b/työ ", NoRemote: true}, "local:206710dc1448a819f6ea876e84134345"},
		{"remote flagged no_remote falls back to the path", &repositoryIdentity{Remote: "x/y/z", Toplevel: "/srv/work/widgets", NoRemote: true}, "local:a52ceca32beb2e58cbcfa6e4e99168de"},
		{"nothing observed", &repositoryIdentity{}, ""},
		{"not a repository", nil, ""},
	} {
		if got := tc.repo.repoKey(); got != tc.want {
			t.Errorf("%s: repoKey = %q, want %q", tc.name, got, tc.want)
		}
	}
}

// The backend source must still derive the key the way repoKey does; a
// change there fails here instead of silently hiding items.
func TestRepoKeyBackendSourceUnchanged(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "backend", "preloop", "services", "human_items.py"))
	if err != nil {
		t.Fatalf("read backend source: %v", err)
	}
	src := string(raw)
	start := strings.Index(src, "def repo_key_for(")
	if start < 0 {
		t.Fatal("repo_key_for not found in the backend")
	}
	body := src[start:]
	if end := strings.Index(body[1:], "\ndef "); end > 0 {
		body = body[:end+1]
	}
	for _, want := range []string{
		`remote = normalize_repo_key(read("remote"))`,
		`if remote and not read("no_remote"):`,
		`toplevel = (read("toplevel") or "").strip()`,
		`hashlib.sha256(toplevel.encode("utf-8")).hexdigest()[:32]`,
		`return f"local:{digest}"`,
	} {
		if !strings.Contains(body, want) {
			t.Errorf("backend repo_key_for no longer contains %q; update repoKey to match", want)
		}
	}
}

func TestNeedsSendsLocalRepoKeyWithoutARemote(t *testing.T) {
	isolateGit(t)
	dir := t.TempDir()
	initGitRepo(t, dir)
	t.Chdir(dir)

	var query atomic.Value
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		query.Store(r.URL.Query().Get("repo_key"))
		fmt.Fprint(w, `{"items":[]}`) //nolint:errcheck
	}))
	t.Cleanup(srv.Close)
	withNeedsBackend(t, srv.URL)

	identity := resolveRepositoryIdentity(dir)
	if identity == nil || !identity.NoRemote {
		t.Fatalf("expected a work tree without a remote, got %+v", identity)
	}
	want := identity.repoKey()
	if !strings.HasPrefix(want, "local:") || len(want) != len("local:")+32 {
		t.Fatalf("local key shape: %q", want)
	}
	b, err := needsBackend()
	if err != nil {
		t.Fatal(err)
	}
	if _, err := listItems(context.Background(), b, currentRepoKey()); err != nil {
		t.Fatal(err)
	}
	if got, _ := query.Load().(string); got != want {
		t.Fatalf("repo_key sent = %q, want %q", got, want)
	}
}

func TestAnswerPairsRefusesFormItems(t *testing.T) {
	client := &fakeDecisionClient{
		options: map[string][]string{"form-1": nil},
		forms:   map[string]bool{"form-1": true},
	}
	var out bytes.Buffer
	if err := answerPairs(&out, client, []string{"form-1", "some text"}); err == nil {
		t.Fatal("want an error for a form item")
	}
	if len(client.posts) != 0 {
		t.Fatalf("form item was posted: %v", client.posts)
	}
	if !strings.Contains(out.String(), "has a form; answer it in Preloop") {
		t.Fatalf("output: %s", out.String())
	}
}

func TestNeedsCountsAndShowsDeclinedAsDecided(t *testing.T) {
	var calls int32
	srv := fakeItemsServer(t, `{"items":[{"id":"a","status":"pending","answer":null},{"id":"d","status":"declined","answer":null}]}`, &calls)
	withNeedsBackend(t, srv.URL)
	cache := filepath.Join(t.TempDir(), "needs-count.json")
	old := needsCountCachePath
	needsCountCachePath = func() string { return cache }
	t.Cleanup(func() { needsCountCachePath = old })
	var out bytes.Buffer
	writeNeedsCount(&out, time.Now())
	if out.String() != "⚑ 1 need you · 1 answered" {
		t.Fatalf("segment: %q", out.String())
	}
	out.Reset()
	renderNeeds(&out, []askbridge.ItemState{{ID: "d", Status: "declined", Question: "Ship it?"}}, "")
	if !strings.Contains(out.String(), "declined") {
		t.Fatalf("render: %s", out.String())
	}
}

func TestNeedsExpire(t *testing.T) {
	for _, tc := range []struct {
		name, body string
		want       []string
	}{
		{"nothing due", `{"defaulted":[],"held":[],"overdue":[]}`, []string{"Defaulted: none", "Held: none", "Overdue: none"}},
		{"items applied", `{"defaulted":["id-1"],"held":["id-2","id-3"],"overdue":[]}`, []string{"Defaulted (1):\n  id-1", "Held (2):\n  id-2\n  id-3", "Overdue: none"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var method, path string
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				method, path = r.Method, r.URL.Path
				w.Header().Set("Content-Type", "application/json")
				fmt.Fprint(w, tc.body) //nolint:errcheck
			}))
			t.Cleanup(srv.Close)
			withNeedsBackend(t, srv.URL)
			cmd := &cobra.Command{RunE: runNeeds}
			cmd.Flags().Bool("count", false, "")
			cmd.Flags().Bool("expire", false, "")
			var out bytes.Buffer
			cmd.SetOut(&out)
			cmd.SetArgs([]string{"--expire"})
			if err := cmd.Execute(); err != nil {
				t.Fatal(err)
			}
			if method != "POST" || !strings.HasSuffix(path, "/agents/items/expire") {
				t.Fatalf("call: %s %s", method, path)
			}
			for _, w := range tc.want {
				if !strings.Contains(out.String(), w) {
					t.Fatalf("output %q lacks %q", out.String(), w)
				}
			}
		})
	}
}
