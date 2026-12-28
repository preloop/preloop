package cmd

import (
	"bytes"
	"crypto/rand"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/url"
	"sort"
	"strings"
	"sync"

	"github.com/gorilla/websocket"
)

const runnerLogQueueLimit = 4 * 1024 * 1024
const runnerLogLineLimit = 64 * 1024
const runnerLogPartialLimit = 768 * 1024 // Includes a bounded base64 result envelope.

// Docker's copier goroutines write here; only the session's existing WebSocket
// writer drains it. A bounded queue survives reconnects with the running Cmd.
// Overflow is visible and prevents successful completion with missing markers.
type runnerLogBatch struct {
	id    string
	lines []string
	sent  bool
}

type runnerLogBuffer struct {
	resultPath          string
	logAcknowledgements bool
	inflight            []*runnerLogBatch

	governance    *hostExecGovernanceGate
	secrets       []string // Runner-delivered scoped credentials, redacted before parsing/logging.
	native        bool
	nativeCapture cursorCapture
	nativeResults int
	// harness selects the native stream parser. Empty means Cursor
	// stream-json, which keeps older call sites unchanged.
	harness string
	// requestedModel is the flow's model id, recorded as an observed model
	// for harnesses whose stream does not name the model (Codex, OpenCode).
	requestedModel   string
	copilotCapture   copilotCapture
	claudeCapture    claudeCapture
	codexCapture     codexCapture
	openCodeCapture  openCodeCapture
	deepSeekCapture  deepSeekCapture
	mu               sync.Mutex
	partial          []byte
	stderrPartial    []byte
	stderrDiscarding bool
	discarding       bool
	pending          []string
	pendingBytes     int
	results          []string
	overflow         bool
}

// runnerDiagnosticWriter frames stderr independently of stdout JSON. It shares
// the log queue and redaction policy, but diagnostics cannot forge completion.
type runnerDiagnosticWriter struct{ buffer *runnerLogBuffer }

func (w runnerDiagnosticWriter) Write(data []byte) (int, error) {
	b := w.buffer
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.writeFramedLocked(data, &b.stderrPartial, &b.stderrDiscarding, true), nil
}

func (b *runnerLogBuffer) Write(data []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.writeFramedLocked(data, &b.partial, &b.discarding, false), nil
}

func (b *runnerLogBuffer) writeFramedLocked(data []byte, partial *[]byte, discarding *bool, diagnostic bool) int {
	original := len(data)
	for len(data) > 0 {
		end := bytes.IndexByte(data, '\n')
		segment := data
		if end >= 0 {
			segment = data[:end]
		}
		if !*discarding {
			if len(*partial)+len(segment) > runnerLogPartialLimit {
				*partial = nil
				*discarding = true
				b.overflow = true
			} else {
				*partial = append(*partial, segment...)
			}
		}
		if end < 0 {
			break
		}
		if !*discarding {
			line := strings.TrimSuffix(string(*partial), "\r")
			if diagnostic {
				b.appendDiagnosticLineLocked(line)
			} else {
				b.appendLineLocked(line)
			}
		}
		*partial = nil
		*discarding = false
		data = data[end+1:]
	}
	return original
}

func (b *runnerLogBuffer) appendDiagnosticLineLocked(line string) {
	if b.governance != nil && b.governance.observe(line) {
		return
	}
	line = maskRunnerCredentials(line, b.secrets)
	b.queueLineLocked(line)
}

func (b *runnerLogBuffer) appendLineLocked(line string) {
	if b.governance != nil && b.governance.observe(line) {
		return
	}
	line = maskRunnerCredentials(line, b.secrets)
	if b.native && b.harness == hostExecHarnessCopilot {
		if !applyCopilotLine(&b.copilotCapture, line) {
			return
		}
	} else if b.native && b.harness == hostExecHarnessClaude {
		applyClaudeLine(&b.claudeCapture, line)
	} else if b.native && b.harness == hostExecHarnessCodex {
		applyCodexLine(&b.codexCapture, line)
	} else if b.native && b.harness == hostExecHarnessOpenCode {
		applyOpenCodeLine(&b.openCodeCapture, line)
	} else if b.native && b.harness == hostExecHarnessDeepSeek {
		applyDeepSeekLine(&b.deepSeekCapture, line)
	} else if b.native {
		var event cursorStreamEvent
		if json.Unmarshal([]byte(line), &event) == nil {
			applyCursorEvent(&b.nativeCapture, event)
			if event.Type == "result" {
				b.nativeResults++
				if event.Subtype != "success" {
					b.nativeCapture.ResultErr = true
				}
			}
		}
	}
	if !b.native && strings.HasPrefix(line, runnerResultPrefix) {
		// Two is enough to reject duplicate envelopes; never grow without bound.
		if len(b.results) < 2 {
			b.results = append(b.results, line)
		}
		return
	}
	b.queueLineLocked(line)
}

func (b *runnerLogBuffer) queueLineLocked(line string) {
	if line == "" {
		return
	}
	if len(line) > runnerLogLineLimit {
		line = line[:runnerLogLineLimit] + " [line truncated]"
	}
	if b.pendingBytes+len(line) > runnerLogQueueLimit || len(b.pending) >= 8192 {
		b.overflow = true
		return
	}
	b.pending = append(b.pending, line)
	b.pendingBytes += len(line)
}

// note appends a runner-authored status line (for example checkout
// progress) to the execution log. It bypasses the native stream parsers, so
// a runner line can never be mistaken for CLI output such as a Copilot
// startup error or a Cursor result event.
func (b *runnerLogBuffer) note(line string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	line = strings.TrimSpace(line)
	line = maskRunnerCredentials(line, b.secrets)
	if line == "" {
		return
	}
	if len(line) > runnerLogLineLimit {
		line = line[:runnerLogLineLimit] + " [line truncated]"
	}
	if b.pendingBytes+len(line) > runnerLogQueueLimit || len(b.pending) >= 8192 {
		b.overflow = true
		return
	}
	b.pending = append(b.pending, line)
	b.pendingBytes += len(line)
}

func (b *runnerLogBuffer) finish() {
	b.mu.Lock()
	defer b.mu.Unlock()
	if len(b.stderrPartial) > 0 {
		b.appendDiagnosticLineLocked(string(b.stderrPartial))
		b.stderrPartial = nil
	}

	if len(b.partial) > 0 {
		b.appendLineLocked(string(b.partial))
		b.partial = nil
	}
}

// String is used only after Cmd.Wait to parse the completion envelope.
func (b *runnerLogBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.overflow {
		return runnerResultPrefix + "log-overflow"
	}
	return strings.Join(b.results, "\n")
}

func (b *runnerLogBuffer) setLogAcknowledgements(enabled bool) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.logAcknowledgements = enabled
}

func (b *runnerLogBuffer) usesLogAcknowledgements() bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.logAcknowledgements
}

func (b *runnerLogBuffer) resetDelivery() {
	b.mu.Lock()
	defer b.mu.Unlock()
	for _, batch := range b.inflight {
		batch.sent = false
	}
}

func (b *runnerLogBuffer) nextBatch() (*runnerLogBatch, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	for _, batch := range b.inflight {
		if !batch.sent {
			return batch, nil
		}
	}
	if len(b.pending) == 0 {
		return nil, nil
	}
	count, size := 0, 0
	for count < len(b.pending) && count < 128 {
		size += len(b.pending[count])
		count++
		if size >= runnerLogLineLimit {
			break
		}
	}
	var identity [16]byte
	if _, err := rand.Read(identity[:]); err != nil {
		return nil, fmt.Errorf("runner log identity: %w", err)
	}
	batch := &runnerLogBatch{id: hex.EncodeToString(identity[:]), lines: append([]string(nil), b.pending[:count]...)}
	b.pending = b.pending[count:]
	b.inflight = append(b.inflight, batch)
	return batch, nil
}

func (b *runnerLogBuffer) acknowledgeBatch(id string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	for i, batch := range b.inflight {
		if batch.id == id {
			for _, line := range batch.lines {
				b.pendingBytes -= len(line)
			}
			b.inflight = append(b.inflight[:i], b.inflight[i+1:]...)
			return
		}
	}
}

func (b *runnerLogBuffer) markBatchSent(id string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	for _, batch := range b.inflight {
		if batch.id == id {
			batch.sent = true
			return
		}
	}
}

func flushRunnerLogs(conn *websocket.Conn, executionID string, buffer *runnerLogBuffer, final bool) error {
	if buffer == nil || conn == nil {
		return nil
	}
	for {
		batch, err := buffer.nextBatch()
		if err != nil {
			return err
		}
		if batch == nil {
			return nil
		}
		message := map[string]any{"type": "logs", "execution_id": executionID, "lines": batch.lines}
		if buffer.usesLogAcknowledgements() {
			message["batch_id"] = batch.id
		}
		if err := writeRunnerJSON(conn, message); err != nil {
			return fmt.Errorf("runner logs: %w", err)
		}
		if buffer.usesLogAcknowledgements() {
			buffer.markBatchSent(batch.id)
		} else {
			buffer.acknowledgeBatch(batch.id)
		}
		if !final {
			return nil
		}
	}
}

// Native stream state is bounded independently of already-flushed raw logs.
func nativeRunnerResult(b *runnerLogBuffer, waitErr error) (map[string]any, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if waitErr != nil {
		return nil, waitErr
	}
	if b.overflow {
		return nil, fmt.Errorf("native log buffer exceeded its limit")
	}
	if b.harness == hostExecHarnessDevin {
		export, err := readDevinExport(b.resultPath)
		if err != nil {
			return nil, err
		}
		return export.result(), nil
	}
	if b.harness == hostExecHarnessCopilot {
		return copilotRunnerResult(b.copilotCapture)
	}
	if b.harness == hostExecHarnessClaude {
		return claudeRunnerResult(b.claudeCapture)
	}
	if b.harness == hostExecHarnessCodex {
		result, err := codexRunnerResult(b.codexCapture)
		if err != nil || result["status"] != "success" {
			nudgeCodexLogin()
		}
		return noteRequestedModel(b, result, err)
	}
	if b.harness == hostExecHarnessOpenCode {
		result, err := openCodeRunnerResult(b.openCodeCapture)
		return noteRequestedModel(b, result, err)
	}
	if b.harness == hostExecHarnessDeepSeek {
		return deepSeekRunnerResult(b.deepSeekCapture)
	}
	if b.nativeResults != 1 || !b.nativeCapture.HasResult {
		return nil, fmt.Errorf("host execution exited without a valid structured completion result")
	}
	status := "success"
	if b.nativeCapture.ResultErr {
		status = "failure"
	}
	result := map[string]any{"status": status, "harness": hostExecHarnessCursor}
	if b.nativeCapture.SessionID != "" {
		result["session_id"] = b.nativeCapture.SessionID
	}
	if b.nativeCapture.Model != "" {
		result["model"] = b.nativeCapture.Model
	}
	return result, nil
}

// maskRunnerCredentials covers the forms commonly printed by command tools.
func maskRunnerCredentials(text string, secrets []string) string {
	return runnerCredentialMasker(secrets)(text)
}

func runnerCredentialMasker(secrets []string) func(string) string {
	var forms []string
	for _, secret := range secrets {
		if secret == "" {
			continue
		}
		quoted := strings.ReplaceAll(url.QueryEscape(secret), "+", "%20")
		forms = append(forms, secret, url.QueryEscape(secret), url.PathEscape(secret), quoted, strings.ReplaceAll(quoted, "%2F", "/"),
			base64.StdEncoding.EncodeToString([]byte(secret)),
			base64.RawStdEncoding.EncodeToString([]byte(secret)),
			base64.URLEncoding.EncodeToString([]byte(secret)),
			base64.RawURLEncoding.EncodeToString([]byte(secret)))
	}
	for _, form := range append([]string(nil), forms...) {
		lower := []byte(form)
		for i := 0; i+2 < len(lower); i++ {
			if lower[i] == '%' {
				for j := i + 1; j <= i+2; j++ {
					if lower[j] >= 'A' && lower[j] <= 'F' {
						lower[j] += 'a' - 'A'
					}
				}
				i += 2
			}
		}
		forms = append(forms, string(lower))
	}
	sort.Slice(forms, func(i, j int) bool { return len(forms[i]) > len(forms[j]) })
	return func(text string) string {
		for _, form := range forms {
			text = strings.ReplaceAll(text, form, "[REDACTED]")
		}
		return text
	}
}

// noteRequestedModel records the flow's model as observed after a successful
// run, so the inventory lists the ids this harness has actually run.
func noteRequestedModel(b *runnerLogBuffer, result map[string]any, err error) (map[string]any, error) {
	if err == nil && result["status"] == "success" {
		noteHarnessRunSucceeded(b.harness, b.requestedModel)
	}
	return result, err
}
