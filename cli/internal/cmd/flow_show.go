package cmd

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"strconv"
	"strings"
	"text/tabwriter"
	"time"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/api"
)

func init() {
	flowCmd.AddCommand(newFlowShowCmd(), newFlowExecutionsCmd())
}

// flowDetail is the subset of GET /flows/{id} the human view prints.
type flowDetail struct {
	ID                 string   `json:"id"`
	Name               string   `json:"name"`
	Description        string   `json:"description"`
	IsEnabled          *bool    `json:"is_enabled"`
	IsPreset           bool     `json:"is_preset"`
	AgentType          string   `json:"agent_type"`
	AIModelID          string   `json:"ai_model_id"`
	TriggerEventSource string   `json:"trigger_event_source"`
	TriggerEventTypes  []string `json:"trigger_event_types"`
	Revision           int      `json:"revision"`
	CreatedAt          string   `json:"created_at"`
	UpdatedAt          string   `json:"updated_at"`
}

type flowExecutionSummary struct {
	ID        string `json:"id"`
	FlowID    string `json:"flow_id"`
	FlowName  string `json:"flow_name"`
	Status    string `json:"status"`
	StartTime string `json:"start_time"`
	EndTime   string `json:"end_time"`
}

type flowTokenUsage struct {
	InputTokens      *int64 `json:"input_tokens"`
	OutputTokens     *int64 `json:"output_tokens"`
	PromptTokens     *int64 `json:"prompt_tokens"`
	CompletionTokens *int64 `json:"completion_tokens"`
	TotalTokens      *int64 `json:"total_tokens"`
}

func (u *flowTokenUsage) input() *int64 {
	if u.InputTokens != nil {
		return u.InputTokens
	}
	return u.PromptTokens
}

func (u *flowTokenUsage) output() *int64 {
	if u.OutputTokens != nil {
		return u.OutputTokens
	}
	return u.CompletionTokens
}

type flowExecutionDetail struct {
	flowExecutionSummary
	AgentType     string          `json:"agent_type"`
	ModelAlias    string          `json:"model_alias"`
	ProviderName  string          `json:"provider_name"`
	ErrorMessage  string          `json:"error_message"`
	FailureCat    string          `json:"failure_category"`
	StopReason    string          `json:"stop_reason"`
	OutputSummary string          `json:"model_output_summary"`
	TokenUsage    *flowTokenUsage `json:"token_usage"`
	TotalTokens   *int64          `json:"total_tokens"`
	EstimatedCost *float64        `json:"estimated_cost"`
	CreatedAt     string          `json:"created_at"`
	UpdatedAt     string          `json:"updated_at"`
}

type flowExecutionMetrics struct {
	ToolCalls        int64           `json:"tool_calls"`
	APIRequests      int64           `json:"api_requests"`
	TokenUsage       *flowTokenUsage `json:"token_usage"`
	EstimatedCost    *float64        `json:"estimated_cost"`
	CostIsPartial    bool            `json:"cost_is_partial"`
	UnpricedRequests int64           `json:"unpriced_requests"`
}

func newFlowShowCmd() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "show <flow-id-or-name>",
		Short: "Show a flow's configuration summary",
		Long:  "Show a flow by id or name via GET /api/v1/flows/{flow_id}.",
		Args:  cobra.ExactArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := api.NewClient(FlagToken, FlagURL)
			if err != nil {
				return err
			}
			flowID, err := resolveFlowID(client, args[0])
			if err != nil {
				return err
			}
			var raw json.RawMessage
			if err := client.Get(flowsPath+"/"+flowID, &raw); err != nil {
				return fmt.Errorf("failed to read flow: %w", err)
			}
			if asJSON {
				return writeIndentedJSON(cmd.OutOrStdout(), raw)
			}
			var flow flowDetail
			if err := json.Unmarshal(raw, &flow); err != nil {
				return fmt.Errorf("failed to parse flow: %w", err)
			}
			printFlowDetail(cmd.OutOrStdout(), flow)
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "print the server response as JSON")
	return cmd
}

func newFlowExecutionsCmd() *cobra.Command {
	cmd := &cobra.Command{
		Use:     "executions",
		Aliases: []string{"execution", "exec"},
		Short:   "List, inspect and clean up flow executions",
	}

	var listJSON bool
	var limit int
	var statuses []string
	list := &cobra.Command{
		Use:   "list [flow-id-or-name]",
		Short: "List recent flow executions, newest first",
		Long: `List recent executions via GET /api/v1/flows/executions.

Pass a flow id or name to list only that flow's executions.`,
		Args: cobra.MaximumNArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			if limit < 1 {
				return errors.New("--limit must be at least 1")
			}
			client, err := api.NewClient(FlagToken, FlagURL)
			if err != nil {
				return err
			}
			query := url.Values{}
			query.Set("limit", strconv.Itoa(limit))
			if len(args) == 1 {
				flowID, err := resolveFlowID(client, args[0])
				if err != nil {
					return err
				}
				query.Set("flow_id", flowID)
			}
			for _, s := range statuses {
				if s = strings.TrimSpace(s); s != "" {
					query.Add("status", strings.ToUpper(s))
				}
			}
			var raw json.RawMessage
			if err := client.Get(flowsPath+"/executions?"+query.Encode(), &raw); err != nil {
				return fmt.Errorf("failed to list executions: %w", err)
			}
			if listJSON {
				return writeIndentedJSON(cmd.OutOrStdout(), raw)
			}
			var rows []flowExecutionSummary
			if err := json.Unmarshal(raw, &rows); err != nil {
				return fmt.Errorf("failed to parse executions: %w", err)
			}
			printFlowExecutionList(cmd.OutOrStdout(), rows)
			return nil
		},
	}
	list.Flags().BoolVar(&listJSON, "json", false, "print the server response as JSON")
	list.Flags().IntVar(&limit, "limit", 25, "maximum number of executions to list")
	list.Flags().StringSliceVar(&statuses, "status", nil, "only list executions with this status (repeatable)")

	var showJSON bool
	show := &cobra.Command{
		Use:   "show <execution-id>",
		Short: "Show an execution's status, timing, usage and cost",
		Long: `Show one execution via GET /api/v1/flows/executions/{id} and its
usage via GET /api/v1/flows/executions/{id}/metrics.

With --json the output is {"execution": ..., "metrics": ...}; metrics is null
when the server could not return them.`,
		Args: cobra.ExactArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			id := strings.TrimSpace(args[0])
			if !uuidPattern.MatchString(id) {
				return errors.New("execution id must be a UUID")
			}
			client, err := api.NewClient(FlagToken, FlagURL)
			if err != nil {
				return err
			}
			var raw json.RawMessage
			if err := client.Get(flowsPath+"/executions/"+id, &raw); err != nil {
				return fmt.Errorf("failed to read execution: %w", err)
			}
			// Metrics are best effort: an older server or a restricted token
			// may not serve them, and the execution itself is still useful.
			var rawMetrics json.RawMessage
			metricsErr := client.Get(flowsPath+"/executions/"+id+"/metrics", &rawMetrics)
			if showJSON {
				if metricsErr != nil || len(rawMetrics) == 0 {
					rawMetrics = json.RawMessage("null")
				}
				return writeIndentedJSON(cmd.OutOrStdout(), map[string]json.RawMessage{
					"execution": raw,
					"metrics":   rawMetrics,
				})
			}
			var exec flowExecutionDetail
			if err := json.Unmarshal(raw, &exec); err != nil {
				return fmt.Errorf("failed to parse execution: %w", err)
			}
			var metrics *flowExecutionMetrics
			if metricsErr == nil {
				var m flowExecutionMetrics
				if json.Unmarshal(rawMetrics, &m) == nil {
					metrics = &m
				}
			}
			printFlowExecutionDetail(cmd.OutOrStdout(), exec, metrics)
			return nil
		},
	}
	show.Flags().BoolVar(&showJSON, "json", false, "print the execution and its metrics as JSON")

	cmd.AddCommand(list, show, newExecutionCleanupCmd())
	return cmd
}

// formatFlowTime renders an API timestamp in UTC; unparseable values pass
// through unchanged so nothing the server sent is hidden.
func formatFlowTime(s string) string {
	if strings.TrimSpace(s) == "" {
		return "-"
	}
	for _, layout := range []string{time.RFC3339Nano, "2006-01-02T15:04:05.999999"} {
		if t, err := time.Parse(layout, s); err == nil {
			return t.UTC().Format("2006-01-02 15:04:05 UTC")
		}
	}
	return s
}

func flowDuration(start, end string) string {
	parse := func(s string) (time.Time, bool) {
		for _, layout := range []string{time.RFC3339Nano, "2006-01-02T15:04:05.999999"} {
			if t, err := time.Parse(layout, s); err == nil {
				return t, true
			}
		}
		return time.Time{}, false
	}
	st, ok1 := parse(start)
	en, ok2 := parse(end)
	if !ok1 || !ok2 || en.Before(st) {
		return "-"
	}
	return en.Sub(st).Round(time.Second).String()
}

func formatInt(v *int64) string {
	if v == nil {
		return "-"
	}
	return strconv.FormatInt(*v, 10)
}

func printFlowDetail(w io.Writer, f flowDetail) {
	enabled := "yes"
	if f.IsEnabled != nil && !*f.IsEnabled {
		enabled = "no"
	}
	tw := tabwriter.NewWriter(w, 0, 0, 2, ' ', 0)
	fmt.Fprintf(tw, "ID:\t%s\n", f.ID)
	fmt.Fprintf(tw, "Name:\t%s\n", orDash(f.Name))
	fmt.Fprintf(tw, "Description:\t%s\n", orDash(f.Description))
	fmt.Fprintf(tw, "Enabled:\t%s\n", enabled)
	if f.IsPreset {
		fmt.Fprintf(tw, "Preset:\tyes\n")
	}
	fmt.Fprintf(tw, "Agent:\t%s\n", orDash(f.AgentType))
	fmt.Fprintf(tw, "Model ID:\t%s\n", orDash(f.AIModelID))
	fmt.Fprintf(tw, "Trigger:\t%s\n", orDash(f.TriggerEventSource))
	if len(f.TriggerEventTypes) > 0 {
		fmt.Fprintf(tw, "Events:\t%s\n", strings.Join(f.TriggerEventTypes, ", "))
	}
	fmt.Fprintf(tw, "Revision:\t%d\n", f.Revision)
	fmt.Fprintf(tw, "Created:\t%s\n", formatFlowTime(f.CreatedAt))
	fmt.Fprintf(tw, "Updated:\t%s\n", formatFlowTime(f.UpdatedAt))
	_ = tw.Flush()
}

func printFlowExecutionList(w io.Writer, rows []flowExecutionSummary) {
	if len(rows) == 0 {
		fmt.Fprintln(w, "No executions found.")
		return
	}
	tw := tabwriter.NewWriter(w, 0, 0, 2, ' ', 0)
	fmt.Fprintln(tw, "ID\tSTATUS\tSTARTED\tDURATION\tFLOW")
	for _, r := range rows {
		flow := r.FlowName
		if flow == "" {
			flow = r.FlowID
		}
		fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%s\n", r.ID, r.Status,
			formatFlowTime(r.StartTime), flowDuration(r.StartTime, r.EndTime), orDash(flow))
	}
	_ = tw.Flush()
}

func printFlowExecutionDetail(w io.Writer, e flowExecutionDetail, m *flowExecutionMetrics) {
	tw := tabwriter.NewWriter(w, 0, 0, 2, ' ', 0)
	fmt.Fprintf(tw, "ID:\t%s\n", e.ID)
	flow := e.FlowID
	if e.FlowName != "" {
		flow = fmt.Sprintf("%s (%s)", e.FlowName, e.FlowID)
	}
	fmt.Fprintf(tw, "Flow:\t%s\n", flow)
	fmt.Fprintf(tw, "Status:\t%s\n", orDash(e.Status))
	if e.FailureCat != "" {
		fmt.Fprintf(tw, "Failure category:\t%s\n", e.FailureCat)
	}
	if e.ErrorMessage != "" {
		fmt.Fprintf(tw, "Error:\t%s\n", e.ErrorMessage)
	}
	if e.StopReason != "" {
		fmt.Fprintf(tw, "Stop reason:\t%s\n", e.StopReason)
	}
	fmt.Fprintf(tw, "Agent:\t%s\n", orDash(e.AgentType))
	model := e.ModelAlias
	if model != "" && e.ProviderName != "" {
		model = fmt.Sprintf("%s (%s)", model, e.ProviderName)
	}
	fmt.Fprintf(tw, "Model:\t%s\n", orDash(model))
	fmt.Fprintf(tw, "Started:\t%s\n", formatFlowTime(e.StartTime))
	fmt.Fprintf(tw, "Ended:\t%s\n", formatFlowTime(e.EndTime))
	fmt.Fprintf(tw, "Duration:\t%s\n", flowDuration(e.StartTime, e.EndTime))
	fmt.Fprintf(tw, "Created:\t%s\n", formatFlowTime(e.CreatedAt))
	fmt.Fprintf(tw, "Updated:\t%s\n", formatFlowTime(e.UpdatedAt))

	usage := e.TokenUsage
	cost := e.EstimatedCost
	partial := false
	if m != nil {
		if m.TokenUsage != nil {
			usage = m.TokenUsage
		}
		if m.EstimatedCost != nil {
			cost = m.EstimatedCost
		}
		partial = m.CostIsPartial
	}
	if usage == nil {
		usage = &flowTokenUsage{TotalTokens: e.TotalTokens}
	}
	fmt.Fprintf(tw, "Tokens:\t%s total (%s input, %s output)\n",
		formatInt(usage.TotalTokens), formatInt(usage.input()), formatInt(usage.output()))
	switch {
	case cost == nil:
		fmt.Fprintf(tw, "Estimated cost:\tunavailable\n")
	case partial:
		fmt.Fprintf(tw, "Estimated cost:\t$%.4f (partial, %d unpriced requests)\n", *cost, m.UnpricedRequests)
	default:
		fmt.Fprintf(tw, "Estimated cost:\t$%.4f\n", *cost)
	}
	if m != nil {
		fmt.Fprintf(tw, "Model requests:\t%d\n", m.APIRequests)
		fmt.Fprintf(tw, "Tool calls:\t%d\n", m.ToolCalls)
	}
	_ = tw.Flush()
	if s := strings.TrimSpace(e.OutputSummary); s != "" {
		fmt.Fprintf(w, "\nSummary:\n%s\n", s)
	}
}
