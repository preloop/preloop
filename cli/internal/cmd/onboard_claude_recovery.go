package cmd

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"github.com/preloop/preloop/cli/internal/config"
)

func (r *onboardRun) offerClaudeRecovery(plan onboardPlan, timeout time.Duration) bool {
	if r.base.DryRun || !r.interactive() {
		return false
	}
	for _, entry := range plan.Agents {
		if !errors.Is(entry.planErr, errClaudeLoginExpired) {
			continue
		}
		ctx, cancel := context.WithTimeout(context.Background(), timeout)
		before, _ := resolveClaudeOAuthCredentialWithContext(ctx)
		cancel()
		if before == nil || before.ExpiresAtMS <= 0 || before.RefreshToken == "" {
			return false
		}
		if before.ready(time.Now().UnixMilli()) {
			return true
		}
		account := claudeRecoveryAccount()
		fmt.Fprintln(r.output, "Claude Code login expired. One native Claude prompt without tools uses quota and may incur charges.")
		fmt.Fprint(r.output, "Type recover to send it and recheck the login, or press Enter to skip: ")
		answer, err := r.input.ReadString('\n')
		if err != nil || strings.TrimSpace(answer) != "recover" {
			return false
		}
		if runClaudeRecovery(before, account, timeout) {
			fmt.Fprintln(r.output, "Claude Code login refreshed. Rechecking setup.")
			return true
		}
		fmt.Fprintln(r.output, "Could not verify a fresh Claude Code login. Check your connection or run `claude auth login --claudeai`, then rerun.")
		return false
	}
	return false
}

func claudeRecoveryAccount() [3]string {
	account := readClaudeOAuthAccount()
	return [3]string{lookupString(account, "accountUuid"), lookupString(account, "organizationUuid"),
		firstNonEmptyString(lookupString(account, "email"), lookupString(account, "emailAddress"))}
}

func runClaudeRecovery(before *claudeOAuthCredential, account [3]string, timeout time.Duration) bool {
	root, err := config.GetConfigDir()
	if err != nil || os.MkdirAll(root, 0700) != nil {
		return false
	}
	release, busy, err := tryOrgBootstrapLock(filepath.Join(root, "claude-recovery.lock"))
	if err != nil || busy {
		return false
	}
	defer release()
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	current, _ := resolveClaudeOAuthCredentialWithContext(ctx)
	if current == nil || ctx.Err() != nil || account != claudeRecoveryAccount() {
		return false
	}
	if *current != *before {
		return oauthPayloadEpochMillis(current.ExpiresAtMS) > time.Now().UnixMilli()
	}
	dir, err := os.MkdirTemp("", "preloop-claude-*")
	if err != nil {
		return false
	}
	defer os.RemoveAll(dir)
	process := exec.CommandContext(ctx, "claude", "--print", "Reply only OK.",
		"--safe-mode", "--setting-sources", "", "--tools", "",
		"--disable-slash-commands", "--no-session-persistence", "--max-turns", "1")
	process.Dir = dir
	process.Env = []string{"CLAUDE_CODE_MAX_RETRIES=0", "CLAUDE_CODE_NONSTREAMING_TIMEOUT_RETRIES=0"}
	for _, key := range []string{
		"HOME", "USERPROFILE", "PATH", "SystemRoot", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP",
		"HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
		"NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR", "PRELOOP_DISABLE_TELEMETRY",
	} {
		if value, ok := os.LookupEnv(key); ok {
			process.Env = append(process.Env, key+"="+value)
		}
	}
	if os.Getenv("CLAUDE_CONFIG_DIR") != "" {
		configDir, err := filepath.Abs(claudeConfigHome())
		if err != nil {
			return false
		}
		process.Env = append(process.Env, "CLAUDE_CONFIG_DIR="+configDir)
	}
	err = process.Run()
	fresh, _ := resolveClaudeOAuthCredentialWithContext(ctx)
	return err == nil && ctx.Err() == nil && fresh != nil && account == claudeRecoveryAccount() &&
		oauthPayloadEpochMillis(fresh.ExpiresAtMS) > time.Now().UnixMilli()
}
