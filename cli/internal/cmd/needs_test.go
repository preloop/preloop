package cmd

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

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
	posts   []string
	bodies  []map[string]any
}

func (f *fakeDecisionClient) Get(path string, result interface{}) error {
	id := path[strings.LastIndex(path, "/")+1:]
	opts, ok := f.options[id]
	if !ok {
		return fmt.Errorf("API error (status 404)")
	}
	raw, _ := json.Marshal(map[string]any{"tool_args": map[string]any{"options": opts}})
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
