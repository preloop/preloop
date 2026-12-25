package cmd

import (
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strings"
	"time"
)

const (
	hostAgentResultFile     = "result.json"
	hostAgentResultMaxBytes = 1 << 20
	hostAgentSummaryBytes   = 1024
)

func selectHostAgentResult(workspace string, checkout *hostExecCheckout, prior hostAgentResultSnapshot) map[string]any {
	var first map[string]any
	for _, path := range hostAgentResultPaths(workspace, checkout) {
		doc, ok := readHostAgentResult(path, prior[path])
		if !ok {
			continue
		}
		if hostAgentResultFailed(doc) {
			return doc
		}
		if first == nil {
			first = doc
		}
	}
	return first
}

// hostAgentResultSnapshot records each candidate result.json present before
// the CLI starts (for example one committed to the repository).
type hostAgentResultSnapshot map[string]hostAgentResultStamp

type hostAgentResultStamp struct {
	modTime time.Time
	size    int64
}

// hostAgentResultPaths lists where an agent writes result.json: the
// execution directory and each checkout root.
func hostAgentResultPaths(workspace string, checkout *hostExecCheckout) []string {
	if workspace == "" {
		return nil
	}
	paths := []string{filepath.Join(workspace, hostAgentResultFile)}
	if checkout != nil {
		for _, repo := range checkout.Repositories {
			paths = append(paths, filepath.Join(workspace, filepath.FromSlash(repo.Path), hostAgentResultFile))
		}
	}
	return paths
}

// snapshotHostAgentResults is taken after the checkout and before the CLI
// starts, so only a file the agent wrote or changed counts as its report.
func snapshotHostAgentResults(workspace string, checkout *hostExecCheckout) hostAgentResultSnapshot {
	snapshot := hostAgentResultSnapshot{}
	for _, path := range hostAgentResultPaths(workspace, checkout) {
		if info, err := os.Lstat(path); err == nil {
			snapshot[path] = hostAgentResultStamp{modTime: info.ModTime(), size: info.Size()}
		}
	}
	return snapshot
}

// readHostAgentResult reads one bounded, regular (non-symlink) JSON object
// that differs from its pre-run stamp, so a result.json committed to the
// repository and left untouched is not mistaken for the agent's report.
func readHostAgentResult(path string, prior hostAgentResultStamp) (map[string]any, bool) {
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Size() > hostAgentResultMaxBytes {
		return nil, false
	}
	if !prior.modTime.IsZero() && info.ModTime().Equal(prior.modTime) && info.Size() == prior.size {
		return nil, false
	}
	file, err := os.Open(path)
	if err != nil {
		return nil, false
	}
	defer file.Close()
	raw, err := io.ReadAll(io.LimitReader(file, hostAgentResultMaxBytes+1))
	if err != nil || len(raw) > hostAgentResultMaxBytes {
		return nil, false
	}
	var doc map[string]any
	if json.Unmarshal(raw, &doc) != nil || doc == nil {
		return nil, false
	}
	return doc, true
}

// hostAgentResultFailed mirrors the control plane's result failure signal:
// a status of failure, failed or error, or a verdict of error. An audit
// verdict "fail" is a completed audit, not a failed run.
func hostAgentResultFailed(doc map[string]any) bool {
	status, _ := doc["status"].(string)
	switch strings.ToLower(strings.TrimSpace(status)) {
	case "failure", "failed", "error":
		return true
	}
	verdict, _ := doc["verdict"].(string)
	return strings.ToLower(strings.TrimSpace(verdict)) == "error"
}

func maskHostAgentValue(value any, mask func(string) string) any {
	switch item := value.(type) {
	case string:
		return mask(item)
	case []any:
		for index, child := range item {
			item[index] = maskHostAgentValue(child, mask)
		}
	case map[string]any:
		for key, child := range item {
			if mask(key) != key {
				delete(item, key)
				continue
			}
			item[key] = maskHostAgentValue(child, mask)
		}
	}
	return value
}

// attachHostAgentResult masks a document and keeps it when it fits the
// completion message.
func attachHostAgentResult(outcome *leasedJobOutcome, doc map[string]any) {
	if outcome.logBuffer != nil {
		maskHostAgentValue(doc, runnerCredentialMasker(outcome.logBuffer.secrets))
	}
	if encoded, err := json.Marshal(doc); err == nil && len(encoded) <= runnerResultLimit {
		outcome.agentResult = doc
	}
}

func applyHostAgentResultFile(outcome *leasedJobOutcome, workspace string, checkout *hostExecCheckout, prior hostAgentResultSnapshot) {
	doc := selectHostAgentResult(workspace, checkout, prior)
	if doc == nil {
		return
	}
	if outcome.status != "SUCCEEDED" {
		// A run stopped by a ceiling, a tool loop or a timeout still delivers
		// what the agent wrote. Its status and error stay the runner's.
		attachHostAgentResult(outcome, doc)
		return
	}
	if !hostAgentResultFailed(doc) {
		attachHostAgentResult(outcome, doc)
		return
	}
	outcome.status = "FAILED"
	// Same wording as the control plane's hosted message, so the failure
	// is classified agent_reported_failure on both paths.
	outcome.errMsg = "Agent reported an explicit failure in result.json."
	for _, key := range []string{"summary", "reason", "error", "message"} {
		if text, _ := doc[key].(string); strings.TrimSpace(text) != "" {
			if outcome.logBuffer != nil {
				text = maskRunnerCredentials(text, outcome.logBuffer.secrets)
			}
			outcome.errMsg += " " + truncateUTF8(strings.TrimSpace(text), hostAgentSummaryBytes)
			break
		}
	}
	if outcome.result != nil {
		outcome.result["status"] = "failure"
	}
}
