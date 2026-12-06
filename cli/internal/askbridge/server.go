// Package askbridge is the local stdio MCP server ("the bridge") that serves
// one tool, ask_user. A call files a Preloop human item and, when the client
// can show it, a terminal dialog (MCP elicitation) at the same time. Either
// answer completes the other; the backend decides which came first.
//
// Framing is newline-delimited JSON-RPC 2.0 over stdin/stdout, written by
// hand so the bridge adds no dependency and its bytes are testable.
package askbridge

import (
	"bufio"
	"context"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"sync"
	"sync/atomic"
	"time"
)

const (
	// ProtocolVersion is pinned whatever the client offers. Under the later
	// protocol a server cannot withdraw a dialog, which this design needs.
	ProtocolVersion = "2025-11-25"
	// ServerName is what the dialog header shows.
	ServerName = "preloop-ask"
	// ToolName is the single tool the bridge serves.
	ToolName = "ask_user"

	codeMethodNotFound = -32601
	codeInvalidParams  = -32602
	codeParseError     = -32700
)

//go:embed ask_user_schema.json
var askUserSchemaJSON []byte

// AskUserSchema returns the embedded input schema of ask_user.
func AskUserSchema() map[string]any {
	var schema map[string]any
	if err := json.Unmarshal(askUserSchemaJSON, &schema); err != nil {
		panic("askbridge: embedded schema is not JSON: " + err.Error())
	}
	return schema
}

// Options tunes the bridge. Zero values take the defaults.
type Options struct {
	// Hold is how long a call waits for any answer before it returns pending.
	Hold time.Duration
	// PollInterval is the GET /agents/items/{id} cadence.
	PollInterval time.Duration
	// NoTerminalWindow: a dismissal faster than this after the dialog was
	// sent means the client has no terminal (headless clients dismiss at
	// once), not that a person declined.
	NoTerminalWindow time.Duration
	// Version is reported in serverInfo.
	Version string
	// Debug receives protocol events (methods and ids, never bodies or
	// tokens). Nil disables logging.
	Debug io.Writer
}

func (o *Options) defaults() {
	if o.Hold <= 0 {
		o.Hold = 5 * time.Minute
	}
	if o.PollInterval <= 0 {
		o.PollInterval = 2 * time.Second
	}
	if o.NoTerminalWindow <= 0 {
		o.NoTerminalWindow = 500 * time.Millisecond
	}
	if o.Version == "" {
		o.Version = "dev"
	}
}

// Server is one bridge session over a reader and a writer.
type Server struct {
	backend Backend
	opts    Options

	writeMu sync.Mutex
	out     io.Writer

	nextID int64 // server-initiated ids; the first one sent is 1, never 0

	mu                sync.Mutex
	pending           map[int64]chan elicitationReply
	dropped           map[int64]bool
	calls             map[string]context.CancelFunc
	clientElicitation bool
	wg                sync.WaitGroup
}

type elicitationReply struct {
	Action  string
	Content map[string]any
	Err     bool
}

// NewServer builds a bridge.
func NewServer(backend Backend, out io.Writer, opts Options) *Server {
	opts.defaults()
	return &Server{
		backend: backend,
		opts:    opts,
		out:     out,
		pending: map[int64]chan elicitationReply{},
		dropped: map[int64]bool{},
		calls:   map[string]context.CancelFunc{},
	}
}

type inbound struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id,omitempty"`
	Method  string          `json:"method,omitempty"`
	Params  json.RawMessage `json:"params,omitempty"`
	Result  json.RawMessage `json:"result,omitempty"`
	Error   json.RawMessage `json:"error,omitempty"`
}

type rpcError struct {
	Code    int    `json:"code"`
	Message string `json:"message"`
}

type response struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id"`
	Result  any             `json:"result,omitempty"`
	Error   *rpcError       `json:"error,omitempty"`
}

type request struct {
	JSONRPC string `json:"jsonrpc"`
	ID      int64  `json:"id"`
	Method  string `json:"method"`
	Params  any    `json:"params"`
}

type notification struct {
	JSONRPC string `json:"jsonrpc"`
	Method  string `json:"method"`
	Params  any    `json:"params"`
}

// Serve reads messages until in closes, then waits for running calls.
func (s *Server) Serve(ctx context.Context, in io.Reader) error {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	scanner := bufio.NewScanner(in)
	scanner.Buffer(make([]byte, 64*1024), 4*1024*1024)
	for scanner.Scan() {
		line := scanner.Bytes()
		if len(line) == 0 {
			continue
		}
		var msg inbound
		if err := json.Unmarshal(line, &msg); err != nil {
			s.write(response{JSONRPC: "2.0", ID: json.RawMessage("null"), Error: &rpcError{Code: codeParseError, Message: "parse error"}})
			continue
		}
		s.dispatch(ctx, msg)
	}
	cancel()
	s.wg.Wait()
	return scanner.Err()
}

func (s *Server) debugf(format string, args ...any) {
	if s.opts.Debug == nil {
		return
	}
	fmt.Fprintf(s.opts.Debug, "%s "+format+"\n", append([]any{time.Now().UTC().Format(time.RFC3339Nano)}, args...)...) //nolint:errcheck
}

func (s *Server) write(v any) {
	raw, err := json.Marshal(v)
	if err != nil {
		return
	}
	s.writeMu.Lock()
	defer s.writeMu.Unlock()
	_, _ = s.out.Write(append(raw, '\n'))
}

func (s *Server) dispatch(ctx context.Context, msg inbound) {
	hasID := len(msg.ID) > 0 && string(msg.ID) != "null"
	if msg.Method == "" {
		if hasID {
			s.routeResponse(msg)
		}
		return
	}
	s.debugf("recv method=%s id=%s", msg.Method, string(msg.ID))
	if !hasID {
		if msg.Method == "notifications/cancelled" {
			var p struct {
				RequestID json.RawMessage `json:"requestId"`
			}
			if json.Unmarshal(msg.Params, &p) == nil {
				s.mu.Lock()
				if cancel, ok := s.calls[string(p.RequestID)]; ok {
					cancel()
				}
				s.mu.Unlock()
			}
		}
		return
	}
	switch msg.Method {
	case "initialize":
		var p struct {
			Capabilities map[string]json.RawMessage `json:"capabilities"`
		}
		_ = json.Unmarshal(msg.Params, &p)
		_, elicit := p.Capabilities["elicitation"]
		s.mu.Lock()
		s.clientElicitation = elicit
		s.mu.Unlock()
		s.write(response{JSONRPC: "2.0", ID: msg.ID, Result: initializeResult{
			ProtocolVersion: ProtocolVersion,
			Capabilities:    serverCapabilities{Tools: struct{}{}},
			ServerInfo:      serverInfo{Name: ServerName, Version: s.opts.Version},
		}})
	case "ping":
		s.write(response{JSONRPC: "2.0", ID: msg.ID, Result: struct{}{}})
	case "tools/list":
		s.write(response{JSONRPC: "2.0", ID: msg.ID, Result: map[string]any{"tools": []any{ToolDefinition()}}})
	case "tools/call":
		var p struct {
			Name      string         `json:"name"`
			Arguments map[string]any `json:"arguments"`
		}
		if err := json.Unmarshal(msg.Params, &p); err != nil || p.Name != ToolName {
			s.write(response{JSONRPC: "2.0", ID: msg.ID, Error: &rpcError{Code: codeInvalidParams, Message: "unknown tool"}})
			return
		}
		callCtx, cancel := context.WithCancel(ctx)
		key := string(msg.ID)
		s.mu.Lock()
		s.calls[key] = cancel
		s.mu.Unlock()
		s.wg.Add(1)
		go func() {
			defer s.wg.Done()
			defer func() {
				s.mu.Lock()
				delete(s.calls, key)
				s.mu.Unlock()
				cancel()
			}()
			s.handleCall(callCtx, msg.ID, p.Arguments)
		}()
	default:
		// server/discover and anything else: method not found (spike: the
		// client falls back to initialize on -32601).
		s.write(response{JSONRPC: "2.0", ID: msg.ID, Error: &rpcError{Code: codeMethodNotFound, Message: "Method not found"}})
	}
}

type initializeResult struct {
	ProtocolVersion string             `json:"protocolVersion"`
	Capabilities    serverCapabilities `json:"capabilities"`
	ServerInfo      serverInfo         `json:"serverInfo"`
}

type serverCapabilities struct {
	Tools struct{} `json:"tools"`
}

type serverInfo struct {
	Name    string `json:"name"`
	Version string `json:"version"`
}

// ToolDefinition is the ask_user entry of tools/list.
func ToolDefinition() map[string]any {
	return map[string]any{
		"name": ToolName,
		"description": "Ask the human a question. It is shown in this terminal and in " +
			"Preloop at the same time; the first answer wins. Offer options and/or " +
			"free text. Set kind, urgency and due when the answer is not needed now, " +
			"and continuation.mode=resume to carry on with other work while it is open.",
		"inputSchema": AskUserSchema(),
		"_meta":       map[string]any{"anthropic/alwaysLoad": true},
	}
}

func (s *Server) routeResponse(msg inbound) {
	var id int64
	if err := json.Unmarshal(msg.ID, &id); err != nil {
		return
	}
	s.mu.Lock()
	ch, ok := s.pending[id]
	if ok {
		delete(s.pending, id)
	}
	dropped := s.dropped[id]
	s.mu.Unlock()
	if !ok {
		if dropped {
			s.debugf("drop late response id=%d", id)
		}
		return
	}
	reply := elicitationReply{}
	if len(msg.Error) > 0 && string(msg.Error) != "null" {
		reply.Err = true
	} else {
		var r struct {
			Action  string         `json:"action"`
			Content map[string]any `json:"content"`
		}
		_ = json.Unmarshal(msg.Result, &r)
		reply.Action, reply.Content = r.Action, r.Content
	}
	s.debugf("recv response id=%d action=%s", id, reply.Action)
	ch <- reply
}

// elicit sends elicitation/create and returns its id and reply channel.
func (s *Server) elicit(message string, schema map[string]any) (int64, chan elicitationReply) {
	id := atomic.AddInt64(&s.nextID, 1)
	ch := make(chan elicitationReply, 1)
	s.mu.Lock()
	s.pending[id] = ch
	s.mu.Unlock()
	s.debugf("send elicitation/create id=%d", id)
	s.write(request{JSONRPC: "2.0", ID: id, Method: "elicitation/create", Params: map[string]any{
		"mode":            "form",
		"message":         message,
		"requestedSchema": schema,
	}})
	return id, ch
}

// withdraw cancels an open dialog and drops any later response to it.
func (s *Server) withdraw(id int64, reason string) {
	s.mu.Lock()
	delete(s.pending, id)
	s.dropped[id] = true
	s.mu.Unlock()
	s.debugf("send notifications/cancelled requestId=%d", id)
	s.write(notification{JSONRPC: "2.0", Method: "notifications/cancelled", Params: map[string]any{
		"requestId": id,
		"reason":    reason,
	}})
}

func (s *Server) elicitationSupported() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.clientElicitation
}

func textResult(text string, isError bool) map[string]any {
	out := map[string]any{"content": []any{map[string]any{"type": "text", "text": text}}}
	if isError {
		out["isError"] = true
	}
	return out
}

var errNoDialog = errors.New("no dialog")
