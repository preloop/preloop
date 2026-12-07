package cmd

import (
	"fmt"
	"os"
	"os/exec"

	"github.com/spf13/cobra"
)

var spawnCmd = &cobra.Command{
	Use:              "spawn --alias <name> -- <command> [args...]",
	Short:            "Start a worker with the current session as its parent",
	Args:             validateSpawnArgs,
	RunE:             runSpawn,
	PersistentPreRun: func(cmd *cobra.Command, _ []string) { silenceUsageForRuntimeErrors(cmd) },
}

const spawnTicketEnvVar = "PRELOOP_SPAWN_TICKET"
const supervisorHandoffEnvVar = "PRELOOP_SUPERVISOR_HANDOFF"

func init() {
	rootCmd.AddCommand(spawnCmd)
	spawnCmd.Flags().String("alias", "worker", "Worker session alias")
	spawnCmd.Flags().String("session", "", "Conductor harness session id (defaults to the current harness environment)")
	spawnCmd.Flags().String("task", "", "Task label")
	spawnCmd.Flags().String("harness", "", "Child harness")
	spawnCmd.Flags().String("model", "", "Requested child model")
	spawnCmd.Flags().Bool("no-supervise", false, "Pass lineage without supervising the process")
	spawnCmd.Flags().Bool("prepare-remote", false, "Prepare a one-use supervisor handoff for an enrolled remote host")
}

func validateSpawnArgs(cmd *cobra.Command, args []string) error {
	prepare, _ := cmd.Flags().GetBool("prepare-remote")
	if !prepare {
		return cobra.MinimumNArgs(1)(cmd, args)
	}
	disabled, _ := cmd.Flags().GetBool("no-supervise")
	if disabled || os.Getenv(supervisorHandoffEnvVar) != "" {
		return fmt.Errorf("--prepare-remote requires a new supervised spawn")
	}
	return cobra.NoArgs(cmd, args)
}

func spawnEnvironment(sessionID, alias string, inherited []string) ([]string, error) {
	if sessionID == "" {
		return nil, fmt.Errorf("current harness session is unknown; pass --session with its id from ~/.preloop/sessions")
	}
	handoff, ok := readSessionHandoff(sessionID)
	if !ok || handoff.RuntimeSessionID == "" || handoff.ExternalSessionID != sessionID {
		return nil, fmt.Errorf("no registered session handoff for %q", sessionID)
	}
	return supervisedEnvironment(inherited, handoff.RuntimeSessionID, alias, ""), nil
}

func runUnsupervisedSpawn(cmd *cobra.Command, args []string) error {
	sessionID := firstNonEmptyString(mustFlagString(cmd, "session"), os.Getenv("CODEX_THREAD_ID"), os.Getenv("CURSOR_CONVERSATION_ID"), os.Getenv(currentSessionEnvVar))
	env, err := spawnEnvironment(sessionID, mustFlagString(cmd, "alias"), os.Environ())
	if err != nil {
		return err
	}
	return runSpawnChild(cmd, args, env)
}

// runLineageOnlySpawn starts the worker with a known parent and the alias.
func runLineageOnlySpawn(cmd *cobra.Command, args []string, parent string) error {
	return runSpawnChild(cmd, args, supervisedEnvironment(os.Environ(), parent, mustFlagString(cmd, "alias"), ""))
}

func runSpawnChild(cmd *cobra.Command, args []string, env []string) error {
	child := exec.CommandContext(cmd.Context(), args[0], args[1:]...)
	child.Env = env
	child.Stdin, child.Stdout, child.Stderr = cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr()
	return wrapProcessExit(child.Run())
}

func runSpawn(cmd *cobra.Command, args []string) error {
	disabled, _ := cmd.Flags().GetBool("no-supervise")
	if disabled {
		return runUnsupervisedSpawn(cmd, args)
	}
	return runSupervisedSpawn(cmd, args)
}
