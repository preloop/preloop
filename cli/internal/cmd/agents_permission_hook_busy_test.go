package cmd

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/testenv"
)

// busyPermissionServer answers the first `busy` checks with the given status
// and headers, then allows. It records each request's proposed approval id.
type busyPermissionServer struct {
	mu       sync.Mutex
	requests int
	ids      []string
	server   *httptest.Server
}

func newBusyPermissionServer(t *testing.T, busy, status int, headers map[string]string) *busyPermissionServer {
	t.Helper()
	state := &busyPermissionServer{}
	state.server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body permissionCheckRequest
		_ = json.NewDecoder(r.Body).Decode(&body)
		state.mu.Lock()
		state.requests++
		count := state.requests
		state.ids = append(state.ids, body.ApprovalRequestID)
		state.mu.Unlock()
		if count <= busy {
			for name, value := range headers {
				w.Header().Set(name, value)
			}
			w.WriteHeader(status)
			_, _ = w.Write([]byte(`{"detail":"Server database connection pool is exhausted. Please retry shortly."}`))
			return
		}
		_ = json.NewEncoder(w).Encode(permissionCheckResponse{Decision: "allow", Reason: "allowed by rule"})
	}))
	t.Cleanup(state.server.Close)
	home := t.TempDir()
	testenv.SetHome(t, home)
	writeTestPermissionCredential(t, home, "codex-agent", permissionHookCredential{
		BaseURL: state.server.URL,
		Token:   "agt_synthetic",
		Source:  permissionSourceCodexCLI,
	})
	previous := permissionCheckBusyWaitUnit
	permissionCheckBusyWaitUnit = time.Millisecond
	t.Cleanup(func() { permissionCheckBusyWaitUnit = previous })
	return state
}

func (s *busyPermissionServer) decide(failOpen bool) hookDecision {
	raw := []byte(`{"tool_name":"Bash","tool_input":{"command":"ls"}}`)
	return resolvePermissionDecision(permissionSourceCodexCLI, raw, failOpen)
}

// A server that was briefly unable to decide says so and when to ask again.
// The hook used to deny the tool call on that first answer.
func TestPermissionCheckAsksAgainWhenTheServerIsBrieflyBusy(t *testing.T) {
	for _, busy := range []int{1, permissionCheckBusyRetries} {
		state := newBusyPermissionServer(t, busy, http.StatusServiceUnavailable, map[string]string{"Retry-After": "1"})
		decision := state.decide(false)
		if decision.Behavior != "allow" || decision.Reason != "allowed by rule" {
			t.Fatalf("busy=%d: the server's decision was not used: %+v", busy, decision)
		}
		if state.requests != busy+1 {
			t.Fatalf("busy=%d: expected %d requests, got %d", busy, busy+1, state.requests)
		}
		for _, id := range state.ids {
			// One proposed id for every attempt: a repeat cannot open a second approval.
			if id == "" || id != state.ids[0] {
				t.Fatalf("busy=%d: attempts proposed different approval ids: %v", busy, state.ids)
			}
		}
	}
}

// Asking again is bounded, and a server that stays busy still denies.
func TestPermissionCheckStillDeniesWhenTheServerStaysBusy(t *testing.T) {
	state := newBusyPermissionServer(t, 1000, http.StatusServiceUnavailable, map[string]string{"Retry-After": "1"})
	decision := state.decide(false)
	if decision.Behavior != "deny" {
		t.Fatalf("a check that never got a decision must deny: %+v", decision)
	}
	if want := 1 + permissionCheckBusyRetries; state.requests != want {
		t.Fatalf("expected %d requests, got %d", want, state.requests)
	}
}

// Only the server's own "ask again" is repeated. A proxy's 503, another
// server error and a refusal keep their single attempt and their meaning.
func TestPermissionCheckDoesNotRepeatOtherAnswers(t *testing.T) {
	cases := []struct {
		name    string
		status  int
		headers map[string]string
	}{
		{"503 without Retry-After", http.StatusServiceUnavailable, nil},
		{"500 with Retry-After", http.StatusInternalServerError, map[string]string{"Retry-After": "1"}},
		{"504 with Retry-After", http.StatusGatewayTimeout, map[string]string{"Retry-After": "1"}},
		{"401 with Retry-After", http.StatusUnauthorized, map[string]string{"Retry-After": "1"}},
		{"429 with Retry-After", http.StatusTooManyRequests, map[string]string{"Retry-After": "1"}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			state := newBusyPermissionServer(t, 1, tc.status, tc.headers)
			decision := state.decide(false)
			if decision.Behavior != "deny" || state.requests != 1 {
				t.Fatalf("expected one denied attempt, got %d requests and %+v", state.requests, decision)
			}
		})
	}
}

// The wait the server asks for never outlasts the hook's own deadline.
func TestPermissionCheckDoesNotWaitPastItsDeadline(t *testing.T) {
	state := newBusyPermissionServer(t, 1, http.StatusServiceUnavailable, map[string]string{"Retry-After": "600"})
	permissionCheckBusyWaitUnit = time.Second
	previous := permissionHookDeadline
	permissionHookDeadline = func(permissionHookCredential) time.Duration { return 2 * time.Second }
	t.Cleanup(func() { permissionHookDeadline = previous })
	started := time.Now()
	decision := state.decide(false)
	if decision.Behavior != "deny" || state.requests != 1 {
		t.Fatalf("expected one denied attempt, got %d requests and %+v", state.requests, decision)
	}
	if waited := time.Since(started); waited > time.Second {
		t.Fatalf("the hook waited %s for a retry it could not make", waited)
	}
}

func TestPermissionCheckBusyWait(t *testing.T) {
	cases := []struct {
		status int
		header string
		want   time.Duration
		busy   bool
	}{
		{http.StatusServiceUnavailable, "1", time.Second, true},
		{http.StatusServiceUnavailable, "2", 2 * time.Second, true},
		{http.StatusServiceUnavailable, "0", time.Second, true},
		{http.StatusServiceUnavailable, "600", permissionCheckBusyWaitCap, true},
		{http.StatusServiceUnavailable, "Wed, 21 Oct 2026 07:28:00 GMT", time.Second, true},
		{http.StatusServiceUnavailable, "", 0, false},
		{http.StatusBadGateway, "1", 0, false},
		{http.StatusOK, "1", 0, false},
	}
	for _, tc := range cases {
		resp := &http.Response{StatusCode: tc.status, Header: http.Header{}}
		if tc.header != "" {
			resp.Header.Set("Retry-After", tc.header)
		}
		wait, busy := permissionCheckBusyWait(resp)
		if wait != tc.want || busy != tc.busy {
			t.Errorf("status %d Retry-After %q: got %s %t, want %s %t", tc.status, tc.header, wait, busy, tc.want, tc.busy)
		}
	}
}
