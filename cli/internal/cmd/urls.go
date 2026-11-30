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
	installer := strings.TrimRight(origin, "/") + "/install/cli"
	command := "curl -fsSL " + shellQuoteArg(installer) + " | sh"
	if runtime.GOOS == "windows" {
		command = "irm '" + strings.ReplaceAll(installer+".ps1", "'", "''") + "' | iex"
	}
	return fmt.Errorf("CLI %s is outside this instance's supported range (%s to %s), so run %s", version.Version, info.MinClientVersion, info.MaxClientVersion, command)
}
