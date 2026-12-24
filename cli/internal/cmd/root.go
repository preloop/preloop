// Package cmd contains all CLI commands for the preloop CLI.
package cmd

import (
	"fmt"
	"os"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/config"
	"github.com/preloop/preloop/cli/internal/telemetry"
	"github.com/preloop/preloop/cli/internal/version"
)

var (
	// cfgFile is the path to the config file (set via flag).
	cfgFile string

	// verbose enables verbose output.
	verbose bool

	// FlagToken is the access token passed via --token flag.
	FlagToken string

	// FlagURL is the API URL passed via --url flag.
	FlagURL string
)

// rootCmd represents the base command when called without any subcommands.
var rootCmd = &cobra.Command{
	Use:   "preloop",
	Short: "Preloop CLI - Manage AI agent policies and approvals",
	Long: `Preloop CLI is a command-line interface for managing AI agent policies,
approvals, and tool configurations.

Use this CLI to:
  - Authenticate with your Preloop account
  - Manage and validate policies
  - Configure available tools
  - Review and respond to approval requests

Get started by running 'preloop login --token <your-token>' to authenticate.

Authentication priority: --token flag > PRELOOP_TOKEN env var > ~/.preloop/config.yaml
API URL priority:        --url flag   > PRELOOP_URL env var   > ~/.preloop/config.yaml

Set PRELOOP_DISABLE_TELEMETRY=true to disable all adoption telemetry (the
daily version check-in and conversion events). Update notifications are
suppressed too, as they depend on the check-in response.`,

	PersistentPreRunE: func(cmd *cobra.Command, args []string) error {
		// Inventory and managed exports skip telemetry and version/cache work,
		// even when validation rejects conflicting flags. Managed export handles
		// explicit --register authentication inside its command handler.
		if isQuietStdioCommand(cmd) || isPluginHookCommand(cmd) || isUnattendedEnrollmentCommand(cmd) || isOrgBootstrapCommand(cmd) || isOrgBootstrapRunnerCommand(cmd) || isOfflineInventoryCommand(cmd) || isManagedConfigCommand(cmd) || isAllUsersInventoryCommand(cmd) || isOfflineExtensionsCommand(cmd) || isExtensionsAllUsersCommand(cmd) {
			silenceUsageForRuntimeErrors(cmd)
			return nil
		}

		initializeCommandSelection(cmd)
		if local, _ := cmd.Flags().GetBool("local-only"); cmd == agentsDoctorCmd || cmd == agentsOffboardCmd && local {
			silenceUsageForRuntimeErrors(cmd)
			return nil
		}
		silenceUsageForRuntimeErrors(cmd)
		switch cmd {
		case loginCmd, authLoginCmd, signupCmd, authSignupCmd, agentsDiscoverCmd, agentsEnrollCmd:
			// Unauthenticated JSON discovery is a local inventory.
			if isSafeDiscoveryJSONCommand(cmd) && authenticatedDiscoveryClient() == nil {
				break
			}
			origin, err := resolveConfiguredAPIURL()
			if err != nil {
				return err
			}
			if err := checkInstanceCompatibility(origin); err != nil {
				return err
			}
		}

		// Scripted discovery must not write telemetry, update caches or settings.
		if cmd == agentsDiscoverCmd && !stdinIsTerminal() {
			return nil
		}

		// Count top-level command-category usage locally (names only, never
		// arguments); merged into the daily check-in and reset on success.
		telemetry.Increment(topLevelCommandName(cmd))

		// Check for updates on each invocation (cached daily). Skip the
		// daily prompt on `preloop update` itself so the command owns the
		// confirmation and we do not ask twice. Agent JSON commands
		// (`discover`, `status`, `list`) must also stay prompt-free: the
		// update box writes to stdout and can block on stdin.
		if cmd.Name() != "update" && !isPromptFreeJSONCommand(cmd) {
			if err := version.CheckForUpdate(FlagURL); err != nil {
				// Silently ignore update check errors
				if verbose {
					fmt.Fprintf(os.Stderr, "Warning: failed to check for updates: %v\n", err)
				}
			}
		}
		return nil
	},
}

// isOrgBootstrapRunnerCommand is `runner fg --org-bootstrap`, the service an
// organization bootstrap installed. It runs unattended, so it never offers an
// interactive update or calls the public version check; its self-update
// follows the manifest its instance pins.
func isOrgBootstrapRunnerCommand(cmd *cobra.Command) bool {
	if cmd != runnerFgCmd {
		return false
	}
	orgMode, _ := cmd.Flags().GetBool("org-bootstrap")
	return orgMode
}

// topLevelCommandName resolves the first-level subcommand a run belongs to
// (e.g. "agents" for `preloop agents list`), or "" for the bare root.
func topLevelCommandName(cmd *cobra.Command) string {
	if cmd == nil || !cmd.HasParent() {
		return ""
	}
	for cmd.HasParent() && cmd.Parent().HasParent() {
		cmd = cmd.Parent()
	}
	return cmd.Name()
}

// Execute adds all child commands to the root command and sets flags appropriately.
// This is called by main.main(). It only needs to happen once to the rootCmd.
//
// A non-nil error is turned into a process status by ProcessExitCode in
// main: launchers that wrap an external binary return a typed exit-code
// error so the child's status (not 1) reaches the caller.
func Execute() error {
	// Git runs this binary as its askpass helper during a session checkout
	// with the prompt as the only argument, which is not a command.
	if code, ok := maybeRunGitAskpass(); ok {
		os.Exit(code)
	}
	return rootCmd.Execute()
}

// silenceUsageForRuntimeErrors marks the executing command so that errors
// returned from its Run function print only the error, not the usage/flags
// dump. It must be called from a hook that runs after flag parsing and
// argument validation (e.g. PersistentPreRun) so genuine flag/argument
// errors keep printing usage.
func silenceUsageForRuntimeErrors(cmd *cobra.Command) {
	cmd.SilenceUsage = true
}

func init() {
	// Global flags
	rootCmd.PersistentFlags().StringVar(&cfgFile, "config", "", "config file (default is $HOME/.preloop/config.yaml)")
	rootCmd.PersistentFlags().BoolVarP(&verbose, "verbose", "v", false, "enable verbose output")
	rootCmd.PersistentFlags().StringVar(&FlagToken, "token", "", "access token (overrides PRELOOP_TOKEN env var and config file)")
	rootCmd.PersistentFlags().StringVar(&FlagURL, "url", "", "API base URL (overrides PRELOOP_URL env var and config file)")
	rootCmd.PersistentFlags().StringVar(&FlagProfile, "profile", "", "config profile to use (overrides PRELOOP_PROFILE and the file's current profile)")
	rootCmd.PersistentFlags().StringVar(&FlagAccount, "account", "", "account slug to act in for this command (overrides PRELOOP_ACCOUNT and the profile's current account)")

	// Add subcommands
	rootCmd.AddCommand(loginCmd)
	rootCmd.AddCommand(signupCmd)
	rootCmd.AddCommand(authCmd)
	rootCmd.AddCommand(policyCmd)
	rootCmd.AddCommand(toolsCmd)
	rootCmd.AddCommand(mcpServersCmd)
	rootCmd.AddCommand(approvalsCmd, routeCommand(false), routeCommand(true))
	rootCmd.AddCommand(agentsCmd)
	rootCmd.AddCommand(copilotCmd)
	rootCmd.AddCommand(notesCmd)
	rootCmd.AddCommand(modelsCmd)
	rootCmd.AddCommand(usageCmd)
	rootCmd.AddCommand(versionCmd)
	rootCmd.AddCommand(updateCmd)
	rootCmd.AddCommand(flowCmd)
	rootCmd.AddCommand(runnerCmd)
	rootCmd.AddCommand(sessionsCmd)
	rootCmd.AddCommand(exportCmd)
	rootCmd.AddCommand(auditCmd)
	rootCmd.AddCommand(evidenceCmd)
	rootCmd.AddCommand(accountsCmd)
	rootCmd.AddCommand(newCICmd())

	// Groups that need a server capability: hidden from help and refused at
	// run time unless GET /api/v1/features reports it.
	rootCmd.AddCommand(newSubaccountsCmd())
	rootCmd.AddCommand(newShareCmd())
	rootCmd.AddCommand(newTagsCmd())
	rootCmd.AddCommand(newAccessCmd())
	installCapabilityHelp(rootCmd)
}

// initializeCommandSelection runs only after offline commands have been excluded.
func initializeCommandSelection(cmd *cobra.Command) {
	config.SetConfigFile(cfgFile)
	if cmd == agentsDiscoverCmd {
		if asJSON, _ := cmd.Flags().GetBool("json"); asJSON {
			config.Select(FlagProfile, FlagAccount)
			return
		}
	}
	applySelection()
}
