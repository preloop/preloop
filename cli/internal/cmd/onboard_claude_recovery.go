package cmd

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/config"
)

const claudeRecoveryTimeout = 30 * time.Second

var errClaudeRecovery = errors.New("Could not verify a fresh Claude Code login. Check your connection or run `claude auth login --claudeai`.")

func claudeRecoveryEnabled() bool {
	return !truthy(os.Getenv("PRELOOP_DISABLE_CLAUDE_RECOVERY")) &&
		os.Getenv("PRELOOP_CLAUDE_RECOVERY_ACTIVE") == "" && os.Getenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED") != "1"
}

func (r *onboardRun) recoverClaudeLogin(plan onboardPlan, timeout time.Duration) bool {
	if r.base.DryRun {
		return false
	}
	for _, entry := range plan.Agents {
		if !errors.Is(entry.planErr, errClaudeLoginExpired) {
			continue
		}
		return recoverClaudeForEnrollment(r.output, timeout)
	}
	return false
}

func recoverClaudeForEnrollment(output io.Writer, timeout time.Duration) bool {
	if !claudeRecoveryEnabled() {
		return false
	}
	account := claudeRecoveryAccount()
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	before, _ := resolveClaudeOAuthCredentialWithContext(ctx)
	cancel()
	if before == nil || before.ExpiresAtMS <= 0 || before.RefreshToken == "" || account != claudeRecoveryAccount() {
		return false
	}
	if before.ready(time.Now().UnixMilli()) {
		return true
	}
	fmt.Fprintln(output, "Claude Code login expired. Automatic recovery may use quota and may incur charges.")
	if runClaudeRecovery(before, account, timeout) != nil {
		fmt.Fprintln(output, "Claude Code login refreshed. Rechecking setup.")
		return true
	}
	fmt.Fprintln(output, errClaudeRecovery)
	return false
}

func recoverEnrolledClaudeLogin(
	client *api.Client, agent AgentConfig, state *localEnrollmentState,
	bundle claudeOAuthLocalBundle, marker codexOAuthServerMarker,
) (claudeOAuthSyncOutcome, error) {
	account := claudeRecoveryAccount()
	if account == "" || state.ClaudeOAuthWatchStartedAt == "" || bundle.FileFallback ||
		(state.ClaudeRecoveryIdentity != "" && state.ClaudeRecoveryIdentity != account) {
		return claudeOAuthSyncOutcome{}, errClaudeRecovery
	}
	state.ClaudeRecoveryIdentity = account
	if !claudeEnrollmentStateStillPresent(state) || saveLocalEnrollmentState(state) != nil {
		return claudeOAuthSyncOutcome{}, errClaudeRecovery
	}
	before := *bundle.Credential
	before.Source = bundle.Source
	fresh := runClaudeRecovery(&before, account, claudeRecoveryTimeout)
	current, err := readLocalEnrollmentState(agent)
	if err != nil || current.ClaudeOAuthWatchStartedAt != state.ClaudeOAuthWatchStartedAt || current.ClaudeRecoveryIdentity != account {
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	}
	if fresh == nil {
		current.ClaudeRecoveryFailed = true
		return recordClaudeOAuthSyncFailure(current, errClaudeRecovery)
	}
	if !claudeSubscriptionRoutingEnabled(current) || (current.SubscriptionSeat != nil && current.SubscriptionSeat.Choice == "stored") ||
		current.ClaudeOAuthCredentialSource != state.ClaudeOAuthCredentialSource || account != claudeRecoveryAccount() {
		return claudeOAuthSyncOutcome{}, errClaudeRecovery
	}
	updated, err := evaluateClaudeOAuthLocalBundle(current, true, false)
	if err != nil || updated.Credential == nil || updated.KeychainUnavailable ||
		updated.Credential.AccessToken != fresh.AccessToken || updated.Credential.ExpiresAtMS != fresh.ExpiresAtMS {
		return claudeOAuthSyncOutcome{}, errClaudeRecovery
	}
	groups, err := listSubscriptionOAuthGroups(client, agent, anthropicClaudeCodeOAuthCredentialType)
	if err != nil {
		return recordClaudeOAuthSyncFailure(current, err)
	}
	ids := codexOAuthGroupTargetIDs(groups)
	if len(groups) != 1 || len(ids) != 1 || ids[0] != marker.ModelID {
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	}
	markers, missing, err := readCodexOAuthMarkers(client, ids)
	if err != nil {
		return recordClaudeOAuthSyncFailure(current, err)
	}
	if missing || len(markers) != 1 || markers[0].Expires != marker.Expires ||
		markers[0].LastRefresh != marker.LastRefresh || markers[0].GatewayOwned || markers[0].MergedLoginID != "" ||
		markers[0].CredentialType != marker.CredentialType || markers[0].AccountID != marker.AccountID ||
		account != claudeRecoveryAccount() || !claudeEnrollmentStateStillPresent(current) {
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	}
	return pushClaudeOAuthGroups(client, current, updated, groups, updated.Credential.gatewayPayload())
}

func claudeRecoveryAccount() string {
	account := readClaudeOAuthAccount()
	if os.Getenv("CLAUDE_CONFIG_DIR") != "" {
		document, exists, err := loadJSONDocumentIfExists(filepath.Join(claudeConfigHome(), ".claude.json"))
		if err != nil {
			return ""
		}
		if exists {
			account, _ = asObjectMap(document["oauthAccount"])
		}
	}
	id := lookupString(account, "accountUuid")
	email := strings.ToLower(firstNonEmptyString(lookupString(account, "email"), lookupString(account, "emailAddress")))
	if id == "" && email == "" {
		return ""
	}
	return fmt.Sprintf("%x", sha256.Sum256([]byte(id+"\x00"+lookupString(account, "organizationUuid")+"\x00"+email)))
}

func runClaudeRecovery(before *claudeOAuthCredential, account string, timeout time.Duration) *claudeOAuthCredential {
	if !claudeRecoveryEnabled() || account == "" || before == nil || before.RefreshToken == "" ||
		before.ExpiresAtMS <= 0 || before.ready(time.Now().UnixMilli()) {
		return nil
	}
	root, err := config.GetConfigDir()
	if err != nil || os.MkdirAll(root, 0700) != nil {
		return nil
	}
	release, busy, err := tryOrgBootstrapLock(filepath.Join(root, "claude-recovery.lock"))
	if err != nil || busy {
		return nil
	}
	defer release()
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	verified := func(candidate *claudeOAuthCredential) bool {
		return ctx.Err() == nil && candidate != nil && candidate.AccessToken != before.AccessToken &&
			oauthPayloadEpochMillis(candidate.ExpiresAtMS) > time.Now().UnixMilli() && account == claudeRecoveryAccount()
	}
	current, _ := resolveClaudeOAuthCredentialWithContext(ctx)
	if verified(current) {
		return current
	}
	if current == nil || *current != *before || ctx.Err() != nil || account != claudeRecoveryAccount() {
		return nil
	}
	stamp := filepath.Join(root, "claude-recovery.attempt")
	if info, err := os.Stat(stamp); err == nil && time.Since(info.ModTime()) < claudeOAuthNativeWatch {
		return nil
	}
	dir, err := os.MkdirTemp("", "preloop-claude-*")
	if err != nil {
		return nil
	}
	defer os.RemoveAll(dir)
	process := exec.CommandContext(ctx, "claude", "--print", "Reply only OK.",
		"--safe-mode", "--setting-sources", "", "--tools", "", "--model", "haiku",
		"--disable-slash-commands", "--no-session-persistence", "--max-turns", "1")
	process.Dir = dir
	process.Env = []string{"PRELOOP_CLAUDE_RECOVERY_ACTIVE=1", "CLAUDE_CODE_MAX_RETRIES=0", "CLAUDE_CODE_NONSTREAMING_TIMEOUT_RETRIES=0"}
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
			return nil
		}
		process.Env = append(process.Env, "CLAUDE_CONFIG_DIR="+configDir)
	}
	if os.WriteFile(stamp, []byte("1"), 0600) != nil {
		return nil
	}
	err = process.Run()
	fresh, _ := resolveClaudeOAuthCredentialWithContext(ctx)
	if err == nil && verified(fresh) {
		return fresh
	}
	return nil
}
