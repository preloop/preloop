package cmd

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"

	"github.com/preloop/preloop/cli/internal/config"
)

// removeOffboardLeftovers deletes the per-agent files enrollment and use left
// under ~/.preloop once an agent is offboarded on this machine: the runtime
// plugin bundle, the session hand-off files and operator-note spools of the
// agent's hook source, and the enrollment state directory when it is empty.
// Files of other agents are kept. Every step runs; the errors are joined.
func removeOffboardLeftovers(agent AgentConfig) error {
	var errs []error
	if name := agentControlPluginPackageName(agent); name != "" {
		for _, spec := range sidecarSpecs() {
			if spec.PackageName == name && spec.Command != "" {
				errs = append(errs, os.RemoveAll(runtimePrefix(spec.Command)))
			}
		}
	}
	source := permissionSourceForAgent(agent)
	if source != "" {
		errs = append(errs, removeSessionHandoffsFor(source))
		if dir, err := permissionHookAgentsDir(); err == nil {
			errs = append(errs, removeDirEntries(
				filepath.Join(dir, operatorNoteSpoolDirName),
				func(name string) bool { return strings.HasPrefix(name, source+"-") },
			))
		}
	}
	if base, err := config.GetConfigDir(); err == nil {
		agents := filepath.Join(base, "agents")
		for _, dir := range []string{
			filepath.Join(agents, operatorNoteSpoolDirName),
			filepath.Join(agents, "state"),
		} {
			removeIfEmpty(dir)
		}
	}
	return errors.Join(errs...)
}

// removeSessionHandoffsFor removes ~/.preloop/sessions/*.json written by the
// session hook of one source.
func removeSessionHandoffsFor(source string) error {
	dir, err := sessionHandoffDir()
	if err != nil {
		return nil
	}
	err = removeDirEntries(dir, func(name string) bool {
		if !strings.HasSuffix(name, ".json") {
			return false
		}
		data, readErr := os.ReadFile(filepath.Join(dir, name))
		if readErr != nil {
			return false
		}
		var file sessionHandoffFile
		return json.Unmarshal(data, &file) == nil && file.AgentKind == source
	})
	removeIfEmpty(dir)
	return err
}

func removeDirEntries(dir string, match func(name string) bool) error {
	entries, err := os.ReadDir(dir)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	var errs []error
	for _, entry := range entries {
		if entry.IsDir() || !match(entry.Name()) {
			continue
		}
		if err := os.Remove(filepath.Join(dir, entry.Name())); err != nil && !os.IsNotExist(err) {
			errs = append(errs, fmt.Errorf("remove %s: %w", entry.Name(), err))
		}
	}
	return errors.Join(errs...)
}

// removeIfEmpty removes a directory only when nothing is left in it.
func removeIfEmpty(dir string) {
	_ = os.Remove(dir)
}
