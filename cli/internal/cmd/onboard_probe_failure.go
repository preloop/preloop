package cmd

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"regexp"
	"strings"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
)

// liveValidationKeptKey records in the validation result that the person kept
// the Preloop configuration although the test request failed.
const liveValidationKeptKey = "live_validation_kept_by_user"

// keepAfterFailedProbe decides what happens to the agent's configuration when
// the test request through the gateway failed. The previous configuration is
// restored unless --keep-on-failure was given or the person says to keep it.
//
// Args:
//
//	agent: the agent being onboarded.
//	opts: the options of this run.
//	failure: why the test request failed.
//	input: where an answer is read from.
//	output: where the question is printed.
//
// Returns:
//
//	bool: true to keep the Preloop configuration.
func keepAfterFailedProbe(agent AgentConfig, opts managedEnrollmentOptions, failure error, input io.Reader, output io.Writer) bool {
	if opts.KeepOnFailure {
		return true
	}
	if opts.AutoApprove || opts.SkipConfirmation || nonInteractiveAutoConfirm() || !stdinIsTerminal() || input == nil {
		return false
	}
	printManualLine(output, "%s got no answer through Preloop: %s.", resolveAgentDisplayName(agent), liveValidationCause(failure))
	keep, err := confirmAction(input, output, "Keep the Preloop configuration anyway? The default restores the previous one. [y/N]: ")
	return err == nil && keep
}

// failedProbeNextStep is the one instruction shown after a failed deferred
// probe. Once the configuration was restored only a new onboarding can work.
func failedProbeNextStep(result deferredLiveValidationResult) string {
	fix := liveValidationFix(result.Agent.Name, result.Err)
	if result.Outcome != nil && liveValidationGatewayRolledBack(result.Outcome.ValidationResult) {
		return fmt.Sprintf("To fix: %s, then run: preloop agents onboard %s", fix, shellQuoteAgentName(result.Agent.Name))
	}
	if isTerminalSubscriptionValidationError(result.Agent, result.Err) {
		return "To fix: " + subscriptionReconnectCommand(result.Agent)
	}
	return fmt.Sprintf("To fix: %s, then run: preloop agents validate %s --live", fix, shellQuoteAgentName(resolveAgentDisplayName(result.Agent)))
}

var apiErrorPrefix = regexp.MustCompile(`^API error \(status (\d{3})\):\s*`)

// liveValidationCause says in plain words why the test request failed.
//
// Args:
//
//	err: the live validation error, or nil.
//
// Returns:
//
//	string: the cause without a final period, or "" when err is nil.
func liveValidationCause(err error) string {
	if err == nil {
		return ""
	}
	said := gatewayErrorMessage(err)
	reported := ""
	if said != "" {
		reported = " (" + said + ")"
	}
	switch {
	case isPreloopBudgetDenialValidationError(err):
		return "your Preloop budget refused the request" + reported
	case isTerminalSubscriptionValidationError(AgentConfig{Name: "Claude Code"}, err):
		return "the provider rejected the imported subscription login"
	case isUpstreamRateLimitedValidationError(err):
		return "the model provider is limiting requests right now" + reported
	case isUpstreamBillingValidationError(err):
		return "the model provider refused the request because the account is out of credit or quota" + reported
	case isLiveValidationTimeout(err):
		return "no answer arrived in time"
	case strings.Contains(err.Error(), "did not appear in gateway usage"):
		return "the model answered, but Preloop did not record the request"
	}
	return said
}

// gatewayErrorMessage extracts the sentence a gateway error carries. OpenAI
// and Anthropic bodies keep it in error.message, Preloop's own in detail.
func gatewayErrorMessage(err error) string {
	line := firstErrorLine(err)
	if start := strings.Index(line, "{"); start >= 0 {
		var body struct {
			Detail interface{} `json:"detail"`
			Error  struct {
				Message string `json:"message"`
			} `json:"error"`
		}
		if json.Unmarshal([]byte(line[start:]), &body) == nil {
			if body.Error.Message != "" {
				line = body.Error.Message
			} else if detail, ok := body.Detail.(string); ok && detail != "" {
				line = detail
			}
		}
	}
	if match := apiErrorPrefix.FindStringSubmatch(line); match != nil {
		line = strings.TrimSpace(line[len(match[0]):])
		if line == "" {
			line = "the gateway answered HTTP " + match[1]
		}
	}
	return strings.TrimRight(strings.TrimSpace(line), ".")
}

// liveValidationFix names the one thing to do before trying again.
//
// Args:
//
//	agentName: the kind of agent, for example "Codex CLI".
//	err: the live validation error, or nil.
//
// Returns:
//
//	string: a short instruction that reads after "To fix:".
func liveValidationFix(agentName string, err error) string {
	agent := AgentConfig{Name: agentName}
	message := strings.ToLower(liveValidationCause(err))
	var apiErr *api.APIError
	status := 0
	if errors.As(err, &apiErr) {
		status = apiErr.StatusCode
	}
	switch {
	case strings.Contains(message, "legacy") || strings.Contains(message, "upgrade to an active model"):
		return "the provider retired this model, so choose a current model (or sign in with `claude auth login` to route your claude.ai subscription)"
	case isPreloopBudgetDenialValidationError(err):
		return "raise the budget in the Preloop console"
	case strings.Contains(message, "waiting for the renewed claude code login"):
		return "open Claude Code on the enrolled machine so that it renews its login"
	// A refresh that failed for now is a 5xx: the sign-in itself still works.
	case !isUpstreamTransientValidationError(err) &&
		(strings.Contains(message, "subscription login") || strings.Contains(message, "could not be refreshed")):
		if isCodexCLIAgent(agent) {
			return "sign in again with `codex login`"
		}
		return "sign in again with `claude auth login`"
	case isUpstreamRateLimitedValidationError(err):
		return "wait a few minutes"
	case isUpstreamBillingValidationError(err):
		return "add credit or quota at the model provider"
	case isLiveValidationTimeout(err), isUpstreamTransientValidationError(err):
		return "wait a few minutes; if it happens again, check the model provider's status page"
	case status == http.StatusNotFound || strings.Contains(message, "not found"):
		return "choose a model your Preloop account has (`preloop models list`)"
	case status == http.StatusUnauthorized || status == http.StatusForbidden || strings.Contains(message, "access denied"):
		return "check the provider credentials " + firstNonEmptyString(strings.TrimSpace(agentName), "the agent") + " uses"
	}
	return "fix the cause above"
}

// errNoClaudeDesktopModel means the account has no model Claude Desktop could
// use through the gateway, so there is nothing to route.
var errNoClaudeDesktopModel = errors.New("no Claude model is configured in this Preloop account")

// probeClaudeDesktopRoute sends one small request the way Claude Desktop will:
// it takes a Claude model from the gateway's own list and calls it with the
// agent's credential.
func probeClaudeDesktopRoute(baseURL, token string) error {
	client := api.NewGatewayProbeClient(strings.TrimRight(baseURL, "/"), token)
	client.SetTimeout(120 * time.Second)
	headers := map[string]string{"anthropic-version": anthropicAPIVersion}
	var models struct {
		Data []struct {
			ID string `json:"id"`
		} `json:"data"`
	}
	if err := client.GetWithHeaders("/anthropic/v1/models", headers, &models); err != nil {
		return err
	}
	for _, model := range models.Data {
		if !strings.Contains(strings.ToLower(model.ID), "claude") {
			continue
		}
		payload := buildAnthropicMessagesLiveValidationPayload(model.ID, "Reply with ACK only.")
		_, err := postGatewayProbeWithRetry(func() error {
			var response map[string]interface{}
			return client.PostWithHeaders("/anthropic/v1/messages", payload, headers, &response)
		})
		return err
	}
	return errNoClaudeDesktopModel
}

// claudeDesktopRouteWithoutModel reports a route that was not installed
// because the account has no model for it.
func claudeDesktopRouteWithoutModel(preloopURL string) claudeDesktopRouteInstallResult {
	return claudeDesktopRouteInstallResult{
		Route:   classifyClaudeDesktopModelRoute(readClaudeDesktopManagedConfig(), preloopURL),
		Outcome: claudeDesktopRouteStaged,
		Notes: []string{
			"Claude Desktop model routing: not set up, because " + errNoClaudeDesktopModel.Error() +
				". Add one in the console, then run: preloop agents onboard \"Claude Desktop\"",
		},
	}
}

// modelRegistrationError says why Preloop did not accept the agent's model,
// for example because its address is this machine's localhost.
type modelRegistrationError struct {
	alias string
	err   error
}

func (e *modelRegistrationError) Error() string {
	return fmt.Sprintf("Preloop did not accept the model %s: %s", e.alias, gatewayErrorMessage(e.err))
}

func (e *modelRegistrationError) Unwrap() error { return e.err }
