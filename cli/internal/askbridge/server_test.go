package askbridge

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"strings"
	"sync"
	"testing"
	"time"
)

const testToken = "item-secret-do-not-leak"

type fakeBackend struct {
	mu          sync.Mutex
	fileErr     error
	filed       Filed
	fileArgs    map[string]any
	dialogShown bool
	state       ItemState
	terminal    []string
	conflict    *Conflict
	termErr     error
	acks        []string
	getTokens   []string
}

func (f *fakeBackend) File(_ context.Context, args map[string]any, dialogShown bool) (Filed, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.fileArgs, f.dialogShown = args, dialogShown
	if f.fileErr != nil {
		return Filed{}, f.fileErr
	}
	return f.filed, nil
}

func (f *fakeBackend) Get(_ context.Context, id, token string) (ItemState, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.getTokens = append(f.getTokens, token)
	return f.state, nil
}

func (f *fakeBackend) TerminalAnswer(_ context.Context, id, token, answer string) (ItemState, *Conflict, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.terminal = append(f.terminal, answer)
	if f.termErr != nil {
		return ItemState{}, nil, f.termErr
	}
	if f.conflict != nil {
		return ItemState{}, f.conflict, nil
	}
	return ItemState{ID: id, Status: "answered", Answer: &answer, AnsweredVia: "terminal"}, nil, nil
}

func (f *fakeBackend) Ack(_ context.Context, id string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.acks = append(f.acks, id)
	return nil
}

func (f *fakeBackend) answerRemotely(text, by string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.state = ItemState{ID: f.filed.ID, Status: "answered", Answer: &text, AnsweredVia: "console", AnsweredBy: by}
}

func (f *fakeBackend) declineRemotely(by string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.state = ItemState{ID: f.filed.ID, Status: "declined", AnsweredVia: "console", AnsweredBy: by}
}

func (f *fakeBackend) ackCount() int {
	f.mu.Lock()
	defer f.mu.Unlock()
	return len(f.acks)
}

// fakeClient is the MCP client side of a pipe pair.
type fakeClient struct {
	t      *testing.T
	in     *io.PipeWriter
	lines  chan string
	done   chan error
	server *Server
}

func startBridge(t *testing.T, backend Backend, opts Options) *fakeClient {
	t.Helper()
	if opts.Hold == 0 {
		opts.Hold = 3 * time.Second
	}
	if opts.PollInterval == 0 {
		opts.PollInterval = 20 * time.Millisecond
	}
	opts.Version = "test"
	inR, inW := io.Pipe()
	outR, outW := io.Pipe()
	srv := NewServer(backend, outW, opts)
	c := &fakeClient{t: t, in: inW, lines: make(chan string, 64), done: make(chan error, 1), server: srv}
	go func() {
		c.done <- srv.Serve(context.Background(), inR)
		_ = outW.Close()
	}()
	go func() {
		sc := bufio.NewScanner(outR)
		sc.Buffer(make([]byte, 1<<20), 1<<22)
		for sc.Scan() {
			c.lines <- sc.Text()
		}
		close(c.lines)
	}()
	t.Cleanup(func() { _ = inW.Close() })
	return c
}

func (c *fakeClient) send(line string) {
	c.t.Helper()
	if _, err := io.WriteString(c.in, line+"\n"); err != nil {
		c.t.Fatalf("write: %v", err)
	}
}

func (c *fakeClient) next() string {
	c.t.Helper()
	select {
	case line, ok := <-c.lines:
		if !ok {
			c.t.Fatal("bridge closed its output")
		}
		return line
	case <-time.After(5 * time.Second):
		c.t.Fatal("timed out waiting for a bridge message")
	}
	return ""
}

func (c *fakeClient) expectQuiet(d time.Duration) {
	c.t.Helper()
	select {
	case line := <-c.lines:
		c.t.Fatalf("unexpected bridge message: %s", line)
	case <-time.After(d):
	}
}

func (c *fakeClient) handshake(elicitation bool) {
	c.t.Helper()
	caps := `{}`
	if elicitation {
		caps = `{"elicitation":{"form":{}}}`
	}
	c.send(`{"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":"2026-07-28","capabilities":` + caps + `,"clientInfo":{"name":"fake","version":"1"}}}`)
	c.next()
	c.send(`{"jsonrpc":"2.0","method":"notifications/initialized"}`)
}

func decode(t *testing.T, line string) map[string]any {
	t.Helper()
	var m map[string]any
	if err := json.Unmarshal([]byte(line), &m); err != nil {
		t.Fatalf("not JSON: %s", line)
	}
	return m
}

func resultText(t *testing.T, line string) string {
	t.Helper()
	m := decode(t, line)
	res, ok := m["result"].(map[string]any)
	if !ok {
		t.Fatalf("no result: %s", line)
	}
	content := res["content"].([]any)
	return content[0].(map[string]any)["text"].(string)
}

func callLine(id int, args string) string {
	return fmt.Sprintf(`{"jsonrpc":"2.0","id":%d,"method":"tools/call","params":{"name":"ask_user","arguments":%s}}`, id, args)
}

func newBackend() *fakeBackend {
	return &fakeBackend{filed: Filed{ID: "11111111-2222-3333-4444-555555555555", Token: testToken, TerminalAnswerAllowed: true, Status: "pending"}}
}

func assertNoToken(t *testing.T, line string) {
	t.Helper()
	if strings.Contains(line, testToken) {
		t.Fatalf("item token leaked on the wire: %s", line)
	}
}

func TestHandshakeExactBytes(t *testing.T) {
	c := startBridge(t, newBackend(), Options{})
	c.send(`{"jsonrpc":"2.0","id":1,"method":"server/discover","params":{}}`)
	if got, want := c.next(), `{"jsonrpc":"2.0","id":1,"error":{"code":-32601,"message":"Method not found"}}`; got != want {
		t.Fatalf("server/discover:\n got %s\nwant %s", got, want)
	}
	c.send(`{"jsonrpc":"2.0","id":2,"method":"initialize","params":{"protocolVersion":"2026-07-28","capabilities":{"elicitation":{}},"clientInfo":{"name":"fake","version":"1"}}}`)
	if got, want := c.next(), `{"jsonrpc":"2.0","id":2,"result":{"protocolVersion":"2025-11-25","capabilities":{"tools":{}},"serverInfo":{"name":"preloop-ask","version":"test"}}}`; got != want {
		t.Fatalf("initialize:\n got %s\nwant %s", got, want)
	}
}

func TestToolsListNeedsNoBackendAndCarriesAlwaysLoad(t *testing.T) {
	backend := newBackend()
	c := startBridge(t, backend, Options{})
	c.handshake(true)
	c.send(`{"jsonrpc":"2.0","id":3,"method":"tools/list"}`)
	m := decode(t, c.next())
	tools := m["result"].(map[string]any)["tools"].([]any)
	if len(tools) != 1 {
		t.Fatalf("want one tool, got %d", len(tools))
	}
	tool := tools[0].(map[string]any)
	if tool["name"] != "ask_user" {
		t.Fatalf("name: %v", tool["name"])
	}
	if tool["_meta"].(map[string]any)["anthropic/alwaysLoad"] != true {
		t.Fatalf("missing alwaysLoad: %v", tool["_meta"])
	}
	if backend.fileArgs != nil {
		t.Fatal("tools/list called the backend")
	}
}

func TestTerminalAnswerFirst(t *testing.T) {
	backend := newBackend()
	c := startBridge(t, backend, Options{NoTerminalWindow: time.Millisecond})
	c.handshake(true)
	c.send(callLine(7, `{"question":"Ship it?","options":["yes","no"]}`))
	elicit := c.next()
	assertNoToken(t, elicit)
	if !strings.HasPrefix(elicit, `{"jsonrpc":"2.0","id":1,"method":"elicitation/create"`) {
		t.Fatalf("first server request must use id 1: %s", elicit)
	}
	params := decode(t, elicit)["params"].(map[string]any)
	enum := params["requestedSchema"].(map[string]any)["properties"].(map[string]any)["choice"].(map[string]any)["enum"].([]any)
	if len(enum) != 2 || enum[0] != "yes" {
		t.Fatalf("options not mapped to an enum: %v", enum)
	}
	if !backend.dialogShown {
		t.Fatal("dialog_shown not sent")
	}
	c.send(`{"jsonrpc":"2.0","id":1,"result":{"action":"accept","content":{"choice":"yes"}}}`)
	res := c.next()
	assertNoToken(t, res)
	if !strings.Contains(res, `"id":7`) || resultText(t, res) != "yes" {
		t.Fatalf("result: %s", res)
	}
	waitFor(t, func() bool { return backend.ackCount() == 1 })
}

func TestTerminalAnswerLosesTo409(t *testing.T) {
	backend := newBackend()
	won := "no"
	backend.conflict = &Conflict{Code: "already_answered", Answer: &won, AnsweredVia: "mobile", AnsweredBy: "Jane Doe"}
	c := startBridge(t, backend, Options{NoTerminalWindow: time.Millisecond, PollInterval: time.Hour})
	c.handshake(true)
	c.send(callLine(7, `{"question":"Ship it?","options":["yes","no"]}`))
	c.next()
	c.send(`{"jsonrpc":"2.0","id":1,"result":{"action":"accept","content":{"choice":"yes"}}}`)
	text := resultText(t, c.next())
	if !strings.HasPrefix(text, "no") || !strings.Contains(text, "terminal answer was not used") || !strings.Contains(text, "Jane Doe") {
		t.Fatalf("409 result: %q", text)
	}
}

func TestRemoteAnswerFirstCancelsDialogAndDropsLateResponse(t *testing.T) {
	backend := newBackend()
	c := startBridge(t, backend, Options{})
	c.handshake(true)
	c.send(callLine(7, `{"question":"Ship it?"}`))
	c.next() // elicitation id 1
	backend.answerRemotely("ship on Monday", "Jane Doe")
	if got, want := c.next(), `{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"reason":"answered in Preloop","requestId":1}}`; got != want {
		t.Fatalf("cancel:\n got %s\nwant %s", got, want)
	}
	res := c.next()
	text := resultText(t, res)
	if !strings.HasPrefix(text, "ship on Monday") || !strings.Contains(text, "Answered in Preloop") {
		t.Fatalf("result: %q", text)
	}
	// A stale dialog can still answer; it must be dropped.
	c.send(`{"jsonrpc":"2.0","id":1,"result":{"action":"accept","content":{"answer":"late"}}}`)
	c.expectQuiet(150 * time.Millisecond)
	if len(backend.terminal) != 0 {
		t.Fatal("late response reached terminal-answer")
	}
	for _, tok := range backend.getTokens {
		if tok != testToken {
			t.Fatal("poll did not send the item token")
		}
	}
}

// A decline with no comment has status "declined" and a null answer; it is
// final, so the dialog closes and the agent hears about the decline.
func TestRemoteDeclineWithoutAnswerClosesDialog(t *testing.T) {
	backend := newBackend()
	c := startBridge(t, backend, Options{})
	c.handshake(true)
	c.send(callLine(7, `{"question":"Ship it?"}`))
	c.next() // elicitation id 1
	backend.declineRemotely("Jane Doe")
	if got, want := c.next(), `{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"reason":"declined in Preloop","requestId":1}}`; got != want {
		t.Fatalf("cancel:\n got %s\nwant %s", got, want)
	}
	text := resultText(t, c.next())
	if !strings.Contains(text, "declined in Preloop by Jane Doe") {
		t.Fatalf("result: %q", text)
	}
}

func TestRemoteApproveWithoutAnswerSaysSo(t *testing.T) {
	for _, tc := range []struct{ outcome, want string }{
		{"", "approved in Preloop without an answer"},
		{"done", "marked done in Preloop without an answer"},
		{"skipped", "marked skipped in Preloop without an answer"},
	} {
		t.Run(tc.outcome, func(t *testing.T) {
			backend := newBackend()
			c := startBridge(t, backend, Options{})
			c.handshake(true)
			c.send(callLine(7, `{"question":"Ship it?"}`))
			c.next() // elicitation id 1
			backend.mu.Lock()
			backend.state = ItemState{ID: backend.filed.ID, Status: "approved", Outcome: tc.outcome, AnsweredVia: "console", AnsweredBy: "Jane Doe"}
			backend.mu.Unlock()
			c.next() // cancel
			text := resultText(t, c.next())
			if !strings.HasPrefix(text, "The question was "+strings.SplitN(tc.want, " in", 2)[0]) || !strings.Contains(text, tc.want) {
				t.Fatalf("result: %q", text)
			}
		})
	}
}

func TestFastDismissMeansNoTerminalAndKeepsPolling(t *testing.T) {
	backend := newBackend()
	c := startBridge(t, backend, Options{NoTerminalWindow: time.Hour})
	c.handshake(true)
	c.send(callLine(7, `{"question":"Ship it?"}`))
	c.next()
	c.send(`{"jsonrpc":"2.0","id":1,"result":{"action":"cancel"}}`)
	c.expectQuiet(100 * time.Millisecond)
	backend.answerRemotely("go", "")
	text := resultText(t, c.next())
	if !strings.HasPrefix(text, "go") {
		t.Fatalf("result: %q", text)
	}
}

func TestLateDeclineReturnsPending(t *testing.T) {
	backend := newBackend()
	c := startBridge(t, backend, Options{NoTerminalWindow: time.Millisecond, PollInterval: time.Hour})
	c.handshake(true)
	c.send(callLine(7, `{"question":"Ship it?"}`))
	c.next()
	time.Sleep(10 * time.Millisecond)
	c.send(`{"jsonrpc":"2.0","id":1,"result":{"action":"decline"}}`)
	text := resultText(t, c.next())
	if !strings.Contains(text, "Pending, item "+backend.filed.ID) || !strings.Contains(text, "carry on") && !strings.Contains(text, "Carry on") {
		t.Fatalf("result: %q", text)
	}
	if backend.ackCount() != 0 {
		t.Fatal("pending result must not ack")
	}
}

func TestHoldCancelsDialogAndReturnsPending(t *testing.T) {
	backend := newBackend()
	c := startBridge(t, backend, Options{Hold: 80 * time.Millisecond, PollInterval: time.Hour})
	c.handshake(true)
	c.send(callLine(7, `{"question":"Ship it?"}`))
	c.next()
	cancel := decode(t, c.next())
	if cancel["method"] != "notifications/cancelled" {
		t.Fatalf("want cancel, got %v", cancel)
	}
	if !strings.Contains(resultText(t, c.next()), "Pending, item") {
		t.Fatal("hold did not return pending")
	}
}

func TestNoDialogCases(t *testing.T) {
	cases := map[string]struct {
		args    string
		allowed bool
	}{
		"items":            {`{"question":"Which?","items":[{"id":"a"}]}`, true},
		"nested schema":    {`{"question":"Which?","input_schema":{"type":"object","properties":{"rows":{"type":"array"}}}}`, true},
		"terminal refused": {`{"question":"Which?"}`, false},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			backend := newBackend()
			backend.filed.TerminalAnswerAllowed = tc.allowed
			c := startBridge(t, backend, Options{Hold: 60 * time.Millisecond, PollInterval: time.Hour})
			c.handshake(true)
			c.send(callLine(7, tc.args))
			line := c.next()
			if strings.Contains(line, "elicitation/create") {
				t.Fatalf("dialog shown: %s", line)
			}
			if !strings.Contains(resultText(t, line), "preloop answer "+backend.filed.ID) {
				t.Fatalf("result does not say where to answer: %s", line)
			}
		})
	}
}

func TestFlatInputSchemaIsAFlatForm(t *testing.T) {
	backend := newBackend()
	c := startBridge(t, backend, Options{NoTerminalWindow: time.Millisecond})
	c.handshake(true)
	c.send(callLine(7, `{"question":"Size?","input_schema":{"type":"object","properties":{"n":{"type":"integer"}},"required":["n"]}}`))
	params := decode(t, c.next())["params"].(map[string]any)
	if _, ok := params["requestedSchema"].(map[string]any)["properties"].(map[string]any)["n"]; !ok {
		t.Fatalf("flat schema not passed through: %v", params)
	}
	c.send(`{"jsonrpc":"2.0","id":1,"result":{"action":"accept","content":{"n":3}}}`)
	if text := resultText(t, c.next()); text != `{"n":3}` {
		t.Fatalf("result: %q", text)
	}
}

func TestUnreachableStillShowsDialog(t *testing.T) {
	backend := newBackend()
	backend.fileErr = fmt.Errorf("%w: dial tcp: refused", ErrUnreachable)
	c := startBridge(t, backend, Options{NoTerminalWindow: time.Millisecond})
	c.handshake(true)
	c.send(callLine(7, `{"question":"Ship it?"}`))
	c.next()
	c.send(`{"jsonrpc":"2.0","id":1,"result":{"action":"accept","content":{"answer":"yes"}}}`)
	text := resultText(t, c.next())
	if !strings.HasPrefix(text, "yes") || !strings.Contains(text, "not recorded in Preloop") {
		t.Fatalf("result: %q", text)
	}
}

func TestUnreachableWithoutTerminalIsError(t *testing.T) {
	backend := newBackend()
	backend.fileErr = fmt.Errorf("%w: timeout", ErrUnreachable)
	c := startBridge(t, backend, Options{})
	c.handshake(false)
	c.send(callLine(7, `{"question":"Ship it?"}`))
	m := decode(t, c.next())
	if m["result"].(map[string]any)["isError"] != true {
		t.Fatalf("want isError: %v", m)
	}
}

func TestServerIDsIncreaseFromOne(t *testing.T) {
	backend := newBackend()
	c := startBridge(t, backend, Options{NoTerminalWindow: time.Millisecond, PollInterval: time.Hour})
	c.handshake(true)
	for want := 1; want <= 2; want++ {
		c.send(callLine(10+want, `{"question":"Q?"}`))
		got := decode(t, c.next())
		if got["id"].(float64) != float64(want) {
			t.Fatalf("server id %v, want %d", got["id"], want)
		}
		c.send(fmt.Sprintf(`{"jsonrpc":"2.0","id":%d,"result":{"action":"accept","content":{"answer":"x"}}}`, want))
		c.next()
	}
}

func waitFor(t *testing.T, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		if cond() {
			return
		}
		time.Sleep(5 * time.Millisecond)
	}
	t.Fatal("condition not met")
}
