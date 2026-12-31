// Package version handles version information and update checks.
package version

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"time"

	"github.com/preloop/preloop/cli/internal/api/paths"
	"github.com/preloop/preloop/cli/internal/config"
	"github.com/preloop/preloop/cli/internal/telemetry"
)

// Build-time variables (set via ldflags).
var (
	// Version is the current CLI version. Build pipelines can override this via ldflags.
	Version = "1.1.0-rc.13"

	// Commit is the git commit hash.
	Commit = "unknown"

	// BuildDate is the build timestamp.
	BuildDate = "unknown"
)

// UserAgent returns the User-Agent value that identifies this CLI build to
// Preloop servers, e.g. "preloop-cli/0.10.0 (darwin; arm64)". It carries no
// user data beyond version and platform; servers use it for adoption metrics
// and support diagnostics.
func UserAgent() string {
	return fmt.Sprintf("preloop-cli/%s (%s; %s)", Version, runtime.GOOS, runtime.GOARCH)
}

// ClientVersionHeader is the HTTP header that carries the bare CLI version
// string (e.g. "0.10.0") alongside User-Agent.
const ClientVersionHeader = "X-Client-Version"

// DeviceName returns this machine's host name, sent as device_name when the
// CLI signs in so the login can be told apart in 'preloop auth sessions
// list'. Empty when the name is unavailable.
func DeviceName() string {
	name, err := os.Hostname()
	if err != nil {
		return ""
	}
	return strings.TrimSpace(name)
}

// SetClientIdentityHeaders sets User-Agent and X-Client-Version on every
// outbound Preloop request so servers can attribute traffic by CLI build.
func SetClientIdentityHeaders(header http.Header) {
	header.Set("User-Agent", UserAgent())
	header.Set(ClientVersionHeader, Version)
}

const (
	// VersionCheckOrigin is the server that receives update checks.
	// Overridable for tests via the package variable below.
	defaultVersionCheckOrigin = "https://preloop.ai"

	// CliVersionCheckPath is the rich check-in endpoint (instance_tracker
	// plugin): carries the install id and platform, plus the configured server
	// address and either cloud credential identifiers or a self-hosted flag.
	CliVersionCheckPath = paths.RESTPrefix + "/cli/version-check"

	// LegacyVersionPath is the pre-0.10 endpoint, used as a fallback when
	// the server does not know the rich one yet.
	LegacyVersionPath = paths.RESTPrefix + "/version"

	// LastCheckFile is the filename for storing last check timestamp.
	LastCheckFile = "last_version_check"

	// CheckInterval is the minimum time between version checks.
	CheckInterval = 24 * time.Hour
)

// VersionCheckOrigin is variable so tests can point it at a local server.
var VersionCheckOrigin = defaultVersionCheckOrigin

// VersionCheckURL is the legacy GET endpoint (kept for the fallback path and
// external references).
var VersionCheckURL = defaultVersionCheckOrigin + LegacyVersionPath

// VersionInfo represents the response from the version check endpoint.
type VersionInfo struct {
	MinClientVersion string `json:"min_client_version"`
	MaxClientVersion string `json:"max_client_version"`
	LatestVersion    string `json:"latest_version"`
	MinVersion       string `json:"min_version"`
	DownloadURL      string `json:"download_url"`
	ReleaseNotes     string `json:"release_notes"`
}

// Accepts reports whether the version satisfies the bounds the instance supplies.
// Older servers may omit either bound.
func (info VersionInfo) Accepts(candidate string) bool {
	// A dev build (X.Y.Z-N-g<sha>) is a few commits past the X.Y.Z tag; it
	// counts as that release, or no instance could accept its own dev CLI.
	candidate = describeBase(candidate)
	if info.MinClientVersion != "" && NormalizeVersion(candidate) != NormalizeVersion(info.MinClientVersion) {
		cmp, ok := CompareVersions(candidate, info.MinClientVersion)
		if !ok || cmp < 0 {
			return false
		}
	}
	if info.MaxClientVersion != "" && NormalizeVersion(candidate) != NormalizeVersion(info.MaxClientVersion) {
		cmp, ok := CompareVersions(candidate, info.MaxClientVersion)
		if !ok || cmp > 0 {
			return false
		}
	}
	return true
}

// CheckForUpdate checks for a new version if a day has passed since the last
// check. A brand-new install (client id created this run) checks immediately
// so first-run adoption is visible without waiting a day.
//
// When telemetry is disabled (PRELOOP_DISABLE_TELEMETRY / DISABLE_VERSION_CHECK)
// no check-in POST happens at all; update notifications are suppressed as a
// consequence, since they are derived from the check-in response. Scripted
// and test runs must leave zero footprint in adoption data.
func CheckForUpdate(urlOverride string) error {
	if telemetry.Disabled() {
		return nil
	}
	// Derive the client id and the first-run flag ONCE and thread both
	// through to the payload. A second GetOrCreateClientIDWithNew call in
	// payload construction would find the id this call just created and
	// report first_run=false on the very first run.
	clientID, firstRun, err := config.GetOrCreateClientIDWithNew()
	if err != nil {
		// Degrade to an anonymous check: the update prompt must still work.
		clientID = ""
		firstRun = false
	}
	if !firstRun && !shouldCheck() {
		return nil
	}

	info, err := fetchVersionInfo(clientID, firstRun)
	if err != nil {
		return err
	}

	// Update last check time
	if err := updateLastCheckTime(); err != nil {
		// Non-fatal, just log in verbose mode
		_ = err
	}

	if UpdateAvailable(Version, info.LatestVersion) {
		offer, err := instanceReleaseInfo(urlOverride, nil)
		if err != nil {
			return err
		}
		if UpdateAvailable(Version, offer.LatestVersion) {
			displayUpdatePrompt(offer)
		}
	}

	return nil
}

// shouldCheck returns true if enough time has passed since the last check.
func shouldCheck() bool {
	lastCheckPath, err := getLastCheckPath()
	if err != nil {
		return true // Check if we can't determine
	}

	data, err := os.ReadFile(lastCheckPath)
	if err != nil {
		return true // Check if file doesn't exist
	}

	lastCheck, err := time.Parse(time.RFC3339, string(data))
	if err != nil {
		return true // Check if parse fails
	}

	return time.Since(lastCheck) > CheckInterval
}

// getLastCheckPath returns the path to the last check timestamp file.
func getLastCheckPath() (string, error) {
	configDir, err := config.GetConfigDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(configDir, LastCheckFile), nil
}

// updateLastCheckTime writes the current time to the last check file.
func updateLastCheckTime() error {
	lastCheckPath, err := getLastCheckPath()
	if err != nil {
		return err
	}

	// Ensure config directory exists
	if err := os.MkdirAll(filepath.Dir(lastCheckPath), 0700); err != nil {
		return err
	}

	return os.WriteFile(lastCheckPath, []byte(time.Now().Format(time.RFC3339)), 0600)
}

// checkInPayload is the body sent to the rich version-check endpoint.
//
// For self-hosted servers, the URL is reduced to its origin and SelfHosted is
// true. Only cloud servers can include a token fingerprint. A bearer token may
// be sent separately when the configured cloud server shares the check-in origin.
type checkInPayload struct {
	ClientID         string `json:"client_id"`
	Version          string `json:"version"`
	OS               string `json:"os"`
	Arch             string `json:"arch"`
	PreloopURL       string `json:"preloop_url,omitempty"`
	TokenFingerprint string `json:"token_fingerprint,omitempty"`
	SelfHosted       bool   `json:"self_hosted,omitempty"`
	// Metadata carries privacy-safe extras: {"first_run": true} on the very
	// first check-in and {"cmd_<category>": N} local command-usage counters
	// (top-level command names only — never arguments or user data).
	Metadata map[string]any `json:"metadata,omitempty"`
}

// tokenFingerprint returns a non-reversible identifier for a credential:
// the first 16 hex chars of its SHA-256. Empty input yields empty output.
func tokenFingerprint(token string) string {
	if token == "" {
		return ""
	}
	sum := sha256.Sum256([]byte(token))
	return hex.EncodeToString(sum[:])[:16]
}

// sameOrigin reports whether two URLs share scheme+host (port included).
func sameOrigin(a, b string) bool {
	ua, errA := url.Parse(a)
	ub, errB := url.Parse(b)
	if errA != nil || errB != nil {
		return false
	}
	return ua.Scheme == ub.Scheme && ua.Host == ub.Host
}

// buildCheckInPayload assembles the check-in body from local state. The
// client id and first-run flag are derived once by the caller (where the id
// is created) and threaded through — re-deriving them here would read
// first_run=false on the very first run. An empty clientID degrades to an
// anonymous payload rather than skipping the check — the update prompt must
// still work on a broken config.
func buildCheckInPayload(clientID string, firstRun bool) (checkInPayload, string) {
	payload := checkInPayload{
		ClientID: clientID,
		Version:  Version,
		OS:       runtime.GOOS,
		Arch:     runtime.GOARCH,
	}

	metadata := map[string]any{}
	if firstRun {
		// The cli_first_run funnel signal: exactly one check-in per install
		// carries it, the one that created the client id.
		metadata["first_run"] = true
	}
	for category, count := range telemetry.Load() {
		metadata["cmd_"+category] = count
	}
	if len(metadata) > 0 {
		payload.Metadata = metadata
	}

	cfg, err := config.Load()
	if err != nil {
		return payload, ""
	}
	configuredURL, err := url.Parse(cfg.ConfiguredAPIURL)
	if err != nil || (configuredURL.Scheme != "https" && configuredURL.Scheme != "http") {
		return payload, ""
	}
	host := strings.TrimSuffix(strings.ToLower(configuredURL.Hostname()), ".")
	if host == "" {
		return payload, ""
	}
	if host != "preloop.ai" && !strings.HasSuffix(host, ".preloop.ai") {
		origin := url.URL{Scheme: configuredURL.Scheme, Host: configuredURL.Host}
		payload.PreloopURL = origin.String()
		payload.SelfHosted = true
		return payload, ""
	}
	payload.PreloopURL = cfg.ConfiguredAPIURL
	payload.TokenFingerprint = tokenFingerprint(cfg.AccessToken)
	return payload, cfg.AccessToken
}

// fetchVersionInfo fetches the latest version information from the server.
// It POSTs the rich check-in first and falls back to the legacy GET when the
// server predates the rich endpoint. clientID and firstRun come from the
// caller's single GetOrCreateClientIDWithNew call (see CheckForUpdate).
func fetchVersionInfo(clientID string, firstRun bool) (*VersionInfo, error) {
	client := &http.Client{
		Timeout: 5 * time.Second,
	}

	payload, accessToken := buildCheckInPayload(clientID, firstRun)
	body, err := json.Marshal(payload)
	if err != nil {
		return nil, fmt.Errorf("failed to encode version check payload: %w", err)
	}

	req, err := http.NewRequest(
		http.MethodPost,
		VersionCheckOrigin+CliVersionCheckPath,
		bytes.NewReader(body),
	)
	if err != nil {
		return nil, fmt.Errorf("failed to build version check request: %w", err)
	}
	req.Header.Set("Content-Type", "application/json")
	SetClientIdentityHeaders(req.Header)
	// Attach auth only when the configured cloud server shares the check-in
	// origin. Self-hosted check-ins do not supply a token.
	if accessToken != "" && sameOrigin(payload.PreloopURL, VersionCheckOrigin) {
		req.Header.Set("Authorization", "Bearer "+accessToken)
	}

	resp, err := client.Do(req)
	if err != nil {
		return nil, fmt.Errorf("failed to check for updates: %w", err)
	}
	defer resp.Body.Close() //nolint:errcheck

	// Older servers don't know the rich endpoint yet.
	if resp.StatusCode == http.StatusNotFound || resp.StatusCode == http.StatusMethodNotAllowed {
		return fetchReleaseInfo(client, VersionCheckOrigin, nil)
	}
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("version check returned status %d", resp.StatusCode)
	}

	info, err := decodeReleaseInfo(resp, false)
	if err != nil {
		return nil, err
	}
	// Counters were delivered with this check-in; start a fresh window.
	telemetry.Reset()
	return info, nil
}

var alphaBetaMarker = regexp.MustCompile(`(?i)(?:^|[.-])(?:alpha|beta)[0-9]*(?:$|[.-])`)

// decodeReleaseInfo enforces the alpha/beta opt-in even on older servers.
func decodeReleaseInfo(resp *http.Response, allowPre bool) (*VersionInfo, error) {
	var info VersionInfo
	if err := json.NewDecoder(resp.Body).Decode(&info); err != nil {
		return nil, fmt.Errorf("failed to parse version info: %w", err)
	}
	if !allowPre {
		parsed, ok := parseSemver(info.LatestVersion)
		if !ok || alphaBetaMarker.MatchString(parsed.pre) {
			info.LatestVersion = ""
		}
	}
	return &info, nil
}

// fetchReleaseInfo reads the CLI release contract from the public GET endpoint.
func fetchReleaseInfo(client *http.Client, origin string, selection url.Values) (*VersionInfo, error) {
	req, err := http.NewRequest(http.MethodGet, strings.TrimRight(origin, "/")+LegacyVersionPath, nil)
	if err != nil {
		return nil, fmt.Errorf("failed to build version check request: %w", err)
	}
	req.URL.RawQuery = selection.Encode()
	if !telemetry.Disabled() {
		SetClientIdentityHeaders(req.Header)
	}

	resp, err := client.Do(req)
	if err != nil {
		return nil, fmt.Errorf("failed to check for updates: %w", err)
	}
	defer resp.Body.Close() //nolint:errcheck

	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("version check returned status %d", resp.StatusCode)
	}

	info, err := decodeReleaseInfo(resp, selection.Get("pre") == "true" || selection.Get("version") != "")
	if err == nil && !info.Accepts(info.LatestVersion) {
		info.LatestVersion = ""
	}
	return info, err
}

// InstanceInfo gets the public compatibility contract without a tracker check-in.
func InstanceInfo(origin string) (*VersionInfo, error) {
	return fetchReleaseInfo(&http.Client{Timeout: 5 * time.Second}, origin, nil)
}

func instanceReleaseInfo(urlOverride string, selection url.Values) (*VersionInfo, error) {
	cfg, err := config.Resolve("", urlOverride)
	if err != nil {
		return nil, err
	}
	return fetchReleaseInfo(&http.Client{Timeout: 5 * time.Second}, cfg.APIURL, selection)
}

// ForceCheck forces a version check regardless of the last check time.
// Even a forced check respects the telemetry opt-out: the check-in POST is
// the telemetry, so there is no way to check without emitting it.
func ForceCheck(pre bool, pinned, urlOverride string) (*VersionInfo, error) {
	if telemetry.Disabled() {
		return nil, fmt.Errorf(
			"update check skipped: telemetry disabled via %s",
			telemetry.DisableTelemetryEnv,
		)
	}
	// The optional tracker handles ordinary check-ins. Explicit release selection
	// belongs to the public release endpoint, including on plugin-enabled servers.
	if pre || pinned != "" {
		query := url.Values{}
		if pre {
			query.Set("pre", "true")
		}
		if pinned != "" {
			query.Set("version", pinned)
		}
		info, err := instanceReleaseInfo(urlOverride, query)
		if err == nil && pinned != "" && NormalizeVersion(info.LatestVersion) != NormalizeVersion(pinned) {
			return nil, fmt.Errorf("no published CLI release with assets for %q", pinned)
		}
		return info, err
	}
	// A forced check on a fresh install IS the first run: the id gets
	// created right here, so the first_run signal is threaded the same way
	// as in CheckForUpdate.
	clientID, firstRun, err := config.GetOrCreateClientIDWithNew()
	if err != nil {
		clientID = ""
		firstRun = false
	}
	if _, err := fetchVersionInfo(clientID, firstRun); err == nil {
		_ = updateLastCheckTime()
	}

	return instanceReleaseInfo(urlOverride, nil)
}

// describeBase returns the tag a git-describe build was cut from: X.Y.Z for
// X.Y.Z-N-g<hex> and X.Y.Z-rc.K for X.Y.Z-rc.K-N-g<hex> (with or without a
// leading v, and with the -dirty mark of an uncommitted tree). Any other
// input is returned unchanged.
func describeBase(v string) string {
	public, _, _ := strings.Cut(strings.TrimPrefix(v, "v"), "+")
	public = strings.TrimSuffix(public, "-dirty")
	core, pre := splitReleaseVersion(public)
	if _, ok := parseGitDescribeDistance(pre); ok {
		return core
	}
	// The distance and hash are the last two dash-separated fields.
	if hashAt := strings.LastIndex(public, "-"); hashAt > 0 {
		if countAt := strings.LastIndex(public[:hashAt], "-"); countAt > 0 {
			if _, ok := parseGitDescribeDistance(public[countAt+1:]); ok {
				return public[:countAt]
			}
		}
	}
	return v
}
