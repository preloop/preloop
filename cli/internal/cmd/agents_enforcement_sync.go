package cmd

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/user"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/spf13/cobra"
)

const enforcementOverlayPath = "/agents/extension-policy/claude_code"

// deviceOverlay mirrors the server's DeviceOverlay response.
type deviceOverlay struct {
	Action             string  `json:"action"`
	Platform           string  `json:"platform"`
	TargetPath         string  `json:"target_path"`
	SettingsJSON       *string `json:"settings_json"`
	PolicyRevisionHash *string `json:"policy_revision_hash"`
	Reason             *string `json:"reason"`
}

// enforcementDelivery is what a device reports after applying an overlay.
type enforcementDelivery struct {
	WorkstationFingerprint string  `json:"workstation_fingerprint"`
	Platform               string  `json:"platform"`
	State                  string  `json:"state"`
	PolicyRevisionHash     *string `json:"policy_revision_hash"`
	Reason                 *string `json:"reason"`
	TargetPath             *string `json:"target_path"`
}

// enforcementTargetOverride lets tests point delivery at a scratch tree.
var enforcementTargetOverride = ""

func enforcementTarget(platform string) string {
	if enforcementTargetOverride != "" {
		return enforcementTargetOverride
	}
	return extensionOverlayTarget(platform)
}

// applyDeviceOverlay writes or removes the managed overlay exactly as the
// server asked, and never anything else at any other path.
func applyDeviceOverlay(overlay deviceOverlay) enforcementDelivery {
	platform := runtime.GOOS
	target := enforcementTarget(platform)
	result := enforcementDelivery{Platform: platform, TargetPath: &target}
	fail := func(reason string) enforcementDelivery {
		result.State = "not_delivered"
		result.Reason = &reason
		return result
	}
	if overlay.Platform != platform || overlay.TargetPath != extensionOverlayTarget(platform) {
		return fail("server overlay is for a different platform or path")
	}
	if info, err := os.Lstat(target); err == nil && !info.Mode().IsRegular() {
		return fail(target + " exists and is not a regular file; refusing to replace it")
	}
	if overlay.Action == "remove" {
		if err := os.Remove(target); err != nil && !errors.Is(err, fs.ErrNotExist) {
			return fail(privilegeReason("remove", target, err))
		}
		result.State = "removed"
		result.Reason = overlay.Reason
		return result
	}
	if overlay.Action != "write" || overlay.SettingsJSON == nil || overlay.PolicyRevisionHash == nil {
		return fail("server sent an incomplete overlay")
	}
	body := *overlay.SettingsJSON
	digest := sha256.Sum256([]byte(body))
	if hex.EncodeToString(digest[:]) != *overlay.PolicyRevisionHash {
		return fail("overlay bytes do not match their revision hash")
	}
	keys, err := validateExtensionSettings(body)
	if err != nil {
		return fail("overlay rejected: " + err.Error())
	}
	if slices.Contains(keys, "allowManagedHooksOnly") && !managedPreloopHookPresent(target) {
		// Onboarding installs Preloop's approval hook in user settings, which
		// allowManagedHooksOnly would silently switch off together with every
		// approval gate on this device.
		return fail("managed hooks only would disable this device's Preloop approval hook: deploy the Preloop managed hook bundle to Claude Code managed settings first")
	}
	result.PolicyRevisionHash = overlay.PolicyRevisionHash
	if current, err := os.ReadFile(target); err == nil && string(current) == body {
		result.State = "delivered"
		return result
	}
	if err := writeOverlayAtomically(target, []byte(body)); err != nil {
		return fail(privilegeReason("write", target, err))
	}
	result.State = "delivered"
	return result
}

// managedPreloopHookPresent reports whether a managed settings source other
// than our overlay registers the Preloop permission hook.
func managedPreloopHookPresent(target string) bool {
	dir := filepath.Dir(target)
	sources := []string{filepath.Join(filepath.Dir(dir), "managed-settings.json")}
	if entries, err := os.ReadDir(dir); err == nil {
		for _, entry := range entries {
			if entry.Name() != filepath.Base(target) && strings.HasSuffix(entry.Name(), ".json") {
				sources = append(sources, filepath.Join(dir, entry.Name()))
			}
		}
	}
	for _, path := range sources {
		data, err := os.ReadFile(path)
		if err != nil {
			continue
		}
		var doc struct {
			Hooks map[string][]struct {
				Hooks []struct {
					Command string `json:"command"`
				} `json:"hooks"`
			} `json:"hooks"`
		}
		if json.Unmarshal(data, &doc) != nil {
			continue
		}
		for _, group := range doc.Hooks["PreToolUse"] {
			for _, hook := range group.Hooks {
				if strings.Contains(hook.Command, "permission-hook") {
					return true
				}
			}
		}
	}
	return false
}

func writeOverlayAtomically(target string, body []byte) error {
	dir := filepath.Dir(target)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return err
	}
	tmp, err := os.CreateTemp(dir, ".preloop-extensions-*.json")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	if _, err := tmp.Write(body); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Chmod(0o644); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	return os.Rename(tmp.Name(), target)
}

// privilegeReason turns a filesystem error into the next step for a person.
func privilegeReason(verb, target string, err error) string {
	if errors.Is(err, fs.ErrPermission) {
		name := "this user"
		if current, lookupErr := user.Current(); lookupErr == nil {
			name = current.Username
		}
		hint := "run `sudo preloop agents enforcement sync` once, or run the Preloop runner as a system service"
		if runtime.GOOS == "windows" {
			hint = "run `preloop agents enforcement sync` from an administrator prompt"
		}
		return fmt.Sprintf("cannot %s %s as %s (needs administrator): %s", verb, target, name, hint)
	}
	return fmt.Sprintf("cannot %s %s: %v", verb, target, err)
}

// syncExtensionEnforcement fetches, applies and reports the overlay once.
func syncExtensionEnforcement(client *api.Client, fingerprint string) (enforcementDelivery, error) {
	var overlay deviceOverlay
	if err := client.Get(api.RESTPrefix+enforcementOverlayPath+"/device-overlay?platform="+runtime.GOOS, &overlay); err != nil {
		return enforcementDelivery{}, err
	}
	result := applyDeviceOverlay(overlay)
	result.WorkstationFingerprint = fingerprint
	if fingerprint == "" {
		return result, errors.New("no workstation identity; delivery applied but not reported")
	}
	if err := client.Post(api.RESTPrefix+enforcementOverlayPath+"/deliveries", result, nil); err != nil {
		return result, err
	}
	return result, nil
}

// runnerEnforcement refreshes the overlay from the resident runner.
type runnerEnforcement struct {
	mu       sync.Mutex
	last     time.Time
	reported string
	running  bool
}

const runnerEnforcementEvery = 10 * time.Minute

var runnerEnforcementState runnerEnforcement

// maybeSync runs a sync in the background at most every ten minutes and
// reports only when the outcome changes, so a steady state costs one GET.
func (r *runnerEnforcement) maybeSync(client *api.Client, fingerprint string, now time.Time) {
	r.mu.Lock()
	if r.running || (!r.last.IsZero() && now.Sub(r.last) < runnerEnforcementEvery) || client == nil || fingerprint == "" {
		r.mu.Unlock()
		return
	}
	r.running, r.last = true, now
	r.mu.Unlock()
	go func() {
		defer func() {
			r.mu.Lock()
			r.running = false
			r.mu.Unlock()
		}()
		var overlay deviceOverlay
		if err := client.Get(api.RESTPrefix+enforcementOverlayPath+"/device-overlay?platform="+runtime.GOOS, &overlay); err != nil {
			return
		}
		result := applyDeviceOverlay(overlay)
		result.WorkstationFingerprint = fingerprint
		key, _ := json.Marshal(result)
		r.mu.Lock()
		same := r.reported == string(key)
		r.mu.Unlock()
		if same {
			return
		}
		if err := client.Post(api.RESTPrefix+enforcementOverlayPath+"/deliveries", result, nil); err == nil {
			r.mu.Lock()
			r.reported = string(key)
			r.mu.Unlock()
		}
	}()
}

// startRunnerEnforcement keeps the overlay current while a resident runner
// runs. Ephemeral runners are flow workers, not governed devices.
func startRunnerEnforcement(client *api.Client) func() {
	if runnerOnce.registersEphemeral() {
		return func() {}
	}
	stop := make(chan struct{})
	go func() {
		ticker := time.NewTicker(time.Minute)
		defer ticker.Stop()
		for {
			fingerprint, _ := runnerFingerprint.Load().(string)
			runnerEnforcementState.maybeSync(client, fingerprint, time.Now())
			select {
			case <-stop:
				return
			case <-ticker.C:
			}
		}
	}()
	return func() { close(stop) }
}

func newAgentsEnforcementCmd() *cobra.Command {
	group := &cobra.Command{Use: "enforcement", Short: "Apply the account's extension enforcement on this device"}
	sync := &cobra.Command{
		Use:   "sync",
		Short: "Write or remove the Claude Code managed overlay and report the result",
		Long: `Fetch this account's extension enforcement for this device, write it to the
Claude Code managed-settings drop-in (or remove it when enforcement is off),
and report the delivered revision to Preloop.

Writing the managed-settings directory needs administrator rights. When the
file cannot be written, the device is reported as not delivered with the
reason. The resident runner repeats this every ten minutes.`,
		Args: cobra.NoArgs,
		RunE: func(cmd *cobra.Command, _ []string) error {
			client, err := api.NewClient(FlagToken, FlagURL)
			if err != nil {
				return err
			}
			result, err := syncExtensionEnforcement(client, runnerWorkstationFingerprint(client))
			out := cmd.OutOrStdout()
			switch result.State {
			case "delivered":
				fmt.Fprintf(out, "Delivered revision %s to %s\n", (*result.PolicyRevisionHash)[:12], *result.TargetPath)
			case "removed":
				fmt.Fprintf(out, "No enforcement for this device; %s is absent\n", *result.TargetPath)
			case "not_delivered":
				fmt.Fprintf(out, "Not delivered: %s\n", *result.Reason)
			}
			if err != nil {
				return err
			}
			if result.State == "not_delivered" {
				return &exitCodeError{code: 3, message: "enforcement not delivered"}
			}
			return nil
		},
	}
	group.AddCommand(sync)
	return group
}
