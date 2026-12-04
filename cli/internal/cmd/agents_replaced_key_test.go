package cmd

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func refreshTestOptions() managedEnrollmentOptions {
	return managedEnrollmentOptions{
		AgentPrepared: true, AutoApprove: true, SkipConfirmation: true, Reviewed: true,
		SkipLiveValidate: true, NoSidecar: true, NoAgentControl: true,
	}
}

// A refresh issues a new key; the key it replaces must not stay valid.
func TestRefreshRevokesTheKeyItReplaces(t *testing.T) {
	f := newCursorFixture(t)
	f.rig.distinctKeys = true
	if out, err := runManualRigOnboard(t, f.rig, f.home.agent, refreshTestOptions()); err != nil {
		t.Fatalf("first onboarding: %v\n%s", err, out)
	}
	if got := installedPreloopKey(f.home.agent); got != rigKey(1) {
		t.Fatalf("installed key after onboarding = %q", got)
	}
	for run := 2; run <= 3; run++ {
		out, err := runManualRigOnboard(t, f.rig, f.home.agent, refreshTestOptions())
		if err != nil {
			t.Fatalf("refresh %d: %v\n%s", run, err, out)
		}
		if !strings.Contains(out, "Revoked the key this refresh replaced") {
			t.Fatalf("refresh %d did not report the revoked key:\n%s", run, out)
		}
		if got := installedPreloopKey(f.home.agent); got != rigKey(run) {
			t.Fatalf("installed key after refresh %d = %q", run, got)
		}
	}
	active := 0
	for _, id := range f.rig.credentials {
		if !f.rig.revoked[id] {
			active++
		}
	}
	if active != 1 || f.rig.revoked["credential-3"] {
		t.Fatalf("active keys = %d, revoked = %v", active, f.rig.revoked)
	}
}

func TestCredentialHoldingKeyIgnoresAmbiguousAndRevoked(t *testing.T) {
	creds := []managedAgentCredentialSummary{
		{ID: "a", Status: "active", KeyPrefix: "agt_AB"},
		{ID: "b", Status: "revoked", KeyPrefix: "agt_ABC"},
	}
	if c := credentialHoldingKey(creds, "agt_ABCDEF"); c == nil || c.ID != "a" {
		t.Fatalf("match = %+v", c)
	}
	creds[1].Status = "active"
	if c := credentialHoldingKey(creds, "agt_ABCDEF"); c != nil {
		t.Fatalf("ambiguous prefix selected %+v", c)
	}
	if c := credentialHoldingKey(creds, ""); c != nil {
		t.Fatal("empty token matched")
	}
}

// Keys left behind by earlier releases are listed, and revoked only on
// request; the key the config holds is never touched.
func TestPruneKeysListsThenRevokesOnlyUnusedKeys(t *testing.T) {
	f := newCursorFixture(t)
	f.rig.distinctKeys = true
	if out, err := runManualRigOnboard(t, f.rig, f.home.agent, refreshTestOptions()); err != nil {
		t.Fatalf("onboarding: %v\n%s", err, out)
	}
	client := f.rig.client()
	agents, err := listManagedAgents(client)
	if err != nil || len(agents) != 1 {
		t.Fatalf("agents = %v, %v", agents, err)
	}
	// What an earlier release left behind: two more keys nobody holds.
	for i := 0; i < 2; i++ {
		if _, err := createDurableManagedCredential(client, &agents[0]); err != nil {
			t.Fatal(err)
		}
	}
	orphans, checked, err := findOrphanedAgentKeys(client)
	if err != nil || checked != 1 || len(orphans) != 2 {
		t.Fatalf("orphans = %+v, checked = %d, err = %v", orphans, checked, err)
	}
	for _, o := range orphans {
		if o.credential.ID == "credential-1" {
			t.Fatal("the installed key was listed as unused")
		}
	}
	if len(f.rig.revoked) != 0 {
		t.Fatal("listing revoked keys")
	}
	agentsPruneKeysCmd.SetArgs(nil)
	if err := agentsPruneKeysCmd.Flags().Set("apply", "true"); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = agentsPruneKeysCmd.Flags().Set("apply", "false") })
	var out strings.Builder
	agentsPruneKeysCmd.SetOut(&out)
	if err := agentsPruneKeysCmd.RunE(agentsPruneKeysCmd, nil); err != nil {
		t.Fatal(err)
	}
	if !f.rig.revoked["credential-2"] || !f.rig.revoked["credential-3"] || f.rig.revoked["credential-1"] {
		t.Fatalf("revoked = %v\n%s", f.rig.revoked, out.String())
	}
}

func TestInstalledPreloopKeyReadsTheDesktopBridgeHeader(t *testing.T) {
	path := filepath.Join(t.TempDir(), "claude_desktop_config.json")
	body := `{"mcpServers":{"preloop":{"command":"npx","env":{"AUTH_HEADER":"Bearer agt_DESKTOP0001"}}}}`
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := installedPreloopKey(AgentConfig{Name: "Claude Desktop", ConfigPath: path}); got != "agt_DESKTOP0001" {
		t.Fatalf("key = %q", got)
	}
}
