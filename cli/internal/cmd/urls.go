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
	return fmt.Errorf("CLI %s is outside this instance's supported range (%s to %s), so run %s", version.Version, info.MinClientVersion, info.MaxClientVersion, instanceInstallCommand(origin, runtime.GOOS))
}

// cloudOrigin hosts the CLI installer for every instance.
const cloudOrigin = "https://preloop.ai"

// instanceInstallCommand is the command that installs the CLI version the
// instance at origin accepts. The installer always comes from preloop.ai;
// PRELOOP_URL makes it ask that instance which version to install.
func instanceInstallCommand(origin, goos string) string {
	origin = strings.TrimRight(origin, "/")
	if goos == "windows" {
		command := "irm " + cloudOrigin + "/install/cli.ps1 | iex"
		if origin == cloudOrigin {
			return command
		}
		return "$env:PRELOOP_URL = '" + strings.ReplaceAll(origin, "'", "''") + "'; " + command
	}
	if origin == cloudOrigin {
		return "curl -fsSL " + cloudOrigin + "/install/cli | sh"
	}
	return "curl -fsSL " + cloudOrigin + "/install/cli | PRELOOP_URL=" + shellQuoteArg(origin) + " sh"
}
