package cmd

import (
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strings"
)

// Values of org_enrollment in `preloop agents status`.
const (
	orgEnrollmentNone         = "none"
	orgEnrollmentPlugin       = "plugin"
	orgEnrollmentBootstrapped = "bootstrapped (inventory only)"
	orgEnrollmentOptedOut     = "opted out"
	orgPluginKey              = "preloop@preloop"
)

// orgEnrollmentStatus says how a Claude organization reaches this device:
// the bootstrap's state file, its opt-out marker, or the organization block
// in Claude Code's cached remote settings. It only reads.
func orgEnrollmentStatus(home string) string {
	if orgBootstrapOptedOut() {
		return orgEnrollmentOptedOut
	}
	if state, err := readOrgBootstrapState(); err == nil && state.State == orgStateEnrolled {
		return orgEnrollmentBootstrapped
	}
	data, err := os.ReadFile(filepath.Join(claudeStatusDir(home), "remote-settings.json")) //nolint:gosec
	if err != nil {
		return orgEnrollmentNone
	}
	var cache struct {
		EnabledPlugins map[string]any `json:"enabledPlugins"`
	}
	if json.Unmarshal(data, &cache) != nil {
		return orgEnrollmentNone
	}
	if enabled, ok := cache.EnabledPlugins[orgPluginKey].(bool); ok && enabled {
		return orgEnrollmentPlugin
	}
	return orgEnrollmentNone
}

// orgSettingsConflict reports whether user settings route Claude Code to a
// custom base URL, which stops it fetching organization settings.
func orgSettingsConflict(home string) bool {
	user := readClaudeUserPolicy(claudeStatusDir(home), os.ReadFile, false)
	base := strings.TrimRight(strings.TrimSpace(user.Env.BaseURL), "/")
	return base != "" && base != "https://api.anthropic.com"
}

func claudeStatusDir(home string) string {
	if override := os.Getenv("CLAUDE_CONFIG_DIR"); override != "" {
		return override
	}
	return filepath.Join(home, ".claude")
}

// printOrgEnrollmentStatus is the status line, plus the conflict sentence
// when the organization block cannot arrive.
func printOrgEnrollmentStatus(w io.Writer, home string) {
	status := orgEnrollmentStatus(home)
	_, _ = io.WriteString(w, "Organization enrollment: "+status+"\n")
	if status != orgEnrollmentNone && orgSettingsConflict(home) {
		_, _ = io.WriteString(w, "Organization settings are not being fetched on this device: your Claude Code user settings set a custom ANTHROPIC_BASE_URL.\n")
	}
}
