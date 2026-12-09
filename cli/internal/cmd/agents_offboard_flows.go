package cmd

import (
	"bufio"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strconv"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
)

type offboardFlowOptions struct {
	action, agentID, modelID string
	interactive              bool
}

type offboardTarget struct {
	ID   string `json:"id"`
	Name string `json:"name"`
}

type offboardFlow struct {
	offboardTarget
	UsesAgent bool `json:"uses_agent"`
	UsesModel bool `json:"uses_model"`
	Enabled   bool `json:"is_enabled"`
}

type offboardFlowPlan struct {
	NextAgentCursor string           `json:"next_agent_cursor"`
	HandbackPending bool             `json:"handback_pending"`
	Flows           []offboardFlow   `json:"flows"`
	Agents          []offboardTarget `json:"agents"`
	Models          []offboardTarget `json:"models"`
	CanEdit         bool             `json:"can_edit"`
	Hidden          int              `json:"hidden_flows"`
}

type offboardFlowChoice struct {
	handbackPending bool
	Action          string   `json:"action"`
	IDs             []string `json:"flow_ids"`
	AgentID         string   `json:"agent_id,omitempty"`
	ModelID         string   `json:"model_id,omitempty"`
}

func (opts offboardFlowOptions) validate() error {
	switch opts.action {
	case "", "keep", "cancel", "retarget", "disable":
	default:
		return errors.New("--flow-action must be cancel, keep, disable, or retarget")
	}
	if opts.action != "retarget" && (opts.agentID != "" || opts.modelID != "") {
		return errors.New("--target-agent and --target-model require --flow-action retarget")
	}
	return nil
}

// An empty selection asks the caller to load the next page.
func selectOffboardTarget(reader *bufio.Reader, writer io.Writer, kind, requested string, targets []offboardTarget, interactive, hasMore bool) (string, error) {
	if requested != "" && hasMore {
		// The server checks an explicit ID directly, including IDs on later pages.
		return requested, nil
	}
	for index, target := range targets {
		if requested == target.ID {
			return requested, nil
		}
		fmt.Fprintf(writer, "  %d. %s (%s)\n", index+1, target.Name, target.ID) //nolint:errcheck
	}
	if len(targets) == 0 {
		return "", fmt.Errorf("no eligible replacement %s; choose keep, disable, or cancel", kind)
	}
	if !interactive || requested != "" {
		return "", fmt.Errorf("pass an eligible %s ID with --target-%s", kind, kind)
	}
	prompt := "number"
	if hasMore {
		prompt += " or 'more' for the next page"
	}
	fmt.Fprintf(writer, "Replacement %s (%s): ", kind, prompt) //nolint:errcheck
	line, err := reader.ReadString('\n')
	if err != nil {
		return "", err
	}
	answer := strings.TrimSpace(line)
	if hasMore && strings.EqualFold(answer, "more") {
		return "", nil
	}
	number, err := strconv.Atoi(answer)
	if err != nil || number < 1 || number > len(targets) {
		return "", fmt.Errorf("invalid %s selection", kind)
	}
	return targets[number-1].ID, nil
}

func chooseOffboardFlows(client *api.Client, agentID string, opts offboardFlowOptions, input *bufio.Reader, out io.Writer) (offboardFlowChoice, error) {
	choice := offboardFlowChoice{Action: opts.action}
	var plan offboardFlowPlan
	path := api.RESTPrefix + "/agents/" + url.PathEscape(agentID) + "/offboard-flows"
	err := client.Get(path, &plan)
	if api.IsStatus(err, http.StatusNotFound) && (opts.action == "" || opts.action == "keep" || opts.action == "cancel") {
		fmt.Fprintln(out, "This server cannot preview affected flows. Update the server to manage them during offboarding.") //nolint:errcheck
		return choice, nil
	}
	if err != nil {
		return choice, fmt.Errorf("could not load offboard flow choices: %w", err)
	}
	choice.handbackPending = plan.HandbackPending
	needsAgent, needsModel := false, false
	if len(plan.Flows) > 0 {
		fmt.Fprintln(out, "Affected flows:") //nolint:errcheck
	}
	for _, flow := range plan.Flows {
		state := "disabled"
		if flow.Enabled {
			state = "enabled"
		}
		fmt.Fprintf(out, "  %s (%s)\n", flow.Name, state) //nolint:errcheck
		choice.IDs = append(choice.IDs, flow.ID)
		needsAgent = needsAgent || flow.UsesAgent
		needsModel = needsModel || flow.UsesModel
	}
	if needsAgent {
		fmt.Fprintln(out, "Flows targeting this machine need another connected agent to run after offboarding.") //nolint:errcheck
	}
	if plan.Hidden > 0 {
		fmt.Fprintf(out, "  %d additional affected flows are outside your visibility.\n", plan.Hidden) //nolint:errcheck
	}
	if len(plan.Flows) == 0 && plan.Hidden == 0 {
		return choice, nil
	}
	if choice.Action == "" && opts.interactive {
		choice.Action = "keep"
		prompt := "keep stored models and credential, or cancel"
		if plan.CanEdit {
			prompt += ", disable, or retarget"
		}
		fmt.Fprintf(out, "Flow action (%s) [keep]: ", prompt) //nolint:errcheck
		line, err := input.ReadString('\n')
		if err != nil {
			return choice, errors.New("no flow action received; offboarding cancelled")
		}
		if value := strings.ToLower(strings.TrimSpace(line)); value != "" {
			choice.Action = value
		}
	}
	switch choice.Action {
	case "", "cancel", "keep":
		return choice, nil
	case "disable", "retarget":
		if !plan.CanEdit {
			return choice, errors.New("editing the affected flows requires permission; choose keep or cancel")
		}
	default:
		return choice, errors.New("unknown flow action; offboarding cancelled")
	}
	if choice.Action == "retarget" {
		if needsAgent {
			page := plan
			for {
				choice.AgentID, err = selectOffboardTarget(input, out, "agent", opts.agentID, page.Agents, opts.interactive, page.NextAgentCursor != "")
				if err != nil {
					return choice, err
				}
				if choice.AgentID != "" {
					break
				}
				cursor := page.NextAgentCursor
				page = offboardFlowPlan{}
				if err := client.Get(path+"?agent_cursor="+url.QueryEscape(cursor), &page); err != nil {
					return choice, fmt.Errorf("could not load replacement agents: %w", err)
				}
			}
		}
		if needsModel {
			choice.ModelID, err = selectOffboardTarget(input, out, "model", opts.modelID, plan.Models, opts.interactive, false)
			if err != nil {
				return choice, err
			}
		}
	}
	return choice, nil
}
