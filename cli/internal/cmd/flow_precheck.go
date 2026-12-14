package cmd

import (
	"encoding/json"
	"fmt"
	"io"
	"sort"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/spf13/cobra"
)

// statusSkipped is the terminal status of a run the flow's pre-check skipped
// because there was nothing to do (#2541). It is a successful outcome.
const statusSkipped = "SKIPPED"

// Exit codes of `preloop flow precheck`: 0 the flow would run, 3 it would be
// skipped, 1 the pre-check failed (or the command did).
const precheckExitSkip = 3

// flowPrecheckResult is the dry-run response of
// POST /api/v1/flows/{flow_id}/precheck/evaluate.
type flowPrecheckResult struct {
	Action          string         `json:"action"`
	Summary         string         `json:"summary"`
	Reason          string         `json:"reason,omitempty"`
	FailureCategory string         `json:"failure_category,omitempty"`
	ErrorMessage    string         `json:"error_message,omitempty"`
	Document        map[string]any `json:"document"`
}

func newFlowPrecheckCmd() *cobra.Command {
	cmd := &cobra.Command{
		Use:   "precheck <flow-id-or-name>",
		Short: "Evaluate a flow's pre-check without starting a run",
		Long: `Evaluate the flow's pre-check now, as a scheduled tick would, and print the
decision and the matched items. Nothing is recorded and no agent starts.

Exit status: 0 when the flow would run, 3 when it would be skipped, 1 when
the pre-check failed.

Examples:
  preloop flow precheck pull-request-shepherd
  preloop flow precheck pull-request-shepherd --json`,
		Args: cobra.ExactArgs(1),
		RunE: runFlowPrecheck,
	}
	cmd.Flags().Bool("json", false, "print the full response as JSON")
	return cmd
}

func runFlowPrecheck(cmd *cobra.Command, args []string) error {
	asJSON, err := cmd.Flags().GetBool("json")
	if err != nil {
		return err
	}
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return err
	}
	flowID, err := resolveFlowID(client, args[0])
	if err != nil {
		return err
	}
	var result flowPrecheckResult
	if err := client.Post(flowsPath+"/"+flowID+"/precheck/evaluate", nil, &result); err != nil {
		return fmt.Errorf("failed to evaluate the pre-check: %w", err)
	}
	out := cmd.OutOrStdout()
	if asJSON {
		enc := json.NewEncoder(out)
		enc.SetIndent("", "  ")
		if err := enc.Encode(result); err != nil {
			return err
		}
	} else {
		writePrecheckResult(out, result)
	}
	switch strings.ToLower(result.Action) {
	case "run":
		return nil
	case "skip":
		cmd.SilenceErrors = true
		return &exitCodeError{code: precheckExitSkip, message: "pre-check would skip"}
	default:
		cmd.SilenceErrors = true
		return &exitCodeError{code: 1, message: "pre-check failed"}
	}
}

// writePrecheckResult prints the decision, then one block per check.
func writePrecheckResult(out io.Writer, result flowPrecheckResult) {
	decision := strings.ToLower(result.Action)
	switch decision {
	case "skip":
		reason := result.Reason
		if reason == "" {
			reason = "nothing_to_do"
		}
		fmt.Fprintf(out, "Decision: skip (%s)\n", reason)
	case "run":
		if forced, _ := result.Document["forced"].(bool); forced {
			fmt.Fprintln(out, "Decision: run (forced by max_skip_hours)")
		} else {
			fmt.Fprintln(out, "Decision: run")
		}
	default:
		fmt.Fprintf(out, "Decision: %s\n", decision)
	}
	if result.ErrorMessage != "" {
		fmt.Fprintf(out, "Error: %s\n", result.ErrorMessage)
	} else if result.Summary != "" {
		fmt.Fprintf(out, "Summary: %s\n", result.Summary)
	}
	// "governor" is the flow's mode (obey, exempt), or on a held skip the
	// hold itself: which account governor rule matched and what it measured.
	switch governor := result.Document["governor"].(type) {
	case string:
		if governor != "" {
			fmt.Fprintf(out, "Governor: %s\n", governor)
		}
	case map[string]any:
		fmt.Fprintf(out, "Governor: held by %s\n", holdText(governor))
	}
	writeGovernorRules(out, result.Document["governor_rules"])
	if disabled, _ := result.Document["disabled"].(bool); disabled {
		fmt.Fprintln(out, "Note: pre-checks are switched off on this server; every tick runs.")
	}
	checks, _ := result.Document["checks"].(map[string]any)
	ids := make([]string, 0, len(checks))
	for id := range checks {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	for _, id := range ids {
		entry, _ := checks[id].(map[string]any)
		matched, _ := entry["matched"].(bool)
		mark := "no match"
		if matched {
			mark = "matched"
		}
		count := intValue(entry["count"])
		line := fmt.Sprintf("\n%s (%s, %d found)", id, mark, count)
		if truncated, _ := entry["truncated"].(bool); truncated {
			line += ", truncated"
		}
		fmt.Fprintln(out, line)
		items, _ := entry["items"].([]any)
		for _, raw := range items {
			item, _ := raw.(map[string]any)
			fmt.Fprintf(out, "  - %s\n", precheckItemLine(item))
		}
	}
}

// precheckItemLine renders one matched item: number or name, title, reasons
// and URL, whichever the check returned.
func precheckItemLine(item map[string]any) string {
	var parts []string
	if n := intValue(item["number"]); n > 0 {
		parts = append(parts, fmt.Sprintf("#%d", n))
	}
	for _, key := range []string{"name", "workflow", "branch"} {
		if text, _ := item[key].(string); text != "" {
			parts = append(parts, text)
			break
		}
	}
	if title, _ := item["title"].(string); title != "" {
		parts = append(parts, title)
	}
	if reasons, _ := item["reasons"].([]any); len(reasons) > 0 {
		names := make([]string, 0, len(reasons))
		for _, reason := range reasons {
			names = append(names, fmt.Sprint(reason))
		}
		parts = append(parts, "["+strings.Join(names, ", ")+"]")
	}
	if url, _ := item["url"].(string); url != "" {
		parts = append(parts, url)
	}
	if len(parts) == 0 {
		return "(item)"
	}
	return strings.Join(parts, "  ")
}

// skippedLine says why an execution was skipped, with the fold count when
// several consecutive skips share one row.
func skippedLine(executionID string, precheck map[string]any) string {
	reason, _ := precheck["reason"].(string)
	if reason == "" {
		reason = "nothing_to_do"
	}
	line := fmt.Sprintf("Execution %s was skipped by the pre-check (%s); no agent ran.", executionID, reason)
	if hold, ok := precheck["governor"].(map[string]any); ok && reason == "held" {
		line = fmt.Sprintf("Execution %s was held by the account governor rule %s; no agent ran.", executionID, holdText(hold))
		if count := intValue(precheck["skip_count"]); count > 1 {
			line += fmt.Sprintf(" Held %d ticks in a row.", count)
		}
		return line
	}
	if count := intValue(precheck["skip_count"]); count > 1 {
		line += fmt.Sprintf(" Skipped %d times in a row.", count)
	}
	return line
}

// holdText renders a governor hold (#2542), for example
// "bot_pr_cap (8, threshold 6) on acme/app".
func holdText(hold map[string]any) string {
	text, _ := hold["held_by"].(string)
	if text == "" {
		text = "(unnamed)"
	}
	var detail []string
	if measured, ok := hold["measured"]; ok && measured != nil {
		detail = append(detail, fmt.Sprint(measured))
	}
	if threshold, ok := hold["threshold"]; ok && threshold != nil {
		detail = append(detail, fmt.Sprintf("threshold %v", threshold))
	}
	if len(detail) > 0 {
		text += " (" + strings.Join(detail, ", ") + ")"
	}
	if repository, _ := hold["repository"].(string); repository != "" {
		text += " on " + repository
	}
	return text
}

// writeGovernorRules prints one line per account governor rule that was read,
// in id order: "Governor rule main_red (no match, 0 found)".
func writeGovernorRules(out io.Writer, raw any) {
	rules, _ := raw.(map[string]any)
	ids := make([]string, 0, len(rules))
	for id := range rules {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	for _, id := range ids {
		entry, _ := rules[id].(map[string]any)
		mark := "no match"
		if matched, _ := entry["matched"].(bool); matched {
			mark = "matched"
		}
		fmt.Fprintf(out, "Governor rule %s (%s, %d found)\n", id, mark, intValue(entry["count"]))
	}
}

func intValue(value any) int {
	switch v := value.(type) {
	case float64:
		return int(v)
	case int:
		return v
	case json.Number:
		n, _ := v.Int64()
		return int(n)
	}
	return 0
}
