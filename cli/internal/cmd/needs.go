package cmd

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"text/tabwriter"
	"time"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/askbridge"
)

const (
	agentItemsPath       = api.RESTPrefix + "/agents/items"
	needsCountCacheTTL   = 60 * time.Second
	needsCountHTTPBudget = 2 * time.Second
)

var needsCmd = &cobra.Command{
	Use:   "needs",
	Short: "Questions agents asked you that are open or answered but not picked up",
	Long: `Lists the human items ("Needs you") for this user: questions still open and
answers no session has picked up yet. By default only items from the current
repository are shown; --all shows every repository.

--count prints a short status line segment from a local cache refreshed at
most once a minute, so it is safe to call from a status line.`,
	Args: cobra.NoArgs,
	RunE: runNeeds,
}

var needsAckCmd = &cobra.Command{
	Use:   "ack <id>",
	Short: "Mark an answered item as picked up",
	Args:  cobra.ExactArgs(1),
	RunE:  runNeedsAck,
}

var answerCmd = &cobra.Command{
	Use:   "answer <id> <letter or text> [<id> <letter or text>...]",
	Short: "Answer one or more open questions as yourself",
	Long: `Answers open questions with your logged-in credential through the normal
decision endpoints. Give a letter (a, b, ...) to pick that option, or any other
text as a free-text answer. Several id/answer pairs can be given at once.`,
	Args: func(_ *cobra.Command, args []string) error {
		if len(args) < 2 || len(args)%2 != 0 {
			return fmt.Errorf("give one or more <id> <answer> pairs")
		}
		return nil
	},
	RunE: runAnswer,
}

func init() {
	needsCmd.Flags().String("repo", "", "repository key to filter by (default: the current repository)")
	needsCmd.Flags().Bool("all", false, "show items from every repository")
	needsCmd.Flags().Bool("count", false, "print a short status line segment (cached for 60s)")
	needsCmd.Flags().Bool("expire", false, "apply defaults and holds to past-due items and print them")
	needsCmd.AddCommand(needsAckCmd)
	rootCmd.AddCommand(needsCmd)
	rootCmd.AddCommand(answerCmd)
}

// needsBackend is the agent-credential HTTP client for /agents/items.
var needsBackend = func() (*askbridge.HTTPBackend, error) {
	cred, err := resolvePermissionHookCredential(permissionSourceClaudeCode)
	if err != nil || strings.TrimSpace(cred.Token) == "" {
		return nil, fmt.Errorf("no agent credential on this machine; run `preloop agents onboard --approvals` first")
	}
	return &askbridge.HTTPBackend{BaseURL: cred.BaseURL, Token: cred.Token}, nil
}

// currentRepoKey is the key of the repository the command runs in: its
// remote, or the local key of a work tree that has none. It is the key the
// backend derives from the repository the bridge and the hooks send.
var currentRepoKey = func() string {
	cwd, err := os.Getwd()
	if err != nil {
		return ""
	}
	return resolveRepositoryIdentity(cwd).repoKey()
}

func listItems(ctx context.Context, b *askbridge.HTTPBackend, repoKey string) ([]askbridge.ItemState, error) {
	path := agentItemsPath
	if repoKey != "" {
		path += "?repo_key=" + url.QueryEscape(repoKey)
	}
	var out struct {
		Items []askbridge.ItemState `json:"items"`
	}
	if err := b.JSON(ctx, "GET", path, nil, &out); err != nil {
		return nil, err
	}
	return out.Items, nil
}

func runNeeds(cmd *cobra.Command, _ []string) error {
	out := cmd.OutOrStdout()
	count, _ := cmd.Flags().GetBool("count")
	if count {
		writeNeedsCount(out, time.Now())
		return nil
	}
	b, err := needsBackend()
	if err != nil {
		return err
	}
	ctx := context.Background()
	if expire, _ := cmd.Flags().GetBool("expire"); expire {
		var res struct {
			Defaulted []string `json:"defaulted"`
			Held      []string `json:"held"`
			Overdue   []string `json:"overdue"`
		}
		if err := b.JSON(ctx, "POST", agentItemsPath+"/expire", map[string]any{}, &res); err != nil {
			return fmt.Errorf("expire: %w", err)
		}
		printIDList(out, "Defaulted", res.Defaulted)
		printIDList(out, "Held", res.Held)
		printIDList(out, "Overdue", res.Overdue)
		return nil
	}
	repoKey, _ := cmd.Flags().GetString("repo")
	all, _ := cmd.Flags().GetBool("all")
	if !all && repoKey == "" {
		repoKey = currentRepoKey()
	}
	if all {
		repoKey = ""
	}
	items, err := listItems(ctx, b, repoKey)
	if err != nil {
		return fmt.Errorf("list items: %w", err)
	}
	renderNeeds(out, items, repoKey)
	return nil
}

func printIDList(out io.Writer, label string, ids []string) {
	if len(ids) == 0 {
		fmt.Fprintf(out, "%s: none\n", label) //nolint:errcheck
		return
	}
	fmt.Fprintf(out, "%s (%d):\n", label, len(ids)) //nolint:errcheck
	for _, id := range ids {
		fmt.Fprintf(out, "  %s\n", id) //nolint:errcheck
	}
}

func renderNeeds(out io.Writer, items []askbridge.ItemState, repoKey string) {
	if len(items) == 0 {
		if repoKey != "" {
			fmt.Fprintf(out, "Nothing needs you in %s. Use --all for every repository.\n", repoKey) //nolint:errcheck
		} else {
			fmt.Fprintln(out, "Nothing needs you.") //nolint:errcheck
		}
		return
	}
	tw := tabwriter.NewWriter(out, 0, 2, 2, ' ', 0)
	fmt.Fprintln(tw, "ID\tSTATUS\tURGENCY\tDUE\tQUESTION") //nolint:errcheck
	for _, it := range items {
		status := it.Status
		switch {
		case it.Answered():
			status = "answered"
		case it.Declined():
			status = "declined"
		}
		urgency := it.EffectiveUrgency
		if urgency == "" {
			urgency = it.Urgency
		}
		fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%s\n", it.ID, status, dash(strings.TrimSpace(urgency)), dash(shortDate(it.DueAt)), clip(it.Question, 60)) //nolint:errcheck
		for i, opt := range it.Options {
			fmt.Fprintf(tw, "\t\t\t\t  %c) %s\n", 'a'+i, clip(opt, 56)) //nolint:errcheck
		}
		if it.Answered() {
			fmt.Fprintf(tw, "\t\t\t\t  answer: %s\n", clip(it.AnswerText(), 56)) //nolint:errcheck
		}
	}
	_ = tw.Flush()
	fmt.Fprintln(out, "\nAnswer with: preloop answer <id> <letter or text>") //nolint:errcheck
}

func shortDate(s string) string {
	if t, err := time.Parse(time.RFC3339Nano, s); err == nil {
		return t.Local().Format("Jan 2 15:04")
	}
	return s
}

func clip(s string, n int) string {
	s = strings.Join(strings.Fields(s), " ")
	if len([]rune(s)) <= n {
		return s
	}
	return truncateRunes(s, n-1) + "…"
}

// --- --count ---------------------------------------------------------------

type needsCountCache struct {
	FetchedAt time.Time `json:"fetched_at"`
	Open      int       `json:"open"`
	Answered  int       `json:"answered"`
	OK        bool      `json:"ok"`
}

var needsCountCachePath = func() string {
	home, err := os.UserHomeDir()
	if err != nil {
		return ""
	}
	return filepath.Join(home, ".preloop", "needs-count.json")
}

func readNeedsCountCache(path string) (needsCountCache, bool) {
	var c needsCountCache
	raw, err := os.ReadFile(path)
	if err != nil || json.Unmarshal(raw, &c) != nil {
		return needsCountCache{}, false
	}
	return c, true
}

// writeNeedsCount prints the segment, refreshing the cache at most once per
// needsCountCacheTTL. A failed refresh still stamps the cache so a broken
// network does not turn every status line render into an API call.
func writeNeedsCount(out io.Writer, now time.Time) {
	path := needsCountCachePath()
	cache, ok := readNeedsCountCache(path)
	if !ok || now.Sub(cache.FetchedAt) >= needsCountCacheTTL || now.Before(cache.FetchedAt) {
		fresh := needsCountCache{FetchedAt: now, Open: cache.Open, Answered: cache.Answered}
		if b, err := needsBackend(); err == nil {
			ctx, cancel := context.WithTimeout(context.Background(), needsCountHTTPBudget)
			items, err := listItems(ctx, b, "")
			cancel()
			if err == nil {
				fresh.Open, fresh.Answered, fresh.OK = 0, 0, true
				for _, it := range items {
					if it.Decided() {
						fresh.Answered++
					} else {
						fresh.Open++
					}
				}
			}
		}
		cache = fresh
		if path != "" {
			if raw, err := json.Marshal(cache); err == nil {
				_ = os.MkdirAll(filepath.Dir(path), 0o700)
				_ = os.WriteFile(path, raw, 0o600)
			}
		}
	}
	fmt.Fprint(out, needsCountSegment(cache)) //nolint:errcheck
}

func needsCountSegment(c needsCountCache) string {
	parts := []string{}
	if c.Open > 0 {
		parts = append(parts, fmt.Sprintf("%d need you", c.Open))
	}
	if c.Answered > 0 {
		parts = append(parts, fmt.Sprintf("%d answered", c.Answered))
	}
	if len(parts) == 0 {
		return ""
	}
	return "⚑ " + strings.Join(parts, " · ")
}

// --- ack / answer ----------------------------------------------------------

func runNeedsAck(cmd *cobra.Command, args []string) error {
	b, err := needsBackend()
	if err != nil {
		return err
	}
	if err := b.Ack(context.Background(), args[0]); err != nil {
		return fmt.Errorf("ack %s: %w", args[0], err)
	}
	fmt.Fprintf(cmd.OutOrStdout(), "Picked up %s.\n", args[0]) //nolint:errcheck
	return nil
}

// answerDecisionBody maps a letter to the item's option, else free text.
func answerDecisionBody(answer string, options []string) map[string]any {
	trimmed := strings.TrimSpace(answer)
	if len(trimmed) == 1 && len(options) > 0 {
		idx := int(strings.ToLower(trimmed)[0]) - 'a'
		if idx >= 0 && idx < len(options) {
			return map[string]any{"approved": true, "selected_option": options[idx]}
		}
	}
	for _, opt := range options {
		if opt == trimmed {
			return map[string]any{"approved": true, "selected_option": opt}
		}
	}
	return map[string]any{"approved": true, "answer_text": answer}
}

func runAnswer(cmd *cobra.Command, args []string) error {
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to create API client: %w", err)
	}
	if !client.IsAuthenticated() {
		return fmt.Errorf("not authenticated - run 'preloop login' first")
	}
	return answerPairs(cmd.OutOrStdout(), client, args)
}

type decisionClient interface {
	Get(path string, result interface{}) error
	Post(path string, body, result interface{}) error
}

func answerPairs(out io.Writer, client decisionClient, args []string) error {
	failed := 0
	for i := 0; i+1 < len(args); i += 2 {
		id, answer := strings.TrimSpace(args[i]), args[i+1]
		base := approvalRequestsPath + "/" + url.PathEscape(id)
		var req struct {
			ToolArgs   map[string]any `json:"tool_args"`
			IsQuestion *bool          `json:"is_question"`
		}
		if err := client.Get(base, &req); err != nil {
			fmt.Fprintf(out, "✗ %s: %v\n", id, err) //nolint:errcheck
			failed++
			continue
		}
		// An answer approves the request, so a call must not take one.
		if req.IsQuestion != nil && !*req.IsQuestion {
			fmt.Fprintf(out, "✗ %s: this is a call to approve, not a question; decide it in Preloop\n", id) //nolint:errcheck
			failed++
			continue
		}
		if _, isForm := req.ToolArgs["input_schema"]; isForm {
			fmt.Fprintf(out, "✗ %s: this question has a form; answer it in Preloop\n", id) //nolint:errcheck
			failed++
			continue
		}
		var options []string
		if list, ok := req.ToolArgs["options"].([]any); ok {
			for _, o := range list {
				if s, ok := o.(string); ok {
					options = append(options, s)
				}
			}
		}
		body := answerDecisionBody(answer, options)
		if err := client.Post(base+"/decide", body, nil); err != nil {
			fmt.Fprintf(out, "✗ %s: %v\n", id, err) //nolint:errcheck
			failed++
			continue
		}
		shown := answer
		if opt, ok := body["selected_option"].(string); ok {
			shown = opt
		}
		fmt.Fprintf(out, "✓ %s answered: %s\n", id, clip(shown, 60)) //nolint:errcheck
	}
	if failed > 0 {
		return fmt.Errorf("%d of %d answers failed", failed, len(args)/2)
	}
	return nil
}
