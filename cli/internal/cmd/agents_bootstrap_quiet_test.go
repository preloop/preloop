package cmd

import (
	"encoding/json"
	"errors"
	"io"
	"os"
	"strings"
	"testing"
)

// runBootstrapCLI runs `preloop agents bootstrap` through cobra with the
// fixture's dependencies and returns every byte written to the process
// stdout and stderr and to the command's writers.
func runBootstrapCLI(t *testing.T, f *orgTestFixture, extra ...string) (string, error) {
	t.Helper()
	prior := orgBootstrap
	orgBootstrap = f.deps
	t.Cleanup(func() { orgBootstrap = prior })
	t.Cleanup(func() {
		for _, name := range []string{"quiet", "json", "device-token-file"} {
			if flag := agentsBootstrapCmd.Flags().Lookup(name); flag != nil {
				_ = flag.Value.Set(flag.DefValue)
				flag.Changed = false
			}
		}
		rootCmd.SilenceErrors = false
	})
	stdout, stderr := os.Stdout, os.Stderr
	r, w, _ := os.Pipe()
	os.Stdout, os.Stderr = w, w
	args := append([]string{"agents", "bootstrap", "--url", f.url, "--device-token-file", f.tokenFile}, extra...)
	printed, err := runRoot(t, args...)
	os.Stdout, os.Stderr = stdout, stderr
	_ = w.Close()
	raw, _ := io.ReadAll(r)
	return printed + string(raw), err
}

// protects=`agents bootstrap --quiet` writes zero bytes to stdout and stderr
// on success and when a step fails (#2867 criterion 5); fails_when=any step,
// or cobra's error print, writes a byte; no_claim=the steps fail by injection
// in the fake server and the fake service installer.
func TestOrgBootstrapQuietPrintsNothingAtEachStep(t *testing.T) {
	cases := map[string]func(*orgTestFixture){
		"success":          func(*orgTestFixture) {},
		"exchange failure": func(f *orgTestFixture) { f.server.failExchangeAfterCreate = 1 },
		"service install":  func(f *orgTestFixture) { f.installErr = errors.New("install") },
		"service start":    func(f *orgTestFixture) { f.startErr = errors.New("start") },
		"first report":     func(f *orgTestFixture) { f.server.failReports = 1 },
		"bad url":          func(f *orgTestFixture) { f.url = "ftp://example.com" },
	}
	for name, inject := range cases {
		t.Run(name, func(t *testing.T) {
			f := newOrgTestFixture(t)
			inject(f)
			printed, err := runBootstrapCLI(t, f, "--quiet")
			if printed != "" {
				t.Fatalf("printed %q (err %v)", printed, err)
			}
			if (name == "success") != (err == nil) {
				t.Fatalf("err = %v", err)
			}
		})
	}
}

// protects=`agents bootstrap --json` prints exactly one JSON object with
// state, reason, runner_id and cli_version, and no URL, path or credential,
// on success and on failure; fails_when=step text is mixed in, the shape
// differs, or a secret appears; no_claim=none beyond protects.
func TestOrgBootstrapJSONPrintsOneObject(t *testing.T) {
	for _, fail := range []bool{false, true} {
		f := newOrgTestFixture(t)
		if fail {
			f.installErr = errors.New("install")
		}
		printed, _ := runBootstrapCLI(t, f, "--json")
		lines := strings.Split(strings.TrimSpace(printed), "\n")
		if len(lines) != 1 {
			t.Fatalf("fail=%v: printed %d lines: %q", fail, len(lines), printed)
		}
		var got map[string]any
		if err := json.Unmarshal([]byte(lines[0]), &got); err != nil {
			t.Fatalf("not JSON: %q", lines[0])
		}
		for _, key := range []string{"state", "reason", "runner_id", "cli_version"} {
			if _, ok := got[key]; !ok || len(got) != 4 {
				t.Fatalf("fail=%v: keys %v", fail, got)
			}
		}
		want := map[bool]string{false: orgStateEnrolled, true: orgStateFailed}[fail]
		if got["state"] != want {
			t.Fatalf("fail=%v: state %v", fail, got["state"])
		}
		for _, secret := range []string{orgTestDeviceToken, f.url, f.home, "rnr_synthetic-"} {
			if strings.Contains(printed, secret) {
				t.Fatalf("output carries %q", secret)
			}
		}
	}
}
