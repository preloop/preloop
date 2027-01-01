package cmd

// One onboarding run: gather everything first, show it once, take one
// confirmation, then apply. `preloop agents onboard` (with or without an
// agent, --agents, --all) and the offer at the end of `agents discover` all
// go through here.

import (
	"bufio"
	"bytes"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"strconv"
	"strings"
	"text/tabwriter"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/config"
)

const (
	disclosureExtensionReport = "extension_report"
	disclosureRunnerService   = "runner_service"

	discoveryReportDocsURL = "https://docs.preloop.ai/guide/agent-discovery-reporting/"
	machineStepName        = "machine"

	// noTerminalOnboardingError is the error onboarding has always returned
	// without a terminal and without --yes or PRELOOP_CONFIRM.
	noTerminalOnboardingError = "onboarding requires a terminal; run 'preloop agents onboard' interactively or pass --yes to accept defaults unattended"
)

// onboardRun is the state of one run.
type onboardRun struct {
	// troubleshootingShown is set once the troubleshooting link is printed.
	troubleshootingShown bool
	client               *api.Client
	baseURL              string
	// discovered is every agent found; candidates are the ones this run may
	// set up, in the order they are shown.
	discovered []AgentConfig
	candidates []AgentConfig
	configOnly []AgentConfig
	base       managedEnrollmentOptions
	sel        onboardSelection
	input      *bufio.Reader
	output     io.Writer
	renderer   *plainRenderer
	caps       termCaps
	// autoApprove is --yes or PRELOOP_CONFIRM: no question is asked.
	autoApprove bool
	// single marks a run the person aimed at one agent by name: it keeps
	// the single-agent exit statuses (3 while a manual step is waiting).
	single           bool
	namedSelection   bool
	needsAgentChoice bool

	identity        string
	managed         []managedAgentSummary
	runnerPolicy    *runnerPolicy
	runnerInstalled bool
	approvalRoutes  map[string]string
	inventory       preparedDiscoveryReport
	inventoryReady  bool
	inventoryErr    error
	// projectRoots are the project roots the review offers; see
	// onboard_projects.go.
	projectRoots      []string
	projectRootsReady bool

	// Seams for tests.
	planAgent     func(agent AgentConfig, opts managedEnrollmentOptions) (*enrollmentPlanState, error)
	applyAgent    func(state *enrollmentPlanState, ui *enrollmentUI) error
	prepareReport func() (preparedDiscoveryReport, error)
	sendReport    func(w io.Writer) (discoveryReportSummary, error)
	// findProjectRoots lists unscanned project roots; saveProjects keeps
	// the included ones for later reports.
	findProjectRoots func(projects []string) []string
	saveProjects     func(paths []string) error
	setupRunner      func() error
	probeAgents      func(agents []AgentConfig, w io.Writer) []deferredLiveValidationResult
}

// runnerConsentForOnboarding resolves the flow-run choice a runner installed
// from the review gets without asking: the flag, else what is already
// stored, else "ask_me" (the runner asks before every flow run). A choice
// managed by the organisation is left alone.
func runnerConsentForOnboarding(chosen string) string {
	if chosen = strings.TrimSpace(chosen); chosen != "" {
		return chosen
	}
	stored, managed, err := config.RunnerFlowExecutionConsent()
	if err != nil || managed {
		return ""
	}
	if stored != "" {
		return stored
	}
	return "ask_me"
}

// onboardAgentID is the identifier an agent has in --agents.
func onboardAgentID(agent AgentConfig) string {
	return slugifyAgentName(agent.Name)
}

func newOnboardRun(
	client *api.Client,
	baseURL string,
	discovered []AgentConfig,
	base managedEnrollmentOptions,
	sel onboardSelection,
	input *bufio.Reader,
	output io.Writer,
) *onboardRun {
	caps := detectTermCaps(output, sel.Plain)
	run := &onboardRun{
		client:      client,
		baseURL:     baseURL,
		discovered:  discovered,
		base:        base,
		sel:         sel,
		input:       input,
		output:      output,
		caps:        caps,
		renderer:    newPlainRenderer(caps),
		autoApprove: base.AutoApprove || nonInteractiveAutoConfirm(),
	}
	run.planAgent = func(agent AgentConfig, opts managedEnrollmentOptions) (*enrollmentPlanState, error) {
		return planManagedEnrollment(client, baseURL, agent, opts, input, output)
	}
	run.applyAgent = func(state *enrollmentPlanState, ui *enrollmentUI) error {
		return applyManagedEnrollment(state, input, ui)
	}
	run.prepareReport = func() (preparedDiscoveryReport, error) {
		return prepareDiscoveryReport(client, "", true, run.reportProjects()...)
	}
	run.findProjectRoots = func(projects []string) []string { return unscannedProjectRoots(projects) }
	run.saveProjects = saveDiscoveryProjects
	run.sendReport = func(w io.Writer) (discoveryReportSummary, error) {
		return run.inventory.send(client, w)
	}
	run.setupRunner = func() error {
		// The review was the question. The runner's own questions (whether
		// it asks before a flow run, whether to register local models) are
		// not asked here: the first has a flag and a safe default, the
		// second is left to `preloop runner models --register`.
		noTerminal := false
		return performRunnerSetup(runnerSetupRequest{
			Out:      output,
			In:       input,
			Yes:      true,
			Consent:  runnerConsentForOnboarding(run.sel.RunnerConsent),
			Policy:   run.runnerPolicy,
			Instance: baseURL,
			TTY:      &noTerminal,
			Env:      runnerSetupEnv{OnDemand: true, Force: true},
		})
	}
	run.probeAgents = func(agents []AgentConfig, w io.Writer) []deferredLiveValidationResult {
		return runDeferredLiveValidationsParallel(client, agents, w)
	}
	return run
}

// approvalRoute describes the effective workflow for this agent. New agents
// inherit the account route until they have an enrollment of their own.
func (r *onboardRun) approvalRoute(agent AgentConfig) string {
	id := ""
	if item := findManagedAgentForDiscovered(r.managed, agent); item != nil {
		id = item.ID
	}
	if line, ok := r.approvalRoutes[id]; ok {
		return line
	}
	path := api.RESTPrefix + "/account/approval-readiness"
	base := strings.TrimRight(r.baseURL, "/")
	settings := base + "/console/agents"
	if id != "" {
		path += "?agent_id=" + url.QueryEscape(id)
		settings += "/" + url.PathEscape(id) + "?tab=tools"
	}
	var route struct {
		Enforced     *bool    `json:"enforced"`
		Destinations []string `json:"destinations"`
		External     bool     `json:"external"`
		AIFallback   string   `json:"ai_fallback"`
	}
	line := "Approval readiness could not be checked. Review Tools & governance in " + settings + "."
	if r.client != nil && r.client.IsAuthenticated() && r.client.Get(path, &route) == nil && route.Enforced != nil {
		switch {
		case !*route.Enforced:
			line = "Native approvals are set to Off: auto-approve (recorded). Explicit approval rules still apply."
		case route.External:
			line = "The external approval service decides requests. "
			if len(route.Destinations) == 0 {
				line += "No external destination is configured. Configure the workflow before enabling hooks."
			} else {
				line += "Destination: " + strings.Join(route.Destinations, ", ") + "."
			}
		case route.AIFallback != "" && route.AIFallback != "escalate":
			line = "The AI workflow decides requests. Its fallback is " + route.AIFallback + "."
		case len(route.Destinations) > 0:
			line = "Approvals are on: each native tool call waits for a person at " + base + "/console/approvals. Notifications go to " + strings.Join(route.Destinations, ", ") + "."
		default:
			line = "Approvals are on: each native tool call waits for a person at " + base + "/console/approvals. No notification destination is configured: set one up at " + base + "/console/settings/notification-preferences or select Off: auto-approve (recorded) under the agent's Tools & governance at " + settings + " after enrollment."
		}
	}
	if r.approvalRoutes == nil {
		r.approvalRoutes = make(map[string]string)
	}
	r.approvalRoutes[id] = line
	return line
}

func (r *onboardRun) interactive() bool {
	return stdinIsTerminal() && !r.autoApprove
}

// gather reads what the review needs beyond the agents themselves: who is
// signed in, which agents the account already manages, the runner policy.
// Every lookup is best effort: a failure leaves a field empty.
func (r *onboardRun) gather() {
	if r.client == nil || !r.client.IsAuthenticated() {
		return
	}
	var user UserInfo
	if err := fetchUserInfo(r.client, &user); err == nil {
		r.identity = firstNonEmptyString(user.Email, user.Username, user.Name, user.FullName)
		r.runnerPolicy = user.RunnerPolicy
	}
	r.managed, _ = listManagedAgents(r.client)
	r.runnerInstalled = runnerServiceInstalled()
}

// selectCandidates applies --agents, a positional name and the tier order.
func (r *onboardRun) selectCandidates(named []string) error {
	candidates := selectOnboardingRunCandidatesWith(r.managed, r.discovered, onboardingRefreshReasons)
	r.namedSelection = len(named) > 0
	r.needsAgentChoice = false
	if r.namedSelection {
		var chosen []AgentConfig
		seen := map[string]bool{}
		for _, name := range named {
			agent, err := findDiscoveredAgent(candidates, name)
			if err != nil {
				return err
			}
			key := agent.Name + "\x00" + agent.ConfigPath
			if seen[key] {
				continue
			}
			seen[key] = true
			chosen = append(chosen, agent)
		}
		r.candidates = chosen
		r.single = len(chosen) == 1
	} else {
		// Select only confirmed installs by default. Other agents can be named.
		r.candidates, r.configOnly = splitRuntimeMissingCandidates(candidates)
		r.needsAgentChoice = !r.sel.All && len(r.candidates) > 0
		if r.sel.All && r.sel.controlChosen && r.sel.AgentControl {
			// An explicit bulk refresh can repair control for known installations,
			// even when discovery cannot verify the executable in this shell.
			var remaining []AgentConfig
			for _, agent := range r.configOnly {
				if agent.IsOnboarded && supportsAgentControlChannel(agent) && agentControlNeedsOnboardingRefresh(agent) {
					r.candidates = append(r.candidates, agent)
				} else {
					remaining = append(remaining, agent)
				}
			}
			r.configOnly = remaining
		}
	}
	if strings.TrimSpace(r.sel.Name) != "" && len(r.candidates) != 1 {
		return fmt.Errorf("--name sets the display name of one agent, and this run covers %d; choose one with --agents <id>", len(r.candidates))
	}

	return nil
}

func (r *onboardRun) selected() []AgentConfig {
	var selected []AgentConfig
	for _, agent := range r.candidates {
		if r.sel.excluded[onboardAgentID(agent)] {
			continue
		}
		selected = append(selected, agent)
	}
	return selected
}

func (r *onboardRun) optionsFor(agent AgentConfig) managedEnrollmentOptions {
	opts := r.base
	opts.Client = r.client
	opts.Input = r.input
	opts.Output = r.output
	opts.AutoApprove = r.autoApprove
	// The review is the only question: planning asks nothing.
	opts.SkipConfirmation = true
	opts.AgentPrepared = true
	opts.Explain = r.sel.Explain
	opts.NoModelRouting = !r.sel.ModelRouting
	opts.ImportMCPServers = r.sel.ImportMCPServers
	opts.NoAgentControl = !r.sel.AgentControl
	opts.Approvals = r.sel.Approvals != nil && *r.sel.Approvals
	opts.RemoveApprovals = r.sel.RemoveApprovals
	opts.NoUsageHooks = opts.NoUsageHooks || (!r.sel.Full && !opts.Approvals)
	opts.Level = r.sel.level()
	if r.sel.Full {
		// Record the concrete local setup using levels older clients understand.
		opts.Level = "spend"
		if opts.NoModelRouting || supportLevelForAgent(agent) != agentSupportLevelFull {
			opts.Level = "native"
			opts.NoModelRouting = true
		}
	}
	opts.PreferredModel = strings.TrimSpace(r.sel.Model)

	if r.sel.ModelRouting && r.sel.withoutModel[onboardAgentID(agent)] {
		opts.NoModelRouting = true
		opts.Level = "native"
		if !opts.Approvals && !r.sel.Full {
			opts.Level = "tools"
		}
	}
	if opts.NoModelRouting {
		opts.PreferredModel = ""
	}
	return opts
}

func (r *onboardRun) namedAgent(agent AgentConfig) AgentConfig {
	agent = normalizeDiscoveredAgent(agent)
	if name := strings.TrimSpace(r.sel.Name); len(r.candidates) == 1 && name != "" {
		agent.DisplayName = name
		agent.explicitDisplayName = true
	}
	return agent
}

// reportEnabled reports whether the run sends the extension report.
func (r *onboardRun) reportEnabled() bool {
	return r.sel.ReportExtensions && !r.base.DryRun && r.inventoryErr == nil
}

// runnerState is whether the runner row is shown and what it says.
func (r *onboardRun) runnerState() capabilityState {
	switch {
	case r.runnerInstalled:
		return capabilityStateUnavailable
	case r.runnerPolicy.requirement() == "forbidden":
		return capabilityStateUnavailable
	case r.runnerPolicy.requirement() == "required":
		return capabilityStateLocked
	case r.sel.runnerEnabled():
		return capabilityStateOn
	}
	return capabilityStateOff
}

func onOff(on bool) string {
	if on {
		return "on"
	}
	return "off"
}

func (p preparedDiscoveryReport) disclosure() disclosure {
	summary := p.summary()
	text := "text of 0, redacted"
	if p.previewCount > 0 {
		// The server may already have the text for some of these hashes.
		text = fmt.Sprintf("text of up to %d, redacted", p.previewCount)
	}
	extensions := "extensions"
	if summary.Extensions == 1 {
		extensions = "extension"
	}
	short := fmt.Sprintf("Also sends an inventory of this device (name, OS user, OS version, hardware model and serial number), the %s and %d %s found on it (%s) for review in the console. Skip: --no-report-extensions", agentCountLabel(summary.Agents), summary.Extensions, extensions, text)
	return disclosure{ID: disclosureExtensionReport, Short: short, DocsURL: discoveryReportDocsURL}
}

// extensionReportFullText is what `e` and --explain print about the report.
func extensionReportFullText() string {
	lines := []string{
		"Extension report (on by default; turn off with --no-report-extensions or PRELOOP_DISCOVERY_REPORT=0):",
		"  Sent once per run, after the agents are set up, to your Preloop account:",
		"  Includes every agent found on the machine, including agents you did not select for onboarding.",
		"  - a fingerprint of this machine and a hash of each agent's configuration path, both keyed with a salt only your account has;",
		"  - per agent: its kind, the number of MCP servers it has, and whether it is onboarded;",
		"  - for Claude Code: recognized organization settings keys, blocked capabilities and policy-excluded hooks and MCP servers;",
		"  - per installed plugin, skill, hook and command: its name, version, scope, whether it is enabled, a content hash, and its description, author, and for hooks the matcher and the name of the program each one runs;",
		"  - for supported standalone MCP servers: their names, hashes, transport and safe details such as the host of a remote URL;",
		"  - this device's name, the signed-in OS user, the OS version, the hardware model and the serial number, where they can be read without elevated rights;",
		"  - the CLI version and the operating system family.",
		"  Inventory metadata excludes paths in clear, full MCP server URLs and arguments, hook arguments, environment values and credential files.",
	}
	if disabled, reason := extensionContentDisabled(); disabled {
		lines = append(lines, "  Extension text is not uploaded from this machine ("+reason+").")
	} else {
		lines = append(lines,
			"  After the report, the text behind each reported hash is uploaded for review unless the account has turned that off: skill and command files, hook commands with their matcher, plugin manifests and the text of their skills, commands and hooks. Credentials found in that text are replaced on this machine before upload. Skip it with --no-extension-content.",
		)
	}
	lines = append(lines, "  Details: "+discoveryReportDocsURL)
	return strings.Join(lines, "\n")
}

func (r *onboardRun) modelLoginUnavailable(agent AgentConfig, opts managedEnrollmentOptions, state *enrollmentPlanState, err error) bool {
	if err != nil {
		var loginErr modelLoginError
		return errors.As(err, &loginErr)
	}
	if state.blocked != nil {
		return false
	}
	if state.mcp.ManagedModelAlias == "" {
		return true
	}
	if state.usesAccountClaudeModel() {
		return false
	}
	return !r.namedSelection && opts.PreferredModel == "" && resolvedAgentAuthState(agent) != agentAuthStateReady &&
		(state.upstream == nil || state.upstream.BuiltInModel != nil || !state.upstream.CanRouteThroughGateway())
}

// usesAccountClaudeModel reports whether a Claude agent is routed to a Claude
// model the account holds the credential for: that needs no login here.
func (s *enrollmentPlanState) usesAccountClaudeModel() bool {
	model := s.gatewayHints.SelectedAIModel
	if model == nil || model.IsBuiltIn ||
		(!isClaudeCodeAgent(s.agent) && !isClaudeDesktopAgent(s.agent)) {
		return false
	}
	return (model.HasAPIKey || aiModelUsesAmbientProviderCredentials(model)) &&
		isClaudeModelChoice(gatewayModelChoice{Alias: s.mcp.ManagedModelAlias, Model: model})
}

// modelLoginReason says why no model login was usable and what to do next.
func modelLoginReason(agent AgentConfig, err error) string {
	const prefix = "Model login unavailable for setup: "
	if err != nil {
		return prefix + onboardingPlanReason(err)
	}
	if isClaudeCodeAgent(agent) || isClaudeDesktopAgent(agent) {
		return prefix + strings.TrimPrefix(errNoClaudeDefault(agent).Error(), agent.Name+": ")
	}
	return prefix + "no login was readable here and no account model could be used; " +
		"sign in to " + agent.Name + " and onboard again, pass --model <alias> to use an account model, " +
		"or use --level native to keep its own login"
}

// plan works out the plan for every selected agent and the run-level rows.
// It reads local files and the server and writes nothing.
func (r *onboardRun) plan() onboardPlan {
	plan := onboardPlan{Header: "Preloop setup on this machine", Identity: r.identity}
	for _, candidate := range r.selected() {
		agent := r.namedAgent(candidate)
		opts := r.optionsFor(agent)
		if opts.NoModelRouting {
			agent.AuthState = string(agentAuthStateUnknown)
		} else if agent.AuthState == "" || agent.AuthState == string(agentAuthStateUnknown) {
			agent = withDetectedAuthState(agent)
		}
		if reason := r.unavailableReason(agent); reason != "" {
			plan.Skipped = append(plan.Skipped, skippedAgent{Name: agent.Name, Reason: reason})
			continue
		}
		if pending, err := loadManualResumeState(agent); err == nil {
			if pending.Level != opts.Level {
				plan.Skipped = append(plan.Skipped, skippedAgent{Name: agent.Name, Reason: "Finish the waiting setup first"})
				continue
			}
			plan.Agents = append(plan.Agents, agentPlan{
				Agent:       agent,
				DisplayName: resolveAgentDisplayName(agent),
				PlanLines:   []string{"a manual setup is waiting: checks whether your change is in place"},
				pending:     pending,
			})
			continue
		}
		state, err := r.planAgent(agent, opts)

		if !opts.NoModelRouting && (state == nil || !state.organizationRouting) && r.modelLoginUnavailable(agent, opts, state, err) {
			id := onboardAgentID(agent)
			if !r.sel.AllowModelFallback {
				plan.Skipped = append(plan.Skipped, skippedAgent{Name: agent.Name, Reason: modelLoginReason(agent, err), fallbackID: id})
				continue
			}
			r.sel.includeWithoutModel(id)
			agent.AuthState = string(agentAuthStateUnknown)
			state, err = r.planAgent(agent, r.optionsFor(agent))
		}
		if err != nil {
			plan.Agents = append(plan.Agents, agentPlan{
				Agent:       agent,
				DisplayName: resolveAgentDisplayName(agent),
				Blocked:     onboardingPlanReason(err),
				planErr:     err,
			})
			continue
		}
		described := describeEnrollmentPlan(state)
		if remote := findManagedAgentForDiscovered(r.managed, described.Agent); remote != nil {
			described.Archived = managedAgentLifecycleRevivalAction(remote.LifecycleState) == "reenroll"
			described.Reonboard = true
		}

		if described.Reonboard && candidate.ReonboardRecommended && len(candidate.DriftReasons) > 0 {
			described.PlanLines = append(described.PlanLines, "outdated: "+strings.Join(candidate.DriftReasons, " "))
		}
		if described.Manual && !manualApplySupported(state.agent) && len(state.writability.blocked()) > 0 {
			described.Blocked = (&errConfigNotWritable{Agent: described.DisplayName, OnlyState: onlyStateBlocked(state.writability)}).Error()
			described.Manual = false
		}
		if item := findManagedAgentForDiscovered(r.managed, state.agent); item != nil && described.ModelAlias != "" && !r.autoApprove &&
			selectedModelOutsideAllowedModels(r.client, item.ID, state.mcp.ManagedModelAlias, state.gatewayHints.SelectedAIModel) {
			described.PlanLines = append(described.PlanLines, "adds "+described.ModelAlias+" to this agent's allowed models")
			state.opts.AddAllowedModel = true
		}
		plan.Agents = append(plan.Agents, described)
	}
	for _, agent := range r.configOnly {
		plan.Skipped = append(plan.Skipped, skippedAgent{
			Name:   resolveAgentDisplayName(agent),
			Reason: "Could not verify agent installation",
		})
	}

	var approvalsOn bool
	for _, agent := range plan.Agents {
		if agent.capabilityState(capabilityApprovals) == capabilityStateOn {
			approvalsOn = true
			route := agent.DisplayName + ": " + r.approvalRoute(agent.Agent)
			plan.Disclosures = append(plan.Disclosures, disclosure{
				ID: "approval_route:" + route, Short: route,
			})
		}
	}
	options := []string{}
	if !r.sel.ModelRouting {
		options = append(options, "model routing off")
	}
	if !r.sel.AgentControl {
		options = append(options, "Agent Control off")
	}
	options = append(options, "approval hooks "+onOff(approvalsOn))
	switch r.runnerState() {
	case capabilityStateOn:
		options = append(options, "runner on")
	case capabilityStateLocked:
		options = append(options, "runner on (required by your organisation)")
	case capabilityStateOff:
		options = append(options, "runner off")
	}
	plan.OptionsLine = "Options: " + strings.Join(options, ", ")
	if r.sel.ReportExtensions && !r.base.DryRun && applicableAgents(plan) > 0 {
		if !r.inventoryReady {
			r.inventory, r.inventoryErr = r.prepareReport()
			r.inventoryReady = true
		}
		if r.reportEnabled() {
			plan.Disclosures = append(plan.Disclosures, r.inventory.disclosure())
			if r.sel.Explain {
				for _, path := range r.includedProjects() {
					plan.OptionNotes = append(plan.OptionNotes, "Project "+extensionDisplayText(path)+": its skills, commands, hooks, subagents and MCP servers are reported now and in later reports (--include-projects=false leaves it out).")
				}
			}
		}
	}
	if state := r.runnerState(); state == capabilityStateOn || state == capabilityStateLocked {
		plan.Disclosures = append(plan.Disclosures, disclosure{
			ID:    disclosureRunnerService,
			Short: "Preloop runner: a background service that starts at login and connects MCP servers and models on this computer even if you refuse flows. It " + runnerConsentPhrase(runnerConsentForOnboarding(r.sel.RunnerConsent)) + " (--flow-execution-consent).",
		})
	}
	return plan
}

func runnerConsentPhrase(consent string) string {
	switch consent {
	case "always":
		return "runs flows without asking"
	case "never":
		return "never runs flows"
	case "":
		return "follows your organisation's setting for flow runs"
	}
	return "asks you before each flow run"
}

func onlyStateBlocked(report writabilityReport) bool {
	blocked := report.blocked()
	for _, probe := range blocked {
		if probe.Target.Role != writeRoleState {
			return false
		}
	}
	return len(blocked) > 0
}

// applicable counts the agents apply will act on.
func applicableAgents(plan onboardPlan) int {
	count := 0
	for _, agent := range plan.Agents {
		if agent.Blocked == "" {
			count++
		}
	}
	return count
}

func agentCountLabel(count int) string {
	if count == 1 {
		return "1 agent"
	}
	return fmt.Sprintf("%d agents", count)
}

// againCommands reproduces each agent's reviewed model and hook choices.
// Full replay uses the level default for approval hooks and records opt-outs.
func (r *onboardRun) againCommands(plan onboardPlan) (commands []string, asksOnce bool) {
	if len(r.sel.withoutModel) > 0 {
		// A single invocation cannot express different levels for different agents.
		normal, fallback := plan, plan
		normal.Agents, fallback.Agents = nil, nil
		for _, agent := range plan.Agents {
			if r.sel.withoutModel[onboardAgentID(agent.Agent)] {
				fallback.Agents = append(fallback.Agents, agent)
			} else {
				normal.Agents = append(normal.Agents, agent)
			}
		}
		sub := *r
		sub.sel.withoutModel = nil
		commands, asksOnce = sub.againCommands(normal)
		sub.sel.ModelRouting = false
		sub.sel.Model = ""
		more, asks := sub.againCommands(fallback)
		return append(commands, more...), asksOnce || asks
	}
	return r.repeatCommand(plan)
}

// repeatCommand formats a single group with the same model and hook choices.
func (r *onboardRun) repeatCommand(plan onboardPlan) (commands []string, asksOnce bool) {
	options := []string{"--level " + r.sel.level()}
	if r.base.StoredLogin && r.sel.ModelRouting {
		options = append(options, "--stored-login")
	}
	if r.sel.Full && !r.sel.ModelRouting {
		options = append(options, "--no-model-routing")
	}
	if r.sel.RemoveApprovals || r.sel.ModelRouting && r.sel.Approvals != nil && !*r.sel.Approvals {
		options = append(options, "--approvals=false")
	}
	// Only spell out the control choice where it differs from the level's
	// default: on everywhere except native.
	if controlDefault := r.sel.level() != "native"; r.sel.AgentControl && !controlDefault {
		options = append(options, "--agent-control")
	} else if !r.sel.AgentControl && controlDefault {
		options = append(options, "--no-agent-control")
	}
	if r.sel.ImportMCPServers {
		options = append(options, "--import-mcp")
	} else if r.sel.Full {
		options = append(options, "--import-mcp=false")
	}

	if !r.sel.ReportExtensions {
		options = append(options, "--no-report-extensions")
	} else {
		options = append(options, "--report-extensions")
		// Kept roots are saved and ride later reports anyway; a declined
		// one would be offered, and with --yes included, again.
		if !r.sel.IncludeProjects || r.declinedProjects() {
			options = append(options, "--include-projects=false")
		}
	}
	if r.sel.ReportExtensions && discoveryNoExtensionContent {
		// A device opt-out given as a flag lasts one run; repeat it.
		options = append(options, "--no-extension-content")
	}
	if r.runnerState() == capabilityStateOn {
		options = append(options, "--runner")
		if consent := strings.TrimSpace(r.sel.RunnerConsent); consent != "" {
			options = append(options, "--flow-execution-consent "+consent)
		}
	} else if r.sel.Full && !r.sel.runnerEnabled() {
		options = append(options, "--no-runner")
	}

	var ids []string
	for _, agent := range plan.Agents {
		ids = append(ids, onboardAgentID(agent.Agent))
		for _, item := range agent.Custody {
			if item.SubscriptionTransfer && !item.MachineSeat {
				asksOnce = true
			}
		}
	}
	if len(ids) == 0 {
		return nil, false
	}
	parts := []string{"preloop agents onboard", "--agents " + strings.Join(ids, ",")}
	parts = append(parts, options...)
	if r.sel.Name != "" {
		parts = append(parts, "--name "+shellQuoteAgentName(r.sel.Name))
	}
	if r.sel.Model != "" {
		parts = append(parts, "--model "+shellSingleQuote(r.sel.Model))
	}
	if !asksOnce {
		parts = append(parts, "--yes")
	}
	return []string{strings.Join(parts, " ")}, asksOnce
}

// againCommand is the first of againCommands, for callers that print one.
func (r *onboardRun) againCommand(plan onboardPlan) (string, bool) {
	commands, asksOnce := r.againCommands(plan)
	if len(commands) == 0 {
		return "", asksOnce
	}
	return commands[0], asksOnce
}

// chooseGoal runs before checking model logins.
func (r *onboardRun) chooseGoal() error {
	fmt.Fprintln(r.output, "What do you want to set up?")
	fmt.Fprintln(r.output, "  1. Full onboarding. Connect tools, install approval hooks, route supported models for budgets, enable console control and set up a Preloop runner.")
	fmt.Fprintln(r.output, "  2. Tools and approval hooks. Check MCP and built-in tools such as shell and file edits.")
	fmt.Fprintln(r.output, "  3. MCP tools and remote control. Apply console rules and audit to tools called through Preloop, and take prompts from the console.")
	current := map[string]string{"full": "default 1", "native": "default 2", "tools": "default 3", "spend": "Enter keeps spend"}[r.sel.level()]
	for {
		answer, err := promptForTextInput(r.input, r.output, fmt.Sprintf("Choose [1/2/3, %s]: ", current))
		if err != nil {
			return err
		}
		if answer == "" {
			return nil
		}
		if r.sel.setLevel(map[string]string{"1": "full", "2": "native", "3": "tools"}[answer]) {
			r.sel.levelChosen = true
			return nil
		}
	}
}

func (s *onboardSelection) setLevel(level string) bool {
	if level != "full" && level != "tools" && level != "native" && level != "spend" {
		return false
	}
	if (s.Full || s.Approvals != nil) && level == s.level() {
		return true
	}
	approvals := level != "tools"
	s.Approvals = &approvals
	s.withoutModel = nil
	s.RemoveApprovals = false
	s.Full = level == "full"
	s.ModelRouting = s.Full || level == "spend"
	if !s.controlChosen {
		// Remote control is part of every level that routes anything through
		// Preloop; native keeps the agent untouched.
		s.AgentControl = level != "native"
	}
	if !s.importChosen {
		s.ImportMCPServers = s.Full
	}
	return true
}

func (s *onboardSelection) includeWithoutModel(id string) {
	if s.withoutModel == nil {
		s.withoutModel = map[string]bool{}
	}
	s.withoutModel[id] = true
}

func (s onboardSelection) level() string {
	if s.Full {
		return "full"
	}
	if s.ModelRouting {
		return "spend"
	}
	if s.Approvals != nil && *s.Approvals {
		return "native"
	}
	return "tools"
}

func (r *onboardRun) execute() error {
	if r.sel.PromptGoal && r.interactive() && len(r.candidates) > 0 {
		if err := r.chooseGoal(); err != nil {
			return err
		}
	}

	reviewer := &plainReviewer{run: r}
	if r.needsAgentChoice {
		if !r.interactive() {
			return errors.New("choose which agents to set up with --agents <id,id> or --all")
		}
		r.sel.excluded = make(map[string]bool)
		var eligible []string
		for _, agent := range r.candidates {
			id := onboardAgentID(agent)
			r.sel.excluded[id] = true
			if r.eligibleForDefaultSetup(agent) {
				eligible = append(eligible, id)
			}
		}
		if len(eligible) == 1 {
			delete(r.sel.excluded, eligible[0])
		}
		// Several agents could be set up: Enter must not quietly mean "none".
		if err := reviewer.chooseAgents(len(eligible) > 1); err != nil {
			return err
		}
		r.namedSelection = true
		if len(r.selected()) == 0 {
			fmt.Fprintln(r.output, "No agents selected. Nothing was changed.")
			fmt.Fprintln(r.output, "To set up agents later: preloop agents onboard")
			return nil
		}
	}

	plan := r.plan()
	if (stdinIsTerminal() || r.autoApprove) && r.recoverClaudeLogin(plan, claudeRecoveryTimeout) {
		plan = r.plan()
	}
	if errors.Is(r.inventoryErr, errInventoryDisabled) {
		fmt.Fprintln(r.output, inventoryDisabledNotice) //nolint:errcheck
	}
	if r.interactive() && (r.sel.Full || applicableAgents(plan) == 0) {
		changed, err := reviewer.offerModelFallback(plan)
		if err != nil {
			return err
		}
		if changed {
			plan = r.plan()
		}
	}
	if applicableAgents(plan) == 0 {
		r.show(plan, false)
		if len(plan.Agents) > 0 || len(plan.Skipped) > 0 {
			// Each agent's own reason is printed above.
			fmt.Fprintln(r.output, "No agents to set up. Nothing was changed.")
		} else {
			fmt.Fprintln(r.output, "No agents to set up. Check the agent installation or choose another level.")
		}
		if r.single {
			if r.autoApprove && len(plan.Agents) == 1 && plan.Agents[0].state != nil && plan.Agents[0].state.blocked != nil {
				return plan.Agents[0].state.blocked
			}
			return errors.New("the selected agent could not be set up")
		}
		if len(plan.Agents) > 0 {
			return errors.New("no selected agent is ready for setup")
		}
		return nil
	}
	if r.interactive() && r.sel.Full && r.sel.Runner == nil && r.runnerState() == capabilityStateOn {
		if err := reviewer.chooseRunner(); err != nil {
			return err
		}
		if !*r.sel.Runner {
			plan = r.plan()
		}
	}

	switch {
	case !stdinIsTerminal() && !r.autoApprove:
		// Without a terminal nobody can answer: show what would happen, then
		// refuse unless --yes or PRELOOP_CONFIRM accepted it.
		r.show(plan, false)
		command, _ := r.againCommand(plan)
		return fmt.Errorf("%s\nThe plan above was not applied. To apply it without a terminal: %s", noTerminalOnboardingError, command)
	case r.autoApprove:
		r.show(plan, false)
	default:
		var decision reviewDecision
		var err error
		plan, decision, err = (&plainReviewer{run: r}).Review(plan)
		if err != nil {
			return err
		}
		if decision == reviewCancel {
			fmt.Fprintln(r.output, "Nothing was changed.") //nolint:errcheck
			return nil
		}
	}
	if len(plan.Agents) == 0 {
		fmt.Fprintln(r.output, "No agents selected. Nothing was changed.") //nolint:errcheck
		return nil
	}

	for _, agent := range plan.Agents {
		if agent.Blocked == "" && agent.state != nil {
			if err := agent.state.confirmOrgRoute(r.input, r.output, r.interactive()); err != nil {
				return err
			}
		}
	}
	outcomes, receipts, firstErr := r.apply(plan)
	for _, outcome := range outcomes {
		if outcome.Status == agentOnboardingStatusOnboarded || outcome.Status == agentOnboardingStatusPartial {
			r.rememberOnboardingChoices(outcome.Agent)
		}
	}
	r.finish(plan, outcomes, receipts)

	if r.single && len(plan.Agents) == 1 {
		if err := ignoreLauncherSkipped(firstErr); err != nil {
			return manualAwareOnboardError(r.output, err)
		}
		return nil
	}
	if err := agentOnboardingSummaryError(outcomes); err != nil {
		return err
	}
	return manualStepsWaitingError(outcomes)
}

// manualStepsWaitingError is the exit status of a run with several agents
// that ended with a manual step still waiting and nothing failed: 3, the
// status a single agent in that state has always had, so a script can tell
// "your turn" from done.
func manualStepsWaitingError(outcomes []agentOnboardingOutcome) error {
	var waiting []string
	for _, outcome := range outcomes {
		switch outcome.Status {
		case agentOnboardingStatusFailed:
			return nil
		case agentOnboardingStatusWaiting:
			waiting = append(waiting, resolveAgentDisplayName(outcome.Agent))
		}
	}
	if len(waiting) == 0 {
		return nil
	}
	return &exitCodeError{
		code:    manualApplyExitCode,
		message: fmt.Sprintf("waiting for local configuration: %s; finish each with: preloop agents onboard --resume <agent>", strings.Join(waiting, ", ")),
	}
}

// show prints the review: compact, or the full text with --explain.
func (r *onboardRun) show(plan onboardPlan, withMenu bool) {
	if !r.sel.Explain {
		r.showReview(plan)
		return
	}
	if withMenu {
		plan.OptionNotes = append(plan.OptionNotes, "e edit   ? explain   n cancel")
	}
	if r.sel.Explain {
		r.explain(plan)
	}
	r.renderer.Plan(r.output, plan, r.sel)
}

// explain prints everything the compact review leaves out.
func (r *onboardRun) explain(plan onboardPlan) {
	r.renderer.Explain(r.output, plan)
	for _, item := range plan.Disclosures {
		if strings.HasPrefix(item.ID, "approval_route:") {
			fmt.Fprintln(r.output, item.Short)
		}
	}
	if r.reportEnabled() {
		for _, line := range strings.Split(extensionReportFullText(), "\n") {
			writeWrapped(r.output, "", "    ", line, r.caps.Width)
		}
	}
	if state := r.runnerState(); state == capabilityStateOn || state == capabilityStateLocked {
		fmt.Fprintln(r.output, runnerSetupConsequences(r.baseURL)) //nolint:errcheck
	}
	fmt.Fprintln(r.output) //nolint:errcheck
}

func (r *onboardRun) emit(event stepEvent) {
	if r.sel.Explain || event.Status == stepStatusWaiting || event.Status == stepStatusFailed || event.Agent == machineStepName && event.Status == stepStatusSkipped {
		r.renderer.Step(r.output, event)
	}
}

// apply acts on the plan, one agent after the other, and never asks.
func (r *onboardRun) apply(plan onboardPlan) ([]agentOnboardingOutcome, []agentReceipt, error) {
	var outcomes []agentOnboardingOutcome
	var receipts []agentReceipt
	var enrolled []AgentConfig
	var firstErr error
	// Manual steps are shown together after every other agent is set up.
	var manualSteps []*manualStep
	var manualOutcome []int
	// With several agents the gateway probes run together afterwards, so a
	// slow provider for one agent does not hold up the next.
	live := r.base.LiveValidate && !r.base.SkipLiveValidate && r.sel.ModelRouting
	deferProbes := live && applicableAgents(plan) > 1

	for _, agent := range plan.Agents {
		name := agent.DisplayName
		if agent.Blocked != "" {
			if !r.namedSelection && !r.sel.Explain {
				continue
			}
			r.emit(stepEvent{Agent: name, Step: stepPrepare, Status: stepStatusFailed, Detail: agent.Blocked})
			err := agent.planErr
			if err == nil && agent.state != nil && agent.state.blocked != nil {
				err = agent.state.blocked
			}
			if err == nil {
				err = errors.New(agent.Blocked)
			}
			outcomes = append(outcomes, classifyAgentOnboardingOutcome(agent.Agent, err))
			if firstErr == nil {
				firstErr = err
			}
			continue
		}
		var err error
		if agent.pending != nil {
			err = resumeManualEnrollment(r.client, agent.pending, manualResumeOptions{
				SkipLiveValidate: !live,
			}, r.output)
		} else {
			state := agent.state
			state.opts.Reviewed = true
			state.opts.DeferLiveValidate = deferProbes
			if deferProbes {
				agent.Agent.deferredProbe = &enrollmentProbeTransaction{}
				state.agent.deferredProbe = agent.Agent.deferredProbe
			}
			ui := newEnrollmentUI(r.output, state.opts, name)
			ui.renderer = r.renderer
			ui.emit = r.emit
			ui.receipts = func(receipt agentReceipt) { receipts = append(receipts, receipt) }
			state.opts.manualSink = func(step *manualStep) {
				manualSteps = append(manualSteps, step)
				manualOutcome = append(manualOutcome, len(outcomes))
			}
			err = r.applyAgent(state, ui)
			ui.flush()
		}
		outcome := classifyAgentOnboardingOutcome(agent.Agent, err)
		if outcome.Status == agentOnboardingStatusFailed {
			r.emit(stepEvent{Agent: name, Step: stepPrepare, Status: stepStatusFailed, Detail: outcome.Reason})
			if outcome.MissingExecutable {
				if hint := wslMissingExecutableHint(); hint != "" {
					writeWrapped(r.output, "      ", "      ", hint, r.caps.Width)
				}
			}
		} else if outcome.Status != agentOnboardingStatusWaiting &&
			(agent.state == nil || !agent.state.opts.NoModelRouting) {
			enrolled = append(enrolled, agent.Agent)
		}
		if err != nil && firstErr == nil {
			firstErr = err
		}
		outcomes = append(outcomes, outcome)
	}

	if deferProbes && len(enrolled) > 0 {
		r.runProbes(enrolled, outcomes, receipts)
	}
	if len(manualSteps) > 0 {
		for index, step := range manualSteps {
			presentManualStep(r.output, step, index+1, len(manualSteps), r.sel.Explain)
		}
		results := waitForManualSteps(r.input, r.output, manualSteps, r.interactive(), r.sel.Explain)
		for index, result := range results {
			at := manualOutcome[index]
			outcomes[at] = classifyAgentOnboardingOutcome(outcomes[at].Agent, result)
			if len(plan.Agents) == 1 {
				firstErr = result
			}
		}
	}
	return outcomes, receipts, firstErr
}

// runProbes sends the deferred gateway probes for every enrolled agent and
// reports them: one line when all passed, one per agent otherwise.
func (r *onboardRun) runProbes(enrolled []AgentConfig, outcomes []agentOnboardingOutcome, receipts []agentReceipt) {
	var detail io.Writer = io.Discard
	if r.sel.Explain {
		detail = r.output
	}
	results := r.probeAgents(enrolled, detail)
	applyLiveValidationOutcomesToSummary(outcomes, results)
	if r.sel.Explain {
		return
	}
	var slowest time.Duration
	attempted, passed := 0, 0
	for _, result := range results {
		if result.Outcome == nil || !result.Outcome.Attempted {
			continue
		}
		attempted++
		if result.Outcome.Passed {
			passed++
			if result.Duration > slowest {
				slowest = result.Duration
			}
		}
	}
	if attempted == 0 {
		return
	}
	if passed == attempted {
		label := "test request"
		if attempted > 1 {
			label = "test requests"
		}
		r.emit(stepEvent{Agent: agentCountLabel(attempted), Step: stepProbe, Status: stepStatusOK, Detail: label + " through the gateway (" + formatStepSeconds(slowest) + ")"})
	} else {
		for _, result := range results {
			if result.Outcome == nil || !result.Outcome.Attempted {
				continue
			}
			name := resolveAgentDisplayName(result.Agent)
			if result.Outcome.Passed {
				r.emit(stepEvent{Agent: name, Step: stepProbe, Status: stepStatusOK, Detail: "test request through the gateway (" + formatStepSeconds(result.Duration) + ")"})
				continue
			}
			if result.Outcome.ValidationResult["live_validation_status"] == "usage_pending" {
				r.emit(stepEvent{Agent: name, Step: stepProbe, Status: stepStatusWaiting, Detail: "gateway request succeeded; usage confirmation pending"})
				continue
			}
			detailText := "test request through the gateway"
			if result.Err != nil {
				detailText += ": " + liveValidationCause(result.Err)
			}
			r.emit(stepEvent{Agent: name, Step: stepProbe, Status: stepStatusFailed, Detail: detailText})
			writeWrapped(r.output, "      ", "      ", failedProbeNextStep(result), r.caps.Width)
		}
	}
	for i := range receipts {
		for _, result := range results {
			if resolveAgentDisplayName(result.Agent) != receipts[i].DisplayName || result.Outcome == nil {
				continue
			}
			status, _ := result.Outcome.ValidationResult["live_validation_status"].(string)
			receipts[i].GatewayValidation = receiptGatewayValidationLabel(status)
			if liveValidationGatewayRolledBack(result.Outcome.ValidationResult) {
				receipts[i].Onboarded = false
				receipts[i].Headline = "Onboarding failed for " + receipts[i].DisplayName
			} else if result.Outcome.Passed {
				receipts[i].Headline = "✓ Onboarded " + receipts[i].DisplayName
			}
		}
	}
}

// finish does what follows the agents: the extension report, the runner,
// and the receipt.
func (r *onboardRun) finish(plan onboardPlan, outcomes []agentOnboardingOutcome, receipts []agentReceipt) {
	applied := 0
	for _, outcome := range outcomes {
		switch outcome.Status {
		case agentOnboardingStatusOnboarded, agentOnboardingStatusPartial, agentOnboardingStatusWaiting:
			applied++
		}
	}
	var closing []string
	if r.sel.ReportExtensions && applied > 0 && !errors.Is(r.inventoryErr, errInventoryDisabled) {
		if r.reportEnabled() {
			r.saveIncludedProjects()
		}
		closing = append(closing, r.report()...)
	}
	if state := r.runnerState(); applied > 0 && (state == capabilityStateOn || state == capabilityStateLocked) {
		if err := r.setupRunner(); err != nil {
			r.emit(stepEvent{Agent: machineStepName, Step: "runner", Status: stepStatusFailed, Detail: "runner not ready: " + firstErrorLine(err)})
		} else {
			r.emit(stepEvent{Agent: machineStepName, Step: "runner", Status: stepStatusOK, Detail: "runner set up"})
		}
	}

	if !r.sel.Explain {
		for _, o := range outcomes {
			if o.Status == agentOnboardingStatusFailed {
				r.printTroubleshootingFooterOnce()
				break
			}
		}
		r.shortReceipt(outcomes, receipts)
		return
	}
	if applied > 0 {
		commands, asksOnce := r.againCommands(plan)
		for index, command := range commands {
			label := ""
			if index == 0 {
				label = "Again:"
			}
			closing = append(closing, closingLine(label, command))
		}
		if asksOnce {
			closing = append(closing, closingLine("", "(asks once: a subscription login is never moved with --yes)"))
		}
	}

	if len(plan.Agents) == 1 && len(receipts) == 1 && len(r.configOnly) == 0 {
		r.renderer.Receipt(r.output, onboardPlan{ReceiptLines: closing}, receipts, r.sel)
		return
	}
	if len(plan.Agents) == 1 && len(receipts) == 0 {
		// A manual step or a failure already said what happened.
		for _, line := range closing {
			writeClosingLine(r.output, line, r.caps.Width)
		}
		return
	}
	r.printSummaryTable(outcomes)
	passed := 0
	for _, receipt := range receipts {
		if strings.HasPrefix(receipt.GatewayValidation, "passed") {
			passed++
		}
		for _, warning := range receipt.Warnings {
			writeWrapped(r.output, "  ! ", "    ", receipt.DisplayName+": "+warning, r.caps.Width)
		}
	}
	if passed > 0 {
		writeWrapped(r.output, "  ", "  ", fmt.Sprintf("Gateway validation: passed for %s (route probes; application behavior unverified)", agentCountLabel(passed)), r.caps.Width)
	}
	for _, line := range closing {
		writeClosingLine(r.output, line, r.caps.Width)
	}
}

type onboardContentNotice struct {
	*bytes.Buffer
}

// The review has already disclosed the planned text upload and linked its details.
func (onboardContentNotice) showExtensionNotice(int, int) {}

// report sends the extension report. It never fails the run: a failure is
// one line. Reasons text was skipped are preserved alongside the summary.
func (r *onboardRun) report() []string {
	var summary discoveryReportSummary
	err := r.inventoryErr
	var detail bytes.Buffer
	if err == nil {
		summary, err = r.sendReport(onboardContentNotice{&detail})
	}
	if r.sel.Explain {
		fmt.Fprint(r.output, detail.String()) //nolint:errcheck
	} else if strings.TrimSpace(detail.String()) != "" {
		for _, line := range strings.Split(strings.TrimRight(detail.String(), "\n"), "\n") {
			if strings.HasPrefix(line, "Reported ") || strings.HasPrefix(line, "Extension content: uploaded for ") {
				continue
			}
			if strings.TrimSpace(line) == "" {
				fmt.Fprintln(r.output) //nolint:errcheck
				continue
			}
			indent := "  " + line[:len(line)-len(strings.TrimLeft(line, " "))]
			writeWrapped(r.output, indent, indent, line, r.caps.Width)
		}
	}
	if errors.Is(err, errInventoryDisabled) {
		fmt.Fprintln(r.output, inventoryDisabledNotice) //nolint:errcheck
		return nil
	}
	if err != nil {
		// One line: a server's refusal can carry a long body.
		r.emit(stepEvent{Agent: machineStepName, Step: "report", Status: stepStatusSkipped, Detail: "extension report not sent: " + truncateColumns(firstErrorLine(err), 110)})
		return nil
	}
	extensions := fmt.Sprintf("%d extensions", summary.Extensions)
	if summary.Extensions == 1 {
		extensions = "1 extension"
	}
	sent := fmt.Sprintf("extension report sent: %s, %s", agentCountLabel(summary.Agents), extensions)
	switch {
	case summary.ContentFailed && summary.ContentUploaded == 0:
		sent += "; their text was not uploaded"
	case summary.ContentFailed:
		// Earlier batches were stored before the upload stopped.
		sent += fmt.Sprintf("; text of %d uploaded, the rest was not", summary.ContentUploaded)
	case summary.ContentUploaded > 0:
		sent += fmt.Sprintf("; text of %d uploaded", summary.ContentUploaded)
	}
	r.emit(stepEvent{Agent: machineStepName, Step: "report", Status: stepStatusOK, Detail: sent})
	return []string{closingLine("Report:", "extension inventory sent. Stop it: --no-report-extensions")}
}

// compactSummaryReason shortens a summary reason for the 80-column table:
// the standard evidence sentences say nothing a person has to act on.
func compactSummaryReason(outcome agentOnboardingOutcome) string {
	reason := outcome.Reason
	for _, standard := range []string{
		mcpOnlySupportLabel + "; onboarding completed; application behavior unverified; only calls routed through the managed MCP entry reach Preloop",
		"onboarding completed; application behavior unverified",
		directGatewayProbeEvidence,
	} {
		reason = strings.ReplaceAll(reason, standard, "")
	}
	if outcome.Status == agentOnboardingStatusUnchanged && strings.HasPrefix(reason, "existing enrollment;") {
		reason = "existing enrollment kept"
	}
	reason = strings.ReplaceAll(reason, " — ", ": ")
	reason = strings.Trim(strings.TrimSpace(reason), ";")
	reason = strings.TrimSpace(strings.ReplaceAll(reason, "; ;", ";"))
	if reason == "" {
		return "-"
	}
	return reason
}

// printSummaryTable prints the summary for a run with several agents: the
// same columns and status words as before, in at most the terminal's width.
func (r *onboardRun) printSummaryTable(attempted []agentOnboardingOutcome) {
	outcomes := appendServerOnlyDeviceAgents(r.client, r.discovered, completeDiscoveryOutcomes(r.discovered, attempted))
	if len(outcomes) == 0 {
		return
	}
	if r.sel.Explain {
		printAgentOnboardingSummary(r.output, outcomes)
		return
	}
	onboarded, attemptedCount := 0, 0
	for _, outcome := range attempted {
		attemptedCount++
		if outcome.Status == agentOnboardingStatusOnboarded || outcome.Status == agentOnboardingStatusPartial {
			onboarded++
		}
	}
	fmt.Fprintln(r.output) //nolint:errcheck
	switch {
	case attemptedCount == 0:
		fmt.Fprintln(r.output, "Agents on this machine:") //nolint:errcheck
	case onboarded == attemptedCount:
		fmt.Fprintf(r.output, "Onboarded %s.\n", agentCountLabel(onboarded)) //nolint:errcheck
	default:
		fmt.Fprintf(r.output, "Onboarded %d of %s.\n", onboarded, agentCountLabel(attemptedCount)) //nolint:errcheck
	}
	var table bytes.Buffer
	tw := tabwriter.NewWriter(&table, 0, 4, 2, ' ', 0)
	fmt.Fprintf(tw, "  Agent\tStatus\tReason\n") //nolint:errcheck
	missingExecutable, anyFailed := false, false
	for _, outcome := range outcomes {
		fmt.Fprintf(tw, "  %s\t%s\t%s\n", resolveAgentDisplayName(outcome.Agent), outcome.Status, compactSummaryReason(outcome)) //nolint:errcheck
		missingExecutable = missingExecutable || outcome.MissingExecutable
		anyFailed = anyFailed || outcome.Status == agentOnboardingStatusFailed
	}
	tw.Flush() //nolint:errcheck
	lines := strings.Split(strings.TrimRight(table.String(), "\n"), "\n")
	reasonColumn := strings.Index(lines[0], "Reason")
	for _, line := range lines {
		if reasonColumn <= 0 || len(line) <= r.caps.Width || reasonColumn >= len(line) {
			fmt.Fprintln(r.output, line) //nolint:errcheck
			continue
		}
		writeWrapped(r.output, line[:reasonColumn], strings.Repeat(" ", reasonColumn), line[reasonColumn:], r.caps.Width)
	}
	if missingExecutable {
		if hint := wslMissingExecutableHint(); hint != "" {
			writeWrapped(r.output, "  Hint: ", "        ", hint, r.caps.Width)
		}
	}
	if anyFailed {
		r.printTroubleshootingFooterOnce()
	}
}

// printTroubleshootingFooterOnce prints the troubleshooting link unless this
// run already printed it.
func (r *onboardRun) printTroubleshootingFooterOnce() {
	if r.troubleshootingShown {
		return
	}
	r.troubleshootingShown = true
	printTroubleshootingFooter(r.output)
}

type reviewDecision int

const (
	reviewApply reviewDecision = iota
	reviewCancel
)

// plainReviewer shows the plan and asks one question, read as a line. It
// uses no cursor control, so it works in a pipe, over ssh and with a screen
// reader.
type plainReviewer struct {
	run *onboardRun
}

// Review shows plan and returns the plan to apply, which differs from the
// one given when the person changed something.
func (p *plainReviewer) Review(plan onboardPlan) (onboardPlan, reviewDecision, error) {
	r := p.run
	r.show(plan, true)
	for {
		applicable := applicableAgents(plan)
		answer, err := promptForTextInput(r.input, r.output, fmt.Sprintf("Set up %s? [Y/n/e]: ", agentCountLabel(applicable)))
		if err != nil {
			return plan, reviewCancel, fmt.Errorf("failed to read confirmation: %w", err)
		}
		switch strings.ToLower(strings.TrimSpace(answer)) {
		case "", "y", "yes":
			return plan, reviewApply, nil
		case "n", "no", "q", "quit":
			return plan, reviewCancel, nil
		case "explain", "?":
			r.explain(plan)
			continue
		case "e", "edit", "c", "change":
			if err := p.change(plan); err != nil {
				return plan, reviewCancel, err
			}
		default:
			fmt.Fprintln(r.output, "Choose one of the displayed options.") //nolint:errcheck
			continue
		}
		plan = r.plan()
		if applicableAgents(plan) == 0 {
			r.show(plan, false)
			return plan, reviewCancel, nil
		}
		r.show(plan, true)
	}
}

func (p *plainReviewer) askYesNo(question string, current bool) (bool, error) {
	answer, _, err := p.askYesNoChoice(question, current)
	return answer, err
}

// askYesNoChoice distinguishes an explicit answer from keeping a default.
func (p *plainReviewer) askYesNoChoice(question string, current bool) (bool, bool, error) {
	hint := "[y/N]"
	if current {
		hint = "[Y/n]"
	}
	answer, err := promptForTextInput(p.run.input, p.run.output, fmt.Sprintf("%s %s: ", question, hint))
	if err != nil {
		return current, false, fmt.Errorf("failed to read answer: %w", err)
	}
	switch strings.ToLower(strings.TrimSpace(answer)) {
	case "y", "yes":
		return true, true, nil
	case "n", "no":
		return false, true, nil
	}
	return current, false, nil
}

// eligibleForDefaultSetup includes fresh and previously offboarded installations.
func (r *onboardRun) eligibleForDefaultSetup(agent AgentConfig) bool {
	if !agent.IsOnboarded {
		return true
	}
	if remote := findManagedAgentForDiscovered(r.managed, agent); remote != nil {
		return managedAgentLooksStale(*remote)
	}
	local, err := loadLocalEnrollmentState(agent)
	return err == nil && local.OffboardArchived
}

// chooseAgents reads agent numbers, preserving the current selection on Enter.
// With mustAnswer there is no default: Enter or a mistyped number changes
// nothing and asks again.
func (p *plainReviewer) chooseAgents(mustAnswer bool) error {
	r := p.run
	if len(r.candidates) == 0 {
		return nil
	}
	var current []string
	for index, agent := range r.candidates {
		mark := " "
		if !r.sel.excluded[onboardAgentID(agent)] {
			mark = "x"
			current = append(current, strconv.Itoa(index+1))
		}
		fmt.Fprintf(r.output, "  [%s] %d  %s\n", mark, index+1, resolveAgentDisplayName(r.namedAgent(agent))) //nolint:errcheck
	}
	defaultChoice := "none"
	if len(current) > 0 {
		defaultChoice = strings.Join(current, ",")
	}
	question := fmt.Sprintf("Agents to set up (numbers, all or none) [%s]: ", defaultChoice)
	if mustAnswer {
		question = "Agents to set up (numbers such as 1,2, or all, or none): "
	}
	for {
		answer, err := promptForTextInput(r.input, r.output, question)
		if err != nil {
			return fmt.Errorf("failed to read answer: %w", err)
		}
		chosen, invalid := parseAgentChoice(answer, len(r.candidates))
		if invalid != "" {
			fmt.Fprintf(r.output, "  %q is not one of the numbers above; the selection is unchanged.\n", invalid) //nolint:errcheck
		}
		if chosen != nil {
			r.sel.excluded = map[string]bool{}
			for index, agent := range r.candidates {
				if !chosen[index] {
					r.sel.excluded[onboardAgentID(agent)] = true
				}
			}
			return nil
		}
		if !mustAnswer {
			return nil
		}
		fmt.Fprintln(r.output, "  Nothing is selected yet. Type the numbers of the agents to set up, all for every agent above, or none to stop.") //nolint:errcheck
	}
}

// parseAgentChoice reads "1,3", "all" or "none" for a list of count agents.
// It returns the chosen indexes, or nil for an empty or invalid answer, and
// the part that is not a listed number.
func parseAgentChoice(answer string, count int) (map[int]bool, string) {
	fields := strings.FieldsFunc(answer, func(c rune) bool { return c == ',' || c == ' ' })
	if len(fields) == 0 {
		return nil, ""
	}
	chosen := map[int]bool{}
	if len(fields) == 1 && strings.EqualFold(fields[0], "none") {
		return chosen, ""
	}
	if len(fields) == 1 && strings.EqualFold(fields[0], "all") {
		for index := 0; index < count; index++ {
			chosen[index] = true
		}
		return chosen, ""
	}
	for _, field := range fields {
		number, err := strconv.Atoi(field)
		if err != nil || number < 1 || number > count {
			return nil, field
		}
		chosen[number-1] = true
	}
	return chosen, ""
}

func (p *plainReviewer) chooseRunner() error {
	enabled, err := p.askYesNo("Install a Preloop runner on this machine?", p.run.runnerState() == capabilityStateOn)
	if err == nil {
		p.run.sel.Runner = &enabled
	}
	return err
}

func (p *plainReviewer) offerModelFallback(plan onboardPlan) (bool, error) {
	r := p.run
	changed := false
	for _, skipped := range plan.Skipped {
		if skipped.fallbackID == "" || r.sel.excluded[skipped.fallbackID] {
			continue
		}
		fmt.Fprintf(r.output, "%s: no usable model login was found.\n", skipped.Name)
		use, err := p.askYesNo("Set up "+skipped.Name+" without model spend?", false)
		if err != nil {
			return false, err
		}
		if use {
			r.sel.includeWithoutModel(skipped.fallbackID)
			changed = true
		}
	}
	return changed, nil
}

func (p *plainReviewer) change(plan onboardPlan) error {
	r := p.run
	if err := p.chooseAgents(false); err != nil {
		return err
	}

	previousLevel := r.sel.level()
	if err := r.chooseGoal(); err != nil {
		return err
	}
	if r.sel.ModelRouting {
		if r.sel.level() != previousLevel {
			plan = r.plan()
		}
		if _, err := p.offerModelFallback(plan); err != nil {
			return err
		}
	}
	if r.sel.Full {
		enabled, answered, err := p.askYesNoChoice("Allow prompts from the console?", r.sel.AgentControl)
		if err != nil {
			return err
		}
		if answered {
			r.sel.controlChosen = true
		}
		r.sel.AgentControl = enabled
		// An empty answer preserves each selected agent's existing gates.
		answer, err := promptForTextInput(r.input, r.output, "Install built-in tool approval hooks? [y/n, Enter keeps current choice]: ")
		if err != nil {
			return err
		}
		switch strings.ToLower(answer) {
		case "y", "yes", "n", "no":
			enable := strings.HasPrefix(strings.ToLower(answer), "y")
			r.sel.approvalsChosen = true
			r.sel.Approvals = &enable
			r.sel.RemoveApprovals = !enable
		}
		if rs := r.runnerState(); rs == capabilityStateOn || rs == capabilityStateOff {
			if err := p.chooseRunner(); err != nil {
				return err
			}
		}
	}
	return p.chooseProjects()
}

// nativeApprovalGatesInstalled reports whether Preloop's approval hooks are
// installed for agent now. Reading problems count as "not installed".
func nativeApprovalGatesInstalled(agent AgentConfig) bool {
	source := permissionSourceForAgent(agent)
	var events []string
	switch source {
	case permissionSourceCursor:
		events = []string{"beforeShellExecution", "beforeMCPExecution", "preToolUse"}
	case permissionSourceCopilotCLI:
		events = []string{"preToolUse"}
	case permissionSourceClaudeCode, permissionSourceCodexCLI, permissionSourceDevinCLI:
		events = []string{"PreToolUse", "PermissionRequest"}
	default:
		return false
	}
	path, err := approvalHookConfigPath(source)
	if err != nil {
		return false
	}
	doc, existed, err := loadJSONDocumentIfExists(path)
	if err != nil || !existed {
		return false
	}
	hooks, ok := asObjectMap(doc["hooks"])
	if !ok {
		return false
	}
	for _, event := range events {
		if strings.Contains(compactJSON(hooks[event]), permissionHookCommandMarker) {
			return true
		}
	}
	return false
}

// Explicit flags win over the environment. Reporting defaults to on.
func reportExtensionsDefault() bool {
	switch strings.ToLower(strings.TrimSpace(os.Getenv(discoveryReportEnv))) {
	case "0", "false", "no", "off":
		return false
	}
	return true
}
