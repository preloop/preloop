package cmd

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// recreatedContainerRig onboards Claude Code with tools and approval hooks
// while settings.json is read-only, applies the owner's step, and then drops
// ~/.claude.json the way recreating a container does when that file is not
// on a volume.
func recreatedContainerRig(t *testing.T) (*manualRigServer, manualRigHome, *manualResumeState) {
	t.Helper()
	rig := newManualRigServer(t)
	home := newManualRigHome(t)
	home.lockSettings(t)
	opts := managedEnrollmentOptions{Level: "native", Approvals: true, NoModelRouting: true, NoAgentControl: true}
	output, err := runManualRigOnboard(t, rig, home.agent, opts)
	var pending *manualApplyPendingError
	if !errors.As(err, &pending) {
		t.Fatalf("want a pending manual setup, got %v\n%s", err, output)
	}
	state, err := loadManualResumeState(home.agent)
	if err != nil {
		t.Fatal(err)
	}
	userConfig := claudeUserConfigPath(home.agent)
	if token := manualMCPBearerFromFile(t, userConfig); sha256Hex(token) != state.TokenSHA256 {
		t.Fatalf("onboarding should have written the writable registration itself")
	}
	applyRigResult(t, home, func(s string) string { return s })
	home.lockSettings(t)
	if err := os.Remove(userConfig); err != nil {
		t.Fatal(err)
	}
	return rig, home, state
}

func manualMCPBearerFromFile(t *testing.T, path string) string {
	t.Helper()
	doc, err := loadJSONDocument(path)
	if err != nil {
		return ""
	}
	return manualMCPBearer(doc)
}

func TestResumeReappliesAWritableRegistrationLostWithTheContainer(t *testing.T) {
	rig, home, state := recreatedContainerRig(t)
	var out bytes.Buffer
	if err := resumeManualEnrollment(rig.client(), state, manualResumeOptions{SkipLiveValidate: true}, &out); err != nil {
		t.Fatalf("resume should repair the writable side file: %v\n%s", err, out.String())
	}
	userConfig := claudeUserConfigPath(home.agent)
	if sha256Hex(manualMCPBearerFromFile(t, userConfig)) != state.TokenSHA256 {
		t.Fatal("the managed MCP registration was not written back with the issued key")
	}
	for _, want := range []string{"Re-applied the managed MCP registration in " + userConfig, "✓ Onboarded Claude Code"} {
		if !strings.Contains(out.String(), want) {
			t.Fatalf("resume output misses %q:\n%s", want, out.String())
		}
	}
	if strings.Contains(out.String(), syntheticAgentKey) {
		t.Fatal("resume must not print the key")
	}
	if updates := rig.sent("POST", "/validate"); len(updates) != 1 || updates[0]["status"] != "applied" {
		t.Fatalf("expected one completed enrollment, got %v", updates)
	}
}

func TestResumePreparesTheRegistrationWhenItsFileIsNotWritable(t *testing.T) {
	rig, home, state := recreatedContainerRig(t)
	userConfig := claudeUserConfigPath(home.agent)
	if err := os.Chmod(home.home, 0o555); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(home.home, 0o755) })
	var out bytes.Buffer
	err := resumeManualEnrollment(rig.client(), state, manualResumeOptions{SkipLiveValidate: true}, &out)
	var notApplied *manualNotAppliedError
	if !errors.As(err, &notApplied) {
		t.Fatalf("want a pending setup, got %v\n%s", err, out.String())
	}
	prepared := filepath.Join(state.BundleDir, "claude.json")
	if !strings.Contains(out.String(), "copy "+prepared+" to "+userConfig) {
		t.Fatalf("resume must point the owner at a prepared file:\n%s", out.String())
	}
	if sha256Hex(manualMCPBearerFromFile(t, prepared)) != state.TokenSHA256 {
		t.Fatal("the prepared file must hold the issued key")
	}
	if info, err := os.Stat(prepared); err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("the prepared file holds a key and must be private: %v", err)
	}
	_ = os.Chmod(home.home, 0o755)
	data, _ := os.ReadFile(prepared)
	if err := os.WriteFile(userConfig, data, 0o600); err != nil {
		t.Fatal(err)
	}
	var again bytes.Buffer
	if err := resumeManualEnrollment(rig.client(), state, manualResumeOptions{SkipLiveValidate: true}, &again); err != nil {
		t.Fatalf("resume after the owner copied the prepared file: %v\n%s", err, again.String())
	}
}

func TestResumeWithoutTheIssuedKeySaysHowToStartOver(t *testing.T) {
	rig, home, state := recreatedContainerRig(t)
	credential, err := permissionHookCredentialPath(home.agent)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(credential); err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	err = resumeManualEnrollment(rig.client(), state, manualResumeOptions{SkipLiveValidate: true}, &out)
	if err == nil {
		t.Fatal("resume cannot finish without the issued key")
	}
	if !strings.Contains(out.String(), `preloop agents onboard --cancel "Claude Code"`) {
		t.Fatalf("resume must say how to start over:\n%s", out.String())
	}
}

func TestCancelDoesNotAskToRemoveHooksThatAreHarmlessWithoutAKey(t *testing.T) {
	rig, home, state := recreatedContainerRig(t)
	var out bytes.Buffer
	if err := cancelManualEnrollment(rig.client(), state, &out); err != nil {
		t.Fatal(err)
	}
	text := out.String()
	if strings.Contains(text, "Remove these keys") || strings.Contains(text, "Manual removal") {
		t.Fatalf("cancel must not ask the owner to remove hooks that do nothing without a key:\n%s", text)
	}
	if !strings.Contains(text, "the Preloop hooks in "+home.settings+" can stay") {
		t.Fatalf("cancel should say the hooks can stay:\n%s", text)
	}
	credential, _ := permissionHookCredentialPath(home.agent)
	if _, err := os.Stat(credential); !os.IsNotExist(err) {
		t.Fatal("the revoked hook credential should be removed")
	}
}
