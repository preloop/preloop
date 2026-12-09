package cmd

import (
	"errors"
	"io"
	"strings"
	"testing"
)

// Without a terminal the offboard confirmation reads end of input. That is
// not a "no": the command fails, says why, and names the flag to use.
func TestOffboardWithoutAnAnswerFailsAndNamesYes(t *testing.T) {
	t.Setenv("PRELOOP_CONFIRM", "")
	f := newOffboardRecoveryFixture(t, "claude")
	original := offboardConfirmInput
	offboardConfirmInput = strings.NewReader("")
	t.Cleanup(func() { offboardConfirmInput = original })

	var operationErr error
	out := captureStdout(t, func() error {
		operationErr = executeOffboard(f.agent, false, offboardCleanupYes, offboardCleanupYes, offboardFlowOptions{})
		return nil
	})
	if operationErr == nil {
		t.Fatalf("expected an error without an answer, got output %q", out)
	}
	if !strings.Contains(operationErr.Error(), "--yes") || !strings.Contains(operationErr.Error(), "no terminal") {
		t.Fatalf("error must give the reason and the flag: %v", operationErr)
	}
	if strings.Contains(out, "Aborted without offboarding") {
		t.Fatalf("must not report a silent abort: %q", out)
	}
	if f.archives != 0 {
		t.Fatal("offboard ran without confirmation")
	}
}

func TestConfirmActionAnsweredTellsNoFromNoAnswer(t *testing.T) {
	t.Setenv("PRELOOP_CONFIRM", "")
	for _, tc := range []struct {
		input   string
		want    bool
		wantErr error
	}{
		{"", false, errNoConfirmationAnswer},
		{"n\n", false, nil},
		{"\n", false, nil},
		{"y\n", true, nil},
		{"yes", true, nil},
	} {
		got, err := confirmActionAnswered(strings.NewReader(tc.input), io.Discard, "? ")
		if got != tc.want || !errors.Is(err, tc.wantErr) {
			t.Errorf("input %q: got (%v, %v), want (%v, %v)", tc.input, got, err, tc.want, tc.wantErr)
		}
	}
}
