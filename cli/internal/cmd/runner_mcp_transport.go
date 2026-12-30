package cmd

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"strings"
	"sync"
	"sync/atomic"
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
type mcpTransport func(context.Context, mcpRPC) json.RawMessage

func initializeMCP(ctx context.Context, send mcpTransport) bool {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	result := send(ctx, mcpRPC{"2.0", 1, "initialize", map[string]any{
		"protocolVersion": "2025-06-18", "capabilities": map[string]any{}, "clientInfo": map[string]string{"name": "preloop", "version": "1"},
	}})
	var handshake struct {
		Protocol     string `json:"protocolVersion"`
		Capabilities struct {
			Tools *struct{} `json:"tools"`
		}
	}
	if json.Unmarshal(result, &handshake) != nil || handshake.Capabilities.Tools == nil || (handshake.Protocol != "2025-06-18" && handshake.Protocol != "2025-11-25" && handshake.Protocol != "2025-03-26") {
		return false
	}
	return send(ctx, mcpRPC{"2.0", 0, "notifications/initialized", nil}) != nil
}

// A fresh HTTP session per operation. Never follow a server-supplied URL.
func (e localMCP) httpRPC(ctx context.Context, q mcpRPC, allowed func() bool) json.RawMessage {
	client := runnerLocalHTTPClient(0)
	defer client.CloseIdleConnections()
	var session string
	protocol := "2025-06-18"
	send := func(ctx context.Context, msg mcpRPC) json.RawMessage {
		b, err := json.Marshal(msg)
		if err != nil {
			return nil
		}
		req, err := http.NewRequestWithContext(ctx, "POST", e.URL, bytes.NewReader(b))
		if err != nil {
			return nil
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
			return nil
		}
		defer resp.Body.Close()
		if resp.StatusCode < 200 || resp.StatusCode >= 300 {
			return nil
		}
		if msg.Method == "initialize" {
			session = resp.Header.Get("Mcp-Session-Id")
		}
		if msg.ID == 0 {
			return json.RawMessage("{}")
		}
		input := io.LimitReader(resp.Body, mcpLimit+1)
		var reply mcpReply
		if strings.HasPrefix(resp.Header.Get("Content-Type"), "text/event-stream") {
			s := bufio.NewScanner(input)
			s.Buffer(nil, mcpLimit)
			for s.Scan() {
				if data, ok := strings.CutPrefix(s.Text(), "data:"); ok {
					reply = mcpReply{}
					if json.Unmarshal([]byte(data), &reply) != nil {
						return nil
					}
					if len(reply.ID) != 0 {
						break
					}
				}
			}
		} else if json.NewDecoder(input).Decode(&reply) != nil {
			return nil
		}
		if string(reply.ID) != fmt.Sprint(msg.ID) || reply.Method != "" || reply.Error != nil {
			return nil
		}
		if msg.Method == "initialize" {
			var v struct {
				Version string `json:"protocolVersion"`
			}
			if json.Unmarshal(reply.Result, &v) != nil {
				return nil
			}
			protocol = v.Version
		}
		return reply.Result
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
	if !initializeMCP(ctx, send) || !allowed() {
		return nil
	}
	return send(ctx, q)
}

type mcpProcess struct {
	cmd     *exec.Cmd
	input   io.WriteCloser
	writes  sync.Mutex
	pending sync.Map
	stopped chan struct{}
	reaped  chan struct{}
	once    sync.Once
}

func startMCP(e localMCP) (*mcpProcess, error) {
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
	if cmd.Start() != nil {
		input.Close()
		output.Close()
		return nil, errLocalMCP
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
	s.Buffer(nil, mcpLimit)
	for junk := 0; junk < 32 && s.Scan(); {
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
}

func (p *mcpProcess) send(ctx context.Context, q mcpRPC) json.RawMessage {
	response := make(chan json.RawMessage, 1)
	key := fmt.Sprint(q.ID)
	p.pending.Store(key, response)
	defer p.pending.Delete(key)
	stop := context.AfterFunc(ctx, p.stop)
	defer stop()
	if ctx.Err() != nil || p.write(q) != nil {
		return nil
	}
	if q.ID == 0 {
		return json.RawMessage("{}")
	}
	select {
	case r := <-response:
		return r
	case <-p.stopped:
		return nil
	case <-ctx.Done():
		return nil
	}
}

type mcpSlot struct {
	ctx     context.Context
	cancel  context.CancelFunc
	mu      sync.Mutex
	proc    *mcpProcess
	retry   time.Time
	backoff time.Duration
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

func (s *mcpSlot) call(ctx context.Context, e localMCP, q mcpRPC, allowed func() bool) json.RawMessage {
	s.mu.Lock()
	if ctx.Err() != nil || !allowed() || time.Now().Before(s.retry) {
		s.mu.Unlock()
		return nil
	}
	if s.proc == nil {
		p, err := startMCP(e)
		if err != nil || !initializeMCP(ctx, p.send) {
			if p != nil {
				p.stop()
				<-p.reaped
			}
			s.fail()
			s.mu.Unlock()
			return nil
		}
		s.proc = p
	}
	proc := s.proc
	s.mu.Unlock()
	if !allowed() {
		return nil
	}
	result := proc.send(ctx, q)
	s.mu.Lock()
	defer s.mu.Unlock()
	if proc == s.proc {
		if result == nil {
			proc.stop()
			<-proc.reaped
			s.fail()
		} else {
			s.backoff = 0
		}
	}
	return result
}
func (s *mcpSlot) fail() {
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
						if _, ok := entries[id]; !ok {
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
		case <-ctx.Done():
		}
	})
}

func (p *mcpProxy) forward(ctx context.Context, raw json.RawMessage) (json.RawMessage, string) {
	var req struct {
		Version                     int
		Entry, Method, Name, Cursor string
		Arguments                   map[string]json.RawMessage
		Expires                     int64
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
	if !ok || !e.valid() {
		p.mu.Unlock()
		return nil, "refused"
	}
	slot := p.servers[e.ID]
	if slot == nil {
		slot = &mcpSlot{}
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
		return ok && current.Proof == e.Proof && time.Now().Unix() <= req.Expires && slot.ctx.Err() == nil && ctx.Err() == nil
	}
	var result json.RawMessage
	if e.URL != "" {
		result = e.httpRPC(ctx, q, allowed)
	} else {
		result = slot.call(ctx, e, q, allowed)
	}
	if len(result) == 0 || len(result) > mcpLimit || slot.ctx.Err() != nil {
		return nil, "upstream"
	}
	var value map[string]any
	decoder := json.NewDecoder(bytes.NewReader(result))
	decoder.UseNumber()
	if decoder.Decode(&value) != nil || value == nil || e.hasSecret(value) {
		return nil, "upstream"
	}
	// Normalize duplicate keys and escaped strings before crossing the socket.
	clean, err := json.Marshal(value)
	if err != nil || len(clean) > mcpLimit {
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
