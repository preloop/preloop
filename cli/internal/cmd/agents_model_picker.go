package cmd

import (
	"bufio"
	"fmt"
	"io"
	"strconv"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
)

// gatewayModelChoice is one option in the pre-onboard model picker.
type gatewayModelChoice struct {
	Alias    string
	Label    string
	Inferred bool
	Model    *aiModelResponse
}

// managedModelSelection is the outcome of picking the managed model: the
// alias, the account model behind it when there is one, and every choice
// that was on offer.
type managedModelSelection struct {
	Alias   string
	Model   *aiModelResponse
	Choices []gatewayModelChoice
}

// resolveManagedModelSelection picks the managed model alias used for gateway
// onboarding. Preference order:
//  1. Explicit --model / PreferredModel (non-interactive passthrough)
//  2. Interactive numbered picker when stdin is a TTY and confirmations are on
//  3. Current inference (or first account model) with a printed notice
//
// Returns "" when there is nothing to select; callers keep existing inference.
func resolveManagedModelSelection(
	client *api.Client,
	agent AgentConfig,
	inferred *managedGatewayUpstream,
	opts managedEnrollmentOptions,
) (string, *aiModelResponse, error) {
	output := opts.Output
	if output == nil {
		output = io.Discard
	}
	selection, err := planManagedModelSelection(client, agent, inferred, opts, opts.Input, output, output)
	return selection.Alias, selection.Model, err
}

// planManagedModelSelection is resolveManagedModelSelection with its streams
// separated: the picker is drawn on output, and the lines that only report
// what was chosen go to notices, which the compact review does not print.
func planManagedModelSelection(
	client *api.Client,
	agent AgentConfig,
	inferred *managedGatewayUpstream,
	opts managedEnrollmentOptions,
	input io.Reader,
	output io.Writer,
	notices io.Writer,
) (managedModelSelection, error) {
	selection, err := pickManagedModel(client, agent, inferred, opts, input, output, notices)
	if err != nil || len(opts.AllowedModels) == 0 {
		return selection, err
	}
	// Written to output: the compact refresh view does not print notices.
	return keepSelectionAllowed(selection, opts.AllowedModels, output), nil
}

// keepSelectionAllowed replaces a selected model the agent is not allowed to
// use with an allowed choice, preferring the model the agent has configured
// now, and says which model it kept.
func keepSelectionAllowed(
	selection managedModelSelection, allowed []string, notices io.Writer,
) managedModelSelection {
	if selection.Alias == "" || allowedModelsCoverSelection(allowed, selection.Alias, selection.Model) {
		return selection
	}
	var pick *gatewayModelChoice
	for i, choice := range selection.Choices {
		if !allowedModelsCoverSelection(allowed, choice.Alias, choice.Model) {
			continue
		}
		if pick == nil || (choice.Inferred && !pick.Inferred) {
			pick = &selection.Choices[i]
		}
	}
	if pick == nil {
		fmt.Fprintf(notices, //nolint:errcheck
			"No model this agent is allowed to use (%s) is configured for the gateway; kept %s.\n",
			formatAllowedModelsList(allowed), selection.Alias)
		return selection
	}
	why := "an allowed model"
	if pick.Inferred {
		why = "the model it uses now"
	}
	fmt.Fprintf(notices, //nolint:errcheck
		"%s is not in this agent's allowed models; configured %s (%s) instead.\n",
		selection.Alias, pick.Alias, why)
	selection.Alias, selection.Model = pick.Alias, pick.Model
	return selection
}

func pickManagedModel(
	client *api.Client,
	agent AgentConfig,
	inferred *managedGatewayUpstream,
	opts managedEnrollmentOptions,
	input io.Reader,
	output io.Writer,
	notices io.Writer,
) (managedModelSelection, error) {
	interactive := shouldPromptForManagedModel(opts)
	listNotes := notices
	if interactive && strings.TrimSpace(opts.PreferredModel) == "" {
		// The picker may be incomplete: say so where the picker is drawn.
		listNotes = output
	}
	choices := listGatewayModelChoices(client, agent, inferred, listNotes)
	selection := managedModelSelection{Choices: choices}
	preferred := strings.TrimSpace(opts.PreferredModel)
	if preferred != "" {
		choice := findGatewayModelChoice(choices, preferred)
		if choice != nil && choice.Model != nil {
			selection.Alias, selection.Model = choice.Alias, choice.Model
			return selection, nil
		}
		// A new canonical model can use local credentials only for the same
		// provider. Cross-provider picks need a configured account model.
		alias := strings.TrimPrefix(preferred, "preloop/")
		if provider, _, ok := strings.Cut(alias, "/"); ok && isCanonicalGatewayProvider(provider) &&
			(inferred == nil || !gatewaySelectionMatchesProvider(provider, inferred)) {
			return selection, fmt.Errorf("model %q requires a configured account model for that provider", alias)
		}
		if choice != nil {
			selection.Alias = choice.Alias
			return selection, nil
		}
		selection.Alias = alias
		return selection, nil
	}

	if len(choices) == 0 {
		return selection, nil
	}

	defaultAlias := defaultManagedModelAlias(agent, choices)
	if defaultAlias == "" && !interactive {
		return selection, errNoClaudeDefault(agent)
	}

	if !interactive {
		source := "inferred model"
		if !defaultChoiceInferred(choices, defaultAlias) {
			source = "account model"
		}
		fmt.Fprintf(
			notices,
			"Using %s %s (non-interactive; pass --model to override).\n",
			source,
			defaultAlias,
		) //nolint:errcheck
		choice := findGatewayModelChoice(choices, defaultAlias)
		if choice != nil {
			selection.Alias, selection.Model = choice.Alias, choice.Model
			return selection, nil
		}
		selection.Alias = defaultAlias
		return selection, nil
	}

	selected, err := promptForManagedModel(agent, choices, defaultAlias, input, output)
	if err != nil {
		return selection, err
	}
	if selected == "" {
		selected = defaultAlias
	}
	choice := findGatewayModelChoice(choices, selected)
	if choice != nil {
		selection.Alias, selection.Model = choice.Alias, choice.Model
		return selection, nil
	}
	selection.Alias = selected
	return selection, nil
}

// defaultManagedModelAlias is the model onboarding uses when nobody picks one:
// the model inferred from the agent, otherwise the first account model.
//
// A Claude agent signed in with a Claude subscription must keep calling
// Anthropic models. When its login could not be read (a locked keychain over
// SSH, say) there is no inferred choice, and the first account model may be
// another provider's, such as the account's built-in model. For Claude agents
// the default is therefore the first Anthropic choice, then the first Claude
// model of another provider (Bedrock, Vertex AI), and "" when there is none:
// the operator then has to name a model, it is never picked silently.
func defaultManagedModelAlias(agent AgentConfig, choices []gatewayModelChoice) string {
	for _, choice := range choices {
		if choice.Inferred {
			return choice.Alias
		}
	}
	if !isClaudeCodeAgent(agent) && !isClaudeDesktopAgent(agent) {
		return choices[0].Alias
	}
	for _, choice := range choices {
		if gatewayModelChoiceFamily(choice) == "anthropic" {
			return choice.Alias
		}
	}
	for _, choice := range choices {
		if isClaudeModelChoice(choice) {
			return choice.Alias
		}
	}
	return ""
}

// isClaudeModelChoice reports whether the choice is a Claude model, whoever
// serves it: bedrock/eu.anthropic.claude-... and vertex_ai/claude-... are.
func isClaudeModelChoice(choice gatewayModelChoice) bool {
	name := choice.Alias
	if choice.Model != nil {
		name += " " + choice.Model.ModelIdentifier
	}
	return strings.Contains(strings.ToLower(name), "claude")
}

// defaultChoiceInferred reports whether the default came from the agent's own
// configuration rather than from the account catalog.
func defaultChoiceInferred(choices []gatewayModelChoice, alias string) bool {
	choice := findGatewayModelChoice(choices, alias)
	return choice != nil && choice.Inferred
}

// gatewayModelChoiceFamily is the provider family a picker choice routes to.
func gatewayModelChoiceFamily(choice gatewayModelChoice) string {
	if choice.Model != nil {
		if source := aiModelSourceProviderID(*choice.Model); source != "" {
			return gatewayProviderFamily(source)
		}
		if choice.Model.ProviderName != "" {
			return gatewayProviderFamily(choice.Model.ProviderName)
		}
	}
	provider, _, _ := strings.Cut(strings.TrimPrefix(choice.Alias, "preloop/"), "/")
	return gatewayProviderFamily(provider)
}

// errNoClaudeDefault explains why a Claude agent was not routed to a model.
func errNoClaudeDefault(agent AgentConfig) error {
	return fmt.Errorf(
		"%s: no Claude login was readable here and the account has no Claude model, "+
			"so there is no model to route it to by default; run `claude /login` and onboard again, "+
			"pass --model <alias> to route it to another model on purpose, "+
			"or use --level native to keep its own login",
		resolveAgentDisplayName(agent),
	)
}

func shouldPromptForManagedModel(opts managedEnrollmentOptions) bool {
	if opts.DryRun || opts.AutoApprove || opts.SkipConfirmation || nonInteractiveAutoConfirm() {
		return false
	}
	return stdinIsTerminal()
}

func listGatewayModelChoices(
	client *api.Client,
	agent AgentConfig,
	inferred *managedGatewayUpstream,
	output io.Writer,
) []gatewayModelChoice {
	choices := make([]gatewayModelChoice, 0)
	seen := map[string]bool{}
	if output == nil {
		output = io.Discard
	}

	if inferred != nil && gatewayModelFitsAgent(agent, inferred.ProviderName, inferred.CredentialType) {
		alias := strings.TrimSpace(inferred.ManagedModelAlias)
		alias = strings.TrimPrefix(alias, "preloop/")
		if alias != "" {
			cred := "local agent credentials"
			if inferred.CredentialType != "" {
				cred = credentialTypeLabel(inferred.CredentialType, true)
			} else if inferred.APIKey != "" {
				cred = "API key"
			} else if inferred.UsesAmbientAuth {
				cred = "ambient provider credentials"
			}
			choices = append(choices, gatewayModelChoice{
				Alias:    alias,
				Label:    fmt.Sprintf("%s  [inferred from agent; %s]", alias, cred),
				Inferred: true,
			})
			seen[strings.ToLower(alias)] = true
		}
	}

	if client == nil {
		return choices
	}
	var models []aiModelResponse
	if err := client.Get(api.RESTPrefix+"/ai-models", &models); err != nil {
		// Fail soft to inferred/local choices, but tell the operator the
		// account catalog was unavailable so the picker may be incomplete.
		fmt.Fprintf(
			output,
			"Note: could not list account AI models (%v); showing local inference only.\n",
			err,
		) //nolint:errcheck
		return choices
	}
	for i := range models {
		model := models[i]
		if !gatewayModelFitsAgent(agent, model.ProviderName, model.CredentialType) ||
			(model.ModelKind != "" && model.ModelKind != "llm") {
			continue
		}
		if model.IsBuiltIn {
			if alias := gatewayAliasForAIModel(model); lookupValue(model.MetaData, "gateway", "enabled") == true && alias != "" && model.HasAPIKey && !seen[strings.ToLower(alias)] {
				choices = append(choices, gatewayModelChoice{Alias: alias, Label: model.Name + "  [built-in]", Model: &model})
				seen[strings.ToLower(alias)] = true
			}
			continue
		}
		if !model.editableForOnboarding() || managedGatewayAliasConflictsWithIdentity(model) {
			continue
		}
		alias := strings.TrimSpace(gatewayAliasForAIModel(model))
		if alias == "" {
			alias = strings.TrimSpace(model.ProviderName) + "/" + strings.TrimSpace(model.ModelIdentifier)
		}
		alias = strings.TrimPrefix(alias, "preloop/")
		if alias == "/" || strings.Trim(alias, "/") == "" {
			continue
		}
		key := strings.ToLower(alias)
		if seen[key] {
			// Alias equality alone cannot override a freshly discovered upstream.
			// A stale import may advertise the requested alias for another model.
			if inferred != nil && (model.ProviderName != inferred.ProviderName ||
				model.ModelIdentifier != inferred.ModelIdentifier ||
				!gatewaySelectionMatchesProvider(aiModelSourceProviderID(model), inferred)) {
				continue
			}
			for j := range choices {
				if strings.EqualFold(choices[j].Alias, alias) {
					copyModel := model
					choices[j].Model = &copyModel
					choices[j].Label = fmt.Sprintf(
						"%s  [inferred from agent; account: %s]",
						alias,
						formatAIModelCredentialLabel(model),
					)
					break
				}
			}
			continue
		}
		if !model.HasAPIKey && !aiModelUsesAmbientProviderCredentials(&model) {
			continue
		}
		copyModel := model
		choices = append(choices, gatewayModelChoice{
			Alias: alias,
			Label: fmt.Sprintf("%s  [account AI model; %s]", alias, formatAIModelCredentialLabel(model)),
			Model: &copyModel,
		})
		seen[key] = true
	}
	return choices
}

// The gateway translates the public model protocols for API keys. These
// subscription credentials must still be used by their own agent.
func gatewayModelFitsAgent(agent AgentConfig, provider, credentialType string) bool {
	switch {
	case credentialType == openaiCodexOAuthCredentialType || provider == "openai-codex":
		return isCodexCLIAgent(agent)
	case credentialType == anthropicClaudeCodeOAuthCredentialType:
		return isClaudeCodeAgent(agent) || isClaudeDesktopAgent(agent)
	}
	return true
}

func formatAIModelCredentialLabel(model aiModelResponse) string {
	return credentialTypeLabel(model.CredentialType, model.HasAPIKey || aiModelUsesAmbientProviderCredentials(&model))
}

func credentialTypeLabel(credentialType string, hasCredential bool) string {
	ct := strings.ToLower(strings.TrimSpace(credentialType))
	switch {
	case strings.HasPrefix(ct, "oauth_"):
		return "subscription/OAuth"
	case strings.Contains(ct, "ambient"):
		return "ambient provider credentials"
	case hasCredential && ct != "":
		return "API key (" + ct + ")"
	case hasCredential:
		return "API key"
	default:
		return "no credential stored"
	}
}

func findGatewayModelChoice(choices []gatewayModelChoice, alias string) *gatewayModelChoice {
	needle := strings.TrimPrefix(strings.TrimSpace(alias), "preloop/")
	if needle == "" {
		return nil
	}
	for i := range choices {
		if strings.EqualFold(choices[i].Alias, needle) {
			return &choices[i]
		}
		if strings.EqualFold("preloop/"+choices[i].Alias, needle) {
			return &choices[i]
		}
	}
	// A renamed model still answers to its old names.
	for i := range choices {
		if choices[i].Model != nil && hasPreviousGatewayAlias(*choices[i].Model, needle) {
			return &choices[i]
		}
	}
	return nil
}

func promptForManagedModel(
	agent AgentConfig,
	choices []gatewayModelChoice,
	defaultAlias string,
	input io.Reader,
	output io.Writer,
) (string, error) {
	if len(choices) == 0 {
		return "", nil
	}
	if input == nil {
		input = io.NopCloser(strings.NewReader("\n"))
	}
	menuWidth := detectTermCaps(output, false).Width
	fmt.Fprintf(
		output,
		"Select the managed model for %s before onboarding:\n",
		resolveAgentDisplayName(agent),
	) //nolint:errcheck
	for index, choice := range choices {
		marker := ""
		if strings.EqualFold(choice.Alias, defaultAlias) {
			marker = " (default)"
		}
		// Wrapped, so a long alias does not run past the terminal's edge.
		number := fmt.Sprintf("  %d) ", index+1)
		writeWrapped(output, number, strings.Repeat(" ", len(number)), choice.Label+marker, menuWidth)
	}
	answer, err := promptForTextInput(
		bufio.NewReader(input),
		output,
		modelSelectionPrompt(len(choices), defaultAlias),
	)
	if err != nil {
		return "", fmt.Errorf("failed to read model selection: %w", err)
	}
	answer = strings.TrimSpace(answer)
	if answer == "" {
		if defaultAlias == "" {
			return "", errNoClaudeDefault(agent)
		}
		return defaultAlias, nil
	}
	if index, convErr := strconv.Atoi(answer); convErr == nil {
		if index >= 1 && index <= len(choices) {
			return choices[index-1].Alias, nil
		}
		return "", fmt.Errorf("model selection %d is out of range", index)
	}
	normalized := strings.TrimPrefix(answer, "preloop/")
	if choice := findGatewayModelChoice(choices, normalized); choice != nil {
		return choice.Alias, nil
	}
	return "", fmt.Errorf("unknown model %q; choose a listed number or alias", answer)
}

func modelSelectionPrompt(count int, defaultAlias string) string {
	if defaultAlias == "" {
		return fmt.Sprintf("Use which model? [1-%d]: ", count)
	}
	return fmt.Sprintf("Use which model? [1-%d, blank=%s]: ", count, defaultAlias)
}

// applySelectedModelToUpstream overlays an operator-selected model onto the
// resolved upstream. When the selection is an account AI model with a stored
// credential, sync can reuse its upstream identity and stored credential.
// Local credentials are retained only for a compatible provider and endpoint.
func applySelectedModelToUpstream(
	upstream *managedGatewayUpstream,
	selectedAlias string,
	selectedModel *aiModelResponse,
) *managedGatewayUpstream {
	alias := strings.TrimPrefix(strings.TrimSpace(selectedAlias), "preloop/")
	if alias == "" {
		return upstream
	}
	if selectedModel != nil && selectedModel.IsBuiltIn {
		return &managedGatewayUpstream{
			ProviderName:      selectedModel.ProviderName,
			ModelIdentifier:   selectedModel.ModelIdentifier,
			ManagedModelAlias: alias,
			BuiltInModel:      selectedModel,
		}
	}
	// A selected account row owns its provider and endpoint even when it has
	// no stored credential. Never fill a foreign row with local credentials.
	incompatibleLocal := selectedModel != nil && upstream != nil &&
		(upstream.ProviderName != selectedModel.ProviderName ||
			!gatewaySelectionMatchesProvider(aiModelSourceProviderID(*selectedModel), upstream) ||
			normalizeAIModelEndpoint(upstream.APIEndpoint) != normalizeAIModelEndpoint(selectedModel.APIEndpoint))
	if selectedModel != nil &&
		(selectedModel.HasAPIKey || aiModelUsesAmbientProviderCredentials(selectedModel) || incompatibleLocal) &&
		(incompatibleLocal || upstream == nil || !upstream.CanRouteThroughGateway() ||
			upstream.ModelIdentifier != selectedModel.ModelIdentifier) {
		provider := strings.TrimSpace(selectedModel.ProviderName)
		identifier := strings.TrimSpace(selectedModel.ModelIdentifier)
		modelAlias := strings.TrimSpace(gatewayAliasForAIModel(*selectedModel))
		if modelAlias == "" {
			modelAlias = alias
		}
		modelAlias = strings.TrimPrefix(modelAlias, "preloop/")
		return &managedGatewayUpstream{
			SourceAgent:                "account-ai-model",
			SourceProviderID:           aiModelSourceProviderID(*selectedModel),
			ProviderName:               provider,
			ModelIdentifier:            identifier,
			APIEndpoint:                normalizeAIModelEndpoint(selectedModel.APIEndpoint),
			CredentialType:             selectedModel.CredentialType,
			ManagedModelAlias:          modelAlias,
			AllowServerCredentialReuse: selectedModel.HasAPIKey,
			UsesAmbientAuth:            aiModelUsesAmbientProviderCredentials(selectedModel),
			Notes: []string{
				fmt.Sprintf("Using operator-selected account model %s.", modelAlias),
			},
		}
	}
	if upstream == nil {
		return &managedGatewayUpstream{
			ManagedModelAlias:          alias,
			AllowServerCredentialReuse: selectedModel != nil && selectedModel.HasAPIKey,
			Notes: []string{
				fmt.Sprintf("Using operator-selected model %s.", alias),
			},
		}
	}
	// Defense in depth for callers that bypass selection validation: never
	// relabel foreign credentials with a canonical provider alias.
	if selectedModel == nil {
		if provider, _, ok := strings.Cut(alias, "/"); ok && isCanonicalGatewayProvider(provider) &&
			!gatewaySelectionMatchesProvider(provider, upstream) {
			return upstream
		}
	}
	// A provider/model selection changes the concrete upstream, not just its
	// display alias. Friendly aliases keep the discovered identifier.
	if selectedModel != nil {
		upstream.ModelIdentifier = selectedModel.ModelIdentifier
	} else if provider, identifier, ok := strings.Cut(alias, "/"); ok && identifier != "" &&
		gatewaySelectionMatchesProvider(provider, upstream) {
		upstream.ModelIdentifier = identifier
	}
	if !strings.EqualFold(strings.TrimSpace(upstream.ManagedModelAlias), alias) {
		upstream.ManagedModelAlias = alias
		upstream.Notes = append(
			upstream.Notes,
			fmt.Sprintf("Using operator-selected model %s.", alias),
		)
	}
	if selectedModel != nil && selectedModel.HasAPIKey {
		upstream.AllowServerCredentialReuse = true
	}
	return upstream
}

// Canonical provider prefixes carry upstream identity; other prefixes can be
// intentional friendly aliases, such as team/assistant.
func isCanonicalGatewayProvider(provider string) bool {
	// Coverage is checked against the backend registry snapshot and the CLI
	// normalizer declarations in TestCanonicalGatewayProvidersCoverRegistries.
	switch strings.ToLower(strings.TrimSpace(provider)) {
	case "openai", "openai-codex", "anthropic", "google", "gemini", "bedrock", "amazon-bedrock", "deepseek", "qwen",
		"openrouter", "mistral", "moonshot", "zai", "openai-compatible", "custom",
		"azure", "aws", "vertex", "vertex_ai", "nous", "nous-api", "google-gemini-cli",
		"kimi-coding", "kimi-for-coding":
		return true
	}
	return false
}

func gatewaySelectionMatchesProvider(provider string, upstream *managedGatewayUpstream) bool {
	if upstream == nil {
		return false
	}
	actual := strings.TrimSpace(upstream.SourceProviderID)
	if actual == "" {
		actual = upstream.ProviderName
	}
	return gatewayProviderFamily(provider) == gatewayProviderFamily(actual)
}

// ProviderName can name a protocol adapter (for example, openai for zai).
// SourceProviderID identifies the upstream whose credentials we actually have.
func gatewayProviderFamily(provider string) string {
	provider = strings.ToLower(strings.TrimSpace(provider))
	switch provider {
	case "openai-codex":
		return "openai"
	case "gemini", "google-gemini-cli":
		return "google"
	case "amazon-bedrock", "aws":
		return "bedrock"
	case "vertex":
		return "vertex_ai"
	case "nous-api":
		return "nous"
	}
	return provider
}

func aiModelSourceProviderID(model aiModelResponse) string {
	if config, ok := asObjectMap(model.MetaData["upstream_config"]); ok {
		if source := strings.TrimSpace(lookupString(config, "source_provider_id")); source != "" {
			return source
		}
	}
	return strings.TrimSpace(model.ProviderName)
}

// Ignore corrupted managed imports during reconciliation, without imposing
// identity rules on user-owned aliases or friendly aliases like team/assistant.
func managedGatewayAliasConflictsWithIdentity(model aiModelResponse) bool {
	if !strings.HasPrefix(lookupString(model.MetaData, "managed_by"), "preloop agents onboard") {
		return false
	}
	alias := strings.TrimPrefix(strings.TrimSpace(gatewayAliasForAIModel(model)), "preloop/")
	provider, identifier, ok := strings.Cut(alias, "/")
	if !ok || !isCanonicalGatewayProvider(provider) {
		return false
	}
	if !gatewaySelectionMatchesProvider(provider, &managedGatewayUpstream{
		ProviderName: model.ProviderName, SourceProviderID: aiModelSourceProviderID(model),
	}) {
		return true
	}
	concrete := strings.TrimSpace(model.ModelIdentifier)
	if identifier == concrete {
		return false
	}
	// The server may suffix an occupied alias. That spelling still addresses
	// the same concrete model and must remain stable on subsequent enrollment.
	if suffix, ok := strings.CutPrefix(identifier, concrete+"-"); ok {
		if number, err := strconv.Atoi(suffix); err == nil && number >= 2 {
			return false
		}
	}
	return true
}
