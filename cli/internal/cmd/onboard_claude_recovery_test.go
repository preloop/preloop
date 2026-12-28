package cmd

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/config"
)

const recoveryAccountFixture = `{"oauthAccount":{"accountUuid":"example-account","organizationUuid":"example-org"}}`
const renewClaudeScript = `echo '` + syntheticClaudeSubscriptionLogin + `' > "$CLAUDE_CONFIG_DIR/.credentials.json"`

func TestClaudeRecoveryFromSessionHook(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("uses shell fixtures")
	}
	for _, scenario := range []string{"renew", "first prompt", "revoked", "changed identity", "opt out", "recursive", "newer managed", "legacy"} {
		t.Run(scenario, func(t *testing.T) {
			fixture := newClaudeSyncFixture(t)
			t.Setenv("PATH", fixture.home)
			t.Setenv("CLAUDE_CONFIG_DIR", filepath.Dir(fixture.credPath))
			writePreflightFixture(t, filepath.Join(fixture.home, ".claude.json"), recoveryAccountFixture)
			const expired = 1700000000000
			fixture.writeLocal(claudeSyncLocalAccess, claudeSyncLocalRefresh, expired)
			fixture.stampSynced(expired)
			fixture.marker["expires"] = expired
			fixture.marker["has_refresh_token"] = false
			script := renewClaudeScript
			switch scenario {
			case "revoked":
				script = `echo '{}' > "$CLAUDE_CONFIG_DIR/.credentials.json"; exit 1`
			case "changed identity":
				script = `echo '{"oauthAccount":{"accountUuid":"example-account","organizationUuid":"another-org"}}' > "$HOME/.claude.json"` + "\n" + script
			case "opt out":
				t.Setenv("PRELOOP_DISABLE_CLAUDE_RECOVERY", "1")
			case "recursive":
				t.Setenv("PRELOOP_CLAUDE_RECOVERY_ACTIVE", "1")
			case "newer managed":
				fixture.marker["expires"] = claudeSyncServerExpires
			case "legacy":
				fixture.marker["expires"] = claudeSyncServerExpires
				fixture.marker["has_refresh_token"] = true
			}
			if err := os.WriteFile(filepath.Join(fixture.home, "claude"), []byte("#!/bin/sh\necho call >> \"$HOME/calls\"\n[ \"$PRELOOP_CLAUDE_RECOVERY_ACTIVE\" = 1 ] || exit 2\n"+script), 0700); err != nil {
				t.Fatal(err)
			}
			var started string
			startClaudeOAuthRenewalWorker = func(stamp string) error { started = stamp; return nil }
			if scenario == "first prompt" {
				state := fixture.state()
				state.ClaudeRecoveryFailed = true
				state.ClaudeOAuthWatchStartedAt = time.Now().Add(-time.Hour).UTC().Format(time.RFC3339Nano)
				if err := saveLocalEnrollmentState(state); err != nil {
					t.Fatal(err)
				}
				done := make(chan error, 1)
				startClaudeOAuthRenewalWorker = func(stamp string) error {
					go func() { done <- runClaudeOAuthRenewalWorker(stamp) }()
					return nil
				}
				promptNotice := runClaudeOAuthHook(claudeOAuthSyncPromptHook)
				published := fixture.state().ClaudeOAuthSyncedServerExpiresMS > time.Now().UnixMilli()
				select {
				case err := <-done:
					if err != nil || !published || promptNotice != "" {
						t.Fatal("first prompt returned before fast publication")
					}
				case <-time.After(3 * time.Second):
					t.Fatal("worker did not finish")
				}
			} else {
				runClaudeOAuthHook(claudeOAuthSyncHook)
				if started != "" {
					_ = runClaudeOAuthRenewalWorker(started)
				}
			}
			if scenario == "legacy" {
				if fixture.exportsTaken != 1 || started != "" || fixture.state().ClaudeOAuthSyncedLocalExpiresMS != claudeSyncServerExpires {
					t.Fatal("newer grant not preferred")
				}
				if _, err := os.Stat(filepath.Join(fixture.home, "calls")); !os.IsNotExist(err) {
					t.Fatal("unexpected prompt")
				}
				return
			}
			notice := runClaudeOAuthHook(claudeOAuthSyncHook)
			if scenario == "changed identity" {
				_, err := syncClaudeOAuthCredentials(fixture.agent, nil, true)
				const repair = `preloop agents reconnect "Claude Code"`
				if !strings.Contains(notice, repair) || err == nil || !strings.Contains(err.Error(), repair) {
					t.Fatal("missing repair guidance for changed organization")
				}
			}
			calls, _ := os.ReadFile(filepath.Join(fixture.home, "calls"))
			wantCall := scenario == "renew" || scenario == "first prompt" || scenario == "revoked" || scenario == "changed identity"
			if (wantCall && string(calls) != "call\n") || (!wantCall && len(calls) != 0) {
				t.Fatal("unexpected native call count")
			}
			if scenario == "revoked" && !strings.Contains(notice, "claude auth login") {
				t.Fatal("missing sign-in guidance")
			}
			if scenario != "renew" && scenario != "first prompt" {
				if len(fixture.puts) != 0 {
					t.Fatal("unexpected publication")
				}
				return
			}
			if len(fixture.puts) != 1 {
				t.Fatal("expected one publication")
			}
			payload, _ := fixture.puts[0]["credential_payload"].(map[string]any)
			if payload["access"] != parseClaudeOAuthCredentialBlob(syntheticClaudeSubscriptionLogin, 0).AccessToken || payload["refresh"] != nil {
				t.Fatal("expected only renewed access")
			}
		})
	}
}

func TestClaudeRecoveryNoticeClearsOnSync(t *testing.T) {
	fixture := newClaudeSyncFixture(t)
	state := fixture.state()
	state.ClaudeRecoveryFailed = true
	state.ClaudeOAuthSyncedLocalExpiresMS = 1700000000000
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	fixture.marker["expires"] = state.ClaudeOAuthSyncedLocalExpiresMS
	if runClaudeOAuthHook(claudeOAuthSyncHook) != "" || len(fixture.puts) != 1 || fixture.state().ClaudeRecoveryFailed {
		t.Fatal("successful publication must clear the prior recovery failure immediately")
	}
}

func TestOnboardClaudeRecovery(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("uses shell fixtures")
	}
	const expired = `{"claudeAiOauth":{"accessToken":"sk-ant-oat01-old","refreshToken":"synthetic","expiresAt":1700000000000}}`
	for _, test := range []struct {
		name, script      string
		called, recovered bool
	}{
		{"fresh", renewClaudeScript, true, true},
		{"keychain fallback", renewClaudeScript, true, true},
		{"changed account", `echo '{"oauthAccount":{"accountUuid":"different"}}' > "$HOME/.claude.json"
echo '` + syntheticClaudeSubscriptionLogin + `' > "$CLAUDE_CONFIG_DIR/.credentials.json"`, true, false},
		{"busy", "", false, false},
		{"offline", "exit 1", true, false},
		{"revoked", `echo '{}' > "$CLAUDE_CONFIG_DIR/.credentials.json"; exit 1`, true, false},
		{"stale", `echo '{"loggedIn":true}'`, true, false},
		{"unknown expiry", `echo '{"claudeAiOauth":{"accessToken":"sk-ant-oat01-new"}}' > "$CLAUDE_CONFIG_DIR/.credentials.json"`, true, false},
		{"timeout", "exec /bin/sleep 60", true, false},
		{"missing", "", false, false},
		{"access only", "", false, false},
		{"opt out", "", false, false},
		{"unknown identity", "", false, false},
		{"auto", renewClaudeScript, true, true},
		{"dry run", "", false, false},
		{"managed", "", false, false},
	} {
		t.Run(test.name, func(t *testing.T) {
			if test.name == "keychain fallback" && runtime.GOOS != "darwin" {
				t.Skip("macOS Keychain")
			}
			home := setPreflightTestEnv(t)
			if test.name != "unknown identity" {
				writePreflightFixture(t, filepath.Join(home, ".claude.json"), recoveryAccountFixture)
			}
			if test.name == "opt out" {
				t.Setenv("PRELOOP_DISABLE_CLAUDE_RECOVERY", "true")
			}
			dir := filepath.Join(home, "native")
			t.Setenv("CLAUDE_CONFIG_DIR", dir)
			t.Setenv(claudeOAuthTokenEnvName, "")
			t.Setenv("PATH", home)
			t.Setenv("PRELOOP_TOKEN", "must-not-inherit")
			t.Setenv("HTTPS_PROXY", "https://proxy.example.com")
			t.Setenv("NODE_EXTRA_CA_CERTS", "fixture.pem")
			if test.name == "busy" {
				root, err := config.GetConfigDir()
				if err != nil || os.MkdirAll(root, 0700) != nil {
					t.Fatal("could not prepare lock directory")
				}
				release, busy, err := tryOrgBootstrapLock(filepath.Join(root, "claude-recovery.lock"))
				if err != nil || busy {
					t.Fatal("could not hold lock")
				}
				defer release()
			}
			agent := AgentConfig{Name: "Claude Code", ConfigPath: filepath.Join(dir, "settings.json")}
			writePreflightFixture(t, agent.ConfigPath, `{}`)
			if test.name == "keychain fallback" {
				if err := os.WriteFile(filepath.Join(home, "security"), []byte("#!/bin/sh\necho '"+expired+"'\n"), 0700); err != nil {
					t.Fatal(err)
				}
			} else if test.name != "missing" {
				blob := expired
				if test.name == "access only" {
					blob = strings.Replace(blob, `"refreshToken":"synthetic",`, "", 1)
				}
				writePreflightFixture(t, filepath.Join(dir, ".credentials.json"), blob)
			}
			script := `#!/bin/sh
echo call >> "$HOME/calls"
echo private-output >&2
echo private-output
[ -z "$PRELOOP_TOKEN" ] && [ "$CLAUDE_CODE_MAX_RETRIES" = 0 ] || exit 2
[ "$HTTPS_PROXY" = https://proxy.example.com ] && [ "$NODE_EXTRA_CA_CERTS" = fixture.pem ] || exit 2
case "$*" in *--strict-mcp-config*) exit 2 ;; esac
case "$PWD" in */preloop-claude-*) ;; *) exit 2 ;; esac
printf '%s\n' "$@" > "$HOME/args"
` + test.script
			if err := os.WriteFile(filepath.Join(home, "claude"), []byte(script), 0700); err != nil {
				t.Fatal(err)
			}
			var selected *aiModelResponse
			if test.name == "managed" {
				selected = &aiModelResponse{HasAPIKey: true, CredentialType: anthropicClaudeCodeOAuthCredentialType}
			}
			var output bytes.Buffer
			run := &onboardRun{output: &output, autoApprove: test.name == "auto", base: managedEnrollmentOptions{DryRun: test.name == "dry run"}}
			planErr := preflightClaudeSubscriptionLogin(agent, run.base, selected)
			plan := onboardPlan{Agents: []agentPlan{{Agent: agent, planErr: planErr}}}
			// Only the timeout case may run into its limit. A short limit
			// elsewhere kills the fixture on a busy machine before it starts.
			limit := claudeRecoveryTimeout
			if test.name == "timeout" {
				limit = 5 * time.Second
			}
			start := time.Now()
			ok := run.recoverClaudeLogin(plan, limit)
			if test.name == "offline" {
				run.recoverClaudeLogin(plan, limit)
			}
			if ok != test.recovered || time.Since(start) > claudeRecoveryTimeout || strings.Contains(output.String(), "private-output") {
				t.Fatal("unexpected recovery result, duration or output")
			}
			calls, _ := os.ReadFile(filepath.Join(home, "calls"))
			if !test.called && len(calls) != 0 || test.called && string(calls) != "call\n" {
				t.Fatal("wrong invocation count")
			}
			if test.called {
				args, _ := os.ReadFile(filepath.Join(home, "args"))
				if !ok && !strings.Contains(output.String(), "claude auth login --claudeai") {
					t.Fatal("missing subscription sign-in guidance")
				}
				for _, flag := range []string{"--safe-mode\n", "--tools\n\n", "--max-turns\n1\n", "--no-session-persistence\n", "--model\nhaiku\n"} {
					if !strings.Contains(string(args), flag) || !strings.Contains(output.String(), "may incur charges") {
						t.Fatal("missing isolation or cost disclosure")
					}
				}
			}
			if ok && (!errors.Is(planErr, errClaudeLoginExpired) || preflightClaudeSubscriptionLogin(agent, run.base, selected) != nil) {
				t.Fatal("expected expired then usable login")
			}
		})
	}
}

func TestClaudeRecoveryAcceptsConcurrentRotation(t *testing.T) {
	home := setPreflightTestEnv(t)
	t.Setenv("PATH", home)
	t.Setenv("CLAUDE_CONFIG_DIR", filepath.Join(home, ".claude"))
	writePreflightFixture(t, filepath.Join(home, ".claude.json"), recoveryAccountFixture)
	writePreflightFixture(t, claudeCredentialFilePath(), syntheticClaudeSubscriptionLogin)
	before := &claudeOAuthCredential{Source: claudeOAuthSourceKeychain, ExpiresAtMS: 1700000000000, RefreshToken: "synthetic"}
	if runClaudeRecovery(before, claudeRecoveryAccount(), time.Second) == nil {
		t.Fatal("a fresh file login should supersede the expired Keychain snapshot without a CLI call")
	}
}

func TestClaudeRecoveryReplansBeforeReview(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("uses shell fixtures")
	}
	for _, mode := range []string{"interactive", "noninteractive", "preview"} {
		t.Run(mode, func(t *testing.T) {
			fake := newFakeOnboardRun(t, threeAgents()[:1], testSelection("spend"), "n\n", mode == "noninteractive")
			home := setPreflightTestEnv(t)
			setStdinTerminal(t, mode == "interactive")
			t.Setenv("PRELOOP_CONFIRM", "")
			writePreflightFixture(t, filepath.Join(home, ".claude.json"), recoveryAccountFixture)
			dir := filepath.Join(home, ".claude")
			t.Setenv("CLAUDE_CONFIG_DIR", dir)
			t.Setenv(claudeOAuthTokenEnvName, "")
			t.Setenv("PATH", home)
			fake.run.candidates[0].ConfigPath = filepath.Join(dir, "settings.json")
			writePreflightFixture(t, fake.run.candidates[0].ConfigPath, `{}`)
			writePreflightFixture(t, claudeCredentialFilePath(), `{"claudeAiOauth":{"accessToken":"sk-ant-oat01-old","refreshToken":"synthetic","expiresAt":1700000000000}}`)
			script := `#!/bin/sh
echo call >> "$HOME/calls"
echo '` + syntheticClaudeSubscriptionLogin + `' > "$CLAUDE_CONFIG_DIR/.credentials.json"`
			if err := os.WriteFile(filepath.Join(home, "claude"), []byte(script), 0700); err != nil {
				t.Fatal(err)
			}
			planAgent := fake.run.planAgent
			fake.run.planAgent = func(agent AgentConfig, opts managedEnrollmentOptions) (*enrollmentPlanState, error) {
				if err := preflightClaudeSubscriptionLogin(agent, opts, nil); err != nil {
					return nil, err
				}
				return planAgent(agent, opts)
			}
			preview := fake.run.plan()
			if len(preview.Agents) != 1 || !errors.Is(preview.Agents[0].planErr, errClaudeLoginExpired) || fake.out.Len() != 0 {
				t.Fatal("preview must stay passive")
			}
			err := fake.run.execute()
			if mode == "preview" {
				if _, statErr := os.Stat(filepath.Join(home, "calls")); !os.IsNotExist(statErr) || strings.Contains(fake.out.String(), "Automatic recovery") {
					t.Fatal("nonterminal preview attempted automatic recovery")
				}
				if err == nil || preflightClaudeSubscriptionLogin(fake.run.candidates[0], fake.run.base, nil) == nil {
					t.Fatal("passive preview renewed login")
				}
				return
			}
			if mode == "noninteractive" {
				if err != nil || len(fake.applied) != 1 {
					t.Fatal("unattended enrollment failed")
				}
				return
			}
			if err != nil || len(fake.applied) != 0 || !strings.Contains(fake.out.String(), "Set up 1 agent?") {
				t.Fatal("recovery should rebuild the plan and still require apply consent")
			}
		})
	}
}
