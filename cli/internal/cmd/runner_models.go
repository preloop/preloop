package cmd

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"math"
	"net"
	"net/http"
	"net/url"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
	"unicode"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/spf13/cobra"
)

const (
	runnerModelRequestLimit  = 1024 * 1024
	runnerModelFrameLimit    = 64 * 1024
	runnerModelResponseLimit = 16 * 1024 * 1024
)

type runnerLocalModel struct {
	ID      string `json:"id"`
	BaseURL string `json:"base_url"`
	Model   string `json:"model"`
}

type runnerModelRequest struct {
	RequestID string               `json:"request_id"`
	Operation string               `json:"operation"`
	ModelID   string               `json:"model_id"`
	BaseURL   string               `json:"base_url"`
	Body      json.RawMessage      `json:"body"`
	Timeouts  *runnerModelTimeouts `json:"timeouts,omitempty"`
	// Window is how many frames the server buffers before it needs pull
	// credit. An older server omits it, which keeps one frame in flight.
	Window int `json:"window,omitempty"`
	// Credit is how many buffered frames a `next` releases (0 means 1).
	Credit int `json:"credit,omitempty"`
}

// The server's buffer bound; a larger advertised window is clamped to it.
const runnerModelMaxWindow = 32

type runnerModelTimeouts struct {
	IdleSeconds   float64 `json:"idle_seconds"`
	SilentSeconds float64 `json:"silent_seconds"`
	TotalSeconds  float64 `json:"total_seconds"`
}

var errRunnerModelSilent = errors.New("local model silence deadline")

func runnerModelDuration(seconds float64, fallback time.Duration) time.Duration {
	if seconds <= 0 || math.IsNaN(seconds) || math.IsInf(seconds, 0) || seconds >= float64(math.MaxInt64)/float64(time.Second) {
		return fallback
	}
	return max(time.Nanosecond, time.Duration(seconds*float64(time.Second)))
}

func normalizeRunnerModelURL(value string) (string, error) {
	parsed, err := url.Parse(value)
	if err != nil {
		return "", fmt.Errorf("invalid local model URL")
	}
	port, err := strconv.Atoi(parsed.Port())
	host := parsed.Hostname()
	if err != nil || port < 1 || port > 65535 || parsed.Scheme != "http" ||
		(host != "localhost" && host != "127.0.0.1" && host != "::1") ||
		parsed.User != nil || parsed.RawQuery != "" || parsed.Fragment != "" ||
		strings.ContainsAny(value, "?# \t\r\n") ||
		(parsed.Path != "/v1" && parsed.Path != "/v1/") || parsed.RawPath != "" {
		return "", fmt.Errorf("local model URL must be http://loopback:port/v1")
	}
	return strings.TrimSuffix(value, "/"), nil
}

// No environment proxy, redirects, or DNS resolution can move a request off host.
func runnerLocalHTTPClient(timeout time.Duration) *http.Client {
	transport := &http.Transport{
		DialContext: func(ctx context.Context, network, address string) (net.Conn, error) {
			host, port, err := net.SplitHostPort(address)
			if err != nil {
				return nil, err
			}
			if host == "localhost" {
				host = "127.0.0.1"
			}
			if host != "127.0.0.1" && host != "::1" {
				return nil, fmt.Errorf("non-loopback target")
			}
			return (&net.Dialer{Timeout: 5 * time.Second}).DialContext(ctx, network, net.JoinHostPort(host, port))
		},
		// The per-read silence timer also covers response headers. Discovery
		// uses the client's short overall timeout instead.
		DisableKeepAlives: true,
	}
	return &http.Client{Transport: transport, Timeout: timeout,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
}

type runnerModelCall struct {
	cancel       context.CancelFunc
	silentCancel func()
	// One token per frame the runner may send beyond the one in flight.
	next chan struct{}
}

type runnerModelProxy struct {
	ctx               context.Context
	cancel            context.CancelFunc
	mu                sync.Mutex
	calls             map[string]*runnerModelCall
	allowed           map[string]runnerLocalModel
	frames            chan map[string]any
	idleTimeout       time.Duration
	keepaliveInterval time.Duration
}

func newRunnerModelProxy(allowed []runnerLocalModel) *runnerModelProxy {
	ctx, cancel := context.WithCancel(context.Background())
	proxy := &runnerModelProxy{ctx: ctx, cancel: cancel, idleTimeout: 60 * time.Second, keepaliveInterval: 10 * time.Second,
		calls: map[string]*runnerModelCall{}, allowed: map[string]runnerLocalModel{}, frames: make(chan map[string]any, 4)}
	for _, model := range allowed {
		proxy.allowed[model.ID] = model
	}
	return proxy
}

func (p *runnerModelProxy) emit(ctx context.Context, requestID string, status int, data string, done bool, errorCode string) {
	p.emitTimed(ctx, requestID, status, data, done, errorCode, nil)
}

// emitTimed attaches upstream hop timings (ms since the start arrived) so the
// gateway can record where a runner-routed request spent its time.
func (p *runnerModelProxy) emitTimed(ctx context.Context, requestID string, status int, data string, done bool, errorCode string, timings map[string]float64) {
	frame := map[string]any{"type": "model_response", "request_id": requestID, "status": status, "data": data, "done": done}
	if errorCode != "" {
		frame["error"] = errorCode
	}
	if len(timings) > 0 {
		frame["timings"] = timings
	}
	select {
	case p.frames <- frame:
	case <-ctx.Done():
	}
}

func (p *runnerModelProxy) handle(request runnerModelRequest) {
	p.mu.Lock()
	defer p.mu.Unlock()
	call := p.calls[request.RequestID]
	if request.Operation == "cancel" {
		if call != nil {
			call.cancel()
		}
		return
	}
	if request.Operation == "next" {
		if call != nil {
			grantRunnerModelCredit(call.next, max(1, request.Credit))
		}
		return
	}
	if request.Operation != "start" || call != nil || len(request.RequestID) > 128 || request.RequestID == "" {
		return
	}
	if len(p.calls) >= 4 {
		go p.emit(p.ctx, request.RequestID, 429, "", true, "runner_busy")
		return
	}
	total := 10 * time.Minute
	if request.Timeouts != nil {
		total = runnerModelDuration(request.Timeouts.TotalSeconds, total)
	}
	ctx, deadlineCancel := context.WithTimeout(p.ctx, total)
	ctx, cancelCause := context.WithCancelCause(ctx)
	cancel := func() { cancelCause(context.Canceled); deadlineCancel() }
	call = &runnerModelCall{cancel: cancel, silentCancel: func() { cancelCause(errRunnerModelSilent) }, next: make(chan struct{}, runnerModelMaxWindow)}
	// The first frame is free, so a window of w grants w-1 more up front.
	grantRunnerModelCredit(call.next, min(request.Window, runnerModelMaxWindow)-1)
	p.calls[request.RequestID] = call
	go func() {
		defer func() { cancel(); p.mu.Lock(); delete(p.calls, request.RequestID); p.mu.Unlock() }()
		p.forward(ctx, call, request)
	}()
}

// Credits beyond the channel's capacity are dropped, never blocking the reader.
func grantRunnerModelCredit(next chan struct{}, n int) {
	for ; n > 0; n-- {
		select {
		case next <- struct{}{}:
		default:
			return
		}
	}
}

func (p *runnerModelProxy) forward(ctx context.Context, call *runnerModelCall, request runnerModelRequest) {
	received := time.Now()
	since := func(t time.Time) float64 { return math.Round(float64(t.Sub(received).Microseconds())/100) / 10 }
	approved, ok := p.allowed[request.ModelID]
	base, err := normalizeRunnerModelURL(request.BaseURL)
	var body struct {
		Model  string `json:"model"`
		Stream bool   `json:"stream"`
	}
	if !ok || err != nil || base != approved.BaseURL || len(request.Body) > runnerModelRequestLimit ||
		json.Unmarshal(request.Body, &body) != nil || body.Model != approved.Model {
		p.emit(ctx, request.RequestID, 403, "", true, "runner_model_not_allowed")
		return
	}
	silent := p.idleTimeout
	var activity atomic.Bool
	if request.Timeouts != nil {
		silent = runnerModelDuration(request.Timeouts.SilentSeconds, silent)
		done := make(chan struct{})
		defer close(done)
		go p.keepalive(ctx, done, request.RequestID, &activity)
	}
	// Cancellation and both deadlines must also be reported when waiting
	// for pull credit, not only when an upstream Read returns an error.
	defer func() {
		kind := ""
		switch {
		case errors.Is(context.Cause(ctx), errRunnerModelSilent):
			kind = "silent"
		case errors.Is(context.Cause(ctx), context.DeadlineExceeded):
			kind = "total"
		}
		if kind != "" && request.Timeouts != nil {
			select {
			case p.frames <- map[string]any{"type": "model_response", "request_id": request.RequestID, "status": 504, "done": true, "error": "runner_proxy_timeout", "timeout": kind}:
			default:
				// A stalled socket must not retain the active slot. The server
				// independently enforces the same deadline if this cannot queue.
			}
		}
	}()
	emitError := func(status int, code string) {
		if request.Timeouts != nil && ctx.Err() != nil {
			return // The deferred timeout frame names the actual cause.
		}
		if errors.Is(context.Cause(ctx), context.Canceled) {
			return
		}
		if ctx.Err() != nil {
			// Legacy servers do not understand timeout fields. Preserve their
			// error codes without blocking cleanup behind a stalled socket.
			select {
			case p.frames <- map[string]any{"type": "model_response", "request_id": request.RequestID, "status": status, "done": true, "error": code}:
			default:
			}
			return
		}
		p.emit(ctx, request.RequestID, status, "", true, code)
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, approved.BaseURL+"/chat/completions", bytes.NewReader(request.Body))
	if err != nil {
		p.emit(ctx, request.RequestID, 502, "", true, "runner_upstream_error")
		return
	}
	req.Header.Set("Content-Type", "application/json")
	// The request context owns the total deadline; no hidden client cap.
	client := runnerLocalHTTPClient(0)
	defer client.CloseIdleConnections()
	idle := time.AfterFunc(silent, call.silentCancel)
	response, err := client.Do(req)
	idle.Stop()
	if err != nil {
		emitError(502, "runner_upstream_unavailable")
		return
	}
	defer response.Body.Close()
	activity.Store(true)
	timings := map[string]float64{"upstream_headers_ms": since(time.Now())}
	reader := &runnerModelReader{reader: response.Body, timeout: silent, cancel: call.silentCancel, activity: &activity}
	firstByte := func() {
		if !reader.firstByte.IsZero() {
			timings["upstream_first_byte_ms"] = since(reader.firstByte)
		}
	}
	if response.StatusCode < 200 || response.StatusCode >= 300 {
		p.emit(ctx, request.RequestID, response.StatusCode, "", true, "runner_upstream_error")
		return
	}
	if !body.Stream {
		data, readErr := io.ReadAll(io.LimitReader(reader, runnerModelFrameLimit+1))
		if readErr != nil || len(data) > runnerModelFrameLimit {
			emitError(502, "runner_response_limit")
			return
		}
		firstByte()
		timings["upstream_end_ms"] = since(time.Now())
		p.emitTimed(ctx, request.RequestID, response.StatusCode, string(data), true, "", timings)
		return
	}
	scanner := bufio.NewScanner(io.LimitReader(reader, runnerModelResponseLimit+1))
	scanner.Buffer(make([]byte, 4096), runnerModelFrameLimit)
	total, sent := 0, 0
	for {
		if !scanner.Scan() {
			code := ""
			if scanner.Err() != nil {
				code = "runner_upstream_read_error"
			}
			emitError(502, code)
			return
		}
		line := scanner.Text()
		total += len(line) + 1
		if total > runnerModelResponseLimit {
			p.emit(ctx, request.RequestID, 502, "", true, "runner_response_limit")
			return
		}
		if strings.TrimSpace(line) == "" {
			// SSE event separators carry nothing the gateway parses, and
			// each frame costs pull credit.
			continue
		}
		done := strings.TrimSpace(line) == "data: [DONE]"
		var frameTimings map[string]float64
		if sent == 0 || done {
			firstByte()
			if done {
				timings["upstream_end_ms"] = since(time.Now())
			}
			frameTimings = maps.Clone(timings)
		}
		p.emitTimed(ctx, request.RequestID, response.StatusCode, line, done, "", frameTimings)
		sent++
		if done {
			return
		}
		select {
		case <-call.next:
		case <-ctx.Done():
			return
		}
	}
}

// Each timer covers only a blocking upstream read. Time spent waiting for
// consumer pull credit is covered by the total deadline instead.
type runnerModelReader struct {
	firstByte time.Time
	reader    io.Reader
	timeout   time.Duration
	cancel    func()
	activity  *atomic.Bool
}

func (r *runnerModelReader) Read(data []byte) (int, error) {
	timer := time.AfterFunc(r.timeout, r.cancel)
	n, err := r.reader.Read(data)
	timer.Stop()
	if n > 0 {
		if r.firstByte.IsZero() {
			r.firstByte = time.Now()
		}
		r.activity.Store(true)
	}
	return n, err
}

func (p *runnerModelProxy) keepalive(ctx context.Context, done <-chan struct{}, requestID string, activity *atomic.Bool) {
	ticker := time.NewTicker(p.keepaliveInterval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-done:
			return
		case <-ticker.C:
			progress := activity.Swap(false)
			select {
			case p.frames <- map[string]any{"type": "model_response", "request_id": requestID, "keepalive": true, "model_activity": progress}:
			default:
				// Keepalives never block response data or grow the frame queue.
				if progress {
					activity.Store(true)
				}
			}
		}
	}
}

var runnerModelsCmd = &cobra.Command{
	Use: "models", Short: "Discover and register local models for this runner",
	RunE: func(cmd *cobra.Command, args []string) error {
		bases, _ := cmd.Flags().GetStringSlice("base-url")
		register, _ := cmd.Flags().GetBool("register")
		yes, _ := cmd.Flags().GetBool("yes")
		models, _ := cmd.Flags().GetStringSlice("model")
		alias, _ := cmd.Flags().GetString("alias")
		return discoverAndRegisterRunnerModels(cmd.InOrStdin(), cmd.OutOrStdout(), bases, register, yes,
			runnerModelSelection{Models: models, Alias: alias})
	},
}

func init() {
	runnerCmd.AddCommand(runnerModelsCmd)
	runnerModelsCmd.Flags().StringSlice("base-url", nil, "additional loopback OpenAI-compatible /v1 base URL")
	runnerModelsCmd.Flags().Bool("register", false, "offer to register discovered models")
	runnerModelsCmd.Flags().StringSlice("model", nil, "only these discovered model IDs (repeatable)")
	runnerModelsCmd.Flags().String("alias", "", "gateway model name for the one selected model (default: runner-<id>/<host:port>/v1/<model>)")
	runnerModelsCmd.Flags().Bool("yes", false, "explicitly approve registration without prompting (requires --register)")
}

func discoverRunnerModels(bases []string) ([]runnerLocalModel, error) {
	all := append([]string{"http://localhost:11434/v1", "http://localhost:1234/v1", "http://localhost:8000/v1", "http://localhost:8080/v1"}, bases...)
	if len(all) > 20 {
		return nil, fmt.Errorf("at most 16 additional model endpoints")
	}
	return discoverRunnerModelsAt(all)
}

func discoverRunnerModelsAt(all []string) ([]runnerLocalModel, error) {
	seen := map[string]bool{}
	found := []runnerLocalModel{}
	client := runnerLocalHTTPClient(2 * time.Second)
	defer client.CloseIdleConnections()
	for _, value := range all {
		base, err := normalizeRunnerModelURL(value)
		if err != nil {
			return nil, err
		}
		if seen[base] {
			continue
		}
		seen[base] = true
		response, err := client.Get(base + "/models")
		if err != nil {
			continue
		}
		data, readErr := io.ReadAll(io.LimitReader(response.Body, runnerModelRequestLimit+1))
		response.Body.Close()
		if readErr != nil || len(data) > runnerModelRequestLimit || response.StatusCode != 200 {
			continue
		}
		var inventory struct {
			Data []struct {
				ID string `json:"id"`
			} `json:"data"`
		}
		if json.Unmarshal(data, &inventory) != nil {
			continue
		}
		for i, model := range inventory.Data {
			if i >= 100 {
				break
			}
			if model.ID == "" || len(model.ID) > 255 || strings.IndexFunc(model.ID, unicode.IsControl) >= 0 {
				continue
			}
			found = append(found, runnerLocalModel{BaseURL: base, Model: model.ID})
		}
	}
	return found, nil
}

// runnerModelSelection narrows discovery to named models and optionally
// names the gateway alias of the single model selected.
type runnerModelSelection struct {
	Models []string
	Alias  string
}

func (s runnerModelSelection) apply(found []runnerLocalModel) ([]runnerLocalModel, error) {
	alias := strings.TrimSpace(s.Alias)
	if s.Alias != "" && (alias == "" || len(alias) > 255 ||
		strings.IndexFunc(alias, func(r rune) bool { return unicode.IsSpace(r) || unicode.IsControl(r) }) >= 0) {
		return nil, fmt.Errorf("--alias must be 1-255 characters without spaces")
	}
	if len(s.Models) == 0 {
		if alias != "" && len(found) != 1 {
			return nil, fmt.Errorf("--alias names one model; select it with --model")
		}
		return found, nil
	}
	wanted := map[string]bool{}
	for _, name := range s.Models {
		wanted[strings.TrimSpace(name)] = true
	}
	selected := []runnerLocalModel{}
	matched := map[string]bool{}
	for _, model := range found {
		if wanted[model.Model] {
			selected = append(selected, model)
			matched[model.Model] = true
		}
	}
	var missing []string
	for name := range wanted {
		if !matched[name] {
			missing = append(missing, name)
		}
	}
	if len(missing) > 0 {
		sort.Strings(missing)
		return nil, fmt.Errorf("no discovered model named %s", strings.Join(missing, ", "))
	}
	if alias != "" && len(selected) != 1 {
		return nil, fmt.Errorf("--alias names one model, but %d match --model", len(selected))
	}
	return selected, nil
}

func discoverAndRegisterRunnerModels(in io.Reader, out io.Writer, bases []string, register, yes bool, selection runnerModelSelection) error {
	return discoverAndRegisterRunnerModelsWithTTY(in, out, bases, register, yes, loginTerminal(), selection)
}

func discoverAndRegisterRunnerModelsWithTTY(in io.Reader, out io.Writer, bases []string, register, yes, tty bool, selection runnerModelSelection) error {
	found, err := discoverRunnerModels(bases)
	if err != nil {
		return err
	}
	if found, err = selection.apply(found); err != nil {
		return err
	}
	for _, model := range found {
		fmt.Fprintf(out, "%s  %s\n", model.Model, model.BaseURL)
	}
	if len(found) == 0 {
		fmt.Fprintln(out, "No local model servers found.")
		return nil
	}
	if !register {
		fmt.Fprintln(out, "Register with: preloop runner models --register")
		return nil
	}
	if !yes {
		approved, err := confirmRunnerLocalModels(in, out, tty)
		if err != nil || !approved {
			return err
		}
	}
	return registerDiscoveredRunnerModels(found, out, strings.TrimSpace(selection.Alias))
}

func registerDiscoveredRunnerModels(found []runnerLocalModel, out io.Writer, aliasOverride string) error {
	state, err := readRunnerState()
	if err != nil || state == nil || state.ID == "" {
		return fmt.Errorf("start or set up this runner before registering models")
	}
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return err
	}
	var failures []error
	for _, model := range found {
		already := false
		for _, existing := range state.LocalModels {
			if existing.BaseURL == model.BaseURL && existing.Model == model.Model {
				already = true
				model.ID = existing.ID
			}
		}
		if already {
			if aliasOverride == "" {
				continue
			}
			// An earlier registration keeps its row; only its alias changes.
			if err := setRunnerModelAlias(client, model.ID, aliasOverride); err != nil {
				failures = append(failures, fmt.Errorf("%s: %w", model.Model, err))
				continue
			}
			fmt.Fprintf(out, "Renamed %s to %s\n", model.Model, aliasOverride)
			continue
		}
		var response struct {
			ID string `json:"id"`
		}
		alias := "runner-" + strings.Split(state.ID, "-")[0] + "/" + strings.TrimPrefix(model.BaseURL, "http://") + "/" + model.Model
		if aliasOverride != "" {
			alias = aliasOverride
		}
		err = client.Post(api.RESTPrefix+"/runners/"+state.ID+"/models", map[string]any{
			"name": model.Model + " (runner)", "provider_name": "openai", "model_identifier": model.Model,
			"api_endpoint": model.BaseURL, "meta_data": map[string]any{"gateway": map[string]any{"enabled": true, "model_alias": alias}},
		}, &response)
		if err != nil {
			failures = append(failures, fmt.Errorf("%s: %w", model.Model, err))
			continue
		}
		if response.ID == "" {
			failures = append(failures, fmt.Errorf("%s: registration returned no model ID", model.Model))
			continue
		}
		model.ID = response.ID
		if err := updateRunnerState(func(current *runnerState) error { current.LocalModels = append(current.LocalModels, model); return nil }); err != nil {
			return err
		}
		state.LocalModels = append(state.LocalModels, model)
		fmt.Fprintf(out, "Registered %s as %s\n", model.Model, alias)
	}
	fmt.Fprintln(out, "Reconnect the runner to load saved local model registrations.")
	return errors.Join(failures...)
}

// setRunnerModelAlias changes the gateway alias of a registered model. The
// update replaces meta_data, so the stored metadata is read and merged first.
func setRunnerModelAlias(client *api.Client, modelID, alias string) error {
	if modelID == "" {
		return fmt.Errorf("registration has no model ID; register it again")
	}
	var current struct {
		MetaData map[string]any `json:"meta_data"`
	}
	path := api.RESTPrefix + "/ai-models/" + url.PathEscape(modelID)
	if err := client.Get(path, &current); err != nil {
		return err
	}
	meta := current.MetaData
	if meta == nil {
		meta = map[string]any{}
	}
	gateway, _ := meta["gateway"].(map[string]any)
	if gateway == nil {
		gateway = map[string]any{}
	}
	gateway["enabled"] = true
	gateway["model_alias"] = alias
	meta["gateway"] = gateway
	return client.Put(path, map[string]any{"meta_data": meta}, nil)
}

// The caller supplies terminal detection so setup's TTY override is preserved.
func confirmRunnerLocalModels(in io.Reader, out io.Writer, tty bool) (bool, error) {
	if !tty {
		return false, fmt.Errorf("noninteractive registration requires --register --yes")
	}
	// Consent remains explicit, including when PRELOOP_CONFIRM is set.
	fmt.Fprint(out, "Allow account gateway requests to these local models? [y/N] ")
	answer, _ := bufio.NewReader(in).ReadString('\n')
	return runnerSetupAffirmative(answer), nil
}
