package cmd

// Reconcile the native login with the copy used by the Preloop gateway.

import (
	"errors"
	"fmt"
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
	"github.com/preloop/preloop/cli/internal/version"
	"github.com/spf13/cobra"
)

// The Claude sync shares the Codex timing contract: 3 s per attempt, 1 min
// back-off after a failure, and a marker read at most every 2 min while the
// local login is unchanged.
const (
	claudeOAuthSyncAttemptTimeout   = codexOAuthSyncAttemptTimeout
	claudeOAuthSyncRetryAfter       = codexOAuthSyncRetryAfter
	claudeOAuthServerCheckInterval  = codexOAuthServerCheckInterval
	claudeOAuthRenewalWindow        = 10 * time.Minute
	claudeOAuthRenewalTimeout       = 35 * time.Second
	claudeOAuthSourceKeychain       = codexOAuthSourceKeychain
	claudeOAuthSourceFile           = codexOAuthSourceFile
	claudeOAuthSyncDirectionPush    = codexOAuthDirectionPush
	claudeOAuthSyncDirectionPull    = codexOAuthDirectionPull
	claudeCodeSubscriptionAgentName = "Claude Code"
)

// newClaudeOAuthSyncClient builds the operator session. Tests replace it.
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
	return readClaudeOffboardKeychain()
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
}

type claudeOAuthSyncOutcome = codexOAuthSyncOutcome

type claudeOAuthSyncMode uint8

const (
	claudeOAuthSyncInline claudeOAuthSyncMode = iota
	claudeOAuthSyncHook
	claudeOAuthSyncPromptHook
	claudeOAuthSyncWorker
)

var (
	errClaudeOAuthRenewalWorker   = errors.New("claude code oauth sync: renewal worker failed")
	errClaudeOAuthReconnect       = errors.New(`claude code oauth sync: subscription login rejected; run preloop agents reconnect "Claude Code"`)
	errClaudeOAuthVersionMismatch = errors.New("Preloop could not sync the Claude Code subscription with this CLI version. Run preloop update.")
	errClaudeOAuthStoreWrite      = errors.New("claude code oauth sync: could not write the local login; credential stores may be unavailable")
)

func init() {
	agentsCmd.AddCommand(&cobra.Command{
		Use:              "claude-oauth-renew",
		Hidden:           true,
		Args:             cobra.NoArgs,
		PersistentPreRun: func(cmd *cobra.Command, _ []string) { initializeCommandSelection(cmd) },
		RunE:             func(*cobra.Command, []string) error { return runClaudeOAuthRenewalWorker() },
	})
}

func runClaudeOAuthRenewalWorker() error {
	if os.Getenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED") == "1" {
		return nil
	}
	agent, state, ok := claudeEnrollmentForHook()
	if !ok {
		return nil
	}
	_, err := syncClaudeOAuthCredentialsWithMode(agent, state, false, claudeOAuthSyncWorker)
	if err != nil && claudeEnrollmentStateStillPresent(state) {
		state.ClaudeOAuthRenewalFailure = errClaudeOAuthRenewalWorker.Error()
		switch {
		case errors.Is(err, errClaudeOAuthVersionMismatch):
			state.ClaudeOAuthRenewalFailure = errClaudeOAuthVersionMismatch.Error()
		case errors.Is(err, errClaudeOAuthReconnect):
			state.ClaudeOAuthRenewalFailure = errClaudeOAuthReconnect.Error()
		case errors.Is(err, errClaudeOAuthStoreWrite):
			state.ClaudeOAuthRenewalFailure = errClaudeOAuthStoreWrite.Error()
		default:
			var apiErr *api.APIError
			if errors.As(err, &apiErr) {
				state.ClaudeOAuthRenewalFailure = fmt.Sprintf("claude code oauth sync: renewal request failed (HTTP %d)", apiErr.StatusCode)
			}
		}
		_ = saveLocalEnrollmentState(state)
	}
	return err
}

// A provider refresh can outlive the session hook's four-second budget.
// Wait briefly for the usual fast renewal and let a slower worker complete
// the pull after the hook exits. Unset stdio keeps the parent hook's pipes
// independent of the worker.
var startClaudeOAuthRenewalWorker = func() error {
	executable, err := os.Executable()
	if err != nil {
		return err
	}
	args := []string{"agents", "claude-oauth-renew"}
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
		return errors.New("claude code oauth sync: could not start renewal")
	}
	done := make(chan error, 1)
	go func() {
		done <- child.Wait()
	}()
	timer := time.NewTimer(claudeOAuthSyncAttemptTimeout)
	defer timer.Stop()
	select {
	case err := <-done:
		if err != nil {
			return errClaudeOAuthRenewalWorker
		}
	case <-timer.C:
	}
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
func maybeSyncClaudeOAuthFromHook(prompt bool) (notice string) {
	defer func() {
		if recovered := recover(); recovered != nil {
			logClaudeOAuthSyncFailure(fmt.Errorf("internal error: %v", recovered))
		}
	}()
	agent, state, ok := claudeEnrollmentForHook()
	if !ok {
		return ""
	}
	if failure := takeClaudeOAuthRenewalFailure(state); failure != nil {
		logClaudeOAuthSyncFailure(failure)
		if failure.Error() == errClaudeOAuthVersionMismatch.Error() {
			notice = failure.Error()
		}
	}
	mode := claudeOAuthSyncHook
	if prompt {
		mode = claudeOAuthSyncPromptHook
	}
	if _, err := syncClaudeOAuthCredentialsWithMode(agent, state, false, mode); err != nil {
		if errors.Is(err, errClaudeOAuthRenewalWorker) {
			if latest, loadErr := loadLocalEnrollmentState(agent); loadErr == nil {
				if failure := takeClaudeOAuthRenewalFailure(latest); failure != nil {
					err = failure
				}
			}
		}
		logClaudeOAuthSyncFailure(err)
		if err.Error() == errClaudeOAuthVersionMismatch.Error() {
			notice = err.Error()
		}
	}
	return notice
}

// takeClaudeOAuthRenewalFailure consumes a worker's saved diagnostic so a
// delayed failure is reported once, even while the next sync backs off.
func takeClaudeOAuthRenewalFailure(state *localEnrollmentState) error {
	if state.ClaudeOAuthRenewalFailure == "" || !claudeEnrollmentStateStillPresent(state) {
		return nil
	}
	message := state.ClaudeOAuthRenewalFailure
	state.ClaudeOAuthRenewalFailure = ""
	_ = saveLocalEnrollmentState(state)
	return errors.New(message)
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
func evaluateClaudeOAuthLocalBundle(state *localEnrollmentState, fullRead bool) (claudeOAuthLocalBundle, error) {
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
		blob, keychainErr = readClaudeKeychainBlobForSync()
		if state != nil && state.ClaudeOAuthCredentialSource == claudeOAuthSourceKeychain && (keychainErr != nil || strings.TrimSpace(blob) == "") {
			return claudeOAuthLocalBundle{}, errors.New("claude code oauth sync: enrolled Keychain login is unavailable; unlock Keychain or reconnect the subscription")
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
				return claudeOAuthLocalBundle{}, errors.New("claude code oauth sync: Keychain is unavailable and no usable credential file was found")
			}
			return claudeOAuthLocalBundle{MtimeNS: mtimeNS, Source: source}, nil
		}
		blob = string(data)
	}
	cred := parseClaudeOAuthCredentialBlob(blob, 0)
	if cred == nil || strings.TrimSpace(cred.RefreshToken) == "" || cred.ExpiresAtMS <= 0 {
		if keychainErr != nil {
			return claudeOAuthLocalBundle{}, errors.New("claude code oauth sync: Keychain is unavailable and no usable credential file was found")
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
	if state.ModelRoutingDisabled || isClaudeAccessOnlySource(state.ClaudeOAuthCredentialSource) || !urlPointsAtPreloop(lookupString(state.ManagedConfig, "env", "ANTHROPIC_BASE_URL"), state.ManagedServerURL) {
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	}
	backoff := !force && claudeOAuthSyncBackoffActive(state)
	localExpired := state.ClaudeOAuthSyncedLocalExpiresMS > 0 &&
		state.ClaudeOAuthSyncedLocalExpiresMS <= time.Now().UnixMilli()
	if backoff && (mode != claudeOAuthSyncPromptHook || !localExpired) {
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	}
	checkDue := force || mode == claudeOAuthSyncWorker || claudeOAuthServerCheckDue(state) || localExpired
	bundle, err := evaluateClaudeOAuthLocalBundle(state, checkDue)
	if backoff && (err != nil || bundle.Credential == nil || !bundle.Newer) {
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
		return recordClaudeOAuthSyncFailure(state, errors.New(`claude code oauth sync: Keychain is unavailable; unlock it to keep using that login, or run preloop agents sync-credentials "Claude Code" to select the credentials file explicitly, or reconnect the subscription`))
	}
	if !force && !bundle.Newer && !checkDue {
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	}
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
		client.SetTimeout(time.Second)
		var info version.VersionInfo
		if apiErr.StatusCode == http.StatusUpgradeRequired ||
			(client.Get(api.RESTPrefix+"/version", &info) == nil && !info.Accepts(version.Version)) {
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
		if marker.GatewayOwned {
			return claudeOAuthSyncOutcome{Unchanged: true}, nil
		}
	}
	// Access-only copies leave the refresh grant with Claude Code. Its
	// startup refresh can run between SessionStart and UserPromptSubmit.
	// Wait briefly at the prompt so startup itself can start the refresh.
	if mode == claudeOAuthSyncPromptHook && len(markers) == 1 &&
		markers[0].HasRefreshToken != nil && !*markers[0].HasRefreshToken &&
		bundle.Credential.ExpiresAtMS <= time.Now().UnixMilli() {
		if rotated := waitForClaudeNativeRotation(state, bundle); rotated.Credential != nil {
			bundle = rotated
			pushWanted = true
		}
	}
	best := newestClaudeOAuthMarker(markers)
	serverNewer := best != nil && claudeServerMarkerNewer(*best, state, bundle.Credential.ExpiresAtMS)
	conflict := serverNewer && bundle.Newer
	pull := best != nil && best.Expires > bundle.Credential.ExpiresAtMS &&
		(best.HasRefreshToken == nil || *best.HasRefreshToken)
	renew := best != nil && best.HasRefreshToken != nil && (*best.HasRefreshToken || force) &&
		best.Expires == bundle.Credential.ExpiresAtMS &&
		best.Expires <= time.Now().Add(claudeOAuthRenewalWindow).UnixMilli()

	switch {
	case renew && (mode == claudeOAuthSyncHook || mode == claudeOAuthSyncPromptHook):
		if !claudeEnrollmentStateStillPresent(state) {
			return claudeOAuthSyncOutcome{Unchanged: true}, nil
		}
		// Avoid starting another worker on every hook while renewal is in
		// flight. The worker itself always checks the latest local and
		// server copies before it asks the gateway to rotate.
		state.ClaudeOAuthServerCheckedAt = time.Now().UTC().Format(time.RFC3339Nano)
		state.ClaudeOAuthSyncModelIDs = ids
		if err := saveLocalEnrollmentState(state); err != nil {
			return claudeOAuthSyncOutcome{}, err
		}
		if err := startClaudeOAuthRenewalWorker(); err != nil {
			return claudeOAuthSyncOutcome{}, err
		}
		return claudeOAuthSyncOutcome{Unchanged: true}, nil
	case pull || renew:
		outcome, err := pullClaudeOAuthBundle(client, state, bundle, *best, groups, ids, renew)
		if err != nil {
			return recordClaudeOAuthSyncFailure(state, err)
		}
		outcome.Conflict = conflict
		return outcome, nil
	case pushWanted && bundle.Credential.ExpiresAtMS > time.Now().UnixMilli() &&
		(best == nil || best.Expires <= bundle.Credential.ExpiresAtMS):
		payload := bundle.Credential.gatewayPayload()
		if len(markers) > 0 && markers[0].HasRefreshToken != nil && *markers[0].HasRefreshToken {
			payload = bundle.Credential.Payload()
		}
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
		outcome.Conflict = conflict && err == nil
		return outcome, err
	default:
		if claudeEnrollmentStateStillPresent(state) {
			state.ClaudeOAuthCredentialSource = bundle.Source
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
func waitForClaudeNativeRotation(state *localEnrollmentState, before claudeOAuthLocalBundle) claudeOAuthLocalBundle {
	deadline := time.Now().Add(750 * time.Millisecond)
	for time.Now().Before(deadline) {
		time.Sleep(150 * time.Millisecond)
		current, err := evaluateClaudeOAuthLocalBundle(state, true)
		if err != nil || current.Source != before.Source || current.KeychainUnavailable {
			break
		}
		if current.Credential != nil && current.Credential.ExpiresAtMS > before.Credential.ExpiresAtMS &&
			current.Credential.ExpiresAtMS > time.Now().UnixMilli() {
			return current
		}
	}
	return claudeOAuthLocalBundle{}
}

func pullClaudeOAuthBundle(
	client *api.Client,
	state *localEnrollmentState,
	bundle claudeOAuthLocalBundle,
	marker codexOAuthServerMarker,
	groups []codexOAuthSyncGroup,
	ids []string,
	renew bool,
) (claudeOAuthSyncOutcome, error) {
	modelID := strings.TrimSpace(marker.ModelID)
	var exported exportedModelCredential
	purpose := "sync"
	var body any
	if renew {
		purpose = "renew"
		client.SetTimeout(claudeOAuthRenewalTimeout)
		if *marker.HasRefreshToken {
			body = bundle.Credential.gatewayPayload()
		} else {
			body = bundle.Credential.Payload()
		}
	}
	path := api.RESTPrefix + "/ai-models/" + url.PathEscape(modelID) + "/credentials/export?purpose=" + purpose
	if err := client.Post(path, body, &exported); err != nil {
		var apiErr *api.APIError
		if errors.As(err, &apiErr) {
			if renew && apiErr.StatusCode == http.StatusUnauthorized &&
				strings.Contains(apiErr.Error(), "The subscription authorization is no longer valid.") {
				return claudeOAuthSyncOutcome{}, errClaudeOAuthReconnect
			}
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
	current, err := evaluateClaudeOAuthLocalBundle(state, true)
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
	if err != nil {
		return claudeOAuthSyncOutcome{}, errClaudeOAuthStoreWrite
	}
	mtimeNS := bundle.MtimeNS
	if info, statErr := os.Stat(claudeCredentialFilePath()); statErr == nil {
		mtimeNS = info.ModTime().UnixNano()
	}
	state.ClaudeOAuthSyncedLocalExpiresMS = exported.Expires
	state.ClaudeOAuthCredentialSource = bundle.Source
	state.ClaudeOAuthSyncedServerExpiresMS = exported.Expires
	state.ClaudeOAuthSyncedFileMtimeNS = mtimeNS
	state.ClaudeOAuthServerCheckedAt = time.Now().UTC().Format(time.RFC3339Nano)
	state.ClaudeOAuthSyncModelIDs = ids
	state.ClaudeOAuthSyncLastAttempt = ""
	state.ClaudeOAuthRenewalFailure = ""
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
		payload,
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
	state.ClaudeOAuthCredentialSource = bundle.Source
	state.ClaudeOAuthSyncedServerExpiresMS = bundle.Credential.ExpiresAtMS
	state.ClaudeOAuthSyncedFileMtimeNS = bundle.MtimeNS
	state.ClaudeOAuthServerCheckedAt = time.Now().UTC().Format(time.RFC3339Nano)
	state.ClaudeOAuthSyncModelIDs = codexOAuthGroupTargetIDs(groups)
	state.ClaudeOAuthSyncLastAttempt = ""
	state.ClaudeOAuthRenewalFailure = ""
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
	if state != nil && claudeEnrollmentStateStillPresent(state) {
		state.ClaudeOAuthSyncLastAttempt = time.Now().UTC().Format(time.RFC3339Nano)
		_ = saveLocalEnrollmentState(state)
	}
	return claudeOAuthSyncOutcome{}, err
}

// claudeEnrollmentStateStillPresent keeps an offboard that raced a sync from
// being undone by a stale save.
func claudeEnrollmentStateStillPresent(state *localEnrollmentState) bool {
	return codexEnrollmentStateStillPresent(state)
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
