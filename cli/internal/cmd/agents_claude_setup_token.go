package cmd

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/url"
	"os"
	"os/exec"
	"regexp"
	"strconv"
	"strings"
	"time"

	"golang.org/x/term"
)

const (
	claudeSetupTokenFlag        = "setup-token"
	claudeOAuthSourceSetupToken = "setup-token"
	claudeSetupTokenHelp        = "Use a dedicated Claude subscription token (one extra browser approval now, no sign-outs from shared refresh)"
	claudeSetupTokenYear        = 365 * 24 * time.Hour
	claudeSetupTokenWarning     = 14 * 24 * time.Hour
	claudeSetupTokenAgeWarning  = 90 * 24 * time.Hour
)

var (
	claudeSetupTokenPattern         = regexp.MustCompile(`\bsk-ant-oat[0-9]+-[A-Za-z0-9_-]+`)
	claudeSetupTokenLifetimePattern = regexp.MustCompile(`Your OAuth token \(valid for ([0-9]+) (second|minute|hour|day|year)s?\)`)
	claudeSetupTokenURLPattern      = regexp.MustCompile(`https://[^[:space:][:cntrl:]<>"']+`)
	claudeSetupTokenOAuthParam      = regexp.MustCompile(`^[A-Za-z0-9_-]+$`)
)

// Keep native organization sign-in checks in the native command. Display only
// the allowlisted authorization URL from its otherwise private output.
var acquireClaudeSetupToken = func(ctx context.Context, input io.Reader, output io.Writer) (map[string]interface{}, error) {
	terminal, ok := input.(*os.File)
	if !ok || !term.IsTerminal(int(terminal.Fd())) {
		return nil, fmt.Errorf("--setup-token needs a terminal for the sign-in code")
	}
	ctx, cancel := context.WithTimeout(ctx, 10*time.Minute)
	defer cancel()
	process := exec.CommandContext(ctx, "claude", "setup-token")
	process.Stdin = terminal
	process.WaitDelay = time.Second
	process.Env = append(os.Environ(), "NO_COLOR=1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1", "CLAUDE_CODE_FULL_SIGN_IN_LINK=1")
	fmt.Fprintln(output, "Approve the dedicated Claude subscription in your browser. If Claude asks for a code, paste it here and press Enter.")
	return captureClaudeSetupToken(process, output)
}

func captureClaudeSetupToken(process *exec.Cmd, display io.Writer) (map[string]interface{}, error) {
	// Bound the capture and defer clearing its backing buffer. The token is
	// passed to the account credential API in memory only.
	var output bytes.Buffer
	defer func() { clear(output.Bytes()) }()
	sink := &claudeSetupTokenOutput{buffer: &output, remaining: 1 << 20, display: display}
	process.Stdout = sink
	process.Stderr = sink
	if err := process.Run(); err != nil {
		return nil, fmt.Errorf("Claude could not create the dedicated subscription token. Check that Claude Code is installed and retry from an interactive terminal")
	}
	sink.showAuthorizationURL(true)
	return parseClaudeSetupToken(output.Bytes(), time.Now())
}

type claudeSetupTokenOutput struct {
	buffer    *bytes.Buffer
	remaining int
	display   io.Writer
	scanned   int
	shown     bool
}

func (out *claudeSetupTokenOutput) Write(p []byte) (int, error) {
	kept := min(len(p), out.remaining)
	out.remaining -= kept
	_, _ = out.buffer.Write(p[:kept])
	out.showAuthorizationURL(false)
	return len(p), nil
}

func (out *claudeSetupTokenOutput) showAuthorizationURL(finished bool) {
	if out.shown || out.display == nil {
		return
	}
	pending := out.buffer.Bytes()[out.scanned:]
	end := len(pending)
	if !finished {
		end = bytes.LastIndexAny(pending, "\r\n\x1b") + 1
	}
	for _, candidate := range claudeSetupTokenURLPattern.FindAll(pending[:end], -1) {
		if safe := claudeSetupAuthorizationURL(string(candidate)); safe != "" {
			fmt.Fprintln(out.display, "Open this URL to approve the dedicated Claude subscription:")
			fmt.Fprintln(out.display, safe)
			out.shown = true
			return
		}
	}
	out.scanned += end
}

func claudeSetupAuthorizationURL(candidate string) string {
	if claudeSetupTokenPattern.MatchString(candidate) {
		return ""
	}
	parsed, err := url.Parse(candidate)
	if err != nil || parsed.Scheme != "https" || parsed.User != nil || parsed.Fragment != "" {
		return ""
	}
	switch parsed.Host + parsed.Path {
	case "claude.com/cai/oauth/authorize", "claude.com/oauth/authorize", "claude.ai/oauth/authorize",
		"platform.claude.com/oauth/authorize", "console.anthropic.com/oauth/authorize":
	default:
		return ""
	}
	query, err := url.ParseQuery(parsed.RawQuery)
	if err != nil || query.Get("response_type") != "code" || query.Get("code_challenge_method") != "S256" {
		return ""
	}
	for _, key := range []string{"client_id", "state", "code_challenge"} {
		if len(query[key]) != 1 || !claudeSetupTokenOAuthParam.MatchString(query.Get(key)) {
			return ""
		}
	}
	redirect, err := url.Parse(query.Get("redirect_uri"))
	if err != nil || redirect.User != nil || redirect.Fragment != "" || redirect.RawQuery != "" {
		return ""
	}
	switch {
	case redirect.Scheme == "https" && redirect.Host == "platform.claude.com" && redirect.Path == "/oauth/code/callback":
	case redirect.Scheme == "https" && redirect.Host == "console.anthropic.com" && redirect.Path == "/oauth/code/callback":
	default:
		return ""
	}
	for key, values := range query {
		if len(values) != 1 {
			return ""
		}
		switch key {
		case "client_id", "state", "code_challenge", "code_challenge_method", "response_type", "redirect_uri":
		case "scope":
			if query.Get(key) != "user:inference" {
				return ""
			}
		case "code":
			if query.Get(key) != "true" {
				return ""
			}
		default:
			query.Del(key)
		}
	}
	parsed.RawQuery = query.Encode()
	return parsed.String()
}

func parseClaudeSetupToken(output []byte, received time.Time) (map[string]interface{}, error) {
	token := ""
	for _, candidate := range claudeSetupTokenPattern.FindAll(output, -1) {
		if token != "" && token != string(candidate) {
			return nil, fmt.Errorf("Claude returned more than one subscription token")
		}
		token = string(candidate)
	}
	if token == "" {
		return nil, fmt.Errorf("Claude did not return a dedicated subscription token")
	}
	payload := map[string]interface{}{
		"access": token, "setup_token": true,
	}
	for _, line := range bytes.Split(output, []byte("\n")) {
		var response struct {
			AccessToken string `json:"access_token"`
			ExpiresAt   int64  `json:"expires_at"`
			ExpiresIn   int64  `json:"expires_in"`
		}
		if json.Unmarshal(bytes.TrimSpace(line), &response) == nil && response.AccessToken == token {
			if response.ExpiresAt > 0 {
				payload["expires"] = oauthPayloadEpochMillis(response.ExpiresAt)
			} else if response.ExpiresIn > 0 && response.ExpiresIn <= int64(10*claudeSetupTokenYear/time.Second) {
				payload["expires"] = received.Add(time.Duration(response.ExpiresIn) * time.Second).UnixMilli()
			}
			return payload, nil
		}
	}
	if !bytes.Contains(output, []byte("Your OAuth token")) {
		return nil, fmt.Errorf("Claude did not return a dedicated subscription token")
	}
	if bytes.Contains(output, []byte("valid for less than a day")) {
		payload["expires"] = received.Add(24 * time.Hour).UnixMilli()
	} else if match := claudeSetupTokenLifetimePattern.FindSubmatch(output); match != nil {
		units := map[string]time.Duration{
			"second": time.Second, "minute": time.Minute, "hour": time.Hour,
			"day": 24 * time.Hour, "year": claudeSetupTokenYear,
		}
		count, err := strconv.ParseInt(string(match[1]), 10, 32)
		unit := units[string(match[2])]
		if err == nil && count > 0 && count <= int64(10*claudeSetupTokenYear/unit) {
			payload["expires"] = received.Add(time.Duration(count) * unit).UnixMilli()
		}
	}
	return payload, nil
}

// Record when a dedicated token was obtained for age-based reminders when
// Claude Code supplies no expiry.
func recordClaudeCredentialSource(state *localEnrollmentState, source string, expiry int64) {
	state.ClaudeOAuthCredentialSource = source
	state.ClaudeOAuthSyncedServerExpiresMS = expiry
	state.ClaudeSetupTokenCreatedAt = nil
	if source == claudeOAuthSourceSetupToken {
		now := time.Now().UTC()
		state.ClaudeSetupTokenCreatedAt = &now
	}
}

// Read the expiry of a dedicated enrollment created before the CLI recorded
// it locally. The marker contains expiry and custody only.
func observeClaudeSetupTokenExpiry(agent AgentConfig, state *localEnrollmentState) {
	if state == nil || state.ClaudeOAuthCredentialSource != claudeOAuthSourceSetupToken ||
		state.ClaudeOAuthSyncedServerExpiresMS > 0 || state.ClaudeSetupTokenCreatedAt != nil ||
		!claudeOAuthServerCheckDue(state) {
		return
	}
	client, err := newClaudeOAuthSyncClient()
	if err != nil || client == nil || !client.IsAuthenticated() {
		return
	}
	client.SetTimeout(time.Second)
	groups, err := listSubscriptionOAuthGroups(client, agent, anthropicClaudeCodeOAuthCredentialType)
	if err != nil {
		return
	}
	markers, _, err := readCodexOAuthMarkers(client, codexOAuthGroupTargetIDs(groups))
	if err != nil || !claudeEnrollmentStateStillPresent(state) {
		return
	}
	for _, marker := range markers {
		if marker.GatewayOwned && marker.Expires > 0 &&
			(state.ClaudeOAuthSyncedServerExpiresMS == 0 || marker.Expires < state.ClaudeOAuthSyncedServerExpiresMS) {
			state.ClaudeOAuthSyncedServerExpiresMS = marker.Expires
		}
	}
	state.ClaudeOAuthServerCheckedAt = time.Now().UTC().Format(time.RFC3339Nano)
	_ = saveLocalEnrollmentState(state)
}

func claudeSetupTokenExpiryNotice(state *localEnrollmentState, now time.Time) string {
	if state == nil || state.ClaudeOAuthCredentialSource != claudeOAuthSourceSetupToken {
		return ""
	}
	action := `Run preloop agents reconnect "Claude Code" --setup-token.`
	if state.ClaudeOAuthSyncedServerExpiresMS <= 0 {
		created := state.AppliedAt
		if state.ClaudeSetupTokenCreatedAt != nil {
			created = *state.ClaudeSetupTokenCreatedAt
		}
		if created.IsZero() || now.Sub(created) < claudeSetupTokenAgeWarning {
			return ""
		}
		days := int(now.Sub(created) / (24 * time.Hour))
		return fmt.Sprintf("The dedicated Claude subscription token is %d days old (expiry unknown). %s", days, action)
	}
	expires := time.UnixMilli(state.ClaudeOAuthSyncedServerExpiresMS)
	remaining := expires.Sub(now)
	if remaining > claudeSetupTokenWarning {
		return ""
	}
	if remaining <= 0 {
		return "The dedicated Claude subscription token has expired. " + action
	}
	return fmt.Sprintf("The dedicated Claude subscription token expires on %s. %s", expires.UTC().Format("2006-01-02 at 15:04 UTC"), action)
}

func printClaudeSetupTokenExpiry(out io.Writer, state *localEnrollmentState) {
	if notice := claudeSetupTokenExpiryNotice(state, time.Now()); notice != "" {
		fmt.Fprintln(out, notice)
	} else if state != nil && state.ClaudeOAuthCredentialSource == claudeOAuthSourceSetupToken &&
		state.ClaudeOAuthSyncedServerExpiresMS <= 0 {
		fmt.Fprintln(out, "Dedicated Claude subscription token expiry unknown. Preloop will remind you after 90 days.")
	}
}

func isClaudeSetupTokenEndpoint(endpoint string) bool {
	switch normalizeAIModelEndpoint(endpoint) {
	case "", "https://api.anthropic.com", "https://api.anthropic.com/v1":
		return true
	default:
		return false
	}
}

// Build the preview without reading the native grant or running setup-token.
func plannedClaudeSetupTokenUpstream(model string) (*managedGatewayUpstream, error) {
	alias := strings.TrimPrefix(strings.TrimSpace(model), "preloop/")
	if alias == "" {
		alias = claudeSubscriptionDefaultSelector()
	}
	provider, identifier := splitOpenClawModelRef(alias)
	if provider != "" && provider != "anthropic" {
		return nil, fmt.Errorf("--setup-token requires an Anthropic subscription model")
	}
	if identifier == "" {
		identifier = alias
	}
	if fallback := claudeSelectionFallbackModelID(identifier); fallback != "" {
		identifier = fallback
	}
	return &managedGatewayUpstream{
		SourceAgent: "claude_code", SourceProviderID: "anthropic", ProviderName: "anthropic",
		ModelIdentifier: identifier, ManagedModelAlias: "anthropic/" + identifier,
		CredentialType: anthropicClaudeCodeOAuthCredentialType, CredentialSource: claudeOAuthSourceSetupToken,
		CredentialPayload: map[string]interface{}{"setup_token": true},
		Notes:             []string{"Dedicated Claude subscription token held by Preloop. Replace it before expiry with preloop agents reconnect \"Claude Code\" --setup-token."},
	}, nil
}
