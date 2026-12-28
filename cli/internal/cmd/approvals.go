package cmd

import (
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"text/tabwriter"
	"time"

	"github.com/spf13/cobra"
	"gopkg.in/yaml.v3"

	"github.com/preloop/preloop/cli/internal/api"
)

const (
	approvalPoliciesPath = api.RESTPrefix + "/approval-routes"
	approvalRequestsPath = api.RESTPrefix + "/approval-requests"
)

// ApprovalWorkflow represents an approval route.
type ApprovalWorkflow struct {
	RouteType            string         `json:"route_type" yaml:"route_type"`
	WorkflowType         string         `json:"workflow_type" yaml:"workflow_type"`
	EscalationRouteID    *string        `json:"escalation_route_id" yaml:"escalation_route_id"`
	EscalationWorkflowID *string        `json:"escalation_workflow_id" yaml:"escalation_workflow_id"`
	RouteConfig          map[string]any `json:"route_config" yaml:"route_config"`
	WorkflowConfig       map[string]any `json:"workflow_config" yaml:"workflow_config"`
	ID                   string         `json:"id" yaml:"id"`
	Name                 string         `json:"name" yaml:"name"`
	Description          string         `json:"description,omitempty" yaml:"description,omitempty"`
	ApprovalType         string         `json:"approval_type" yaml:"approval_type"`
	ApprovalMode         string         `json:"approval_mode" yaml:"approval_mode"`
	IsDefault            bool           `json:"is_default" yaml:"is_default"`
	TimeoutSeconds       int            `json:"timeout_seconds" yaml:"timeout_seconds"`
	AsyncApprovalEnabled bool           `json:"async_approval_enabled" yaml:"async_approval_enabled"`
	ApprovalsRequired    int            `json:"approvals_required" yaml:"approvals_required"`
	ApproverUserIDs      []string       `json:"approver_user_ids,omitempty" yaml:"approver_user_ids,omitempty"`
	ApproverTeamIDs      []string       `json:"approver_team_ids,omitempty" yaml:"approver_team_ids,omitempty"`
}

// approverSummary renders a compact human-readable count of the workflow's
// approvers, e.g. "2 users", "1 user, 1 team", or "none".
func (p ApprovalWorkflow) approverSummary() string {
	parts := make([]string, 0, 2)
	if n := len(p.ApproverUserIDs); n == 1 {
		parts = append(parts, "1 user")
	} else if n > 1 {
		parts = append(parts, fmt.Sprintf("%d users", n))
	}
	if n := len(p.ApproverTeamIDs); n == 1 {
		parts = append(parts, "1 team")
	} else if n > 1 {
		parts = append(parts, fmt.Sprintf("%d teams", n))
	}
	if len(parts) == 0 {
		return "none"
	}
	return strings.Join(parts, ", ")
}

// ApprovalRequest represents an approval request.
type ApprovalRequest struct {
	ApprovalRouteID    string                 `json:"approval_route_id" yaml:"approval_route_id"`
	ApprovalWorkflowID string                 `json:"approval_workflow_id" yaml:"approval_workflow_id"`
	ID                 string                 `json:"id" yaml:"id"`
	ToolName           string                 `json:"tool_name" yaml:"tool_name"`
	ToolInput          string                 `json:"tool_input,omitempty" yaml:"tool_input,omitempty"`
	Summary            string                 `json:"summary,omitempty" yaml:"summary,omitempty"`
	Status             string                 `json:"status" yaml:"status"`
	RequestedBy        string                 `json:"requested_by,omitempty" yaml:"requested_by,omitempty"`
	RequestedAt        api.Time               `json:"requested_at" yaml:"requested_at"`
	ResolvedBy         string                 `json:"resolved_by,omitempty" yaml:"resolved_by,omitempty"`
	ResolvedAt         api.Time               `json:"resolved_at,omitempty" yaml:"resolved_at,omitempty"`
	Reason             string                 `json:"reason,omitempty" yaml:"reason,omitempty"`
	SessionID          string                 `json:"session_id,omitempty" yaml:"session_id,omitempty"`
	RuntimeSessionID   string                 `json:"runtime_session_id,omitempty" yaml:"runtime_session_id,omitempty"`
	ToolArgs           map[string]interface{} `json:"tool_args,omitempty" yaml:"tool_args,omitempty"`
	// ArgumentsVersion counts the corrections a person made to the call, and
	// ArgumentChanges lists what differs from the call the agent sent.
	ArgumentsVersion int                      `json:"arguments_version,omitempty" yaml:"arguments_version,omitempty"`
	ArgumentChanges  []map[string]interface{} `json:"argument_changes,omitempty" yaml:"argument_changes,omitempty"`
	CanEditArguments bool                     `json:"can_edit_arguments,omitempty" yaml:"can_edit_arguments,omitempty"`
	EditRefusal      string                   `json:"edit_refusal,omitempty" yaml:"edit_refusal,omitempty"`
}

// approvalsCmd represents the approvals command group.
var approvalsCmd = &cobra.Command{
	Use:   "approvals",
	Short: "Manage approval requests",
	Long:  `Manage AI agent approval requests for tool executions.`,
}

func routeListCommand(legacy bool) *cobra.Command {
	cmd := &cobra.Command{
		Use:     "list",
		Short:   "List approval routes",
		Example: "  preloop approval-routes list --format json",
		Hidden:  legacy,
		RunE:    runApprovalsList,
	}
	if legacy {
		cmd.PreRun = func(cmd *cobra.Command, args []string) {
			cmd.PrintErrf("Deprecated: %s. Use preloop approval-routes list instead.\n", cmd.CommandPath())
		}
	}
	cmd.Flags().StringP("format", "f", "table", "output format (table, json, yaml)")
	return cmd
}

func routeCommand(legacy bool) *cobra.Command {
	cmd := &cobra.Command{Use: "approval-routes", Short: "Manage approval routes"}
	if legacy {
		cmd.Use = "approval-workflows"
		cmd.Hidden = true
		cmd.RunE = func(cmd *cobra.Command, args []string) error {
			cmd.PrintErrln("Deprecated: preloop approval-workflows. Use preloop approval-routes instead.")
			return cmd.Help()
		}
	}
	cmd.AddCommand(routeListCommand(legacy))
	return cmd
}

// approvalsPendingCmd represents the approvals pending command.
var approvalsPendingCmd = &cobra.Command{
	Use:   "pending",
	Short: "List pending approval requests",
	Long: `List all pending approval requests that need action.

Examples:
  preloop approvals pending
  preloop approvals pending --limit 50`,
	RunE: runApprovalsPending,
}

// approvalsApproveCmd represents the approvals approve command.
var approvalsApproveCmd = &cobra.Command{
	Use:   "approve <request-id>",
	Short: "Approve a request",
	Long: `Approve an approval request, allowing the action to proceed.

Examples:
  preloop approvals approve abc123
  preloop approvals approve abc123 --reason "Looks good"
  preloop approvals approve abc123 --set amount=80 --set note="Partial refund"
  preloop approvals approve abc123 --remove cc

With --set or --remove the call runs with your changes instead of the agent's
arguments. Text is taken as you type it; numbers, true or false, lists and
objects are written as JSON. Preloop checks the changed call against the tool
and your access rules before it runs, and a rule can send it to other
approvers.`,
	Args: cobra.ExactArgs(1),
	RunE: runApprovalsApprove,
}

// approvalsDenyCmd represents the approvals deny command.
var approvalsDenyCmd = &cobra.Command{
	Use:   "deny <request-id>",
	Short: "Deny a request",
	Long: `Deny an approval request, blocking the action.

Examples:
  preloop approvals deny abc123
  preloop approvals deny abc123 --reason "Security concern"`,
	Args: cobra.ExactArgs(1),
	RunE: runApprovalsDeny,
}

func init() {
	// Add subcommands
	approvalsCmd.AddCommand(routeListCommand(true))
	approvalsCmd.AddCommand(approvalsPendingCmd)
	approvalsCmd.AddCommand(approvalsApproveCmd)
	approvalsCmd.AddCommand(approvalsDenyCmd)

	// Flags for pending
	approvalsPendingCmd.Flags().IntP("limit", "l", 20, "maximum number of results")
	approvalsPendingCmd.Flags().StringP("format", "f", "table", "output format (table, json, yaml)")

	// Flags for approve
	approvalsApproveCmd.Flags().StringP("reason", "r", "", "reason for approval")
	approvalsApproveCmd.Flags().StringArray("set", nil, "approve with this argument changed, as name=value (repeatable)")
	approvalsApproveCmd.Flags().StringArray("remove", nil, "approve without this argument (repeatable)")
	approvalsApproveCmd.Flags().Int("arguments-version", -1, "version of the arguments you looked at; needed when somebody changed them already")

	// Flags for deny
	approvalsDenyCmd.Flags().StringP("reason", "r", "", "reason for denial")
}

// runApprovalsList lists all approval routes.
func runApprovalsList(cmd *cobra.Command, args []string) error {
	format, _ := cmd.Flags().GetString("format")

	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to create API client: %w", err)
	}

	if !client.IsAuthenticated() {
		return fmt.Errorf("not authenticated - run 'preloop login' first")
	}

	policies := []ApprovalWorkflow{}
	if err := client.Get(approvalPoliciesPath, &policies); err != nil {
		return fmt.Errorf("failed to list approval routes: %w", err)
	}

	for i := range policies {
		p := &policies[i]
		if p.RouteType == "" {
			p.RouteType = p.WorkflowType
		}
		if p.EscalationRouteID == nil {
			p.EscalationRouteID = p.EscalationWorkflowID
		}
		if p.RouteConfig == nil {
			p.RouteConfig = p.WorkflowConfig
		}
		p.WorkflowType, p.EscalationWorkflowID, p.WorkflowConfig = p.RouteType, p.EscalationRouteID, p.RouteConfig
	}

	switch strings.ToLower(format) {
	case "json":
		enc := json.NewEncoder(os.Stdout)
		enc.SetIndent("", "  ")
		return enc.Encode(policies)

	case "yaml":
		enc := yaml.NewEncoder(os.Stdout)
		return enc.Encode(policies)

	default: // table
		if len(policies) == 0 {
			fmt.Println("No approval routes configured")
			return nil
		}
		w := tabwriter.NewWriter(os.Stdout, 0, 0, 2, ' ', 0)
		fmt.Fprintln(w, "NAME\tTYPE\tMODE\tDEFAULT\tAPPROVERS\tTIMEOUT") //nolint:errcheck
		for _, p := range policies {
			isDefault := "no"
			if p.IsDefault {
				isDefault = "yes"
			}
			timeout := "-"
			if p.TimeoutSeconds > 0 {
				timeout = fmt.Sprintf("%ds", p.TimeoutSeconds)
			}
			fmt.Fprintf(w, "%s\t%s\t%s\t%s\t%s\t%s\n", //nolint:errcheck
				p.Name, p.ApprovalType, p.ApprovalMode, isDefault, p.approverSummary(), timeout)
		}
		return w.Flush()
	}
}

// runApprovalsPending lists pending approval requests.
func runApprovalsPending(cmd *cobra.Command, args []string) error {
	limit, _ := cmd.Flags().GetInt("limit")
	format, _ := cmd.Flags().GetString("format")

	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to create API client: %w", err)
	}

	if !client.IsAuthenticated() {
		return fmt.Errorf("not authenticated - run 'preloop login' first")
	}

	path := fmt.Sprintf("%s?status=pending&limit=%d", approvalRequestsPath, limit)

	requests := []ApprovalRequest{}
	if err := client.Get(path, &requests); err != nil {
		return fmt.Errorf("failed to list pending requests: %w", err)
	}

	for i := range requests {
		if requests[i].ApprovalRouteID == "" {
			requests[i].ApprovalRouteID = requests[i].ApprovalWorkflowID
		}
		requests[i].ApprovalWorkflowID = requests[i].ApprovalRouteID
	}

	if len(requests) == 0 && strings.ToLower(format) == "table" {
		fmt.Println("No pending approval requests")
		return nil
	}

	switch strings.ToLower(format) {
	case "json":
		enc := json.NewEncoder(os.Stdout)
		enc.SetIndent("", "  ")
		return enc.Encode(requests)

	case "yaml":
		enc := yaml.NewEncoder(os.Stdout)
		return enc.Encode(requests)

	default: // table
		w := tabwriter.NewWriter(os.Stdout, 0, 0, 2, ' ', 0)
		fmt.Fprintln(w, "ID\tTOOL\tREQUESTED BY\tSESSION\tMODEL\tAGE\tINPUT") //nolint:errcheck
		for _, r := range requests {
			age := formatDuration(time.Since(r.RequestedAt.Time))
			input := pendingInputLabel(r)
			// Truncate ID for display
			id := r.ID
			if len(id) > 12 {
				id = id[:12]
			}
			session, model := approvalOriginLabels(r)
			fmt.Fprintf(w, "%s\t%s\t%s\t%s\t%s\t%s\t%s\n", //nolint:errcheck
				id, r.ToolName, r.RequestedBy, session, model, age, input)
		}
		return w.Flush()
	}
}

// pendingInputLabel is the INPUT column: the server's plain-language
// summary when it has one (a runner owner consent names the flow, harness
// and device there), else the raw tool input.
func pendingInputLabel(r ApprovalRequest) string {
	input := strings.TrimSpace(r.Summary)
	limit := 120
	if input == "" {
		input = r.ToolInput
		limit = 40
	}
	if runes := []rune(input); len(runes) > limit {
		input = string(runes[:limit-3]) + "..."
	}
	return input
}

// runApprovalsApprove approves a request.
func runApprovalsApprove(cmd *cobra.Command, args []string) error {
	requestID := args[0]
	reason, _ := cmd.Flags().GetString("reason")

	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to create API client: %w", err)
	}

	if !client.IsAuthenticated() {
		return fmt.Errorf("not authenticated - run 'preloop login' first")
	}

	path := fmt.Sprintf("%s/%s/approve", approvalRequestsPath, requestID)

	request := map[string]interface{}{}
	if reason != "" {
		request["comment"] = reason
	}
	set, _ := cmd.Flags().GetStringArray("set")
	remove, _ := cmd.Flags().GetStringArray("remove")
	version := -1
	if cmd.Flags().Changed("arguments-version") {
		if version, _ = cmd.Flags().GetInt("arguments-version"); version < 0 {
			return fmt.Errorf("--arguments-version needs a number from 0")
		}
		request["arguments_version"] = version
	}
	changed := len(set) > 0 || len(remove) > 0
	if changed {
		changes, err := readApprovalChanges(client, os.Stdout, requestID, set, remove, version)
		if err != nil {
			return err
		}
		request["arguments_version"] = changes.version
		request["edited_arguments"] = changes.edited
		request["removed_arguments"] = changes.removed
	}

	var result ApprovalRequest
	if err := client.Post(path, request, &result); err != nil {
		return fmt.Errorf("failed to approve request: %w", err)
	}

	switch {
	case result.Status == "pending" && changed:
		fmt.Printf("✓ Changes sent. Request '%s' still needs another approval of the changed call\n", requestID)
	case result.Status == "pending":
		fmt.Printf("✓ Vote recorded. Request '%s' still needs another approval\n", requestID)
	case changed:
		fmt.Printf("✓ Request '%s' approved with changes\n", requestID)
	default:
		fmt.Printf("✓ Request '%s' approved\n", requestID)
	}
	fmt.Printf("  Tool: %s\n", result.ToolName)
	if reason != "" {
		fmt.Printf("  Reason: %s\n", reason)
	}

	return nil
}

// runApprovalsDeny denies a request.
func runApprovalsDeny(cmd *cobra.Command, args []string) error {
	requestID := args[0]
	reason, _ := cmd.Flags().GetString("reason")

	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to create API client: %w", err)
	}

	if !client.IsAuthenticated() {
		return fmt.Errorf("not authenticated - run 'preloop login' first")
	}

	path := fmt.Sprintf("%s/%s/decline", approvalRequestsPath, requestID)

	request := map[string]string{}
	if reason != "" {
		request["comment"] = reason
	}

	var result ApprovalRequest
	if err := client.Post(path, request, &result); err != nil {
		return fmt.Errorf("failed to deny request: %w", err)
	}

	fmt.Printf("✗ Request '%s' denied\n", requestID)
	fmt.Printf("  Tool: %s\n", result.ToolName)
	if reason != "" {
		fmt.Printf("  Reason: %s\n", reason)
	}

	return nil
}

// formatDuration formats a duration in a human-readable way.
func formatDuration(d time.Duration) string {
	if d < time.Minute {
		return fmt.Sprintf("%ds", int(d.Seconds()))
	}
	if d < time.Hour {
		return fmt.Sprintf("%dm", int(d.Minutes()))
	}
	if d < 24*time.Hour {
		return fmt.Sprintf("%dh", int(d.Hours()))
	}
	days := int(d.Hours() / 24)
	return fmt.Sprintf("%dd", days)
}

func approvalOriginLabels(request ApprovalRequest) (string, string) {
	session, model := "", "Unknown"
	// MCP runtime linkage is authoritative; native shared credential linkage
	// must never substitute for the process origin.
	if stringField(request.ToolArgs, "_preloop_source") == "" && request.ToolArgs["_preloop_origin"] == nil {
		session = request.RuntimeSessionID
	}
	if origin, ok := request.ToolArgs["_preloop_origin"].(map[string]interface{}); ok {
		if id := stringField(origin, "session_id"); id != "" {
			session = id
		}
		if name := stringField(origin, "model"); name != "" {
			model = name
		}
	}
	if session == "" {
		session = "Unknown"
	} else if len(session) > 16 {
		session = session[:8] + "…" + session[len(session)-8:]
	}
	return session, model
}
