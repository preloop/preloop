package cmd

import (
	"encoding/json"
	"fmt"
	"io"
	"net/url"
	"regexp"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/spf13/cobra"
)

func init() {
	modelsCmd.AddCommand(&cobra.Command{
		Use:   "private-review-preflight ALIAS",
		Short: "Check a private Codex route without sending review content (JSON)",
		Long:  "Inspect the gateway route with the same Preloop credential the reviewer will use. Check the returned policy before approving a pin. This does not start a review, change a profile, verify provider retention or isolate local hooks.",
		Args:  cobra.ExactArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := api.NewClient(FlagToken, FlagURL)
			if err != nil {
				return err
			}
			return privateReviewPreflight(client, cmd.OutOrStdout(), args[0])
		},
	})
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
	Summaries           *bool  `json:"automatic_summaries"`
	ZDRVerified         *bool  `json:"zdr_verified"`
	Pin                 string `json:"pin"`
}

func privateReviewPreflight(client *api.Client, w io.Writer, alias string) error {
	var facts privateReviewFacts
	if err := client.Get("/openai/v1/private-review?model="+url.QueryEscape(alias), &facts); err != nil {
		return err
	}
	if facts.Alias != alias || alias == "" || facts.Model == "" || facts.Provider != "openai-codex" ||
		facts.Endpoint != "https://chatgpt.com/backend-api/codex/responses" ||
		!regexp.MustCompile("^cred-[a-f0-9]{20}$").MatchString(facts.CredentialReference) ||
		!regexp.MustCompile("^[a-f0-9]{64}$").MatchString(facts.Pin) {
		return fmt.Errorf("incomplete or unsupported private review route")
	}
	for _, v := range []*bool{facts.Store, facts.Tools, facts.Fallback, facts.Previews, facts.Summaries, facts.ZDRVerified} {
		if v == nil || *v {
			return fmt.Errorf("unknown or unsupported private review policy")
		}
	}
	return json.NewEncoder(w).Encode(facts)
}
