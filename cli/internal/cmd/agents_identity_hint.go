package cmd

import (
	"bufio"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/preloop/preloop/cli/internal/api"
)

// credentialIdentityHint is deliberately separate from the credential envelope.
// Only these display labels can travel with the login.
type credentialIdentityHint struct {
	Email            string `json:"email,omitempty"`
	PlanLabel        string `json:"plan_label,omitempty"`
	OrganizationName string `json:"organization_name,omitempty"`
	Source           string `json:"source"`
}

func deviceLabel(value string) string {
	if len(value) > 128 || !utf8.ValidString(value) || strings.IndexFunc(value, func(r rune) bool { return !unicode.IsPrint(r) }) >= 0 {
		return ""
	}
	return strings.TrimSpace(value)
}

func (h credentialIdentityHint) validated() *credentialIdentityHint {
	h.Email, h.PlanLabel, h.OrganizationName = deviceLabel(h.Email), deviceLabel(h.PlanLabel), deviceLabel(h.OrganizationName)
	if h.Email == "" && h.PlanLabel == "" && h.OrganizationName == "" {
		return nil
	}
	return &h
}

func (c *claudeOAuthCredential) identityHint() *credentialIdentityHint {
	if c == nil {
		return nil
	}
	config := readClaudeOAuthAccount()
	return (credentialIdentityHint{
		Email:            firstNonEmptyString(lookupString(config, "email"), lookupString(config, "emailAddress")),
		OrganizationName: lookupString(config, "organizationName"),
		PlanLabel:        c.SubscriptionType,
		Source:           "claude_local_config",
	}).validated()
}

func readClaudeOAuthAccount() map[string]interface{} {
	home, err := os.UserHomeDir()
	if err != nil {
		return nil
	}
	data, err := os.ReadFile(filepath.Join(home, ".claude.json"))
	if err != nil {
		return nil
	}
	var document struct {
		Account map[string]interface{} `json:"oauthAccount"`
	}
	if json.Unmarshal(data, &document) != nil {
		return nil
	}
	return document.Account
}

func codexLabelClaims(token string) credentialIdentityHint {
	var labels credentialIdentityHint
	parts := strings.SplitN(token, ".", 4)
	if len(parts) != 3 || len(parts[1]) > 65536 {
		return labels
	}
	data, err := base64.RawURLEncoding.DecodeString(parts[1])
	if err != nil {
		return labels
	}
	var claims struct {
		Email   string `json:"email"`
		Profile struct {
			Email string `json:"email"`
		} `json:"https://api.openai.com/profile"`
		Auth struct {
			Plan string `json:"chatgpt_plan_type"`
		} `json:"https://api.openai.com/auth"`
	}
	if json.Unmarshal(data, &claims) == nil {
		labels.Email = deviceLabel(firstNonEmptyString(claims.Profile.Email, claims.Email))
		labels.PlanLabel = deviceLabel(claims.Auth.Plan)
	}
	return labels
}

func (c *codexOAuthCredential) identityHint() *credentialIdentityHint {
	if c == nil {
		return nil
	}
	hint := c.Claims
	hint.Source = "codex_token_claims"
	if hint.Email == "" || hint.PlanLabel == "" {
		if local := codexAccountReader(); local != nil && (hint.Email == "" || strings.EqualFold(local.Email, hint.Email)) {
			hint.Email = firstNonEmptyString(hint.Email, local.Email)
			hint.PlanLabel = firstNonEmptyString(hint.PlanLabel, local.PlanLabel)
			hint.OrganizationName = local.OrganizationName
			hint.Source = "codex_app_server"
		}
	}
	return hint.validated()
}

var codexAccountReader = readCodexAccount

// readCodexAccount uses the documented stdio protocol without refreshing the login.
func readCodexAccount() *credentialIdentityHint {
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "codex", "app-server")
	stdin, err := cmd.StdinPipe()
	if err != nil {
		return nil
	}
	defer stdin.Close()
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return nil
	}
	if err := cmd.Start(); err != nil {
		return nil
	}
	// A descendant can inherit the pipe after the direct child exits.
	stop := context.AfterFunc(ctx, func() { _ = stdout.Close() })
	defer func() { stop(); cancel(); _ = cmd.Wait() }()
	if _, err := io.WriteString(stdin, `{"id":1,"method":"initialize","params":{"clientInfo":{"name":"preloop","version":"1"},"capabilities":{}}}`+"\n"); err != nil {
		return nil
	}
	scanner := bufio.NewScanner(io.LimitReader(stdout, 256*1024))
	initialized := false
	for scanner.Scan() {
		var msg struct {
			ID     int             `json:"id"`
			Result json.RawMessage `json:"result"`
		}
		if json.Unmarshal(scanner.Bytes(), &msg) != nil {
			return nil
		}
		switch msg.ID {
		case 1:
			if initialized || len(msg.Result) == 0 {
				return nil
			}
			initialized = true
			if _, err := io.WriteString(stdin, `{"method":"initialized"}`+"\n"+`{"id":2,"method":"account/read","params":{"refreshToken":false}}`+"\n"); err != nil {
				return nil
			}
		case 2:
			var response struct {
				Account struct {
					Type          string
					Email         string
					PlanType      string
					WorkspaceName string
				}
			}
			if !initialized || json.Unmarshal(msg.Result, &response) != nil || response.Account.Type != "chatgpt" {
				return nil
			}
			return (credentialIdentityHint{Email: response.Account.Email, PlanLabel: response.Account.PlanType, OrganizationName: response.Account.WorkspaceName, Source: "codex_app_server"}).validated()
		}
	}
	return nil
}

// putModelWithHint retries once when an older server rejects the optional field.
func putModelWithHint(client *api.Client, path string, body map[string]any, hint *credentialIdentityHint, result *aiModelResponse) error {
	if body["credential_payload"] == nil || hint == nil {
		return client.Put(path, body, result)
	}
	body["credential_identity_hint"] = hint
	err := client.Put(path, body, result)
	delete(body, "credential_identity_hint")
	if oldServerRejectedHint(err) {
		return client.Put(path, body, result)
	}
	return err
}

func oldServerRejectedHint(err error) bool {
	var apiErr *api.APIError
	return errors.As(err, &apiErr) && apiErr.IdentityHintUnsupported
}
