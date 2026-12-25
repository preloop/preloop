package cmd

import (
	"errors"
	"strings"
	"testing"
)

func TestRunnerStartErrorNamesTheCause(t *testing.T) {
	for _, tt := range []struct {
		name     string
		output   string
		wantHint bool
	}{
		{"no user session", "Failed to connect to bus: No medium found", true},
		{"other failure", "Unit preloop-runner.service is masked.", false},
	} {
		t.Run(tt.name, func(t *testing.T) {
			previous := runSidecarServiceManager
			t.Cleanup(func() { runSidecarServiceManager = previous })
			var call string
			exit := errors.New("exit status 1")
			runSidecarServiceManager = func(name string, args ...string) error {
				call = name + " " + strings.Join(args, " ")
				return errors.Join(exit, errors.New(tt.output))
			}

			err := runnerSystemdControl("start")

			if call != "systemctl --user start preloop-runner.service" {
				t.Fatalf("ran %q", call)
			}
			if !errors.Is(err, exit) || !strings.Contains(err.Error(), tt.output) {
				t.Fatalf("the error must carry what systemctl printed: %v", err)
			}
			hint := strings.Contains(err.Error(), "no systemd user session")
			if hint != tt.wantHint {
				t.Fatalf("hint = %v, want %v: %v", hint, tt.wantHint, err)
			}
		})
	}
}

func TestServiceManagerErrorIncludesItsOutput(t *testing.T) {
	err := runServiceManagerCommand("sh", "-c", "echo 'why it failed' >&2; exit 3")
	if err == nil || !strings.Contains(err.Error(), "why it failed") {
		t.Fatalf("the output is missing: %v", err)
	}
}
