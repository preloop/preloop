package cmd

import (
	"fmt"
	"io"
	"runtime"
	"strings"

	"github.com/preloop/preloop/cli/internal/config"
	"github.com/preloop/preloop/cli/internal/version"
)

func resolveConfiguredAPIURL() (string, error) {
	cfg, err := config.Resolve(FlagToken, FlagURL)
	if err != nil {
		return "", fmt.Errorf("failed to load config: %w", err)
	}
	return strings.TrimRight(cfg.APIURL, "/"), nil
}

// troubleshootingDocsURL is the docs page linked from onboarding/validation
// failure output.
const troubleshootingDocsURL = "https://docs.preloop.ai/troubleshooting/"

// printTroubleshootingFooter prints the single line pointing at the
// troubleshooting docs. It belongs at the end of a command's failure output —
// the onboarding failure summaries and terminal failure paths call it at most
// once per command run; it must not be attached to every individual error.
func printTroubleshootingFooter(w io.Writer) {
	fmt.Fprintf(w, "Troubleshooting guide: %s\n", troubleshootingDocsURL) //nolint:errcheck
}

func checkInstanceCompatibility(origin string) error {
	info, err := version.InstanceInfo(origin)
	if err != nil {
		// Offline discovery and older instances without /version still work.
		return nil
	}
	if info.Accepts(version.Version) {
		return nil
	}
	return fmt.Errorf("CLI %s is outside this instance's supported range (%s to %s), so run %s", version.Version, info.MinClientVersion, info.MaxClientVersion, instanceInstallCommand(origin, runtime.GOOS, info.MaxClientVersion))
}

// cloudOrigin hosts the CLI installer for every instance.
const cloudOrigin = "https://preloop.ai"

// instanceInstallCommand is the recovery install. The script comes from
// preloop.ai and installs the latest release unless pin is set. pin is the
// instance's max_client_version: an older server that still publishes an
// upper bound refuses a newer CLI, and re-running the installer without the
// pin would install that same CLI again.
func instanceInstallCommand(origin, goos, pin string) string {
	origin = strings.TrimRight(origin, "/")
	pin = strings.TrimPrefix(strings.TrimSpace(pin), "v")
	if goos == "windows" {
		command := "irm " + cloudOrigin + "/install/cli.ps1 | iex"
		var sets []string
		if origin != cloudOrigin {
			sets = append(sets, "$env:PRELOOP_URL = '"+strings.ReplaceAll(origin, "'", "''")+"'")
		}
		if pin != "" {
			sets = append(sets, "$env:PRELOOP_VERSION = '"+strings.ReplaceAll(pin, "'", "''")+"'")
		}
		if len(sets) == 0 {
			return command
		}
		return strings.Join(sets, "; ") + "; " + command
	}
	var env []string
	if origin != cloudOrigin {
		env = append(env, "PRELOOP_URL="+shellQuoteArg(origin))
	}
	if pin != "" {
		env = append(env, "PRELOOP_VERSION="+shellQuoteArg(pin))
	}
	if len(env) == 0 {
		return "curl -fsSL " + cloudOrigin + "/install/cli | sh"
	}
	return "curl -fsSL " + cloudOrigin + "/install/cli | " + strings.Join(env, " ") + " sh"
}
