package cmd

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strings"

	"github.com/preloop/preloop/cli/internal/config"
	"github.com/spf13/cobra"
)

var agentsDoctorCmd = &cobra.Command{
	Use:   "doctor [agent]",
	Short: "Inspect this machine for leftover Preloop settings",
	Args:  cobra.MaximumNArgs(1),
	RunE: func(cmd *cobra.Command, args []string) error {
		clean, _ := cmd.Flags().GetBool("clean")
		return runLocalAgentCleanup(cmd, args, clean, true)
	},
}

func runLocalAgentCleanup(cmd *cobra.Command, args []string, clean, doctor bool) error {
	agents, err := discoverAgentsWithAuth(io.Discard, false, false)
	if err != nil {
		return err
	}
	agents, err = withRecordedAgentPaths(agents, cmd.ErrOrStderr())
	if err != nil {
		return err
	}
	names, _ := cmd.Flags().GetStringSlice("agents")
	all, _ := cmd.Flags().GetBool("all")
	if len(names) > 0 && (all || len(args) > 0) {
		return errors.New("--agents cannot be combined with an agent argument or --all")
	}
	if len(args) > 0 {
		names = args
	}
	if len(names) > 0 {
		var selected []AgentConfig
		for _, name := range names {
			a, err := findDiscoveredAgent(agents, name)
			if err != nil {
				return err
			}
			selected = append(selected, a)
		}
		agents = selected
	}
	baseURL, _ := resolveConfiguredAPIURL()
	var failures []error
	for _, agent := range agents {
		err := inspectLocalAgent(agent, baseURL, doctor, clean, isAutoApprove(cmd), cmd.OutOrStdout(), offboardConfirmInput)
		if err != nil {
			failures = append(failures, err)
		}
	}
	return errors.Join(failures...)
}

// Discovery can miss an installation whose config was removed, or choose a
// different file when a side registration was created during setup.
func withRecordedAgentPaths(agents []AgentConfig, warnings io.Writer) ([]AgentConfig, error) {
	dir, err := config.GetConfigDir()
	if err != nil {
		return nil, err
	}
	dir = filepath.Join(dir, "agents", "state")
	files, err := os.ReadDir(dir)
	if errors.Is(err, os.ErrNotExist) {
		return agents, nil
	}
	if err != nil {
		return nil, err
	}
	var recorded []AgentConfig
	for _, file := range files {
		if !file.Type().IsRegular() || filepath.Ext(file.Name()) != ".json" {
			continue
		}
		var record localEnrollmentState
		raw, err := os.ReadFile(filepath.Join(dir, file.Name()))
		if err != nil || json.Unmarshal(raw, &record) != nil {
			// A selected installation still reads its own record during
			// cleanup. An unrelated unreadable record must not block it.
			fmt.Fprintf(warnings, "Warning: could not read local enrollment record %s; skipping it during discovery.\n", file.Name())
			continue
		}
		if record.ConfigPath != "" && record.AgentName != "" {
			if !slices.ContainsFunc(recorded, func(a AgentConfig) bool { return a.Name == record.AgentName && a.ConfigPath == record.ConfigPath }) {
				recorded = append(recorded, AgentConfig{Name: record.AgentName, ConfigPath: record.ConfigPath, DisplayName: record.DisplayName, RuntimePrincipalID: record.RuntimePrincipalID})
			}
		}
	}
	for _, a := range agents {
		if !slices.ContainsFunc(recorded, func(r AgentConfig) bool {
			return r.Name == a.Name && (r.ConfigPath == a.ConfigPath || isClaudeCodeAgent(a) && isClaudeCodeUserMCPConfig(a))
		}) {
			recorded = append(recorded, a)
		}
	}
	return recorded, nil
}

func inspectLocalAgent(agent AgentConfig, baseURL string, doctor, clean, yes bool, out io.Writer, input io.Reader) error {
	state, err := readLocalEnrollmentState(agent)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	active := state != nil && state.BackupPath != "" && state.RestoredAt == nil
	if state != nil && state.ManagedServerURL != "" {
		baseURL = state.ManagedServerURL
	}
	if active && doctor {
		fmt.Fprintf(out, "%s has a recorded local enrollment. To restore it, run preloop agents offboard %s --local-only.\n", agent.Name, shellQuoteAgentName(agent.Name))
		return nil
	}
	if active && clean {
		if !yes {
			ok, err := confirmActionAnswered(input, out, fmt.Sprintf("Restore local settings for %s? (y/N): ", agent.Name))
			if err != nil {
				return err
			}
			if !ok {
				return nil
			}
		}
		if state.CancelledLocallyPending {
			if err := restoreCancelledAttempt(agent, state); err != nil {
				return err
			}
			fmt.Fprintf(out, "%s: restored local settings from before the cancelled onboarding attempt.\n", agent.Name)
			return nil
		}
		if _, err := restoreAgentFromBackup(agent, state); err != nil {
			return err
		}
		if err := saveLocalEnrollmentState(state); err != nil {
			return err
		}
		fmt.Fprintf(out, "%s: restored local settings. Run preloop agents offboard %s when connected to archive the server enrollment and revoke its key.\n", agent.Name, shellQuoteAgentName(agent.Name))
		return nil
	}
	changes, err := orphanedAgentConfig(agent, baseURL)
	if err != nil {
		return err
	}
	if len(changes) == 0 {
		if doctor {
			fmt.Fprintf(out, "%s: no leftover Preloop configuration found.\n", agent.Name)
		}
		return nil
	}
	for _, change := range changes {
		fmt.Fprintf(out, "%s: %s in %s\n", agent.Name, strings.Join(change.fields, ", "), filepath.Base(change.path))
	}
	if !clean {
		fmt.Fprintf(out, "To remove these entries, run preloop agents doctor %s --clean.\n", shellQuoteAgentName(agent.Name))
		return nil
	}
	if !doctor && !yes {
		ok, err := confirmActionAnswered(input, out, "Remove these local entries? (y/N): ")
		if err != nil {
			return err
		}
		if !ok {
			return nil
		}
	}
	if err := cleanOrphanedAgentConfig(changes); err != nil {
		return err
	}
	fmt.Fprintf(out, "%s: removed leftover Preloop entries.\n", agent.Name)
	return nil
}

func cleanOrphanedAgentConfig(changes []orphanConfigChange) error {
	for _, change := range changes {
		if err := writeAgentConfigDocument(AgentConfig{ConfigPath: change.path}, change.desired); err != nil {
			return err
		}
	}
	return nil
}

type orphanConfigChange struct {
	path    string
	fields  []string
	desired map[string]any
}

// Without a receipt a generic telemetry preference, Bedrock selection or
// provider credential has no provable owner. Only match product-specific
// entries and never copy credentials back from an older enrollment.
func orphanedAgentConfig(agent AgentConfig, baseURL string) ([]orphanConfigChange, error) {
	// Entries that predate a completed local restore belong to the user.
	// Keep them while still detecting new orphans in the same file.
	originals := configSnapshot{}
	state, err := readLocalEnrollmentState(agent)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return nil, err
	}
	if state != nil && state.RestoredAt != nil {
		if err := visitConfigWrites(state, func(writes []configWrite) error {
			for _, w := range writes {
				originals[w.Path] = w.Before
			}
			return nil
		}); err != nil {
			return nil, err
		}
	}
	paths := []string{agent.ConfigPath}
	if isClaudeCodeAgent(agent) {
		paths = append(paths, claudeMCPPath(agent), claudeUserSettingsPath())
	}
	if hook, err := approvalHookConfigPath(permissionSourceForAgent(agent)); err == nil && hook != "" {
		paths = append(paths, hook)
	}
	sort.Strings(paths)
	fingerprint := ""
	if isClaudeCodeAgent(agent) {
		doc, _ := loadJSONDocument(claudeUserSettingsPath())
		if token := lookupString(doc, "env", "ANTHROPIC_API_KEY"); strings.HasPrefix(token, "agt_") {
			fingerprint = claudeAPIKeyFingerprint(token)
		}
	}
	var changes []orphanConfigChange
	for _, path := range slices.Compact(paths) {
		img, err := readConfigImage(path)
		if err != nil {
			return nil, err
		}
		if !img.Exists {
			continue
		}
		doc, err := recoveryDocument(path, img.Data)
		if err != nil {
			return nil, fmt.Errorf("could not inspect %s: %w", filepath.Base(path), err)
		}
		var fields []string
		if fingerprint != "" && path == claudeMCPPath(agent) {
			responses, _ := asObjectMap(doc["customApiKeyResponses"])
			approved := interfaceListToStrings(responses["approved"])
			if containsString(approved, fingerprint) {
				responses["approved"] = stringsToInterfaceList(removeString(approved, fingerprint))
				fields = append(fields, "gateway key approval")
			}
		}
		for _, container := range mcpServerContainers(doc) {
			raw, exists := container["preloop"]
			if !exists {
				continue
			}
			def, ok := mcpDefFromRawServer(raw)
			if ok && (urlPointsAtPreloop(def.URL, baseURL) || strings.HasPrefix(manualMCPBearer(map[string]any{"mcpServers": container}), "agt_")) {
				delete(container, "preloop")
				fields = append(fields, "Preloop MCP registration")
			}
		}
		if isClaudeCodeAgent(agent) {
			env, _ := asObjectMap(doc["env"])
			fields = append(fields, removeOrphanedClaudeEnv(env, baseURL)...)
		}
		if isCodexCLIAgent(agent) {
			providers, _ := asObjectMap(doc["model_providers"])
			if urlPointsAtPreloop(lookupString(providers, "preloop", "base_url"), baseURL) {
				delete(providers, "preloop")
				fields = append(fields, "model_providers.preloop")
				if lookupString(doc, "model_provider") == "preloop" {
					delete(doc, "model_provider")
					fields = append(fields, "model_provider")
				}
			}
		}
		if documentHasPreloopHooks(doc) {
			hooksDoc := map[string]any{"hooks": doc["hooks"]}
			stripped := stripPreloopFromDocument(AgentConfig{}, hooksDoc, nil, "")
			if hooks, ok := stripped["hooks"]; ok {
				doc["hooks"] = hooks
			} else {
				delete(doc, "hooks")
			}
			fields = append(fields, "Preloop hooks")
		}
		if original := originals[path]; len(fields) > 0 && original.Exists {
			baseline, err := recoveryDocument(path, original.Data)
			if err != nil {
				return nil, err
			}
			live, err := recoveryDocument(path, img.Data)
			if err != nil {
				return nil, err
			}
			// Remove matching candidates from the original in memory, then
			// put those same entries back in the proposed clean document.
			remainder := undoConfigValue(doc, live, baseline)
			desired := undoConfigValue(baseline, remainder, doc).(map[string]any)
			if configValuesEqual(desired, live) {
				continue
			}
			if !configValuesEqual(desired, doc) {
				fields = []string{"leftover Preloop configuration"}
			}
			doc = desired
		}
		if len(fields) > 0 {
			changes = append(changes, orphanConfigChange{path, fields, doc})
		}
	}
	return changes, nil
}

func removeOrphanedClaudeEnv(env map[string]any, baseURL string) []string {
	var fields []string
	if urlPointsAtPreloop(lookupString(env, "ANTHROPIC_BASE_URL"), baseURL) {
		delete(env, "ANTHROPIC_BASE_URL")
		fields = append(fields, "env.ANTHROPIC_BASE_URL")
	}
	if strings.HasPrefix(lookupString(env, "ANTHROPIC_API_KEY"), "agt_") {
		delete(env, "ANTHROPIC_API_KEY")
		fields = append(fields, "env.ANTHROPIC_API_KEY")
	}
	if name := lookupString(env, "ANTHROPIC_CUSTOM_MODEL_OPTION_NAME"); strings.HasPrefix(name, "Preloop ") {
		delete(env, "ANTHROPIC_CUSTOM_MODEL_OPTION_NAME")
		fields = append(fields, "env.ANTHROPIC_CUSTOM_MODEL_OPTION_NAME")
		if lookupString(env, "ANTHROPIC_CUSTOM_MODEL_OPTION") == strings.TrimPrefix(name, "Preloop ") {
			delete(env, "ANTHROPIC_CUSTOM_MODEL_OPTION")
			fields = append(fields, "env.ANTHROPIC_CUSTOM_MODEL_OPTION")
		}
	}
	return fields
}
