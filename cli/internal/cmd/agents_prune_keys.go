package cmd

import (
	"fmt"
	"regexp"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/spf13/cobra"
)

// managedMCPKeyName matches the names createDurableManagedCredential gives the
// MCP keys onboarding and refresh issue; other credentials are never pruned.
var managedMCPKeyName = regexp.MustCompile(`-mcp-[A-Za-z0-9]+$`)

type orphanedAgentKey struct {
	agent      managedAgentSummary
	credential managedAgentCredentialSummary
}

// findOrphanedAgentKeys lists active MCP keys of the agents installed on this
// machine that no local agent config holds any more.
func findOrphanedAgentKeys(client *api.Client) ([]orphanedAgentKey, int, error) {
	baseURL, err := resolveConfiguredAPIURL()
	if err != nil {
		return nil, 0, err
	}
	installed, err := installedAgentIntegrations(nil, baseURL)
	if err != nil {
		return nil, 0, err
	}
	managed, err := listManagedAgents(client)
	if err != nil {
		return nil, 0, err
	}
	held := map[string][]string{}
	agents := map[string]managedAgentSummary{}
	for _, entry := range installed {
		remote := findManagedAgentForDiscovered(managed, entry.agent)
		if remote == nil {
			continue
		}
		agents[remote.ID] = *remote
		held[remote.ID] = append(held[remote.ID], installedPreloopKey(entry.agent))
	}
	var orphans []orphanedAgentKey
	for id, agent := range agents {
		detail, err := getManagedAgentDetail(client, id)
		if err != nil {
			return nil, 0, err
		}
		inUse := map[string]bool{}
		for _, token := range held[id] {
			// An unreadable or ambiguous key keeps the agent out of the prune:
			// without it the key in use cannot be told apart from the rest.
			c := credentialHoldingKey(detail.Credentials, token)
			if c == nil {
				inUse = nil
				break
			}
			inUse[c.ID] = true
		}
		if inUse == nil {
			continue
		}
		for _, c := range detail.Credentials {
			if strings.EqualFold(c.Status, "active") && !inUse[c.ID] &&
				managedMCPKeyName.MatchString(c.Name) {
				orphans = append(orphans, orphanedAgentKey{agent, c})
			}
		}
	}
	return orphans, len(agents), nil
}

var agentsPruneKeysCmd = &cobra.Command{
	Use:   "prune-keys",
	Short: "List (or revoke) MCP keys that earlier refreshes replaced",
	Long: "Lists active MCP keys of the agents onboarded on this machine that no " +
		"local agent config uses any more. Earlier releases issued a new key on " +
		"every refresh without revoking the old one. Nothing is revoked unless " +
		"--apply is given. Run it on the machine that holds the agents' configs.",
	Args: cobra.NoArgs,
	RunE: func(cmd *cobra.Command, args []string) error {
		client, err := api.NewClient(FlagToken, FlagURL)
		if err != nil {
			return err
		}
		apply, _ := cmd.Flags().GetBool("apply")
		orphans, checked, err := findOrphanedAgentKeys(client)
		if err != nil {
			return err
		}
		out := cmd.OutOrStdout()
		fmt.Fprintf(out, "Checked %d onboarded agents: %d unused active MCP keys\n", checked, len(orphans))
		var failed int
		for _, o := range orphans {
			status := "unused"
			if apply {
				status = "revoked"
				if err := revokeManagedCredential(client, o.agent.ID, o.credential.ID); err != nil {
					status, failed = "revoke failed: "+firstErrorLine(err), failed+1
				}
			}
			fmt.Fprintf(out, "  %s  %s...  created %s  %s\n",
				o.agent.DisplayName, o.credential.KeyPrefix, o.credential.CreatedAt, status)
		}
		if !apply && len(orphans) > 0 {
			fmt.Fprintln(out, "Run preloop agents prune-keys --apply to revoke them.")
		}
		if failed > 0 {
			return fmt.Errorf("%d keys could not be revoked", failed)
		}
		return nil
	},
}

func init() {
	agentsPruneKeysCmd.Flags().Bool("apply", false, "Revoke the listed keys")
	agentsCmd.AddCommand(agentsPruneKeysCmd)
}
