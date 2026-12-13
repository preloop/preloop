package cmd

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/version"
)

const spawnAPIPath = api.RESTPrefix + "/agents/session-spawns"

func supervisionOrigin(externalID, fallbackSource string) (permissionHookCredential, string, error) {
	origin := firstNonEmptyString(externalID, os.Getenv("CODEX_THREAD_ID"), os.Getenv("CURSOR_CONVERSATION_ID"), os.Getenv(currentSessionEnvVar))
	source := permissionSourceClaudeCode
	if os.Getenv("CODEX_THREAD_ID") != "" {
		source = permissionSourceCodexCLI
	} else if os.Getenv("CURSOR_CONVERSATION_ID") != "" {
		source = permissionSourceCursor
	}
	parent := os.Getenv(parentSessionEnvVar)
	if origin == "" && parent == "" {
		if normalized := normalizePermissionSource(fallbackSource); normalized != "" {
			source = normalized
		}
	}
	if origin != "" {
		if handoff, ok := readSessionHandoff(origin); ok && handoff.ExternalSessionID == origin {
			parent = handoff.RuntimeSessionID
			if handoff.AgentKind != "" {
				source = normalizePermissionSource(handoff.AgentKind)
			}
		} else if externalID != "" || parent == "" {
			return permissionHookCredential{}, "", fmt.Errorf("no registered session handoff for %q", origin)
		}
	}
	cred, err := resolvePermissionHookCredential(source)
	return cred, parent, err
}

func supervisionSessionAccess() (permissionHookCredential, string, error) {
	cred, root, runtimeErr := supervisionOrigin("", "")
	if runtimeErr == nil && root != "" && FlagToken == "" && FlagURL == "" {
		return cred, root, nil
	}
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return permissionHookCredential{}, root, err
	}
	if client.Token() == "" {
		if runtimeErr != nil {
			return permissionHookCredential{}, root, runtimeErr
		}
		return cred, root, nil
	}
	return permissionHookCredential{Token: client.Token(), BaseURL: client.BaseURL()}, root, nil
}

func supervisedEnvironment(inherited []string, parent, alias, ticket string) []string {
	env := make([]string, 0, len(inherited)+3)
	for _, entry := range inherited {
		name, _, _ := strings.Cut(entry, "=")
		switch name {
		case spawnTicketEnvVar, supervisorHandoffEnvVar, parentSessionEnvVar, sessionAliasEnvVar, currentSessionEnvVar, "CODEX_THREAD_ID", "CURSOR_CONVERSATION_ID":
			continue
		}
		env = append(env, entry)
	}
	env = append(env, parentSessionEnvVar+"="+parent, sessionAliasEnvVar+"="+alias)
	if ticket != "" {
		env = append(env, spawnTicketEnvVar+"="+ticket)
	}
	return env
}

func supervisionRequest(ctx context.Context, cred permissionHookCredential, method, path string, payload, result any) error {
	var body io.Reader
	if payload != nil {
		raw, err := json.Marshal(payload)
		if err != nil {
			return err
		}
		body = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, method, strings.TrimRight(cred.BaseURL, "/")+path, body)
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+cred.Token)
	req.Header.Set("Content-Type", "application/json")
	version.SetClientIdentityHeaders(req.Header)
	timeout := 10 * time.Second
	if strings.HasSuffix(path, "/exit") {
		timeout = 25 * time.Second
	}
	resp, err := (&http.Client{Timeout: timeout}).Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close() //nolint:errcheck
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		var message struct {
			Detail string `json:"detail"`
		}
		if err := json.NewDecoder(io.LimitReader(resp.Body, 4096)).Decode(&message); err == nil && message.Detail != "" {
			return &supervisionStatusError{status: resp.StatusCode, detail: message.Detail, err: fmt.Errorf("session supervision: %s (%s)", message.Detail, resp.Status)}
		}
		return &supervisionStatusError{status: resp.StatusCode, err: fmt.Errorf("session supervision %s: API returned %s", method, resp.Status)}
	}
	if result == nil {
		return nil
	}
	return json.NewDecoder(resp.Body).Decode(result)
}

type supervisionNode struct {
	ID         string `json:"id"`
	Root       string `json:"root_session_id"`
	Parent     string `json:"parent_session_id"`
	Spawn      string `json:"spawn_id"`
	Alias      string `json:"alias"`
	State      string `json:"supervision_state"`
	Exited     bool   `json:"exited"`
	Task       string `json:"task"`
	ExitCode   *int   `json:"exit_code"`
	ExitSignal *int   `json:"exit_signal"`
	StopReason string `json:"stop_reason"`
	Outcome    *struct {
		State        string   `json:"state"`
		Summary      string   `json:"summary"`
		Question     string   `json:"question"`
		PullRequests []string `json:"pull_requests"`
	} `json:"outcome"`
}

func fetchSupervisionTree(ctx context.Context, cred permissionHookCredential, root string) ([]supervisionNode, error) {
	if root == "" {
		return nil, fmt.Errorf("no current runtime session; pass a session id")
	}
	var nodes []supervisionNode
	err := supervisionRequest(ctx, cred, http.MethodGet, runtimeSessionsPath+"/"+url.PathEscape(root)+"/tree", nil, &nodes)
	return nodes, err
}

func (node supervisionNode) attention() bool {
	return node.State == "failed" || node.State == "needs_owner" || node.State == "ended_without_outcome" || node.State == "never_started"
}

func printSupervisionNode(out io.Writer, indent string, node supervisionNode) {
	label := firstNonEmptyString(node.Alias, node.ID)
	state := node.State
	if state == "" {
		state = "running"
		if node.Exited {
			state = "ended"
		}
	}
	fmt.Fprintf(out, "%s%s [%s] %s\n", indent, label, state, node.ID) //nolint:errcheck
	if node.ExitSignal != nil {
		fmt.Fprintf(out, "%s  signal %d\n", indent, *node.ExitSignal) //nolint:errcheck
	} else if node.ExitCode != nil && node.Exited {
		fmt.Fprintf(out, "%s  exit %d\n", indent, *node.ExitCode) //nolint:errcheck
	}
	if node.StopReason != "" {
		fmt.Fprintf(out, "%s  %s\n", indent, node.StopReason) //nolint:errcheck
	}
	if node.Outcome != nil {
		for _, line := range append([]string{node.Outcome.Summary, node.Outcome.Question}, node.Outcome.PullRequests...) {
			if line != "" {
				fmt.Fprintf(out, "%s  %s\n", indent, line) //nolint:errcheck
			}
		}
	}
}

func runSessionsTree(cmd *cobra.Command, args []string) error {
	cred, root, err := supervisionSessionAccess()
	if err != nil {
		return err
	}
	if len(args) != 0 {
		root = args[0]
	}
	nodes, err := fetchSupervisionTree(cmd.Context(), cred, root)
	if err != nil {
		return err
	}
	jsonOutput, _ := cmd.Flags().GetBool("json")
	attentionOnly, _ := cmd.Flags().GetBool("attention")
	if attentionOnly {
		byID := make(map[string]supervisionNode, len(nodes))
		for _, node := range nodes {
			byID[node.ID] = node
		}
		included := map[string]bool{root: true}
		for _, node := range nodes {
			if !node.attention() {
				continue
			}
			for id := node.ID; id != "" && !included[id]; id = byID[id].Parent {
				included[id] = true
			}
		}
		filtered := make([]supervisionNode, 0, len(included))
		for _, node := range nodes {
			if included[node.ID] {
				filtered = append(filtered, node)
			}
		}
		nodes = filtered
	}
	if jsonOutput {
		return json.NewEncoder(cmd.OutOrStdout()).Encode(nodes)
	}
	children := make(map[string][]supervisionNode)
	for _, node := range nodes {
		parent := node.Parent
		if node.ID == root {
			parent = ""
		}
		children[parent] = append(children[parent], node)
	}
	visited := make(map[string]bool)
	var printChildren func(string, string)
	printChildren = func(parent, indent string) {
		for _, node := range children[parent] {
			if visited[node.ID] {
				continue
			}
			visited[node.ID] = true
			printSupervisionNode(cmd.OutOrStdout(), indent, node)
			printChildren(node.ID, indent+"  ")
		}
	}
	printChildren("", "")
	return nil
}

func runSessionsComplete(cmd *cobra.Command, _ []string) error {
	target := mustFlagString(cmd, "session")
	ticket := os.Getenv(spawnTicketEnvVar)
	if target == "" && strings.TrimSpace(ticket) == "" {
		return fmt.Errorf("no outcome recorded: this shell is missing %s. "+
			"Ask the parent to run `preloop sessions tree --json` and verify the result and exact spawn_id by parent and task, never alias alone. "+
			"Only if unambiguous, the parent can run `preloop sessions complete --session <spawn_id> --state <state>` with the original summary, question and PR flags", spawnTicketEnvVar)
	}
	var cred permissionHookCredential
	var root string
	var err error
	if target == "" {
		cred, _, err = supervisionOrigin("", "")
	} else {
		cred, root, err = supervisionSessionAccess()
	}
	if err != nil {
		return err
	}
	state := mustFlagString(cmd, "state")
	summary := mustFlagString(cmd, "summary")
	if filename := mustFlagString(cmd, "summary-file"); filename != "" {
		if summary != "" {
			return fmt.Errorf("pass only one of --summary and --summary-file")
		}
		data, err := os.ReadFile(filename)
		if err != nil {
			return err
		}
		summary = strings.TrimSpace(string(data))
	}
	prs, _ := cmd.Flags().GetStringArray("pr")
	if prs == nil {
		prs = []string{}
	}
	payload := map[string]any{
		"state": state, "summary": summary,
		"question": mustFlagString(cmd, "question"), "pull_requests": prs,
	}
	if target == "" {
		payload["ticket"] = ticket
	} else {
		payload["session_id"] = target
		if root != "" {
			payload["parent_session_id"] = root
		}
	}
	return supervisionRequest(cmd.Context(), cred, http.MethodPost, api.RESTPrefix+"/agents/session-outcome", payload, nil)
}

func runSessionsStop(cmd *cobra.Command, args []string) error {
	cred, root, err := supervisionSessionAccess()
	if err != nil {
		return err
	}
	payload := map[string]string{"reason": mustFlagString(cmd, "reason")}
	if root == "" {
		return supervisionRequest(cmd.Context(), cred, http.MethodPost, runtimeSessionsPath+"/"+url.PathEscape(args[0])+"/stop", payload, nil)
	}
	payload["parent_session_id"] = root
	nodes, err := fetchSupervisionTree(cmd.Context(), cred, root)
	if err != nil {
		return err
	}
	var match string
	for _, node := range nodes {
		if node.ID == root || node.Spawn == "" || node.Exited {
			continue
		}
		if node.ID == args[0] || node.Spawn == args[0] {
			match = node.Spawn
			break
		}
		if node.Alias == args[0] {
			if match != "" {
				return fmt.Errorf("alias %q is ambiguous; use a session id", args[0])
			}
			match = node.Spawn
		}
	}
	if match == "" {
		return fmt.Errorf("no live child matches %q", args[0])
	}
	return supervisionRequest(cmd.Context(), cred, http.MethodPost, runtimeSessionsPath+"/"+match+"/stop", payload, nil)
}

func runSessionsWait(cmd *cobra.Command, args []string) error {
	cred, root, err := supervisionSessionAccess()
	if err != nil {
		return err
	}
	if len(args) != 0 {
		root = args[0]
	}
	until := mustFlagString(cmd, "until")
	if until != "attention" && until != "done" {
		return fmt.Errorf("--until must be attention or done")
	}
	timeout, _ := cmd.Flags().GetDuration("timeout")
	children, _ := cmd.Flags().GetBool("children")
	ctx, cancel := context.WithTimeout(cmd.Context(), timeout)
	defer cancel()
	tick := time.NewTicker(3 * time.Second)
	defer tick.Stop()
	for {
		nodes, err := fetchSupervisionTree(ctx, cred, root)
		if ctx.Err() == context.DeadlineExceeded {
			return &exitCodeError{code: 124, message: "Timed out waiting for subsessions"}
		}
		if err != nil {
			return err
		}
		done := true
		var results []supervisionNode
		for _, node := range nodes {
			if node.ID == root || (children && node.Parent != root) {
				continue
			}
			results = append(results, node)
			if until == "attention" && node.attention() {
				printSupervisionNode(cmd.OutOrStdout(), "", node)
				return &exitCodeError{code: 2, message: "Subsession needs attention"}
			}
			done = done && node.Exited
		}
		if done {
			for _, node := range results {
				printSupervisionNode(cmd.OutOrStdout(), "", node)
			}
			return nil
		}
		select {
		case <-ctx.Done():
			if ctx.Err() == context.DeadlineExceeded {
				return &exitCodeError{code: 124, message: "Timed out waiting for subsessions"}
			}
			return ctx.Err()
		case <-tick.C:
		}
	}
}

func init() {
	tree := &cobra.Command{Use: "tree [id]", Short: "Show the subsession tree", Args: cobra.MaximumNArgs(1), RunE: runSessionsTree}
	tree.Flags().Bool("json", false, "Output JSON")
	tree.Flags().Bool("attention", false, "Show only subsessions needing attention and their parents")
	complete := &cobra.Command{Use: "complete", Short: "Declare the current worker's outcome", Args: cobra.NoArgs, RunE: runSessionsComplete}
	complete.Flags().String("state", "", "clean, needs_owner, or failed")
	complete.Flags().String("session", "", "Parent or operator: exact spawn ID (preferred) or child session ID (latest spawn)")
	complete.Flags().String("summary", "", "Outcome summary")
	complete.Flags().String("summary-file", "", "Read the summary from a file")
	complete.Flags().String("question", "", "Decision needed from the owner")
	complete.Flags().StringArray("pr", nil, "Pull request URL (repeatable)")
	_ = complete.MarkFlagRequired("state")
	stop := &cobra.Command{Use: "stop <id|alias>", Short: "Stop a supervised child process group", Args: cobra.ExactArgs(1), RunE: runSessionsStop}
	stop.Flags().String("reason", "", "Reason for the stop")
	wait := &cobra.Command{Use: "wait [id]", Short: "Wait for subsessions to exit or need attention", Args: cobra.MaximumNArgs(1), RunE: runSessionsWait}
	wait.Flags().Bool("children", false, "Wait for direct children only")
	wait.Flags().String("until", "attention", "attention or done")
	wait.Flags().Duration("timeout", 30*time.Minute, "How long to wait")
	sessionsCmd.AddCommand(tree, complete, stop, wait)
}

// supervisionStatusError keeps the HTTP status of a refused supervision call.
type supervisionStatusError struct {
	status int
	detail string
	err    error
}

func (e *supervisionStatusError) Error() string { return e.err.Error() }
func (e *supervisionStatusError) Unwrap() error { return e.err }

// supervisionUnsupported reports a server that predates session supervision:
// it has no spawn routes, so it answers 405, or the router's bare 404. A 404
// with any other detail comes from the route itself and is a real refusal.
func supervisionUnsupported(err error) bool {
	var status *supervisionStatusError
	if !errors.As(err, &status) {
		return false
	}
	return status.status == http.StatusMethodNotAllowed ||
		(status.status == http.StatusNotFound && (status.detail == "" || status.detail == "Not Found"))
}
