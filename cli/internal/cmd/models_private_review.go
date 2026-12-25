package cmd

import (
	"context"
	"encoding/json"
	"fmt"
	"net/url"
	"os"
	"os/signal"
	"regexp"
	"syscall"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/spf13/cobra"
)

func init() {
	modelsCmd.AddCommand(newPrivateReviewCommand(true), newPrivateReviewCommand(false))
}

func newPrivateReviewCommand(preflight bool) *cobra.Command {
	cmd := &cobra.Command{
		Use:   "private-review ALIAS --pin PIN",
		Short: "Review stdin once through a pinned private route after Preloop approval",
		Long:  "Read up to 1 MiB of UTF-8 text from stdin. Ask Preloop for approval using the route and input digest. Submit only after explicit approval and print the review to stdout. Requires a managed Codex credential. Does not launch Codex, execute tools or isolate a native client.",
		Args:  cobra.ExactArgs(1),
		// No update prompts, telemetry or token refresh in either command.
		PersistentPreRunE: func(cmd *cobra.Command, args []string) error {
			silenceUsageForRuntimeErrors(cmd)
			initializeCommandSelection(cmd)
			return nil
		},
	}
	var file, pin string
	var timeout time.Duration
	cmd.Flags().StringVar(&file, "credential-file", "", "absolute path to an existing private Codex permission_hook.json")
	if preflight {
		cmd.Use = "private-review-preflight ALIAS"
		cmd.Short = "Check a private Codex route without sending review content (JSON)"
		cmd.Long = "Inspect the gateway route with the same Preloop credential the reviewer will use. Check the returned policy before approving a pin. This does not start a review, change a profile, verify provider retention or isolate local hooks."
		timeout = time.Minute
	} else {
		cmd.Flags().StringVar(&pin, "pin", "", "approved private-review-preflight pin (required)")
		cmd.Flags().DurationVar(&timeout, "timeout", 15*time.Minute, "total input, approval and review deadline")
	}
	cmd.RunE = func(cmd *cobra.Command, args []string) error {
		if timeout <= 0 || timeout > 24*time.Hour || (!preflight && !reviewPinPattern.MatchString(pin)) {
			return fmt.Errorf("provide the exact --pin from private-review-preflight and a positive timeout up to 24h")
		}
		ctx, stop := signal.NotifyContext(cmd.Context(), os.Interrupt, syscall.SIGTERM)
		defer stop()
		ctx, cancel := context.WithTimeout(ctx, timeout)
		defer cancel()
		client, err := reviewCredential(cmd, file)
		if err != nil {
			return err
		}
		facts, err := checkPrivateRoute(ctx, client, args[0])
		if err != nil {
			return err
		}
		if preflight {
			return json.NewEncoder(cmd.OutOrStdout()).Encode(facts)
		}
		if facts.OperatorNotes == nil || *facts.OperatorNotes {
			return fmt.Errorf("private review needs a gateway confirming operator_notes is false; upgrade Preloop and run preflight again")
		}
		if facts.Pin != pin {
			return fmt.Errorf("private review binding changed; check the route again")
		}
		return submitPrivateReview(ctx, client, facts, cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr())
	}
	return cmd
}

var reviewPinPattern = regexp.MustCompile("^[a-f0-9]{64}$")

func reviewCredential(cmd *cobra.Command, file string) (*api.Client, error) {
	if os.Getenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED") == "1" {
		return nil, fmt.Errorf("private review cannot replace a required flow credential")
	}
	if cmd.Flags().Changed("credential-file") {
		for _, name := range []string{"token", "url", "profile", "account", "config"} {
			if cmd.Flags().Changed(name) {
				return nil, fmt.Errorf("--credential-file cannot be combined with --%s", name)
			}
		}
		route, err := pinnedPermissionRoute(file, permissionSourceCodexCLI)
		if err != nil {
			return nil, err
		}
		return api.NewClientWithToken(route.pinned.BaseURL, route.pinned.Token), nil
	}
	return api.NewClient(FlagToken, FlagURL)
}

// An omitted control is unknown. A zero-value bool would report it as off.
type privateReviewFacts struct {
	Alias               string `json:"alias"`
	Provider            string `json:"provider"`
	Model               string `json:"model"`
	Endpoint            string `json:"endpoint"`
	CredentialReference string `json:"credential_reference"`
	Store               *bool  `json:"store"`
	Tools               *bool  `json:"tools"`
	Fallback            *bool  `json:"fallback"`
	Previews            *bool  `json:"gateway_content_previews"`
	OperatorNotes       *bool  `json:"operator_notes"`
	Summaries           *bool  `json:"automatic_summaries"`
	ZDRVerified         *bool  `json:"zdr_verified"`
	Pin                 string `json:"pin"`
}

func checkPrivateRoute(ctx context.Context, client *api.Client, alias string) (privateReviewFacts, error) {
	var facts privateReviewFacts
	if _, err := privateExchange(ctx, client, "/openai/v1/private-review?model="+url.QueryEscape(alias), "", nil, &facts); err != nil {
		return facts, fmt.Errorf("private review preflight: %w", err)
	}
	if facts.Alias != alias || alias == "" || facts.Model == "" || facts.Provider != "openai-codex" ||
		facts.Endpoint != "https://chatgpt.com/backend-api/codex/responses" ||
		!regexp.MustCompile("^cred-[a-f0-9]{20}$").MatchString(facts.CredentialReference) ||
		!reviewPinPattern.MatchString(facts.Pin) {
		return facts, fmt.Errorf("incomplete or unsupported private review route")
	}
	for _, v := range []*bool{facts.Store, facts.Tools, facts.Fallback, facts.Previews, facts.Summaries, facts.ZDRVerified} {
		if v == nil || *v {
			return facts, fmt.Errorf("unknown or unsupported private review policy")
		}
	}
	return facts, nil
}
