package cmd

import (
	"bufio"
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

func TestOnboardClaudeRecovery(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("uses shell fixtures")
	}
	const expired = `{"claudeAiOauth":{"accessToken":"sk-ant-oat01-old","refreshToken":"synthetic","expiresAt":1700000000000}}`
	for _, test := range []struct {
		name, answer, script string
		called, recovered    bool
	}{
		{"fresh", "recover\n", `echo '` + syntheticClaudeSubscriptionLogin + `' > "$CLAUDE_CONFIG_DIR/.credentials.json"`, true, true},
		{"changed account", "recover\n", `echo '{"oauthAccount":{"accountUuid":"different"}}' > "$HOME/.claude.json"
echo '` + syntheticClaudeSubscriptionLogin + `' > "$CLAUDE_CONFIG_DIR/.credentials.json"`, true, false},
		{"busy", "recover\n", "", false, false},
		{"offline", "recover\n", "exit 1", true, false},
		{"revoked", "recover\n", `echo '{}' > "$CLAUDE_CONFIG_DIR/.credentials.json"; exit 1`, true, false},
		{"stale", "recover\n", `echo '{"loggedIn":true}'`, true, false},
		{"unknown expiry", "recover\n", `echo '{"claudeAiOauth":{"accessToken":"sk-ant-oat01-new"}}' > "$CLAUDE_CONFIG_DIR/.credentials.json"`, true, false},
		{"timeout", "recover\n", "exec /bin/sleep 10", true, false},
		{"missing", "recover\n", "", false, false},
		{"access only", "recover\n", "", false, false},
		{"declined", "yes\n", "", false, false},
		{"eof", "recover", "", false, false},
		{"auto", "recover\n", "", false, false},
		{"dry run", "recover\n", "", false, false},
		{"nonterminal", "recover\n", "", false, false},
		{"managed", "recover\n", "", false, false},
	} {
		t.Run(test.name, func(t *testing.T) {
			home := setPreflightTestEnv(t)
			setStdinTerminal(t, test.name != "nonterminal")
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
			if test.name != "missing" {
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
			run := &onboardRun{input: bufio.NewReader(strings.NewReader(test.answer)), output: &output, autoApprove: test.name == "auto", base: managedEnrollmentOptions{DryRun: test.name == "dry run"}}
			planErr := preflightClaudeSubscriptionLogin(agent, run.base, selected)
			plan := onboardPlan{Agents: []agentPlan{{Agent: agent, planErr: planErr}}}
			start := time.Now()
			ok := run.offerClaudeRecovery(plan, time.Second)
			if ok != test.recovered || time.Since(start) > 5*time.Second || strings.Contains(output.String(), "private-output") {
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
				for _, flag := range []string{"--safe-mode\n", "--tools\n\n", "--max-turns\n1\n", "--no-session-persistence\n"} {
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
	writePreflightFixture(t, claudeCredentialFilePath(), syntheticClaudeSubscriptionLogin)
	before := &claudeOAuthCredential{Source: claudeOAuthSourceKeychain, ExpiresAtMS: 1700000000000}
	if !runClaudeRecovery(before, claudeRecoveryAccount(), time.Second) {
		t.Fatal("a fresh file login should supersede the expired Keychain snapshot without a CLI call")
	}
}

func TestClaudeRecoveryReplansBeforeReview(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("uses shell fixtures")
	}
	fake := newFakeOnboardRun(t, threeAgents()[:1], testSelection("spend"), "recover\nn\n", false)
	home := setPreflightTestEnv(t)
	dir := filepath.Join(home, ".claude")
	t.Setenv("CLAUDE_CONFIG_DIR", dir)
	t.Setenv(claudeOAuthTokenEnvName, "")
	t.Setenv("PATH", home)
	fake.run.candidates[0].ConfigPath = filepath.Join(dir, "settings.json")
	writePreflightFixture(t, fake.run.candidates[0].ConfigPath, `{}`)
	writePreflightFixture(t, claudeCredentialFilePath(), `{"claudeAiOauth":{"accessToken":"sk-ant-oat01-old","refreshToken":"synthetic","expiresAt":1700000000000}}`)
	script := `#!/bin/sh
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
	if err := fake.run.execute(); err != nil || len(fake.applied) != 0 || !strings.Contains(fake.out.String(), "Set up 1 agent?") {
		t.Fatal("recovery should rebuild the plan and still require apply consent")
	}
}
