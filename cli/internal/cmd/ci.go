package cmd

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/spf13/cobra"
)

var ciIDPattern = regexp.MustCompile(`^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$`)

// CI responses are projected through an explicit metadata vocabulary. New
// server fields never implicitly reach stdout, including on issuance.
var ciSafeFields = map[string]bool{
	"id": true, "principal_id": true, "key_id": true, "name": true,
	"is_active": true, "retired": true, "credential_version": true, "grant": true,
	"version": true, "project_id": true, "flow_id": true, "actions": true,
	"repository_identifier": true, "repository_slug": true, "tracker_type": true,
	"keys": true, "expires_at": true, "created_at": true, "last_used_at": true,
	"identity": true, "available": true, "can_view": true, "can_manage": true,
	"supported_actions": true, "binding": true, "tracker_id": true,
	"runner_pool": true, "url": true, "enabled": true, "event_types": true,
	"max_retries": true, "retry_backoff_seconds": true, "timeout_seconds": true,
	"binding_mode": true, "flow_name": true, "binding_modes": true, "read_only": true,
	"projects": true, "identities": true, "trigger_selected": true,
}

func ciSafeMetadata(value interface{}) interface{} {
	switch typed := value.(type) {
	case map[string]interface{}:
		out := map[string]interface{}{}
		for name, item := range typed {
			if ciSafeFields[name] {
				out[name] = ciSafeMetadata(item)
			}
		}
		return out
	case []interface{}:
		out := make([]interface{}, len(typed))
		for i, item := range typed {
			out[i] = ciSafeMetadata(item)
		}
		return out
	default:
		return value
	}
}

func newCICmd() *cobra.Command {
	group := &cobra.Command{
		Use: "ci", Short: "Human setup for restricted CI identities",
		Long: "Use your saved human login or PRELOOP_TOKEN. Issued secrets go only to a new 0600 file; safe metadata goes to stdout. CI credentials cannot administer themselves.",
		// Without a RunE, cobra prints this help and exits 0 for an unknown
		// subcommand, so a command missing from an older CLI (for example
		// `ci retire`) looked like it had succeeded.
		Args: cobra.ArbitraryArgs,
		RunE: func(cmd *cobra.Command, args []string) error {
			if len(args) > 0 {
				return fmt.Errorf("unknown ci command %q; run \"preloop ci --help\" for the commands this CLI has, or upgrade the CLI", args[0])
			}
			return cmd.Help()
		},
	}
	for _, operation := range []string{"capabilities", "list", "show", "preview", "create", "update", "issue", "rotate", "revoke", "retire", "subscribe", "shared-flow", "share-flow"} {
		group.AddCommand(newCICommand(operation))
	}
	return group
}

func newCICommand(operation string) *cobra.Command {
	var inputPath, secretPath string
	argCount := 0
	if operation == "show" || operation == "update" || operation == "issue" || operation == "retire" || operation == "subscribe" {
		argCount = 1
	} else if operation == "rotate" || operation == "revoke" {
		argCount = 2
	}
	flowOperation := operation == "shared-flow" || operation == "share-flow"
	if flowOperation {
		argCount = 1
	}
	use := operation
	if flowOperation {
		use += " FLOW_ID"
	} else if argCount > 0 {
		use += " PRINCIPAL_ID"
	}
	if argCount == 2 {
		use += " KEY_ID"
	}
	secretName := ""
	if operation == "create" || operation == "issue" || operation == "rotate" {
		secretName = "token"
	} else if operation == "subscribe" {
		secretName = "secret"
	}
	needsBody := operation == "preview" || operation == "create" || operation == "update" || operation == "subscribe" || operation == "share-flow"
	short := "Restricted CI " + operation
	if operation == "shared-flow" {
		short = "Show which projects a flow admits for restricted CI"
	} else if operation == "share-flow" {
		short = "Replace the project allowlist of a shared read-only review flow"
	}
	long := ""
	if operation == "revoke" || operation == "rotate" {
		long = "Needs both the identity id (PRINCIPAL_ID) and the id of the key to " + operation +
			" (KEY_ID). `preloop ci create` and `preloop ci issue` print both; " +
			"`preloop ci show PRINCIPAL_ID` lists the identity's keys with their ids."
	} else if operation == "subscribe" {
		long = "The identity's grant must include subscription:create. The --input file is " +
			`{"key_id": "<a key id of this identity>", "url": "https://<receiver>/path"}; ` +
			"the signing secret is written to --secret-file once."
	}
	cmd := &cobra.Command{
		Use: use, Short: short, Long: long, Args: ciArgs(operation, argCount),
		RunE: func(cmd *cobra.Command, args []string) error {
			// The global plaintext-token flag must not leak credentials into
			// process lists or shell history for these setup operations.
			if FlagToken != "" || cmd.Flags().Changed("token") {
				return fmt.Errorf("use your saved login or PRELOOP_TOKEN, not --token")
			}
			for _, id := range args {
				if !ciIDPattern.MatchString(id) {
					return fmt.Errorf("principal, key and flow identifiers must be UUIDs")
				}
			}
			var payload map[string]interface{}
			if inputPath != "" {
				data, err := os.ReadFile(inputPath)
				if err != nil {
					return fmt.Errorf("cannot read CI request file")
				}
				if json.Unmarshal(data, &payload) != nil || payload == nil {
					return fmt.Errorf("CI request file must contain one JSON object")
				}
			} else if needsBody {
				return fmt.Errorf("--input is required (JSON request file; never a token)")
			} else if operation == "issue" || operation == "rotate" {
				payload = map[string]interface{}{}
			}
			var destination *os.File
			if secretName != "" {
				if secretPath == "" || secretPath == "-" {
					return fmt.Errorf("--secret-file must name a new private file")
				}
				var err error
				destination, err = os.OpenFile(secretPath, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
				if err != nil {
					return ciSecretFileError(secretPath, err)
				}
				defer destination.Close()
			}
			client, err := api.NewClient("", FlagURL)
			if err != nil {
				if destination != nil {
					_ = destination.Close()
					_ = os.Remove(secretPath)
				}
				return fmt.Errorf("cannot load human authentication")
			}
			if operation == "subscribe" {
				if err = ciRequireGrantAction(client, args[0], "subscription:create"); err != nil {
					_ = destination.Close()
					_ = os.Remove(secretPath)
					return err
				}
			}
			method, suffix := ciRequestPath(operation, args)
			// A typed nil map is a non-nil interface and marshals as JSON null.
			// GET and DELETE have no payload; issue and rotate keep {}.
			var body interface{}
			if payload != nil {
				body = payload
			}
			var result interface{}
			if err = client.CIAdminRequest(method, suffix, body, &result); err != nil {
				if destination != nil {
					_ = destination.Close()
					_ = os.Remove(secretPath)
				}
				return err
			}
			if destination != nil {
				body, ok := result.(map[string]interface{})
				secret, valid := body[secretName].(string)
				if !ok || !valid || strings.TrimSpace(secret) == "" {
					return fmt.Errorf("secret response missing; inspect identity metadata and revoke or replace the new credential")
				}
				if _, err = io.WriteString(destination, secret+"\n"); err != nil {
					return fmt.Errorf("secret file write failed after issuance; inspect metadata and revoke or replace the new credential")
				}
				if err = destination.Sync(); err != nil {
					return fmt.Errorf("secret file sync failed after issuance; inspect metadata and revoke or replace the new credential")
				}
				if err = destination.Close(); err != nil {
					return fmt.Errorf("secret file close failed after issuance; inspect metadata and revoke or replace the new credential")
				}
			}
			if operation == "revoke" {
				asJSON, _ := cmd.Flags().GetBool("json")
				if asJSON {
					return json.NewEncoder(cmd.OutOrStdout()).Encode(map[string]string{
						"status": "revoked", "principal_id": args[0], "key_id": args[1],
					})
				}
				_, err = fmt.Fprintf(cmd.OutOrStdout(), "Revoked CI key %s for identity %s.\n", args[1], args[0])
				return err
			}
			return json.NewEncoder(cmd.OutOrStdout()).Encode(ciSafeMetadata(result))
		},
	}
	if operation == "revoke" {
		cmd.Flags().Bool("json", false, "print the revocation confirmation as JSON")
	}
	if needsBody || operation == "issue" || operation == "rotate" {
		cmd.Flags().StringVar(&inputPath, "input", "", "JSON request file matching the human API schema")
	}
	if secretName != "" {
		cmd.Flags().StringVar(&secretPath, "secret-file", "", "new exclusive 0600 file for the issued token or signing secret")
	}
	return cmd
}

// ciArgs keeps the exact argument count and names a missing KEY_ID instead
// of cobra's generic "accepts 2 arg(s)".
func ciArgs(operation string, argCount int) cobra.PositionalArgs {
	return func(cmd *cobra.Command, args []string) error {
		if argCount == 2 && len(args) == 1 {
			return fmt.Errorf("missing KEY_ID: %s needs PRINCIPAL_ID and KEY_ID; `preloop ci show PRINCIPAL_ID` lists the identity's key ids", operation)
		}
		return cobra.ExactArgs(argCount)(cmd, args)
	}
}

// ciSecretFileError says why the secret file could not be reserved. It names
// only the path the user typed, never file contents.
func ciSecretFileError(path string, err error) error {
	dir := filepath.Dir(path)
	switch {
	case errors.Is(err, fs.ErrExist):
		return fmt.Errorf("cannot reserve secret file: %s already exists (or is a symlink); choose a new file name", path)
	case errors.Is(err, fs.ErrNotExist):
		return fmt.Errorf("cannot reserve secret file: directory does not exist: %s; create it first, for example `mkdir -m 700 %s`", dir, dir)
	case errors.Is(err, fs.ErrPermission):
		return fmt.Errorf("cannot reserve secret file: you cannot create files in %s; use a private directory you own, for example ~/ci-secrets", dir)
	default:
		return fmt.Errorf("cannot reserve secret file; use a new path in a private directory you own")
	}
}

// ciRequireGrantAction reads the identity's safe metadata and refuses early,
// naming the action, when the grant lacks it. The server error body is never
// shown, so without this the user saw only "HTTP 403".
func ciRequireGrantAction(client *api.Client, principalID, action string) error {
	var identity map[string]interface{}
	if err := client.CIAdminRequest(http.MethodGet, "/"+principalID, nil, &identity); err != nil {
		return err
	}
	grant, ok := identity["grant"].(map[string]interface{})
	if !ok {
		return nil
	}
	actions, ok := grant["actions"].([]interface{})
	if !ok {
		return nil
	}
	for _, item := range actions {
		if item == action {
			return nil
		}
	}
	return fmt.Errorf("the identity's grant does not include %s; add it with `preloop ci update %s --input change.json` (a grant whose actions include %q), then subscribe again", action, principalID, action)
}

func ciRequestPath(operation string, args []string) (string, string) {
	suffix := ""
	if len(args) > 0 {
		suffix = "/" + args[0]
	}
	switch operation {
	case "capabilities":
		return http.MethodGet, "/capabilities"
	case "list", "show":
		return http.MethodGet, suffix
	case "preview":
		return http.MethodPost, "/preview"
	case "create":
		return http.MethodPost, ""
	case "update":
		return http.MethodPatch, suffix
	case "issue":
		return http.MethodPost, suffix + "/keys"
	case "rotate":
		return http.MethodPost, suffix + "/keys/" + args[1] + "/rotate"
	case "revoke":
		return http.MethodDelete, suffix + "/keys/" + args[1]
	case "retire":
		return http.MethodPost, suffix + "/retire"
	case "subscribe":
		return http.MethodPost, suffix + "/subscriptions"
	case "shared-flow":
		return http.MethodGet, "/shared-flows" + suffix
	case "share-flow":
		return http.MethodPut, "/shared-flows" + suffix
	default:
		panic("unknown CI administration operation")
	}
}
