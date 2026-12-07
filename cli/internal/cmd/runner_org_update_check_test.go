package cmd

import "testing"

// The org-bootstrap runner service never runs the interactive update check:
// its own self-update follows the instance manifest.
func TestOrgBootstrapRunnerSkipsTheUpdateCheck(t *testing.T) {
	if err := runnerFgCmd.Flags().Set("org-bootstrap", "true"); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = runnerFgCmd.Flags().Set("org-bootstrap", "false") }()
	if !isOrgBootstrapRunnerCommand(runnerFgCmd) {
		t.Fatal("runner fg --org-bootstrap must skip telemetry and the update check")
	}
	_ = runnerFgCmd.Flags().Set("org-bootstrap", "false")
	if isOrgBootstrapRunnerCommand(runnerFgCmd) {
		t.Fatal("an attended runner fg keeps the update check")
	}
	if isOrgBootstrapRunnerCommand(agentsBootstrapCmd) {
		t.Fatal("only runner fg qualifies")
	}
}
