package cmd

import (
	"bufio"
	"crypto/pbkdf2"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
)

// seatPreference persists the decision without storing the member's email.
type seatPreference struct {
	Choice          string `json:"choice"`
	LocalIdentity   string `json:"local_identity"`
	ComparisonScope string `json:"comparison_scope"`
	ModelID         string `json:"model_id,omitempty"`
}

// A request compares public labels in the namespace of one login. These
// short-lived headers never serve as credentials or as persistent identifiers.
func seatDigest(loginID, value string) string {
	return hmacHex(loginID, "preloop-seat-compare:v1:"+value)
}

// Persist only a stretched, enrollment-scoped fingerprint of the device labels.
// Keep the original scope across re-onboarding even if the primary row changes.
func localSeatIdentity(scope, provider, email, account string) (string, error) {
	key, err := pbkdf2.Key(sha256.New, provider+"\x00"+email+"\x00"+account, []byte("preloop-seat-choice:v1:"+scope), 600000, 32)
	return hex.EncodeToString(key), err
}

func maskedSeatEmail(email string) string {
	local, domain, ok := strings.Cut(email, "@")
	if !ok || local == "" || domain == "" || strings.Contains(domain, "@") {
		return ""
	}
	return string([]rune(local)[0]) + "***@" + domain
}

func (u *managedGatewayUpstream) ownSeat() bool {
	return u != nil && u.seatPreference != nil && u.seatPreference.Choice == "own" && u.storedLoginID == ""
}

func (u *managedGatewayUpstream) seatChoice() *seatPreference {
	if u == nil {
		return nil
	}
	return u.seatPreference
}

// planGatewayCustody compares the login before deciding whether to discard the
// local bundle. Model selection and credential custody use the same inventory.
func planGatewayCustody(client *api.Client, agent AgentConfig, u *managedGatewayUpstream, opts managedEnrollmentOptions, input *bufio.Reader, output io.Writer) (*managedGatewayUpstream, error) {
	if u == nil || client == nil || u.BuiltInModel != nil {
		return u, nil
	}
	native := isClaudeCodeAgent(agent) || isCodexCLIAgent(agent)
	if !u.CanRouteThroughGateway() && !(native && upstreamEligibleForServerCredentialReuse(agent, u)) {
		return u, nil
	}
	var models []aiModelResponse
	if err := client.Get(api.RESTPrefix+"/ai-models", &models); err != nil {
		if native && u.IdentityHint != nil && client.IsAuthenticated() {
			return nil, errors.New("could not list account models to compare subscription seats")
		}
		return u, nil
	}
	target := findReusableManagedGatewayAIModel(models, u, agent)
	if target == nil {
		return u, nil
	}
	if native && target.CredentialsSecretID != "" && isOAuthCredentialType(target.CredentialType) &&
		(u.CredentialType == target.CredentialType || (u.CredentialType == "" && !u.CanRouteThroughGateway())) {
		if err := planSubscriptionSeat(client, agent, u, target, opts, input, output); err != nil {
			return nil, err
		}
	}
	return preferExistingGatewayCustody(target, agent, u), nil
}

// A managed config can already point at Preloop while the native credential
// remains in its original store. Read it only for its own provider endpoint.
func planSubscriptionSeat(client *api.Client, agent AgentConfig, u *managedGatewayUpstream, target *aiModelResponse, opts managedEnrollmentOptions, input *bufio.Reader, output io.Writer) error {
	local := *u
	if len(local.CredentialPayload) == 0 && !opts.NoCredentialImport {
		switch {
		case isClaudeCodeAgent(agent) && target.CredentialType == anthropicClaudeCodeOAuthCredentialType && isClaudeSetupTokenEndpoint(target.APIEndpoint):
			if c, _ := resolveClaudeOAuthCredential(); c != nil && c.ready(timeNowUTC().UnixMilli()) {
				local.IdentityHint = c.identityHint()
				local.CredentialType = target.CredentialType
				local.SourceAgent = "claude_code"
				local.CredentialSource = c.Source
				local.CredentialPayload = c.gatewayPayload()
			}
		case isCodexCLIAgent(agent) && target.CredentialType == "oauth_openai_codex" && normalizeCodexManagedEndpoint(target.APIEndpoint) == normalizeCodexManagedEndpoint(""):
			if c, _ := resolveCodexOAuthCredential(); c != nil {
				local.IdentityHint = c.identityHint()
				local.CredentialType = target.CredentialType
				local.SourceAgent = "codex"
				local.CredentialPayload = c.Payload()
			}
		}
	}
	var prev *seatPreference
	if state, err := loadLocalEnrollmentState(agent); err == nil {
		prev = state.SubscriptionSeat
	}
	interactive := !opts.DryRun && !opts.AutoApprove && !nonInteractiveAutoConfirm() && stdinIsTerminal()
	if err := chooseSubscriptionSeat(client, &local, target, prev, opts.StoredLogin, interactive, input, output); err != nil {
		return err
	}
	if local.seatPreference != nil {
		*u = local
	} else {
		u.seatLine = local.seatLine
	}
	return nil
}

func (u *managedGatewayUpstream) pinStoredSubscriptionLogin(key string) {
	u.storedLoginID = key
	u.CredentialPayload = nil
	u.APIKey = ""
	u.SourceAgent = "account-ai-model"
	u.AllowServerCredentialReuse = true
	u.localCredentialSuperseded = true
}

func chooseSubscriptionSeat(client *api.Client, u *managedGatewayUpstream, target *aiModelResponse, prior *seatPreference, stored, interactive bool, input *bufio.Reader, out io.Writer) error {
	unknown := func() error {
		u.seatLine = "The subscription seat could not be compared."
		// A locked keychain cannot revoke consent to keep two native grants
		// separate. Carry the explicit choice only for its previously bound row.
		if prior != nil && prior.Choice == "stored" && prior.ModelID == target.ID {
			if oauthCredentialStatusIsError(target) {
				return errors.New("the selected stored login needs to be renewed")
			}
			u.pinStoredSubscriptionLogin(target.CredentialsSecretID)
			u.seatPreference = prior
		}
		return nil
	}
	if u.IdentityHint == nil || len(u.CredentialPayload) == 0 {
		return unknown()
	}
	email := strings.ToLower(deviceLabel(u.IdentityHint.Email))
	localLabel := maskedSeatEmail(email)
	if localLabel == "" {
		return unknown()
	}
	key := target.CredentialsSecretID
	account := lookupString(u.CredentialPayload, "account_id")
	if u.CredentialType == anthropicClaudeCodeOAuthCredentialType {
		account = lookupString(readClaudeOAuthAccount(), "organizationUuid")
	}
	headers := map[string]string{"X-Preloop-Seat-Email": seatDigest(key, email)}
	if account != "" {
		headers["X-Preloop-Seat-Account"] = seatDigest(key, account)
	}
	var result struct {
		Email   string `json:"masked_email"`
		Label   string `json:"subscription_label"`
		Matches *bool  `json:"matches_local"`
	}
	err := client.GetWithHeaders(api.RESTPrefix+"/account/subscriptions/logins/"+url.PathEscape(key)+"/identity", headers, &result)
	var apiErr *api.APIError
	if errors.As(err, &apiErr) && apiErr.StatusCode == http.StatusNotFound {
		return unknown()
	}
	if err != nil {
		return errors.New("could not read the stored subscription seat for onboarding")
	}
	label := deviceLabel(result.Email)
	if result.Matches == nil || label == "" {
		return unknown()
	}
	if plan := deviceLabel(result.Label); plan != "" {
		label += " (" + plan + ")"
	}
	scope := key
	if prior != nil && prior.ComparisonScope != "" {
		scope = prior.ComparisonScope
	}
	identity, err := localSeatIdentity(scope, u.CredentialType, email, account)
	if err != nil {
		return errors.New("could not fingerprint the local subscription identity")
	}
	choice := "same"
	if !*result.Matches {
		choice = "own"
		ownLine := "Use this machine's own login (seat " + localLabel + ")"
		storedLine := "Use the account's stored login (seat " + label + ")"
		switch {
		case stored:
			choice = "stored"
		case prior != nil && prior.LocalIdentity == identity && (prior.Choice == "own" || prior.Choice == "stored"):
			choice = prior.Choice
		case interactive:
			fmt.Fprintf(out, "  1. %s\n  2. %s\n", ownLine, storedLine)
			for {
				answer, err := promptForTextInput(input, out, "Choose a subscription login [1]: ")
				if err != nil {
					return errors.New("could not read the subscription login choice")
				}
				if answer == "2" {
					choice = "stored"
					break
				}
				if answer == "" || answer == "1" {
					break
				}
			}
		}
		u.seatLine = "This machine is signed in to " + localLabel + ". The stored login is " + label + ". "
	}
	if choice == "own" {
		if oauthCredentialPayloadExpired(u.CredentialPayload) {
			return errors.New("this machine’s subscription login expired; renew it before onboarding or select --stored-login")
		}
		u.seatLine += "Uses this machine's own login."
		u.AllowServerCredentialReuse = false
	} else {
		if oauthCredentialStatusIsError(target) {
			if choice == "stored" {
				return errors.New("the selected stored login needs to be renewed")
			}
			// A matching native grant can repair this account's failed login as usual.
			return nil
		}
		u.seatLine += "Uses the stored login for " + label + "."
		u.pinStoredSubscriptionLogin(key)
	}
	u.seatPreference = &seatPreference{Choice: choice, LocalIdentity: identity, ComparisonScope: scope}
	return nil
}

func modelsForMachineSeat(rows []aiModelResponse, u *managedGatewayUpstream, agent *managedAgentSummary) []aiModelResponse {
	if !u.ownSeat() && u.storedLoginID == "" {
		return rows
	}
	scoped := make([]aiModelResponse, 0)
	for _, row := range rows {
		if u.storedLoginID != "" {
			if row.CredentialsSecretID == u.storedLoginID {
				scoped = append(scoped, row)
			}
		} else if agent != nil && row.MetaData["managed_agent_id"] == agent.ID && row.MetaData["machine_seat_identity"] == u.seatPreference.LocalIdentity {
			scoped = append(scoped, row)
		}
	}
	return scoped
}
