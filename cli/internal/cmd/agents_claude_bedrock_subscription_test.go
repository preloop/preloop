package cmd

import (
	"errors"
	"path/filepath"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
)

func clearClaudeRoutingEnv(t *testing.T) {
	t.Helper()
	t.Setenv("PATH", t.TempDir())
	for _, key := range []string{
		"CLAUDE_CODE_USE_BEDROCK",
		"CLAUDE_CODE_OAUTH_TOKEN",
		"ANTHROPIC_MODEL",
		"ANTHROPIC_API_KEY",
		"ANTHROPIC_AUTH_TOKEN",
		"AWS_BEARER_TOKEN_BEDROCK",
	} {
		t.Setenv(key, "")
	}
}

// A Bedrock flag left in settings by an earlier setup must not hide a
// claude.ai subscription login: the seat is offered subscription routing
// instead of an imported AWS credential.
func TestClaudeSubscriptionLoginWinsOverStaleBedrockFlag(t *testing.T) {
	home := testenv.SetTempHome(t)
	clearClaudeRoutingEnv(t)
	settings := filepath.Join(home, ".claude", "settings.json")
	mustWriteRecoveryFile(t, settings, `{
  "model": "us.anthropic.claude-3-5-sonnet-20240620-v1:0",
  "env": {
    "CLAUDE_CODE_USE_BEDROCK": "1",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "us.anthropic.claude-3-5-sonnet-20240620-v1:0",
    "AWS_BEARER_TOKEN_BEDROCK": "synthetic-bedrock-token"
  }
}`)
	writeClaudeLoginFixture(t, home, "sk-ant-oat01-synthetic-login")
	stubClaudeVersion(t, "")
	stubAnthropicModels(t, "claude-opus-4-1")

	upstream, err := parseClaudeManagedGatewayUpstream(AgentConfig{Name: "Claude Code", ConfigPath: settings})
	if err != nil || upstream == nil {
		t.Fatalf("upstream: %v %v", upstream, err)
	}
	if strings.Contains(upstream.ModelIdentifier, "us.anthropic.") || strings.Contains(upstream.ManagedModelAlias, "us.anthropic.") {
		t.Fatalf("the Bedrock model id must be dropped: %q / %q", upstream.ModelIdentifier, upstream.ManagedModelAlias)
	}
	if upstream.ModelIdentifier != "claude-opus-4-1" {
		t.Fatalf("model = %q, want the subscription default", upstream.ModelIdentifier)
	}
	if upstream.ProviderName == "amazon-bedrock" {
		t.Fatalf("a claude.ai login must not route Bedrock: %#v", upstream.ProviderName)
	}
	if !isOAuthCredentialType(upstream.CredentialType) {
		t.Fatalf("credential type = %q, want subscription OAuth", upstream.CredentialType)
	}
	custody := gatewayCredentialCustody(upstream)
	if !custody.SubscriptionTransfer || custody.Kind == "API key" {
		t.Fatalf("custody kind = %q, want subscription transfer", custody.Kind)
	}
	if !strings.Contains(strings.Join(upstream.Notes, "\n"), "CLAUDE_CODE_USE_BEDROCK") {
		t.Fatalf("notes must explain the ignored Bedrock flag: %v", upstream.Notes)
	}
}

// Without a claude.ai login the Bedrock flag still selects Bedrock.
func TestClaudeBedrockFlagWithoutLoginStillRoutesBedrock(t *testing.T) {
	home := testenv.SetTempHome(t)
	clearClaudeRoutingEnv(t)
	settings := filepath.Join(home, ".claude", "settings.json")
	mustWriteRecoveryFile(t, settings, `{"model":"us.anthropic.claude-sonnet-4-5-20250929-v1:0","env":{"CLAUDE_CODE_USE_BEDROCK":"1","AWS_BEARER_TOKEN_BEDROCK":"synthetic-bedrock-token"}}`)

	upstream, err := parseClaudeManagedGatewayUpstream(AgentConfig{Name: "Claude Code", ConfigPath: settings})
	if err != nil || upstream == nil {
		t.Fatalf("upstream: %v %v", upstream, err)
	}
	if upstream.ProviderName != "amazon-bedrock" {
		t.Fatalf("provider = %q, want amazon-bedrock", upstream.ProviderName)
	}
}

// An API key in settings is what onboarding would import, so a stored
// login beside it does not switch the seat away from Bedrock.
func TestClaudeBedrockFlagWithAPIKeyAndLoginStillRoutesBedrock(t *testing.T) {
	home := testenv.SetTempHome(t)
	clearClaudeRoutingEnv(t)
	settings := filepath.Join(home, ".claude", "settings.json")
	mustWriteRecoveryFile(t, settings, `{"model":"us.anthropic.claude-sonnet-4-5-20250929-v1:0","env":{"CLAUDE_CODE_USE_BEDROCK":"1","ANTHROPIC_API_KEY":"sk-ant-api03-synthetic","AWS_BEARER_TOKEN_BEDROCK":"synthetic-bedrock-token"}}`)
	writeClaudeLoginFixture(t, home, "sk-ant-oat01-synthetic-login")

	upstream, err := parseClaudeManagedGatewayUpstream(AgentConfig{Name: "Claude Code", ConfigPath: settings})
	if err != nil || upstream == nil {
		t.Fatalf("upstream: %v %v", upstream, err)
	}
	if upstream.ProviderName != "amazon-bedrock" {
		t.Fatalf("provider = %q, want amazon-bedrock", upstream.ProviderName)
	}
}

func TestLiveValidationRollbackErrorNamesCauseAndFix(t *testing.T) {
	err := &liveValidationRollbackError{
		AgentName:     "Claude Code",
		AgentSelector: "Claude Code",
		Err:           errors.New(`API error (status 404): {"type":"error","error":{"type":"not_found_error","message":"Upstream provider amazon-bedrock returned HTTP 404 for this request. Provider message: Access denied. This Model is marked by provider as Legacy and you have not been actively using the model in the last 30 days. Please upgrade to an active model on Amazon Bedrock."}}`),
	}
	got := err.Error()
	for _, want := range []string{
		"marked by provider as Legacy",
		"choose a current model",
		"claude auth login",
		`re-run: preloop agents onboard "Claude Code"`,
	} {
		if !strings.Contains(got, want) {
			t.Fatalf("message %q missing %q", got, want)
		}
	}
	if strings.Contains(got, "—") || strings.Contains(got, `{"type"`) {
		t.Fatalf("message must be plain text without an em dash or raw JSON: %q", got)
	}
}

// The short receipt and the summary table both report a failed agent; the
// troubleshooting link must still appear once.
func TestOnboardRunPrintsTroubleshootingFooterOnce(t *testing.T) {
	var output strings.Builder
	run := &onboardRun{output: &output}
	run.printTroubleshootingFooterOnce()
	run.printTroubleshootingFooterOnce()
	if got := strings.Count(output.String(), troubleshootingDocsURL); got != 1 {
		t.Fatalf("troubleshooting link printed %d times:\n%s", got, output.String())
	}
}
