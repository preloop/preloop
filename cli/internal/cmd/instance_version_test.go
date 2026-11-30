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
			command := "curl -fsSL " + server.URL + "/install/cli | sh"
			if runtime.GOOS == "windows" {
				command = "irm '" + server.URL + "/install/cli.ps1' | iex"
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
