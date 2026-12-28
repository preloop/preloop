// REST API services from the terminal.
//
// A REST API is a server entry without an MCP server behind it: Preloop calls
// the API itself, and every selected operation is a tool. These commands show
// the operations before anything is published, and publish only the ones that
// are named or, with --all-reads, the GET and HEAD ones.

package cmd

import (
	"fmt"
	"io"
	"net/url"
	"os"
	"strings"
	"text/tabwriter"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/api"
)

// restOperation is one operation as an administrator reviews it.
type restOperation struct {
	Key         string   `json:"key"`
	Method      string   `json:"method"`
	Path        string   `json:"path"`
	ToolName    string   `json:"tool_name"`
	ReadOnly    bool     `json:"read_only"`
	Selected    bool     `json:"selected"`
	State       string   `json:"state"`
	Changes     []string `json:"changes"`
	Unsupported *string  `json:"unsupported"`
}

// restPreview is what an OpenAPI document offers before anything is saved.
type restPreview struct {
	Title    *string  `json:"title"`
	Digest   string   `json:"digest"`
	BaseURLs []string `json:"base_urls"`
	Auth     struct {
		AuthType string  `json:"auth_type"`
		KeyName  *string `json:"key_name"`
		KeyIn    *string `json:"key_in"`
	} `json:"auth"`
	Operations []restOperation `json:"operations"`
}

// restDetails is a saved REST API with every known operation.
type restDetails struct {
	BaseURL       string          `json:"base_url"`
	ReadOnly      bool            `json:"read_only"`
	Revision      string          `json:"revision"`
	PendingReview int             `json:"pending_review"`
	Operations    []restOperation `json:"operations"`
}

var mcpServersAddRestCmd = &cobra.Command{
	Use:   "add-rest",
	Short: "Add a REST API and publish selected operations as tools",
	Long: `Add a REST API from an OpenAPI 3.x document. Preloop calls the API itself, so
no MCP server is needed.

Without --operation or --all-reads the command prints the operations of the
document and saves nothing. Calls that are not GET or HEAD are refused until
the API is added with --allow-writes.

Examples:
  preloop mcp-servers add-rest --openapi https://api.example.com/openapi.json
  preloop mcp-servers add-rest --name crm --openapi ./openapi.yaml \
    --base-url https://api.example.com --bearer-token "$TOKEN" --all-reads
  preloop mcp-servers add-rest --name crm --openapi ./openapi.yaml \
    --api-key "$KEY" --api-key-name X-API-Key \
    --operation "GET /v1/profiles" --operation "POST /v1/profiles" --allow-writes`,
	Args: cobra.NoArgs,
	RunE: runMCPServersAddRest,
}

var mcpServersOperationsCmd = &cobra.Command{
	Use:   "operations <server-name-or-id>",
	Short: "List the operations of a REST API and what changed in its document",
	Args:  cobra.ExactArgs(1),
	RunE:  runMCPServersOperations,
}

var mcpServersSelectOperationsCmd = &cobra.Command{
	Use:   "select-operations <server-name-or-id>",
	Short: "Publish exactly the named operations of a REST API",
	Long: `Publish exactly the named operations of a REST API, in their current form in
the document. Operations that are not named are withdrawn.

Examples:
  preloop mcp-servers select-operations crm --all-reads
  preloop mcp-servers select-operations crm --operation "GET /v1/profiles"
  preloop mcp-servers select-operations crm --read-only=false`,
	Args: cobra.ExactArgs(1),
	RunE: runMCPServersSelectOperations,
}

func init() {
	mcpServersCmd.AddCommand(mcpServersAddRestCmd)
	mcpServersCmd.AddCommand(mcpServersOperationsCmd)
	mcpServersCmd.AddCommand(mcpServersSelectOperationsCmd)

	add := mcpServersAddRestCmd.Flags()
	add.String("name", "", "name of the entry (default: the title of the document)")
	add.String("openapi", "", "address or file of the OpenAPI 3.x document (required)")
	add.String("base-url", "", "base URL of the API (default: the first one in the document)")
	add.String("tool-prefix", "", "expose the tools as <prefix>_<tool> ([a-z0-9_], at most 32)")
	add.String("bearer-token", "", "bearer token sent to the API")
	add.String("api-key", "", "API key sent to the API")
	add.String("api-key-name", "", "header or query parameter that carries the key")
	add.String("api-key-in", "", "header or query")
	add.String("username", "", "username for basic authentication")
	add.String("password", "", "password for basic authentication")
	add.Bool("per-member", false, "each member uses their own credential instead of a shared one")
	add.StringArray("operation", nil, `operation to publish, as "GET /v1/profiles" (repeatable)`)
	add.Bool("all-reads", false, "publish every GET and HEAD operation")
	add.Bool("allow-writes", false, "let published operations that are not GET or HEAD be called")
	_ = mcpServersAddRestCmd.MarkFlagRequired("openapi")

	selecting := mcpServersSelectOperationsCmd.Flags()
	selecting.StringArray("operation", nil, `operation to publish, as "GET /v1/profiles" (repeatable)`)
	selecting.Bool("all-reads", false, "publish every GET and HEAD operation")
	selecting.Bool("read-only", true, "refuse every method except GET and HEAD at call time")
}

func printRestOperations(out io.Writer, operations []restOperation, saved bool) error {
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	if saved {
		fmt.Fprintln(tw, "PUBLISHED\tOPERATION\tTOOL\tACCESS\tNOTE")
	} else {
		fmt.Fprintln(tw, "OPERATION\tTOOL\tACCESS\tNOTE")
	}
	for _, operation := range operations {
		access := "write"
		if operation.ReadOnly {
			access = "read"
		}
		var notes []string
		if saved && operation.State != "current" {
			notes = append(notes, operation.State)
		}
		notes = append(notes, operation.Changes...)
		if operation.Unsupported != nil && *operation.Unsupported != "" {
			notes = append(notes, "not available: "+*operation.Unsupported)
		}
		note := strings.Join(notes, "; ")
		if saved {
			published := "no"
			if operation.Selected {
				published = "yes"
			}
			fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%s\n", published, operation.Key, operation.ToolName, access, note)
		} else {
			fmt.Fprintf(tw, "%s\t%s\t%s\t%s\n", operation.Key, operation.ToolName, access, note)
		}
	}
	return tw.Flush()
}

// chooseOperations turns the flags into operation keys and rejects names that
// the document does not have, so that a typo never publishes a smaller set.
func chooseOperations(cmd *cobra.Command, operations []restOperation) ([]string, error) {
	named, _ := cmd.Flags().GetStringArray("operation")
	allReads, _ := cmd.Flags().GetBool("all-reads")
	known := map[string]restOperation{}
	for _, operation := range operations {
		known[operation.Key] = operation
	}
	chosen := []string{}
	seen := map[string]bool{}
	add := func(key string) {
		if !seen[key] {
			seen[key] = true
			chosen = append(chosen, key)
		}
	}
	for _, name := range named {
		method, path, _ := strings.Cut(strings.TrimSpace(name), " ")
		key := strings.ToUpper(method) + " " + strings.TrimSpace(path)
		if _, ok := known[key]; !ok {
			return nil, fmt.Errorf("the API has no operation %q", key)
		}
		add(key)
	}
	if allReads {
		for _, operation := range operations {
			usable := operation.Unsupported == nil || *operation.Unsupported == ""
			if operation.ReadOnly && usable && operation.State != "removed" {
				add(operation.Key)
			}
		}
	}
	return chosen, nil
}

func restSource(reference string) (map[string]any, error) {
	lower := strings.ToLower(reference)
	if strings.HasPrefix(lower, "https://") || strings.HasPrefix(lower, "http://") {
		return map[string]any{"spec_url": reference}, nil
	}
	content, err := os.ReadFile(reference)
	if err != nil {
		return nil, fmt.Errorf("failed to read the OpenAPI document: %w", err)
	}
	return map[string]any{"content": string(content)}, nil
}

// restCredential builds the sign-in from the flags. Without any of them it
// returns the kind the document suggests, which needs a credential unless each
// member brings one.
func restCredential(cmd *cobra.Command, preview restPreview, perMember bool) (string, map[string]string, error) {
	flags := cmd.Flags()
	token, _ := flags.GetString("bearer-token")
	key, _ := flags.GetString("api-key")
	keyName, _ := flags.GetString("api-key-name")
	keyIn, _ := flags.GetString("api-key-in")
	username, _ := flags.GetString("username")
	password, _ := flags.GetString("password")

	kinds := []string{}
	if token != "" {
		kinds = append(kinds, "bearer")
	}
	if key != "" {
		kinds = append(kinds, "api_key")
	}
	if username != "" || password != "" {
		kinds = append(kinds, "basic")
	}
	if len(kinds) > 1 {
		return "", nil, fmt.Errorf("pass one kind of credential, not %s", strings.Join(kinds, " and "))
	}
	if perMember && len(kinds) > 0 {
		return "", nil, fmt.Errorf("with --per-member each member enters their own credential; do not pass one here")
	}
	kind := preview.Auth.AuthType
	if len(kinds) == 1 {
		kind = kinds[0]
	} else if !perMember && kind != "" && kind != "none" {
		return "", nil, fmt.Errorf("the document asks for %s authentication: pass --bearer-token, --api-key, or --username and --password", kind)
	}
	switch kind {
	case "bearer":
		if perMember {
			return kind, nil, nil
		}
		return kind, map[string]string{"token": token}, nil
	case "basic":
		if perMember {
			return kind, nil, nil
		}
		return kind, map[string]string{"username": username, "password": password}, nil
	case "api_key":
		if keyName == "" && preview.Auth.KeyName != nil {
			keyName = *preview.Auth.KeyName
		}
		if keyIn == "" && preview.Auth.KeyIn != nil {
			keyIn = *preview.Auth.KeyIn
		}
		if keyName == "" {
			keyName = "X-API-Key"
		}
		if keyIn == "" {
			keyIn = "header"
		}
		config := map[string]string{"key_name": keyName, "key_in": keyIn}
		if !perMember {
			config["api_key"] = key
		}
		return kind, config, nil
	default:
		return "none", nil, nil
	}
}

func runMCPServersAddRest(cmd *cobra.Command, args []string) error {
	flags := cmd.Flags()
	name, _ := flags.GetString("name")
	reference, _ := flags.GetString("openapi")
	baseURL, _ := flags.GetString("base-url")
	prefix, _ := flags.GetString("tool-prefix")
	perMember, _ := flags.GetBool("per-member")
	allowWrites, _ := flags.GetBool("allow-writes")

	body, err := restSource(reference)
	if err != nil {
		return err
	}
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return err
	}
	var preview restPreview
	if err := client.Post(mcpServersPath+"/rest-api/preview", body, &preview); err != nil {
		return fmt.Errorf("failed to read the OpenAPI document: %w", err)
	}
	out := cmd.OutOrStdout()
	chosen, err := chooseOperations(cmd, preview.Operations)
	if err != nil {
		return err
	}
	if len(chosen) == 0 {
		if err := printRestOperations(out, preview.Operations, false); err != nil {
			return err
		}
		fmt.Fprintln(out, "\nNothing was added. Name operations with --operation, or pass --all-reads.")
		return nil
	}
	if name == "" && preview.Title != nil {
		name = *preview.Title
	}
	if name == "" {
		return fmt.Errorf("the document has no title: pass --name")
	}
	if baseURL == "" && len(preview.BaseURLs) > 0 {
		baseURL = preview.BaseURLs[0]
	}
	if baseURL == "" {
		return fmt.Errorf("the document names no server: pass --base-url")
	}
	authType, authConfig, err := restCredential(cmd, preview, perMember)
	if err != nil {
		return err
	}
	body["name"] = name
	body["base_url"] = baseURL
	body["auth_type"] = authType
	body["read_only"] = !allowWrites
	body["operations"] = chosen
	body["spec_digest"] = preview.Digest
	if authConfig != nil {
		body["auth_config"] = authConfig
	}
	if perMember {
		body["connection_mode"] = "per_member"
	}
	if prefix != "" {
		body["tool_prefix"] = prefix
	}
	var created struct {
		Server mcpServer `json:"server"`
	}
	if err := client.Post(mcpServersPath+"/rest-api", body, &created); err != nil {
		return fmt.Errorf("failed to add the REST API: %w", err)
	}
	fmt.Fprintf(out, "Added REST API %s (%s), %d of %d operations published, requests go to %s\n",
		created.Server.Name, created.Server.ID, len(chosen), len(preview.Operations), baseURL)
	printWriteNotice(out, preview.Operations, chosen, !allowWrites)
	printMCPWarnings(out, created.Server.Warnings)
	return nil
}

// printWriteNotice says when published operations will be refused.
func printWriteNotice(out io.Writer, operations []restOperation, chosen []string, readOnly bool) {
	if !readOnly {
		return
	}
	published := map[string]bool{}
	for _, key := range chosen {
		published[key] = true
	}
	writes := 0
	for _, operation := range operations {
		if published[operation.Key] && !operation.ReadOnly {
			writes++
		}
	}
	if writes > 0 {
		fmt.Fprintf(out, "warning: %d of the published operations can change data; calls are refused while the API is read-only\n", writes)
	}
}

func readRestDetails(client *api.Client, ref string) (mcpServer, restDetails, error) {
	server, err := resolveMCPServer(client, ref)
	if err != nil {
		return mcpServer{}, restDetails{}, err
	}
	var details restDetails
	if err := client.Get(mcpServersPath+"/"+url.PathEscape(server.ID)+"/rest-api", &details); err != nil {
		return mcpServer{}, restDetails{}, fmt.Errorf("failed to read the operations of %s: %w", server.Name, err)
	}
	return server, details, nil
}

func printRestSummary(out io.Writer, details restDetails) {
	mode := "writes allowed"
	if details.ReadOnly {
		mode = "read-only"
	}
	fmt.Fprintf(out, "Requests go to %s, %s\n", details.BaseURL, mode)
	if details.PendingReview > 0 {
		fmt.Fprintf(out, "Operations that changed in the document: %d. Agents keep the published ones until you run select-operations.\n", details.PendingReview)
	}
}

func runMCPServersOperations(cmd *cobra.Command, args []string) error {
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return err
	}
	_, details, err := readRestDetails(client, args[0])
	if err != nil {
		return err
	}
	out := cmd.OutOrStdout()
	if err := printRestOperations(out, details.Operations, true); err != nil {
		return err
	}
	fmt.Fprintln(out)
	printRestSummary(out, details)
	return nil
}

func runMCPServersSelectOperations(cmd *cobra.Command, args []string) error {
	flags := cmd.Flags()
	selecting := flags.Changed("operation") || flags.Changed("all-reads")
	if !selecting && !flags.Changed("read-only") {
		return fmt.Errorf("nothing to change: pass --operation, --all-reads or --read-only")
	}
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return err
	}
	server, details, err := readRestDetails(client, args[0])
	if err != nil {
		return err
	}
	chosen, err := chooseOperations(cmd, details.Operations)
	if err != nil {
		return err
	}
	if !selecting {
		if details.PendingReview > 0 {
			// Saving accepts the new definitions, so somebody has to name them.
			return fmt.Errorf("%d operations of %s changed in the document: name the ones to publish with --operation or --all-reads", details.PendingReview, server.Name)
		}
		for _, operation := range details.Operations {
			if operation.Selected {
				chosen = append(chosen, operation.Key)
			}
		}
	}
	body := map[string]any{"revision": details.Revision, "operations": chosen}
	readOnly := details.ReadOnly
	if flags.Changed("read-only") {
		readOnly, _ = flags.GetBool("read-only")
		body["read_only"] = readOnly
	}
	var saved restDetails
	if err := client.Put(mcpServersPath+"/"+url.PathEscape(server.ID)+"/rest-api", body, &saved); err != nil {
		return fmt.Errorf("failed to publish the operations of %s: %w", server.Name, err)
	}
	out := cmd.OutOrStdout()
	fmt.Fprintf(out, "%s: %d of %d operations published\n", server.Name, len(chosen), len(saved.Operations))
	printRestSummary(out, saved)
	printWriteNotice(out, details.Operations, chosen, readOnly)
	return nil
}
