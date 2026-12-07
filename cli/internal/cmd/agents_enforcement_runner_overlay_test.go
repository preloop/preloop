package cmd

import (
	"encoding/json"
	"errors"
	"runtime"
	"strings"
	"testing"
	"time"
)

// fakeRunnerReporter answers the runner-credential overlay route and records
// delivery reports.
type fakeRunnerReporter struct {
	getPaths []string
	overlay  deviceOverlay
	getErr   error
	posted   chan enforcementDelivery
}

func (f *fakeRunnerReporter) Get(path string, result interface{}) error {
	f.getPaths = append(f.getPaths, path)
	if f.getErr != nil {
		return f.getErr
	}
	data, _ := json.Marshal(f.overlay)
	return json.Unmarshal(data, result)
}

func (f *fakeRunnerReporter) Post(path string, body interface{}, _ interface{}) error {
	if path != enforcementDeliveryPath {
		return errors.New("unexpected path " + path)
	}
	f.posted <- body.(enforcementDelivery)
	return nil
}

// An organization-bootstrapped runner has no user credential (client is nil):
// it must still read the overlay with its own runner credential.
func TestRunnerEnforcementUsesTheRunnerCredentialForTheOverlay(t *testing.T) {
	reason := "header-bearing marketplace"
	reporter := &fakeRunnerReporter{
		overlay: deviceOverlay{
			Action:     "keep",
			Platform:   runtime.GOOS,
			TargetPath: extensionOverlayTarget(runtime.GOOS),
			Reason:     &reason,
		},
		posted: make(chan enforcementDelivery, 1),
	}
	var state runnerEnforcement
	state.maybeSync(nil, reporter, strings.Repeat("a", 64), time.Now())
	select {
	case got := <-reporter.posted:
		if got.State != "not_delivered" || got.WorkstationFingerprint != strings.Repeat("a", 64) {
			t.Fatalf("delivery = %+v", got)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("no delivery report: the overlay was not fetched with the runner credential")
	}
	if len(reporter.getPaths) != 1 || reporter.getPaths[0] != runnerOverlayPath+"?platform="+runtime.GOOS {
		t.Fatalf("GET paths = %v", reporter.getPaths)
	}
}

func TestRunnerDiscoveryClientMapsTheOverlayRoute(t *testing.T) {
	if got := runnerRouteSuffix(runnerOverlayPath + "?platform=linux"); got != "extension-enforcement/device-overlay?platform=linux" {
		t.Fatalf("suffix = %q", got)
	}
	if got := runnerRouteSuffix("/elsewhere"); got != "" {
		t.Fatalf("unexpected route mapped: %q", got)
	}
}
