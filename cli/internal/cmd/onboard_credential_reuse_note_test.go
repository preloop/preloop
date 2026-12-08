package cmd

import (
	"strings"
	"testing"
)

// protects=the plan never says both that the local Claude login resolved and
// that it could not be resolved; fails_when=the account already holds a live
// subscription credential and the plan keeps it instead of the local login,
// yet reports the local login as unresolved; no_claim=does not cover the apply
// step's notes or other agent kinds.
func TestPlanDoesNotContradictResolvedLocalClaudeLogin(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	const alias = "anthropic/claude-sonnet-4-5"
	f.rig.models = []map[string]interface{}{{
		"id": "example-subscription", "name": "Claude Sonnet", "provider_name": "anthropic",
		"model_identifier": "claude-sonnet-4-5", "has_api_key": true,
		"credential_type":       anthropicClaudeCodeOAuthCredentialType,
		"credentials_secret_id": "example-secret",
		"credentials_status":    "active",
		"meta_data": map[string]interface{}{
			"gateway": map[string]interface{}{"model_alias": alias, "enabled": true},
		},
	}}
	setStdinTerminal(t, true)
	output, err := runOnboardFixture(t, f, managedEnrollmentOptions{Explain: true}, "\n\nn\n")
	if err != nil {
		t.Fatalf("declined onboarding should not fail: %v\n%s", err, output)
	}
	if !strings.Contains(output, "Resolved Claude Code OAuth credentials from") {
		t.Fatalf("fixture no longer resolves the local login:\n%s", output)
	}
	if strings.Contains(output, "could not be resolved") {
		t.Fatalf("plan reports a resolved local login as unresolved:\n%s", output)
	}
	if !strings.Contains(output, "Keeping the credential already stored in your Preloop account for "+alias+" instead of uploading the local Claude Code credentials") {
		t.Fatalf("plan no longer says the account credential is kept:\n%s", output)
	}
}
