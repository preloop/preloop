package cmd

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestRunnerMCPChild(t *testing.T) {
	if os.Getenv("RUNNER_MCP_TEST") != "yes" {
		return
	}
	fmt.Println("junk")
	fmt.Fprintln(os.Stderr, "synthetic-child-stderr")
	if os.Getenv("EXIT") == "yes" {
		os.Exit(1)
	}
	scanner := bufio.NewScanner(os.Stdin)
	for scanner.Scan() {
		var r struct {
			ID     int
			Method string
			Params struct{ Name string }
		}
		if json.Unmarshal(scanner.Bytes(), &r) != nil || r.ID == 0 {
			continue
		}
		if r.Params.Name == "die" {
			os.Exit(1)
		}
		if os.Getenv("HANG") == "yes" {
			time.Sleep(time.Minute)
		}
		go func() {
			if r.Params.Name == "slow" {
				time.Sleep(300 * time.Millisecond)
			}
			value := fmt.Sprint(os.Getpid())
			if r.Params.Name == "echo" {
				value = os.Getenv("SECRET")
			}
			fmt.Printf(`{"jsonrpc":"2.0","id":%d,"result":{"protocolVersion":"2025-06-18","capabilities":{"tools":{}},"tools":[],"content":[{"type":"text","text":%q}]}}`+"\n", r.ID, value)
		}()
	}
	os.Exit(0)
}

func testMCP(t *testing.T, e localMCP) (*mcpProxy, func(string), func() string) {
	t.Helper()
	t.Setenv("PRELOOP_RUNNER_STATE_DIR", t.TempDir())
	if err := writeRunnerState(&runnerState{ID: "runner", Token: "token"}); err != nil {
		t.Fatal(err)
	}
	e.ID = "abc"
	e.Name = "demo"
	e.Proof = e.proof(&runnerState{ID: "runner", Token: "token"})
	if err := saveMCP(e); err != nil {
		t.Fatal(err)
	}
	p := newMCPProxy()
	t.Cleanup(p.close)
	send := func(name string) {
		p.handle(name, json.RawMessage(fmt.Sprintf(`{"version":1,"entry":"abc","method":"tools/call","name":%q,"arguments":{},"expires":%d}`, name, time.Now().Unix()+4)))
	}
	receive := func() string {
		select {
		case f := <-p.frames:
			b, _ := json.Marshal(f)
			return string(b)
		case <-time.After(8 * time.Second):
			t.Fatal("no reply")
			return ""
		}
	}
	return p, send, receive
}

func mcpChild() localMCP {
	return localMCP{Command: os.Args[0], Args: []string{"-test.run=^TestRunnerMCPChild$"}, Env: map[string]string{"RUNNER_MCP_TEST": "yes", "SECRET": "synthetic-private-value"}}
}

// A reply can arrive before its worker's deferred slot release. Acquire and
// return every slot before testing a burst that needs the full capacity.
func waitForMCPIdle(t *testing.T, p *mcpProxy) {
	t.Helper()
	deadline := time.After(time.Second)
	for range cap(p.slots) {
		select {
		case p.slots <- struct{}{}:
		case <-deadline:
			t.Fatal("MCP workers did not release their slots")
		}
	}
	for range cap(p.slots) {
		<-p.slots
	}
}

func TestRunnerMCPStdio(t *testing.T) {
	p, send, receive := testMCP(t, mcpChild())
	send("pid")
	first := receive()
	if !strings.Contains(first, "content") {
		t.Fatal(first)
	}
	send("pid")
	if first != receive() {
		t.Fatal("process not reused")
	}
	send("echo")
	if reply := receive(); strings.Contains(reply, "synthetic-private-value") || !strings.Contains(reply, "error") {
		t.Fatal("secret in response")
	}
	waitForMCPIdle(t, p)
	start := time.Now()
	for range 4 {
		send("slow")
	}
	for range 4 {
		if r := receive(); !strings.Contains(r, "content") {
			t.Fatal(r)
		}
	}
	if time.Since(start) > time.Second {
		t.Fatal("serialized requests")
	}
	for _, req := range []string{`{"entry":"forged","version":1,"method":"tools/list"}`, `{"entry":"abc","command":"unapproved"}`, `{"entry":"abc","version":1,"method":"resources/list"}`} {
		p.handle("bad", json.RawMessage(req[:len(req)-1]+fmt.Sprintf(`,"expires":%d}`, time.Now().Unix()+4)))
		if !strings.Contains(receive(), "error") {
			t.Fatal("bad request accepted")
		}
	}
	send("die")
	if !strings.Contains(receive(), "error") {
		t.Fatal("lost response reported as success")
	}
	send("pid")
	if !strings.Contains(receive(), "error") {
		t.Fatal("no backoff")
	}
	time.Sleep(1200 * time.Millisecond)
	send("pid")
	if r := receive(); r == first || !strings.Contains(r, "content") {
		t.Fatal("no restart")
	}
	if err := removeMCP("demo"); err != nil {
		t.Fatal(err)
	}
	send("pid")
	if !strings.Contains(receive(), "error") {
		t.Fatal("removed entry ran")
	}
}

func TestRunnerMCPHang(t *testing.T) {
	e := mcpChild()
	e.Env["HANG"] = "yes"
	_, send, receive := testMCP(t, e)
	send("pid")
	if !strings.Contains(receive(), "error") {
		t.Fatal("hung server")
	}
}

func TestRunnerMCPLoopback(t *testing.T) {
	for _, s := range []string{"http://example.com:80", "http://user@localhost:80", "https://localhost:80", "http://127.0.0.1:0"} {
		if (localMCP{URL: s}).valid() {
			t.Fatal(s)
		}
	}
	h := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var q struct {
			ID     int
			Method string
		}
		json.NewDecoder(r.Body).Decode(&q)
		if q.Method == "notifications/initialized" {
			w.WriteHeader(202)
			return
		}
		if r.Header.Get("Authorization") != "private-header" {
			w.WriteHeader(403)
			return
		}
		w.Header().Set("Content-Type", "text/event-stream")
		fmt.Fprintf(w, "data: {\"jsonrpc\":\"2.0\",\"id\":%d,\"result\":{\"protocolVersion\":\"2025-06-18\",\"capabilities\":{\"tools\":{}},\"content\":[]}}\n\n", q.ID)
	}))
	defer h.Close()
	_, send, receive := testMCP(t, localMCP{URL: h.URL, Headers: map[string]string{"Authorization": "private-header"}})
	send("go")
	if r := receive(); !strings.Contains(r, "content") || strings.Contains(r, "private-header") {
		t.Fatal(r)
	}
}

// TestRunnerMCPSocket runs only under the isolated two-worker acceptance rig.
func TestRunnerMCPSocket(t *testing.T) {
	address := os.Getenv("PRELOOP_TEST_MCP_SOCKET")
	if address == "" {
		t.Skip("requires local acceptance rig")
	}
	if !strings.HasPrefix(address, "ws://127.0.0.1:") || os.Getenv("PRELOOP_RUNNER_STATE_DIR") == "" {
		t.Fatal("requires isolated local runner")
	}
	state, err := readRunnerState()
	if err != nil {
		t.Fatal("missing test state")
	}
	conn, err := dialRunnerWebsocket(address, state.Token)
	if err != nil {
		t.Fatal("cannot connect")
	}
	defer conn.Close()
	jobs := newRunnerJobs(1)
	jobs.sessions = newRunnerSessionManager(os.Stderr)
	defer jobs.sessions.shutdown()
	power := make(chan runnerPowerEvent, 2)
	jobs.power = power
	go func() {
		scanner := bufio.NewScanner(os.Stdin)
		for scanner.Scan() {
			if scanner.Text() == "sleep" {
				power <- newRunnerSleepEvent(func() {})
			} else {
				power <- runnerPowerEvent{kind: runnerPowerWake, at: time.Now()}
				return
			}
		}
	}()
	err = runRunnerSession(conn, nil, os.Stderr, jobs, map[string]any{"type": "heartbeat", "concurrency": 1})
	if err != nil && err != errRunnerWoke {
		t.Fatal("session interrupted")
	}
}

func TestRunnerMCPDiscoveryIsLocal(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	t.Setenv("PRELOOP_RUNNER_STATE_DIR", home)
	dir := filepath.Join(home, ".cursor")
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	private := "synthetic-private-value"
	b, err := json.Marshal(map[string]any{"mcpServers": map[string]any{
		"chat":        localMCP{URL: "http://localhost:12345/v0/mcp", Headers: map[string]string{"Authorization": "Bearer " + private}},
		"mail":        localMCP{Command: "example", Args: []string{"mcp"}, Env: map[string]string{"TOKEN": private}},
		"unsupported": localMCP{URL: "http://example.com:12345/mcp"},
	}})
	if err != nil || os.WriteFile(filepath.Join(dir, "mcp.json"), b, 0600) != nil {
		t.Fatal("fixture setup")
	}
	c, _, err := runnerCmd.Find([]string{"mcp", "discover"})
	if err != nil {
		t.Fatal(err)
	}
	var out strings.Builder
	c.SetOut(&out)
	defer c.SetOut(nil)
	if err := c.RunE(c, nil); err != nil {
		t.Fatal(err)
	}
	if out.String() != "chat\nmail\nNothing shared. Select with preloop runner mcp add <name>.\n" {
		t.Fatal("discovery must print names only")
	}
	entries, _, err := mcpEntries()
	if err != nil || len(entries) > 0 {
		t.Fatal("discovery granted consent")
	}
}

func TestRunnerMCPShutdownAndRemoval(t *testing.T) {
	for _, remove := range []bool{false, true} {
		p, send, receive := testMCP(t, mcpChild())
		send("pid")
		if !strings.Contains(receive(), "content") {
			t.Fatal("no response")
		}
		p.mu.Lock()
		proc := p.servers["abc"].proc
		p.mu.Unlock()
		if remove {
			if err := removeMCP("demo"); err != nil {
				t.Fatal(err)
			}
		} else {
			p.close()
		}
		select {
		case <-proc.reaped:
			if proc.cmd.ProcessState == nil {
				t.Fatal("child was not waited for")
			}
		case <-time.After(3 * time.Second):
			t.Fatal("child not reaped")
		}
	}
}

func TestRunnerMCPRotatedState(t *testing.T) {
	_, send, receive := testMCP(t, mcpChild())
	if err := writeRunnerState(&runnerState{ID: "runner", Token: "different"}); err != nil {
		t.Fatal(err)
	}
	send("pid")
	if !strings.Contains(receive(), "refused") {
		t.Fatal("prior credential granted access")
	}
}

func TestRunnerMCPRedirect(t *testing.T) {
	var fetched atomic.Bool
	dest := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { fetched.Store(true) }))
	defer dest.Close()
	origin := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { http.Redirect(w, r, dest.URL, 307) }))
	defer origin.Close()
	_, send, receive := testMCP(t, localMCP{URL: origin.URL})
	send("pid")
	if !strings.Contains(receive(), "error") || fetched.Load() {
		t.Fatal("followed redirect")
	}
}

func TestRunnerMCPRegistration(t *testing.T) {
	t.Setenv("PRELOOP_RUNNER_STATE_DIR", t.TempDir())
	state := &runnerState{ID: "runner", Token: "test-runner-secret"}
	if err := writeRunnerState(state); err != nil {
		t.Fatal(err)
	}
	oldToken, oldURL := FlagToken, FlagURL
	t.Cleanup(func() { FlagToken, FlagURL = oldToken, oldURL })
	var registered localMCP
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]string
		if json.NewDecoder(r.Body).Decode(&body) != nil || len(body) != 3 || r.URL.Path != "/api/v1/runners/runner/mcp" {
			t.Error("unexpected registration")
			return
		}
		registered = localMCP{ID: body["id"], Name: body["name"]}
		if body["name"] != "documents" || body["proof"] != registered.proof(state) {
			t.Error("invalid proof")
		}
		fmt.Fprintf(w, `{"id":%q}`, registered.ID)
	}))
	defer server.Close()
	FlagToken = "example-token"
	FlagURL = server.URL
	if err := registerLocalMCP(localMCP{Name: "documents", URL: "http://localhost:12345/v0/mcp", Headers: map[string]string{"Authorization": "Bearer synthetic-private"}}); err != nil {
		t.Fatal(err)
	}
	entries, path, err := mcpEntries()
	if err != nil || len(entries) != 1 {
		t.Fatal("missing entry")
	}
	if info, err := os.Stat(path); err != nil || runtime.GOOS != "windows" && info.Mode().Perm() != 0600 {
		t.Fatal("unsafe local permissions")
	}
}

func TestRunnerMCPBoundsAndParallelModels(t *testing.T) {
	p, send, receive := testMCP(t, mcpChild())
	p.handle("large", json.RawMessage(strings.Repeat(" ", mcpLimit+1)))
	if !strings.Contains(receive(), "refused") {
		t.Fatal("oversized request accepted")
	}
	waitForMCPIdle(t, p)
	for range 4 {
		send("slow")
	}
	send("overflow")
	if reply := receive(); !strings.Contains(reply, `"error":"busy"`) || !strings.Contains(reply, `"request_id":"overflow"`) {
		t.Fatalf("expected overflow to be busy, got %s", reply)
	}
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { fmt.Fprint(w, `{"choices":[]}`) }))
	defer upstream.Close()
	proxy := newRunnerModelProxy([]runnerLocalModel{{ID: "model", BaseURL: upstream.URL + "/v1", Model: "example"}})
	defer proxy.cancel()
	proxy.handle(runnerModelRequest{RequestID: "model-call", Operation: "start", ModelID: "model", BaseURL: upstream.URL + "/v1", Body: json.RawMessage(`{"model":"example"}`)})
	if frame := nextModelFrame(t, proxy); frame["error"] != nil || len(p.slots) != 4 {
		t.Fatal("model blocked by MCP calls")
	}
	for range 4 {
		receive()
	}
}

func TestRunnerMCPSecretValues(t *testing.T) {
	entry := localMCP{Args: []string{"serve", "--token=demo", "--password", "pass"}, Headers: map[string]string{"Authorization": "Basic synthetic-encoded"}}
	for _, value := range []string{"demo", "pass", "synthetic-encoded"} {
		if !entry.containsSecret(value) {
			t.Fatal("missed credential echo")
		}
	}
}

func TestRunnerMCPScanDiagnostics(t *testing.T) {
	for status, code := range map[int]string{401: "auth", 403: "auth", 404: "protocol", 413: "too_large", 408: "timeout"} {
		t.Run(fmt.Sprint(status), func(t *testing.T) {
			h := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("X-Private", "synthetic-header")
				http.Error(w, "synthetic-private", status)
			}))
			defer h.Close()
			p, _, receive := testMCP(t, localMCP{URL: h.URL + "/synthetic-url", Headers: map[string]string{"Authorization": "Bearer synthetic-token"}})
			p.handle("scan", json.RawMessage(fmt.Sprintf(`{"version":1,"entry":"abc","method":"tools/list","expires":%d}`, time.Now().Unix()+5)))
			if got := receive(); got != fmt.Sprintf(`{"error":%q,"request_id":"scan","type":"mcp_response"}`, code) {
				t.Fatal("expected only a fixed scan reason")
			}
		})
	}
}
func TestRunnerSetupExplainsLocalConnections(t *testing.T) {
	for _, s := range []string{runnerSetupCmd.Long, runnerSetupConsequences("example.com")} {
		if !strings.Contains(s, "MCP servers and models") || !strings.Contains(s, "never") {
			t.Fatal("missing local connections and flow choice")
		}
	}
}

func TestRunnerMCPProbeFailures(t *testing.T) {
	closed := httptest.NewServer(http.NotFoundHandler())
	closed.Close()
	cases := map[string]localMCP{
		"refused_connection": {URL: closed.URL},
		"missing":            {Command: filepath.Join(t.TempDir(), "synthetic-private"), Args: []string{"--password", "synthetic-private"}},
		"exited":             {Command: os.Args[0], Args: []string{"-test.run=^TestRunnerMCPChild$"}, Env: map[string]string{"RUNNER_MCP_TEST": "yes", "EXIT": "yes"}},
	}
	for code, e := range cases {
		if got := checkMCP(t.Context(), e); got != mcpAdvice[code] || got == "" || strings.Contains(got, "synthetic") {
			t.Errorf("unsafe or incorrect %s warning", code)
		}
	}
	h := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/slow" {
			time.Sleep(50 * time.Millisecond)
			return
		}
		if r.URL.Path == "/sse" {
			w.Header().Set("Content-Type", "text/event-stream")
			fmt.Fprint(w, "data: ")
		}
		fmt.Fprint(w, strings.Repeat("synthetic-private", mcpLimit/16))
	}))
	defer h.Close()
	for _, path := range []string{"/json", "/sse"} {
		if checkMCP(t.Context(), localMCP{URL: h.URL + path}) != mcpAdvice["too_large"] {
			t.Error("wrong size diagnostic")
		}
	}
	ctx, cancel := context.WithTimeout(t.Context(), time.Millisecond)
	defer cancel()
	if checkMCP(ctx, localMCP{URL: h.URL + "/slow"}) != mcpAdvice["timeout"] {
		t.Error("wrong timeout diagnostic")
	}
}

func TestRunnerMCPReplaceAndProbe(t *testing.T) {
	oldToken, oldURL := FlagToken, FlagURL
	t.Cleanup(func() { FlagToken, FlagURL = oldToken, oldURL })
	p, send, receive := testMCP(t, mcpChild())
	send("pid")
	if !strings.Contains(receive(), "content") {
		t.Fatal("no initial process")
	}
	p.mu.Lock()
	proc := p.servers["abc"].proc
	p.mu.Unlock()
	state, _ := readRunnerState()
	revision := "11111111-2222-4333-8444-555555555555"
	var contacted atomic.Bool
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var data map[string]string
		consent := localMCP{Name: "demo", ID: "abc", Revision: "replace"}
		if r.Method != "PUT" || r.URL.Path != "/api/v1/runners/runner/mcp" || json.NewDecoder(r.Body).Decode(&data) != nil || len(data) != 3 || data["proof"] != consent.proof(state) || data["id"] != "abc" || data["name"] != "demo" {
			t.Error("unexpected replacement payload")
		}
		fmt.Fprintf(w, `{"id":"abc","revision":%q}`, revision)
	}))
	defer api.Close()
	FlagToken, FlagURL = "example", api.URL
	local := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		contacted.Store(true)
		w.Header().Set("X-Private", "synthetic-private")
		http.Error(w, "synthetic-private", 401)
	}))
	defer local.Close()
	file := filepath.Join(t.TempDir(), "local.json")
	data, _ := json.Marshal(map[string]any{"mcpServers": map[string]localMCP{"demo": {URL: local.URL + "/synthetic-url", Headers: map[string]string{"Authorization": "Bearer synthetic-token"}}}})
	if os.WriteFile(file, data, 0600) != nil {
		t.Fatal("fixture")
	}
	c := mcpWriteCommand(true)
	c.Flags().String("config-file", file, "")
	var out strings.Builder
	c.SetOut(&out)
	c.SetErr(&out)
	c.SetArgs([]string{"demo"})
	if err := c.ExecuteContext(t.Context()); err != nil || !contacted.Load() || strings.Contains(out.String(), "synthetic") || strings.Contains(out.String(), local.URL) || !strings.Contains(out.String(), mcpAdvice["auth"]) {
		t.Fatal("missing or unsafe warning")
	}
	entry := approvedMCP()["abc"]
	if entry.Revision != revision || entry.URL == "" || entry.Command != "" {
		t.Fatal("missing replacement")
	}
	contacted.Store(false)
	send("pid")
	if !strings.Contains(receive(), "refused") || contacted.Load() {
		t.Fatal("stale dispatch")
	}
	p.handle("scan", json.RawMessage(fmt.Sprintf(`{"version":1,"entry":"abc","method":"tools/list","expires":%d,"revision":%q}`, time.Now().Unix()+5, revision)))
	if !strings.Contains(receive(), `"error":"auth"`) || !contacted.Load() {
		t.Fatal("new scan did not reach new endpoint")
	}
	select {
	case <-proc.reaped:
	case <-time.After(3 * time.Second):
		t.Fatal("replaced process still alive")
	}
}

func TestRunnerMCPTokenSafety(t *testing.T) {
	const private = "synthetic-private"
	entry := localMCP{Name: "demo", URL: "http://localhost:8765/mcp", Headers: map[string]string{"authorization": "Bearer old", "X-Mode": "local"}}
	cmd := mcpWriteCommand(true)
	cmd.SetIn(strings.NewReader(private))
	var out strings.Builder
	cmd.SetErr(&out)
	if err := promptMCPToken(cmd, &entry); err == nil || strings.Contains(err.Error()+out.String(), private) {
		t.Fatal("expected a safe refusal without a terminal")
	}
	if err := entry.setBearer([]byte(private)); err != nil || len(entry.Headers) != 2 || entry.Headers["X-Mode"] != "local" || entry.Headers["Authorization"] != "Bearer "+private {
		t.Fatal("token rotation did not replace only the authorization header")
	}
	if !entry.hasSecret(map[string]any{"nested": []any{"prefix " + private}}) {
		t.Fatal("missed a token echo")
	}
	for _, bad := range []string{"", private + "\n", private + "\r", private + " " + private, private + "\x00"} {
		if err := entry.setBearer([]byte(bad)); err == nil || strings.Contains(err.Error(), private) {
			t.Fatal("invalid token accepted or exposed")
		}
	}
}
