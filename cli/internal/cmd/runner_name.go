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

// resolveRunnerName picks the name `runner fg` registers: an explicit flag,
// else the name saved by setup --name or `runner rename` (so a service that
// runs plain `runner fg` keeps it across restarts), else the hostname. An
// ephemeral runner never adopts the persistent runner's name.
func resolveRunnerName(flag string, ephemeral bool, hostname string) string {
	if flag != "" {
		return flag
	}
	if !ephemeral {
		if saved, err := readRunnerState(); err == nil && saved.Name != "" {
			return saved.Name
		}
	}
	return hostname
}

// renameRunner saves the name and reconnects an installed service so the
// server shows it now. A foreground runner sends it when it next starts.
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
	fmt.Fprintf(out, "Saved runner name %q; it applies the next time the runner starts.\n", name)
	return nil
}

// applySetupName handles setup --name. An installed service is renamed and
// restarted like `runner rename`, since setup leaves it running as is.
// Otherwise the name is saved before the install so the service's first
// registration carries it; install reports whether a service now exists.
func applySetupName(out io.Writer, raw string, installed func() bool, restart func() error, install func() error) error {
	name, err := validateRunnerName(raw)
	if err != nil {
		return err
	}
	if installed() {
		return renameRunner(out, name, installed, restart)
	}
	if err := saveRunnerName(name); err != nil {
		return err
	}
	if err := install(); err != nil {
		return err
	}
	if !installed() {
		fmt.Fprintf(out, "Saved runner name %q; it applies the next time the runner starts.\n", name)
	}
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
