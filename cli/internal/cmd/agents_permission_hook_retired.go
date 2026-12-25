package cmd

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// hookReleasedReasonCode marks a released check whose agent was paused,
// decommissioned or removed in Preloop. The same text would otherwise repeat on
// every tool call.
const hookReleasedReasonCode = "agent_lifecycle_released"

// hookNoticeTTL is how long a session's "already said it" marker is kept.
const hookNoticeTTL = 30 * 24 * time.Hour

// retiredCredentialCauses maps the server's exact 401 details onto what they
// mean for the person at the terminal. Anything else keeps the generic text:
// a proxy can answer 401 too, and its body is never shown.
var retiredCredentialCauses = map[string]string{
	"API key is inactive":                 "this agent's Preloop key is no longer active",
	"API key has expired":                 "this agent's Preloop key has expired",
	"Invalid API key":                     "this agent's key was removed from Preloop",
	"Managed agent credential is invalid": "this agent was removed from Preloop",
	"Managed agent is not active":         "this agent is paused or removed in Preloop",
}

// permissionCredentialRetiredError is a check Preloop refused because the
// hook's own key or agent is no longer usable.
type permissionCredentialRetiredError struct{ cause string }

func (e *permissionCredentialRetiredError) Error() string { return e.cause }

// retiredCredentialError reads a 401 answer, or returns nil when the server
// did not name a cause this CLI knows.
func retiredCredentialError(resp *http.Response) error {
	if resp.StatusCode != http.StatusUnauthorized {
		return nil
	}
	var body struct {
		Detail string `json:"detail"`
	}
	if json.NewDecoder(io.LimitReader(resp.Body, 1<<16)).Decode(&body) != nil {
		return nil
	}
	if cause, known := retiredCredentialCauses[strings.TrimSpace(body.Detail)]; known {
		return &permissionCredentialRetiredError{cause: cause}
	}
	return nil
}

// retiredCredentialDecision refuses the call. The first refusal of a session
// says how to remove the hook or reconnect; the rest name only the cause.
func retiredCredentialDecision(source, sessionID string, retired *permissionCredentialRetiredError) hookDecision {
	reason := fmt.Sprintf("Preloop refused this call: %s.", retired.cause)
	if firstHookNoticeInSession(source, sessionID) {
		agent := permissionSourceDisplayName(source)
		reason += fmt.Sprintf(
			" Every gated %s call on this machine is refused until that changes. "+
				"To remove the hook and restore your configuration, run `preloop agents offboard %q` "+
				"(add --local-only if you are signed out). To connect it again, run `preloop agents onboard %q --approvals`.",
			agent, agent, agent,
		)
	}
	return hookDecision{Behavior: "deny", Reason: reason, CredentialRetired: true}
}

// releasedHookDecision hands the call back to the agent's own permissions. For
// a paused or removed agent the notice is shown once per session.
func releasedHookDecision(source, sessionID string, resp permissionCheckResponse) hookDecision {
	reason := strings.TrimSpace(resp.Reason)
	if resp.ReasonCode == hookReleasedReasonCode {
		if !firstHookNoticeInSession(source, sessionID) {
			return hookDecision{Behavior: hookBehaviorPass}
		}
		reason = strings.ReplaceAll(reason, "offboard <agent>", fmt.Sprintf("offboard %q", permissionSourceDisplayName(source)))
	}
	_, _ = fmt.Fprintln(permissionHookStderr, reason)
	return hookDecision{Behavior: hookBehaviorPass, Reason: reason, SystemMessage: reason}
}

// firstHookNoticeInSession reports whether this session has not been told yet,
// and records that it now has. Every hook call is its own process, so the
// marker is a file. Without a session id, or when it cannot be written, the
// notice is repeated: saying it twice is better than never.
func firstHookNoticeInSession(source, sessionID string) bool {
	if strings.TrimSpace(sessionID) == "" {
		return true
	}
	base, err := permissionHookAgentsDir()
	if err != nil {
		return true
	}
	dir := filepath.Join(base, "hook-notices")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return true
	}
	key := sha256.Sum256([]byte(source + "\n" + strings.TrimSpace(sessionID)))
	file, err := os.OpenFile(filepath.Join(dir, hex.EncodeToString(key[:])[:16]), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if err != nil {
		return !os.IsExist(err)
	}
	_ = file.Close()
	purgeHookNotices(dir)
	return true
}

// purgeHookNotices drops the markers of sessions that ended long ago.
func purgeHookNotices(dir string) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return
	}
	for _, entry := range entries {
		info, err := entry.Info()
		if err == nil && !entry.IsDir() && time.Since(info.ModTime()) > hookNoticeTTL {
			_ = os.Remove(filepath.Join(dir, entry.Name()))
		}
	}
}
