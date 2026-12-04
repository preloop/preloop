package cmd

import (
	"encoding/base64"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sort"
	"strings"
	"sync"
	"testing"

	"github.com/preloop/preloop/cli/internal/config"
	"github.com/preloop/preloop/cli/internal/testenv"
)

// fakeJWT builds an unsigned JWT-shaped token carrying claims; the CLI only
// reads the payload, it never verifies tokens.
func fakeJWT(t *testing.T, claims map[string]any) string {
	t.Helper()
	payload, err := json.Marshal(claims)
	if err != nil {
		t.Fatal(err)
	}
	enc := base64.RawURLEncoding
	return enc.EncodeToString([]byte(`{"alg":"HS256"}`)) + "." +
		enc.EncodeToString(payload) + ".sig"
}

// A switched-to account gets a pair without a per-login session from older
// servers. The CLI trades it for a session-bound pair right away, so that
// `preloop auth logout` can revoke it on its own.
func TestAccountsSwitchBindsTheNewPairToItsOwnSession(t *testing.T) {
	home := testenv.SetTempHome(t)
	t.Setenv(config.EnvProfile, "")
	t.Setenv(config.EnvAccount, "")
	t.Setenv(config.EnvToken, "")
	t.Setenv(config.EnvURL, "")
	sessionless := fakeJWT(t, map[string]any{"sub": "u-acme", "refresh": true})
	bound := fakeJWT(t, map[string]any{"sub": "u-acme", "refresh": true, "sid": "s-1", "jti": "j-1"})
	var refreshed []string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/me/memberships":
			_ = json.NewEncoder(w).Encode([]map[string]any{
				{"account_id": "acc-acme", "account_name": "Acme", "slug": "acme"},
			})
		case "/api/v1/auth/switch-account":
			_ = json.NewEncoder(w).Encode(map[string]string{
				"access_token": "acme-access", "refresh_token": sessionless,
			})
		case "/oauth/token":
			_ = r.ParseForm()
			if r.Form.Get("grant_type") != "refresh_token" {
				t.Errorf("grant_type = %q", r.Form.Get("grant_type"))
			}
			refreshed = append(refreshed, r.Form.Get("refresh_token"))
			_ = json.NewEncoder(w).Encode(map[string]string{
				"access_token": "bound-access", "refresh_token": bound,
			})
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer server.Close()
	writeProfileConfig(t, home, server.URL)

	if _, err := runRoot(t, "--profile", "work", "accounts", "switch", "acme"); err != nil {
		t.Fatal(err)
	}
	if len(refreshed) != 1 || refreshed[0] != sessionless {
		t.Fatalf("expected one exchange of the switched refresh token, got %v", refreshed)
	}
	config.Select("work", "")
	cfg, err := config.Load()
	if err != nil {
		t.Fatal(err)
	}
	if cfg.AccessToken != "bound-access" || cfg.RefreshToken != bound {
		t.Fatalf("expected the session-bound pair to be stored, got %+v", cfg)
	}
}

func TestAccountsSwitchKeepsASessionBoundPairAsIs(t *testing.T) {
	home := testenv.SetTempHome(t)
	t.Setenv(config.EnvProfile, "")
	t.Setenv(config.EnvAccount, "")
	t.Setenv(config.EnvToken, "")
	t.Setenv(config.EnvURL, "")
	bound := fakeJWT(t, map[string]any{"sub": "u-acme", "refresh": true, "sid": "s-1"})
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/me/memberships":
			_ = json.NewEncoder(w).Encode([]map[string]any{
				{"account_id": "acc-acme", "account_name": "Acme", "slug": "acme"},
			})
		case "/api/v1/auth/switch-account":
			_ = json.NewEncoder(w).Encode(map[string]string{
				"access_token": "acme-access", "refresh_token": bound,
			})
		default:
			t.Errorf("unexpected request %s", r.URL.Path)
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer server.Close()
	writeProfileConfig(t, home, server.URL)
	if _, err := runRoot(t, "--profile", "work", "accounts", "switch", "acme"); err != nil {
		t.Fatal(err)
	}
}

// Logout clears every stored login of the profile, so it revokes each one,
// not only the current account's.
func TestRunAuthLogoutRevokesEveryStoredLoginOfTheProfile(t *testing.T) {
	testenv.SetHome(t, t.TempDir())
	restore := snapshotLoginFlags()
	defer restore()
	logoutAll = false

	var mu sync.Mutex
	var revoked []string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/oauth/revoke" {
			t.Errorf("unexpected request %s", r.URL.Path)
		}
		_ = r.ParseForm()
		mu.Lock()
		revoked = append(revoked, r.Form.Get("token"))
		mu.Unlock()
		_, _ = w.Write([]byte(`{"status":"revoked"}`))
	}))
	defer server.Close()
	setFlagURL(t, server.URL)
	saveOAuthLogin(t, server.URL, "root-refresh")
	if err := config.SaveAccount("acme", config.AccountEntry{
		AccessToken: "acme-access", RefreshToken: "acme-refresh", AccountID: "acc-acme", Name: "Acme",
	}); err != nil {
		t.Fatal(err)
	}

	output := captureStdout(t, func() error { return runAuthLogout(authLogoutCmd, nil) })

	sort.Strings(revoked)
	if strings.Join(revoked, ",") != "acme-refresh,root-refresh" {
		t.Fatalf("expected both stored logins revoked, got %v", revoked)
	}
	if !strings.Contains(output, "Revoked this login on the server") {
		t.Fatalf("output = %q", output)
	}
}

func TestLogoutMessageForASessionlessLoginDoesNotBlameItsAge(t *testing.T) {
	output := captureStdout(t, func() error {
		reportThisLoginRevocation(errLoginNotRevocable)
		return nil
	})
	if strings.Contains(output, "predates") {
		t.Fatalf("message must not claim the login predates sessions: %q", output)
	}
	if !strings.Contains(output, "preloop auth logout --all") {
		t.Fatalf("message must name the command that revokes it: %q", output)
	}
}
