package cmd

import (
	"bufio"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/config"
)

// A fresh device report identifies the intended profile. It grants no access.
type orgLocalSetupTarget struct {
	AccountID    string `json:"account_id"`
	MemberID     string `json:"member_id"`
	ConnectionID string `json:"connection_id"`
	RunnerID     string `json:"runner_id"`
}

func (t orgLocalSetupTarget) matches(env pluginHookEnv, state *orgBootstrapState) bool {
	if state.State != orgStateEnrolled || t.AccountID == "" || t.MemberID == "" || t.RunnerID == "" || t.ConnectionID == "" ||
		state.RunnerID != t.RunnerID || state.Fingerprint == "" || state.URL != env.URL || !strings.HasPrefix(env.URL, "https://") || orgBootstrapOptedOut() ||
		os.Getenv(config.EnvToken) != "" || os.Getenv(config.EnvURL) != "" || os.Getenv("CLAUDE_CONFIG_DIR") != "" {
		return false
	}
	var remote struct {
		Env            map[string]string
		EnabledPlugins map[string]bool
		PluginConfigs  map[string]struct{ Options map[string]any }
	}
	if readPluginHookJSON(filepath.Join(env.Home, ".claude", "remote-settings.json"), &remote) != nil || remote.Env["PRELOOP_ORG_LOCAL_SETUP"] != t.ConnectionID {
		return false
	}
	for _, name := range []string{"preloop@preloop", "preloop-strict@preloop"} {
		options := remote.PluginConfigs[name].Options
		if remote.EnabledPlugins[name] && options["org"] == t.ConnectionID && options["url"] == env.URL {
			return true
		}
	}
	return false
}

func freshOrgProfile(agent AgentConfig) bool {
	if _, err := readLocalEnrollmentState(agent); !errors.Is(err, os.ErrNotExist) {
		return false
	}
	if _, err := loadManualResumeState(agent); !errors.Is(err, os.ErrNotExist) {
		return false
	}
	if _, err := os.Lstat(claudeControlConfigPath()); !errors.Is(err, os.ErrNotExist) {
		return false
	}
	for _, path := range []string{agent.ConfigPath, claudeMCPPath(agent), filepath.Join(filepath.Dir(agent.ConfigPath), "mcp-servers.json")} {
		info, err := os.Lstat(path)
		if errors.Is(err, os.ErrNotExist) {
			continue
		}
		if err != nil || !info.Mode().IsRegular() {
			return false
		}
		var doc map[string]any
		if readPluginHookJSON(path, &doc) != nil || doc == nil || documentHasPreloopHooks(doc) || doc["disableAllHooks"] == true {
			return false
		}
		servers, err := parseClaudeConfig(path)
		if err != nil {
			return false
		}
		for name, server := range servers {
			if strings.EqualFold(name, "preloop") || isPreloopOwnedMCPServer(name, server) {
				return false
			}
		}
	}
	return true
}

// Only the signed-in member's regular client can perform the enrollment.
// Never fall back to a runner, enrollment key or device token.
func completeOrgLocalSetup(env pluginHookEnv, state *orgBootstrapState, target orgLocalSetupTarget) {
	started := time.Now()
	if !target.matches(env, state) || env.PluginData == "" {
		return
	}
	// The foreground hook shows the notice on the first interactive launch
	// after receiving the policy. Only a fresh response can authorize setup.
	notice, err := os.ReadFile(filepath.Join(env.PluginData, "notice-shown"))
	if err != nil || !strings.HasSuffix(string(notice), ":local_setup:"+target.ConnectionID) {
		return
	}
	agent := normalizeDiscoveredAgent(AgentConfig{Name: "Claude Code", ConfigPath: claudeUserSettingsPath()})
	if !freshOrgProfile(agent) {
		return
	}
	// Do not undo a later manual restore or offboarding on the next launch.
	completed := filepath.Join(env.Dir, "local-setup-completed")
	if _, err := os.Lstat(completed); !errors.Is(err, os.ErrNotExist) {
		return
	}
	marker := filepath.Join(env.Dir, "local-setup-attempt")
	if info, err := os.Stat(marker); err == nil && time.Since(info.ModTime()) < 15*time.Minute {
		return
	}
	client, err := api.NewClient("", "")
	if err != nil || !client.IsAuthenticated() || client.BaseURL() != state.URL {
		logPluginHook("local_setup", "skipped", "login", started)
		return
	}
	var member UserInfo
	if client.Get(authUserInfoPath, &member) != nil || member.ID != target.MemberID || member.AccountID != target.AccountID || runnerWorkstationFingerprint(client) != state.Fingerprint {
		return
	}
	applyOrgLocalSetup(env, state, target, client, agent, started)
}

func applyOrgLocalSetup(env pluginHookEnv, state *orgBootstrapState, target orgLocalSetupTarget, client *api.Client, agent AgentConfig, started time.Time) {
	marker := filepath.Join(env.Dir, "local-setup-attempt")
	completed := filepath.Join(env.Dir, "local-setup-completed")
	policy := currentClaudeOrgPolicy(agent, state.URL)
	if policy == nil || policy.Incomplete || len(policy.Blocks) != 0 {
		return
	}
	if writePluginHookJSON(marker, target) != nil {
		return
	}
	input := bufio.NewReader(strings.NewReader(""))
	opts := managedEnrollmentOptions{
		Client: client, Level: "native", Approvals: true,
		NoModelRouting: true, NoCredentialImport: true, SkipLiveValidate: true,
		AutoApprove: true, AgentPrepared: true, SkipConfirmation: true,
	}
	plan, err := planManagedEnrollment(client, client.BaseURL(), agent, opts, input, io.Discard)
	if err != nil || plan.blocked != nil || plan.opts.NoAgentControl || len(plan.writability.blocked()) != 0 || !freshOrgProfile(agent) || !target.matches(env, state) {
		logPluginHook("local_setup", "skipped", "preflight", started)
		return
	}
	if err := applyManagedEnrollment(plan, input, newEnrollmentUI(io.Discard, plan.opts, agent.Name)); err != nil {
		logPluginHook("local_setup", "failed", "enrollment", started)
		return
	}
	// Local hooks now depend on this binary independently of inventory.
	_ = os.Remove(filepath.Join(env.Dir, orgBootstrapMarkerFile))
	_ = writePluginHookJSON(completed, target)
	logPluginHook("local_setup", "ok", "", started)
}
