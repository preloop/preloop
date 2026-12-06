package cmd

// The organization bootstrap runs from a Claude Code hook, whose output is fed
// to the model, so with --quiet it never prints. Its record is a JSON-lines
// log under ~/.preloop/logs that never leaves the device. Lines carry only
// fixed step and reason codes: no token, salt, hostname, path or response body.

import (
	"encoding/json"
	"os"
	"path/filepath"
	"sync"
	"time"

	"github.com/preloop/preloop/cli/internal/version"
)

const (
	orgBootstrapLogName     = "org-bootstrap.jsonl"
	orgBootstrapLogMaxBytes = 1 << 20
)

// orgBootstrapLogLine is one JSON line of the bootstrap log.
type orgBootstrapLogLine struct {
	TS         string `json:"ts"`
	Step       string `json:"step"`
	Result     string `json:"result"`
	Reason     string `json:"reason,omitempty"`
	DurationMS int64  `json:"duration_ms"`
	CLIVersion string `json:"cli_version"`
	// Layer is "cli" for lines the plugin hook engine writes. The plugin's
	// shell layer writes "plugin" to the same file; bootstrap lines omit it.
	Layer string `json:"layer,omitempty"`
}

var orgBootstrapLogMu sync.Mutex

// orgBootstrapLogPath is ~/.preloop/logs/org-bootstrap.jsonl.
func orgBootstrapLogPath() (string, error) {
	base, err := orgBootstrapConfigDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(base, "logs", orgBootstrapLogName), nil
}

// logOrgBootstrapStep appends one line, rotating at 1 MiB and keeping one
// previous file. Logging is best effort: a full disk never fails a step.
func logOrgBootstrapStep(step, result, reason string, started time.Time) {
	logOrgBootstrapLine(step, result, reason, "", started)
}

// logOrgBootstrapLine is logOrgBootstrapStep with a layer marker.
func logOrgBootstrapLine(step, result, reason, layer string, started time.Time) {
	path, err := orgBootstrapLogPath()
	if err != nil {
		return
	}
	line := orgBootstrapLogLine{
		TS:         time.Now().UTC().Format(time.RFC3339),
		Step:       step,
		Result:     result,
		Reason:     reason,
		CLIVersion: version.Version,
		Layer:      layer,
	}
	if !started.IsZero() {
		line.DurationMS = time.Since(started).Milliseconds()
	}
	encoded, err := json.Marshal(line)
	if err != nil {
		return
	}
	orgBootstrapLogMu.Lock()
	defer orgBootstrapLogMu.Unlock()
	if os.MkdirAll(filepath.Dir(path), 0o700) != nil {
		return
	}
	if info, err := os.Stat(path); err == nil && info.Size()+int64(len(encoded)+1) > orgBootstrapLogMaxBytes {
		_ = os.Rename(path, path+".1")
	}
	file, err := os.OpenFile(path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600) //nolint:gosec
	if err != nil {
		return
	}
	defer file.Close() //nolint:errcheck
	_ = file.Chmod(0o600)
	_, _ = file.Write(append(encoded, '\n'))
}

// tailOrgBootstrapLog returns up to n of the last log lines.
func tailOrgBootstrapLog(n int) []string {
	path, err := orgBootstrapLogPath()
	if err != nil {
		return nil
	}
	data, err := os.ReadFile(path) //nolint:gosec
	if err != nil {
		return nil
	}
	lines := splitNonEmptyLines(string(data))
	if len(lines) > n {
		lines = lines[len(lines)-n:]
	}
	return lines
}
