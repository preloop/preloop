package cmd

import (
	"bufio"
	"context"
	"crypto/rand"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"html"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"text/tabwriter"
	"time"

	"github.com/spf13/cobra"
	"golang.org/x/term"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/config"
	"github.com/preloop/preloop/cli/internal/telemetry"
	"github.com/preloop/preloop/cli/internal/version"
)

const (
	// OAuth paths
	authorizePath = "/oauth/authorize"
	tokenPath     = "/oauth/token"
	revokePath    = "/oauth/revoke"
	userInfoPath  = api.RESTPrefix + "/users/me"
	// authUserInfoPath is served by OSS and EE. userInfoPath is EE-only
	// (rbac plugin) but carries name and organization.
	authUserInfoPath = api.RESTPrefix + "/auth/users/me"

	cliOAuthClientID       = "cli"
	manualOAuthRedirectURI = "urn:ietf:wg:oauth:2.0:oob"
)

var errLoopbackCallbackUnavailable = errors.New("loopback callback unavailable")

// TokenResponse represents the OAuth token response.
type TokenResponse struct {
	AccessToken  string `json:"access_token"`
	RefreshToken string `json:"refresh_token"`
	ExpiresIn    int    `json:"expires_in"`
	TokenType    string `json:"token_type"`
}

// UserInfo represents the authenticated user's information.
type UserInfo struct {
	ID           string `json:"id"`
	PersonID     string `json:"person_id,omitempty"`
	AccountID    string `json:"account_id,omitempty"`
	Email        string `json:"email"`
	Name         string `json:"name"`
	Organization string `json:"organization"`
	// RunnerPolicy is the account runner install policy. Nil when the
	// server omits the field. Callers treat nil as optional.
	RunnerPolicy *runnerPolicy `json:"runner_policy,omitempty"`
	// FullName and Username come from the OSS auth route, which has no
	// name field.
	FullName string `json:"full_name,omitempty"`
	Username string `json:"username,omitempty"`
}

// fetchUserInfo reads the caller's profile from /api/v1/auth/users/me,
// which OSS and EE both serve and which carries runner_policy. The EE-only
// /api/v1/users/me is then read best effort to fill name and organization;
// its errors are ignored so it can never hide the runner policy.
func fetchUserInfo(client *api.Client, info *UserInfo) error {
	*info = UserInfo{}
	if err := client.Get(authUserInfoPath, info); err != nil {
		return err
	}
	var extra UserInfo
	if err := client.Get(userInfoPath, &extra); err == nil {
		if extra.Name != "" {
			info.Name = extra.Name
		}
		if extra.Organization != "" {
			info.Organization = extra.Organization
		}
	}
	if info.Name == "" {
		info.Name = info.FullName
	}
	if info.Name == "" {
		info.Name = info.Username
	}
	return nil
}

// authCmd represents the auth command group.
var authCmd = &cobra.Command{
	Use:   "auth",
	Short: "Manage authentication",
	Long:  `Manage authentication with your Preloop account.`,
}

// authLoginCmd represents the auth login command.
var authLoginCmd = &cobra.Command{
	Use:   "login",
	Short: "Authenticate with Preloop",
	Long: `Authenticate with your Preloop account.

With --token: saves the provided API token directly (no server required).
Without --token: starts OAuth authentication. The CLI automatically uses a
loopback callback on local machines and a copy/paste flow on SSH or headless hosts.

After a successful interactive login the CLI can install a Preloop runner
on this machine. The default answer is no. Skip that step with --no-runner
or PRELOOP_NO_RUNNER=1. Headless login, --token, and PRELOOP_TOKEN never
install a runner. Run it later with 'preloop runner setup'.

Examples:
  preloop login --token <your-token>
  preloop login --token <your-token> --url http://localhost:8000
  PRELOOP_URL=https://review.preloop.ai preloop login --headless
  preloop login
  preloop login --headless
  preloop login --no-runner`,
	RunE: runAuthLogin,
}

// loginCmd is a root-level alias for auth login.
var loginCmd = &cobra.Command{
	Use:   "login",
	Short: "Authenticate with Preloop",
	Long:  authLoginCmd.Long,
	RunE:  runAuthLogin,
}

// signupCmd opens the OAuth flow but lands the browser on the signup page so
// the user can create an account first. Once the account is created and the
// user is logged in, the existing OAuth consent flow takes over and finishes
// authenticating the CLI - the same loopback (or copy/paste) callback as
// 'preloop login'.
var signupCmd = &cobra.Command{
	Use:   "signup",
	Short: "Create a Preloop account and authenticate the CLI",
	Long: `Open the Preloop sign-up page in a browser and authenticate this CLI.

This is the same end-to-end OAuth flow as 'preloop login', except that the
browser is sent directly to the sign-up page instead of the sign-in page.
After the user creates their account (or signs in if they already have one),
the OAuth authorization page completes the CLI login automatically.

Examples:
  preloop signup
  PRELOOP_URL=https://review.preloop.ai preloop signup`,
	RunE: runAuthSignup,
}

// authSignupCmd is the 'preloop auth signup' subcommand alias for symmetry
// with 'preloop auth login'.
var authSignupCmd = &cobra.Command{
	Use:   "signup",
	Short: signupCmd.Short,
	Long:  signupCmd.Long,
	RunE:  runAuthSignup,
}

// authLogoutCmd represents the auth logout command.
var authLogoutCmd = &cobra.Command{
	Use:   "logout",
	Short: "Log out of Preloop",
	Long: `Log out of your Preloop account and remove stored credentials.

By default this revokes this machine's login on the server and clears it
locally; other logins stay signed in. Use --all to revoke every CLI and
console session for this user.`,
	RunE: runAuthLogout,
}

// authSessionsCmd groups the per-login CLI session commands.
var authSessionsCmd = &cobra.Command{
	Use:   "sessions",
	Short: "List or revoke CLI logins",
	Long: `List or revoke the CLI logins of your Preloop account.

Each 'preloop auth login' creates one session. Revoking a session stops its
access and refresh tokens on their next use; other sessions are unaffected.`,
}

var authSessionsListCmd = &cobra.Command{
	Use:   "list",
	Short: "List active CLI logins",
	Args:  cobra.NoArgs,
	RunE:  runAuthSessionsList,
}

var authSessionsRevokeCmd = &cobra.Command{
	Use:   "revoke <session-id>",
	Short: "Revoke one CLI login",
	Args:  cobra.ExactArgs(1),
	RunE:  runAuthSessionsRevoke,
}

// authStatusCmd represents the auth status command.
var authStatusCmd = &cobra.Command{
	Use:   "status",
	Short: "Show authentication status",
	Long:  `Show the current authentication status and logged-in user.`,
	RunE:  runAuthStatus,
}

// authTokenCmd represents the auth token command.
var authTokenCmd = &cobra.Command{
	Use:   "token",
	Short: "Print current access token",
	Long: `Print the current access token for use in scripts and automation.

This command outputs only the token with no additional formatting,
making it suitable for use in shell scripts or as input to other commands.

Examples:
  # Use token in a curl command
  curl -H "Authorization: Bearer $(preloop auth token)" http://localhost:8000/api/v1/users/me

  # Export as environment variable
  export PRELOOP_TOKEN=$(preloop auth token)`,
	RunE: runAuthToken,
}

var (
	loginToken    string
	loginHeadless bool
	loginLoopback bool
	loginCode     string
	loginForce    bool
	loginNoRunner bool
	// signupRequested tracks whether the current OAuth login flow was
	// initiated via 'preloop signup'. When true, the browser is sent to the
	// sign-up page first instead of the sign-in page.
	signupRequested bool
	// logoutAll asks the server to bump this user's auth generation so
	// every CLI and console JWT session is revoked, then clears local
	// credentials.
	logoutAll bool
)

func init() {
	authCmd.AddCommand(authLoginCmd)
	authCmd.AddCommand(authSignupCmd)
	authCmd.AddCommand(authLogoutCmd)
	authCmd.AddCommand(authStatusCmd)
	authCmd.AddCommand(authTokenCmd)
	authCmd.AddCommand(authSessionsCmd)
	authSessionsCmd.AddCommand(authSessionsListCmd)
	authSessionsCmd.AddCommand(authSessionsRevokeCmd)

	configureLoginFlags(authLoginCmd)
	configureLoginFlags(authSignupCmd)
	configureLoginFlags(loginCmd)
	configureLoginFlags(signupCmd)

	authLogoutCmd.Flags().BoolVar(
		&logoutAll,
		"all",
		false,
		"revoke every CLI and console session for this user, then clear local credentials",
	)
}

// runAuthSignup is the entry point for 'preloop signup'. It mirrors
// runAuthLogin but flips the signup intent flag so that the OAuth authorize
// URL routes the browser to the sign-up page first.
func runAuthSignup(cmd *cobra.Command, args []string) error {
	signupRequested = true
	defer func() { signupRequested = false }()
	return runAuthLogin(cmd, args)
}

// runAuthLogin handles both token-based and OAuth login.
// If --token is provided, it saves the token directly.
// Otherwise, it falls back to the OAuth browser flow.
func runAuthLogin(cmd *cobra.Command, args []string) error {
	token := loginToken

	// Also accept the global --token flag as a fallback
	if token == "" {
		token = FlagToken
	}

	if token != "" {
		return runTokenLogin(token)
	}

	// Skip the interactive OAuth flow when a valid login already exists.
	// --force re-authenticates anyway; token login above is always explicit
	// and proceeds regardless (unattended flows keep working).
	if !loginForce {
		if identity := currentVerifiedLoginIdentity(); identity != nil {
			printAlreadyLoggedIn(os.Stdout, cmd, identity)
			return nil
		}
	}

	if loginLoopback && loginHeadless {
		return fmt.Errorf("--loopback and --headless cannot be used together")
	}
	if loginLoopback && loginCode != "" {
		return fmt.Errorf("--code can only be used with the headless login flow")
	}

	baseURL, err := resolveConfiguredAPIURL()
	if err != nil {
		return err
	}

	if shouldUseHeadlessOAuth() {
		return runHeadlessOAuthLogin(baseURL)
	}

	if err := runLoopbackOAuthLogin(baseURL); err != nil {
		if errors.Is(err, errLoopbackCallbackUnavailable) && !loginLoopback {
			fallbackReason := err
			if unwrapped := errors.Unwrap(err); unwrapped != nil {
				fallbackReason = unwrapped
			}
			fmt.Printf("Loopback callback unavailable: %v\n", fallbackReason)
			fmt.Println("Falling back to the headless copy/paste login flow...")
			return runHeadlessOAuthLogin(baseURL)
		}
		return err
	}

	return nil
}

// runTokenLogin saves a token directly to the config file.
func runTokenLogin(token string) error {
	apiURL, err := resolveConfiguredAPIURL()
	if err != nil {
		return err
	}

	client := api.NewClientWithToken(apiURL, token)
	var userInfo UserInfo
	if err := fetchUserInfo(client, &userInfo); err != nil {
		if err := config.SetTokens(token, ""); err != nil {
			return fmt.Errorf("failed to save token: %w", err)
		}
		if err := config.SetAPIURL(apiURL); err != nil {
			return fmt.Errorf("failed to save API URL: %w", err)
		}

		fmt.Println("Token saved (could not verify — server may be unreachable)")
		fmt.Printf("  API URL: %s\n", apiURL)
		return nil
	}

	if err := config.SetTokens(token, ""); err != nil {
		return fmt.Errorf("failed to save token: %w", err)
	}
	if err := config.SetAPIURL(apiURL); err != nil {
		return fmt.Errorf("failed to save API URL: %w", err)
	}

	fmt.Println("Authenticated successfully!")
	fmt.Printf("  User:    %s (%s)\n", userInfo.Name, userInfo.Email)
	if userInfo.Organization != "" {
		fmt.Printf("  Org:     %s\n", userInfo.Organization)
	}
	fmt.Printf("  API URL: %s\n", apiURL)

	telemetry.SendConversion(apiURL, token, version.Version, "Login")

	return nil
}

// printAlreadyLoggedIn reports the identity behind an existing session and how
// to override it. The hint names the command the user actually typed
// ('preloop login', 'preloop signup', 'preloop auth login', ...) so it stays
// correct for every alias configureLoginFlags is applied to.
func printAlreadyLoggedIn(output io.Writer, cmd *cobra.Command, identity *UserInfo) {
	invocation := "preloop login"
	if cmd != nil {
		if path := strings.TrimSpace(cmd.CommandPath()); path != "" {
			invocation = path
		}
	}
	name := strings.TrimSpace(identity.Name)
	if name == "" {
		// The server omits a display name for accounts that never set one;
		// the email alone is still an unambiguous identity.
		fmt.Fprintf(output, "Already logged in\n  User:    %s\n", identity.Email) //nolint:errcheck
	} else {
		fmt.Fprintf(output, "Already logged in\n  User:    %s (%s)\n", name, identity.Email) //nolint:errcheck
	}
	if identity.Organization != "" {
		fmt.Fprintf(output, "  Org:     %s\n", identity.Organization) //nolint:errcheck
	}
	fmt.Fprintf( //nolint:errcheck
		output,
		"Run '%s --force' to re-authenticate as a different user.\n",
		invocation,
	)
}

// currentVerifiedLoginIdentity returns the identity behind the stored login
// when it is still usable (refreshing the access token if needed and
// verifying it against the server). Returns nil when there is no stored
// login or it can no longer be verified — callers should proceed with a
// fresh login in that case.
func currentVerifiedLoginIdentity() *UserInfo {
	cfg, err := config.Resolve(FlagToken, FlagURL)
	if err != nil || cfg.AccessToken == "" {
		return nil
	}
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return nil
	}
	if FlagToken == "" && cfg.RefreshToken != "" {
		if err := client.RefreshAccessToken(); err != nil {
			return nil
		}
	}
	var userInfo UserInfo
	if err := fetchUserInfo(client, &userInfo); err != nil {
		return nil
	}
	return &userInfo
}

func configureLoginFlags(command *cobra.Command) {
	command.Flags().StringVar(&loginToken, "token", "", "API access token (skip OAuth and save directly)")
	command.Flags().BoolVar(&loginHeadless, "headless", false, "use copy/paste OAuth for SSH or no-GUI environments")
	command.Flags().BoolVar(&loginLoopback, "loopback", false, "force the local loopback callback OAuth flow")
	command.Flags().StringVar(&loginCode, "code", "", "authorization code from a previous headless OAuth login")
	command.Flags().BoolVar(&loginForce, "force", false, "re-authenticate even when a valid login already exists")
	command.Flags().BoolVar(&loginNoRunner, "no-runner", false, "do not offer to install a Preloop runner after login")
}

func shouldUseHeadlessOAuth() bool {
	if loginHeadless || loginCode != "" {
		return true
	}
	if loginLoopback {
		return false
	}

	if isSSHSession() {
		return true
	}

	if runtime.GOOS == "linux" {
		return os.Getenv("DISPLAY") == "" && os.Getenv("WAYLAND_DISPLAY") == ""
	}

	return false
}

func isSSHSession() bool {
	return os.Getenv("SSH_CONNECTION") != "" ||
		os.Getenv("SSH_CLIENT") != "" ||
		os.Getenv("SSH_TTY") != ""
}

func buildAuthorizationURL(baseURL, redirectURI, state string) string {
	values := url.Values{}
	values.Set("client_id", cliOAuthClientID)
	values.Set("response_type", "code")
	values.Set("redirect_uri", redirectURI)
	values.Set("state", state)
	if signupRequested {
		// The frontend OAuth consent view honors 'signup=1' to send
		// unauthenticated users to the registration page instead of the
		// sign-in page.
		values.Set("signup", "1")
	}
	return fmt.Sprintf("%s%s?%s", baseURL, authorizePath, values.Encode())
}

// consoleConsentButton names the approval button as each console labels it. The
// CLI cannot tell which console the browser will open.
const consoleConsentButton = "Allow (Authorize CLI in the Classic console)"

// printOAuthLoginInstructions keeps the browser action and waiting terminal
// together in plain text, including when stdout is redirected.
func printOAuthLoginInstructions(output io.Writer, authURL string, headless bool) {
	fmt.Fprintln(output, "Complete login in your browser:")                                   //nolint:errcheck
	fmt.Fprintln(output, "  1. Open this URL, sign in, and choose "+consoleConsentButton+":") //nolint:errcheck
	fmt.Fprintf(output, "\n     %s\n\n", authURL)                                             //nolint:errcheck
	if headless {
		fmt.Fprintln(output, "  2. Copy the browser's ONE-TIME CODE and paste it below.")                               //nolint:errcheck
		fmt.Fprintln(output, "Waiting for your code (no terminal timeout; the code expires 5 minutes after approval).") //nolint:errcheck
		fmt.Fprintln(output, "Closed the browser tab? Reopen the URL above and approve again for a new code.")          //nolint:errcheck
		fmt.Fprintln(output, "Lost the link? Press Enter on an empty line to print it again.")                          //nolint:errcheck
	} else {
		fmt.Fprintln(output, "  2. Return here after approving. Login will finish automatically.")     //nolint:errcheck
		fmt.Fprintln(output, "Waiting up to 5 minutes for browser approval. Keep this terminal open.") //nolint:errcheck
		fmt.Fprintln(output, "Closed the browser tab? Reopen the URL above before the wait ends.")     //nolint:errcheck
		fmt.Fprintln(output, "Enter: open the page again    Ctrl-C: cancel")                           //nolint:errcheck
	}
	fmt.Fprint(output, "Login is complete when this terminal says: Successfully authenticated!\n\n") //nolint:errcheck
}

func runLoopbackOAuthLogin(baseURL string) error {
	state, err := generateState()
	if err != nil {
		return fmt.Errorf("failed to generate state: %w", err)
	}

	codeChan := make(chan string, 1)
	errChan := make(chan error, 1)

	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return fmt.Errorf("%w: %v", errLoopbackCallbackUnavailable, err)
	}

	successRedirectURL := buildPostAuthRedirectURL(baseURL)

	server := &http.Server{
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			handleOAuthCallback(w, r, state, successRedirectURL, codeChan, errChan)
		}),
	}
	go func() {
		if serveErr := server.Serve(listener); serveErr != nil && serveErr != http.ErrServerClosed {
			errChan <- fmt.Errorf("callback server error: %w", serveErr)
		}
	}()
	defer server.Shutdown(context.Background()) //nolint:errcheck

	addr, ok := listener.Addr().(*net.TCPAddr)
	if !ok {
		return fmt.Errorf("failed to determine callback address")
	}
	redirectURI := fmt.Sprintf("http://127.0.0.1:%d/callback", addr.Port)
	authURL := buildAuthorizationURL(baseURL, redirectURI, state)

	printOAuthLoginInstructions(os.Stdout, authURL, false)

	if err := loginOpenBrowser(authURL); err != nil {
		fmt.Printf("Warning: Could not open browser: %v\n", err)
	}

	ctx, cancel := context.WithTimeout(context.Background(), loginBrowserWait)
	defer cancel()

	// While waiting, Enter opens the page again: the window may have been
	// closed, or the browser may have opened somewhere out of sight. The
	// reader stays the only reader of stdin for the rest of the command, so
	// a line typed after the callback still reaches the next prompt.
	var typed <-chan string
	if stdinIsTerminal() {
		lines := newSharedLineReader(os.Stdin)
		loginInput = lines
		typed = lines.lines
	}
	stillWaiting := time.NewTimer(loginStillWaitingAfter)
	defer stillWaiting.Stop()

	var code string
	for code == "" {
		select {
		case code = <-codeChan:
		case err := <-errChan:
			return err
		case _, open := <-typed:
			if !open {
				typed = nil
				continue
			}
			if err := loginOpenBrowser(authURL); err != nil {
				fmt.Printf("Could not open the browser (%v). Open this URL yourself:\n  %s\n", err, authURL)
			} else {
				fmt.Println("Opened the page again.")
			}
		case <-stillWaiting.C:
			fmt.Println("Still waiting. Choose " + consoleConsentButton + " on the page to continue.")
		case <-ctx.Done():
			return fmt.Errorf("authentication timed out after 5 minutes; run 'preloop login' again and choose %s in the browser", consoleConsentButton)
		}
	}

	return finishOAuthLogin(baseURL, code, redirectURI, false)
}

// Seams and timings of the login wait.
var (
	loginOpenBrowser       = openBrowser
	loginBrowserWait       = 5 * time.Minute
	loginStillWaitingAfter = 60 * time.Second
	// loginInput is where prompts that follow the login read from. It is
	// stdin, unless the browser wait took over reading it.
	loginInput io.Reader = os.Stdin
)

// maxEmptyAuthorizationCodes is how often an empty line reprints the link
// before the login gives up.
const maxEmptyAuthorizationCodes = 3

// sharedLineReader reads lines from a stream in the background so a wait
// can react to Enter. A read cannot be cancelled, so it also is an
// io.Reader: whoever reads the stream afterwards reads through it and gets
// every line, including one typed while nothing was waiting for it.
type sharedLineReader struct {
	lines   chan string
	pending []byte
}

func newSharedLineReader(source io.Reader) *sharedLineReader {
	shared := &sharedLineReader{lines: make(chan string, 16)}
	go func() {
		reader := bufio.NewReader(source)
		for {
			line, err := reader.ReadString('\n')
			if line != "" {
				shared.lines <- line
			}
			if err != nil {
				close(shared.lines)
				return
			}
		}
	}()
	return shared
}

func (s *sharedLineReader) Read(buffer []byte) (int, error) {
	if len(s.pending) == 0 {
		line, open := <-s.lines
		if !open {
			return 0, io.EOF
		}
		s.pending = []byte(line)
	}
	n := copy(buffer, s.pending)
	s.pending = s.pending[n:]
	return n, nil
}

func runHeadlessOAuthLogin(baseURL string) error {
	state, err := generateState()
	if err != nil {
		return fmt.Errorf("failed to generate state: %w", err)
	}

	redirectURI := manualOAuthRedirectURI
	authURL := buildAuthorizationURL(baseURL, redirectURI, state)

	code := strings.TrimSpace(loginCode)
	if code == "" {
		printOAuthLoginInstructions(os.Stdout, authURL, true)

		if !stdinIsTerminal() {
			return fmt.Errorf(
				"cannot prompt for an authorization code without a terminal - rerun with --code <value>",
			)
		}

		// An empty line prints the link again instead of failing: the page
		// may have been closed, or the terminal scrolled past the link. A
		// code the server does not accept (it works once, for a few
		// minutes) gets the same second chance.
		reader := bufio.NewReader(os.Stdin)
		empty, rejected := 0, 0
		for {
			code, err = promptForTextInput(reader, os.Stdout, "Authorization code: ")
			if err != nil {
				return fmt.Errorf("failed to read authorization code: %w", err)
			}
			if code == "" {
				empty++
				if empty > maxEmptyAuthorizationCodes {
					return fmt.Errorf("authorization code is required")
				}
				fmt.Printf("Open this URL, choose %s, and paste the ONE-TIME CODE it shows:\n\n     %s\n\n", consoleConsentButton, authURL)
				continue
			}
			loginErr := finishOAuthLogin(baseURL, code, redirectURI, true)
			var exchange *tokenExchangeError
			if loginErr == nil || !errors.As(loginErr, &exchange) || rejected >= maxEmptyAuthorizationCodes {
				return loginErr
			}
			rejected++
			fmt.Printf("That code was not accepted (it works once, for a few minutes). Approve again here for a fresh one:\n\n     %s\n\n", authURL)
		}
	}
	if code == "" {
		return fmt.Errorf("authorization code is required")
	}

	return finishOAuthLogin(baseURL, code, redirectURI, true)
}

func finishOAuthLogin(baseURL, code, redirectURI string, headless bool) error {
	fmt.Println("Exchanging code for tokens...")
	tokenResp, err := exchangeCodeForTokens(baseURL, code, redirectURI)
	if err != nil {
		return &tokenExchangeError{cause: err}
	}

	client := api.NewClientWithToken(baseURL, tokenResp.AccessToken)
	var userInfo UserInfo
	if err := fetchUserInfo(client, &userInfo); err != nil {
		if err := config.SetTokens(tokenResp.AccessToken, tokenResp.RefreshToken); err != nil {
			return fmt.Errorf("failed to save tokens: %w", err)
		}
		if err := config.SetAPIURL(baseURL); err != nil {
			return fmt.Errorf("failed to save API URL: %w", err)
		}

		fmt.Println("\nSuccessfully authenticated!")
		fmt.Printf("API URL: %s\n", baseURL)
		// The runner policy may be forbidden; without it, do not offer.
		fmt.Fprintf(os.Stderr, "Warning: could not read account info (%v); skipping the runner offer. Run 'preloop runner setup' later.\n", err)
		return nil
	}

	if err := config.SetTokens(tokenResp.AccessToken, tokenResp.RefreshToken); err != nil {
		return fmt.Errorf("failed to save tokens: %w", err)
	}
	if err := config.SetAPIURL(baseURL); err != nil {
		return fmt.Errorf("failed to save API URL: %w", err)
	}

	fmt.Println("\nSuccessfully authenticated!")
	fmt.Printf("Logged in as: %s (%s)\n", userInfo.Name, userInfo.Email)
	if userInfo.Organization != "" {
		fmt.Printf("Organization: %s\n", userInfo.Organization)
	}
	fmt.Printf("API URL: %s\n", baseURL)

	telemetry.SendConversion(
		baseURL, tokenResp.AccessToken, version.Version, conversionEventName(),
	)

	// Login already succeeded. A runner install error is printed and does
	// not fail this command.
	offerRunnerAfterLogin(os.Stdout, &userInfo, baseURL, headless)
	return nil
}

// tokenExchangeError is a code the server did not turn into tokens. The
// copy-and-paste login offers another try for it; nothing was saved yet.
type tokenExchangeError struct {
	cause error
}

func (e *tokenExchangeError) Error() string {
	return fmt.Sprintf("failed to exchange code for tokens: %v", e.cause)
}

func (e *tokenExchangeError) Unwrap() error { return e.cause }

// conversionEventName maps the current auth flow to its analytics conversion
// (names match the web funnel goals byte-for-byte).
func conversionEventName() string {
	if signupRequested {
		return "Signup"
	}
	return "Login"
}

var stdinIsTerminal = defaultStdinIsTerminal

func defaultStdinIsTerminal() bool {
	return term.IsTerminal(int(os.Stdin.Fd()))
}

// runAuthLogout revokes this login on the server and clears stored
// credentials.
func runAuthLogout(cmd *cobra.Command, args []string) error {
	if !config.IsAuthenticated() {
		fmt.Println("Not currently logged in")
		return nil
	}

	if logoutAll {
		if err := revokeAllSessions(); err != nil {
			fmt.Printf(
				"Could not reach the server; local credentials cleared, other sessions remain valid (%v)\n",
				err,
			)
		}
	} else {
		reportThisLoginRevocation(revokeThisLogin())
	}

	if err := config.Clear(); err != nil {
		return fmt.Errorf("failed to clear credentials: %w", err)
	}

	fmt.Println("Successfully logged out")
	if !logoutAll {
		fmt.Println("Other sessions stay signed in; use `preloop auth logout --all` to sign out everywhere.")
	}
	return nil
}

func revokeAllSessions() error {
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return err
	}
	var result map[string]int
	return client.Post(api.RESTPrefix+"/auth/sessions/revoke-all", map[string]any{}, &result)
}

// errLoginNotRevocable means the server has no per-login session for the
// stored token: a login from before sessions existed, an older server, or
// an account switch by an older CLI that kept the server's sessionless pair.
var errLoginNotRevocable = errors.New("login is not revocable on its own")

// errNoOAuthLogin means the stored credential is not an OAuth login (for
// example an API key saved with --token), so there is nothing to revoke.
var errNoOAuthLogin = errors.New("no OAuth login stored")

// revokeThisLogin revokes, on the server, every login this logout clears
// locally: the profile's own login and each stored account's login. Each
// refresh token posted to /oauth/revoke revokes its server-side session
// (access and refresh token). The most serious outcome is returned.
func revokeThisLogin() error {
	cfg, err := config.Resolve(FlagToken, FlagURL)
	if err != nil {
		return err
	}
	tokens := []string{}
	if cfg.RefreshToken != "" {
		tokens = append(tokens, cfg.RefreshToken)
	}
	if FlagToken == "" {
		stored, err := config.StoredRefreshTokens()
		if err != nil {
			return err
		}
		for _, token := range stored {
			if token != cfg.RefreshToken {
				tokens = append(tokens, token)
			}
		}
	}
	if len(tokens) == 0 {
		return errNoOAuthLogin
	}
	var result error
	for _, token := range tokens {
		err := revokeRefreshToken(cfg.APIURL, token)
		switch {
		case err == nil:
		case errors.Is(err, errLoginNotRevocable):
			if result == nil {
				result = err
			}
		default:
			result = err
		}
	}
	return result
}

// revokeRefreshToken posts one refresh token to /oauth/revoke.
func revokeRefreshToken(apiURL, refreshToken string) error {
	form := url.Values{}
	form.Set("token", refreshToken)
	form.Set("token_type_hint", "refresh_token")
	req, err := http.NewRequest(
		http.MethodPost,
		strings.TrimRight(apiURL, "/")+revokePath,
		strings.NewReader(form.Encode()),
	)
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	version.SetClientIdentityHeaders(req.Header)

	resp, err := (&http.Client{Timeout: 15 * time.Second}).Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close() //nolint:errcheck

	if resp.StatusCode == http.StatusOK {
		return nil
	}
	var oauthErr struct {
		Error string `json:"error"`
	}
	_ = json.NewDecoder(resp.Body).Decode(&oauthErr)
	if oauthErr.Error == "unsupported_token_type" {
		return errLoginNotRevocable
	}
	return fmt.Errorf("revoke request failed with status %d", resp.StatusCode)
}

func reportThisLoginRevocation(err error) {
	switch {
	case err == nil:
		fmt.Println("Revoked this login on the server")
	case errors.Is(err, errNoOAuthLogin):
		// An API key saved with --token is managed under API keys.
	case errors.Is(err, errLoginNotRevocable):
		fmt.Println("The server has no session of its own for this login (it was issued by an older server or CLI), so it stays valid; run `preloop auth logout --all` to revoke it")
	default:
		fmt.Printf(
			"Could not revoke this login on the server; it stays valid until you run `preloop auth logout --all` (%v)\n",
			err,
		)
	}
}

// cliSession mirrors one entry of GET /api/v1/auth/sessions/cli.
type cliSession struct {
	ID         string   `json:"id"`
	CreatedAt  api.Time `json:"created_at"`
	LastSeenAt api.Time `json:"last_seen_at"`
	UserAgent  string   `json:"user_agent"`
	Hostname   string   `json:"hostname"`
	Current    bool     `json:"current"`
}

func runAuthSessionsList(cmd *cobra.Command, args []string) error {
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return err
	}
	var sessions []cliSession
	if err := client.Get(api.RESTPrefix+"/auth/sessions/cli", &sessions); err != nil {
		return fmt.Errorf("failed to list CLI sessions: %w", err)
	}
	if len(sessions) == 0 {
		fmt.Println("No active CLI sessions")
		return nil
	}

	w := tabwriter.NewWriter(os.Stdout, 0, 0, 2, ' ', 0)
	fmt.Fprintln(w, "ID\tHOST\tLAST SEEN\tCREATED\tCLIENT") //nolint:errcheck
	for _, s := range sessions {
		id := s.ID
		if s.Current {
			id += " (this login)"
		}
		lastSeen := "-"
		if !s.LastSeenAt.IsZero() {
			lastSeen = s.LastSeenAt.Format(time.RFC3339)
		}
		fmt.Fprintf( //nolint:errcheck
			w, "%s\t%s\t%s\t%s\t%s\n",
			id,
			valueOrDash(s.Hostname),
			lastSeen,
			s.CreatedAt.Format(time.RFC3339),
			valueOrDash(s.UserAgent),
		)
	}
	return w.Flush()
}

func runAuthSessionsRevoke(cmd *cobra.Command, args []string) error {
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return err
	}
	sessionID := strings.TrimSpace(args[0])
	if err := client.Delete(api.RESTPrefix+"/auth/sessions/cli/"+url.PathEscape(sessionID), nil); err != nil {
		if api.IsStatus(err, http.StatusNotFound) {
			return fmt.Errorf("no active CLI session %s", sessionID)
		}
		return fmt.Errorf("failed to revoke CLI session: %w", err)
	}
	fmt.Printf("Revoked CLI session %s\n", sessionID)
	return nil
}

func valueOrDash(value string) string {
	if strings.TrimSpace(value) == "" {
		return "-"
	}
	return value
}

// runAuthStatus shows the current authentication status.
func runAuthStatus(cmd *cobra.Command, args []string) error {
	cfg, err := config.Resolve(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to load config: %w", err)
	}

	if cfg.AccessToken == "" {
		fmt.Println("Not authenticated")
		printProfileAndAccount(cfg)
		if cfg.AccountMissing {
			fmt.Printf("Run 'preloop accounts switch %s' to sign in to this account\n", cfg.Account)
			return nil
		}
		fmt.Println("Run 'preloop login --token <your-token>' to authenticate")
		return nil
	}

	// Create API client and fetch user info
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to initialize API client: %w", err)
	}
	if FlagToken == "" && cfg.RefreshToken != "" {
		if err := client.RefreshAccessToken(); err != nil {
			fmt.Println("Authenticated (stored login could not be refreshed)")
			fmt.Printf("  API URL: %s\n", cfg.APIURL)
			fmt.Printf("  Error:   %v\n", err)
			fmt.Println("Run 'preloop login' to re-authenticate")
			return nil
		}
	}

	var userInfo UserInfo
	if err := fetchUserInfo(client, &userInfo); err != nil {
		fmt.Println("Authenticated (token may be invalid or server unreachable)")
		fmt.Printf("  API URL: %s\n", cfg.APIURL)
		fmt.Printf("  Error:   %v\n", err)
		fmt.Println("Run 'preloop login --token <your-token>' to re-authenticate")
		return nil
	}

	fmt.Println("Authenticated")
	fmt.Printf("  User:    %s\n", userInfo.Name)
	fmt.Printf("  Email:   %s\n", userInfo.Email)
	if userInfo.Organization != "" {
		fmt.Printf("  Org:     %s\n", userInfo.Organization)
	}
	fmt.Printf("  API URL: %s\n", cfg.APIURL)
	printProfileAndAccount(cfg)

	return nil
}

// printProfileAndAccount adds the profile and account lines to auth status
// when profiles or accounts are in use; a plain single-account login prints
// exactly what it printed before.
func printProfileAndAccount(cfg *config.Config) {
	if cfg.Profile != "" && cfg.Profile != config.DefaultProfile {
		fmt.Printf("  Profile: %s\n", cfg.Profile)
	}
	if cfg.Account != "" {
		fmt.Printf("  Account: %s\n", describeAccount(cfg))
	}
}

// runAuthToken prints the current access token.
func runAuthToken(cmd *cobra.Command, args []string) error {
	cfg, err := config.Resolve(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to load config: %w", err)
	}

	if cfg.AccessToken == "" {
		return fmt.Errorf("not authenticated - run 'preloop login --token <your-token>' first")
	}

	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to initialize API client: %w", err)
	}
	if FlagToken == "" && cfg.RefreshToken != "" {
		if err := client.RefreshAccessToken(); err != nil {
			return fmt.Errorf("stored login expired - run 'preloop login' again: %w", err)
		}
	}

	// Print just the token with no newline for scripting
	fmt.Print(client.Token())
	return nil
}

// buildPostAuthRedirectURL returns the Preloop console URL the browser should
// land on after the loopback OAuth callback succeeds. This brings the user to
// the agents page so they can immediately see any onboarded agents instead of
// being left on a generic localhost success page.
func buildPostAuthRedirectURL(baseURL string) string {
	trimmed := strings.TrimRight(strings.TrimSpace(baseURL), "/")
	if trimmed == "" {
		return ""
	}
	return trimmed + "/console/agents?cli=connected"
}

// handleOAuthCallback handles the OAuth callback from the browser.
//
// On success the browser is redirected to successRedirectURL (typically the
// Preloop console agents page) so the user lands somewhere useful instead of
// staring at a localhost page. If successRedirectURL is empty the legacy
// inline success card is rendered instead.
func handleOAuthCallback(w http.ResponseWriter, r *http.Request, expectedState string, successRedirectURL string, codeChan chan<- string, errChan chan<- error) {
	query := r.URL.Query()

	// Check for errors
	if errMsg := query.Get("error"); errMsg != "" {
		errDesc := query.Get("error_description")
		w.Header().Set("Content-Type", "text/html")
		w.WriteHeader(http.StatusBadRequest)
		fmt.Fprintf(w, "<html><body><h1>Authentication Failed</h1><p>%s: %s</p><p>You can close this window.</p></body></html>", html.EscapeString(errMsg), html.EscapeString(errDesc)) //nolint:errcheck
		errChan <- fmt.Errorf("OAuth error: %s - %s", errMsg, errDesc)
		return
	}

	// Verify state
	state := query.Get("state")
	if state != expectedState {
		w.Header().Set("Content-Type", "text/html")
		w.WriteHeader(http.StatusBadRequest)
		fmt.Fprintf(w, "<html><body><h1>Authentication Failed</h1><p>Invalid state parameter</p><p>You can close this window.</p></body></html>") //nolint:errcheck
		errChan <- fmt.Errorf("invalid state parameter")
		return
	}

	// Get authorization code
	code := query.Get("code")
	if code == "" {
		w.Header().Set("Content-Type", "text/html")
		w.WriteHeader(http.StatusBadRequest)
		fmt.Fprintf(w, "<html><body><h1>Authentication Failed</h1><p>No authorization code received</p><p>You can close this window.</p></body></html>") //nolint:errcheck
		errChan <- fmt.Errorf("no authorization code received")
		return
	}

	if successRedirectURL != "" {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("Location", successRedirectURL)
		w.WriteHeader(http.StatusFound)
		safeRedirectURL := html.EscapeString(successRedirectURL)
		_, _ = fmt.Fprintf(w, `<!doctype html>
<html><head>
<meta http-equiv="refresh" content="0; url=%s">
<title>Preloop CLI connected</title>
</head><body>
<p>CLI connected. <a href="%s">Continue to Preloop</a>...</p>
</body></html>`, safeRedirectURL, safeRedirectURL)
		codeChan <- code
		return
	}

	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.WriteHeader(http.StatusOK)
	_, _ = fmt.Fprintf(w, `<html>
<head>
	<style>
		body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; display: flex; justify-content: center; align-items: center; height: 100vh; margin: 0; background: linear-gradient(135deg, #667eea 0%%, #764ba2 100%%); }
		.card { background: white; padding: 40px; border-radius: 16px; text-align: center; box-shadow: 0 10px 40px rgba(0,0,0,0.2); }
		h1 { color: #333; margin-bottom: 10px; }
		p { color: #666; }
		.checkmark { font-size: 48px; margin-bottom: 20px; }
	</style>
</head>
<body>
	<div class="card">
		<div class="checkmark">✓</div>
		<h1>Authentication Successful</h1>
		<p>You can close this window and return to the terminal.</p>
	</div>
</body>
</html>`)

	codeChan <- code
}

// exchangeCodeForTokens exchanges the authorization code for access and refresh tokens.
func exchangeCodeForTokens(baseURL, code, redirectURI string) (*TokenResponse, error) {
	tokenURL := baseURL + tokenPath

	data := url.Values{}
	data.Set("grant_type", "authorization_code")
	data.Set("code", code)
	data.Set("redirect_uri", redirectURI)
	if host := version.DeviceName(); host != "" {
		data.Set("device_name", host)
	}

	tokenReq, err := http.NewRequest(
		http.MethodPost, tokenURL, strings.NewReader(data.Encode()),
	)
	if err != nil {
		return nil, fmt.Errorf("failed to build token request: %w", err)
	}
	tokenReq.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	version.SetClientIdentityHeaders(tokenReq.Header)

	resp, err := http.DefaultClient.Do(tokenReq)
	if err != nil {
		return nil, fmt.Errorf("token request failed: %w", err)
	}
	defer resp.Body.Close() //nolint:errcheck

	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("token request failed with status %d", resp.StatusCode)
	}

	var tokenResp TokenResponse
	if err := json.NewDecoder(resp.Body).Decode(&tokenResp); err != nil {
		return nil, fmt.Errorf("failed to decode token response: %w", err)
	}

	return &tokenResp, nil
}

// generateState generates a random state string for CSRF protection.
func generateState() (string, error) {
	b := make([]byte, 32)
	if _, err := rand.Read(b); err != nil {
		return "", err
	}
	return base64.URLEncoding.EncodeToString(b), nil
}

// openBrowser opens the default browser to the specified URL.
func openBrowser(rawURL string) error {
	var cmd *exec.Cmd

	switch runtime.GOOS {
	case "darwin":
		cmd = exec.Command("open", rawURL)
	case "linux":
		cmd = exec.Command("xdg-open", rawURL)
	case "windows":
		cmd = exec.Command("rundll32", "url.dll,FileProtocolHandler", rawURL)
	default:
		return fmt.Errorf("unsupported platform: %s", runtime.GOOS)
	}

	return cmd.Start()
}
