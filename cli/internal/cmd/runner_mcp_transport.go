package cmd

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

type mcpRPC struct {
	JSONRPC string `json:"jsonrpc"`
	ID      int64  `json:"id,omitempty"`
	Method  string `json:"method,omitempty"`
	Params  any    `json:"params,omitempty"`
}
type mcpReply struct {
	ID     json.RawMessage `json:"id"`
	Method string          `json:"method"`
	Result json.RawMessage `json:"result"`
	Error  json.RawMessage `json:"error"`
}

// Errors on this lane are fixed codes. Never serialize an upstream error.
type mcpTransport func(context.Context, mcpRPC) (json.RawMessage, string)

func mcpFailure(ctx context.Context, fallback string) string {
	if errors.Is(ctx.Err(), context.DeadlineExceeded) {
		return "timeout"
	}
	return fallback
}

func initializeMCP(ctx context.Context, send mcpTransport) string {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	result, code := send(ctx, mcpRPC{"2.0", 1, "initialize", map[string]any{
		"protocolVersion": "2025-06-18", "capabilities": map[string]any{}, "clientInfo": map[string]string{"name": "preloop", "version": "1"},
	}})
	if code != "" {
		return code
	}
	var handshake struct {
		Protocol     string `json:"protocolVersion"`
		Capabilities struct {
			Tools *struct{} `json:"tools"`
		}
	}
	if json.Unmarshal(result, &handshake) != nil || handshake.Capabilities.Tools == nil || (handshake.Protocol != "2025-06-18" && handshake.Protocol != "2025-11-25" && handshake.Protocol != "2025-03-26") {
		return "protocol"
	}
	_, code = send(ctx, mcpRPC{"2.0", 0, "notifications/initialized", nil})
	return code
}

// A fresh HTTP session per operation. Never follow a server-supplied URL.
func (e localMCP) httpRPC(ctx context.Context, q mcpRPC, allowed func() bool) (json.RawMessage, string) {
	client := runnerLocalHTTPClient(0)
	defer client.CloseIdleConnections()
	var session string
	protocol := "2025-06-18"
	send := func(ctx context.Context, msg mcpRPC) (json.RawMessage, string) {
		b, err := json.Marshal(msg)
		if err != nil {
			return nil, mcpFailure(ctx, "protocol")
		}
		req, err := http.NewRequestWithContext(ctx, "POST", e.URL, bytes.NewReader(b))
		if err != nil {
			return nil, mcpFailure(ctx, "protocol")
		}
		for k, v := range e.Headers {
			req.Header.Set(k, v)
		}
		req.Header.Set("Accept", "application/json, text/event-stream")
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("MCP-Protocol-Version", protocol)
		if session != "" {
			req.Header.Set("Mcp-Session-Id", session)
		}
		resp, err := client.Do(req)
		if err != nil {
			if errors.Is(err, syscall.ECONNREFUSED) {
				return nil, "refused_connection"
			}
			if errors.Is(err, os.ErrDeadlineExceeded) || errors.Is(err, context.DeadlineExceeded) {
				return nil, "timeout"
			}
			return nil, mcpFailure(ctx, "protocol")
		}
		defer resp.Body.Close()
		switch resp.StatusCode {
		case 401, 403:
			return nil, "auth"
		case 408, 504:
			return nil, "timeout"
		case 413:
			return nil, "too_large"
		}
		if resp.StatusCode < 200 || resp.StatusCode >= 300 {
			return nil, mcpFailure(ctx, "protocol")
		}
		if msg.Method == "initialize" {
			session = resp.Header.Get("Mcp-Session-Id")
		}
		if msg.ID == 0 {
			return json.RawMessage("{}"), ""
		}
		input := &io.LimitedReader{R: resp.Body, N: mcpLimit + 1}
		var reply mcpReply
		if strings.HasPrefix(resp.Header.Get("Content-Type"), "text/event-stream") {
			s := bufio.NewScanner(input)
			s.Buffer(nil, mcpLimit+2)
			for s.Scan() {
				if input.N == 0 {
					return nil, "too_large"
				}
				if data, ok := strings.CutPrefix(s.Text(), "data:"); ok {
					reply = mcpReply{}
					if json.Unmarshal([]byte(data), &reply) != nil {
						return nil, mcpFailure(ctx, "protocol")
					}
					if len(reply.ID) != 0 {
						break
					}
				}
			}
		} else {
			data, err := io.ReadAll(input)
			if input.N == 0 {
				return nil, "too_large"
			}
			if err != nil || json.Unmarshal(data, &reply) != nil {
				return nil, mcpFailure(ctx, "protocol")
			}
		}
		if input.N == 0 {
			return nil, "too_large"
		}
		if string(reply.ID) != fmt.Sprint(msg.ID) || reply.Method != "" || reply.Error != nil {
			return nil, mcpFailure(ctx, "protocol")
		}
		if msg.Method == "initialize" {
			var v struct {
				Version string `json:"protocolVersion"`
			}
			if json.Unmarshal(reply.Result, &v) != nil {
				return nil, mcpFailure(ctx, "protocol")
			}
			protocol = v.Version
		}
		return reply.Result, ""
	}
	defer func() {
		if session == "" {
			return
		}
		cleanup, cancel := context.WithTimeout(ctx, time.Second)
		defer cancel()
		req, err := http.NewRequestWithContext(cleanup, http.MethodDelete, e.URL, nil)
		if err != nil {
			return
		}
		for k, v := range e.Headers {
			req.Header.Set(k, v)
		}
		req.Header.Set("Mcp-Session-Id", session)
		req.Header.Set("MCP-Protocol-Version", protocol)
		if response, err := client.Do(req); err == nil {
			response.Body.Close()
		}
	}()
	if code := initializeMCP(ctx, send); code != "" {
		return nil, code
	}
	if !allowed() {
		return nil, mcpFailure(ctx, "refused")
	}
	return send(ctx, q)
}

type mcpProcess struct {
	cmd       *exec.Cmd
	input     io.WriteCloser
	writes    sync.Mutex
	pending   sync.Map
	stopped   chan struct{}
	reaped    chan struct{}
	once      sync.Once
	oversized atomic.Bool
}

func startMCP(e localMCP) (*mcpProcess, error) {
	if !filepath.IsAbs(e.Command) {
		return nil, exec.ErrNotFound
	}
	cmd := exec.Command(e.Command, e.Args...) // #nosec G204 -- owner-selected local file only
	cmd.SysProcAttr = hostExecSysProcAttr()
	cmd.Env = []string{"PRELOOP_DISABLE_TELEMETRY=true"}
	for _, k := range []string{"PATH", "HOME", "TMPDIR", "LANG", "USER", "SystemRoot"} {
		if v, ok := os.LookupEnv(k); ok {
			cmd.Env = append(cmd.Env, k+"="+v)
		}
	}
	for k, v := range e.Env {
		cmd.Env = append(cmd.Env, k+"="+v)
	}
	input, err := cmd.StdinPipe()
	if err != nil {
		return nil, errLocalMCP
	}
	output, err := cmd.StdoutPipe()
	if err != nil {
		input.Close()
		return nil, errLocalMCP
	}
	if err := cmd.Start(); err != nil {
		input.Close()
		output.Close()
		return nil, err
	}
	p := &mcpProcess{cmd: cmd, input: input, stopped: make(chan struct{}), reaped: make(chan struct{})}
	go p.read(output)
	return p, nil
}

func (p *mcpProcess) stop() {
	p.once.Do(func() { close(p.stopped); killRunnerJobProcess(p.cmd); p.input.Close() })
}

func (p *mcpProcess) write(v any) error {
	p.writes.Lock()
	defer p.writes.Unlock()
	return json.NewEncoder(p.input).Encode(v)
}

func (p *mcpProcess) read(output io.Reader) {
	defer close(p.reaped)
	defer p.cmd.Wait()
	defer p.stop()
	s := bufio.NewScanner(output)
	s.Buffer(nil, mcpLimit+1)
	for junk := 0; junk < 32 && s.Scan(); {
		if len(s.Bytes()) > mcpLimit {
			p.oversized.Store(true)
			return
		}
		var r mcpReply
		if json.Unmarshal(s.Bytes(), &r) != nil || r.ID == nil {
			junk++
			continue
		}
		if r.Method != "" {
			if p.write(map[string]any{"jsonrpc": "2.0", "id": r.ID, "error": map[string]any{"code": -32601, "message": "Unsupported client method"}}) != nil {
				return
			}
			continue
		}
		if c, ok := p.pending.LoadAndDelete(string(r.ID)); ok {
			if r.Error != nil {
				r.Result = nil
			}
			c.(chan json.RawMessage) <- r.Result
			junk = 0
		} else {
			junk++
		}
	}
	if errors.Is(s.Err(), bufio.ErrTooLong) {
		p.oversized.Store(true)
	}
}

func (p *mcpProcess) send(ctx context.Context, q mcpRPC) (json.RawMessage, string) {
	response := make(chan json.RawMessage, 1)
	key := fmt.Sprint(q.ID)
	p.pending.Store(key, response)
	defer p.pending.Delete(key)
	stop := context.AfterFunc(ctx, p.stop)
	defer stop()
	if ctx.Err() != nil || p.write(q) != nil {
		return nil, mcpFailure(ctx, "exited")
	}
	if q.ID == 0 {
		return json.RawMessage("{}"), ""
	}
	select {
	case r := <-response:
		if r == nil {
			return nil, "protocol"
		}
		return r, ""
	case <-p.stopped:
		if p.oversized.Load() {
			return nil, "too_large"
		}
		return nil, mcpFailure(ctx, "exited")
	case <-ctx.Done():
		return nil, mcpFailure(ctx, "exited")
	}
}

type mcpSlot struct {
	ctx      context.Context
	cancel   context.CancelFunc
	mu       sync.Mutex
	proc     *mcpProcess
	retry    time.Time
	backoff  time.Duration
	failure  string
	revision string
}

func (s *mcpSlot) shutdown() {
	s.cancel()
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.proc != nil {
		s.proc.stop()
		<-s.proc.reaped
		s.proc = nil
	}
}

func (s *mcpSlot) call(ctx context.Context, e localMCP, q mcpRPC, allowed func() bool) (json.RawMessage, string) {
	s.mu.Lock()
	if ctx.Err() != nil || !allowed() {
		s.mu.Unlock()
		return nil, mcpFailure(ctx, "refused")
	}
	if time.Now().Before(s.retry) {
		defer s.mu.Unlock()
		return nil, s.failure
	}
	if s.proc == nil {
		p, err := startMCP(e)
		code := "exited"
		if err == nil {
			code = initializeMCP(ctx, p.send)
		} else if errors.Is(err, exec.ErrNotFound) || errors.Is(err, os.ErrNotExist) {
			code = "missing"
		}
		if code != "" {
			if p != nil {
				p.stop()
				<-p.reaped
			}
			s.fail(code)
			s.mu.Unlock()
			return nil, code
		}
		s.proc = p
	}
	proc := s.proc
	s.mu.Unlock()
	if !allowed() {
		return nil, mcpFailure(ctx, "refused")
	}
	result, code := proc.send(ctx, q)
	s.mu.Lock()
	defer s.mu.Unlock()
	if proc == s.proc {
		if result == nil {
			proc.stop()
			<-proc.reaped
			s.fail(code)
		} else {
			s.backoff = 0
		}
	}
	return result, code
}
func (s *mcpSlot) fail(code string) {
	s.failure = code
	s.proc = nil
	s.backoff = min(30*time.Second, max(time.Second, 2*s.backoff))
	s.retry = time.Now().Add(s.backoff)
}

type mcpProxy struct {
	ctx     context.Context
	cancel  context.CancelFunc
	wg      sync.WaitGroup
	frames  chan map[string]any
	slots   chan struct{}
	mu      sync.Mutex
	servers map[string]*mcpSlot
	seq     atomic.Int64
}

func newMCPProxy() *mcpProxy {
	ctx, cancel := context.WithCancel(context.Background())
	p := &mcpProxy{ctx: ctx, cancel: cancel, frames: make(chan map[string]any, 8), slots: make(chan struct{}, 4), servers: map[string]*mcpSlot{}}
	p.wg.Go(func() {
		ticker := time.NewTicker(time.Second)
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				p.mu.Lock()
				if len(p.servers) > 0 {
					entries := approvedMCP()
					for id, s := range p.servers {
						if e, ok := entries[id]; !ok || e.Revision != s.revision {
							delete(p.servers, id)
							s.shutdown()
						}
					}
				}
				p.mu.Unlock()
			}
		}
	})
	return p
}

func (p *mcpProxy) close() {
	p.cancel()
	p.wg.Wait()
	for _, s := range p.servers {
		s.shutdown()
	}
}

func (p *mcpProxy) handle(id string, raw json.RawMessage) {
	if len(id) > 128 || id == "" {
		return
	}
	reply := map[string]any{"type": "mcp_response", "request_id": id}
	select {
	case p.slots <- struct{}{}:
	default:
		reply["error"] = "busy"
		select {
		case p.frames <- reply:
		default:
		}
		return
	}
	p.wg.Go(func() {
		defer func() { <-p.slots }()
		ctx, cancel := context.WithTimeout(p.ctx, 30*time.Second)
		defer cancel()
		result, code := p.forward(ctx, raw)
		if code != "" {
			reply["error"] = code
		} else {
			reply["result"] = result
		}
		select {
		case p.frames <- reply:
		case <-p.ctx.Done():
		}
	})
}

func (p *mcpProxy) forward(ctx context.Context, raw json.RawMessage) (json.RawMessage, string) {
	var req struct {
		Version                               int
		Entry, Method, Name, Cursor, Revision string
		Arguments                             map[string]json.RawMessage
		Expires                               int64
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if len(raw) > mcpLimit || dec.Decode(&req) != nil || req.Version != 1 || time.Now().Unix() > req.Expires || req.Expires > time.Now().Unix()+10 {
		return nil, "refused"
	}
	params := map[string]any{}
	switch req.Method {
	case "tools/list":
		if req.Cursor != "" {
			params["cursor"] = req.Cursor
		}
	case "tools/call":
		if req.Name == "" || req.Arguments == nil {
			return nil, "refused"
		}
		params["name"] = req.Name
		params["arguments"] = req.Arguments
	default:
		return nil, "refused"
	}
	p.mu.Lock()
	entries := approvedMCP()
	e, ok := entries[req.Entry]
	if !ok || !e.valid() || e.Revision != req.Revision {
		p.mu.Unlock()
		return nil, "refused"
	}
	slot := p.servers[e.ID]
	if slot != nil && slot.revision != e.Revision {
		slot.shutdown()
		slot = nil
	}
	if slot == nil {
		slot = &mcpSlot{revision: e.Revision}
		slot.ctx, slot.cancel = context.WithCancel(p.ctx)
		p.servers[e.ID] = slot
	}
	p.mu.Unlock()
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	stop := context.AfterFunc(slot.ctx, cancel)
	defer stop()
	if slot.ctx.Err() != nil {
		return nil, "refused"
	}
	q := mcpRPC{"2.0", p.seq.Add(1) + 1, req.Method, params}
	// Initialization may outlive permission or the dispatch deadline.
	allowed := func() bool {
		current, ok := approvedMCP()[e.ID]
		return ok && current.Proof == e.Proof && current.Revision == e.Revision && time.Now().Unix() <= req.Expires && slot.ctx.Err() == nil && ctx.Err() == nil
	}
	return slot.invoke(ctx, e, q, allowed)
}

func (slot *mcpSlot) invoke(ctx context.Context, e localMCP, q mcpRPC, allowed func() bool) (json.RawMessage, string) {
	var result json.RawMessage
	var code string
	if e.URL != "" {
		result, code = e.httpRPC(ctx, q, allowed)
	} else {
		result, code = slot.call(ctx, e, q, allowed)
	}
	if code != "" {
		return nil, code
	}
	if slot.ctx.Err() != nil {
		return nil, "refused"
	}
	if len(result) > mcpLimit {
		return nil, "too_large"
	}
	var value map[string]any
	decoder := json.NewDecoder(bytes.NewReader(result))
	decoder.UseNumber()
	if decoder.Decode(&value) != nil || value == nil {
		return nil, "protocol"
	}
	if q.Method == "tools/list" {
		tools, ok := value["tools"].([]any)
		if !ok {
			return nil, "protocol"
		}
		for _, tool := range tools {
			item, _ := tool.(map[string]any)
			name, _ := item["name"].(string)
			schema, _ := item["inputSchema"].(map[string]any)
			if name == "" || schema == nil {
				return nil, "protocol"
			}
		}
	}
	if e.hasSecret(value) {
		return nil, "upstream"
	}
	// Normalize duplicate keys and escaped strings before crossing the socket.
	clean, err := json.Marshal(value)
	if len(clean) > mcpLimit {
		return nil, "too_large"
	}
	if err != nil {
		return nil, "upstream"
	}
	return clean, ""
}

func (e localMCP) hasSecret(v any) bool {
	switch x := v.(type) {
	case string:
		return e.containsSecret(x)
	case json.Number:
		return e.containsSecret(x.String())
	case []any:
		for _, item := range x {
			if e.hasSecret(item) {
				return true
			}
		}
	case map[string]any:
		for k, item := range x {
			if e.containsSecret(k) || e.hasSecret(item) {
				return true
			}
		}
	}
	return false
}
