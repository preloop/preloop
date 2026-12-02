package cmd

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"time"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/config"
	"github.com/preloop/preloop/cli/internal/telemetry"
	"github.com/preloop/preloop/cli/internal/version"
)

const postUpdateSetupCommand = "post-update-setup"

// updateCmd implements `preloop update`.
var updateCmd = &cobra.Command{
	Use:   "update",
	Short: "Update the preloop CLI to the latest release",
	Long: `Download the matching GitHub release asset for this OS/architecture
and replace the current binary in place.

Updates include published release candidates and other downloadable releases by
default. Use --pre to include alpha and beta releases, or --version to select
an exact published release.
Use --check to print the latest version and exit without installing.
Use --yes to skip confirmation and new setup (required when stdin is not a TTY).
Existing runner services are always refreshed and restarted after an update.
Interactive updates offer to refresh existing agent integrations at their current
setup levels and offer new agents separately. --yes skips the integration refresh.

The connected instance supplies the eligible releases for all selection modes.
PRELOOP_DISABLE_TELEMETRY skips version lookup for all three modes.`,
	RunE: runUpdate,
}

func init() {
	updateCmd.Flags().BoolP("yes", "y", false, "update without prompting or refreshing agent integrations")
	updateCmd.Flags().Bool("check", false, "print the latest version and exit")
	updateCmd.Flags().Bool("pre", false, "include published alpha and beta releases")
	updateCmd.Flags().String("version", "", "install this exact published release")
	updateCmd.MarkFlagsMutuallyExclusive("pre", "version")
	updateCmd.AddCommand(updateSetupCmd, updateRuntimePackageCmd)
	updateSetupCmd.Flags().Bool("yes", false, "skip new setup")
}

func runUpdate(cmd *cobra.Command, args []string) error {
	checkOnly, err := cmd.Flags().GetBool("check")
	if err != nil {
		return err
	}
	autoYes, err := cmd.Flags().GetBool("yes")
	if err != nil {
		return err
	}

	pre, _ := cmd.Flags().GetBool("pre")
	pinned, _ := cmd.Flags().GetString("version")
	if !checkOnly && !pre && pinned == "" && telemetry.Disabled() {
		fmt.Fprintln(cmd.OutOrStdout(), "CLI version lookup disabled. Checking locally required runtime plugins.")
		return repairCurrentCLI(cmd, autoYes || !loginTerminal())
	}
	info, err := version.ForceCheck(pre, pinned, FlagURL)
	if err != nil {
		return err
	}

	latest := version.NormalizeVersion(info.LatestVersion)
	fmt.Printf("preloop %s\n", version.Version)
	if latest == "" {
		return fmt.Errorf("no published CLI release with verified assets is available")
	}
	if pinned == "" {
		fmt.Printf("latest %s\n", info.LatestVersion)
	} else {
		fmt.Printf("selected %s\n", info.LatestVersion)
	}

	changeVersion := version.UpdateAvailable(version.Version, latest)
	if pinned != "" {
		changeVersion = version.NormalizeVersion(version.Version) != latest
	}
	if !changeVersion {
		if cmp, ok := version.CompareVersions(version.Version, info.LatestVersion); ok && cmp > 0 {
			fmt.Println("newer than latest release")
		} else {
			fmt.Println("up to date")
		}
		if !checkOnly && !autoYes && loginTerminal() {
			return runUpdateSetup(cmd, nil)
		}
		if !checkOnly {
			return repairCurrentCLI(cmd, true)
		}
		return nil
	}

	fmt.Println("update available")
	if checkOnly {
		return nil
	}

	dest, err := version.CurrentBinaryPath()
	if err != nil {
		return err
	}
	if !version.CanReplaceBinary(dest) {
		return fmt.Errorf("cannot replace %s: binary or its directory is not writable", dest)
	}

	if !autoYes {
		if !version.StdinIsTerminal() {
			return fmt.Errorf("refusing to update without --yes when stdin is not a TTY")
		}
		if !version.PromptUpdateYes() {
			fmt.Println("Update cancelled")
			return nil
		}
	}

	fmt.Printf("Updating to %s...\n", info.LatestVersion)
	if err := version.ApplyUpdate(context.Background(), info.LatestVersion, dest); err != nil {
		return err
	}
	fmt.Fprintf(os.Stdout, "Updated to %s.\n", info.LatestVersion)
	if err := updateSetupLifecycle(cmd, dest, autoYes); err != nil {
		return fmt.Errorf("CLI updated, but post-update setup failed: %w; retry with preloop update", err)
	}
	return nil
}

const unattendedUpdateIntegrationMessage = "Skipped agent integration refresh in unattended mode. Run preloop update interactively to refresh integrations."

func repairCurrentCLI(cmd *cobra.Command, unattended bool) error {
	err := errors.Join(reconcileRuntimePackages(cmd), repairUpdatedClaudeEnrollment(cmd))
	if unattended {
		fmt.Fprintln(cmd.OutOrStdout(), unattendedUpdateIntegrationMessage)
	}
	return err
}

// Use the installed release's service templates and defaults, rather than
// those compiled into the updater that is still running.
var updateSetupLifecycle = func(cmd *cobra.Command, binary string, yes bool) error {
	args := []string{"update", postUpdateSetupCommand}
	if yes || strings.TrimSpace(FlagToken) != "" {
		args = append(args, "--yes")
	}
	if FlagURL != "" {
		args = append(args, "--url", FlagURL)
	}
	// Preserve the caller's selected config context. The replacement binary is
	// a new process, so the parsed global flags would otherwise be lost and its
	// setup pass could reconcile the default profile/account instead.
	if cfgFile != "" {
		args = append(args, "--config", cfgFile)
	}
	if FlagProfile != "" {
		args = append(args, "--profile", FlagProfile)
	}
	if FlagAccount != "" {
		args = append(args, "--account", FlagAccount)
	}
	child := exec.CommandContext(cmd.Context(), binary, args...)
	child.Stdin, child.Stdout, child.Stderr = cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr()
	return child.Run()
}

var updateSetupCmd = &cobra.Command{
	Use:    postUpdateSetupCommand,
	Hidden: true,
	// Initialize selection without the root update notice: this command is
	// already running as part of an update and must never trigger another one.
	PersistentPreRun: func(cmd *cobra.Command, args []string) {
		initializeCommandSelection(cmd)
		silenceUsageForRuntimeErrors(cmd)
	},
	RunE: runUpdateSetup,
}

func runUpdateRunner(cmd *cobra.Command, args []string) error {
	out := cmd.OutOrStdout()
	if runnerServiceInstalled() {
		if err := setupInstallRunner(out); err != nil {
			return fmt.Errorf("runner service refresh failed: %w", err)
		}
		if err := runnerServiceAction("restart"); err != nil {
			return fmt.Errorf("runner service restart failed: %w", err)
		}
		if cmd.Name() == postUpdateSetupCommand {
			if err := verifyUpdatedRunner(cmd.Context()); err != nil {
				return err
			}
			fmt.Fprintln(out, "Refreshed and verified the runner service")
		} else {
			fmt.Fprintln(out, "Refreshed and restarted the runner service")
		}
		return nil
	}
	yes, _ := cmd.Flags().GetBool("yes")
	tty := loginTerminal()
	if yes || !tty {
		fmt.Fprintln(out, "Runner not installed. Configure it with: preloop runner setup")
		return nil
	}
	cfg, err := config.Resolve(FlagToken, FlagURL)
	if err != nil || strings.TrimSpace(cfg.AccessToken) == "" {
		fmt.Fprintln(out, "Log in first with: preloop login; then run preloop runner setup")
		return nil
	}
	return performRunnerSetup(runnerSetupRequest{
		Out: out, In: cmd.InOrStdin(), Policy: fetchRunnerPolicy(), Instance: cfg.APIURL, TTY: &tty,
		Env: runnerSetupEnv{
			Force:       true,
			TokenAuth:   strings.TrimSpace(FlagToken) != "",
			EnvAuth:     strings.TrimSpace(os.Getenv(config.EnvToken)) != "",
			NoRunnerEnv: os.Getenv("PRELOOP_NO_RUNNER") == "1",
		},
	})
}

// Keep buffered input across phases so prompts cannot consume later answers.
// Attempt agent setup even if runner refresh fails.
func runUpdateSetup(cmd *cobra.Command, args []string) error {
	cmd.SetIn(bufio.NewReader(cmd.InOrStdin()))
	runtimeErr := reconcileRuntimePackages(cmd)
	runnerErr := errors.Join(runtimeErr, runUpdateRunner(cmd, args), repairUpdatedClaudeEnrollment(cmd))
	yes, _ := cmd.Flags().GetBool("yes")
	if yes || !loginTerminal() || strings.TrimSpace(FlagToken) != "" ||
		strings.TrimSpace(os.Getenv(config.EnvToken)) != "" {
		fmt.Fprintln(cmd.OutOrStdout(), unattendedUpdateIntegrationMessage)
		return runnerErr
	}
	return errors.Join(runnerErr, updateAgentIntegrations(cmd))
}

var updateAgentIntegrations = updateAgentIntegrationsFromState

var verifyUpdatedRunner = func(ctx context.Context) error {
	deadline := time.Now().Add(20 * time.Second)
	for time.Now().Before(deadline) {
		state := runnerServiceState()
		running := false
		switch runtime.GOOS {
		case "darwin":
			for _, line := range strings.Split(state, "\n") {
				if strings.HasPrefix(strings.TrimSpace(line), `"PID"`) {
					running = true
					break
				}
			}
		case "linux":
			running = state == "active"
		case "windows":
			running = strings.Contains(state, "(Running)")
		}
		if running {
			return nil
		}
		if err := pauseSidecar(ctx); err != nil {
			return err
		}
	}
	return fmt.Errorf("replacement runner service did not start; run preloop runner status")
}

func repairUpdatedClaudeEnrollment(cmd *cobra.Command) error {
	path, err := approvalHookConfigPath(permissionSourceClaudeCode)
	if err != nil {
		return err
	}
	agent := AgentConfig{Name: claudeCodeSubscriptionAgentName, ConfigPath: path}
	state, err := readLocalEnrollmentState(agent)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if err := repairClaudeSubscriptionHooks(state); err != nil {
		return fmt.Errorf("could not update Claude Code subscription hooks: %w", err)
	}
	agent.RuntimePrincipalID = state.RuntimePrincipalID
	observeClaudeSetupTokenExpiry(agent, state)
	printClaudeSetupTokenExpiry(cmd.ErrOrStderr(), state)
	return nil
}
