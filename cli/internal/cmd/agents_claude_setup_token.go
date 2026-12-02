package cmd

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"os"
	"os/exec"
	"regexp"
	"strings"
	"time"

	"golang.org/x/term"
)

const (
	claudeSetupTokenFlag        = "setup-token"
	claudeOAuthSourceSetupToken = "setup-token"
	claudeSetupTokenHelp        = "Use a dedicated Claude subscription token (one extra browser approval now, no sign-outs from shared refresh)"
	claudeSetupTokenLifetime    = 365 * 24 * time.Hour
)

var claudeSetupTokenPattern = regexp.MustCompile(`\bsk-ant-oat[0-9]+-[A-Za-z0-9_-]+`)

// Never relay the child's output. Claude Code prints the access token itself,
// and may also print sign-in URLs, exchange errors, and terminal control codes.
var acquireClaudeSetupToken = func(ctx context.Context, input io.Reader, output io.Writer) (map[string]interface{}, error) {
	terminal, ok := input.(*os.File)
	if !ok || !term.IsTerminal(int(terminal.Fd())) {
		return nil, fmt.Errorf("--setup-token needs an interactive terminal and a browser")
	}
	ctx, cancel := context.WithTimeout(ctx, 10*time.Minute)
	defer cancel()
	process := exec.CommandContext(ctx, "claude", "setup-token")
	process.Stdin = terminal
	process.WaitDelay = time.Second
	process.Env = append(os.Environ(), "NO_COLOR=1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1")
	fmt.Fprintln(output, "Approve the dedicated Claude subscription in your browser. If Claude asks for a code, paste it here and press Enter.")
	return captureClaudeSetupToken(process)
}

func captureClaudeSetupToken(process *exec.Cmd) (map[string]interface{}, error) {
	// Bound the capture and defer clearing its backing buffer. The token is
	// passed to the account credential API in memory only.
	var output bytes.Buffer
	defer func() { clear(output.Bytes()) }()
	sink := &claudeSetupTokenOutput{buffer: &output, remaining: 1 << 20}
	process.Stdout = sink
	process.Stderr = sink
	started := time.Now()
	if err := process.Run(); err != nil {
		return nil, fmt.Errorf("Claude could not create the dedicated subscription token. Check that Claude Code is installed and retry from a terminal with a browser")
	}
	return parseClaudeSetupToken(output.Bytes(), started)
}

type claudeSetupTokenOutput struct {
	buffer    *bytes.Buffer
	remaining int
}

func (out *claudeSetupTokenOutput) Write(p []byte) (int, error) {
	kept := min(len(p), out.remaining)
	out.remaining -= kept
	_, _ = out.buffer.Write(p[:kept])
	return len(p), nil
}

func parseClaudeSetupToken(output []byte, started time.Time) (map[string]interface{}, error) {
	token := ""
	for _, candidate := range claudeSetupTokenPattern.FindAll(output, -1) {
		if token != "" && token != string(candidate) {
			return nil, fmt.Errorf("Claude returned more than one subscription token")
		}
		token = string(candidate)
	}
	if token == "" || !bytes.Contains(output, []byte("Your OAuth token")) {
		return nil, fmt.Errorf("Claude did not return a dedicated subscription token")
	}
	return map[string]interface{}{
		"access":      token,
		"expires":     started.Add(claudeSetupTokenLifetime).UnixMilli(),
		"setup_token": true,
	}, nil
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
		Notes:             []string{"Dedicated Claude subscription token held by Preloop. Renew it after one year with preloop agents reconnect \"Claude Code\" --setup-token."},
	}, nil
}
