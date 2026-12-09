package cmd

// Recover a server-held subscription login before decommissioning an agent.
// Current Claude workstation enrollments retain their own refresh token.

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/zalando/go-keyring"
)

const (
	anthropicClaudeCodeOAuthCredentialType = "oauth_anthropic_claude_code"
	openaiCodexOAuthCredentialType         = "oauth_openai_codex"
)

type exportedModelCredential struct {
	SecretID       string `json:"secret_id"`
	GatewayOwned   bool   `json:"gateway_owned"`
	CredentialType string `json:"credential_type"`
	Access         string `json:"access"`
	Refresh        string `json:"refresh"`
	Expires        int64  `json:"expires"`
	AccountID      string `json:"account_id"`
	// LastRefresh is when Preloop last wrote the bundle (RFC 3339, UTC).
	// Older servers omit it.
	LastRefresh string `json:"last_refresh"`
}

// subscriptionRestoreOutcome distinguishes bindings that need no recovery from
// a completed recovery and a required recovery that failed.
type subscriptionRestoreOutcome string

const (
	subscriptionRestoreNotApplicable subscriptionRestoreOutcome = "not_applicable"
	subscriptionRestoreKept          subscriptionRestoreOutcome = "retained"
	subscriptionRestoreSucceeded     subscriptionRestoreOutcome = "restored"
	subscriptionRestoreFailed        subscriptionRestoreOutcome = "required_failed"
)

// restoreSubscriptionLoginOnOffboard must finish before any offboard mutation.
// API response bodies and credential-store errors are intentionally not included
// in errors: either can contain credentials.
func restoreSubscriptionLoginOnOffboard(client *api.Client, agent AgentConfig, detail *managedAgentDetailResponse, writer io.Writer) (subscriptionRestoreOutcome, error) {
	return handleSubscriptionLoginOnOffboard(client, agent, detail, writer, false, nil)
}

func handleSubscriptionLoginOnOffboard(client *api.Client, agent AgentConfig, detail *managedAgentDetailResponse, writer io.Writer, checkOnly bool, disabled []string) (subscriptionRestoreOutcome, error) {
	wantType := ""
	switch {
	case isClaudeCodeAgent(agent):
		wantType = anthropicClaudeCodeOAuthCredentialType
	case isCodexCLIAgent(agent):
		wantType = openaiCodexOAuthCredentialType
	default:
		return subscriptionRestoreNotApplicable, nil
	}
	fail := func(reason string) (subscriptionRestoreOutcome, error) {
		return subscriptionRestoreFailed, fmt.Errorf("offboard stopped before cleanup: %s; live remote credentials and enrollment state retained, retry after recovery is available", reason)
	}
	handbackFailure := func(err error) (subscriptionRestoreOutcome, error) {
		var response *api.APIError
		if errors.As(err, &response) && response.Handback != nil && response.Handback.CanKeep &&
			(response.Handback.Code == "model_in_use" || response.Handback.Code == "other_agent") {
			fmt.Fprintln(writer, "Keeping the shared subscription models and credential because another flow or agent still uses them.") //nolint:errcheck
			for _, flow := range response.Handback.Flows {
				fmt.Fprintf(writer, "  %s\n", flow.Name) //nolint:errcheck
			}
			return subscriptionRestoreKept, nil
		}
		return fail(subscriptionHandbackError(err))
	}
	// An unmatched install has no remote model cleanup can delete, so keep the
	// local-only offboard path. Recovery is required only when detail != nil.
	if detail == nil {
		return subscriptionRestoreNotApplicable, nil
	}
	if client == nil || !client.IsAuthenticated() {
		return fail("cannot verify subscription model bindings")
	}
	state, _ := loadLocalEnrollmentState(agent)
	if state != nil && state.SubscriptionSeat != nil && state.SubscriptionSeat.Choice == "stored" {
		fmt.Fprintln(writer, "Keeping the account’s stored subscription login and this machine’s native login.") //nolint:errcheck
		return subscriptionRestoreKept, nil
	}
	bound := map[string]bool{}
	for _, binding := range detail.Agent.ConfiguredModels {
		if id := strings.TrimSpace(binding.AIModelID); id != "" {
			bound[id] = true
		}
	}
	// This endpoint returns safe model metadata, never the credential bundle.
	var models []aiModelResponse
	if err := client.Get(api.RESTPrefix+"/ai-models", &models); err != nil {
		return fail("cannot resolve bound credential types")
	}
	applicable := []aiModelResponse{}
	identities := map[string]bool{}
	for _, model := range models {
		if !bound[model.ID] && ((state != nil && state.SubscriptionSeat != nil) || !subscriptionOwnedByAgent(model, detail.Agent.ID)) {
			continue
		}
		delete(bound, model.ID)
		if strings.TrimSpace(model.CredentialType) == wantType {
			identity := "secret:" + strings.TrimSpace(model.CredentialsSecretID)
			if strings.TrimSpace(model.CredentialsSecretID) == "" {
				// Older servers may omit the identity. Never assume two such
				// rows share a login merely because their provider matches.
				identity = "model:" + model.ID
			}
			if !identities[identity] {
				identities[identity] = true
				applicable = append(applicable, model)
			}
		}
	}
	if len(bound) != 0 {
		return fail("bound model metadata is missing")
	}
	if len(applicable) == 0 {
		return subscriptionRestoreNotApplicable, nil
	}
	// Family aliases sharing a secret need exactly one export and write.
	// Distinct or unverified identities cannot safely replace one local login.
	if len(applicable) > 1 {
		return fail("bound models use distinct or unverified subscription credentials; recover each subscription separately before retrying offboard")
	}
	path := api.RESTPrefix + "/ai-models/" + url.PathEscape(applicable[0].ID) + "/credentials/"
	query := "?agent_id=" + url.QueryEscape(detail.Agent.ID)
	if checkOnly {
		if err := client.Post(path+"hand-back"+query, handbackPayload(map[string]any{"secret_id": applicable[0].CredentialsSecretID, "mode": "check"}, disabled), nil); err != nil {
			return handbackFailure(err)
		}
		return subscriptionRestoreNotApplicable, nil
	}
	routingOff := state != nil && state.ModelRoutingDisabled
	if offboardNoLoginRestore || routingOff || (isClaudeCodeAgent(agent) && claudeLoginIsAccessOnly(agent)) {
		mode := "access_only"
		if offboardNoLoginRestore {
			mode = "discard"
		}
		if err := finishSubscriptionHandback(client, path, query, applicable[0].CredentialsSecretID, mode, writer, disabled); err != nil {
			return handbackFailure(err)
		}
		if offboardNoLoginRestore {
			fmt.Fprintln(writer, "  Subscription login discarded (--no-login-restore).") //nolint:errcheck
		} else if routingOff {
			fmt.Fprintln(writer, "  Local login retained on this machine.") //nolint:errcheck
		} else if state != nil && state.ClaudeOAuthCredentialSource == claudeOAuthSourceSetupToken {
			fmt.Fprintln(writer, "  Dedicated Claude subscription token removed from Preloop.") //nolint:errcheck
		} else {
			fmt.Fprintln(writer, "  Environment subscription token retained on this machine.") //nolint:errcheck
		}
		return subscriptionRestoreNotApplicable, nil
	}
	bundle, keyPath, receiveErr := receiveSubscriptionLogin(client, agent, path, applicable[0].CredentialsSecretID, query, disabled)
	if receiveErr != nil {
		return handbackFailure(receiveErr)
	}
	if strings.TrimSpace(bundle.SecretID) == "" {
		return fail("server did not identify the frozen subscription")
	}
	// Claude Code accepts a long-lived access-only bundle (access, no refresh or
	// expires). Codex refreshes a single-use token, so refresh, expires, and
	// account_id are mandatory there.
	if bundle.CredentialType != wantType || strings.TrimSpace(bundle.Access) == "" {
		return fail("required subscription export is incomplete or has the wrong credential type")
	}
	if wantType == openaiCodexOAuthCredentialType &&
		(strings.TrimSpace(bundle.Refresh) == "" || bundle.Expires <= 0 || strings.TrimSpace(bundle.AccountID) == "") {
		return fail("required subscription export is incomplete or has the wrong credential type")
	}
	if wantType == anthropicClaudeCodeOAuthCredentialType && bundle.Refresh == "" && bundle.Expires > 0 {
		if err := finishSubscriptionHandback(client, path, query, bundle.SecretID, "installed", writer, disabled); err != nil {
			return handbackFailure(err)
		}
		_ = os.Remove(keyPath)
		fmt.Fprintln(writer, "  Claude Code retained its local subscription login.") //nolint:errcheck
		return subscriptionRestoreSucceeded, nil
	}
	var destination string
	var err error
	if wantType == anthropicClaudeCodeOAuthCredentialType {
		source := ""
		if state, loadErr := loadLocalEnrollmentState(agent); loadErr == nil {
			source = state.ClaudeOAuthCredentialSource
		}
		destination, err = writeClaudeSubscriptionCredentialToSource(bundle, source)
	} else {
		destination, err = writeCodexSubscriptionCredential(bundle)
	}
	if errors.Is(err, errNewerLocalSubscription) {
		return fail("a different local login was preserved; verify it and run offboard --no-login-restore to keep it")
	}
	if err != nil {
		return fail("required active local credential-store write failed")
	}
	fmt.Fprintf(writer, "  Restored subscription login: live token written back to %s.\n", destination) //nolint:errcheck
	if err := finishSubscriptionHandback(client, path, query, bundle.SecretID, "installed", writer, disabled); err != nil {
		return subscriptionRestoreFailed, fmt.Errorf("login restored locally; retry offboard to finish server cleanup: %s", subscriptionHandbackError(err))
	}
	_ = os.Remove(keyPath)
	return subscriptionRestoreSucceeded, nil
}

func subscriptionOwnedByAgent(model aiModelResponse, agentID string) bool {
	if agentID == "" || !isOAuthCredentialType(model.CredentialType) {
		return false
	}
	if owner, ok := model.MetaData["onboarding_subscription_owner"].(string); ok && owner != "" {
		return owner == agentID
	}
	return model.MetaData["managed_agent_id"] == agentID && model.MetaData["source_agent"] != "account-ai-model"
}

func handbackPayload(body map[string]any, disabled []string) map[string]any {
	if len(disabled) > 0 {
		body["disabled_flow_ids"] = disabled
	}
	return body
}

func finishSubscriptionHandback(client *api.Client, path, query, secretID, mode string, writer io.Writer, disabled []string) error {
	var removed struct {
		Models []string `json:"removed_models"`
	}
	if err := client.Post(path+"hand-back"+query, handbackPayload(map[string]any{"secret_id": secretID, "mode": mode}, disabled), &removed); err != nil {
		return err
	}
	fmt.Fprintf(writer, "  Removed subscription secret %s and models: %s.\n", secretID, strings.Join(removed.Models, ", ")) //nolint:errcheck
	return nil
}

// Read only the documented flow names from a refusal. A proxy error body can
// contain credential material and must never be copied into terminal output.
func subscriptionHandbackError(err error) string {
	if errors.Is(err, errLocalDeliveryKey) || errors.Is(err, errDeliveryMachine) {
		return err.Error()
	}
	var response *api.APIError
	if errors.As(err, &response) {
		if response.StatusCode == 404 {
			return "safe subscription hand-back is unavailable; update the Preloop server and retry"
		}
		if response.Handback == nil {
			return "required subscription credential export failed"
		}
		if response.Handback.Code == "other_agent" {
			return "another agent uses this subscription; change its model before offboarding"
		}
		if response.Handback.Code == "rotating_login" {
			return "this enrollment still holds a rotating login. Restore it from a model-routing enrollment, or verify your local login before explicitly choosing --no-login-restore"
		}
		if response.Handback.Code == "model_in_use" {
			names := []string{}
			for _, flow := range response.Handback.Flows {
				names = append(names, flow.Name)
			}
			return "flows still select this subscription; rerun offboard to review the choices: " + strings.Join(names, ", ")
		}
	}
	return "required subscription credential export failed"
}

var errNewerLocalSubscription = errors.New("the local login is newer than the frozen subscription")

// These seams keep tests away from actual operating-system credential stores.
var readClaudeOffboardKeychain = defaultReadClaudeOffboardKeychain
var writeClaudeOffboardKeychain = defaultWriteClaudeOffboardKeychain
var readCodexOffboardKeychain = defaultReadCodexOffboardKeychain
var writeOffboardCredentialStoreFile = writeOffboardCredentialFile

func defaultReadClaudeOffboardKeychain() (string, error) {
	return readClaudeKeychain(context.Background())
}

func readClaudeKeychain(ctx context.Context) (string, error) {
	if runtime.GOOS != "darwin" {
		return "", nil
	}
	output, err := exec.CommandContext(ctx, "security", "find-generic-password", "-s", "Claude Code-credentials", "-w").Output()
	if err != nil {
		if errors.Is(ctx.Err(), context.DeadlineExceeded) {
			return "", errors.New("timed out reading the active Claude Code Keychain")
		}
		var exitErr *exec.ExitError
		if errors.As(err, &exitErr) {
			if exitErr.ExitCode() == 44 { // errSecItemNotFound
				return "", nil
			}
			return "", claudeKeychainReadError(exitErr.ExitCode())
		}
		return "", errors.New("cannot read active Claude Code keychain: the security tool could not run")
	}
	blob := strings.TrimSpace(string(output))
	if blob == "" {
		return "", errors.New("active Claude Code keychain credential is empty")
	}
	return normalizeClaudeKeychainOutput(blob), nil
}

// claudeKeychainReadError explains a failed `security find-generic-password`
// by its exit status, so a person can tell a locked Keychain from a denial.
func claudeKeychainReadError(code int) error {
	reason := fmt.Sprintf("security exit %d", code)
	switch code {
	case 36: // errSecInteractionNotAllowed
		reason = "the login Keychain is locked or not reachable from this session " +
			"(security exit 36, user interaction is not allowed; typical over SSH or in a tmux started over SSH)"
	case 51: // errSecAuthFailed
		reason = "access to the item was denied (security exit 51)"
	case 128: // errSecUserCanceled
		reason = "the Keychain access prompt was cancelled (security exit 128)"
	}
	return errors.New("cannot read active Claude Code keychain: " + reason)
}

func normalizeClaudeKeychainOutput(blob string) string {
	// security -w can render a JSON item as hex, for example when it
	// contains non-ASCII metadata. Decode only a JSON object so plain
	// credential strings retain their original meaning.
	if decoded, err := hex.DecodeString(blob); err == nil {
		if candidate := strings.TrimSpace(string(decoded)); strings.HasPrefix(candidate, "{") && json.Valid([]byte(candidate)) {
			return candidate
		}
	}
	return blob
}

func defaultWriteClaudeOffboardKeychain(blob string) error {
	// Update the account on the existing active item, which need not be $USER.
	// Metadata-only lookup avoids creating a second item alongside the stale one.
	metadata, err := exec.Command("security", "find-generic-password", "-s", "Claude Code-credentials").CombinedOutput()
	if err != nil {
		return errors.New("cannot identify active Claude Code keychain account")
	}
	account := regexp.MustCompile(`"acct"<blob>="([^"\r\n]*)"`).FindSubmatch(metadata)
	if len(account) != 2 {
		return errors.New("cannot identify active Claude Code keychain account")
	}
	return exec.Command("security", "add-generic-password", "-U", "-s", "Claude Code-credentials", "-a", string(account[1]), "-w", blob).Run()
}

func defaultReadCodexOffboardKeychain() (string, error) {
	if runtime.GOOS != "darwin" {
		return "", nil
	}
	blob, err := readCodexKeychainBlobForSync()
	if errors.Is(err, keyring.ErrNotFound) {
		return "", nil
	}
	if err == nil && strings.TrimSpace(blob) == "" {
		return "", errors.New("active Codex keychain credential is empty")
	}
	return blob, err
}

func readOffboardCredentialFile(path string) ([]byte, error) {
	data, err := os.ReadFile(path)
	if os.IsNotExist(err) {
		return nil, nil
	}
	return data, err
}

// writeOffboardCredentialFile uses a same-directory rename. Unlike the generic
// writer, a failed rename must never remove the existing credential file.
func writeOffboardCredentialFile(path string, data []byte) error {
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		return err
	}
	perm := os.FileMode(0600)
	if info, err := os.Stat(path); err == nil {
		perm &= info.Mode().Perm()
	}
	file, err := os.CreateTemp(filepath.Dir(path), ".credential-*.json")
	if err != nil {
		return err
	}
	defer os.Remove(file.Name()) //nolint:errcheck
	if err := file.Chmod(perm); err != nil {
		_ = file.Close()
		return err
	}
	if _, err := file.Write(data); err != nil {
		_ = file.Close()
		return err
	}
	if err := file.Sync(); err != nil {
		_ = file.Close()
		return err
	}
	if err := file.Close(); err != nil {
		return err
	}
	return os.Rename(file.Name(), path)
}

// writeClaudeSubscriptionCredential updates the active store and preserves its
// unrelated fields. An existing macOS keychain is the active store; its read or
// write failure cannot be replaced by a successful fallback file write.
func writeClaudeSubscriptionCredential(bundle exportedModelCredential) (string, error) {
	return writeClaudeSubscriptionCredentialToSource(bundle, "")
}

// writeClaudeSubscriptionCredentialToSource honors the enrolled store. Unknown
// enrollments retain active-Keychain semantics and fail closed on read errors.
func writeClaudeSubscriptionCredentialToSource(bundle exportedModelCredential, source string) (string, error) {
	_, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	path := filepath.Join(claudeConfigHome(), ".credentials.json")
	if resolved, err := filepath.EvalSymlinks(path); err == nil {
		path = resolved
	}
	blob := ""
	if source != claudeOAuthSourceFile {
		blob, err = readClaudeOffboardKeychain()
		if err != nil {
			return "", err
		}
		if source == claudeOAuthSourceKeychain && strings.TrimSpace(blob) == "" {
			return "", errors.New("enrolled Claude Code keychain login is unavailable")
		}
	}
	existing := []byte(blob)
	if blob == "" {
		existing, err = readOffboardCredentialFile(path)
		if err != nil {
			return "", err
		}
	}
	document := map[string]interface{}{}
	if len(existing) > 0 {
		if err := json.Unmarshal(existing, &document); err != nil || document == nil {
			return "", errors.New("invalid existing Claude credential document")
		}
	}
	container, ok := asObjectMap(document["claudeAiOauth"])
	if !ok {
		container = map[string]interface{}{}
	}
	localRefresh := lookupString(container, "refreshToken")
	localAccess := lookupString(container, "accessToken")
	if bundle.SecretID != "" && (bundle.GatewayOwned && localAccess != "" && localAccess != bundle.Access ||
		localRefresh != "" && localRefresh != bundle.Refresh &&
			(bundle.Expires == 0 || coerceEpochMillis(container["expiresAt"]) >= bundle.Expires)) {
		return "", errNewerLocalSubscription
	}
	if bundle.SecretID == "" && localAccess != "" && localAccess != bundle.Access &&
		bundle.Expires > 0 && coerceEpochMillis(container["expiresAt"]) >= bundle.Expires {
		return "", errNewerLocalSubscription
	}
	// Do not rewrite an identical local login merely to change JSON formatting.
	if lookupString(container, "accessToken") == strings.TrimSpace(bundle.Access) &&
		(bundle.Refresh == "" || lookupString(container, "refreshToken") == strings.TrimSpace(bundle.Refresh)) &&
		(bundle.Expires <= 0 || coerceEpochMillis(container["expiresAt"]) == bundle.Expires) {
		if blob != "" {
			return "the macOS Keychain", nil
		}
		return path, nil
	}
	container["accessToken"] = strings.TrimSpace(bundle.Access)
	if refresh := strings.TrimSpace(bundle.Refresh); refresh != "" {
		container["refreshToken"] = refresh
	}
	if bundle.Expires > 0 {
		container["expiresAt"] = bundle.Expires
	}
	document["claudeAiOauth"] = container
	data, err := json.MarshalIndent(document, "", "  ")
	if err != nil {
		return "", err
	}
	if blob != "" {
		if err := writeClaudeOffboardKeychain(string(data)); err != nil {
			return "", err
		}
		return "the macOS Keychain", nil
	}
	if err := writeOffboardCredentialStoreFile(path, data); err != nil {
		return "", err
	}
	return path, nil
}

// writeCodexSubscriptionCredential preserves local metadata in the active
// file or keychain, including id_token, which Codex refreshes itself.
func writeCodexSubscriptionCredential(bundle exportedModelCredential) (string, error) {
	path := resolveCodexAuthWritePath()
	blob, err := readCodexOffboardKeychain()
	if err != nil {
		return "", err
	}
	existing := []byte(blob)
	if blob == "" {
		existing, err = readOffboardCredentialFile(path)
		if err != nil {
			return "", err
		}
	}
	if len(existing) > 0 && !json.Valid(existing) {
		return "", errors.New("invalid existing Codex credential document")
	}
	lastRefresh := normalizeCodexOAuthLastRefresh(bundle.LastRefresh)
	if lastRefresh == "" {
		lastRefresh = time.Now().UTC().Format(time.RFC3339Nano)
	}
	data, err := mergeCodexAuthDocument(existing, bundle, lastRefresh)
	if err != nil {
		return "", err
	}
	if blob != "" {
		if err := writeCodexKeychainBlobForSync(string(data)); err != nil {
			return "", err
		}
		return "the macOS Keychain", nil
	}
	if err := writeOffboardCredentialStoreFile(path, data); err != nil {
		return "", err
	}
	return path, nil
}

// resolveCodexAuthWritePath returns the file Codex reads its login from. A
// symlinked auth.json is resolved so the atomic rename replaces the target
// and not the link.
func resolveCodexAuthWritePath() string {
	path := resolveCodexAuthPath()
	if resolved, err := filepath.EvalSymlinks(path); err == nil {
		return resolved
	}
	return path
}

// mergeCodexAuthDocument writes the bundle into a Codex auth document (the
// auth.json shape, which is also the Keychain blob). tokens.access_token,
// tokens.refresh_token, tokens.account_id, and last_refresh are set. Every
// other field, including tokens.id_token, auth_mode, and OPENAI_API_KEY, is
// kept as it was. A missing or corrupt document is rebuilt.
func mergeCodexAuthDocument(
	existing []byte,
	bundle exportedModelCredential,
	lastRefresh string,
) ([]byte, error) {
	document := map[string]interface{}{}
	if len(existing) > 0 {
		if err := json.Unmarshal(existing, &document); err != nil || document == nil {
			document = map[string]interface{}{}
		}
	}
	tokens, ok := asObjectMap(document["tokens"])
	if !ok {
		tokens = map[string]interface{}{}
	}
	tokens["access_token"] = strings.TrimSpace(bundle.Access)
	if refresh := strings.TrimSpace(bundle.Refresh); refresh != "" {
		tokens["refresh_token"] = refresh
	}
	if accountID := strings.TrimSpace(bundle.AccountID); accountID != "" {
		tokens["account_id"] = accountID
	}
	document["tokens"] = tokens
	document["last_refresh"] = lastRefresh
	return json.MarshalIndent(document, "", "  ")
}
