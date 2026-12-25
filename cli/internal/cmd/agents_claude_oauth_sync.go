package cmd

// Reconcile the native login with the copy used by the Preloop gateway.

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/config"
	"github.com/spf13/cobra"
)

// The Claude sync shares the Codex timing contract: 3 s per attempt, 1 min
// back-off after a failure, and a marker read at most every 2 min while the
// local login is unchanged.
const (
	claudeOAuthSyncAttemptTimeout  = codexOAuthSyncAttemptTimeout
	claudeOAuthSyncRetryAfter      = codexOAuthSyncRetryAfter
	claudeOAuthServerCheckInterval = codexOAuthServerCheckInterval
	claudeOAuthNativeWait          = 2 * time.Second
	// Allow for Claude's native token request followed by its model retries.
	claudeOAuthNativeWatch          = 4 * time.Minute
	claudeOAuthPreToolWindow        = 5 * time.Second
	claudeOAuthPostToolWindow       = 5 * time.Minute
	claudeOAuthSourceKeychain       = codexOAuthSourceKeychain
	claudeOAuthSourceFile           = codexOAuthSourceFile
	claudeOAuthSyncDirectionPush    = codexOAuthDirectionPush
	claudeOAuthSyncDirectionPull    = codexOAuthDirectionPull
	claudeCodeSubscriptionAgentName = "Claude Code"
)

// Use the authenticated sync endpoints independently of the CLI version
// preflight for enrollment and login. Tests replace the operator session.
var newClaudeOAuthSyncClient = func() (*api.Client, error) {
	return api.NewClient(FlagToken, FlagURL)
}

// logClaudeOAuthSyncFailure records one sync failure without token material.
var logClaudeOAuthSyncFailure = func(err error) {
	if err == nil {
		return
	}
	log.Printf("claude code oauth sync failed: %s", err.Error())
}

// readClaudeKeychainBlobForSync returns the active Keychain login, or "" when
// there is none (and always "" off macOS). Tests replace it.
var readClaudeKeychainBlobForSync = func() (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	return readClaudeKeychain(ctx)
}

// writeClaudeSubscriptionCredentialForSync writes a pulled bundle into the
// active local store, preserving fields Preloop does not hold (scopes,
// subscriptionType). Tests replace it.
var writeClaudeSubscriptionCredentialForSync = writeClaudeSubscriptionCredentialToSource

// errClaudeOAuthSplitSecrets refuses a sync when the enrollment's Claude Code
// rows point at more than one credential secret.
var errClaudeOAuthSplitSecrets = errors.New(
	`claude code oauth sync: this enrollment's Claude Code models use more than one stored credential; run preloop agents reconnect "Claude Code" --from-local to merge them`,
)

type claudeOAuthLocalBundle struct {
	Credential *claudeOAuthCredential
	MtimeNS    int64
	Newer      bool
	Source     string
	// KeychainUnavailable requires manual source selection for legacy
	// enrollments. A locked Keychain does not prove a file shares its lineage.
	KeychainUnavailable bool
	// FileFallback marks a renewal Claude saved to the file instead of the
	// enrolled Keychain; it does not change the enrolled store.
	FileFallback bool
}

type claudeOAuthSyncOutcome = codexOAuthSyncOutcome

type claudeOAuthSyncMode uint8

const (
	claudeOAuthSyncInline claudeOAuthSyncMode = iota
	claudeOAuthSyncHook
	claudeOAuthSyncPromptHook
	claudeOAuthSyncToolHook
	claudeOAuthSyncAfterToolHook
	claudeOAuthSyncWorker
)

var (
	errClaudeRecoveryIdentity     = errors.New(`Cannot verify the original Claude Code account and organization. Restore that login or run preloop agents reconnect "Claude Code" to switch accounts.`)
	errClaudeOAuthVersionMismatch = errors.New("Preloop could not sync the Claude Code subscription with this CLI version. Run preloop update.")
	errClaudeOAuthStoreWrite      = errors.New("claude code oauth sync: could not write the local login; credential stores may be unavailable")
	errClaudeOAuthKeychain        = errors.New(`Claude Code's Keychain login is unavailable. Unlock this Mac's Keychain or run preloop agents reconnect "Claude Code" --setup-token.`)
)

func init() {
	worker := &cobra.Command{
		Use:              "claude-oauth-renew",
		Hidden:           true,
		Args:             cobra.NoArgs,
		PersistentPreRun: func(cmd *cobra.Command, _ []string) { initializeCommandSelection(cmd) },
		RunE: func(cmd *cobra.Command, _ []string) error {
			startedAt, _ := cmd.Flags().GetString("watch-started-at")
			return runClaudeOAuthRenewalWorker(startedAt)
		},
	}
	worker.Flags().String("watch-started-at", "", "Enrollment watch timestamp")
	agentsCmd.AddCommand(worker)
	toolHook := &cobra.Command{
		Use:              "subscription-sync",
		Hidden:           true,
		Args:             cobra.NoArgs,
		PersistentPreRun: func(cmd *cobra.Command, _ []string) { initializeCommandSelection(cmd) },
		RunE:             runClaudeSubscriptionToolHook,
	}
	toolHook.Flags().Bool("after-tool", false, "Sync after tool completion")
	agentsCmd.AddCommand(toolHook)
}

func runClaudeSubscriptionToolHook(cmd *cobra.Command, _ []string) error {
	// Drain the event before running the sync. No tool data or decision is
	// needed for this hook.
	_, _ = io.Copy(io.Discard, io.LimitReader(cmd.InOrStdin(), 1<<20))
	mode := claudeOAuthSyncToolHook
	if afterTool, _ := cmd.Flags().GetBool("after-tool"); afterTool {
		mode = claudeOAuthSyncAfterToolHook
	}
	notice := runClaudeOAuthHook(mode)
	if mode == claudeOAuthSyncToolHook && notice == errClaudeOAuthVersionMismatch.Error() {
		return json.NewEncoder(cmd.OutOrStdout()).Encode(map[string]any{
			"continue": false, "stopReason": notice,
		})
	}
	if notice != "" {
		return json.NewEncoder(cmd.OutOrStdout()).Encode(map[string]string{"systemMessage": notice})
	}
	return nil
}

func runClaudeOAuthRenewalWorker(startedAt string) error {
	if os.Getenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED") == "1" || os.Getenv("PRELOOP_CLAUDE_RECOVERY_ACTIVE") != "" {
		return nil
	}
	agent, state, ok := claudeEnrollmentForHook()
	if !ok || (startedAt != "" && startedAt != state.ClaudeOAuthWatchStartedAt) {
		return nil
	}
	before, err := evaluateClaudeOAuthLocalBundle(state, true, false)
	if err != nil || before.Credential == nil {
		return nil
	}
	if !before.Newer || before.Credential.ExpiresAtMS <= time.Now().UnixMilli() {
		if waitForClaudeNativeRotation(state, before, claudeOAuthNativeWatch).Credential == nil {
			current, readErr := readLocalEnrollmentState(agent)
			if readErr != nil || startedAt == "" || current.ClaudeOAuthWatchStartedAt != startedAt || !claudeRecoveryEnabled() {
				return nil
			}
		}
	}
	_, err = syncClaudeOAuthCredentialsWithMode(agent, nil, false, claudeOAuthSyncWorker)
	return err
}

// Native Claude Code owns renewal. A detached watcher can publish a login
// that lands after the hook exits, including while a model request is retrying.
var startClaudeOAuthRenewalWorker = func(startedAt string) error {
	executable, err := os.Executable()
	if err != nil {
		return err
	}
	args := []string{"agents", "claude-oauth-renew", "--watch-started-at", startedAt}
	if cfgFile != "" {
		args = append(args, "--config", cfgFile)
	}
	child := exec.Command(executable, args...)
	child.SysProcAttr = hostExecSysProcAttr()
	child.Env = os.Environ()
	for key, value := range map[string]string{
		config.EnvToken: FlagToken, config.EnvURL: FlagURL,
		config.EnvProfile: FlagProfile, config.EnvAccount: FlagAccount,
	} {
		if value != "" {
			child.Env = append(child.Env, key+"="+value)
		}
	}
	if err := child.Start(); err != nil {
		return errors.New("claude code oauth sync: could not watch for local renewal")
	}
	go func() { _ = child.Wait() }()
	return nil
}

// maybeSyncSubscriptionOAuthFromHook runs the subscription-login sync for
// the hook's agent source. It is the provider-neutral entry point used by
// the permission hook and the session hook. It never returns an error and
// never writes to stdout. Flow runs carry an execution-scoped credential
// and are skipped.
func maybeSyncSubscriptionOAuthFromHook(source string, prompt bool) string {
	if os.Getenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED") == "1" {
		return ""
	}
	switch source {
	case permissionSourceCodexCLI:
		syncCodexOAuthFromHook()
	case permissionSourceClaudeCode:
		return syncClaudeOAuthFromHook(prompt)
	}
	return ""
}

// Seams so hook tests can prove which sync ran without network access.
var (
	syncCodexOAuthFromHook  = func() { maybeSyncCodexOAuthFromPermissionHook() }
	syncClaudeOAuthFromHook = maybeSyncClaudeOAuthFromHook
)

// maybeSyncClaudeOAuthFromHook is the cheap hook pre-check for Claude Code.
func maybeSyncClaudeOAuthFromHook(prompt bool) string {
	if prompt {
		return runClaudeOAuthHook(claudeOAuthSyncPromptHook)
	}
	return runClaudeOAuthHook(claudeOAuthSyncHook)
}

func runClaudeOAuthHook(mode claudeOAuthSyncMode) (notice string) {
	if os.Getenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED") == "1" || os.Getenv("PRELOOP_CLAUDE_RECOVERY_ACTIVE") != "" {
		return ""
	}
	defer func() {
		if recover() != nil {
			logClaudeOAuthSyncFailure(errors.New("internal subscription sync error"))
		}
	}()
	agent, state, ok := claudeEnrollmentForHook()
	if !ok {
		return ""
	}
	if mode != claudeOAuthSyncToolHook && mode != claudeOAuthSyncAfterToolHook {
		observeClaudeSetupTokenExpiry(agent, state)
		notice = claudeSetupTokenExpiryNotice(state, time.Now())
	}
	if _, err := syncClaudeOAuthCredentialsWithMode(agent, state, false, mode); err != nil {
		logClaudeOAuthSyncFailure(err)
		if errors.Is(err, errClaudeOAuthVersionMismatch) {
			return errClaudeOAuthVersionMismatch.Error()
		}
		if errors.Is(err, errClaudeOAuthKeychain) {
			return errClaudeOAuthKeychain.Error()
		}
		if errors.Is(err, errClaudeRecovery) {
			return errClaudeRecovery.Error()
		}
		if errors.Is(err, errClaudeRecoveryIdentity) {
			return errClaudeRecoveryIdentity.Error()
		}
	}
	if state.ClaudeRecoveryFailed && mode != claudeOAuthSyncToolHook && mode != claudeOAuthSyncAfterToolHook {
		return errClaudeRecovery.Error()
	}
	return notice
}

func claudeEnrollmentForHook() (AgentConfig, *localEnrollmentState, bool) {
	candidates := []string{}
	if cred, err := resolvePermissionHookCredential(permissionSourceClaudeCode); err == nil {
		if path := strings.TrimSpace(cred.ConfigPath); path != "" {
			candidates = append(candidates, path)
		}
	}
	if _, err := os.UserHomeDir(); err == nil {
		candidates = append(candidates, filepath.Join(claudeConfigHome(), "settings.json"))
	}
	for _, configPath := range candidates {
		agent := AgentConfig{Name: claudeCodeSubscriptionAgentName, ConfigPath: configPath}
		if state, err := loadLocalEnrollmentState(agent); err == nil {
			agent.RuntimePrincipalID = state.RuntimePrincipalID
			return agent, state, true
		}
	}
	return AgentConfig{}, nil, false
}

func claudeCredentialFilePath() string {
	path := filepath.Join(claudeConfigHome(), ".credentials.json")
	if resolved, err := filepath.EvalSymlinks(path); err == nil {
		path = resolved
	}
	return path
}

// evaluateClaudeOAuthLocalBundle honors the enrolled store. Legacy enrollments
// try Keychain first and can use a valid file when Keychain is unavailable.
// An explicitly enrolled Keychain must not be replaced by an unrelated file.
func evaluateClaudeOAuthLocalBundle(state *localEnrollmentState, fullRead, allowKeychainPrompt bool) (claudeOAuthLocalBundle, error) {
	bundle, err := evaluateClaudeOAuthEnrolledStore(state, fullRead, allowKeychainPrompt)
	// Only an explicitly enrolled Keychain with a recorded sync gets the
	// fallback. Legacy enrollments still require explicit source selection.
	if state == nil || state.ClaudeOAuthCredentialSource != claudeOAuthSourceKeychain ||
		state.ClaudeOAuthSyncedLocalExpiresMS <= 0 {
		return bundle, err
	}
	// When Claude Code cannot write the Keychain (an SSH session, a locked
	// login keychain, a process without a GUI session), it saves its renewed
	// login to the credentials file instead. Use that file when Claude wrote
	// it after the last sync and it expires later than every other copy.
	if file := claudeRenewedFileBundle(state); file.Credential != nil {
		if err != nil || bundle.Credential == nil || bundle.KeychainUnavailable ||
			file.Credential.ExpiresAtMS > bundle.Credential.ExpiresAtMS {
			return file, nil
		}
	}
	return bundle, err
}

func claudeRenewedFileBundle(state *localEnrollmentState) claudeOAuthLocalBundle {
	path := claudeCredentialFilePath()
	info, err := os.Stat(path)
	if err != nil || info.ModTime().UnixNano() <= state.ClaudeOAuthSyncedFileMtimeNS {
		return claudeOAuthLocalBundle{}
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return claudeOAuthLocalBundle{}
	}
	cred := parseClaudeOAuthCredentialBlob(string(data), 0)
	if cred == nil || strings.TrimSpace(cred.RefreshToken) == "" || cred.ExpiresAtMS <= 0 {
		return claudeOAuthLocalBundle{}
	}
	cred.ExpiresAtMS = oauthPayloadEpochMillis(cred.ExpiresAtMS)
	if cred.ExpiresAtMS <= state.ClaudeOAuthSyncedLocalExpiresMS || cred.ExpiresAtMS <= time.Now().UnixMilli() {
		return claudeOAuthLocalBundle{}
	}
	return claudeOAuthLocalBundle{
		Credential: cred, MtimeNS: info.ModTime().UnixNano(), Newer: true, Source: claudeOAuthSourceFile,
		FileFallback: true,
	}
}

func evaluateClaudeOAuthEnrolledStore(state *localEnrollmentState, fullRead, allowKeychainPrompt bool) (claudeOAuthLocalBundle, error) {
	syncedExpires := int64(0)
	syncedMtime := int64(0)
	if state != nil {
		syncedExpires = state.ClaudeOAuthSyncedLocalExpiresMS
		syncedMtime = state.ClaudeOAuthSyncedFileMtimeNS
	}
	path := claudeCredentialFilePath()
	var mtimeNS int64
	if info, err := os.Stat(path); err == nil {
		mtimeNS = info.ModTime().UnixNano()
	}
	blob := ""
	var keychainErr error
	if state == nil || state.ClaudeOAuthCredentialSource != claudeOAuthSourceFile {
		reader := readClaudeKeychainBlobForSync
		if allowKeychainPrompt {
			reader = readClaudeOffboardKeychain
		}
		blob, keychainErr = reader()
		if state != nil && state.ClaudeOAuthCredentialSource == claudeOAuthSourceKeychain && (keychainErr != nil || strings.TrimSpace(blob) == "") {
			return claudeOAuthLocalBundle{}, errClaudeOAuthKeychain
		}
	}
	source := claudeOAuthSourceKeychain
	if keychainErr != nil || strings.TrimSpace(blob) == "" {
		source = claudeOAuthSourceFile
		if keychainErr == nil && !fullRead && syncedExpires > 0 && mtimeNS > 0 && syncedMtime > 0 && mtimeNS <= syncedMtime {
			return claudeOAuthLocalBundle{MtimeNS: mtimeNS, Source: source}, nil
		}
		data, readErr := os.ReadFile(path)
		if readErr != nil {
			if keychainErr != nil {
				return claudeOAuthLocalBundle{}, errClaudeOAuthKeychain
			}
			return claudeOAuthLocalBundle{MtimeNS: mtimeNS, Source: source}, nil
		}
		blob = string(data)
	}
	cred := parseClaudeOAuthCredentialBlob(blob, 0)
	if cred == nil || strings.TrimSpace(cred.RefreshToken) == "" || cred.ExpiresAtMS <= 0 {
		if keychainErr != nil {
			return claudeOAuthLocalBundle{}, errClaudeOAuthKeychain
		}
		return claudeOAuthLocalBundle{MtimeNS: mtimeNS, Source: source}, nil
	}
	cred.ExpiresAtMS = oauthPayloadEpochMillis(cred.ExpiresAtMS)
	return claudeOAuthLocalBundle{
		Credential:          cred,
		MtimeNS:             mtimeNS,
		Newer:               claudeLocalBundleNewer(cred.ExpiresAtMS, syncedExpires),
		Source:              source,
		KeychainUnavailable: keychainErr != nil,
	}, nil
}

// claudeLocalBundleNewer reports whether the local login rotated since the
// last sync. Every Claude Code refresh or login moves expiresAt forward.
func claudeLocalBundleNewer(localExpires, syncedExpires int64) bool {
	if syncedExpires <= 0 {
		return true
	}
	return localExpires > syncedExpires
}

// claudeServerMarkerNewer reports whether Preloop rotated its copy since the
// last sync. Without a server stamp the local expiry is the reference.
func claudeServerMarkerNewer(marker codexOAuthServerMarker, state *localEnrollmentState, localExpires int64) bool {
	if state != nil && state.ClaudeOAuthSyncedServerExpiresMS > 0 {
		return marker.Expires > state.ClaudeOAuthSyncedServerExpiresMS
	}
	return marker.Expires > localExpires
}

// newestClaudeOAuthMarker returns the usable marker with the latest expiry,
// skipping other credential types and rows whose last refresh failed (a dead
// copy must never overwrite a working login).
func newestClaudeOAuthMarker(markers []codexOAuthServerMarker) *codexOAuthServerMarker {
	var best *codexOAuthServerMarker
	for i := range markers {
		marker := markers[i]
		if strings.TrimSpace(marker.CredentialType) != anthropicClaudeCodeOAuthCredentialType {
			continue
		}
		if (marker.CredentialsStatus != "" && marker.CredentialsStatus != "active") || marker.Expires <= 0 {
			continue
		}
		if best == nil || marker.Expires > best.Expires {
			best = &marker
		}
	}
	return best
}

// syncClaudeOAuthCredentials reconciles the local Claude Code login with
// Preloop's copy. force is the manual command: it always reads the marker
// and, unless Preloop's copy wins, pushes the local bundle. A pull only
// happens when a local login exists.
func syncClaudeOAuthCredentials(
	agent AgentConfig,
	state *localEnrollmentState,
	force bool,
) (claudeOAuthSyncOutcome, error) {
	return syncClaudeOAuthCredentialsWithMode(agent, state, force, claudeOAuthSyncInline)
}

func syncClaudeOAuthCredentialsWithMode(
	agent AgentConfig,
	state *localEnrollmentState,
	force bool,
	mode claudeOAuthSyncMode,
) (claudeOAuthSyncOutcome, error) {
	if state == nil {
		loaded, err := loadLocalEnrollmentState(agent)
		if err != nil {
			return claudeOAuthSyncOutcome{}, fmt.Errorf("claude code oauth sync: enrollment state not found: %w", err)
		}
		state = loaded
	}
	if state.SubscriptionSeat != nil && state.SubscriptionSeat.Choice == "stored" {
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	}
	if !claudeSubscriptionRoutingEnabled(state) || isClaudeAccessOnlySource(state.ClaudeOAuthCredentialSource) {
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	}
	if state.ClaudeRecoveryIdentity != "" && state.ClaudeRecoveryIdentity != claudeRecoveryAccount() {
		return claudeOAuthSyncOutcome{}, errClaudeRecoveryIdentity
	}
	backoff := !force && claudeOAuthSyncBackoffActive(state)
	cutoff := time.Now()
	if mode == claudeOAuthSyncToolHook {
		cutoff = cutoff.Add(claudeOAuthPreToolWindow)
	}
	if mode == claudeOAuthSyncAfterToolHook {
		cutoff = cutoff.Add(claudeOAuthPostToolWindow)
	}
	localExpiring := state.ClaudeOAuthSyncedLocalExpiresMS > 0 &&
		state.ClaudeOAuthSyncedLocalExpiresMS <= cutoff.UnixMilli()
	if backoff && state.ClaudeOAuthFailedExpiresMS == 0 && !localExpiring {
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	}
	checkDue := force || mode == claudeOAuthSyncWorker || claudeOAuthServerCheckDue(state) || localExpiring
	if mode == claudeOAuthSyncAfterToolHook {
		// Session and pre-tool hooks do periodic marker reads. A healthy
		// Keychain login needs no password-store access on tool completion.
		if state.ClaudeOAuthCredentialSource == claudeOAuthSourceKeychain &&
			state.ClaudeOAuthSyncedLocalExpiresMS > cutoff.UnixMilli() {
			return claudeOAuthSyncOutcome{Unchanged: true}, nil
		}
		checkDue = localExpiring
	}
	bundle, err := evaluateClaudeOAuthLocalBundle(state, checkDue, force)
	if backoff && (err != nil || bundle.Credential == nil ||
		bundle.Credential.ExpiresAtMS <= state.ClaudeOAuthFailedExpiresMS) {
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	}
	if err != nil {
		if force {
			return claudeOAuthSyncOutcome{}, err
		}
		return recordClaudeOAuthSyncFailure(state, err)
	}
	if bundle.Credential == nil {
		if force {
			return claudeOAuthSyncOutcome{}, errors.New(`claude code oauth sync: no usable local Claude subscription login found; run preloop agents reconnect "Claude Code" to sign in and repair this enrollment`)
		}
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	}
	if bundle.KeychainUnavailable && !force {
		return recordClaudeOAuthSyncFailure(state, fmt.Errorf(
			`%w To explicitly select the credentials file, run preloop agents sync-credentials "Claude Code".`, errClaudeOAuthKeychain,
		))
	}
	if mode == claudeOAuthSyncAfterToolHook && (!bundle.Newer || bundle.Credential.ExpiresAtMS <= time.Now().UnixMilli()) {
		// Claude can start renewal only after this hook returns. Watch the
		// login store while its next model request runs and can retry.
		if bundle.Credential.ExpiresAtMS <= cutoff.UnixMilli() {
			return claudeOAuthSyncOutcome{Unchanged: true}, watchClaudeNativeRotation(state)
		}
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	}
	if !force && !bundle.Newer && !checkDue {
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	}
	state.ClaudeOAuthFailedExpiresMS = bundle.Credential.ExpiresAtMS
	client, err := newClaudeOAuthSyncClient()
	if err != nil {
		return recordClaudeOAuthSyncFailure(state, fmt.Errorf("claude code oauth sync: %w", err))
	}
	if client == nil || !client.IsAuthenticated() {
		return recordClaudeOAuthSyncFailure(state, fmt.Errorf(
			"claude code oauth sync: CLI session is missing or stale; run preloop login",
		))
	}
	client.SetTimeout(claudeOAuthSyncAttemptTimeout)
	outcome, err := reconcileClaudeOAuthBundle(client, agent, state, bundle, force, mode)
	var apiErr *api.APIError
	if errors.As(err, &apiErr) {
		if apiErr.StatusCode == http.StatusUpgradeRequired {
			return outcome, errClaudeOAuthVersionMismatch
		}
		return outcome, fmt.Errorf("claude code oauth sync: server refused the request (HTTP %d)", apiErr.StatusCode)
	}
	return outcome, err
}

func reconcileClaudeOAuthBundle(
	client *api.Client,
	agent AgentConfig,
	state *localEnrollmentState,
	bundle claudeOAuthLocalBundle,
	force bool,
	mode claudeOAuthSyncMode,
) (claudeOAuthSyncOutcome, error) {
	pushWanted := force || bundle.Newer
	ids := cleanCodexOAuthModelIDs(state.ClaudeOAuthSyncModelIDs)
	var groups []codexOAuthSyncGroup
	if pushWanted || len(ids) == 0 {
		listed, err := listSubscriptionOAuthGroups(client, agent, anthropicClaudeCodeOAuthCredentialType)
		if err != nil {
			return recordClaudeOAuthSyncFailure(state, err)
		}
		groups = listed
		ids = codexOAuthGroupTargetIDs(groups)
	}
	markers, missing, markerErr := readCodexOAuthMarkers(client, ids)
	if missing && groups == nil {
		listed, err := listSubscriptionOAuthGroups(client, agent, anthropicClaudeCodeOAuthCredentialType)
		if err != nil {
			return recordClaudeOAuthSyncFailure(state, err)
		}
		groups = listed
		ids = codexOAuthGroupTargetIDs(groups)
		markers, _, markerErr = readCodexOAuthMarkers(client, ids)
	}
	// One rotating bundle must live in exactly one secret. A split
	// enrollment is repaired by reconnect, which uploads once and attaches
	// the other rows; syncing into several secrets would recreate the
	// two-holder race.
	if len(ids) > 1 && groups == nil {
		// The cached ids may predate a reconnect that merged the rows.
		// Confirm against a fresh list before refusing.
		listed, err := listSubscriptionOAuthGroups(client, agent, anthropicClaudeCodeOAuthCredentialType)
		if err != nil {
			return recordClaudeOAuthSyncFailure(state, err)
		}
		groups = listed
		ids = codexOAuthGroupTargetIDs(groups)
		markers, _, markerErr = readCodexOAuthMarkers(client, ids)
	}
	if len(ids) > 1 {
		return recordClaudeOAuthSyncFailure(state, errClaudeOAuthSplitSecrets)
	}
	if markerErr != nil {
		return recordClaudeOAuthSyncFailure(state, markerErr)
	}
	for _, marker := range markers {
		// Repointed Claude models follow the surviving machine's native refresh
		// owner. Its access-only server copy cannot replace this machine's
		// local refresh token, and this machine must never overwrite that copy.
		if marker.MergedLoginID != "" {
			if state.ClaudeOAuthMergedLoginID != marker.MergedLoginID && claudeEnrollmentStateStillPresent(state) {
				state.ClaudeOAuthMergedLoginID = marker.MergedLoginID
				state.ClaudeOAuthSyncModelIDs = ids
				state.ClaudeOAuthServerCheckedAt = time.Now().UTC().Format(time.RFC3339Nano)
				state.ClaudeOAuthSyncedServerExpiresMS = marker.Expires
				state.ClaudeOAuthFailedExpiresMS = 0
				if err := saveLocalEnrollmentState(state); err != nil {
					return claudeOAuthSyncOutcome{}, err
				}
			}
			return claudeOAuthSyncOutcome{Unchanged: true}, nil
		}
		if marker.GatewayOwned {
			return claudeOAuthSyncOutcome{Unchanged: true}, nil
		}
	}
	cutoff := time.Now()
	if mode == claudeOAuthSyncToolHook {
		cutoff = cutoff.Add(claudeOAuthPreToolWindow)
	}
	best := newestClaudeOAuthMarker(markers)
	pull := best != nil && best.Expires > bundle.Credential.ExpiresAtMS &&
		(best.HasRefreshToken == nil || *best.HasRefreshToken)
	if !pull && len(markers) == 1 && markers[0].CredentialType == anthropicClaudeCodeOAuthCredentialType &&
		markers[0].Expires > 0 && markers[0].Expires <= time.Now().UnixMilli() &&
		bundle.Credential.ExpiresAtMS <= time.Now().UnixMilli() && claudeRecoveryEnabled() && claudeRecoveryAccount() != "" {
		switch mode {
		case claudeOAuthSyncHook:
			return claudeOAuthSyncOutcome{Unchanged: true}, watchClaudeNativeRotation(state)
		case claudeOAuthSyncPromptHook, claudeOAuthSyncToolHook:
			if err := watchClaudeNativeRotation(state); err != nil {
				return claudeOAuthSyncOutcome{}, err
			}
			return claudeOAuthSyncOutcome{Unchanged: true}, waitForClaudePublication(agent, state.ClaudeOAuthWatchStartedAt)
		case claudeOAuthSyncWorker:
			return recoverEnrolledClaudeLogin(client, agent, state, bundle, markers[0])
		}
	}
	if !pull && (mode == claudeOAuthSyncPromptHook || mode == claudeOAuthSyncToolHook) &&
		len(markers) == 1 && markers[0].Expires <= cutoff.UnixMilli() &&
		bundle.Credential.ExpiresAtMS <= cutoff.UnixMilli() {
		if rotated := waitForClaudeNativeRotation(state, bundle, claudeOAuthNativeWait); rotated.Credential != nil {
			bundle = rotated
			pushWanted = true
		} else {
			return claudeOAuthSyncOutcome{Unchanged: true}, watchClaudeNativeRotation(state)
		}
	}
	serverNewer := best != nil && claudeServerMarkerNewer(*best, state, bundle.Credential.ExpiresAtMS)
	conflict := serverNewer && bundle.Newer
	// At equal expiry the server can drop its old refresh grant while
	// retaining its access token if the two snapshots differ.
	matchedExpiry := best != nil && best.Expires == bundle.Credential.ExpiresAtMS
	dropLegacyRefresh := matchedExpiry && best.HasRefreshToken != nil && *best.HasRefreshToken

	switch {
	case pull:
		outcome, err := pullClaudeOAuthBundle(client, state, bundle, *best, groups, ids, force)
		if err != nil {
			return recordClaudeOAuthSyncFailure(state, err)
		}
		outcome.Conflict = conflict
		if mode != claudeOAuthSyncInline && outcome.Direction == claudeOAuthSyncDirectionPull &&
			state.ClaudeOAuthSyncedLocalExpiresMS <= time.Now().UnixMilli() && claudeRecoveryEnabled() {
			return outcome, watchClaudeNativeRotation(state)
		}
		return outcome, nil
	case (pushWanted || dropLegacyRefresh) && bundle.Credential.ExpiresAtMS > time.Now().UnixMilli() &&
		(best == nil || best.Expires < bundle.Credential.ExpiresAtMS || (matchedExpiry && !conflict) || dropLegacyRefresh):
		payload := bundle.Credential.gatewayPayload()
		if groups == nil {
			var err error
			groups, err = listSubscriptionOAuthGroups(client, agent, anthropicClaudeCodeOAuthCredentialType)
			if err != nil {
				return recordClaudeOAuthSyncFailure(state, err)
			}
			currentIDs := codexOAuthGroupTargetIDs(groups)
			if len(markers) != 1 || len(groups) != 1 || len(currentIDs) != 1 || currentIDs[0] != markers[0].ModelID {
				return recordClaudeOAuthSyncFailure(state, errClaudeOAuthSplitSecrets)
			}
		}
		outcome, err := pushClaudeOAuthGroups(client, state, bundle, groups, payload)
		outcome.Conflict = conflict && !matchedExpiry && err == nil
		return outcome, err
	default:
		if claudeEnrollmentStateStillPresent(state) {
			if !bundle.FileFallback {
				state.ClaudeOAuthCredentialSource = bundle.Source
			}
			state.ClaudeOAuthServerCheckedAt = time.Now().UTC().Format(time.RFC3339Nano)
			state.ClaudeOAuthSyncModelIDs = ids
			if state.ClaudeOAuthSyncedServerExpiresMS <= 0 && best != nil {
				state.ClaudeOAuthSyncedServerExpiresMS = best.Expires
			}
			_ = saveLocalEnrollmentState(state)
		}
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	}
}

// waitForClaudeNativeRotation gives an in-flight startup refresh a bounded
// chance to commit to the same store. Only a strictly newer, usable bundle can
// replace the reconciler's snapshot.
func waitForClaudeNativeRotation(state *localEnrollmentState, before claudeOAuthLocalBundle, wait time.Duration) claudeOAuthLocalBundle {
	deadline := time.Now().Add(wait)
	interval := 150 * time.Millisecond
	worker := wait == claudeOAuthNativeWatch
	if worker {
		interval = 500 * time.Millisecond
	}
	for time.Now().Before(deadline) {
		time.Sleep(min(interval, time.Until(deadline)))
		if worker {
			enrollment, err := readLocalEnrollmentState(AgentConfig{Name: state.AgentName, ConfigPath: state.ConfigPath})
			if err != nil || enrollment.ClaudeOAuthWatchStartedAt != state.ClaudeOAuthWatchStartedAt {
				break
			}
			if before.Source == claudeOAuthSourceKeychain {
				interval = min(2*interval, 4*time.Second)
			}
		} else if !claudeEnrollmentStateStillPresent(state) {
			break
		}
		current, err := evaluateClaudeOAuthLocalBundle(state, true, false)
		if err != nil || current.KeychainUnavailable {
			// A locked Keychain can still be followed by a renewal that
			// Claude saves to the credentials file. Keep watching.
			continue
		}
		if current.Source != before.Source && !current.FileFallback {
			break
		}
		if current.Credential != nil && current.Credential.ExpiresAtMS > before.Credential.ExpiresAtMS &&
			current.Credential.ExpiresAtMS > time.Now().UnixMilli() {
			return current
		}
		if worker && current.Credential != nil &&
			current.Credential.ExpiresAtMS <= time.Now().UnixMilli() && claudeRecoveryEnabled() && claudeRecoveryAccount() != "" {
			break
		}
	}
	return claudeOAuthLocalBundle{}
}

func waitForClaudePublication(agent AgentConfig, started string) error {
	deadline := time.Now().Add(claudeOAuthNativeWait)
	for time.Now().Before(deadline) {
		time.Sleep(min(100*time.Millisecond, time.Until(deadline)))
		current, err := readLocalEnrollmentState(agent)
		if err != nil || current.ClaudeOAuthWatchStartedAt != started {
			break
		}
		if current.ClaudeRecoveryFailed {
			return errClaudeRecovery
		}
	}
	return nil
}

func watchClaudeNativeRotation(state *localEnrollmentState) error {
	if last, ok := parseCodexOAuthRefreshTime(state.ClaudeOAuthWatchStartedAt); ok && time.Since(last) < claudeOAuthNativeWatch {
		return nil
	}
	if !claudeEnrollmentStateStillPresent(state) {
		return nil
	}
	previousFailure := state.ClaudeRecoveryFailed
	state.ClaudeRecoveryFailed = false
	state.ClaudeOAuthWatchStartedAt = time.Now().UTC().Format(time.RFC3339Nano)
	if err := saveLocalEnrollmentState(state); err != nil {
		return err
	}
	if err := startClaudeOAuthRenewalWorker(state.ClaudeOAuthWatchStartedAt); err != nil {
		state.ClaudeOAuthWatchStartedAt = ""
		state.ClaudeRecoveryFailed = previousFailure
		_ = saveLocalEnrollmentState(state)
		return err
	}
	return nil
}

func pullClaudeOAuthBundle(
	client *api.Client,
	state *localEnrollmentState,
	bundle claudeOAuthLocalBundle,
	marker codexOAuthServerMarker,
	groups []codexOAuthSyncGroup,
	ids []string,
	allowKeychainPrompt bool,
) (claudeOAuthSyncOutcome, error) {
	modelID := strings.TrimSpace(marker.ModelID)
	var exported exportedModelCredential
	path := api.RESTPrefix + "/ai-models/" + url.PathEscape(modelID) + "/credentials/export?purpose=sync"
	if err := client.Post(path, nil, &exported); err != nil {
		var apiErr *api.APIError
		if errors.As(err, &apiErr) {
			return claudeOAuthSyncOutcome{}, &api.APIError{
				StatusCode: apiErr.StatusCode, Body: "credential export failed", SuppressLoginHint: true,
			}
		}
		return claudeOAuthSyncOutcome{}, fmt.Errorf("claude code oauth sync: credential export failed for model %s", modelID)
	}
	if strings.TrimSpace(exported.CredentialType) != anthropicClaudeCodeOAuthCredentialType ||
		!isClaudeCodeOAuthAccessToken(exported.Access) ||
		strings.TrimSpace(exported.Refresh) == "" {
		return claudeOAuthSyncOutcome{}, fmt.Errorf(
			"claude code oauth sync: model %s did not export a complete Claude Code login",
			modelID,
		)
	}
	if exported.Expires <= 0 {
		exported.Expires = marker.Expires
	}
	exported.Expires = oauthPayloadEpochMillis(exported.Expires)
	if exported.Expires <= bundle.Credential.ExpiresAtMS {
		state.ClaudeOAuthServerCheckedAt = time.Now().UTC().Format(time.RFC3339Nano)
		if claudeEnrollmentStateStillPresent(state) {
			_ = saveLocalEnrollmentState(state)
		}
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	}
	// A native Claude process can update the store while the export is in
	// flight. Keep a login that appeared after we decided to pull.
	current, err := evaluateClaudeOAuthLocalBundle(state, true, allowKeychainPrompt)
	if err != nil {
		return claudeOAuthSyncOutcome{}, err
	}
	if current.KeychainUnavailable != bundle.KeychainUnavailable || current.Source != bundle.Source ||
		current.Credential == nil || current.Credential.AccessToken != bundle.Credential.AccessToken ||
		current.Credential.RefreshToken != bundle.Credential.RefreshToken ||
		!claudeEnrollmentStateStillPresent(state) {
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	}
	destination, err := writeClaudeSubscriptionCredentialForSync(exported, bundle.Source)
	if errors.Is(err, errNewerLocalSubscription) {
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	}
	if err != nil {
		return claudeOAuthSyncOutcome{}, errClaudeOAuthStoreWrite
	}
	mtimeNS := bundle.MtimeNS
	if info, statErr := os.Stat(claudeCredentialFilePath()); statErr == nil {
		mtimeNS = info.ModTime().UnixNano()
	}
	// The legacy server rotation is now installed locally. Confirm that
	// access token back to the server so it can discard the shared grant.
	// An expiry comparison under the server's lock protects newer uploads.
	var response aiModelResponse
	err = client.Put(api.RESTPrefix+"/ai-models/"+url.PathEscape(modelID), map[string]any{
		"credential_type":    anthropicClaudeCodeOAuthCredentialType,
		"credential_payload": map[string]any{"access": exported.Access, "expires": exported.Expires},
	}, &response)
	if err != nil {
		var apiErr *api.APIError
		if errors.As(err, &apiErr) {
			return claudeOAuthSyncOutcome{}, &api.APIError{
				StatusCode: apiErr.StatusCode, Body: "credential sync confirmation failed", SuppressLoginHint: true,
			}
		}
		return claudeOAuthSyncOutcome{}, errors.New("claude code oauth sync: could not confirm the stored login")
	}
	state.ClaudeOAuthSyncedLocalExpiresMS = exported.Expires
	if !bundle.FileFallback {
		state.ClaudeOAuthCredentialSource = bundle.Source
	}
	state.ClaudeOAuthSyncedServerExpiresMS = exported.Expires
	state.ClaudeOAuthSyncedFileMtimeNS = mtimeNS
	state.ClaudeOAuthServerCheckedAt = time.Now().UTC().Format(time.RFC3339Nano)
	state.ClaudeOAuthSyncModelIDs = ids
	state.ClaudeOAuthSyncLastAttempt = ""
	state.ClaudeOAuthFailedExpiresMS = 0
	state.ClaudeOAuthWatchStartedAt = ""
	state.ClaudeRecoveryFailed = false
	outcome := claudeOAuthSyncOutcome{
		Direction:   claudeOAuthSyncDirectionPull,
		PulledFrom:  codexOAuthModelLabel(groups, modelID),
		Destination: destination,
	}
	if saveErr := saveLocalEnrollmentState(state); saveErr != nil {
		return outcome, fmt.Errorf("claude code oauth sync: the login was pulled but the local stamp was not saved: %w", saveErr)
	}
	return outcome, nil
}

func pushClaudeOAuthGroups(
	client *api.Client,
	state *localEnrollmentState,
	bundle claudeOAuthLocalBundle,
	groups []codexOAuthSyncGroup,
	payload map[string]interface{},
) (claudeOAuthSyncOutcome, error) {
	updated, err := pushSubscriptionOAuthBundle(
		client,
		groups,
		anthropicClaudeCodeOAuthCredentialType,
		payload, bundle.Credential.identityHint(), "",
	)
	if err != nil {
		// The API response can echo request fields. Keep its body out of hook
		// logs, especially when the update carried a refresh token.
		message := "claude code oauth sync: could not update the stored login"
		var apiErr *api.APIError
		if errors.As(err, &apiErr) {
			err = &api.APIError{StatusCode: apiErr.StatusCode, Body: message, SuppressLoginHint: true}
		} else {
			err = errors.New(message)
		}
		outcome, failErr := recordClaudeOAuthSyncFailure(state, err)
		outcome.Direction = claudeOAuthSyncDirectionPush
		outcome.Updated = updated
		return outcome, failErr
	}
	state.ClaudeOAuthSyncedLocalExpiresMS = bundle.Credential.ExpiresAtMS
	if !bundle.FileFallback {
		state.ClaudeOAuthCredentialSource = bundle.Source
	}
	state.ClaudeOAuthSyncedServerExpiresMS = bundle.Credential.ExpiresAtMS
	state.ClaudeOAuthSyncedFileMtimeNS = bundle.MtimeNS
	state.ClaudeOAuthServerCheckedAt = time.Now().UTC().Format(time.RFC3339Nano)
	state.ClaudeOAuthSyncModelIDs = codexOAuthGroupTargetIDs(groups)
	state.ClaudeOAuthSyncLastAttempt = ""
	state.ClaudeOAuthFailedExpiresMS = 0
	state.ClaudeOAuthWatchStartedAt = ""
	state.ClaudeRecoveryFailed = false
	outcome := claudeOAuthSyncOutcome{Direction: claudeOAuthSyncDirectionPush, Updated: updated}
	if saveErr := saveLocalEnrollmentState(state); saveErr != nil {
		return outcome, fmt.Errorf("claude code oauth sync: credentials were pushed but the local stamp was not saved: %w", saveErr)
	}
	return outcome, nil
}

func claudeOAuthServerCheckDue(state *localEnrollmentState) bool {
	if state == nil {
		return false
	}
	checked, ok := parseCodexOAuthRefreshTime(state.ClaudeOAuthServerCheckedAt)
	if !ok {
		return true
	}
	return time.Since(checked) >= claudeOAuthServerCheckInterval
}

func claudeOAuthSyncBackoffActive(state *localEnrollmentState) bool {
	if state == nil {
		return false
	}
	attempted, ok := parseCodexOAuthRefreshTime(state.ClaudeOAuthSyncLastAttempt)
	if !ok {
		return false
	}
	return time.Since(attempted) < claudeOAuthSyncRetryAfter
}

func recordClaudeOAuthSyncFailure(state *localEnrollmentState, err error) (claudeOAuthSyncOutcome, error) {
	var apiErr *api.APIError
	if errors.As(err, &apiErr) && apiErr.StatusCode == http.StatusUpgradeRequired {
		return claudeOAuthSyncOutcome{}, err
	}
	if state != nil && claudeEnrollmentStateStillPresent(state) {
		state.ClaudeOAuthSyncLastAttempt = time.Now().UTC().Format(time.RFC3339Nano)
		_ = saveLocalEnrollmentState(state)
	}
	return claudeOAuthSyncOutcome{}, err
}

// claudeEnrollmentStateStillPresent keeps an offboard that raced a sync from
// being undone by a stale save.
func claudeEnrollmentStateStillPresent(state *localEnrollmentState) bool {
	if codexEnrollmentStateStillPresent(state) {
		return true
	}
	legacy, err := legacyLocalEnrollmentStatePath(AgentConfig{Name: state.AgentName, ConfigPath: state.ConfigPath})
	if err != nil {
		return false
	}
	_, err = os.Stat(legacy)
	return err == nil
}

// formatClaudeOAuthSyncOutcome is the one line sync-credentials prints for
// Claude Code. It never includes token material.
func formatClaudeOAuthSyncOutcome(outcome claudeOAuthSyncOutcome) string {
	conflict := ""
	switch outcome.Direction {
	case claudeOAuthSyncDirectionPull:
		if outcome.Conflict {
			conflict = "Both copies changed since the last sync; Preloop's copy expires later and replaced the local login. "
		}
		return fmt.Sprintf(
			"%sPulled Preloop's newer Claude Code login from %s into %s.",
			conflict,
			outcome.PulledFrom,
			outcome.Destination,
		)
	case claudeOAuthSyncDirectionPush:
		if len(outcome.Updated) == 0 {
			return "No Claude Code subscription model rows are tagged for this enrollment."
		}
		if outcome.Conflict {
			conflict = "Both copies changed since the last sync; the local login expires later and replaced Preloop's copy. "
		}
		return fmt.Sprintf(
			"%sPushed the local Claude Code login to Preloop. %s",
			conflict,
			formatCodexOAuthSyncLines(outcome.Updated),
		)
	default:
		return "The local Claude Code login and Preloop's copy are already in sync."
	}
}
