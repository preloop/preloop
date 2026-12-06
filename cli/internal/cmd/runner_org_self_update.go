package cmd

// Self-update of the inventory-only runner (#2867). Once a day the runner
// reads the CLI manifest its instance pins (/install/cli-manifest.json). When
// the running build is older than min_version it downloads the asset for this
// platform, refuses it unless the size and SHA-256 equal the manifest (and,
// where the manifest names a platform signature and the platform tool exists,
// unless the signature verifies), replaces the binary and exits so the
// service manager starts the new build. It never asks the release host for a
// hash: the pin comes from the instance.

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"github.com/preloop/preloop/cli/internal/version"
)

const (
	cliManifestSchema   = "preloop.cli-manifest.v1"
	cliManifestPath     = "/install/cli-manifest.json"
	cliManifestMaxBytes = 64 << 10
	orgSelfUpdateMaxCLI = 256 << 20
)

// orgSelfUpdateEvery is how often the inventory-only runner checks.
var orgSelfUpdateEvery = 24 * time.Hour

// errOrgUpdateRefused marks an asset that failed verification.
var errOrgUpdateRefused = errors.New("CLI asset refused")

type cliManifestSignature struct {
	Kind     string `json:"kind"`
	Identity string `json:"identity"`
}

type cliManifestAsset struct {
	URL       string                `json:"url"`
	SHA256    string                `json:"sha256"`
	Size      int64                 `json:"size"`
	Signature *cliManifestSignature `json:"signature,omitempty"`
}

type cliManifest struct {
	Schema     string                      `json:"schema"`
	Version    string                      `json:"version"`
	MinVersion string                      `json:"min_version"`
	Assets     map[string]cliManifestAsset `json:"assets"`
}

// orgSelfUpdater holds what the check touches, so tests can swap it.
type orgSelfUpdater struct {
	client  *http.Client
	baseURL string
	current string
	dest    string
	// verifySignature checks a platform signature on the file at path; it
	// returns nil when the platform has no tool for kind.
	verifySignature func(path string, sig cliManifestSignature) error
}

func cliManifestPlatform() string { return runtime.GOOS + "-" + runtime.GOARCH }

// allowedAssetURL accepts https, and http only to a loopback host (tests and
// a local stack).
func allowedAssetURL(raw string) bool {
	u, err := url.Parse(raw)
	if err != nil {
		return false
	}
	if u.Scheme == "https" {
		return true
	}
	host := u.Hostname()
	return u.Scheme == "http" && (host == "127.0.0.1" || host == "localhost" || host == "::1")
}

func (u *orgSelfUpdater) get(ctx context.Context, rawURL string, limit int64) ([]byte, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, rawURL, nil)
	if err != nil {
		return nil, err
	}
	resp, err := u.client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close() //nolint:errcheck
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("GET %s: HTTP %d", rawURL, resp.StatusCode)
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, limit+1))
	if err != nil {
		return nil, err
	}
	if int64(len(body)) > limit {
		return nil, fmt.Errorf("GET %s: larger than %d bytes", rawURL, limit)
	}
	return body, nil
}

// check returns whether it replaced the binary at u.dest.
func (u *orgSelfUpdater) check(ctx context.Context) (bool, error) {
	raw, err := u.get(ctx, strings.TrimRight(u.baseURL, "/")+cliManifestPath, cliManifestMaxBytes)
	if err != nil {
		return false, err
	}
	var manifest cliManifest
	if err := json.Unmarshal(raw, &manifest); err != nil || manifest.Schema != cliManifestSchema {
		return false, errors.New("CLI manifest is not " + cliManifestSchema)
	}
	cmp, ok := version.CompareVersions(u.current, manifest.MinVersion)
	if !ok || cmp >= 0 {
		// Current enough, or a dev build ("dev") that is never replaced.
		return false, nil
	}
	asset, found := manifest.Assets[cliManifestPlatform()]
	want := strings.ToLower(asset.SHA256)
	if !found || len(want) != 64 || asset.Size <= 0 || asset.Size > orgSelfUpdateMaxCLI || !allowedAssetURL(asset.URL) {
		return false, errors.New("CLI manifest has no usable asset for " + cliManifestPlatform())
	}
	if !version.CanReplaceBinary(u.dest) {
		return false, fmt.Errorf("cannot replace %s", u.dest)
	}
	body, err := u.get(ctx, asset.URL, asset.Size)
	if err != nil {
		return false, err
	}
	sum := sha256.Sum256(body)
	if int64(len(body)) != asset.Size || hex.EncodeToString(sum[:]) != want {
		return false, fmt.Errorf("%w: checksum_mismatch", errOrgUpdateRefused)
	}
	if asset.Signature != nil {
		if err := u.verifyStaged(body, *asset.Signature); err != nil {
			return false, fmt.Errorf("%w: signature: %v", errOrgUpdateRefused, err)
		}
	}
	if err := version.ReplaceBinary(u.dest, body); err != nil {
		return false, err
	}
	return true, nil
}

// verifyStaged writes body next to the destination and verifies the copy, so
// the tool reads exactly the bytes that will be installed.
func (u *orgSelfUpdater) verifyStaged(body []byte, sig cliManifestSignature) error {
	if u.verifySignature == nil {
		return nil
	}
	tmp, err := os.CreateTemp(filepath.Dir(u.dest), ".preloop-verify-*")
	if err != nil {
		return err
	}
	name := tmp.Name()
	defer os.Remove(name) //nolint:errcheck
	if _, err := tmp.Write(body); err != nil {
		_ = tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	return u.verifySignature(name, sig)
}

// verifyPlatformSignature runs codesign on macOS and Get-AuthenticodeSignature
// on Windows. Elsewhere, or when the tool is missing, it accepts the file:
// the hash pin already holds.
func verifyPlatformSignature(path string, sig cliManifestSignature) error {
	switch {
	case runtime.GOOS == "darwin" && sig.Kind == "apple-notarized":
		codesign, err := exec.LookPath("codesign")
		if err != nil {
			if _, statErr := os.Stat("/usr/bin/codesign"); statErr != nil {
				return nil
			}
			codesign = "/usr/bin/codesign"
		}
		if err := exec.Command(codesign, "--verify", "--strict", path).Run(); err != nil {
			return errors.New("codesign --verify failed")
		}
		out, _ := exec.Command(codesign, "-dv", "--verbose=2", path).CombinedOutput()
		for _, line := range strings.Split(string(out), "\n") {
			if team, ok := strings.CutPrefix(line, "TeamIdentifier="); ok && sig.Identity != "" && strings.TrimSpace(team) == sig.Identity {
				return nil
			}
		}
		return errors.New("team identifier differs")
	case runtime.GOOS == "windows" && sig.Kind == "authenticode":
		ps, err := exec.LookPath("powershell.exe")
		if err != nil {
			return nil
		}
		script := "$s = Get-AuthenticodeSignature -LiteralPath $env:PRELOOP_VERIFY_PATH; " +
			"if ($s.Status -eq 'Valid' -and $s.SignerCertificate) { $s.SignerCertificate.Subject }"
		cmd := exec.Command(ps, "-NoProfile", "-NonInteractive", "-Command", script)
		cmd.Env = append(os.Environ(), "PRELOOP_VERIFY_PATH="+path)
		out, err := cmd.Output()
		if err != nil || sig.Identity == "" || strings.TrimSpace(string(bytes.TrimSpace(out))) != sig.Identity {
			return errors.New("authenticode signature invalid")
		}
	}
	return nil
}

// startOrgSelfUpdate runs the daily check; after a replacement it calls
// restart. The first check waits one interval, so a restart loop cannot
// download repeatedly.
func startOrgSelfUpdate(baseURL string, restart func()) func() {
	dest, err := version.CurrentBinaryPath()
	if err != nil {
		return func() {}
	}
	updater := &orgSelfUpdater{
		client:          &http.Client{Timeout: 10 * time.Minute},
		baseURL:         baseURL,
		current:         version.Version,
		dest:            dest,
		verifySignature: verifyPlatformSignature,
	}
	stop := make(chan struct{})
	go func() {
		ticker := time.NewTicker(orgSelfUpdateEvery)
		defer ticker.Stop()
		for {
			select {
			case <-stop:
				return
			case <-ticker.C:
			}
			started := time.Now()
			ctx, cancel := context.WithTimeout(context.Background(), 15*time.Minute)
			updated, err := updater.check(ctx)
			cancel()
			switch {
			case errors.Is(err, errOrgUpdateRefused):
				logOrgBootstrapStep("self_update", "refused", "checksum_mismatch", started)
			case err != nil:
				logOrgBootstrapStep("self_update", "failed", "download_failed", started)
			case updated:
				if state, readErr := readOrgBootstrapState(); readErr == nil {
					recordOrgBootstrapBinary(state, dest)
					_ = writeOrgBootstrapState(state)
				}
				logOrgBootstrapStep("self_update", "replaced", "", started)
				restart()
				return
			}
		}
	}()
	return func() { close(stop) }
}

// restartOrgRunnerAfterUpdate ends the process so the service manager starts
// the new binary: launchd (KeepAlive) and systemd (Restart=always) relaunch
// on any exit; on Windows the logon task is restarted from a detached child.
func restartOrgRunnerAfterUpdate() {
	if runtime.GOOS == "windows" {
		if dest, err := version.CurrentBinaryPath(); err == nil {
			cmd := exec.Command(dest, "runner", "restart")
			cmd.SysProcAttr = pluginHookDetachAttr()
			_ = cmd.Start()
		}
	}
	os.Exit(0)
}
