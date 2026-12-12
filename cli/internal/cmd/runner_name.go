package cmd

import (
	"fmt"
	"io"
	"strings"
	"unicode"

	"github.com/spf13/cobra"
)

// The server stores at most 200 characters of a runner name.
const runnerNameLimit = 200

func validateRunnerName(name string) (string, error) {
	name = strings.TrimSpace(name)
	if name == "" {
		return "", fmt.Errorf("runner name must not be empty")
	}
	if len([]rune(name)) > runnerNameLimit {
		return "", fmt.Errorf("runner name must be at most %d characters", runnerNameLimit)
	}
	if strings.IndexFunc(name, unicode.IsControl) >= 0 {
		return "", fmt.Errorf("runner name must not contain control characters")
	}
	return name, nil
}

// saveRunnerName records the display name `runner fg` sends when it
// registers without --name, so the service keeps it across restarts.
func saveRunnerName(name string) error {
	return updateRunnerState(func(state *runnerState) error {
		state.Name = name
		return nil
	})
}

// renameRunner saves the name and reconnects an installed service so the
// server shows it now. A runner in the foreground picks it up when it next
// connects.
func renameRunner(out io.Writer, name string, installed func() bool, restart func() error) error {
	name, err := validateRunnerName(name)
	if err != nil {
		return err
	}
	if err := saveRunnerName(name); err != nil {
		return err
	}
	if installed() {
		if err := restart(); err != nil {
			return fmt.Errorf("saved name %q; restart the runner to apply it: %w", name, err)
		}
		fmt.Fprintf(out, "Runner renamed to %q.\n", name)
		return nil
	}
	fmt.Fprintf(out, "Saved runner name %q; it applies the next time the runner connects.\n", name)
	return nil
}

var runnerRenameCmd = &cobra.Command{
	Use:   "rename NAME",
	Short: "Change this runner's display name",
	Args:  cobra.ExactArgs(1),
	RunE: func(cmd *cobra.Command, args []string) error {
		return renameRunner(cmd.OutOrStdout(), args[0], runnerServiceInstalled,
			func() error { return runnerServiceControl("restart") })
	},
}

func init() {
	runnerCmd.AddCommand(runnerRenameCmd)
	runnerSetupCmd.Flags().String("name", "", "runner display name (default: hostname)")
}
