package cmd

import (
	"bytes"
	"strings"
	"testing"
)

// protects: explicit merge adopts the kept grant even at an older expiry /
// fails_when: the retired copy is pushed back / no_claim: live token renewal.
func TestMergedLoginAdoptsKeptCodexGrant(t *testing.T) {
	f := newCodexPullFixture(t)
	state := f.saveState(codexPullLocalLastRefresh, codexPullServerExpSeconds*1000, "")
	f.marker["merged_login_id"] = "secret-shared"
	f.marker["expires"] = codexPullLocalExpSeconds * 1000
	outcome, err := syncCodexOAuthCredentials(f.agent, state, true)
	if err != nil || outcome.Direction != codexOAuthDirectionPull || len(f.putBodies) != 0 || f.exportsServed != 1 {
		t.Fatal("merged login did not adopt the kept grant")
	}
	if reloaded := f.reload(); reloaded.CodexOAuthMergedLoginID != "secret-shared" {
		t.Fatal("adoption stamp not saved")
	}
}

// protects: a repointed row cannot push a different ChatGPT account /
// fails_when: either login is overwritten / no_claim: provider availability.
func TestMergedLoginRejectsDifferentLocalAccount(t *testing.T) {
	f := newCodexPullFixture(t)
	state := f.saveState(codexPullLocalLastRefresh, codexPullServerExpSeconds*1000, "")
	f.marker["merged_login_id"] = "secret-shared"
	f.marker["account_id"] = "different-account"
	_, err := syncCodexOAuthCredentials(f.agent, state, true)
	if err == nil || !strings.Contains(err.Error(), "different ChatGPT account") || len(f.putBodies) != 0 || f.exportsServed != 0 {
		t.Fatal("wrong-account merge was accepted")
	}
}

// protects: merged Claude models use the survivor's native refresh owner /
// fails_when: a retired machine uploads or overwrites a local login / no_claim: live renewal.
func TestMergedClaudeLoginKeepsNativeGrantLocal(t *testing.T) {
	f := newClaudeSyncFixture(t)
	f.marker["merged_login_id"] = "secret-claude"
	before := mustReadFile(t, f.credPath)
	outcome, err := syncClaudeOAuthCredentials(f.agent, f.state(), true)
	if err != nil || !outcome.Unchanged || len(f.puts) != 0 || f.exportsTaken != 0 || !bytes.Equal(before, mustReadFile(t, f.credPath)) {
		t.Fatal("merged Claude credential changed")
	}
	if after := f.state(); after.ClaudeOAuthMergedLoginID != "secret-claude" || len(after.ClaudeOAuthSyncModelIDs) != 1 {
		t.Fatal("enrollment did not follow the survivor")
	}
}
