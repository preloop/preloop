package cmd

// `preloop agents refresh` re-synchronizes the managed MODEL sections of
// locally onboarded agent configs with the account's current authorized model
// list, without re-running onboarding. It exists because onboarding writes a
// static model snapshot into each agent config (Claude Code env pins,
// OpenCode/OpenClaw provider model maps, Gemini/Hermes single-model pins):
// when a new provider model is released and enters the account catalog, that
// snapshot goes stale until the agent is offboarded and re-onboarded, which
// this command replaces.
//
// Governance: the aliases written into local configs are computed with the
// same authorization semantics the gateway itself enforces
// (compute_authorized_model_ids on the server): API-key / ambient-credential
// account models are authorized account-wide, while principal-bound
// subscription-OAuth models (Claude Code / Codex OAuth) are authorized only
// for the managed agent holding an active model binding. Refresh therefore
// never advertises a model in a local config that the gateway would reject
// for that agent.

import (
	"errors"
	"fmt"
	"io"
	"maps"
	"os"
	"slices"
	"sort"
	"strings"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/spf13/cobra"
)

var agentsRefreshCmd = &cobra.Command{
	Use:     "refresh [agent]",
	Aliases: []string{"sync"},
	Short:   "Refresh managed model config from the account catalog",
	Long: `Re-fetch the authorized model list from the Preloop server and rewrite ONLY
the managed model sections of onboarded agent configs, in place.

With an agent argument, refreshes that agent; with no argument, refreshes
every locally onboarded agent. Onboarding state, the managed bearer token,
MCP server config, local backups, and the agent's currently selected model
(when still authorized) are all preserved; this is the "new models arrived"
companion to onboard, not a re-onboard.

Per agent kind:
  Claude Code   Keeps the pinning choice saved during onboarding.
                API-key accounts default to registered family models. On
                subscription OAuth, stock families normally use Claude Code's
                built-in defaults. With subscription OAuth
                and family autoregistration enabled, new ids register on
                first use after a Claude Code update. On Claude Code
                2.1.321+ with subscription OAuth the Fable pair (and a
                Fable custom model option) is dropped too, because those
                builds ship a built-in fable default. Older builds and
                API-key accounts keep the Fable pair; it moves to the
                newest Fable release the agent may use, with a warning
                when a newer release is not yet admitted. A non-family pin
                is preserved verbatim while it stays authorized. When the
                agent's allowed models name an older release of a family,
                newer releases are automatically allowed without refresh.
                Other families stay restricted. Newly released Anthropic
                family models are still imported into the account catalog and
                bound to this agent. Pass --pin-model-families to pin
                subscription routes when gateway autoregistration is disabled.
                Later refreshes keep this choice.
                With pins enabled, candidates are verified against the live
                Anthropic model list before upgrading; an authorized current
                pin stays when the live list is unavailable or lacks the
                candidate. Fable uses the same verified selection.
  OpenCode      Rewrites the managed provider's models map to the full
                authorized list; the selected model is preserved.
  OpenClaw      Rewrites models.providers.preloop.models to the full
                authorized list and repoints any agent selector that
                references a no-longer-authorized managed model.
  Gemini CLI    Verifies the single pinned model is still authorized and
                falls back to the account default when it is not.
  Hermes        Same single-model treatment as Gemini CLI.
  Codex CLI     No-op: Codex fetches its model catalog dynamically through
                the gateway using the agent's bound ChatGPT subscription.

If the currently selected model is no longer authorized, the agent falls
back to the account default model and a warning is printed.

Output is a per-agent before/after diff of the managed model list (added /
removed aliases) plus a final summary line.

Examples:
  preloop agents refresh
  preloop agents refresh "Claude Code"
  preloop agents refresh "Claude Code" --pin-model-families
  preloop agents sync opencode`,
	Args: cobra.MaximumNArgs(1),
	RunE: runAgentsRefresh,
}

func init() {
	agentsCmd.AddCommand(agentsRefreshCmd)
	agentsRefreshCmd.Flags().Bool("pin-model-families", false, "Claude Code only: keep writing the opus/sonnet/haiku family pins and the Fable pair, also on Claude Code 2.1.321+ (use for API-key accounts or when family autoregistration is disabled; persisted in the local enrollment state)")
}

// managedModelRefreshOutcome is the result of rewriting one agent config's
// managed model sections against the current authorized model list.
type managedModelRefreshOutcome struct {
	// Doc is the rewritten config document; nil when nothing was rewritten.
	Doc map[string]interface{}
	// Before / After are the managed model alias lists surrounding the
	// rewrite, used for the added/removed diff.
	Before []string
	After  []string
	// Selected is the managed model selection after the refresh (a gateway
	// alias, or a Claude Code family selector rendered as selector -> alias).
	Selected string
	// Warnings carries selection fallbacks and other operator-visible notes.
	Warnings []string
	// Notes carries one-line reasons for family-pin changes (and deliberate
	// non-changes) so the before/after diff explains itself.
	Notes []string
	// Notices carries one-off informational explanations (e.g. the unpinned
	// Claude Code family pins just removed) that are not warnings.
	Notices []string
	// SkipReason is non-empty when the config carries no managed model
	// section to refresh (e.g. MCP-only onboarding).
	SkipReason string
	// Moved reports that a selection moved to a newer release.
	Moved bool
	// Noop marks agent kinds that need no local model snapshot at all.
	Noop bool
}

func (o managedModelRefreshOutcome) added() []string {
	added, _ := diffModelAliasSets(o.Before, o.After)
	return added
}

func (o managedModelRefreshOutcome) removed() []string {
	_, removed := diffModelAliasSets(o.Before, o.After)
	return removed
}

func (o managedModelRefreshOutcome) changed() bool {
	return o.Doc != nil && (o.Moved || len(o.added()) > 0 || len(o.removed()) > 0)
}

func runAgentsRefresh(cmd *cobra.Command, args []string) error {
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to create API client: %w", err)
	}
	if !client.IsAuthenticated() {
		return fmt.Errorf("not authenticated - run 'preloop login' first")
	}

	pinModelFamilies, _ := cmd.Flags().GetBool("pin-model-families")
	pinModelFamiliesSet := cmd.Flags().Changed("pin-model-families")

	discovered, err := discoverAgents(io.Discard, false)
	if err != nil {
		return err
	}

	var targets []AgentConfig
	if len(args) == 1 {
		agent, err := findDiscoveredAgent(discovered, args[0])
		if err != nil {
			return err
		}
		if _, stateErr := loadLocalEnrollmentState(agent); stateErr != nil {
			return fmt.Errorf(
				"%s is not onboarded on this machine (no local enrollment state); run 'preloop agents onboard %s' first",
				resolveAgentDisplayName(agent),
				shellQuoteAgentName(resolveAgentDisplayName(agent)),
			)
		}
		targets = append(targets, agent)
	} else {
		for _, agent := range discovered {
			if _, stateErr := loadLocalEnrollmentState(agent); stateErr == nil {
				targets = append(targets, agent)
			}
		}
		if len(targets) == 0 {
			fmt.Println("No locally onboarded agents found to refresh.")
			return nil
		}
	}

	return executeAgentsRefresh(client, targets, os.Stdout, pinModelFamilies, pinModelFamiliesSet)
}

// executeAgentsRefresh fetches the account model list and refreshes every
// target agent, rendering the per-agent diff report. Split from
// runAgentsRefresh so tests can drive the full command flow against a fake
// server and captured output.
//
// pinModelFamilies is the value of --pin-model-families; when
// pinModelFamiliesSet is false the flag was not passed and each agent keeps
// the choice persisted in its local enrollment state.
func executeAgentsRefresh(
	client *api.Client,
	targets []AgentConfig,
	w io.Writer,
	pinModelFamilies bool,
	pinModelFamiliesSet bool,
) error {
	var accountModels []aiModelResponse
	if err := client.Get(api.RESTPrefix+"/ai-models", &accountModels); err != nil {
		return fmt.Errorf("failed to list account AI models: %w", err)
	}

	// The live Anthropic list is account-wide, so one refresh run fetches it
	// once and reuses it for every Claude Code agent.
	live := claudeLiveModelList{}
	for _, agent := range targets {
		if isClaudeCodeAgent(agent) {
			live = fetchClaudeLiveModelList()
			break
		}
	}

	refreshed, unchanged, skipped, failed := 0, 0, 0, 0
	for _, agent := range targets {
		fmt.Fprintf(w, "Refreshing %s (%s)\n", resolveAgentDisplayName(agent), agent.ConfigPath) //nolint:errcheck
		agentPin := pinModelFamilies
		if !pinModelFamiliesSet {
			if state, stateErr := loadLocalEnrollmentState(agent); stateErr == nil {
				agentPin = state.PinModelFamilies
			}
		}
		outcome, err := refreshAgentManagedModels(client, agent, accountModels, live, w, agentPin)
		if err != nil {
			failed++
			fmt.Fprintf(w, "  ✗ %v\n", err) //nolint:errcheck
			continue
		}
		for _, warning := range outcome.Warnings {
			fmt.Fprintf(w, "  Warning: %s\n", warning) //nolint:errcheck
		}
		for _, notice := range outcome.Notices {
			fmt.Fprintf(w, "  Note: %s\n", notice) //nolint:errcheck
		}
		switch {
		case outcome.Noop:
			skipped++
			fmt.Fprintf(w, "  – %s\n", outcome.SkipReason) //nolint:errcheck
		case outcome.SkipReason != "":
			skipped++
			fmt.Fprintf(w, "  – Skipped: %s\n", outcome.SkipReason) //nolint:errcheck
		case outcome.changed():
			refreshed++
			for _, alias := range outcome.added() {
				fmt.Fprintf(w, "  + %s\n", alias) //nolint:errcheck
			}
			for _, alias := range outcome.removed() {
				fmt.Fprintf(w, "  - %s\n", alias) //nolint:errcheck
			}
			for _, note := range outcome.Notes {
				fmt.Fprintf(w, "  · %s\n", note) //nolint:errcheck
			}
			if outcome.Selected != "" {
				fmt.Fprintf(w, "  Selected model: %s\n", outcome.Selected) //nolint:errcheck
			}
			fmt.Fprintf( //nolint:errcheck
				w,
				"  ✓ %d managed model(s) (%d added, %d removed)\n",
				len(outcome.After),
				len(outcome.added()),
				len(outcome.removed()),
			)
		default:
			unchanged++
			for _, note := range outcome.Notes {
				fmt.Fprintf(w, "  · %s\n", note) //nolint:errcheck
			}
			fmt.Fprintf(w, "  ✓ Already up to date (%d managed model(s))\n", len(outcome.After)) //nolint:errcheck
		}
	}

	fmt.Fprintf( //nolint:errcheck
		w,
		"\nRefresh complete: %d refreshed, %d already up to date, %d skipped, %d failed.\n",
		refreshed, unchanged, skipped, failed,
	)
	if hint := staleModelCatalogHint(accountModels); hint != "" {
		fmt.Fprintln(w, hint) //nolint:errcheck
	}
	if failed > 0 {
		return fmt.Errorf("%d agent(s) failed to refresh", failed)
	}
	return nil
}

// refreshAgentManagedModels rewrites one onboarded agent's managed model
// sections and persists the result (config write + local managed snapshot).
func refreshAgentManagedModels(
	client *api.Client,
	agent AgentConfig,
	accountModels []aiModelResponse,
	live claudeLiveModelList,
	output io.Writer,
	pinModelFamilies bool,
) (managedModelRefreshOutcome, error) {
	if output == nil {
		output = io.Discard
	}
	if isCodexCLIAgent(agent) {
		return managedModelRefreshOutcome{
			Noop: true,
			SkipReason: "Codex CLI discovers its subscription catalog dynamically through " +
				"the gateway; this command only updates managed model configuration.",
		}, nil
	}
	if !supportsManagedGateway(agent) && !isOpenClawAgent(agent) {
		return managedModelRefreshOutcome{
			SkipReason: "this agent kind carries no managed model config (MCP-only governance); nothing to refresh",
		}, nil
	}

	doc, err := loadAgentConfigDocument(agent)
	if err != nil {
		return managedModelRefreshOutcome{}, fmt.Errorf("failed to read agent config: %w", err)
	}

	bindings := fetchManagedAgentModelBindingsForRefresh(client, agent, output)

	// Claude Code first pulls newly released Anthropic family models into the
	// account catalog (and binds them to this agent) with the same idempotent
	// machinery onboarding uses, so the local rewrite below can see them.
	options := claudeRefreshOptions{Live: live, PinModelFamilies: pinModelFamilies}
	if isClaudeCodeAgent(agent) && client != nil {
		accountModels, bindings = syncClaudeFamilyCatalogForRefresh(
			client, agent, doc, accountModels, bindings, live, output,
		)
		options = claudeRefreshGovernance(client, agent, accountModels, bindings, options, output)
	}
	if !isClaudeCodeAgent(agent) && client != nil {
		options.Policy = fetchAgentModelPolicy(client, agent, output)
		permitted := options.Policy.permittedModels(accountModels)
		if len(permitted) == 0 && len(accountModels) > 0 {
			return managedModelRefreshOutcome{SkipReason: noPermittedModelsReason}, nil
		}
		accountModels = permitted
		if state, stateErr := loadLocalEnrollmentState(agent); stateErr == nil {
			options.Saved = state.ManagedConfig
		}
	}

	// Verify candidate family pins against the provider's live model list
	// before writing them: a catalog row that Anthropic 404s must not become
	// the pin. executeAgentsRefresh fetches that list once per run.
	outcome, err := refreshManagedModelDocumentWithOptions(agent, doc, accountModels, bindings, options)
	if err != nil || outcome.SkipReason != "" || outcome.Doc == nil {
		return outcome, err
	}

	snapshot, err := captureConfig(enrollmentConfigPaths(agent, managedEnrollmentOptions{NoAgentControl: true}))
	if err != nil {
		return managedModelRefreshOutcome{}, err
	}
	if err := writeAgentConfigDocument(agent, outcome.Doc); err != nil {
		return managedModelRefreshOutcome{}, fmt.Errorf("failed to write refreshed config: %w", err)
	}
	if isExtensionHarness(agent) {
		if err := registerHarnessPlugin(agent); err != nil {
			return managedModelRefreshOutcome{}, err
		}
	}
	if err := updateLocalEnrollmentManagedSnapshot(agent, outcome.Doc, pinModelFamilies, snapshot); err != nil && !errors.Is(err, os.ErrNotExist) {
		return managedModelRefreshOutcome{}, errors.Join(err, snapshot.rollback())
	}
	return outcome, nil
}

// refreshManagedModelDocument dispatches to the per-kind document rewriter.
// It performs no network or file writes itself (the live Anthropic list is
// passed in) so each agent kind can be tested against fixture configs.
func refreshManagedModelDocument(
	agent AgentConfig,
	doc map[string]interface{},
	accountModels []aiModelResponse,
	bindings []managedAgentModelBindingSummary,
	live claudeLiveModelList,
	pinModelFamilies bool,
) (managedModelRefreshOutcome, error) {
	return refreshManagedModelDocumentWithOptions(
		agent, doc, accountModels, bindings,
		claudeRefreshOptions{Live: live, PinModelFamilies: pinModelFamilies},
	)
}

// noPermittedModelsReason explains a refresh that keeps the config, because
// every model it could write is refused.
const noPermittedModelsReason = "this agent's model rules allow none of the account's models; kept the current config"

// claudeRefreshOptions carries the inputs of one refresh besides the config
// and the catalog: the live Anthropic list, the persisted pinning choice, the
// agent's model rules, the config Preloop last wrote, and whether Fable
// follows Claude Code's own default.
type claudeRefreshOptions struct {
	Live             claudeLiveModelList
	PinModelFamilies bool
	// Policy holds the agent's model rules. Pins never point at a model
	// they refuse.
	Policy agentModelPolicy
	// Saved is the config Preloop last wrote. A selection that still equals
	// it was not edited by the user.
	Saved map[string]interface{}
	// FableBuiltinDefault drops the Fable pair like the stock families.
	FableBuiltinDefault bool
}

// claudeRefreshGovernance reads the agent policy without modifying it.
func claudeRefreshGovernance(
	client *api.Client,
	agent AgentConfig,
	accountModels []aiModelResponse,
	bindings []managedAgentModelBindingSummary,
	options claudeRefreshOptions,
	output io.Writer,
) claudeRefreshOptions {
	primary := findClaudeRefreshPrimaryModel(accountModels, bindings)
	subscriptionOAuth := primary != nil &&
		strings.EqualFold(strings.TrimSpace(primary.CredentialType), anthropicClaudeCodeOAuthCredentialType)
	if subscriptionOAuth && !options.PinModelFamilies {
		options.FableBuiltinDefault = claudeFableFollowsBuiltinDefault(
			claudeCodeInstalledVersion(), subscriptionOAuth, options.PinModelFamilies,
		)
	}

	options.Policy = fetchAgentModelPolicy(client, agent, output)
	return options
}

// fetchAgentModelPolicy reads an agent's model rules without modifying them.
func fetchAgentModelPolicy(client *api.Client, agent AgentConfig, output io.Writer) agentModelPolicy {
	managedAgent, err := getManagedAgentForDiscovered(client, agent)
	if err != nil || managedAgent == nil {
		return agentModelPolicy{}
	}
	governance, err := fetchManagedAgentGovernance(client, managedAgent.ID)
	if err != nil {
		fmt.Fprintf(output, "  Note: could not read this agent's allowed models: %s\n", firstErrorLine(err)) //nolint:errcheck
		return agentModelPolicy{}
	}
	return modelPolicyFromGovernance(governance)
}

// newerSelection returns the newest authorized release of the family that an
// unedited selection names, with the line to print. A selection the user
// changed stays, and so does every selection of an agent that does not
// follow new releases.
func (o claudeRefreshOptions) newerSelection(
	current, saved string,
	accountModels []aiModelResponse,
	authorized []string,
) (alias, note string) {
	unchanged := normalizeGatewayModelAlias(current) == normalizeGatewayModelAlias(saved)
	current = currentGatewayAlias(current, accountModels, authorized)
	if current == "" || !o.Policy.movesSelections() || !unchanged {
		return current, ""
	}
	permitted := aliasSet(authorized)
	releases := map[string]*modelRelease{}
	for i := range accountModels {
		name := normalizeGatewayModelAlias(gatewayAliasForAIModel(accountModels[i]))
		if permitted[strings.ToLower(name)] {
			releases[name] = parseModelRelease(accountModels[i].ProviderName, accountModels[i].ModelIdentifier)
		}
	}
	newest, best := releases[current], current
	for _, name := range authorized {
		candidate := releases[name]
		if candidate.supersedes(newest) ||
			(best != current && candidate.sameFamily(newest) && candidate.Plain && !newest.Plain &&
				slices.Equal(candidate.Version, newest.Version)) {
			newest, best = candidate, name
		}
	}
	if best == current {
		return current, ""
	}
	return best, fmt.Sprintf("%s: newer version %s (was %s)", newest.Family, best, current)
}

// refreshManagedModelDocumentWithOptions is refreshManagedModelDocument with
// the full Claude Code refresh inputs.
func refreshManagedModelDocumentWithOptions(
	agent AgentConfig,
	doc map[string]interface{},
	accountModels []aiModelResponse,
	bindings []managedAgentModelBindingSummary,
	options claudeRefreshOptions,
) (managedModelRefreshOutcome, error) {
	if isClaudeCodeAgent(agent) {
		return refreshClaudeManagedModelDocumentWithOptions(agent, doc, accountModels, bindings, options)
	}
	before, notes := advanceUneditedSelections(agent, doc, accountModels, bindings, options)
	outcome, err := refreshModelListDocument(agent, doc, accountModels, bindings)
	if err != nil || len(notes) == 0 {
		return outcome, err
	}
	outcome.Moved = true
	outcome.Notes = append(notes, outcome.Notes...)
	if before != nil {
		outcome.Before = before
	}
	return outcome, nil
}

// advanceUneditedSelections moves each selection that still equals the
// config Preloop last wrote to the newest release its agent may use. It
// returns one line per move, and the model list from before the move for
// agents whose list the move itself changes.
func advanceUneditedSelections(
	agent AgentConfig,
	doc map[string]interface{},
	accountModels []aiModelResponse,
	bindings []managedAgentModelBindingSummary,
	options claudeRefreshOptions,
) (before, notes []string) {
	authorized := authorizedGatewayModelAliases(accountModels, bindings)
	move := func(current, saved string, apply func(alias string)) {
		if next, note := options.newerSelection(current, saved, accountModels, authorized); note != "" {
			apply(next)
			notes = append(notes, note)
		}
	}
	switch {
	case isOpenCodeAgent(agent):
		move(lookupString(doc, "model"), lookupString(options.Saved, "model"), func(alias string) {
			doc["model"] = "preloop/" + alias
		})
	case isHermesAgent(agent):
		move(lookupString(doc, "model", "default"), lookupString(options.Saved, "model", "default"), func(alias string) {
			before = []string{normalizeGatewayModelAlias(lookupString(doc, "model", "default"))}
			ensureObjectPath(doc, "model")["default"] = alias
		})
	case isGeminiCLIAgent(agent):
		move(
			normalizeGeminiGatewayModelAlias(lookupString(doc, "model", "name")),
			normalizeGeminiGatewayModelAlias(lookupString(options.Saved, "model", "name")),
			func(alias string) {
				before = []string{normalizeGeminiGatewayModelAlias(lookupString(doc, "model", "name"))}
				ensureObjectPath(doc, "model")["name"] = geminiClientModelName(alias)
			},
		)
	case isOpenClawAgent(agent):
		saved := map[string]string{}
		for _, model := range extractOpenClawConfiguredModels(options.Saved) {
			saved[model.ConfigKey] = strings.TrimSpace(model.ModelRef)
		}
		// One rewrite covers every selector with the same value, so a value
		// moves only when the user edited none of them.
		unedited := map[string]bool{}
		for _, model := range extractOpenClawConfiguredModels(doc) {
			ref := strings.TrimSpace(model.ModelRef)
			if !strings.HasPrefix(strings.ToLower(ref), openClawManagedProviderID+"/") {
				continue
			}
			same, seen := unedited[ref]
			unedited[ref] = saved[model.ConfigKey] == ref && (same || !seen)
		}
		targets := map[string]string{}
		for _, ref := range slices.Sorted(maps.Keys(unedited)) {
			if unedited[ref] {
				move(ref, ref, func(alias string) { targets[ref] = openClawManagedProviderID + "/" + alias })
			}
		}
		if len(targets) > 0 {
			rewriteOpenClawModelTargets(doc, targets)
		}
	case isExtensionHarness(agent):
		// Both plugins start with the first model in the list.
		model, _ := asObjectMap(lookupValue(doc, "preloop", "model"))
		entries := asArrayValue(model["models"])
		move(firstHarnessModel(doc), firstHarnessModel(options.Saved), func(alias string) {
			first := interface{}(map[string]interface{}{"id": alias})
			rest := []interface{}{}
			for _, raw := range entries {
				entry, _ := asObjectMap(raw)
				before = append(before, lookupString(entry, "id"))
				if lookupString(entry, "id") == alias {
					first = raw
				} else {
					rest = append(rest, raw)
				}
			}
			model["models"] = append([]interface{}{first}, rest...)
		})
	}
	return before, notes
}

// firstHarnessModel returns the id a Pi or DeepSeek Harness config starts with.
func firstHarnessModel(doc map[string]interface{}) string {
	for _, raw := range asArrayValue(lookupValue(doc, "preloop", "model", "models")) {
		entry, _ := asObjectMap(raw)
		return lookupString(entry, "id")
	}
	return ""
}

// refreshModelListDocument dispatches the agents other than Claude Code.
func refreshModelListDocument(
	agent AgentConfig,
	doc map[string]interface{},
	accountModels []aiModelResponse,
	bindings []managedAgentModelBindingSummary,
) (managedModelRefreshOutcome, error) {
	if isExtensionHarness(agent) {
		return refreshHarnessModelDocument(agent, doc, accountModels, bindings)
	}
	switch {
	case isOpenCodeAgent(agent):
		return refreshOpenCodeManagedModelDocument(agent, doc, accountModels, bindings)
	case isOpenClawAgent(agent):
		return refreshOpenClawManagedModelDocument(agent, doc, accountModels, bindings)
	case isGeminiCLIAgent(agent):
		return refreshGeminiManagedModelDocument(agent, doc, accountModels, bindings)
	case isHermesAgent(agent):
		return refreshHermesManagedModelDocument(agent, doc, accountModels, bindings)
	default:
		return managedModelRefreshOutcome{
			SkipReason: "this agent kind carries no managed model config; nothing to refresh",
		}, nil
	}
}

// ---------------------------------------------------------------------------
// Authorization helpers
// ---------------------------------------------------------------------------

// principalBoundOAuthCredentialTypes mirrors the server's
// PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES: credentials whose models the
// gateway authorizes only for the managed agent holding an active binding.
func isPrincipalBoundOAuthCredentialType(credentialType string) bool {
	switch strings.ToLower(strings.TrimSpace(credentialType)) {
	case "oauth_openai_codex", "oauth_anthropic_claude_code":
		return true
	default:
		return false
	}
}

// normalizeGatewayModelAlias strips whitespace and the optional "preloop/"
// provider prefix so aliases compare consistently across agent kinds.
func normalizeGatewayModelAlias(alias string) string {
	return strings.TrimPrefix(strings.TrimSpace(alias), "preloop/")
}

// authorizedGatewayModelAliases computes the gateway aliases this agent
// principal may use, mirroring the server's authorization semantics:
// API-key / ambient models are account-wide; principal-bound OAuth models
// require an active binding for this agent. Only gateway-registered models
// (those carrying a meta gateway alias) are included; the gateway never
// serves a model without one.
func authorizedGatewayModelAliases(
	accountModels []aiModelResponse,
	bindings []managedAgentModelBindingSummary,
) []string {
	boundModelIDs := make(map[string]bool, len(bindings))
	for _, binding := range bindings {
		if id := strings.TrimSpace(binding.AIModelID); id != "" {
			boundModelIDs[id] = true
		}
	}
	seen := map[string]bool{}
	aliases := make([]string, 0, len(accountModels))
	for i := range accountModels {
		model := accountModels[i]
		alias := normalizeGatewayModelAlias(gatewayAliasForAIModel(model))
		if alias == "" {
			continue
		}
		if !model.HasAPIKey && !aiModelUsesAmbientProviderCredentials(&model) {
			continue
		}
		if isPrincipalBoundOAuthCredentialType(model.CredentialType) && !boundModelIDs[model.ID] {
			continue
		}
		key := strings.ToLower(alias)
		if seen[key] {
			continue
		}
		seen[key] = true
		aliases = append(aliases, alias)
	}
	sort.Strings(aliases)
	return aliases
}

// defaultGatewayModelAlias picks the fallback alias used when an agent's
// selected model is no longer authorized: the account default model when it
// is authorized, otherwise the first authorized alias.
func defaultGatewayModelAlias(
	accountModels []aiModelResponse,
	authorized []string,
) string {
	authorizedSet := aliasSet(authorized)
	for i := range accountModels {
		if !accountModels[i].IsDefault {
			continue
		}
		alias := normalizeGatewayModelAlias(gatewayAliasForAIModel(accountModels[i]))
		if alias != "" && authorizedSet[strings.ToLower(alias)] {
			return alias
		}
	}
	if len(authorized) > 0 {
		return authorized[0]
	}
	return ""
}

func aliasSet(aliases []string) map[string]bool {
	set := make(map[string]bool, len(aliases))
	for _, alias := range aliases {
		alias = normalizeGatewayModelAlias(alias)
		if alias != "" {
			set[strings.ToLower(alias)] = true
		}
	}
	return set
}

// diffModelAliasSets reports which aliases were added to / removed from the
// managed model list, case-insensitively, preserving the after/before order.
func diffModelAliasSets(before, after []string) (added, removed []string) {
	beforeSet := aliasSet(before)
	afterSet := aliasSet(after)
	for _, alias := range after {
		if !beforeSet[strings.ToLower(normalizeGatewayModelAlias(alias))] {
			added = append(added, alias)
		}
	}
	for _, alias := range before {
		if !afterSet[strings.ToLower(normalizeGatewayModelAlias(alias))] {
			removed = append(removed, alias)
		}
	}
	return added, removed
}

// newestAuthorizedFamilyAlias returns the newest authorized alias belonging
// to one Claude model family, or "".
//
// Ranking uses the numeric version components only: an Anthropic snapshot
// suffix (the trailing YYYYMMDD date on ids like claude-opus-5-5-20260915) is
// not a version component and never outranks the undated form of the same
// version. When two candidates share a version, the undated alias wins (a
// dated snapshot of the same model is equivalent for pin purposes). Only a
// strictly newer version replaces a candidate.
func newestAuthorizedFamilyAlias(family claudeModelFamily, authorized []string) string {
	best := ""
	var bestVersion []int
	bestDated := false
	for _, alias := range authorized {
		candidateFamily, ok := claudeFamilyForAlias(alias)
		if !ok || candidateFamily.selector != family.selector || isPrereleaseModel(alias) {
			continue
		}
		version, dated := claudeModelVersionKey(alias)
		if best == "" {
			best, bestVersion, bestDated = alias, version, dated
			continue
		}
		switch compareVersionSortKeys(version, bestVersion) {
		case 1:
			best, bestVersion, bestDated = alias, version, dated
		case 0:
			// Same version: prefer the undated alias over a dated snapshot.
			if bestDated && !dated {
				best, bestVersion, bestDated = alias, version, dated
			}
		}
	}
	return best
}

// isPrereleaseModel reports whether an alias names a preview. A pin never
// moves to one.
func isPrereleaseModel(alias string) bool {
	release := parseModelReleaseEntry(normalizeGatewayModelAlias(alias))
	return release != nil && release.Prerelease
}

// claudeModelVersionKey returns the numeric components that rank two aliases
// in the same Claude family. A trailing snapshot date (YYYYMMDD) and the
// [1m] context size are build markers, not version components; dated reports
// whether the alias carries one so callers can prefer the plain form.
func claudeModelVersionKey(alias string) (version []int, dated bool) {
	if release := parseModelReleaseEntry(normalizeGatewayModelAlias(alias)); release != nil {
		return release.Version, !release.Plain
	}
	alias = strings.TrimSuffix(alias, "[1m]")
	key := modelVersionSortKey(alias)
	if len(key) > 0 && isAnthropicSnapshotDate(key[len(key)-1]) {
		return key[:len(key)-1], true
	}
	return key, false
}

// isAnthropicSnapshotDate reports whether n looks like a YYYYMMDD snapshot
// suffix (e.g. 20260915). Anthropic appends such dates to concrete model ids;
// they carry no version information.
//
// The 8-digit range plus calendar bounds keep ordinary version components
// (and short build numbers) from being mistaken for a snapshot date.
func isAnthropicSnapshotDate(n int) bool {
	if n < 10_000_000 || n > 99_999_999 {
		return false
	}
	year, month, day := n/10_000, (n/100)%100, n%100
	return year >= 2000 && year <= 2100 && month >= 1 && month <= 12 && day >= 1 && day <= 31
}

// ---------------------------------------------------------------------------
// Claude Code
// ---------------------------------------------------------------------------

// claudeManagedModelAliasesFromEnv lists the model aliases the managed Claude
// Code config currently advertises: every family default pin plus the custom
// model option.
func claudeManagedModelAliasesFromEnv(env map[string]interface{}) []string {
	seen := map[string]bool{}
	aliases := make([]string, 0, len(claudeModelFamilies)+1)
	appendAlias := func(raw string) {
		alias := normalizeGatewayModelAlias(raw)
		if alias == "" || seen[strings.ToLower(alias)] {
			return
		}
		seen[strings.ToLower(alias)] = true
		aliases = append(aliases, alias)
	}
	for _, family := range claudeModelFamilies {
		appendAlias(lookupString(env, family.envKey))
	}
	appendAlias(lookupString(env, "ANTHROPIC_CUSTOM_MODEL_OPTION"))
	return aliases
}

// claudeLiveModelList is the live Anthropic model list used to verify a
// family-pin candidate before the refresh writes it.
//
// Attempted and Obtained are deliberately distinct: a refresh with no local
// Anthropic credential cannot verify anything (Attempted=false) and keeps the
// catalog behavior; a credential that is present but whose request fails
// (Attempted=true, Obtained=false) is the "live list unreachable" case where
// the current pin is kept instead of trusting the catalog blindly.
type claudeLiveModelList struct {
	Attempted bool
	Obtained  bool
	IDs       []string
}

// claudeLiveAccessToken is a seam for tests. Production resolves the local
// Claude Code OAuth token or managed API key.
var claudeLiveAccessToken = resolveClaudeLiveAccessToken

// fetchClaudeLiveModelList fetches the live Anthropic model ids when a local
// Anthropic credential (Claude Code OAuth bundle or managed API key) is
// available. It never returns an error: an unreachable list is represented by
// Attempted=true, Obtained=false so the caller can keep the current pin.
func fetchClaudeLiveModelList() claudeLiveModelList {
	token := claudeLiveAccessToken()
	if token == "" {
		return claudeLiveModelList{}
	}
	ids, err := fetchAnthropicModelIDs(token)
	if err != nil {
		return claudeLiveModelList{Attempted: true}
	}
	return claudeLiveModelList{Attempted: true, Obtained: true, IDs: ids}
}

// contains reports whether the live list holds the concrete model id behind a
// gateway alias. The provider prefix is optional on either side.
func (l claudeLiveModelList) contains(alias string) bool {
	want := strings.TrimSpace(strings.TrimPrefix(normalizeGatewayModelAlias(alias), "anthropic/"))
	if want == "" {
		return false
	}
	for _, id := range l.IDs {
		if strings.EqualFold(strings.TrimSpace(id), want) {
			return true
		}
	}
	return false
}

// resolveClaudeFamilyPin chooses the alias to write for one Claude family env
// pin (ANTHROPIC_DEFAULT_<FAMILY>_MODEL).
//
// It starts from the newest authorized alias in the family and only moves the
// pin when the move is safe:
//   - the candidate equals the current pin: keep it silently;
//   - there is no current pin: write the candidate and say it was pinned;
//   - the current pin is no longer authorized: switch (preferring a candidate
//     that is in the live list when one was obtained);
//   - the live list was obtained but lacks the candidate: keep the current
//     authorized pin and explain why;
//   - the live list was attempted but unreachable: keep the current authorized
//     pin and explain why;
//   - otherwise (no live signal): switch to the newer candidate.
//
// The returned alias is "" when the family has no usable model; note is a
// one-line operator explanation for any change or deliberate non-change.
func resolveClaudeFamilyPin(
	family claudeModelFamily,
	current string,
	authorized []string,
	live claudeLiveModelList,
) (alias, note string) {
	candidate := newestAuthorizedFamilyAlias(family, authorized)
	current = normalizeGatewayModelAlias(current)
	if candidate == "" {
		return "", ""
	}
	if current != "" && strings.EqualFold(current, candidate) {
		return candidate, ""
	}
	if current == "" || !aliasSet(authorized)[strings.ToLower(current)] {
		// Nothing usable to keep. Prefer a candidate that is itself in the
		// live list when one was obtained, then fall back to the catalog's
		// newest authorized alias.
		if live.Obtained && !live.contains(candidate) {
			if verified := newestLiveAuthorizedFamilyAlias(family, authorized, live); verified != "" {
				candidate = verified
			}
		}
		if current == "" {
			return candidate, fmt.Sprintf("%s: pinned to %s", family.selector, candidate)
		}
		return candidate, fmt.Sprintf(
			"%s: pin no longer authorized; using %s", family.selector, candidate,
		)
	}
	switch {
	case live.Obtained && !live.contains(candidate):
		return current, fmt.Sprintf(
			"%s: keeping %s (candidate %s not in live list)",
			family.selector, current, candidate,
		)
	case live.Attempted && !live.Obtained:
		return current, fmt.Sprintf(
			"%s: kept %s (live list unavailable; candidate %s unverified)",
			family.selector, current, candidate,
		)
	default:
		return candidate, fmt.Sprintf(
			"%s: newer version %s (was %s)", family.selector, candidate, current,
		)
	}
}

// newestLiveAuthorizedFamilyAlias returns the newest authorized family alias
// that is also present in the live Anthropic list, or "".
func newestLiveAuthorizedFamilyAlias(
	family claudeModelFamily,
	authorized []string,
	live claudeLiveModelList,
) string {
	if !live.Obtained {
		return ""
	}
	verified := make([]string, 0, len(authorized))
	for _, alias := range authorized {
		if live.contains(alias) {
			verified = append(verified, alias)
		}
	}
	return newestAuthorizedFamilyAlias(family, verified)
}

// refreshClaudeManagedModelDocument rewrites the Claude Code model pins
// without a live-list check. It is kept for the pure per-kind tests; the
// command path calls refreshClaudeManagedModelDocumentWithLive with the live
// Anthropic list so candidate pins are verified before they are written.
func refreshClaudeManagedModelDocument(
	agent AgentConfig,
	doc map[string]interface{},
	accountModels []aiModelResponse,
	bindings []managedAgentModelBindingSummary,
	pinModelFamilies bool,
) (managedModelRefreshOutcome, error) {
	return refreshClaudeManagedModelDocumentWithLive(
		agent, doc, accountModels, bindings, claudeLiveModelList{}, pinModelFamilies,
	)
}

func refreshClaudeManagedModelDocumentWithLive(
	agent AgentConfig,
	doc map[string]interface{},
	accountModels []aiModelResponse,
	bindings []managedAgentModelBindingSummary,
	live claudeLiveModelList,
	pinModelFamilies bool,
) (managedModelRefreshOutcome, error) {
	return refreshClaudeManagedModelDocumentWithOptions(
		agent, doc, accountModels, bindings,
		claudeRefreshOptions{Live: live, PinModelFamilies: pinModelFamilies},
	)
}

// refreshClaudeManagedModelDocumentWithOptions rewrites the Claude Code
// model pins. Family pins are chosen from the aliases the agent is both
// authorized for and admitted to by its governance allowlist; a newer family
// release the agent cannot use yet produces a warning instead of a silent
// stale pin.
func refreshClaudeManagedModelDocumentWithOptions(
	agent AgentConfig,
	doc map[string]interface{},
	accountModels []aiModelResponse,
	bindings []managedAgentModelBindingSummary,
	options claudeRefreshOptions,
) (managedModelRefreshOutcome, error) {
	live := options.Live
	pinModelFamilies := options.PinModelFamilies
	fableBuiltin := options.FableBuiltinDefault
	env, ok := asObjectMap(doc["env"])
	if !ok {
		return managedModelRefreshOutcome{
			SkipReason: "no managed gateway env found in Claude Code settings; run 'preloop agents onboard' first",
		}, nil
	}
	token := resolveConfigSecret(env["ANTHROPIC_API_KEY"])
	if token == "" {
		token = resolveConfigSecret(env["ANTHROPIC_AUTH_TOKEN"])
	}
	baseURL := strings.TrimSuffix(
		strings.TrimRight(lookupString(env, "ANTHROPIC_BASE_URL"), "/"),
		"/anthropic",
	)
	if token == "" || baseURL == "" {
		return managedModelRefreshOutcome{
			SkipReason: "Claude Code is not routed through the Preloop gateway (no managed token/base URL); run 'preloop agents onboard' first",
		}, nil
	}

	authorized := authorizedGatewayModelAliases(accountModels, bindings)
	if len(authorized) == 0 {
		return managedModelRefreshOutcome{
			SkipReason: "no authorized gateway models found for this agent; check the account model catalog",
		}, nil
	}

	before := claudeManagedModelAliasesFromEnv(env)
	warnings := []string{}
	notes := []string{}
	catalogAuthorized := authorized
	if admitted := filterAliasesByAllowlist(authorized, options.Policy, accountModels); len(admitted) > 0 {
		authorized = admitted
	} else if len(options.Policy.Denied) > 0 {
		// The catalog holds models an administrator blocked by name.
		return managedModelRefreshOutcome{SkipReason: noPermittedModelsReason}, nil
	} else {
		// Never write an empty model config: when the allowlist admits none
		// of the authorized aliases, refresh from the catalog set and say so.
		warnings = append(warnings, fmt.Sprintf(
			"this agent's allowed models (%s) admit none of its authorized models; refreshing from the catalog, but gateway requests will be denied until the allowed models are updated in the Preloop console",
			formatAllowedModelsList(options.Policy.Allowed),
		))
	}

	// Resolve every family pin first, with live verification, so the
	// selection and the ANTHROPIC_DEFAULT_*_MODEL keys always agree. The
	// selected family's pin is what applyClaudeManagedGateway writes first
	// (and therefore wins inside its own family).
	familyPinBySelector := map[string]string{}
	familyAliases := make([]string, 0, len(claudeModelFamilies))
	for _, family := range claudeModelFamilies {
		alias, note := resolveClaudeFamilyPin(
			family, lookupString(env, family.envKey), authorized, live,
		)
		if note != "" && (pinModelFamilies || !claudeFamilyIsStockWith(family, fableBuiltin)) {
			notes = append(notes, note)
		}
		if pinModelFamilies || !claudeFamilyIsStockWith(family, fableBuiltin) {
			if warning := claudeNewerFamilyNotAdmittedWarning(
				family, alias, catalogAuthorized, options.Policy, live,
			); warning != "" {
				warnings = append(warnings, warning)
			}
		}
		if alias == "" {
			continue
		}
		familyPinBySelector[family.selector] = alias
		familyAliases = append(familyAliases, alias)
	}
	notices := []string{}

	// Detect the stock family pins this refresh is about to drop so the
	// operator gets a one-line explanation the first time; later flag-less
	// runs have nothing left to remove and stay quiet.
	removedStockPins := []string{}
	if !pinModelFamilies {
		for _, family := range claudeModelFamilies {
			if !claudeFamilyIsStockWith(family, fableBuiltin) {
				continue
			}
			if alias := strings.TrimSpace(lookupString(env, family.envKey)); alias != "" {
				removedStockPins = append(removedStockPins, family.envKey)
			}
		}
	}

	// Current selection: a family selector ("fable") stays a selector and
	// resolves through its verified family pin (stock Claude Code behavior);
	// a non-family alias is preserved verbatim while it remains authorized.
	currentSelection := lookupString(env, "ANTHROPIC_MODEL")
	if currentSelection == "" {
		currentSelection = lookupString(doc, "model")
	}
	if currentSelection == "" {
		currentSelection = normalizeGatewayModelAlias(lookupString(env, "ANTHROPIC_CUSTOM_MODEL_OPTION"))
	}
	modelAlias := ""
	if selector := claudeSelectionFromModelRef(currentSelection); selector != "" {
		modelAlias = familyPinBySelector[selector]
		if modelAlias == "" {
			modelAlias = defaultGatewayModelAlias(accountModels, authorized)
			warnings = append(warnings, fmt.Sprintf(
				"the pinned Claude model family %q has no authorized models anymore; falling back to the account default %s",
				selector, modelAlias,
			))
		}
	} else {
		pinned := normalizeGatewayModelAlias(currentSelection)
		if family, isFamily := claudeFamilyForAlias(pinned); isFamily {
			// A raw family alias (rather than a selector) in ANTHROPIC_MODEL:
			// treat it like the selector form so it upgrades within family.
			modelAlias = familyPinBySelector[family.selector]
		}
		pinned = currentGatewayAlias(pinned, accountModels, authorized)
		if modelAlias == "" && pinned != "" && aliasSet(authorized)[strings.ToLower(pinned)] {
			modelAlias = pinned
		}
		if modelAlias == "" {
			modelAlias = defaultGatewayModelAlias(accountModels, authorized)
			warnings = append(warnings, fmt.Sprintf(
				"the selected model %q is no longer authorized; falling back to the account default %s",
				pinned, modelAlias,
			))
		}
	}

	plan := managedMCPEnrollmentPlan{
		Agent:                     agent,
		ManagedDocument:           doc,
		ClaudeFableBuiltinDefault: fableBuiltin,
	}
	plan, err := applyClaudeManagedGateway(plan, baseURL, token, modelAlias, familyAliases, pinModelFamilies)
	if err != nil {
		return managedModelRefreshOutcome{}, err
	}

	afterEnv, _ := asObjectMap(plan.ManagedDocument["env"])
	actualRemovedPins := removedStockPins[:0]
	for _, key := range removedStockPins {
		if lookupString(afterEnv, key) == "" {
			actualRemovedPins = append(actualRemovedPins, key)
		}
	}
	removedStockPins = actualRemovedPins
	if len(removedStockPins) > 0 {
		notices = append(notices, fmt.Sprintf(
			"Removed the managed stock Claude Code family pins (%s); Claude Code now follows its own defaults. With gateway autoregistration enabled, newer releases of allowed Claude families work on first use.",
			strings.Join(removedStockPins, ", "),
		))
	}

	after := claudeManagedModelAliasesFromEnv(afterEnv)
	selected := modelAlias
	if selector, _ := claudePinnedModelSelection(modelAlias); selector != "" {
		selected = fmt.Sprintf("%s -> %s", selector, modelAlias)
	}
	return managedModelRefreshOutcome{
		Doc:      plan.ManagedDocument,
		Before:   before,
		After:    after,
		Selected: selected,
		Warnings: warnings,
		Notes:    notes,
		Notices:  notices,
	}, nil
}

// syncClaudeFamilyCatalogForRefresh pulls newly released Anthropic family
// models into the account catalog and binds them to this agent, reusing the
// exact resolution + import machinery onboarding uses
// (resolveClaudeSelectionGatewayModelAlias / ensureClaudeFamilyAIModel /
// syncManagedAgentModelBindings). It is what lets a refresh pick up a model
// the account has never seen (e.g. a new fable release) for subscription
// OAuth accounts where server-side provider discovery is impossible.
//
// Best effort by design: any failure leaves the catalog as-is and the local
// rewrite proceeds against the current authorized set.
func syncClaudeFamilyCatalogForRefresh(
	client *api.Client,
	agent AgentConfig,
	doc map[string]interface{},
	accountModels []aiModelResponse,
	bindings []managedAgentModelBindingSummary,
	live claudeLiveModelList,
	output io.Writer,
) ([]aiModelResponse, []managedAgentModelBindingSummary) {
	if output == nil {
		output = io.Discard
	}
	env, _ := asObjectMap(doc["env"])
	baseURL := strings.TrimSuffix(
		strings.TrimRight(lookupString(env, "ANTHROPIC_BASE_URL"), "/"),
		"/anthropic",
	)
	if baseURL == "" {
		return accountModels, bindings
	}

	managedAgent, err := getManagedAgentForDiscovered(client, agent)
	if err != nil || managedAgent == nil {
		fmt.Fprintf(output, "  Note: could not resolve the managed agent record; refreshing from the current catalog only.\n") //nolint:errcheck
		return accountModels, bindings
	}

	primary := findClaudeRefreshPrimaryModel(accountModels, bindings)
	if primary == nil ||
		!strings.EqualFold(strings.TrimSpace(primary.ProviderName), "anthropic") ||
		strings.TrimSpace(primary.CredentialsSecretID) == "" {
		// Without an Anthropic primary model carrying a shareable credential
		// secret, new family rows would be credential-less; skip the import.
		return accountModels, bindings
	}

	gatewayURL := strings.TrimRight(baseURL, "/") + openClawGatewayPath
	knownAliases := map[string]bool{}
	modelsByAlias := map[string]*aiModelResponse{}
	for i := range accountModels {
		alias := strings.ToLower(normalizeGatewayModelAlias(gatewayAliasForAIModel(accountModels[i])))
		if alias == "" {
			continue
		}
		knownAliases[alias] = true
		modelsByAlias[alias] = &accountModels[i]
	}
	boundModelIDs := map[string]bool{}
	for _, binding := range bindings {
		boundModelIDs[strings.TrimSpace(binding.AIModelID)] = true
	}

	newBindings := make([]managedAgentModelBindingSyncItem, 0)
	for _, family := range claudeModelFamilies {
		// Same resolution chain onboarding uses: agent bindings, account
		// catalog, the live Anthropic models API, then the built-in GA table.
		resolved := claudeRefreshFamilyTargetAlias(family, accountModels, bindings, live)
		if resolved == "" {
			continue
		}
		key := strings.ToLower(resolved)
		target := modelsByAlias[key]
		if target == nil {
			identifier := resolved
			if _, tail, found := strings.Cut(resolved, "/"); found && strings.TrimSpace(tail) != "" {
				identifier = strings.TrimSpace(tail)
			}
			siblingUpstream := &managedGatewayUpstream{
				SourceAgent:       "claude-code-refresh",
				ProviderName:      "anthropic",
				ModelIdentifier:   identifier,
				APIEndpoint:       primary.APIEndpoint,
				ManagedModelAlias: resolved,
			}
			created, createErr := ensureClaudeFamilyAIModel(
				client, accountModels, managedAgent, agent, siblingUpstream, primary, gatewayURL,
			)
			if createErr != nil || created == nil {
				if createErr != nil {
					fmt.Fprintf(output, "  Note: could not import %s into the account catalog: %v\n", resolved, createErr) //nolint:errcheck
				}
				continue
			}
			accountModels = append(accountModels, *created)
			target = &accountModels[len(accountModels)-1]
			modelsByAlias[key] = target
			knownAliases[key] = true
			fmt.Fprintf(output, "  Imported %s into the account catalog.\n", resolved) //nolint:errcheck
		}
		// Principal-bound OAuth rows need a binding for this agent before the
		// gateway authorizes them. Only bind rows sharing the primary model's
		// credential lineage: the agent already holds that credential, so
		// this mirrors onboarding's sibling-family semantics instead of
		// widening access.
		if isPrincipalBoundOAuthCredentialType(target.CredentialType) &&
			!boundModelIDs[target.ID] &&
			strings.TrimSpace(target.CredentialsSecretID) == strings.TrimSpace(primary.CredentialsSecretID) {
			newBindings = append(newBindings, managedAgentModelBindingSyncItem{
				AIModelID:    target.ID,
				BindingType:  "configured",
				ConfigKey:    claudeFamilyBindingConfigKey(family),
				GatewayAlias: resolved,
				IsPrimary:    false,
				Status:       "gateway_ready",
			})
			boundModelIDs[target.ID] = true
		}
	}

	if len(newBindings) > 0 {
		// The bindings endpoint replaces the full set, so resend the existing
		// bindings alongside the new ones.
		full := make([]managedAgentModelBindingSyncItem, 0, len(bindings)+len(newBindings))
		for _, binding := range bindings {
			full = append(full, managedAgentModelBindingSyncItem{
				AIModelID:    binding.AIModelID,
				BindingType:  binding.BindingType,
				ConfigKey:    binding.ConfigKey,
				GatewayAlias: binding.GatewayAlias,
				IsPrimary:    binding.IsPrimary,
				Status:       binding.Status,
			})
		}
		full = append(full, newBindings...)
		updated, syncErr := syncManagedAgentModelBindings(client, managedAgent.ID, full)
		if syncErr != nil {
			fmt.Fprintf(output, "  Note: could not bind newly imported models to this agent: %v\n", syncErr) //nolint:errcheck
		} else if updated != nil {
			bindings = updated
		}
	}
	return accountModels, bindings
}

// claudeRefreshFamilyTargetAlias resolves the alias refresh should import and
// bind for one Claude family.
//
// resolveClaudeSelectionGatewayModelAlias is catalog-first: it only consults
// the live Anthropic list when the catalog and bindings hold no row for the
// family. Once an older release (claude-fable-5-1) was in the catalog, a new
// release (claude-fable-5-2) was therefore never imported. A strictly newer id
// from the live list, fetched once per refresh with the local Anthropic
// credential, now wins over the catalog's newest row.
func claudeRefreshFamilyTargetAlias(
	family claudeModelFamily,
	accountModels []aiModelResponse,
	bindings []managedAgentModelBindingSummary,
	live claudeLiveModelList,
) string {
	resolved := normalizeGatewayModelAlias(
		resolveClaudeSelectionGatewayModelAlias(family.selector, accountModels, bindings),
	)
	if newer := newestFamilyAliasInLiveList(family, live); claudeFamilyAliasIsNewer(newer, resolved) {
		return newer
	}
	return resolved
}

// findClaudeRefreshPrimaryModel picks the account model whose credential new
// family rows should share: the agent's primary binding when present,
// otherwise the newest bound Anthropic model.
func findClaudeRefreshPrimaryModel(
	accountModels []aiModelResponse,
	bindings []managedAgentModelBindingSummary,
) *aiModelResponse {
	modelsByID := make(map[string]*aiModelResponse, len(accountModels))
	for i := range accountModels {
		modelsByID[strings.TrimSpace(accountModels[i].ID)] = &accountModels[i]
	}
	var fallback *aiModelResponse
	for _, binding := range bindings {
		model := modelsByID[strings.TrimSpace(binding.AIModelID)]
		if model == nil || !strings.EqualFold(strings.TrimSpace(model.ProviderName), "anthropic") {
			continue
		}
		if binding.IsPrimary {
			return model
		}
		if fallback == nil {
			fallback = model
		}
	}
	return fallback
}

// fetchManagedAgentModelBindingsForRefresh loads this agent's explicit model
// bindings, which gate principal-bound OAuth models. Best effort: without a
// server-side managed agent record the refresh proceeds with API-key /
// ambient models only (the gateway would enforce the same subset).
func fetchManagedAgentModelBindingsForRefresh(
	client *api.Client,
	agent AgentConfig,
	output io.Writer,
) []managedAgentModelBindingSummary {
	if client == nil {
		return nil
	}
	if output == nil {
		output = io.Discard
	}
	managedAgent, err := getManagedAgentForDiscovered(client, agent)
	if err != nil || managedAgent == nil {
		return nil
	}
	var bindings []managedAgentModelBindingSummary
	if err := client.Get(api.RESTPrefix+"/agents/"+managedAgent.ID+"/model-bindings", &bindings); err != nil {
		fmt.Fprintf(output, "  Note: could not list model bindings for this agent: %v\n", err) //nolint:errcheck
		return nil
	}
	return bindings
}

// ---------------------------------------------------------------------------
// OpenCode
// ---------------------------------------------------------------------------

func refreshOpenCodeManagedModelDocument(
	agent AgentConfig,
	doc map[string]interface{},
	accountModels []aiModelResponse,
	bindings []managedAgentModelBindingSummary,
) (managedModelRefreshOutcome, error) {
	providers, _ := asObjectMap(doc["provider"])
	preloopProvider, _ := asObjectMap(providers["preloop"])
	if preloopProvider == nil {
		return managedModelRefreshOutcome{
			SkipReason: "no managed Preloop provider found in the OpenCode config; run 'preloop agents onboard' first",
		}, nil
	}
	options, _ := asObjectMap(preloopProvider["options"])
	token := resolveConfigSecret(options["apiKey"])
	baseURL := strings.TrimSuffix(
		strings.TrimRight(lookupString(options, "baseURL"), "/"),
		openClawGatewayPath,
	)
	if token == "" || baseURL == "" {
		return managedModelRefreshOutcome{
			SkipReason: "the managed Preloop provider carries no token/base URL; run 'preloop agents onboard' first",
		}, nil
	}

	authorized := authorizedGatewayModelAliases(accountModels, bindings)
	if len(authorized) == 0 {
		return managedModelRefreshOutcome{
			SkipReason: "no authorized gateway models found for this agent; check the account model catalog",
		}, nil
	}

	before := []string{}
	if models, ok := asObjectMap(preloopProvider["models"]); ok {
		for alias := range models {
			before = append(before, normalizeGatewayModelAlias(alias))
		}
		sort.Strings(before)
	}

	warnings := []string{}
	selected := currentGatewayAlias(lookupString(doc, "model"), accountModels, authorized)
	if selected == "" || !aliasSet(authorized)[strings.ToLower(selected)] {
		fallback := defaultGatewayModelAlias(accountModels, authorized)
		if selected != "" {
			warnings = append(warnings, fmt.Sprintf(
				"the selected model %q is no longer authorized; falling back to the account default %s",
				selected, fallback,
			))
		}
		selected = fallback
	}

	extras := make([]string, 0, len(authorized))
	for _, alias := range authorized {
		if !strings.EqualFold(alias, selected) {
			extras = append(extras, alias)
		}
	}

	plan := managedMCPEnrollmentPlan{Agent: agent, ManagedDocument: doc}
	plan, err := applyOpenCodeManagedGateway(plan, baseURL, token, selected, extras)
	if err != nil {
		return managedModelRefreshOutcome{}, err
	}

	after := []string{}
	if refreshedProviders, ok := asObjectMap(plan.ManagedDocument["provider"]); ok {
		if refreshedPreloop, ok := asObjectMap(refreshedProviders["preloop"]); ok {
			if models, ok := asObjectMap(refreshedPreloop["models"]); ok {
				for alias := range models {
					after = append(after, normalizeGatewayModelAlias(alias))
				}
				sort.Strings(after)
			}
		}
	}
	return managedModelRefreshOutcome{
		Doc:      plan.ManagedDocument,
		Before:   before,
		After:    after,
		Selected: selected,
		Warnings: warnings,
	}, nil
}

// ---------------------------------------------------------------------------
// OpenClaw
// ---------------------------------------------------------------------------

func refreshOpenClawManagedModelDocument(
	agent AgentConfig,
	doc map[string]interface{},
	accountModels []aiModelResponse,
	bindings []managedAgentModelBindingSummary,
) (managedModelRefreshOutcome, error) {
	providers, _ := asObjectMap(lookupValue(doc, "models", "providers"))
	preloopProvider, _ := asObjectMap(providers[openClawManagedProviderID])
	if preloopProvider == nil {
		return managedModelRefreshOutcome{
			SkipReason: "no managed Preloop provider found in the OpenClaw config; run 'preloop agents onboard' first",
		}, nil
	}
	token := resolveConfigSecret(preloopProvider["apiKey"])
	gatewayURL := lookupString(preloopProvider, "baseUrl")
	gatewayAPI := lookupString(preloopProvider, "api")
	if token == "" || gatewayURL == "" {
		return managedModelRefreshOutcome{
			SkipReason: "the managed Preloop provider carries no token/base URL; run 'preloop agents onboard' first",
		}, nil
	}

	authorized := authorizedGatewayModelAliases(accountModels, bindings)
	if len(authorized) == 0 {
		return managedModelRefreshOutcome{
			SkipReason: "no authorized gateway models found for this agent; check the account model catalog",
		}, nil
	}
	authorizedSet := aliasSet(authorized)

	before := []string{}
	keptEntries := map[string]map[string]interface{}{}
	if rawModels, ok := preloopProvider["models"].([]interface{}); ok {
		for _, raw := range rawModels {
			entry, ok := asObjectMap(raw)
			if !ok {
				continue
			}
			alias := normalizeGatewayModelAlias(lookupString(entry, "id"))
			if alias == "" {
				continue
			}
			before = append(before, alias)
			keptEntries[strings.ToLower(alias)] = entry
			if current := currentGatewayAlias(alias, accountModels, authorized); keptEntries[strings.ToLower(current)] == nil {
				// The same model under its new name. Its settings stay; a label
				// that only repeated the old name does not.
				renamed := maps.Clone(entry)
				if normalizeGatewayModelAlias(lookupString(entry, "name")) == alias {
					delete(renamed, "name")
				}
				keptEntries[strings.ToLower(current)] = renamed
			}
		}
	}
	sort.Strings(before)

	// Rebuild the provider models array from the authorized list, preserving
	// each still-authorized entry's catalog fields (context windows, compat
	// flags, ...) and appending plain entries for newly authorized aliases.
	configured := make([]openClawConfiguredModel, 0, len(authorized))
	for _, alias := range authorized {
		configuredModel := openClawConfiguredModel{ModelAlias: alias}
		if entry, ok := keptEntries[strings.ToLower(alias)]; ok {
			configuredModel.ModelCatalog = entry
		}
		configured = append(configured, configuredModel)
	}
	providers[openClawManagedProviderID] = buildOpenClawManagedProvider(
		configured, gatewayURL, gatewayAPI, token,
	)

	// Repoint agent selectors that reference a no-longer-authorized managed
	// model at the fallback alias.
	warnings := []string{}
	fallback := defaultGatewayModelAlias(accountModels, authorized)
	rewriteMap := map[string]string{}
	selected := ""
	for _, configuredModel := range extractOpenClawConfiguredModels(doc) {
		ref := strings.TrimSpace(configuredModel.ModelRef)
		if !strings.HasPrefix(strings.ToLower(ref), openClawManagedProviderID+"/") {
			continue
		}
		alias := normalizeGatewayModelAlias(ref)
		if authorizedSet[strings.ToLower(alias)] {
			if configuredModel.IsPrimary && selected == "" {
				selected = alias
			}
			continue
		}
		if current := currentGatewayAlias(alias, accountModels, authorized); current != alias {
			rewriteMap[ref] = openClawManagedProviderID + "/" + current
			if configuredModel.IsPrimary && selected == "" {
				selected = current
			}
			continue
		}
		rewriteMap[ref] = openClawManagedProviderID + "/" + fallback
		warnings = append(warnings, fmt.Sprintf(
			"the selector %s referenced %q, which is no longer authorized; repointed to the account default %s",
			configuredModel.ConfigKey, alias, fallback,
		))
		if configuredModel.IsPrimary && selected == "" {
			selected = fallback
		}
	}
	if len(rewriteMap) > 0 {
		rewriteOpenClawModelTargets(doc, rewriteMap)
	}

	after := append([]string{}, authorized...)
	return managedModelRefreshOutcome{
		Doc:      doc,
		Before:   before,
		After:    after,
		Selected: selected,
		Warnings: warnings,
	}, nil
}

// ---------------------------------------------------------------------------
// Gemini CLI / Hermes (single-model pins)
// ---------------------------------------------------------------------------

func refreshGeminiManagedModelDocument(
	agent AgentConfig,
	doc map[string]interface{},
	accountModels []aiModelResponse,
	bindings []managedAgentModelBindingSummary,
) (managedModelRefreshOutcome, error) {
	token := resolveConfigSecret(doc["apiKey"])
	baseURL := strings.TrimSuffix(
		strings.TrimRight(lookupString(doc, "baseUrl"), "/"),
		"/gemini",
	)
	if token == "" || baseURL == "" {
		return managedModelRefreshOutcome{
			SkipReason: "Gemini CLI is not routed through the Preloop gateway; run 'preloop agents onboard' first",
		}, nil
	}
	current := normalizeGatewayModelAlias(
		normalizeGeminiGatewayModelAlias(lookupString(doc, "model", "name")),
	)
	return refreshSinglePinnedModelDocument(
		agent, doc, accountModels, bindings, current,
		func(plan managedMCPEnrollmentPlan, alias string) (managedMCPEnrollmentPlan, error) {
			return applyGeminiManagedGateway(plan, baseURL, token, alias)
		},
	)
}

func refreshHermesManagedModelDocument(
	agent AgentConfig,
	doc map[string]interface{},
	accountModels []aiModelResponse,
	bindings []managedAgentModelBindingSummary,
) (managedModelRefreshOutcome, error) {
	model, _ := asObjectMap(doc["model"])
	if model == nil {
		return managedModelRefreshOutcome{
			SkipReason: "no managed model block found in the Hermes config; run 'preloop agents onboard' first",
		}, nil
	}
	token := resolveConfigSecret(model["api_key"])
	baseURL := strings.TrimSuffix(
		strings.TrimRight(lookupString(model, "base_url"), "/"),
		hermesGatewayPath,
	)
	if token == "" || baseURL == "" {
		return managedModelRefreshOutcome{
			SkipReason: "Hermes is not routed through the Preloop gateway; run 'preloop agents onboard' first",
		}, nil
	}
	current := normalizeGatewayModelAlias(lookupString(model, "default"))
	return refreshSinglePinnedModelDocument(
		agent, doc, accountModels, bindings, current,
		func(plan managedMCPEnrollmentPlan, alias string) (managedMCPEnrollmentPlan, error) {
			return applyHermesManagedGateway(plan, baseURL, token, alias)
		},
	)
}

// refreshSinglePinnedModelDocument handles agent kinds whose managed config
// pins exactly one model: the pin is preserved while authorized and falls
// back to the account default otherwise.
func refreshSinglePinnedModelDocument(
	agent AgentConfig,
	doc map[string]interface{},
	accountModels []aiModelResponse,
	bindings []managedAgentModelBindingSummary,
	current string,
	apply func(managedMCPEnrollmentPlan, string) (managedMCPEnrollmentPlan, error),
) (managedModelRefreshOutcome, error) {
	authorized := authorizedGatewayModelAliases(accountModels, bindings)
	if len(authorized) == 0 {
		return managedModelRefreshOutcome{
			SkipReason: "no authorized gateway models found for this agent; check the account model catalog",
		}, nil
	}
	warnings := []string{}
	selected := currentGatewayAlias(current, accountModels, authorized)
	if selected == "" || !aliasSet(authorized)[strings.ToLower(selected)] {
		fallback := defaultGatewayModelAlias(accountModels, authorized)
		if selected != "" {
			warnings = append(warnings, fmt.Sprintf(
				"the selected model %q is no longer authorized; falling back to the account default %s",
				selected, fallback,
			))
		}
		selected = fallback
	}
	if extra := len(authorized) - 1; extra > 0 {
		warnings = append(warnings, fmt.Sprintf(
			"%s pins a single model; %d other authorized model(s) remain reachable by editing the pinned model",
			resolveAgentDisplayName(agent), extra,
		))
	}

	plan := managedMCPEnrollmentPlan{Agent: agent, ManagedDocument: doc}
	plan, err := apply(plan, selected)
	if err != nil {
		return managedModelRefreshOutcome{}, err
	}
	before := []string{}
	if current != "" {
		before = append(before, current)
	}
	return managedModelRefreshOutcome{
		Doc:      plan.ManagedDocument,
		Before:   before,
		After:    []string{selected},
		Selected: selected,
		Warnings: warnings,
	}, nil
}

// ---------------------------------------------------------------------------
// Local state + staleness hint
// ---------------------------------------------------------------------------

// updateLocalEnrollmentManagedSnapshot refreshes the sanitized managed-config
// snapshot in the local enrollment state so `preloop agents status` reflects
// the rewrite, and records the effective Claude Code family-pinning choice so a
// later flag-less refresh keeps it. The pre-onboarding backup (what `restore`
// replays) is left untouched on purpose.
func updateLocalEnrollmentManagedSnapshot(agent AgentConfig, doc map[string]interface{}, pinModelFamilies bool, snapshot configSnapshot) error {
	state, err := loadLocalEnrollmentState(agent)
	if err != nil {
		return err
	}
	if len(state.ConfigWriteFiles) > 0 {
		writes, err := snapshot.writes()
		if err != nil {
			return err
		}
		if len(writes) > 0 {
			if err := storeConfigWrites(state, writes); err != nil {
				return err
			}
		}
	}
	sanitized, err := deepCopyMap(doc)
	if err != nil {
		return err
	}
	sanitizeConfigSnapshot(sanitized)
	state.ManagedConfig = sanitized
	state.AppliedAt = time.Now().UTC()
	if isClaudeCodeAgent(agent) {
		state.PinModelFamilies = pinModelFamilies
	}
	return saveLocalEnrollmentState(state)
}

// staleModelCatalogHint suggests `preloop models sync` when the account's
// Anthropic catalog looks older than the CLI's built-in table of
// currently-GA models: a cheap, offline-safe signal that a newly released
// provider model has not entered the catalog yet.
func staleModelCatalogHint(accountModels []aiModelResponse) string {
	hasAnthropic := false
	newestByFamily := map[string][]int{}
	for i := range accountModels {
		if !strings.EqualFold(strings.TrimSpace(accountModels[i].ProviderName), "anthropic") {
			continue
		}
		hasAnthropic = true
		alias := normalizeGatewayModelAlias(gatewayAliasForAIModel(accountModels[i]))
		family, ok := claudeFamilyForAlias(alias)
		if !ok {
			continue
		}
		key := modelVersionSortKey(alias)
		if best, exists := newestByFamily[family.selector]; !exists || compareVersionSortKeys(key, best) > 0 {
			newestByFamily[family.selector] = key
		}
	}
	if !hasAnthropic {
		return ""
	}
	for selector, newest := range newestByFamily {
		fallbackAlias := claudeSelectionFallbackModelAlias(selector)
		if fallbackAlias == "" {
			continue
		}
		if compareVersionSortKeys(newest, modelVersionSortKey(fallbackAlias)) < 0 {
			return "Hint: the account model catalog looks older than the current provider releases; " +
				"run 'preloop models sync --provider anthropic' to pull newly released models into the catalog."
		}
	}
	return ""
}
