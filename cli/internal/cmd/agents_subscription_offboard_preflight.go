package cmd

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
)

// preflightClaudeOffboardStore checks the selected destination before export
// can rotate a server grant. The source marker is also written by older builds
// that support explicit file/Keychain selection; read it without guessing from
// the mere presence of a credentials file beside a locked Keychain.
func preflightClaudeOffboardStore(client *api.Client, agent AgentConfig, detail *managedAgentDetailResponse) error {
	if !isClaudeCodeAgent(agent) || detail == nil || len(detail.Agent.ConfiguredModels) == 0 {
		return nil
	}
	var models []aiModelResponse
	if client == nil || client.Get(api.RESTPrefix+"/ai-models", &models) != nil {
		return errors.New("offboard stopped before export: cannot verify subscription bindings; server credentials and enrollment retained")
	}
	bound := map[string]bool{}
	for _, binding := range detail.Agent.ConfiguredModels {
		bound[binding.AIModelID] = true
	}
	needsRestore := false
	for _, model := range models {
		if bound[model.ID] && model.CredentialType == anthropicClaudeCodeOAuthCredentialType {
			needsRestore = true
		}
	}
	if !needsRestore {
		return nil
	}
	var marker struct {
		Source string `json:"claude_oauth_credential_source"`
	}
	if path, err := localEnrollmentStatePath(agent.Name, agent.ConfigPath); err == nil {
		if data, err := os.ReadFile(path); err == nil {
			_ = json.Unmarshal(data, &marker)
		}
	}
	return checkClaudeOffboardStore(marker.Source)
}

const offboardStoreRetained = "No server credentials were revoked; enrollment and gateway configuration are retained."

// offboardStoreError names the store offboard checked, why it chose that
// store, and what went wrong. The caller appends further advice after a period.
func offboardStoreError(source, why string, cause error, advice string) error {
	return fmt.Errorf(
		"offboard stopped before export: cannot restore the Claude login to %s (%s): %v. %s %s",
		claudeLoginSourceDescription(source), why, cause, offboardStoreRetained, strings.TrimSuffix(advice, "."),
	)
}

// checkClaudeOffboardStore verifies the store the login restore will write.
func checkClaudeOffboardStore(source string) error {
	const keychainAdvice = "Run offboard in a terminal of this Mac's desktop session (not over SSH or in a tmux started over SSH), " +
		"or run `security unlock-keychain ~/Library/Keychains/login.keychain-db` first, then retry offboard."
	const fileAdvice = "Make the credentials file a writable JSON document (or remove it), then retry offboard."
	switch source {
	case claudeOAuthSourceFile:
		if err := preflightClaudeCredentialFile(); err != nil {
			return offboardStoreError(source, "this enrollment recorded the credentials file as the login store", err, fileAdvice)
		}
		return nil
	case "", claudeOAuthSourceKeychain:
		why := "this enrollment recorded the macOS Keychain as the login store"
		if source == "" {
			why = "this enrollment did not record a login store, so offboard restores to the Keychain item Claude Code reads first"
		}
		blob, err := readClaudeOffboardKeychain()
		if err != nil {
			return offboardStoreError(claudeOAuthSourceKeychain, why, err, keychainAdvice)
		}
		if strings.TrimSpace(blob) != "" {
			var document map[string]interface{}
			if json.Unmarshal([]byte(blob), &document) != nil || document == nil {
				return offboardStoreError(claudeOAuthSourceKeychain, why,
					errors.New("the item does not hold a JSON credential document"),
					"Sign in to Claude Code again (`claude auth login`), then retry offboard.")
			}
			// A write probe could overwrite a native rotation between read and write.
			// The sealed delivery remains recoverable if installation is denied.
			return nil
		}
		if source == claudeOAuthSourceKeychain {
			return offboardStoreError(source, why, errors.New("there is no such Keychain item on this Mac"),
				"Sign in to Claude Code on this Mac so it recreates the item, then retry offboard.")
		}
		// No Keychain entry; the existing writer uses the file.
		if err := preflightClaudeCredentialFile(); err != nil {
			return offboardStoreError(claudeOAuthSourceFile,
				"no store was recorded and there is no Keychain item, so offboard restores to the credentials file",
				err, fileAdvice)
		}
		return nil
	}
	return fmt.Errorf(
		"offboard stopped before export: this enrollment recorded the Claude login store %q, which this CLI does not recognize. %s Run `preloop update`, then retry offboard",
		source, offboardStoreRetained,
	)
}

// preflightClaudeCredentialFile checks the destination without touching a login.
// A recorded file store may need to be recreated from the server's live grant.
func preflightClaudeCredentialFile() error {
	path := claudeCredentialFilePath()
	data, err := readOffboardCredentialFile(path)
	if err != nil {
		return err
	}
	if len(data) > 0 {
		var document map[string]interface{}
		if err := json.Unmarshal(data, &document); err != nil || document == nil {
			return errors.New("invalid existing Claude credential document")
		}
	}
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		return err
	}
	probe, err := os.CreateTemp(filepath.Dir(path), ".preloop-write-check-*")
	if err != nil {
		return err
	}
	defer os.Remove(probe.Name()) //nolint:errcheck
	return probe.Close()
}
