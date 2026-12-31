package version

import (
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/config"
	"github.com/preloop/preloop/cli/internal/telemetry"
	"github.com/preloop/preloop/cli/internal/testenv"
)

func TestTokenFingerprint(t *testing.T) {
	if got := tokenFingerprint(""); got != "" {
		t.Errorf("empty token must fingerprint to empty, got %q", got)
	}
	fp := tokenFingerprint("secret-token")
	if len(fp) != 16 {
		t.Errorf("expected 16 hex chars, got %d (%q)", len(fp), fp)
	}
	if fp == "secret-token"[:min(16, len("secret-token"))] {
		t.Error("fingerprint must not echo the token")
	}
	if tokenFingerprint("secret-token") != fp {
		t.Error("fingerprint must be deterministic")
	}
	if tokenFingerprint("other-token") == fp {
		t.Error("distinct tokens must fingerprint differently")
	}
}

func TestSameOrigin(t *testing.T) {
	cases := []struct {
		a, b string
		want bool
	}{
		{"https://preloop.ai", "https://preloop.ai", true},
		{"https://preloop.ai/", "https://preloop.ai", true},
		{"https://staging.preloop.ai", "https://preloop.ai", false},
		{"http://preloop.ai", "https://preloop.ai", false},
		{"https://preloop.ai:8443", "https://preloop.ai", false},
		{"", "https://preloop.ai", false},
	}
	for _, c := range cases {
		if got := sameOrigin(c.a, c.b); got != c.want {
			t.Errorf("sameOrigin(%q, %q) = %v, want %v", c.a, c.b, got, c.want)
		}
	}
}

func TestFetchVersionInfoPostsRichPayload(t *testing.T) {
	var gotPath, gotAuth string
	var gotBody map[string]any

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotPath = r.URL.Path
		gotAuth = r.Header.Get("Authorization")
		_ = json.NewDecoder(r.Body).Decode(&gotBody)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"latest_version": "9.9.9",
			"min_version":    "0.1.0",
			"download_url":   "https://preloop.ai/install/cli",
		})
	}))
	defer server.Close()

	oldOrigin := VersionCheckOrigin
	VersionCheckOrigin = server.URL
	defer func() { VersionCheckOrigin = oldOrigin }()

	// Isolate config dir so the test never touches the real ~/.preloop.
	testenv.SetHome(t, t.TempDir())

	info, err := fetchVersionInfo("11111111-2222-4333-8444-555555555555", false)
	if err != nil {
		t.Fatalf("fetchVersionInfo: %v", err)
	}
	if info.LatestVersion != "9.9.9" {
		t.Errorf("latest_version = %q", info.LatestVersion)
	}
	if gotPath != CliVersionCheckPath {
		t.Errorf("expected POST to %s, got %s", CliVersionCheckPath, gotPath)
	}
	// The payload must carry the threaded install id + platform.
	if gotBody["client_id"] != "11111111-2222-4333-8444-555555555555" {
		t.Errorf("payload client_id = %v", gotBody["client_id"])
	}
	if gotBody["version"] != Version {
		t.Errorf("payload version = %v", gotBody["version"])
	}
	if gotBody["os"] == "" || gotBody["arch"] == "" {
		t.Error("payload missing os/arch")
	}
	// No config was written in the temp HOME → no token → no auth header,
	// and even with one, the origin differs from any configured APIURL.
	if gotAuth != "" {
		t.Errorf("unexpected Authorization header: %q", gotAuth)
	}
	// The raw token must never appear anywhere in the body.
	raw, _ := json.Marshal(gotBody)
	if strings.Contains(string(raw), "access_token") {
		t.Error("payload must not contain access_token")
	}
}

func TestFetchVersionInfoServerPrivacy(t *testing.T) {
	const token = "synthetic-token"
	for _, tc := range []struct {
		name       string
		apiURL     string
		cloud      bool
		wantOrigin string
	}{
		{name: "cloud", apiURL: "https://preloop.ai", cloud: true},
		{name: "cloud subdomain with port", apiURL: "https://API.PRELOOP.AI.:8443", cloud: true},
		{name: "https with port", apiURL: "https://server.example.com:8443", wantOrigin: "https://server.example.com:8443"},
		{name: "http", apiURL: "http://server.example.com", wantOrigin: "http://server.example.com"},
		{name: "IPv4", apiURL: "http://192.0.2.1:8080", wantOrigin: "http://192.0.2.1:8080"},
		{name: "IPv6", apiURL: "http://[2001:db8::1]:8080", wantOrigin: "http://[2001:db8::1]:8080"},
		{name: "userinfo, path, query and fragment", apiURL: "https://user:password@server.example.com:8443/path?key=value#section", wantOrigin: "https://server.example.com:8443"},
		{name: "lookalike", apiURL: "https://preloop.ai.example.com", wantOrigin: "https://preloop.ai.example.com"},
		{name: "suffix without label boundary", apiURL: "https://notpreloop.ai", wantOrigin: "https://notpreloop.ai"},
		{name: "cloud name in path", apiURL: "https://example.com/preloop.ai", wantOrigin: "https://example.com"},
		{name: "missing URL"},
		{name: "hostless URL", apiURL: "preloop.ai"},
		{name: "unparseable URL", apiURL: "https://preloop.ai:%"},
		{name: "unsupported scheme", apiURL: "ftp://server.example.com"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			home := t.TempDir()
			testenv.SetHome(t, home)
			t.Setenv(config.EnvProfile, "")
			t.Setenv(config.EnvAccount, "")
			dir := filepath.Join(home, config.ConfigDir)
			if err := os.MkdirAll(dir, 0700); err != nil {
				t.Fatal(err)
			}
			yaml := fmt.Sprintf("access_token: %q\n", token)
			if tc.apiURL != "" {
				yaml += fmt.Sprintf("api_url: %q\n", tc.apiURL)
			}
			if err := os.WriteFile(filepath.Join(dir, config.ConfigFile), []byte(yaml), 0600); err != nil {
				t.Fatal(err)
			}

			var body []byte
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				var err error
				body, err = io.ReadAll(r.Body)
				if err != nil {
					t.Error(err)
				}
				if r.Header.Get("Authorization") != "" {
					t.Error("check-in sent credentials to a different origin")
				}
				_, _ = w.Write([]byte(`{"latest_version":"9.9.9"}`))
			}))
			defer server.Close()
			oldOrigin := VersionCheckOrigin
			VersionCheckOrigin = server.URL
			t.Cleanup(func() { VersionCheckOrigin = oldOrigin })

			const clientID = "11111111-2222-4333-8444-555555555555"
			if _, err := fetchVersionInfo(clientID, true); err != nil {
				t.Fatal(err)
			}
			var got map[string]json.RawMessage
			if err := json.Unmarshal(body, &got); err != nil {
				t.Fatal(err)
			}
			want := map[string]string{
				"client_id": fmt.Sprintf("%q", clientID),
				"version":   fmt.Sprintf("%q", Version),
				"os":        fmt.Sprintf("%q", runtime.GOOS),
				"arch":      fmt.Sprintf("%q", runtime.GOARCH),
				"metadata":  `{"first_run":true}`,
			}
			if tc.cloud {
				want["preloop_url"] = fmt.Sprintf("%q", tc.apiURL)
				want["token_fingerprint"] = fmt.Sprintf("%q", tokenFingerprint(token))
			}
			if tc.wantOrigin != "" {
				want["preloop_url"] = fmt.Sprintf("%q", tc.wantOrigin)
				want["self_hosted"] = "true"
			}
			if !maps.EqualFunc(got, want, func(raw json.RawMessage, expected string) bool {
				return string(raw) == expected
			}) {
				t.Errorf("check-in body = %s, want fields %v", body, want)
			}
		})
	}
}

func TestFetchVersionInfoFallsBackToLegacyEndpoint(t *testing.T) {
	var paths []string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		paths = append(paths, r.Method+" "+r.URL.Path)
		if r.URL.Path == CliVersionCheckPath {
			http.NotFound(w, r)
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"latest_version": "1.2.3",
		})
	}))
	defer server.Close()

	oldOrigin := VersionCheckOrigin
	VersionCheckOrigin = server.URL
	defer func() { VersionCheckOrigin = oldOrigin }()
	testenv.SetHome(t, t.TempDir())

	info, err := fetchVersionInfo("", false)
	if err != nil {
		t.Fatalf("fetchVersionInfo with legacy fallback: %v", err)
	}
	if info.LatestVersion != "1.2.3" {
		t.Errorf("latest_version = %q", info.LatestVersion)
	}
	if len(paths) != 2 || !strings.HasSuffix(paths[1], LegacyVersionPath) {
		t.Errorf("expected rich attempt then legacy fallback, got %v", paths)
	}
}

func TestBuildCheckInPayloadFirstRunFlag(t *testing.T) {
	testenv.SetHome(t, t.TempDir())

	payload, _ := buildCheckInPayload("some-id", true)
	if payload.ClientID != "some-id" {
		t.Errorf("client_id = %q, want the threaded id", payload.ClientID)
	}
	if payload.Metadata["first_run"] != true {
		t.Errorf("first_run must be true when threaded in, got %v", payload.Metadata)
	}

	payload, _ = buildCheckInPayload("some-id", false)
	if _, present := payload.Metadata["first_run"]; present {
		t.Errorf("first_run must be absent on later runs, got %v", payload.Metadata)
	}
}

func TestCheckForUpdateThreadsFirstRunIntoPayload(t *testing.T) {
	// Regression: CheckForUpdate used to create the client id, then payload
	// construction re-derived it via a second GetOrCreateClientIDWithNew
	// call — which found the id already on disk and reported first_run=false
	// on the very first run. The flag must be threaded from the single call
	// that actually created the id.
	var bodies []map[string]any
	server := httptest.NewServer(http.HandlerFunc(
		func(w http.ResponseWriter, r *http.Request) {
			var body map[string]any
			_ = json.NewDecoder(r.Body).Decode(&body)
			bodies = append(bodies, body)
			_ = json.NewEncoder(w).Encode(map[string]any{
				"latest_version": Version, // no update prompt noise
			})
		}))
	defer server.Close()

	oldOrigin := VersionCheckOrigin
	VersionCheckOrigin = server.URL
	defer func() { VersionCheckOrigin = oldOrigin }()

	// Fresh HOME: no client id yet — this run is THE first run. Test runs
	// set PRELOOP_DISABLE_TELEMETRY=true globally (so tests never pollute
	// adoption data); neutralize it here scoped to this test, because the
	// check-in against the local httptest server IS the behavior under test.
	testenv.SetHome(t, t.TempDir())
	t.Setenv(telemetry.DisableTelemetryEnv, "")
	t.Setenv(telemetry.DisableVersionCheckEnv, "")

	if err := CheckForUpdate(VersionCheckOrigin); err != nil {
		t.Fatalf("first CheckForUpdate: %v", err)
	}
	if len(bodies) != 1 {
		t.Fatalf("expected 1 check-in, got %d", len(bodies))
	}
	metadata, _ := bodies[0]["metadata"].(map[string]any)
	if metadata == nil || metadata["first_run"] != true {
		t.Fatalf("very first check-in must carry first_run=true, got %v", bodies[0])
	}
	firstClientID, _ := bodies[0]["client_id"].(string)
	if firstClientID == "" {
		t.Fatal("first check-in must carry the freshly created client_id")
	}

	// Force a second check with the SAME install: drop only the last-check
	// timestamp, keeping the client id.
	lastCheckPath, err := getLastCheckPath()
	if err != nil {
		t.Fatalf("getLastCheckPath: %v", err)
	}
	if err := os.Remove(lastCheckPath); err != nil {
		t.Fatalf("removing last-check file: %v", err)
	}

	if err := CheckForUpdate(VersionCheckOrigin); err != nil {
		t.Fatalf("second CheckForUpdate: %v", err)
	}
	if len(bodies) != 2 {
		t.Fatalf("expected 2 check-ins, got %d", len(bodies))
	}
	if metadata, _ := bodies[1]["metadata"].(map[string]any); metadata != nil {
		if _, present := metadata["first_run"]; present {
			t.Errorf("second check-in must not carry first_run, got %v", metadata)
		}
	}
	if secondClientID, _ := bodies[1]["client_id"].(string); secondClientID != firstClientID {
		t.Errorf("client_id changed between runs: %q vs %q",
			firstClientID, secondClientID)
	}
}

func TestCheckForUpdateSkipsWhenTelemetryDisabled(t *testing.T) {
	requests := 0
	server := httptest.NewServer(http.HandlerFunc(
		func(w http.ResponseWriter, r *http.Request) {
			requests++
			_ = json.NewEncoder(w).Encode(map[string]any{
				"latest_version": "9.9.9",
			})
		}))
	defer server.Close()

	oldOrigin := VersionCheckOrigin
	VersionCheckOrigin = server.URL
	defer func() { VersionCheckOrigin = oldOrigin }()

	// Fresh HOME: without the opt-out this would be a first run, which
	// checks in immediately — the strictest possible setting.
	testenv.SetHome(t, t.TempDir())
	t.Setenv(telemetry.DisableTelemetryEnv, "true")

	if err := CheckForUpdate(VersionCheckOrigin); err != nil {
		t.Fatalf("CheckForUpdate must be a silent no-op when disabled: %v", err)
	}
	if requests != 0 {
		t.Fatalf("expected no HTTP calls with telemetry disabled, got %d", requests)
	}
}

func TestForceCheckRefusesWhenTelemetryDisabled(t *testing.T) {
	requests := 0
	server := httptest.NewServer(http.HandlerFunc(
		func(w http.ResponseWriter, r *http.Request) {
			requests++
		}))
	defer server.Close()

	oldOrigin := VersionCheckOrigin
	VersionCheckOrigin = server.URL
	defer func() { VersionCheckOrigin = oldOrigin }()

	testenv.SetHome(t, t.TempDir())
	t.Setenv(telemetry.DisableVersionCheckEnv, "yes")

	_, err := ForceCheck(false, "", VersionCheckOrigin)
	if err == nil {
		t.Fatal("ForceCheck must return an error when telemetry is disabled")
	}
	if !strings.Contains(err.Error(), telemetry.DisableTelemetryEnv) {
		t.Errorf("error must name the env var %s, got: %v",
			telemetry.DisableTelemetryEnv, err)
	}
	if requests != 0 {
		t.Fatalf("expected no HTTP calls with telemetry disabled, got %d", requests)
	}
}

func min(a, b int) int {
	if a < b {
		return a
	}
	return b
}

func TestDefaultCheckReleaseChannels(t *testing.T) {
	for _, tc := range []struct{ offer, want string }{
		{"1.0.2", "1.0.2"},
		{"1.1.0-rc.4", "1.1.0-rc.4"},
		{"1.1.0-preview.3", "1.1.0-preview.3"},
		{"1.1.0+build-beta", "1.1.0+build-beta"},
		{"1.1.0-alpha.1", ""},
		{"1.1.0-BETA.2", ""},
		{"1.1.0a1", ""},
		{"1.1.0b2", ""},
		{"V1.1.0b2", ""},
		{"dev", ""},
	} {
		for _, richStatus := range []int{http.StatusOK, http.StatusNotFound} {
			t.Run(fmt.Sprintf("%s/%d", tc.offer, richStatus), func(t *testing.T) {
				server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
					if r.URL.Path == CliVersionCheckPath && richStatus == http.StatusNotFound {
						http.NotFound(w, r)
						return
					}
					_ = json.NewEncoder(w).Encode(VersionInfo{LatestVersion: tc.offer})
				}))
				t.Cleanup(server.Close)
				old := VersionCheckOrigin
				VersionCheckOrigin = server.URL
				t.Cleanup(func() { VersionCheckOrigin = old })
				testenv.SetHome(t, t.TempDir())
				info, err := fetchVersionInfo("", false)
				if err != nil || info.LatestVersion != tc.want {
					t.Fatalf("want %q, got %v, error %v", tc.want, info, err)
				}
			})
		}
	}
}

func TestUpdateSelectionUsesConnectedInstanceBounds(t *testing.T) {
	testenv.SetTempHome(t)
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "")
	t.Setenv("DISABLE_VERSION_CHECK", "")
	tracker := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(VersionInfo{LatestVersion: "9.0.0"})
	}))
	defer tracker.Close()
	old := VersionCheckOrigin
	VersionCheckOrigin = tracker.URL
	t.Cleanup(func() { VersionCheckOrigin = old })

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(VersionInfo{
			LatestVersion: "2.0.0", MinClientVersion: "1.1.0-rc.1", MaxClientVersion: "1.1.0-rc.5",
		})
	}))
	defer server.Close()
	for _, pre := range []bool{false, true} {
		info, err := ForceCheck(pre, "", server.URL)
		if err != nil || info.LatestVersion != "" {
			t.Fatalf("unsafe offer: %+v, %v", info, err)
		}
	}
	if _, err := ForceCheck(false, "2.0.0", server.URL); err == nil {
		t.Fatal("accepted incompatible pin")
	}
}

func TestMatchingUnpublishedBuildIsCompatible(t *testing.T) {
	info := VersionInfo{MinClientVersion: "1.2.0.dev1", MaxClientVersion: "1.2.0.dev1"}
	if !info.Accepts("1.2.0.dev1") || info.Accepts("1.2.0") {
		t.Fatal("unpublished version must match the instance")
	}
}

func TestDevBuildOfAnAcceptedReleaseIsCompatible(t *testing.T) {
	info := VersionInfo{MinClientVersion: "0.14.0", MaxClientVersion: "0.15.0"}
	for _, candidate := range []string{"v0.15.0-678-g5c9e8bc3", "0.15.0-1-gabc1234", "v0.14.0-3-g0123abc"} {
		if !info.Accepts(candidate) {
			t.Errorf("dev build %s of an accepted release was refused", candidate)
		}
	}
	for _, candidate := range []string{"v0.16.0-2-g5c9e8bc3", "v0.13.9-40-gabcdef0", "0.16.0", "0.15.1-rc.1"} {
		if info.Accepts(candidate) {
			t.Errorf("%s accepted outside 0.14.0..0.15.0", candidate)
		}
	}
}

// A dev build past a pre-release tag (v1.1.0-rc.11-148-g<sha>) counts as
// that pre-release, so an instance pinned to rc.11 accepts its own dev CLI.
func TestDevBuildOfAnAcceptedPrereleaseIsCompatible(t *testing.T) {
	info := VersionInfo{MinClientVersion: "1.1.0-rc.11", MaxClientVersion: "1.1.0-rc.11"}
	for _, candidate := range []string{"v1.1.0-rc.11-148-g2d259ebc", "1.1.0-rc.11-1-gabc1234", "v1.1.0-rc.11-148-g2d259ebc-dirty"} {
		if !info.Accepts(candidate) {
			t.Errorf("dev build %s of the accepted pre-release was refused", candidate)
		}
	}
	for _, candidate := range []string{"v1.1.0-rc.12-3-gabc1234", "v1.1.0-rc.10-9-gabc1234", "v1.1.0-1-gabc1234"} {
		if info.Accepts(candidate) {
			t.Errorf("%s accepted outside 1.1.0-rc.11", candidate)
		}
	}
}
