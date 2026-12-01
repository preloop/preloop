package cmd

import (
	"errors"
	"fmt"
	"os"
	"time"
)

type modelLoginError struct{ error }

var errClaudeLoginExpired = errors.New("Claude Code login expired")

// preflightClaudeSubscriptionLogin rejects an unusable local import before
// enrollment mutations. It never refreshes the single-use local grant. An
// already managed route may retain a newer server login than the local copy.
func preflightClaudeSubscriptionLogin(agent AgentConfig, opts managedEnrollmentOptions, selected *aiModelResponse) error {
	if !isClaudeCodeAgent(agent) || opts.NoCredentialImport {
		return nil
	}
	if selected != nil && !oauthCredentialStatusIsError(selected) &&
		(selected.HasAPIKey || aiModelUsesAmbientProviderCredentials(selected)) {
		return nil
	}
	document, _, err := loadJSONDocumentIfExists(agent.ConfigPath)
	if err != nil {
		return err
	}
	// An explicitly selected API key is independent of a cached subscription.
	for _, key := range []string{"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"} {
		token := firstNonEmptyString(lookupString(document, "env", key), os.Getenv(key))
		if token != "" && !isClaudeCodeOAuthAccessToken(token) {
			return nil
		}
	}
	if token := resolveClaudePrimaryAPIKey(); token != "" && !isClaudeCodeOAuthAccessToken(token) {
		return nil
	}
	if claudeEnvOAuthToken(document) != "" {
		return nil
	}
	credential, _ := resolveClaudeOAuthCredential()
	if credential != nil {
		if !credential.ready(time.Now().UnixMilli()) {
			return fmt.Errorf("%w. %s", errClaudeLoginExpired, credential.repairAdvice())
		}
	} else if _, err := os.Stat(claudeCredentialFilePath()); err == nil {
		return modelLoginError{errors.New("Claude Code's credentials file has no usable login. Open Claude Code, sign in, then rerun.")}
	}
	return nil
}
