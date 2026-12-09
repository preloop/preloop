package cmd

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strings"

	toml "github.com/pelletier/go-toml/v2"
	json5 "github.com/yosuke-furukawa/json5/encoding/json5"
	"gopkg.in/yaml.v3"
)

// Recovery images live only in private local backup files. The server and
// status output receive neither the original settings nor installed secrets.
type configImage struct {
	Exists bool
	Data   []byte
	Mode   os.FileMode
}

type configWrite struct {
	Path          string
	Before, After configImage
}

func readConfigImage(path string) (configImage, error) {
	if path == claudeDesktopWindowsPolicyKey && runtimeGOOSForRoute() == "windows" {
		return readDesktopPolicyImage()
	}
	info, err := os.Stat(path)
	if errors.Is(err, os.ErrNotExist) {
		return configImage{}, nil
	}
	if err != nil {
		return configImage{}, err
	}
	if !info.Mode().IsRegular() {
		return configImage{}, fmt.Errorf("expected a regular file at %s", path)
	}
	data, err := os.ReadFile(path)
	return configImage{true, data, info.Mode().Perm()}, err
}

func enrollmentConfigPaths(agent AgentConfig, opts managedEnrollmentOptions) []string {
	paths := []string{agent.ConfigPath}
	add := func(path string, err error) {
		if err == nil && path != "" && !slices.Contains(paths, path) {
			paths = append(paths, path)
		}
	}
	if source := permissionSourceForAgent(agent); source != "" && !isExtensionHarness(agent) {
		add(approvalHookConfigPath(source))
		add(permissionHookCredentialPath(agent))
	}
	switch {
	case isClaudeDesktopAgent(agent) && !opts.NoModelRouting:
		goos := runtimeGOOSForRoute()
		if dir, err := claudeDesktopGatewayCredentialCacheDir(); err == nil {
			add(filepath.Join(dir, "claude-desktop.json"), nil)
		}
		if artifact, _, ok := claudeDesktopDeviceRouteArtifact(goos, ""); ok {
			if dir, err := claudeDesktopStageDir(); err == nil {
				add(filepath.Join(dir, artifact.Name), nil)
			}
		}
		if dest, ok := claudeDesktopManagedConfigDestination(goos, claudeDesktopCurrentUser()); ok {
			add(dest, nil)
		}
	case isClaudeCodeAgent(agent):
		add(claudeMCPPath(agent), nil)
		if root, err := claudeMCPProjectRoot(); err == nil {
			path := filepath.Join(root, ".mcp.json")
			if info, err := os.Stat(path); err == nil && info.Mode().IsRegular() {
				add(path, nil)
			}
		}
		add(claudeUserSettingsPath(), nil)
		add(claudeUserMCPConfigPath(), nil)
		add(humanItemsStatePath(), nil)
		if !opts.NoAgentControl {
			add(claudeControlConfigPath(), nil)
			add(claudeControlOwnershipPath())
		}
	case isCodexCLIAgent(agent):
		if !opts.NoAgentControl {
			add(codexControlConfigPath(), nil)
			add(agentControlSidecarServiceFile(codexAgentControlSidecarSpec()), nil)
		}
	case isOpenCodeAgent(agent):
		add(openCodeUserConfigPath(), nil)
		if !opts.NoAgentControl {
			add(agentControlSidecarServiceFile(openCodeAgentControlSidecarSpec()), nil)
		}
	case isExtensionHarness(agent):
		if runtimeSessionSourceTypeForAgent(agent.Name) == "pi" {
			add(filepath.Join(filepath.Dir(agent.ConfigPath), "extensions", "preloop", "index.ts"), nil)
		} else {
			add(filepath.Join(filepath.Dir(agent.ConfigPath), "cordis.patch.yml"), nil)
		}
	}
	if isCodexCLIAgent(agent) || isGeminiCLIAgent(agent) {
		command := "codex"
		if isGeminiCLIAgent(agent) {
			command = "gemini"
		}
		add(managedAgentRuntimeEnvPath(command + "-cli.env"))
		add(managedAgentLauncherPath(command))
	}
	return paths
}

type configSnapshot map[string]configImage

func captureConfig(paths []string) (configSnapshot, error) {
	snapshot := configSnapshot{}
	for _, path := range paths {
		img, err := readConfigImage(path)
		if err != nil {
			return nil, err
		}
		snapshot[path] = img
	}
	return snapshot, nil
}

func (s configSnapshot) writes() ([]configWrite, error) {
	var writes []configWrite
	for path, before := range s {
		after, err := readConfigImage(path)
		if err != nil {
			return nil, err
		}
		if before.Exists != after.Exists || before.Mode != after.Mode || !bytes.Equal(before.Data, after.Data) {
			writes = append(writes, configWrite{path, before, after})
		}
	}
	slices.SortFunc(writes, func(a, b configWrite) int { return strings.Compare(a.Path, b.Path) })
	return writes, nil
}

func (s configSnapshot) rollback() error {
	writes, err := s.writes()
	if err != nil {
		return err
	}
	return undoConfigWrites(writes)
}

func storeConfigWrites(state *localEnrollmentState, writes []configWrite) error {
	data, err := json.Marshal(writes)
	if err != nil {
		return err
	}
	file, err := os.CreateTemp(filepath.Dir(state.BackupPath), ".config-writes-*.json")
	if err != nil {
		return err
	}
	_, err = file.Write(data)
	err = errors.Join(err, file.Close())
	if err != nil {
		_ = os.Remove(file.Name())
		return err
	}
	state.ConfigWriteFiles = append(state.ConfigWriteFiles, file.Name())
	return nil
}

// A completed undo no longer needs the installed image, which can contain
// the enrollment credential. Keep the original user backup separately.
func discardConfigWrites(state *localEnrollmentState, files []string) error {
	var failures []error
	for _, path := range files {
		if filepath.Dir(path) != filepath.Dir(state.BackupPath) || !strings.HasPrefix(filepath.Base(path), ".config-writes-") {
			return errors.New("invalid local recovery file path")
		}
		if err := os.Remove(path); err != nil && !errors.Is(err, os.ErrNotExist) {
			failures = append(failures, err)
		}
	}
	return errors.Join(failures...)
}

func visitConfigWrites(state *localEnrollmentState, visit func([]configWrite) error) error {
	for i := len(state.ConfigWriteFiles) - 1; i >= 0; i-- {
		data, err := os.ReadFile(state.ConfigWriteFiles[i])
		if err != nil {
			return err
		}
		var writes []configWrite
		if err := json.Unmarshal(data, &writes); err != nil {
			return err
		}
		if err := visit(writes); err != nil {
			return err
		}
	}
	return nil
}

func restoreRecordedWrites(state *localEnrollmentState) error {
	return visitConfigWrites(state, undoConfigWrites)
}

// A cancelled manual re-enrollment owns only its latest set of writes.
func restoreCancelledAttempt(agent AgentConfig, state *localEnrollmentState) error {
	if state.PendingPrior == nil || len(state.ConfigWriteFiles) == 0 {
		return errors.New("missing cancellation recovery record")
	}
	last := *state
	last.ConfigWriteFiles = last.ConfigWriteFiles[len(last.ConfigWriteFiles)-1:]
	if err := restoreRecordedWrites(&last); err != nil {
		return err
	}
	path, err := localEnrollmentStatePath(agent.Name, agent.ConfigPath)
	if err != nil {
		return err
	}
	current, err := readConfigImage(path)
	if err != nil {
		return err
	}
	if err := (configWrite{path, *state.PendingPrior, current}).undo(); err != nil {
		return err
	}
	return discardConfigWrites(state, last.ConfigWriteFiles)
}

func recordedRemoval(state *localEnrollmentState, path string, current configImage) (configImage, error) {
	err := visitConfigWrites(state, func(writes []configWrite) error {
		for _, w := range writes {
			if w.Path == path {
				var err error
				current, err = w.restored(current)
				if err != nil {
					return err
				}
			}
		}
		return nil
	})
	return current, err
}

func undoConfigWrites(writes []configWrite) error {
	var failures []error
	for _, w := range writes {
		if err := w.undo(); err != nil {
			failures = append(failures, fmt.Errorf("restore %s: %w", w.Path, err))
		}
	}
	return errors.Join(failures...)
}

func (w configWrite) undo() error {
	current, err := readConfigImage(w.Path)
	if err != nil {
		return err
	}
	if w.Path == claudeDesktopWindowsPolicyKey && runtimeGOOSForRoute() == "windows" {
		return restoreDesktopPolicyImage(w, current)
	}
	target, err := w.restored(current)
	if err != nil {
		return err
	}
	if reflect.DeepEqual(target, current) {
		return nil
	}
	if !target.Exists && current.Exists && !w.Before.Exists && bytes.Equal(w.After.Data, current.Data) {
		goos := runtimeGOOSForRoute()
		dest, ok := claudeDesktopManagedConfigDestination(goos, claudeDesktopCurrentUser())
		if ok && goos != "windows" && w.Path == dest {
			policy := readClaudeDesktopManagedConfigFile(goos, dest)
			base, direct := strings.CutSuffix(policy["inferenceGatewayBaseUrl"], "/anthropic")
			artifact, _, installable := claudeDesktopDeviceRouteArtifact(goos, base)
			if !direct || !installable || !bytes.Equal(current.Data, []byte(artifact.Content)) {
				return errors.New("Desktop policy differs from the CLI route; administrator review required")
			}
			return uninstallClaudeDesktopRouteArtifact(goos, dest, nil, false)
		}
	}
	if current.Exists {
		if err := openForAppendProbe(w.Path); err != nil {
			return err
		}
	}
	if !target.Exists {
		if !current.Exists {
			return nil
		}
		for _, spec := range []agentControlSidecarSpec{codexAgentControlSidecarSpec(), openCodeAgentControlSidecarSpec()} {
			if w.Path == agentControlSidecarServiceFile(spec) {
				return removeAgentControlSidecarService(spec)
			}
		}
		return os.Remove(w.Path)
	}
	if !current.Exists {
		if err := os.MkdirAll(filepath.Dir(w.Path), 0700); err != nil {
			return err
		}
	}
	path := w.Path
	if resolved, err := filepath.EvalSymlinks(path); err == nil {
		path = resolved
	}
	if err := writeFileAtomic(path, target.Data, target.Mode); err != nil {
		if !current.Exists {
			return err
		}
		if err := writeExistingFileInPlace(path, target.Data); err != nil {
			return err
		}
		return os.Chmod(path, target.Mode)
	}
	return nil
}

func (w configWrite) restored(current configImage) (configImage, error) {
	target := w.Before
	if current.Exists != w.After.Exists {
		return current, nil
	}
	if !bytes.Equal(current.Data, w.After.Data) {
		if bytes.Equal(current.Data, w.Before.Data) {
			return current, nil
		}
		before, err := recoveryDocument(w.Path, w.Before.Data)
		if err != nil {
			return current, err
		}
		after, err := recoveryDocument(w.Path, w.After.Data)
		if err != nil {
			return current, err
		}
		doc, err := recoveryDocument(w.Path, current.Data)
		if err != nil {
			return current, err
		}
		next := undoConfigValue(before, after, doc)
		if reflect.DeepEqual(next, doc) {
			return current, nil
		}
		if obj, ok := next.(map[string]any); ok && !reflect.DeepEqual(before, obj) && (len(obj) > 0 || w.Before.Exists) {
			target = current
			target.Data, err = encodeRecoveryDocument(w.Path, obj)
			if err != nil {
				return current, err
			}
		}
	}
	if current.Mode != w.After.Mode && current.Exists {
		target.Mode = current.Mode
	}
	return target, nil
}

func recoveryDocument(path string, data []byte) (map[string]any, error) {
	if len(bytes.TrimSpace(data)) == 0 {
		return map[string]any{}, nil
	}
	switch filepath.Ext(path) {
	case ".toml":
		return parseDocumentFromTOML(data)
	case ".yaml", ".yml":
		return decodeHermesYAMLDocument(data)
	case ".json", ".json5":
		var doc map[string]any
		decoder := json.NewDecoder(bytes.NewReader(data))
		decoder.UseNumber()
		if err := decoder.Decode(&doc); err == nil && doc != nil && json.Valid(data) {
			return doc, nil
		}
		if err := json5.Unmarshal(data, &doc); err == nil && doc != nil {
			return doc, nil
		}
	}
	return nil, errors.New("file changed since onboarding; preserved it for manual recovery")
}

func encodeRecoveryDocument(path string, doc map[string]any) ([]byte, error) {
	switch filepath.Ext(path) {
	case ".toml":
		return toml.Marshal(doc)
	case ".yaml", ".yml":
		return yaml.Marshal(doc)
	default:
		data, err := json.MarshalIndent(doc, "", "  ")
		return append(data, '\n'), err
	}
}

// A missing key is distinct from an explicitly configured JSON null.
type absentConfigKey struct{}

func configValue(m map[string]any, k string) any {
	if v, ok := m[k]; ok {
		return v
	}
	return absentConfigKey{}
}

// Undo the before-to-after changes still present in current. In particular,
// a user can append a hook or replace a managed value between enrollments.
func undoConfigValue(before, after, current any) any {
	if reflect.DeepEqual(before, after) {
		return current
	}
	if reflect.DeepEqual(current, after) {
		return before
	}
	b, bMap := before.(map[string]any)
	a, aMap := after.(map[string]any)
	c, cMap := current.(map[string]any)
	_, absent := before.(absentConfigKey)
	if (bMap || absent) && aMap && cMap {
		result := cloneStringMap(c)
		for k := range a {
			result[k] = undoConfigValue(configValue(b, k), a[k], configValue(c, k))
		}
		for k := range b {
			if _, ok := a[k]; !ok {
				result[k] = undoConfigValue(b[k], absentConfigKey{}, configValue(c, k))
			}
		}
		for k, v := range result {
			if _, missing := v.(absentConfigKey); missing {
				delete(result, k)
			}
		}
		if len(result) == 0 && absent {
			return before
		}
		return result
	}
	bList, bArray := before.([]any)
	aList, aArray := after.([]any)
	cList, cArray := current.([]any)
	if (bArray || absent) && aArray && cArray {
		// Subtract additions and put back removed entries. Match occurrences
		// individually so identical user hooks keep their original count.
		removed, added := slices.Clone(bList), []any{}
		result := slices.Clone(cList)
		for _, v := range aList {
			if i := configIndex(removed, v); i >= 0 {
				removed = slices.Delete(removed, i, i+1)
			} else {
				added = append(added, v)
			}
		}
		for _, v := range added {
			if count := configCount(result, v); count > 0 && count <= configCount(bList, v) {
				continue
			}
			// A user can append a command to the same matcher that the CLI
			// installed. Undo only the installed commands inside that group.
			if i := editedHookGroup(result, v); i >= 0 {
				group := result[i].(map[string]any)
				installed := v.(map[string]any)
				var prior any = absentConfigKey{}
				if j := editedHookGroup(removed, v); j >= 0 {
					prior = removed[j].(map[string]any)["hooks"]
					removed = slices.Delete(removed, j, j+1)
				}
				hooks := undoConfigValue(prior, installed["hooks"], group["hooks"])
				if _, missing := hooks.(absentConfigKey); !missing {
					kept := cloneStringMap(group)
					kept["hooks"] = hooks
					result[i] = kept
				} else {
					result = slices.Delete(result, i, i+1)
				}
			} else if i := configIndex(result, v); i >= 0 && configCount(result, v) > configCount(bList, v) {
				result = slices.Delete(result, i, i+1)
			}
		}
		for _, v := range removed {
			if configCount(result, v) < configCount(bList, v) {
				result = append(result, v)
			}
		}
		if len(result) == 0 && absent {
			return before
		}
		return result
	}
	return current
}

func configIndex(list []any, value any) int {
	return slices.IndexFunc(list, func(entry any) bool { return reflect.DeepEqual(entry, value) })
}

func configCount(list []any, value any) int {
	count := 0
	for _, entry := range list {
		if reflect.DeepEqual(entry, value) {
			count++
		}
	}
	return count
}

// A shared matcher alone is insufficient: several independent groups can
// have the same matcher. Require a command from this specific write.
func editedHookGroup(list []any, value any) int {
	group, _ := value.(map[string]any)
	commands, ok := group["hooks"].([]any)
	if !ok {
		return -1
	}
	if i := configIndex(list, value); i >= 0 {
		return i
	}
	return slices.IndexFunc(list, func(entry any) bool {
		other, _ := entry.(map[string]any)
		children, _ := other["hooks"].([]any)
		return reflect.DeepEqual(group["matcher"], other["matcher"]) && slices.ContainsFunc(commands, func(v any) bool { return configIndex(children, v) >= 0 })
	})
}

// Older clients stored a raw original and a redacted description of the
// installed document. Reconstruct the changed fields from that pair while
// the old installation is still present. A newly supplied credential cannot
// be identified from a redaction and must stay in the user's configuration.
func legacyConfigWrites(agent AgentConfig, state *localEnrollmentState) ([]configWrite, error) {
	image, err := readConfigImage(agent.ConfigPath)
	if err != nil {
		return nil, err
	}
	var writes []configWrite
	if len(state.ManagedConfig) > 0 && image.Exists {
		raw, err := os.ReadFile(state.BackupPath)
		if err != nil {
			return nil, err
		}
		before, err := recoveryDocument(agent.ConfigPath, raw)
		if err != nil {
			return nil, err
		}
		current, err := recoveryDocument(agent.ConfigPath, image.Data)
		if err != nil {
			return nil, err
		}
		installed := hydrateManagedValues(state.ManagedConfig, current)
		desired := undoConfigValue(before, installed, current).(map[string]any)
		// Approval hooks were added after older clients saved managed_config.
		if documentHasPreloopHooks(desired) && !documentHasPreloopHooks(before) {
			hooks := stripPreloopFromDocument(AgentConfig{}, map[string]any{"hooks": desired["hooks"]}, nil, "")
			desired = cloneStringMap(desired)
			if kept, ok := hooks["hooks"]; ok {
				desired["hooks"] = kept
			} else {
				delete(desired, "hooks")
			}
		}
		prior := configImage{state.ConfigExisted || len(raw) > 0, raw, image.Mode}
		if !configValuesEqual(before, desired) {
			prior.Data, err = encodeRecoveryDocument(agent.ConfigPath, desired)
			if err != nil {
				return nil, err
			}
			prior.Exists = true
		}
		writes = append(writes, configWrite{agent.ConfigPath, prior, image})
	}
	// The old primary snapshot excluded side registrations and hook files.
	changes, err := orphanedAgentConfig(agent, state.ManagedServerURL)
	if err != nil {
		return nil, err
	}
	for _, change := range changes {
		if change.path == agent.ConfigPath {
			continue
		}
		live, err := readConfigImage(change.path)
		if err != nil {
			return nil, err
		}
		prior := live
		if isClaudeCodeAgent(agent) && change.path == claudeMCPPath(agent) && state.MCPBackupPath != "" {
			backup, err := loadJSONDocument(state.MCPBackupPath)
			if err != nil {
				return nil, err
			}
			if entry, ok := backup["entry"]; ok {
				ensureObjectPath(change.desired, "mcpServers")["preloop"] = entry
			}
			if servers, ok := asObjectMap(change.desired["mcpServers"]); ok && len(servers) == 0 && backup["container_existed"] != true {
				delete(change.desired, "mcpServers")
			}
			if len(change.desired) == 0 && backup["file_existed"] == false {
				prior = configImage{}
			}
		}
		if prior.Exists {
			prior.Data, err = encodeRecoveryDocument(change.path, change.desired)
			if err != nil {
				return nil, err
			}
		}
		writes = append(writes, configWrite{change.path, prior, live})
	}
	return writes, nil
}

func hydrateManagedValues(value, live any) any {
	switch v := value.(type) {
	case map[string]any:
		actual, _ := live.(map[string]any)
		result := make(map[string]any, len(v))
		for k, child := range v {
			result[k] = hydrateManagedValues(child, actual[k])
		}
		return result
	case string:
		if v == "<redacted>" {
			if actual, ok := live.(string); ok && strings.HasPrefix(strings.TrimPrefix(actual, "Bearer "), "agt_") {
				return actual
			}
		}
	}
	return value
}
