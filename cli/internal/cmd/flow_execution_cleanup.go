package cmd

import (
	"fmt"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/spf13/cobra"
)

func newExecutionCleanupCmd() *cobra.Command {
	var confirmation string
	cmd := &cobra.Command{
		Use:   "cleanup <execution-id>",
		Short: "Preview execution data removal or confirm a previous preview as the account owner",
		Long: `Sign in as the account owner. Without --confirm, print a JSON inventory and
a confirmation valid for ten minutes. Passing that confirmation permanently
removes the selected content, including recovery data and the stored result.
External effects, including posted reviews and statuses, remain. Save the returned JSON receipt.`,
		Args: cobra.ExactArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			if !uuidPattern.MatchString(args[0]) {
				return fmt.Errorf("execution id must be a UUID")
			}
			body := map[string]string{}
			if cmd.Flags().Changed("confirm") {
				if confirmation == "" {
					return fmt.Errorf("provide the confirmation from the preview")
				}
				body["confirmation"] = confirmation
			}
			client, err := api.NewClient(FlagToken, FlagURL)
			if err != nil {
				return err
			}
			var result map[string]any
			if err := client.Post(flowsPath+"/executions/"+args[0]+"/cleanup", body, &result); err != nil {
				return err
			}
			return writeJSON(cmd.OutOrStdout(), result)
		},
	}
	cmd.Flags().StringVar(&confirmation, "confirm", "", "Apply the exact preview using its confirmation")
	return cmd
}
