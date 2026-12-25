package cmd

import (
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
)

func (r *onboardRun) showReview(plan onboardPlan) {
	fmt.Fprintf(r.output, "Review setup (%s)\n", r.sel.level())
	hasControl := false
	for _, agent := range plan.Agents {
		if agent.Blocked != "" {
			continue
		}
		fmt.Fprintf(r.output, "  [x] %s", agent.DisplayName)
		if r.sel.withoutModel[onboardAgentID(agent.Agent)] {
			fmt.Fprint(r.output, " (without model spend)")
		}
		if agent.Archived {
			fmt.Fprint(r.output, " (set up again)")
		} else if agent.Reonboard {
			fmt.Fprint(r.output, " (already onboarded)")
		}
		if agent.state != nil && !agent.state.opts.NoAgentControl && supportsAgentControlChannel(agent.Agent) {
			hasControl = true
		}
		if agent.state != nil && agent.state.controlUnavailable != "" {
			fmt.Fprint(r.output, " (console prompts need Node.js 20+)")
		}
		if agent.Manual {
			fmt.Fprint(r.output, " (manual change required)")
		}
		fmt.Fprintln(r.output)
		if agent.state != nil && agent.state.organizationRouting {
			fmt.Fprintln(r.output, "      "+organizationRouteNotice)
		}
		if agent.state != nil && agent.state.mcp.ManagedModelAlias != "" {
			if u := agent.state.upstream; u != nil && u.seatLine != "" {
				fmt.Fprintln(r.output, "      "+u.seatLine)
			}
			if line := agent.state.claudeProviderLine(); line != "" {
				fmt.Fprintln(r.output, "      "+line)
			}
			agent.state.writeOrgPolicyReview(r.output)
			if agent.state.opts.AddAllowedModel {
				fmt.Fprintf(r.output, "      adds %s to this agent's allowed models\n", agent.ModelAlias)
			}
		}
		if agent.state != nil && agent.state.opts.ImportMCPServers && len(agent.state.syncAgent.MCPServers) > 0 {
			fmt.Fprintf(r.output, "      Import existing MCP servers: %s.\n", strings.Join(sortedServerNames(agent.state.syncAgent.MCPServers), ", "))
		}
		if r.sel.Full && agent.state != nil && isApprovalHookSupportedAgent(agent.Agent) {
			fmt.Fprintf(r.output, "      Built-in approval hooks %s.\n", onOff(agent.state.opts.Approvals))
		}
		for _, custody := range agent.Custody {
			if custody.RequiredImport && !custody.SubscriptionTransfer {
				fmt.Fprintf(r.output, "      Preloop will store %s for this agent.\n", custody.Kind)
			}
		}
		for _, d := range agent.Disclosures {
			switch d.ID {
			case disclosureSubscriptionCustody:
				if d.IdentityHint {
					fmt.Fprintln(r.output, "      "+subscriptionIdentityDisclosure)
				}
				if agent.state != nil && agent.state.upstream != nil && agent.state.upstream.CredentialSource == claudeOAuthSourceEnv {
					fmt.Fprintln(r.output, "      Preloop will store the access token from "+claudeOAuthTokenEnvName+".")
				} else if isClaudeCodeAgent(agent.Agent) {
					fmt.Fprintln(r.output, "      Preloop will store the access token. Claude Code keeps its refresh token.")
				} else {
					fmt.Fprintln(r.output, "      Preloop will store and refresh this subscription login.")
				}
			case disclosureManagedSettingsLoss:
				fmt.Fprintln(r.output, "      Claude Code stops fetching organization settings while model calls use the gateway.")
			case disclosureBedrockOverridden, disclosureApprovalsPause:
				// Choosing approval hooks must say what they will do.
				writeWrapped(r.output, "      ", "      ", d.Short, detectTermCaps(r.output, false).Width)
			}
		}
	}
	for _, agent := range plan.Agents {
		if agent.Blocked != "" {
			reason := strings.TrimPrefix(agent.Blocked, agent.DisplayName+": ")
			if agent.state != nil && agent.state.blocked != nil {
				if r.autoApprove && strings.Contains(agent.Blocked, "unattended subscription OAuth transfer") {
					reason = "Subscription transfer needs interactive approval"
				}
			}
			r.skippedLine(agent.Agent.Name, reason)
		}
	}
	if r.sel.AgentControl && hasControl {
		fmt.Fprintln(r.output, "  Also enable prompts from the console.")
	}
	for _, d := range plan.Disclosures {
		if d.ID == disclosureExtensionReport {
			fmt.Fprintln(r.output, "  "+d.Short)
			fmt.Fprintln(r.output, "  "+d.DocsURL)
			r.showProjectRows()
		}
	}
	if rs := r.runnerState(); rs == capabilityStateOn || rs == capabilityStateLocked {
		fmt.Fprintln(r.output, "  Install the Preloop runner to run flows on this machine.")
	}
	for _, agent := range r.candidates {
		if r.sel.excluded[onboardAgentID(agent)] {
			r.skippedLine(agent.Name, "Left out of this setup")
		}
	}
	for _, agent := range plan.Skipped {
		reason := agent.Reason
		if agent.fallbackID != "" && r.interactive() {
			reason += " (e: continue without model spend)"
		}
		r.skippedLine(agent.Name, reason)
	}
	if r.interactive() {
		fmt.Fprintln(r.output, "  e edit setup   ? explain")
	}
}

// claudeProviderLine names a Claude model that onboarding picked from a provider
// other than Anthropic, since nobody chose it.
func (s *enrollmentPlanState) claudeProviderLine() string {
	model := s.gatewayHints.SelectedAIModel
	if model == nil || s.opts.PreferredModel != "" ||
		(!isClaudeCodeAgent(s.agent) && !isClaudeDesktopAgent(s.agent)) {
		return ""
	}
	choice := gatewayModelChoice{Alias: s.mcp.ManagedModelAlias, Model: model}
	family := gatewayModelChoiceFamily(choice)
	if family == "anthropic" || !isClaudeModelChoice(choice) {
		return ""
	}
	return fmt.Sprintf("Uses the account's Claude model on %s: %s. Pass --model <alias> to use another.",
		family, strings.TrimPrefix(choice.Alias, "preloop/"))
}

func (r *onboardRun) skippedLine(name, reason string) {
	line := fmt.Sprintf("  [ ] %s — %s", name, reason)
	if r.caps.Colour {
		line = "\x1b[2m" + line + "\x1b[0m"
	}
	fmt.Fprintln(r.output, line)
}

func (r *onboardRun) shortReceipt(outcomes []agentOnboardingOutcome, receipts []agentReceipt) {
	var names, ids []string
	var control, undoName string
	anySpend := false
	claudeRouted := false
	codexHooks := false
	var effectiveLevels []string
	for _, outcome := range outcomes {
		if outcome.Status != agentOnboardingStatusOnboarded && outcome.Status != agentOnboardingStatusPartial {
			continue
		}
		label := resolveAgentDisplayName(outcome.Agent)
		if outcome.Status == agentOnboardingStatusPartial {
			label += " (partial: " + compactSummaryReason(outcome) + ")"
		}
		if undoName == "" {
			undoName = outcome.Agent.Name
		}
		opts := r.optionsFor(outcome.Agent)
		actualLevel := opts.Level
		anySpend = anySpend || !opts.NoModelRouting
		claudeRouted = claudeRouted || (isClaudeCodeAgent(outcome.Agent) && !opts.NoModelRouting)
		codexHooks = codexHooks || (opts.Approvals && permissionSourceForAgent(outcome.Agent) == permissionSourceCodexCLI)
		if r.sel.Full {
			actualLevel = "full onboarding"
			if opts.NoModelRouting {
				actualLevel += " without model routing"
			}
		}
		effectiveLevels = append(effectiveLevels, actualLevel)
		names = append(names, label)
		ids = append(ids, onboardAgentID(outcome.Agent))
		if control == "" && supportsAgentControlChannel(outcome.Agent) {
			control = shellQuoteAgentName(outcome.Agent.Name)
		}
	}
	if len(names) == 0 {
		return
	}
	level := effectiveLevels[0]
	mixed := false
	for _, actual := range effectiveLevels {
		if actual != level {
			mixed = true
			break
		}
	}
	if mixed {
		for i, actual := range effectiveLevels {
			names[i] += " (" + actual + ")"
		}
		fmt.Fprintf(r.output, "Set up %s.\n", strings.Join(names, ", "))
	} else {
		fmt.Fprintf(r.output, "Set up %s for %s.\n", level, strings.Join(names, ", "))
	}
	if claudeRouted {
		fmt.Fprintln(r.output, "Claude Code disables claude.ai connectors while Preloop routes model calls.")
	}
	if codexHooks {
		// Onboarding with --level discards the detail output, so the step
		// the person must take in Codex goes in the receipt.
		fmt.Fprintln(r.output, strings.TrimSpace(codexHookTrustNote))
	}
	if len(receipts) > 0 && receipts[0].BackupPath != "" {
		path := filepath.Dir(receipts[0].BackupPath)
		if len(names) > 1 {
			path = filepath.Dir(path)
		}
		if home, err := os.UserHomeDir(); err == nil && strings.HasPrefix(path, home+string(os.PathSeparator)) {
			path = "~" + strings.TrimPrefix(path, home)
		}
		fmt.Fprintln(r.output, "Backup:", path)
	}
	undo := shellQuoteAgentName(undoName)
	if len(names) > 1 {
		undo = "--agents " + strings.Join(ids, ",")
	}
	fmt.Fprintln(r.output, "Undo: preloop agents offboard", undo)
	base := strings.TrimRight(r.baseURL, "/")
	if anySpend {
		fmt.Fprintln(r.output, "See model spend:", base+"/console/cost/spend")
	} else {
		fmt.Fprintln(r.output, "Add your first server:", base+"/console/tools")
	}
	if control != "" && !r.sel.AgentControl {
		fmt.Fprintln(r.output, "Send prompts from the console? preloop agents control enable", control)
	}
	if r.runnerState() == capabilityStateOff {
		fmt.Fprintln(r.output, "Run flows here: preloop runner setup")
	}
}

// Some runtimes expose native tools or MCP only through a control plugin.
// Offer the levels their local configuration can implement independently.
func (r *onboardRun) unavailableReason(agent AgentConfig) string {
	if isExtensionHarness(agent) && !r.sel.AgentControl {
		return "This runtime requires a plugin"
	}
	if isClaudeDesktopAgent(agent) && resolveClaudeDesktopBridgeRuntime() != nil {
		return "Node needed for MCP bridge"
	}
	if !r.sel.Full && r.sel.level() != "tools" && !isApprovalHookSupportedAgent(agent) {
		return "Built-in tool hooks unavailable here"
	}
	if !r.sel.Full && r.sel.ModelRouting && supportLevelForAgent(agent) != agentSupportLevelFull {
		return "Model spend unavailable for agent"
	}
	return ""
}

func previousOnboardingLevel(state *localEnrollmentState) string {
	if state.Level != "" {
		return state.Level
	}
	if !state.ModelRoutingDisabled {
		return "spend"
	}
	return "native"
}

func claudeMCPPath(agent AgentConfig) string {
	if isClaudeCodeUserMCPConfig(agent) {
		return agent.ConfigPath
	}
	return claudeUserConfigPath(agent)
}

// Preserve just the replaced entry. The user file also holds unrelated
// settings which Claude can change between setup and undo.
func backupClaudeMCPEntry(agent AgentConfig, state *localEnrollmentState) error {
	if state.MCPBackupPath != "" {
		return nil
	}
	doc, exists, err := loadJSONDocumentIfExists(claudeMCPPath(agent))
	if err != nil {
		return err
	}
	servers, _ := asObjectMap(doc["mcpServers"])
	backup := map[string]interface{}{"file_existed": exists, "container_existed": servers != nil}
	if entry, ok := servers["preloop"]; ok {
		backup["entry"] = entry
	}
	path := state.BackupPath + ".mcp.json"
	if err := writeJSONDocument(path, backup); err != nil {
		return err
	}
	state.MCPBackupPath = path
	return nil
}

func restoreClaudeMCPEntry(agent AgentConfig, state *localEnrollmentState) error {
	backup, err := loadJSONDocument(state.MCPBackupPath)
	if err != nil {
		return err
	}
	path := claudeMCPPath(agent)
	doc, _, err := loadJSONDocumentIfExists(path)
	if err != nil {
		return err
	}
	if entry, ok := backup["entry"]; ok {
		ensureObjectPath(doc, "mcpServers")["preloop"] = entry
	} else if servers, ok := asObjectMap(doc["mcpServers"]); ok {
		delete(servers, "preloop")
		if len(servers) == 0 && backup["container_existed"] != true {
			delete(doc, "mcpServers")
		}
	} else {
		return nil
	}
	if len(doc) == 0 && backup["file_existed"] != true {
		if err := os.Remove(path); err != nil && !os.IsNotExist(err) {
			return err
		}
		return nil
	}
	return writeJSONDocument(path, doc)
}

// Retain ownership across an upgrade or a repeat setup so undo still restores
// the original baseline and only offers resources created by this installation.
func recordSetupLevel(state *localEnrollmentState, opts managedEnrollmentOptions, added []string) {
	if state.Level != "spend" && (state.Level != "native" || opts.Level != "tools") {
		state.Level = opts.Level
	}
	state.ControlEnabled = state.ControlEnabled || !opts.NoAgentControl
	state.ModelRoutingDisabled = opts.NoModelRouting && state.Level != "spend"
	for _, name := range added {
		if !containsString(state.ImportedServers, name) {
			state.ImportedServers = append(state.ImportedServers, name)
		}
	}
}

func cleanupCandidatesForSetup(client *api.Client, agent managedAgentSummary, state *localEnrollmentState, modelPolicy, serverPolicy string) ([]offboardCleanupCandidate, error) {
	includeModels := modelPolicy != offboardCleanupNo
	if state != nil && state.Level != "" {
		agent.ManagedMCPServers = state.ImportedServers
		includeModels = includeModels && !state.ModelRoutingDisabled
	}
	if serverPolicy == offboardCleanupNo {
		agent.ManagedMCPServers = nil
	}
	if !includeModels && len(agent.ManagedMCPServers) == 0 {
		return nil, nil
	}
	return collectOffboardCleanupCandidates(client, agent, includeModels)
}

// Restore the user's original bytes when possible. If another setting changed
// since setup, restore only the preloop entry in the live document.
func restoreToolsConfig(agent AgentConfig, state *localEnrollmentState, original []byte) error {
	before := map[string]interface{}{}
	if len(original) > 0 {
		backed := agent
		backed.ConfigPath = state.BackupPath
		var err error
		before, err = loadAgentConfigDocument(backed)
		if err != nil {
			return err
		}
	}
	live, err := loadAgentConfigDocument(agent)
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		return err
	}
	servers := lookupMCPServerContainer(live)
	if _, ok := servers["preloop"]; !ok {
		return nil
	}
	if old, ok := lookupMCPServerContainer(before)["preloop"]; ok {
		servers["preloop"] = old
	} else {
		delete(servers, "preloop")
	}
	// Strip only containers introduced for our now-removed entry.
	for _, key := range []string{"mcp", "mcp_servers", "mcpServers", "servers"} {
		container, ok := asObjectMap(live[key])
		if !ok {
			continue
		}
		previous, _ := asObjectMap(before[key])
		if key == "mcp" {
			if nested, ok := asObjectMap(container["servers"]); ok && len(nested) == 0 && previous["servers"] == nil {
				delete(container, "servers")
			}
		}
		if len(container) == 0 && previous == nil {
			delete(live, key)
		}
	}
	if reflect.DeepEqual(before, live) {
		if !state.ConfigExisted {
			return os.Remove(agent.ConfigPath)
		}
		return os.WriteFile(agent.ConfigPath, original, 0600)
	}
	return writeAgentConfigDocument(agent, live)
}
