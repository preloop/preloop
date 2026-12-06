package cmd

// Inventory-only runner mode: `preloop runner fg --org-bootstrap`, the
// service an organization bootstrap installs. It keeps the heartbeat
// connection, runs the discovery worker and the enforcement sync, advertises
// no flow capability and accepts no work. The server refuses jobs for these
// runners as well; this side does not depend on that.
//
// It removes itself on an offboard frame, a 410 on an inventory route, or a
// credential rejected with 401 on three polls at least an hour apart.

import (
	"errors"
	"fmt"
	"io"
	"os"
	"os/signal"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/api"
)

// runnerInventoryOnly is set for the life of an --org-bootstrap process.
var runnerInventoryOnly atomic.Bool

// orgOffboardReason is set once a removal signal arrived; "" otherwise.
var orgOffboardReason atomic.Value

// orgOffboardSignal wakes the foreground loop when a removal is due.
type orgOffboardSignal struct{}

func (orgOffboardSignal) String() string { return "org offboard" }
func (orgOffboardSignal) Signal()        {}

// orgRunnerInterrupt is the foreground loop's interrupt channel in this mode.
var orgRunnerInterrupt chan os.Signal

// requestOrgOffboard records why the runner must remove itself and stops the
// foreground loop. Later requests keep the first reason.
func requestOrgOffboard(reason string) {
	if !runnerInventoryOnly.Load() {
		return
	}
	if current, _ := orgOffboardReason.Load().(string); current != "" {
		return
	}
	orgOffboardReason.Store(reason)
	if orgRunnerInterrupt != nil {
		select {
		case orgRunnerInterrupt <- orgOffboardSignal{}:
		default:
		}
	}
}

// orgRevocationTracker counts consecutive 401 answers at least an hour
// apart. A 410 means the server offboarded the device.
type orgRevocationTracker struct {
	mu    sync.Mutex
	count int
	last  time.Time
}

const (
	orgRevocationSpacing = time.Hour
	orgRevocationLimit   = 3
)

// observe returns the removal reason the answer calls for, or "".
func (t *orgRevocationTracker) observe(now time.Time, err error) string {
	t.mu.Lock()
	defer t.mu.Unlock()
	if err == nil {
		t.count, t.last = 0, time.Time{}
		return ""
	}
	var apiErr *api.APIError
	if !errors.As(err, &apiErr) {
		// Offline or a transport failure says nothing about the credential.
		return ""
	}
	switch apiErr.StatusCode {
	case 410:
		return "offboard"
	case 401:
		if t.count == 0 || now.Sub(t.last) >= orgRevocationSpacing {
			t.count++
			t.last = now
		}
		if t.count >= orgRevocationLimit {
			return "revoked"
		}
	}
	return ""
}

var orgRevocation = &orgRevocationTracker{}

// observeOrgRunnerAnswer feeds an inventory route answer to the tracker.
// It does nothing outside inventory-only mode.
func observeOrgRunnerAnswer(err error) {
	if !runnerInventoryOnly.Load() {
		return
	}
	if reason := orgRevocation.observe(time.Now(), err); reason != "" {
		requestOrgOffboard(reason)
	}
}

// orgRunnerProbeEvery is how often the runner checks its own credential.
var orgRunnerProbeEvery = time.Hour

func startOrgRunnerProbe(client *api.Client, runnerID string) func() {
	stop := make(chan struct{})
	go func() {
		ticker := time.NewTicker(orgRunnerProbeEvery)
		defer ticker.Stop()
		for {
			select {
			case <-stop:
				return
			case <-ticker.C:
			}
			var policy runnerDiscoveryPolicy
			observeOrgRunnerAnswer(client.Get(api.RESTPrefix+"/runners/"+runnerID+"/discovery-policy", &policy))
		}
	}()
	return func() { close(stop) }
}

// inventoryOnlyHeartbeat is the heartbeat of an inventory-only runner: the
// discovery schedule and device identity, and no flow capability.
func inventoryOnlyHeartbeat() map[string]any {
	msg := map[string]any{
		"type":                   "heartbeat",
		"inventory_only":         true,
		"docker_available":       false,
		"host_exec_profiles":     []any{},
		"authorized_directories": []any{},
		"discovery_failure":      lastRunnerDiscoveryFailure.Load(),
		"discovery_status":       lastRunnerDiscoveryStatus.Load(),
	}
	addRunnerFingerprint(msg)
	return msg
}

// runOrgBootstrapRunner is `runner fg --org-bootstrap`.
func runOrgBootstrapRunner(cmd *cobra.Command) error {
	out := cmd.OutOrStdout()
	if FlagToken != "" || FlagProfile != "" || FlagAccount != "" {
		return errors.New("--org-bootstrap runs with the bootstrap credential only")
	}
	state, err := readOrgBootstrapState()
	if err != nil || !orgBootstrapRunnerCanStart(state) {
		// The bootstrap was removed while the service stayed behind: clean
		// up rather than restart forever.
		fmt.Fprintln(out, "No organization bootstrap on this device; removing the service.") //nolint:errcheck
		return removeOrgBootstrap(orgStateOffboarded, true, out)
	}
	if err := useOrgBootstrapRunnerState(); err != nil {
		return err
	}
	FlagURL = state.URL
	runner, err := readRunnerState()
	if err != nil || runner.ID == "" || runner.Token == "" {
		return removeOrgBootstrap(orgStateOffboarded, true, out)
	}
	runnerInventoryOnly.Store(true)
	runnerFingerprint.Store(state.Fingerprint)
	logOrgBootstrapStep("runner", "started", "", time.Time{})

	client := api.NewClientWithToken(state.URL, runner.Token)
	orgRunnerInterrupt = make(chan os.Signal, 2)
	signal.Notify(orgRunnerInterrupt, os.Interrupt, syscall.SIGTERM)
	defer signal.Stop(orgRunnerInterrupt)

	stopDiscovery := startRunnerDiscovery(runner)
	defer stopDiscovery()
	stopEnforcement := startRunnerEnforcement(client, runner)
	defer stopEnforcement()
	stopProbe := startOrgRunnerProbe(client, runner.ID)
	defer stopProbe()
	stopSelfUpdate := startOrgSelfUpdate(state.URL, restartOrgRunnerAfterUpdate)
	defer stopSelfUpdate()

	fmt.Fprintf(out, "Inventory-only runner %s connecting...\n", runner.ID) //nolint:errcheck
	if err := runnerForegroundLoop(runner, orgRunnerInterrupt, out, 1); err != nil {
		return err
	}
	return finishOrgRunner(out)
}

// orgBootstrapRunnerCanStart allows the service to start before the first
// discovery report finishes, and to restart if that report fails. The binary
// receipt is written after the credential and before installing the service.
func orgBootstrapRunnerCanStart(state *orgBootstrapState) bool {
	if state.EnrollmentSource != orgBootstrapSource {
		return false
	}
	return state.State == orgStateEnrolled ||
		((state.State == orgStateRunning || state.State == orgStateFailed) && state.BinarySHA256 != "")
}

// finishOrgRunner removes the bootstrap when a removal signal ended the loop.
func finishOrgRunner(out io.Writer) error {
	reason, _ := orgOffboardReason.Load().(string)
	if reason == "" {
		return nil
	}
	logOrgBootstrapStep("runner", "offboard", reason, time.Time{})
	return removeOrgBootstrap(orgStateOffboarded, true, out)
}
