package cmd

import (
	"io"
	"os"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
)

func setInventoryOnly(t *testing.T) {
	t.Helper()
	runnerInventoryOnly.Store(true)
	orgOffboardReason.Store("")
	priorTracker, priorInterrupt := orgRevocation, orgRunnerInterrupt
	orgRevocation = &orgRevocationTracker{}
	orgRunnerInterrupt = make(chan os.Signal, 2)
	t.Cleanup(func() {
		runnerInventoryOnly.Store(false)
		orgOffboardReason.Store("")
		orgRevocation, orgRunnerInterrupt = priorTracker, priorInterrupt
	})
}

// protects=the revoked-credential rule: three 401s at least an hour apart
// remove the device, a 410 removes it at once; fails_when=401s inside an hour
// count separately, a success does not reset the count, an offline error
// counts, or a 410 waits; no_claim=time is passed in, no clock runs.
func TestOrgRevocationTracker(t *testing.T) {
	unauthorized := &api.APIError{StatusCode: 401}
	start := time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)
	tracker := &orgRevocationTracker{}
	for i, at := range []time.Duration{0, 10 * time.Minute, 50 * time.Minute, 61 * time.Minute} {
		if got := tracker.observe(start.Add(at), unauthorized); got != "" {
			t.Fatalf("401 #%d inside the spacing removed the device", i)
		}
	}
	if got := tracker.observe(start.Add(122*time.Minute), unauthorized); got != "revoked" {
		t.Fatalf("third spaced 401 = %q", got)
	}

	tracker = &orgRevocationTracker{}
	tracker.observe(start, unauthorized)
	tracker.observe(start.Add(time.Hour), unauthorized)
	tracker.observe(start.Add(90*time.Minute), nil)
	if got := tracker.observe(start.Add(3*time.Hour), unauthorized); got != "" {
		t.Fatal("a success did not reset the count")
	}
	if got := tracker.observe(start.Add(4*time.Hour), os.ErrDeadlineExceeded); got != "" {
		t.Fatal("an offline error counted")
	}
	if got := (&orgRevocationTracker{}).observe(start, &api.APIError{StatusCode: 410}); got != "offboard" {
		t.Fatalf("410 = %q", got)
	}
	if got := (&orgRevocationTracker{}).observe(start, &api.APIError{StatusCode: 503}); got != "" {
		t.Fatalf("503 = %q", got)
	}
}

// protects=an inventory route answer of 410 wakes the foreground loop for
// removal, and nothing happens outside inventory-only mode; fails_when=an
// attended runner reacts, or the inventory runner ignores it;
// no_claim=drives observeOrgRunnerAnswer directly, as the discovery worker
// and hourly probe do.
func TestOrgRunnerGoneAnswerRequestsOffboard(t *testing.T) {
	observeOrgRunnerAnswer(&api.APIError{StatusCode: 410})
	if reason, _ := orgOffboardReason.Load().(string); reason != "" {
		t.Fatal("attended runner requested removal")
	}
	setInventoryOnly(t)
	observeOrgRunnerAnswer(&api.APIError{StatusCode: 410})
	if reason, _ := orgOffboardReason.Load().(string); reason != "offboard" {
		t.Fatalf("reason = %q", reason)
	}
	select {
	case sig := <-orgRunnerInterrupt:
		if _, ok := sig.(orgOffboardSignal); !ok {
			t.Fatalf("signal = %v", sig)
		}
	default:
		t.Fatal("foreground loop not woken")
	}
}

// protects=an offboard frame ends an inventory-only session cleanly and
// records the reason; job frames are ignored (inventory only, device side);
// fails_when=the session keeps running, returns an error, or starts a job;
// no_claim=the server is a websocket fake; credential reads are caught
// through the seams failCredentialReads replaces; the server-side refusal to lease
// is tested in the backend suite.
func TestOrgRunnerSessionOffboardFrameAndNoJobs(t *testing.T) {
	setInventoryOnly(t)
	failCredentialReads(t)
	server, messages, send := jobServer(t, map[string]any{"type": "hello"})
	priorURL := FlagURL
	FlagURL = server.URL
	t.Cleanup(func() { FlagURL = priorURL })
	jobs := newRunnerJobs(1)
	stopped := make(chan error, 1)
	go func() {
		stopped <- runRunnerSession(dialJobServer(t, server), make(chan os.Signal), io.Discard, jobs)
	}()
	first := <-messages
	if first["inventory_only"] != true || first["docker_available"] != false {
		t.Fatalf("heartbeat = %v", first)
	}
	if profiles, _ := first["host_exec_profiles"].([]any); len(profiles) != 0 {
		t.Fatalf("heartbeat advertises host exec: %v", first["host_exec_profiles"])
	}
	if _, ok := first["harness_inventory"]; ok {
		t.Fatal("heartbeat advertises harness inventory")
	}
	send <- map[string]any{"type": "job", "job": concurrencyJob("exec-should-not-run")}
	send <- map[string]any{"type": "offboard"}
	select {
	case err := <-stopped:
		if err != nil {
			t.Fatalf("session ended with %v", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("offboard frame did not end the session")
	}
	if len(jobs.ids()) != 0 {
		t.Fatalf("inventory-only runner started %v", jobs.ids())
	}
	if reason, _ := orgOffboardReason.Load().(string); reason != "offboard" {
		t.Fatalf("reason = %q", reason)
	}
}

// protects=an offboard frame, a 410 and three spaced 401s each lead to the
// same removal (criterion 11, device side); fails_when=any reason leaves the
// service, credential or state behind; no_claim=service manager calls are
// fakes; each reason is injected at the point the runner records it.
func TestOrgRunnerRemovalSignalsRemoveTheSame(t *testing.T) {
	for _, reason := range []string{"offboard", "gone", "revoked"} {
		t.Run(reason, func(t *testing.T) {
			f := newOrgTestFixture(t)
			if _, err := f.run(t); err != nil {
				t.Fatal(err)
			}
			setInventoryOnly(t)
			switch reason {
			case "offboard":
				requestOrgOffboard("offboard")
			case "gone":
				observeOrgRunnerAnswer(&api.APIError{StatusCode: 410})
			case "revoked":
				start := time.Now()
				for i := 0; i < 3; i++ {
					if got := orgRevocation.observe(start.Add(time.Duration(i)*time.Hour), &api.APIError{StatusCode: 401}); got != "" {
						requestOrgOffboard(got)
					}
				}
			}
			fromService := false
			orgRemoval.removeService = func(service bool) error {
				fromService = service
				return os.Remove(orgTestServicePath(t))
			}
			if err := finishOrgRunner(io.Discard); err != nil {
				t.Fatal(err)
			}
			if !fromService {
				t.Error("removal did not run as the service")
			}
			dir, _ := orgBootstrapDir()
			if _, err := os.Stat(dir); !os.IsNotExist(err) {
				t.Errorf("state remains: %v", err)
			}
			if _, err := os.Stat(orgTestServicePath(t)); !os.IsNotExist(err) {
				t.Errorf("service remains: %v", err)
			}
			_, _, _, statuses := f.server.snapshot()
			if statuses[len(statuses)-1] != orgStateOffboarded {
				t.Errorf("statuses = %v", statuses)
			}
		})
	}
}

// protects=a service left behind without its state removes itself instead of
// restarting forever; fails_when=it connects or exits leaving the unit;
// no_claim=service manager calls are fakes.
func TestOrgRunnerWithoutStateRemovesService(t *testing.T) {
	newOrgTestFixture(t)
	path := orgTestServicePath(t)
	if err := os.MkdirAll(dirOf(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte("runner fg "+orgBootstrapServiceFlag+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := runOrgBootstrapRunner(runnerFgCmd); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatalf("service remains: %v", err)
	}
}

// protects=the service can start after the binary receipt is recorded;
// fails_when=the runner mistakes the first report's pending or failed state
// for removal; no_claim=no operating system service is started.
func TestOrgRunnerCanStartWithPersistedBootstrapReceipt(t *testing.T) {
	for _, bootstrapState := range []string{orgStateRunning, orgStateFailed} {
		state := &orgBootstrapState{State: bootstrapState, EnrollmentSource: orgBootstrapSource}
		if orgBootstrapRunnerCanStart(state) {
			t.Errorf("allowed startup before service installation for %s", bootstrapState)
		}
		state.BinarySHA256 = "synthetic-checksum"
		if !orgBootstrapRunnerCanStart(state) {
			t.Errorf("rejected service startup for %s", bootstrapState)
		}
	}
}

func dirOf(path string) string {
	for i := len(path) - 1; i >= 0; i-- {
		if os.IsPathSeparator(path[i]) {
			return path[:i]
		}
	}
	return "."
}
