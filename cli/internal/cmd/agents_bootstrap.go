package cmd

// `preloop agents bootstrap` enrolls a device that a Claude organization
// plugin reached, with no person involved: it exchanges the plugin's device
// token for an inventory-only runner credential, installs the per-user runner
// service, sends one full discovery report and writes a state file.
//
// It never writes Claude Code, Codex or Cursor configuration, never reads a
// credential store, never imports a login, never creates a managed agent and
// never opens a browser. agents_bootstrap_guard_test.go holds it to that.

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"os/exec"
	"os/user"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/config"
	"github.com/preloop/preloop/cli/internal/version"
)

const (
	orgBootstrapDirName       = "org-bootstrap"
	orgBootstrapStateFile     = "state.json"
	orgBootstrapLockFile      = "cli.lock"
	orgBootstrapOptOutFile    = "opt-out"
	orgBootstrapMarkerFile    = "installed-by-bootstrap"
	orgBootstrapRunnerDirName = "runner"
	// orgBootstrapServiceFlag marks the runner service a bootstrap installed.
	// `preloop runner setup` writes the unit without it, which is how a later
	// attended setup replaces the bootstrap runner and how removal knows a
	// unit is its own.
	orgBootstrapServiceFlag = "--org-bootstrap"
	orgBootstrapExitSkipped = 3
	orgBootstrapSource      = "claude_org"
	orgBootstrapBootstrapAP = "/claude-org/devices/bootstrap"
	orgBootstrapStatusAP    = "/claude-org/devices/status"
)

// Bootstrap states written to state.json and posted to the server.
const (
	orgStateEnrolled   = "enrolled"
	orgStateSkipped    = "skipped"
	orgStateFailed     = "failed"
	orgStateOffboarded = "offboarded"
	orgStateOptedOut   = "opted_out"
	orgStateRunning    = "running"
)

// orgBootstrapState is ~/.preloop/org-bootstrap/state.json (mode 0600).
type orgBootstrapState struct {
	State        string `json:"state"`
	Reason       string `json:"reason,omitempty"`
	Binary       string `json:"binary,omitempty"`
	BinarySHA256 string `json:"binary_sha256,omitempty"`
	// BinarySize and PluginHook tell the plugin's shim, without hashing,
	// that Binary is still the build that wrote them and has the hook
	// engine. A mismatch makes the shim ask the binary (plugin-hook probe).
	BinarySize       int64  `json:"binary_size,omitempty"`
	PluginHook       string `json:"plugin_hook,omitempty"`
	CLIVersion       string `json:"cli_version,omitempty"`
	RunnerID         string `json:"runner_id,omitempty"`
	URL              string `json:"url,omitempty"`
	AccountSlug      string `json:"account_slug,omitempty"`
	EnrollmentSource string `json:"enrollment_source,omitempty"`
	Fingerprint      string `json:"workstation_fingerprint,omitempty"`
	DeviceTokenFile  string `json:"device_token_file,omitempty"`
	// HomeArtifacts names the CLI's own files in ~/.preloop (client id, usage
	// counters, version check stamp) that did not exist when the bootstrap
	// first ran. A removal deletes them, and only them.
	HomeArtifacts []string   `json:"home_artifacts,omitempty"`
	EnrolledAt    *time.Time `json:"enrolled_at,omitempty"`
	UpdatedAt     time.Time  `json:"updated_at"`
}

// orgBootstrapPolicy is the GET response of the bootstrap route.
type orgBootstrapPolicy struct {
	Salt               string `json:"salt"`
	RunnerAllowed      bool   `json:"runner_allowed"`
	DiscoveryIntervalS int    `json:"discovery_interval_s"`
	ContentUpload      bool   `json:"content_upload"`
}

// orgBootstrapExchange is the POST response of the bootstrap route. A device
// whose fingerprint already has a runner registered by a signed-in user gets
// a runner_id and no token.
type orgBootstrapExchange struct {
	RunnerID    string `json:"runner_id"`
	RunnerToken string `json:"runner_token"`
	AccountSlug string `json:"account_slug"`
}

// orgBootstrapDeps are the side effects the step machine performs. Tests
// replace them; the defaults touch the real service manager.
type orgBootstrapDeps struct {
	// serviceManager returns "" when a per-user service manager is usable,
	// otherwise the skip reason.
	serviceManager func() string
	installService func() error
	startService   func() error
	executable     func() (string, error)
	machineID      func() (string, error)
	osUID          func() (string, error)
	device         func() *discoveryReportDevice
	report         func(client runnerDiscoveryClient, salt string, content bool) error
	writable       func(path string) bool
}

var orgBootstrap = defaultOrgBootstrapDeps()

func defaultOrgBootstrapDeps() orgBootstrapDeps {
	return orgBootstrapDeps{
		serviceManager: detectUserServiceManager,
		installService: func() error { return installRunnerServiceWithArgs(io.Discard, orgBootstrapServiceFlag) },
		startService:   startOrgBootstrapService,
		executable:     os.Executable,
		machineID:      func() (string, error) { return deviceMachineID("") },
		osUID: func() (string, error) {
			current, err := user.Current()
			if err != nil {
				return "", err
			}
			return current.Uid, nil
		},
		device: collectDiscoveryDevice,
		report: sendOrgBootstrapReport,
		writable: func(path string) bool {
			return probeWriteTarget(configWriteTarget{Path: path, Dir: true, Role: writeRoleState}).Writable
		},
	}
}

// orgBootstrapOptions are the parsed flags.
type orgBootstrapOptions struct {
	URL                  string
	DeviceTokenFile      string
	InstalledByBootstrap bool
	Quiet                bool
	JSON                 bool
}

// orgBootstrapError is a terminal result: the state written and the exit code.
type orgBootstrapError struct {
	state  string
	reason string
	code   int
}

func (e *orgBootstrapError) Error() string {
	if e.reason == "" {
		return e.state
	}
	return e.state + ": " + e.reason
}

// Unwrap carries the exit status, 3 for skipped and 1 for failed, to
// ProcessExitCode.
func (e *orgBootstrapError) Unwrap() error {
	return &exitCodeError{code: e.code, message: e.Error()}
}

func orgSkipped(reason string) error {
	return &orgBootstrapError{state: orgStateSkipped, reason: reason, code: orgBootstrapExitSkipped}
}

func orgFailed(reason string) error {
	return &orgBootstrapError{state: orgStateFailed, reason: reason, code: 1}
}

var agentsBootstrapCmd = &cobra.Command{
	Use:    "bootstrap",
	Short:  "Enroll this device for a Claude organization as an inventory-only runner",
	Hidden: true,
	Long: `Enroll this device for the Claude organization that delivered the Preloop
plugin, with no prompt and no browser. The plugin's device token is
exchanged for an inventory-only runner credential, the per-user runner
service is installed and started, one discovery report is sent and
~/.preloop/org-bootstrap/state.json is written.

Nothing is written to Claude Code, Codex or Cursor configuration and no
credential store is read. The runner never runs flows.

Exit codes: 0 enrolled or already enrolled, 3 skipped (the reason is in the
state file), 1 failed.

  preloop agents bootstrap --url https://<host> --device-token-file <path> [--quiet] [--json]
  preloop agents bootstrap --status [--json]
  preloop agents bootstrap --remove [--quiet]
  preloop agents bootstrap --opt-out`,
	Args: cobra.NoArgs,
	RunE: runAgentsBootstrap,
}

func init() {
	flags := agentsBootstrapCmd.Flags()
	flags.String("device-token-file", "", "file holding the device token the plugin claimed")
	flags.Bool("installed-by-bootstrap", false, "record that the organization installer provisioned this CLI binary")
	_ = flags.MarkHidden("installed-by-bootstrap")
	flags.Bool("quiet", false, "print nothing on stdout or stderr; the exit code and state file are the result")
	flags.Bool("json", false, "print the resulting state as JSON")
	flags.Bool("status", false, "print the state file and the last 20 log lines")
	flags.Bool("remove", false, "remove the service, runner credential, state and the binary the bootstrap installed")
	flags.Bool("opt-out", false, "remove like --remove and keep this device from being enrolled again")
	agentsCmd.AddCommand(agentsBootstrapCmd)
}

func isOrgBootstrapCommand(cmd *cobra.Command) bool {
	return cmd == agentsBootstrapCmd
}

func runAgentsBootstrap(cmd *cobra.Command, _ []string) error {
	quiet, _ := cmd.Flags().GetBool("quiet")
	asJSON, _ := cmd.Flags().GetBool("json")
	status, _ := cmd.Flags().GetBool("status")
	remove, _ := cmd.Flags().GetBool("remove")
	optOut, _ := cmd.Flags().GetBool("opt-out")
	out := cmd.OutOrStdout()
	if quiet {
		// A hook's output reaches the model: nothing is printed, whatever
		// happens, including the error cobra would print.
		cmd.SilenceErrors, cmd.Root().SilenceErrors = true, true
		out = io.Discard
	}
	modes := 0
	for _, on := range []bool{status, remove, optOut} {
		if on {
			modes++
		}
	}
	if modes > 1 {
		return errors.New("--status, --remove and --opt-out are mutually exclusive")
	}
	// Account authentication belongs to the attended flow; this command acts
	// only with the plugin's device token.
	if FlagToken != "" || FlagProfile != "" || FlagAccount != "" || cfgFile != "" {
		return errors.New("agents bootstrap accepts only the plugin's device token, not account authentication or config overrides")
	}
	switch {
	case status:
		return printOrgBootstrapStatus(out, asJSON)
	case remove:
		return removeOrgBootstrap(orgStateOffboarded, false, out)
	case optOut:
		return removeOrgBootstrap(orgStateOptedOut, false, out)
	}
	opts := orgBootstrapOptions{URL: FlagURL, Quiet: quiet, JSON: asJSON}
	opts.DeviceTokenFile, _ = cmd.Flags().GetString("device-token-file")
	opts.InstalledByBootstrap, _ = cmd.Flags().GetBool("installed-by-bootstrap")
	if opts.DeviceTokenFile == "" {
		return errors.New("--device-token-file is required")
	}
	normalized, err := validateOrgBootstrapURL(opts.URL)
	if err != nil {
		return err
	}
	opts.URL = normalized
	if !asJSON {
		_, err := runOrgBootstrap(opts, orgBootstrap, out)
		return err
	}
	// --json: the step messages are dropped and one object is printed at the
	// end, whatever the result.
	state, err := runOrgBootstrap(opts, orgBootstrap, io.Discard)
	writeOrgBootstrapResultJSON(out, state, err)
	return err
}

// orgBootstrapResult is the one object `agents bootstrap --json` prints. It
// carries no URL, path or credential.
type orgBootstrapResult struct {
	State      string  `json:"state"`
	Reason     *string `json:"reason"`
	RunnerID   *string `json:"runner_id"`
	CLIVersion string  `json:"cli_version"`
}

func writeOrgBootstrapResultJSON(out io.Writer, state *orgBootstrapState, err error) {
	result := orgBootstrapResult{CLIVersion: version.Version}
	var terminal *orgBootstrapError
	switch {
	case errors.As(err, &terminal):
		result.State = terminal.state
		if terminal.reason != "" {
			result.Reason = &terminal.reason
		}
	case err != nil:
		reason := "other"
		result.State, result.Reason = orgStateFailed, &reason
	case state == nil:
		// Another process holds the lock and is doing the work.
		reason := "in_progress"
		result.State, result.Reason = orgStateRunning, &reason
	default:
		result.State = state.State
		if state.Reason != "" {
			result.Reason = &state.Reason
		}
	}
	if state != nil && state.RunnerID != "" {
		result.RunnerID = &state.RunnerID
	}
	encoded, _ := json.Marshal(result)
	fmt.Fprintln(out, string(encoded)) //nolint:errcheck
}

// validateOrgBootstrapURL accepts only https://host[:port] with no path, or
// http to a loopback host (a local stack, and the tests).
func validateOrgBootstrapURL(raw string) (string, error) {
	parsed, err := url.Parse(raw)
	loopback := err == nil && parsed.Scheme == "http" && (parsed.Hostname() == "127.0.0.1" || parsed.Hostname() == "localhost" || parsed.Hostname() == "::1")
	if err != nil || (parsed.Scheme != "https" && !loopback) || parsed.Host == "" || parsed.User != nil ||
		parsed.RawQuery != "" || parsed.Fragment != "" || (parsed.Path != "" && parsed.Path != "/") {
		return "", errors.New("agents bootstrap requires an explicit --url https://host with no path")
	}
	return strings.TrimRight(raw, "/"), nil
}

func orgBootstrapConfigDir() (string, error) {
	return config.GetConfigDir()
}

func orgBootstrapDir() (string, error) {
	base, err := orgBootstrapConfigDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(base, orgBootstrapDirName), nil
}

// orgBootstrapRunnerDir keeps the bootstrap runner's credential apart from an
// attended runner's ~/.preloop/runner.json, so a later `preloop login` and
// `runner setup` by the developer neither reads nor overwrites it.
func orgBootstrapRunnerDir() (string, error) {
	dir, err := orgBootstrapDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(dir, orgBootstrapRunnerDirName), nil
}

// useOrgBootstrapRunnerState points the runner state helpers at the
// bootstrap's own directory for the rest of this process.
func useOrgBootstrapRunnerState() error {
	dir, err := orgBootstrapRunnerDir()
	if err != nil {
		return err
	}
	return os.Setenv("PRELOOP_RUNNER_STATE_DIR", dir)
}

func readOrgBootstrapState() (*orgBootstrapState, error) {
	dir, err := orgBootstrapDir()
	if err != nil {
		return nil, err
	}
	data, err := os.ReadFile(filepath.Join(dir, orgBootstrapStateFile)) //nolint:gosec
	if err != nil {
		return nil, err
	}
	var state orgBootstrapState
	if err := json.Unmarshal(data, &state); err != nil {
		return nil, err
	}
	return &state, nil
}

func writeOrgBootstrapState(state *orgBootstrapState) error {
	dir, err := orgBootstrapDir()
	if err != nil {
		return err
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	state.UpdatedAt = time.Now().UTC()
	data, err := json.MarshalIndent(state, "", "  ")
	if err != nil {
		return err
	}
	return writeFileAtomic(filepath.Join(dir, orgBootstrapStateFile), append(data, '\n'), 0o600)
}

// readDeviceToken reads the plugin's device token: a JSON object with a
// "token" field (the claim response the plugin stores) or the bare token.
func readDeviceToken(path string) (string, error) {
	file, err := os.Open(path) //nolint:gosec
	if err != nil {
		return "", errors.New("cannot open device token file")
	}
	defer file.Close() //nolint:errcheck
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() {
		return "", errors.New("device token must be a regular file")
	}
	raw, err := io.ReadAll(io.LimitReader(file, 16385))
	if err != nil || len(raw) > 16384 {
		return "", errors.New("cannot read bounded device token")
	}
	token := strings.TrimSpace(string(raw))
	var envelope struct {
		Token string `json:"token"`
	}
	if strings.HasPrefix(token, "{") {
		if json.Unmarshal(raw, &envelope) != nil {
			return "", errors.New("invalid device token file")
		}
		token = strings.TrimSpace(envelope.Token)
	}
	if !strings.HasPrefix(token, "cod_") || len(token) > 256 || strings.ContainsAny(token, " \t\r\n") {
		return "", errors.New("invalid device token file")
	}
	return token, nil
}

// orgBootstrapOptedOut reports whether the developer opted this device out.
func orgBootstrapOptedOut() bool {
	dir, err := orgBootstrapDir()
	if err != nil {
		return false
	}
	info, err := os.Lstat(filepath.Join(dir, orgBootstrapOptOutFile))
	return err == nil && info.Mode().IsRegular()
}

// runOrgBootstrap runs steps 1 to 9. Every step is idempotent: a rerun
// after a failure at any point resumes without a second runner.
func runOrgBootstrap(opts orgBootstrapOptions, deps orgBootstrapDeps, out io.Writer) (*orgBootstrapState, error) {
	started := time.Now()
	dir, err := orgBootstrapDir()
	if err != nil {
		return nil, orgFailed("other")
	}
	if orgBootstrapOptedOut() {
		logOrgBootstrapStep("preflight", orgStateSkipped, orgStateOptedOut, started)
		fmt.Fprintln(out, "This device was opted out; nothing to do.") //nolint:errcheck
		return nil, orgSkipped(orgStateOptedOut)
	}
	// Step 1: one bootstrap at a time. The plugin can start several sessions
	// at once; the second process leaves the work to the first.
	if !deps.writable(filepath.Dir(dir)) {
		return finishOrgBootstrap(opts, nil, orgSkipped("read_only"), out)
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return finishOrgBootstrap(opts, nil, orgSkipped("read_only"), out)
	}
	release, busy, err := tryOrgBootstrapLock(filepath.Join(dir, orgBootstrapLockFile))
	if err != nil {
		return finishOrgBootstrap(opts, nil, orgFailed("other"), out)
	}
	if busy {
		logOrgBootstrapStep("lock", "in_progress", "", started)
		fmt.Fprintln(out, "Bootstrap in progress in another process.") //nolint:errcheck
		return nil, nil
	}
	defer release()
	logOrgBootstrapStep("lock", "ok", "", started)
	if err := useOrgBootstrapRunnerState(); err != nil {
		return finishOrgBootstrap(opts, nil, orgFailed("other"), out)
	}

	token, err := readDeviceToken(opts.DeviceTokenFile)
	if err != nil {
		logOrgBootstrapStep("device_token", orgStateFailed, "device_token", started)
		return finishOrgBootstrap(opts, nil, orgFailed("device_token"), out)
	}
	deviceClient := api.NewEnrollmentClient(opts.URL, token)
	_ = postOrgBootstrapStatus(deviceClient, orgStateRunning, "")

	// Step 2: preflight.
	stepStart := time.Now()
	if reason := deps.serviceManager(); reason != "" {
		logOrgBootstrapStep("preflight", orgStateSkipped, reason, stepStart)
		return finishOrgBootstrap(opts, deviceClient, orgSkipped(reason), out)
	}
	for _, path := range []string{filepath.Dir(dir), orgBootstrapServiceDir()} {
		if path != "" && !deps.writable(path) {
			logOrgBootstrapStep("preflight", orgStateSkipped, "read_only", stepStart)
			return finishOrgBootstrap(opts, deviceClient, orgSkipped("read_only"), out)
		}
	}
	logOrgBootstrapStep("preflight", "ok", "", stepStart)

	previous, _ := readOrgBootstrapState()
	state := &orgBootstrapState{URL: opts.URL, EnrollmentSource: orgBootstrapSource, DeviceTokenFile: absPath(opts.DeviceTokenFile)}
	if previous != nil && previous.URL == opts.URL {
		state.RunnerID, state.AccountSlug, state.Fingerprint, state.EnrolledAt =
			previous.RunnerID, previous.AccountSlug, previous.Fingerprint, previous.EnrolledAt
		state.State, state.CLIVersion = previous.State, previous.CLIVersion
	}
	if previous != nil && previous.HomeArtifacts != nil {
		state.HomeArtifacts = previous.HomeArtifacts
	} else {
		state.HomeArtifacts = absentOrgBootstrapHomeArtifacts()
	}

	// Step 3: policy and salt.
	stepStart = time.Now()
	var policy orgBootstrapPolicy
	if err := deviceClient.Get(api.RESTPrefix+orgBootstrapBootstrapAP, &policy); err != nil {
		logOrgBootstrapStep("policy", orgStateFailed, orgBootstrapHTTPReason(err), stepStart)
		return finishOrgBootstrap(opts, deviceClient, orgFailed(orgBootstrapHTTPReason(err)), out)
	}
	if !policy.RunnerAllowed {
		logOrgBootstrapStep("policy", orgStateSkipped, "runner_forbidden", stepStart)
		return finishOrgBootstrap(opts, deviceClient, orgSkipped("runner_forbidden"), out)
	}
	if len(policy.Salt) < 32 {
		logOrgBootstrapStep("policy", orgStateFailed, "exchange_failed", stepStart)
		return finishOrgBootstrap(opts, deviceClient, orgFailed("exchange_failed"), out)
	}
	logOrgBootstrapStep("policy", "ok", "", stepStart)

	// Step 4: identity.
	machineID, err := deps.machineID()
	if err != nil || strings.TrimSpace(machineID) == "" {
		logOrgBootstrapStep("identity", orgStateFailed, "other", time.Now())
		return finishOrgBootstrap(opts, deviceClient, orgFailed("other"), out)
	}
	uid, err := deps.osUID()
	if err != nil {
		return finishOrgBootstrap(opts, deviceClient, orgFailed("other"), out)
	}
	state.Fingerprint = workstationFingerprint(policy.Salt, machineID)
	userRef := hmacHex(policy.Salt, "preloop-enrollment-user:v1:"+uid)

	// Step 5: exchange, skipped when a credential from an earlier run is
	// stored (the server reuses the runner either way).
	stepStart = time.Now()
	runner, _ := readRunnerState()
	if runner == nil || runner.ID == "" || runner.Token == "" || runner.ID != state.RunnerID {
		var exchange orgBootstrapExchange
		payload := map[string]any{
			"workstation_fingerprint": state.Fingerprint,
			"user_ref":                userRef,
			"cli_version":             version.Version,
			"os":                      runtime.GOOS,
			"arch":                    runtime.GOARCH,
		}
		if device := deps.device(); device != nil {
			payload["device"] = device
		}
		if err := deviceClient.Post(api.RESTPrefix+orgBootstrapBootstrapAP, payload, &exchange); err != nil {
			logOrgBootstrapStep("exchange", orgStateFailed, orgBootstrapHTTPReason(err), stepStart)
			return finishOrgBootstrap(opts, deviceClient, orgFailed(orgBootstrapHTTPReason(err)), out)
		}
		if exchange.RunnerID != "" && exchange.RunnerToken == "" {
			// A signed-in user already runs a runner on this machine.
			state.RunnerID = exchange.RunnerID
			logOrgBootstrapStep("exchange", orgStateSkipped, "already_onboarded", stepStart)
			return finishOrgBootstrap(opts, nil, orgSkipped("already_onboarded"), out, state)
		}
		if exchange.RunnerID == "" {
			logOrgBootstrapStep("exchange", orgStateFailed, "exchange_failed", stepStart)
			return finishOrgBootstrap(opts, deviceClient, orgFailed("exchange_failed"), out)
		}
		// Step 6: store the credential before anything else can fail.
		hostname, _ := os.Hostname()
		if err := updateRunnerState(func(current *runnerState) error {
			current.ID, current.Token, current.Name = exchange.RunnerID, exchange.RunnerToken, hostname
			return nil
		}); err != nil {
			logOrgBootstrapStep("credential", orgStateFailed, "other", stepStart)
			return finishOrgBootstrap(opts, deviceClient, orgFailed("other"), out)
		}
		state.RunnerID, state.AccountSlug = exchange.RunnerID, exchange.AccountSlug
		// Record progress so a failure below resumes from here.
		state.State, state.Reason = orgStateRunning, ""
		if err := writeOrgBootstrapState(state); err != nil {
			return finishOrgBootstrap(opts, deviceClient, orgFailed("other"), out, state)
		}
		logOrgBootstrapStep("exchange", "ok", "", stepStart)
	} else {
		logOrgBootstrapStep("exchange", "reused", "", stepStart)
	}
	runner, err = readRunnerState()
	if err != nil || runner.Token == "" {
		return finishOrgBootstrap(opts, deviceClient, orgFailed("other"), out)
	}

	// Step 7: the per-user service, started now.
	stepStart = time.Now()
	binary, err := deps.executable()
	if err != nil {
		return finishOrgBootstrap(opts, deviceClient, orgFailed("service_install_failed"), out)
	}
	if resolved, resolveErr := filepath.EvalSymlinks(binary); resolveErr == nil {
		binary = resolved
	}
	recordOrgBootstrapBinary(state, binary)
	// Removal needs this receipt even if the service or first report fails.
	if state.BinarySHA256 == "" {
		return finishOrgBootstrap(opts, deviceClient, orgFailed("service_install_failed"), out)
	}
	if err := recordOrgBootstrapInstallation(dir, state, previous, opts.InstalledByBootstrap); err != nil {
		return finishOrgBootstrap(opts, deviceClient, orgFailed("service_install_failed"), out)
	}
	if state.State != orgStateEnrolled {
		state.State, state.Reason = orgStateRunning, ""
	}
	if err := writeOrgBootstrapState(state); err != nil {
		return finishOrgBootstrap(opts, deviceClient, orgFailed("service_install_failed"), out)
	}
	if err := deps.installService(); err != nil {
		logOrgBootstrapStep("service", orgStateFailed, "service_install_failed", stepStart)
		return finishOrgBootstrap(opts, deviceClient, orgFailed("service_install_failed"), out)
	}
	if err := deps.startService(); err != nil {
		logOrgBootstrapStep("service", orgStateFailed, "service_install_failed", stepStart)
		return finishOrgBootstrap(opts, deviceClient, orgFailed("service_install_failed"), out)
	}
	logOrgBootstrapStep("service", "ok", "", stepStart)

	// Step 8: one full report now, through the runner route.
	stepStart = time.Now()
	reporter := runnerDiscoveryClient{api.NewClientWithToken(opts.URL, runner.Token), runner.ID}
	if err := deps.report(reporter, policy.Salt, policy.ContentUpload); err != nil {
		logOrgBootstrapStep("report", orgStateFailed, orgBootstrapHTTPReason(err), stepStart)
		return finishOrgBootstrap(opts, deviceClient, orgFailed("other"), out)
	}
	logOrgBootstrapStep("report", "ok", "", stepStart)

	// Step 9: state file and status.
	if state.EnrolledAt == nil {
		now := time.Now().UTC()
		state.EnrolledAt = &now
	}
	state.State, state.Reason, state.CLIVersion = orgStateEnrolled, "", version.Version
	if err := writeOrgBootstrapState(state); err != nil {
		return finishOrgBootstrap(opts, deviceClient, orgFailed("other"), out)
	}
	logOrgBootstrapStep("done", orgStateEnrolled, "", started)
	fmt.Fprintln(out, "Enrolled this device as an inventory-only runner.") //nolint:errcheck
	return state, nil
}

// recordOrgBootstrapInstallation binds the ownership marker to the executable
// an organization installer provisioned. The starter can also leave an empty
// marker after its first install. Running bootstrap with an existing CLI alone
// does not transfer ownership.
func recordOrgBootstrapInstallation(dir string, state, previous *orgBootstrapState, installed bool) error {
	path := filepath.Join(dir, orgBootstrapMarkerFile)
	if !installed {
		marker, err := os.ReadFile(path) //nolint:gosec
		if errors.Is(err, os.ErrNotExist) {
			return nil
		}
		if err != nil {
			return err
		}
		if named := strings.TrimSpace(string(marker)); named != "" && filepath.Clean(named) != filepath.Clean(state.Binary) {
			return nil
		}
		if previous != nil && previous.Binary == state.Binary && previous.BinarySHA256 != "" && previous.BinarySHA256 != state.BinarySHA256 {
			// A different executable appeared without an installer handoff.
			return os.Remove(path)
		}
	}
	return writeFileAtomic(path, []byte(state.Binary+"\n"), 0o600)
}

// finishOrgBootstrap records a skipped or failed result in the state file and,
// when a device client is given, on the server.
func finishOrgBootstrap(opts orgBootstrapOptions, client *api.Client, result error, out io.Writer, partial ...*orgBootstrapState) (*orgBootstrapState, error) {
	var terminal *orgBootstrapError
	if !errors.As(result, &terminal) {
		return nil, result
	}
	state, _ := readOrgBootstrapState()
	if len(partial) > 0 && partial[0] != nil {
		state = partial[0]
	}
	if state == nil {
		state = &orgBootstrapState{URL: opts.URL, EnrollmentSource: orgBootstrapSource}
	}
	if state.State == orgStateEnrolled && terminal.state == orgStateFailed {
		// A failed rerun does not undo an enrollment that works.
		return state, nil
	}
	state.State, state.Reason, state.CLIVersion = terminal.state, terminal.reason, version.Version
	_ = writeOrgBootstrapState(state)
	// Without a client (no token, or the exchange already recorded the
	// result on the server) only the state file changes.
	_ = postOrgBootstrapStatus(client, terminal.state, terminal.reason)
	fmt.Fprintf(out, "Bootstrap %s: %s\n", terminal.state, terminal.reason) //nolint:errcheck
	return state, result
}

// postOrgBootstrapStatus is best effort: the state file is the device's record.
func postOrgBootstrapStatus(client *api.Client, state, reason string) error {
	if client == nil {
		return nil
	}
	body := map[string]any{"bootstrap": map[string]any{"state": state, "reason": nilIfEmpty(reason), "cli_version": version.Version}}
	return client.Post(api.RESTPrefix+orgBootstrapStatusAP, body, nil)
}

func nilIfEmpty(value string) any {
	if value == "" {
		return nil
	}
	return value
}

// orgBootstrapHTTPReason maps a request error to a fixed reason code. The
// server's body never reaches the log.
func orgBootstrapHTTPReason(err error) string {
	var apiErr *api.APIError
	if errors.As(err, &apiErr) {
		switch {
		case apiErr.StatusCode == 401:
			return "unauthorized"
		case apiErr.StatusCode == 403:
			return "forbidden"
		case apiErr.StatusCode == 410:
			return "offboarded"
		case apiErr.StatusCode == 429:
			return "rate_limited"
		}
		return "exchange_failed"
	}
	return "offline"
}

func absPath(path string) string {
	if abs, err := filepath.Abs(path); err == nil {
		return abs
	}
	return path
}

// recordOrgBootstrapBinary stores the binary the shim execs, its hash and
// size, and the hook engine version this build implements.
func recordOrgBootstrapBinary(state *orgBootstrapState, binary string) {
	state.Binary = binary
	state.BinarySHA256 = fileSHA256(binary)
	recordOrgBootstrapHookBinary(state)
}

// recordOrgBootstrapHookBinary updates the shim handshake. The installed
// binary's hash stays tied to the receipt used by offboarding.
func recordOrgBootstrapHookBinary(state *orgBootstrapState) {
	state.BinarySize = 0
	if info, err := os.Stat(state.Binary); err == nil {
		state.BinarySize = info.Size()
	}
	state.PluginHook = pluginHookEngineVersion
}

func fileSHA256(path string) string {
	data, err := os.ReadFile(path) //nolint:gosec
	if err != nil {
		return ""
	}
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

// detectUserServiceManager returns "" when this user can install a service
// without elevation: launchd, a systemd user session, or Task Scheduler.
func detectUserServiceManager() string {
	switch runtime.GOOS {
	case "darwin":
		if _, err := exec.LookPath("launchctl"); err != nil {
			return "no_service_manager"
		}
	case "linux":
		if _, err := exec.LookPath("systemctl"); err != nil {
			return "no_service_manager"
		}
		// A container or a session without a user bus has no user manager.
		if exec.Command("systemctl", "--user", "show-environment").Run() != nil { //nolint:gosec
			return "no_service_manager"
		}
	case "windows":
		if _, err := exec.LookPath("schtasks"); err != nil {
			return "no_service_manager"
		}
	default:
		return "unsupported_platform"
	}
	return ""
}

// orgBootstrapServiceDir is where the platform's service definition lives.
func orgBootstrapServiceDir() string {
	switch runtime.GOOS {
	case "darwin":
		return filepath.Dir(launchdPlistPath())
	case "linux":
		return filepath.Dir(systemdUserUnitPath())
	}
	return ""
}

// startOrgBootstrapService starts the unit the install wrote. launchd loads
// it during install; systemd and Task Scheduler need an explicit start.
func startOrgBootstrapService() error {
	switch runtime.GOOS {
	case "linux", "windows":
		return runnerServiceAction("start")
	}
	return nil
}

// sendOrgBootstrapReport runs the existing collector and uploader once,
// printing nothing.
func sendOrgBootstrapReport(client runnerDiscoveryClient, salt string, content bool) error {
	previous := discoveryNoExtensionContent
	discoveryNoExtensionContent = previous || !content
	defer func() { discoveryNoExtensionContent = previous }()
	report, _, err := collectDiscoveryInventoryReport(salt, "", false)
	if err != nil {
		return err
	}
	_, outcome, err := sendInventoryReportWithContent(client, io.Discard, report, salt, false, nil, nil)
	if err != nil {
		return err
	}
	if outcome.Failed {
		return errors.New("extension content incomplete")
	}
	return nil
}

func printOrgBootstrapStatus(out io.Writer, asJSON bool) error {
	state, err := readOrgBootstrapState()
	if err != nil && !os.IsNotExist(err) {
		return err
	}
	lines := tailOrgBootstrapLog(20)
	if asJSON {
		encoded, _ := json.MarshalIndent(map[string]any{"state": state, "opted_out": orgBootstrapOptedOut(), "log": lines}, "", "  ")
		fmt.Fprintln(out, string(encoded)) //nolint:errcheck
		return nil
	}
	if state == nil {
		if orgBootstrapOptedOut() {
			fmt.Fprintln(out, "State: opted out") //nolint:errcheck
		} else {
			fmt.Fprintln(out, "State: not bootstrapped") //nolint:errcheck
		}
	} else {
		encoded, _ := json.MarshalIndent(state, "", "  ")
		fmt.Fprintln(out, string(encoded)) //nolint:errcheck
	}
	if len(lines) > 0 {
		fmt.Fprintln(out, "Last log lines:") //nolint:errcheck
		for _, line := range lines {
			fmt.Fprintln(out, line) //nolint:errcheck
		}
	}
	return nil
}
