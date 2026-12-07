package cmd

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"reflect"
	"runtime"
	"strings"
	"testing"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/testenv"
	"github.com/preloop/preloop/cli/internal/version"
)

func TestIncompatibleInstanceStopsBeforeCommand(t *testing.T) {
	testenv.SetHome(t, t.TempDir())
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	setFlagURL(t, "")
	old := version.Version
	version.Version = "1.0.2"
	t.Cleanup(func() { version.Version = old })

	for _, args := range [][]string{{"login"}, {"auth", "login"}, {"agents", "discover"}, {"agents", "onboard"}} {
		t.Run(strings.Join(args, "-"), func(t *testing.T) {
			var paths []string
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				paths = append(paths, r.URL.Path)
				_ = json.NewEncoder(w).Encode(map[string]string{
					"server_version": "1.1.0-rc.5", "min_client_version": "1.1.0-rc.5", "max_client_version": "1.1.0-rc.5",
				})
			}))
			defer server.Close()
			t.Setenv("PRELOOP_URL", server.URL)
			cmd, _, err := rootCmd.Find(args)
			if err != nil {
				t.Fatal(err)
			}
			original := cmd.RunE
			defer func() { cmd.RunE = original; rootCmd.SetArgs(nil) }()
			cmd.RunE = func(*cobra.Command, []string) error { t.Error("entered incompatible command"); return nil }
			rootCmd.SetArgs(args)
			err = rootCmd.Execute()
			command := "curl -fsSL https://preloop.ai/install/cli | PRELOOP_URL=" + server.URL + " PRELOOP_VERSION=1.1.0-rc.5 sh"
			if runtime.GOOS == "windows" {
				command = "$env:PRELOOP_URL = '" + server.URL + "'; $env:PRELOOP_VERSION = '1.1.0-rc.5'; irm https://preloop.ai/install/cli.ps1 | iex"
			}
			if err == nil || !strings.Contains(err.Error(), command) || !strings.Contains(err.Error(), "1.0.2") || !strings.Contains(err.Error(), "1.1.0-rc.5") {
				t.Errorf("expected mismatch with instance install command, got %v", err)
			}
			if !reflect.DeepEqual(paths, []string{version.LegacyVersionPath}) {
				t.Errorf("requests = %v", paths)
			}
		})
	}
}

func TestInstanceInstallCommand(t *testing.T) {
	for _, tc := range []struct{ origin, goos, pin, want string }{
		{"https://preloop.example.com/", "linux", "", "curl -fsSL https://preloop.ai/install/cli | PRELOOP_URL=https://preloop.example.com sh"},
		{"https://preloop.example.com/it's", "darwin", "", `curl -fsSL https://preloop.ai/install/cli | PRELOOP_URL='https://preloop.example.com/it'\''s' sh`},
		{"https://preloop.example.com", "windows", "", "$env:PRELOOP_URL = 'https://preloop.example.com'; irm https://preloop.ai/install/cli.ps1 | iex"},
		{"https://preloop.example.com/it's", "windows", "", "$env:PRELOOP_URL = 'https://preloop.example.com/it''s'; irm https://preloop.ai/install/cli.ps1 | iex"},
		{"https://preloop.ai", "linux", "", "curl -fsSL https://preloop.ai/install/cli | sh"},
		{"https://preloop.ai/", "windows", "", "irm https://preloop.ai/install/cli.ps1 | iex"},
		{"https://preloop.example.com", "linux", "1.0.1", "curl -fsSL https://preloop.ai/install/cli | PRELOOP_URL=https://preloop.example.com PRELOOP_VERSION=1.0.1 sh"},
		{"https://preloop.example.com", "windows", "v1.0.1", "$env:PRELOOP_URL = 'https://preloop.example.com'; $env:PRELOOP_VERSION = '1.0.1'; irm https://preloop.ai/install/cli.ps1 | iex"},
		{"https://preloop.ai", "linux", "1.0.1", "curl -fsSL https://preloop.ai/install/cli | PRELOOP_VERSION=1.0.1 sh"},
	} {
		if got := instanceInstallCommand(tc.origin, tc.goos, tc.pin); got != tc.want {
			t.Errorf("instanceInstallCommand(%q, %q, %q) = %q, want %q", tc.origin, tc.goos, tc.pin, got, tc.want)
		}
	}
}
