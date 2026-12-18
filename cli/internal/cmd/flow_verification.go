package cmd

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"reflect"
	"regexp"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/spf13/cobra"
)

func init() { flowCmd.AddCommand(newFlowVerificationCmd()) }

// Export only the editable check lists and their identity. A flow can contain
// unrelated repository settings and credentials that do not belong in a file.
type verificationEdit struct {
	FlowID    string              `json:"flow_id"`
	Revision  int64               `json:"revision"`
	ProfileID string              `json:"profile_id"`
	Always    []verificationCheck `json:"always"`
	Rules     []verificationRule  `json:"rules"`
	Fallback  []verificationCheck `json:"unknown_default"`
}

type verificationRule struct {
	ID          string              `json:"id"`
	Description string              `json:"description"`
	Paths       []string            `json:"path_globs"`
	Commands    []verificationCheck `json:"commands"`
}

type verificationCheck struct {
	ID      string `json:"id"`
	Command string `json:"command"`
	Reason  string `json:"reason"`
	Scope   string `json:"scope,omitempty"`
	Timeout *int   `json:"timeout_seconds,omitempty"`
}

func newFlowVerificationCmd() *cobra.Command {
	group := &cobra.Command{Use: "verification", Short: "Inspect or edit the checks required before a flow publishes changes"}
	var asJSON, dryRun bool
	var file string
	show := &cobra.Command{
		Use: "show <flow-id-or-name>", Short: "Show the saved verification commands and path rules", Args: cobra.ExactArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			saved, err := loadVerification(args[0])
			if err != nil {
				return err
			}
			edit, mode := saved.edit, saved.mode
			if asJSON {
				return writeIndentedJSON(cmd.OutOrStdout(), edit)
			}
			out := cmd.OutOrStdout()
			fmt.Fprintf(out, "Profile %s (mode %s, revision %d)\n", edit.ProfileID, mode, edit.Revision)
			printVerificationChecks(out, "Always run", edit.Always)
			for _, rule := range edit.Rules {
				printVerificationChecks(out, fmt.Sprintf("%s (%s) %s", rule.ID, strings.Join(rule.Paths, ", "), rule.Description), rule.Commands)
			}
			printVerificationChecks(out, "Unmatched paths", edit.Fallback)
			return nil
		},
	}
	show.Flags().BoolVar(&asJSON, "json", false, "export the editable check lists with the flow ID and revision")
	apply := &cobra.Command{
		Use: "apply <flow-id-or-name> --file <file|->", Short: "Save checks edited from verification show --json", Args: cobra.ExactArgs(1),
		Long: `Save the complete set of verification commands and path rules on an existing
profile. Only use trusted files. Commands run in the verification environment
on future publications. This does not start a run or change the gate mode.`,
		RunE: func(cmd *cobra.Command, args []string) error {
			in := cmd.InOrStdin()
			if file != "-" {
				f, err := os.Open(file)
				if err != nil {
					return err
				}
				defer f.Close()
				in = f
			}
			var edit verificationEdit
			dec := json.NewDecoder(in)
			dec.DisallowUnknownFields()
			if err := dec.Decode(&edit); err != nil {
				return fmt.Errorf("invalid verification file: %w", err)
			}
			if err := dec.Decode(new(any)); err != io.EOF {
				return errors.New("expected a single JSON document")
			}
			if err := edit.validate(); err != nil {
				return err
			}
			saved, err := loadVerification(args[0])
			if err != nil {
				return err
			}
			current, mode := saved.edit, saved.mode
			if current.FlowID != edit.FlowID || edit.ProfileID != current.ProfileID {
				return errors.New("file belongs to a different flow or profile")
			}
			if current.Revision != edit.Revision {
				return errors.New("flow changed since export. Export again and reapply your edits")
			}
			if dryRun {
				fmt.Fprintf(cmd.OutOrStdout(), "Valid local checks for %s (mode %s, revision %d). Nothing saved.\n", edit.ProfileID, mode, edit.Revision)
				return nil
			}
			if reflect.DeepEqual(current, edit) {
				fmt.Fprintln(cmd.OutOrStdout(), "Verification checks unchanged.")
				return nil
			}
			p := saved.profile
			p["always"], p["rules"], p["unknown_default"] = edit.Always, edit.Rules, edit.Fallback
			headers := map[string]string{"If-Match": fmt.Sprintf(`"%d"`, current.Revision)}
			if err := saved.client.PutWithHeaders(flowsPath+"/"+current.FlowID, map[string]any{"git_clone_config": saved.config}, headers, nil); err != nil {
				var apiErr *api.APIError
				if errors.As(err, &apiErr) {
					switch apiErr.StatusCode {
					case http.StatusPreconditionFailed:
						return errors.New("flow changed during save. Export again and reapply your edits")
					case http.StatusUnprocessableEntity:
						return fmt.Errorf("invalid verification settings: %s", apiDetail(apiErr.Body))
					}
				}
				return err
			}
			fmt.Fprintf(cmd.OutOrStdout(), "Saved verification commands for %s (mode %s).\n", edit.ProfileID, mode)
			return nil
		},
	}
	apply.Flags().StringVarP(&file, "file", "f", "", "JSON from verification show --json, or - for stdin")
	_ = apply.MarkFlagRequired("file")
	apply.Flags().BoolVar(&dryRun, "dry-run", false, "check the file and current revision without saving or executing commands")
	group.AddCommand(show, apply)
	return group
}

type savedVerification struct {
	client          *api.Client
	config, profile map[string]any
	mode            string
	edit            verificationEdit
}

func loadVerification(name string) (*savedVerification, error) {
	var edit verificationEdit
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return nil, err
	}
	id, flow, err := loadFlowDocument(client, name)
	if err != nil {
		return nil, err
	}
	cfg, _ := flow["git_clone_config"].(map[string]any)
	v, _ := cfg["verification"].(map[string]any)
	p, _ := v["profile"].(map[string]any)
	mode, _ := v["mode"].(string)
	if p == nil {
		return nil, errors.New("flow has no saved verification profile")
	}
	if p["version"] != "v1" {
		return nil, errors.New("unsupported verification profile version")
	}
	rev, ok := flowRevision(flow)
	if !ok {
		return nil, errors.New("server did not return a flow revision")
	}
	// Decode the editable subset strictly. A newer server may have extended the
	// command schema, in which case saving this older shape could lose settings.
	raw, err := json.Marshal(map[string]any{"profile_id": p["profile_id"], "always": p["always"], "rules": p["rules"], "unknown_default": p["unknown_default"]})
	if err != nil {
		return nil, err
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&edit); err != nil {
		return nil, fmt.Errorf("cannot read verification profile: %w", err)
	}
	edit.FlowID, edit.Revision = id, rev
	return &savedVerification{client: client, config: cfg, profile: p, mode: mode, edit: edit}, nil
}

func printVerificationChecks(out io.Writer, label string, checks []verificationCheck) {
	fmt.Fprintln(out, label)
	if len(checks) == 0 {
		fmt.Fprintln(out, "  No additional checks")
	}
	for _, check := range checks {
		scope, timeout := check.Scope, 900
		if scope == "" {
			scope = "unknown"
		}
		if check.Timeout != nil {
			timeout = *check.Timeout
		}
		fmt.Fprintf(out, "  %s (%s, %ds) %s\n    %s\n", check.ID, scope, timeout, check.Reason, check.Command)
		if check.ID == "repository-profile-required" {
			fmt.Fprintln(out, "    Unmatched files block publication until you add repository checks.")
		}
	}
}

var verificationID = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$`)

func (e verificationEdit) validate() error {
	if strings.TrimSpace(e.ProfileID) == "" || e.FlowID == "" || e.Revision < 1 {
		return errors.New("use a verification export with flow_id, profile_id and revision")
	}
	if e.Always == nil || e.Rules == nil || len(e.Fallback) == 0 {
		return errors.New("include always and rules arrays and at least one unknown_default check")
	}
	seenRules := map[string]bool{}
	lists := [][]verificationCheck{e.Always, e.Fallback}
	for _, r := range e.Rules {
		if strings.TrimSpace(r.ID) == "" || seenRules[r.ID] {
			return errors.New("each rule needs a unique nonblank id")
		}
		seenRules[r.ID] = true
		if r.Commands == nil || len(r.Paths) == 0 {
			return fmt.Errorf("rule %q needs path_globs and a commands array", r.ID)
		}
		for _, glob := range r.Paths {
			if strings.TrimSpace(glob) == "" {
				return fmt.Errorf("rule %q has an empty path pattern", r.ID)
			}
		}
		lists = append(lists, r.Commands)
	}
	seen := map[string]verificationCheck{}
	for _, list := range lists {
		for _, c := range list {
			if !verificationID.MatchString(c.ID) {
				return fmt.Errorf("invalid check id %q", c.ID)
			}
			if strings.TrimSpace(c.Command) == "" || strings.ContainsRune(c.Command, 0) || len(c.Command) > 16384 || strings.TrimSpace(c.Reason) == "" {
				return fmt.Errorf("check %s needs a command of 1–16384 bytes without NUL and a reason", c.ID)
			}
			if c.Timeout != nil && (*c.Timeout < 1 || *c.Timeout > 3600) {
				return fmt.Errorf("check %s timeout_seconds must be 1–3600", c.ID)
			}
			if c.Timeout == nil {
				seconds := 900
				c.Timeout = &seconds
			}
			if c.Scope == "" {
				c.Scope = "unknown"
			}
			if prev, ok := seen[c.ID]; ok && !reflect.DeepEqual(prev, c) {
				return fmt.Errorf("conflicting definitions for check %s", c.ID)
			}
			seen[c.ID] = c
		}
	}
	return nil
}
