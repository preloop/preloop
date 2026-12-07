//go:build !unix

package cmd

import (
	"fmt"

	"github.com/spf13/cobra"
)

func runSupervisedSpawn(_ *cobra.Command, _ []string) error {
	return fmt.Errorf("process-group supervision is available on Unix; use --no-supervise to pass lineage")
}
