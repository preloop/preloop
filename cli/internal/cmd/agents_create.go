package cmd

import (
	"fmt"
	"io"
	"strings"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/api"
)

// agentsCreateRequest is the body of POST /agents.
type agentsCreateRequest struct {
	DisplayName string `json:"display_name"`
	Description string `json:"description,omitempty"`
	AgentKind   string `json:"agent_kind"`
}

// agentsCreateResponse is the subset of the managed-agent summary we print.
type agentsCreateResponse struct {
	ID          string `json:"id"`
	DisplayName string `json:"display_name"`
	AgentKind   string `json:"agent_kind"`
}

// agentsCredentialRequest is the body of POST /agents/{id}/credentials.
type agentsCredentialRequest struct {
	Name          string   `json:"name"`
	ExpiresInDays int      `json:"expires_in_days"`
	Scopes        []string `json:"scopes"`
}

// agentsCredentialResponse is the one-time credential payload.
type agentsCredentialResponse struct {
	Credential struct {
		ID string `json:"id"`
	} `json:"credential"`
	Token string `json:"token"`
}

const (
	// maxKeyLifetimeDays mirrors the credentials endpoint's expires_in_days bound.
	maxKeyLifetimeDays = 3650
	// maxAgentNameForKey keeps "<name> key" within the 100-character
	// credential name limit.
	maxAgentNameForKey = 96
)

var agentsCreateCmd = &cobra.Command{
	Use:   "create",
	Short: "Register an API or custom agent and mint its API key",
	Long: `Register an agent that no local discovery can find (a test harness,
an automation or an SDK-built agent) and mint a scoped API key for it.

The key is printed once and cannot be shown again. The agent appears in
the console under the kind you pass (default "api"), not as a desktop or
CLI coding agent.`,
	Example: `  preloop agents create --name "nightly-eval" --kind api
  preloop agents create --name "support-bot" --kind custom --no-key`,
	Args: cobra.NoArgs,
	RunE: runAgentsCreate,
}

func init() {
	agentsCreateCmd.Flags().String("name", "", "Display name for the agent (required)")
	agentsCreateCmd.Flags().String("kind", "api", "Agent kind, for example api or custom")
	agentsCreateCmd.Flags().String("description", "", "Optional description")
	agentsCreateCmd.Flags().StringSlice(
		"scope", []string{"mcp:read", "mcp:write"}, "API key scope (repeatable)",
	)
	agentsCreateCmd.Flags().Int("expires-in-days", 365, "API key lifetime in days")
	agentsCreateCmd.Flags().Bool("no-key", false, "Register the agent without minting an API key")
	_ = agentsCreateCmd.MarkFlagRequired("name")
	agentsCmd.AddCommand(agentsCreateCmd)
}

func runAgentsCreate(cmd *cobra.Command, _ []string) error {
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to create API client: %w", err)
	}
	if !client.IsAuthenticated() {
		return fmt.Errorf("not authenticated - run 'preloop login' first")
	}
	return createAgentWithKey(cmd, client, cmd.OutOrStdout())
}

func createAgentWithKey(cmd *cobra.Command, client *api.Client, out io.Writer) error {
	name, _ := cmd.Flags().GetString("name")
	kind, _ := cmd.Flags().GetString("kind")
	description, _ := cmd.Flags().GetString("description")
	scopes, _ := cmd.Flags().GetStringSlice("scope")
	expires, _ := cmd.Flags().GetInt("expires-in-days")
	noKey, _ := cmd.Flags().GetBool("no-key")

	name = strings.TrimSpace(name)
	kind = strings.TrimSpace(kind)
	if name == "" {
		return fmt.Errorf("--name must not be blank")
	}
	if kind == "" {
		return fmt.Errorf("--kind must not be blank")
	}
	// Validate the key flags before creating anything, so a bad flag cannot
	// leave a keyless agent behind.
	if !noKey {
		if expires < 1 || expires > maxKeyLifetimeDays {
			return fmt.Errorf("--expires-in-days must be between 1 and %d", maxKeyLifetimeDays)
		}
		if len([]rune(name)) > maxAgentNameForKey {
			return fmt.Errorf(
				"--name must be at most %d characters when minting a key (or pass --no-key)",
				maxAgentNameForKey,
			)
		}
	}

	var agent agentsCreateResponse
	err := client.Post(api.RESTPrefix+"/agents", agentsCreateRequest{
		DisplayName: name, Description: description, AgentKind: kind,
	}, &agent)
	if err != nil {
		return fmt.Errorf("failed to create agent: %w", err)
	}
	fmt.Fprintf(out, "✓ Created agent %q (kind %s)\n", agent.DisplayName, agent.AgentKind)
	fmt.Fprintf(out, "  Agent ID: %s\n", agent.ID)
	if noKey {
		return nil
	}

	var credential agentsCredentialResponse
	err = client.Post(api.RESTPrefix+"/agents/"+agent.ID+"/credentials", agentsCredentialRequest{
		Name: name + " key", ExpiresInDays: expires, Scopes: scopes,
	}, &credential)
	if err != nil {
		return fmt.Errorf(
			"agent %s was created but minting its API key failed: %w", agent.ID, err,
		)
	}
	fmt.Fprintf(out, "  API key:  %s\n", credential.Token)
	fmt.Fprintln(out, "  Store this key now; it is shown only once.")
	return nil
}
