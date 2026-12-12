package cmd

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestRunnerModelSelection(t *testing.T) {
	found := []runnerLocalModel{
		{BaseURL: "http://localhost:11434/v1", Model: "small"},
		{BaseURL: "http://localhost:11434/v1", Model: "large"},
		{BaseURL: "http://localhost:8080/v1", Model: "classifier"},
	}
	cases := []struct {
		name      string
		selection runnerModelSelection
		want      []string
		err       string
	}{
		{name: "no filter keeps all", want: []string{"small", "large", "classifier"}},
		{name: "filter", selection: runnerModelSelection{Models: []string{"classifier", "small"}}, want: []string{"small", "classifier"}},
		{name: "alias with one model", selection: runnerModelSelection{Models: []string{"classifier"}, Alias: "local-classifier"}, want: []string{"classifier"}},
		{name: "unknown model", selection: runnerModelSelection{Models: []string{"missing"}}, err: "no discovered model named missing"},
		{name: "alias needs one model", selection: runnerModelSelection{Models: []string{"small", "large"}, Alias: "x"}, err: "--alias names one model"},
		{name: "alias without filter", selection: runnerModelSelection{Alias: "x"}, err: "select it with --model"},
		{name: "alias with spaces", selection: runnerModelSelection{Models: []string{"small"}, Alias: "a b"}, err: "without spaces"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			got, err := tc.selection.apply(found)
			if tc.err != "" {
				if err == nil || !strings.Contains(err.Error(), tc.err) {
					t.Fatalf("want error %q, got %v", tc.err, err)
				}
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			var names []string
			for _, model := range got {
				names = append(names, model.Model)
			}
			if strings.Join(names, ",") != strings.Join(tc.want, ",") {
				t.Fatalf("got %v, want %v", names, tc.want)
			}
		})
	}
}

func TestRunnerModelRegistrationUsesAlias(t *testing.T) {
	t.Setenv("PRELOOP_RUNNER_STATE_DIR", t.TempDir())
	if err := writeRunnerState(&runnerState{ID: "example-runner"}); err != nil {
		t.Fatal(err)
	}
	oldToken, oldURL := FlagToken, FlagURL
	t.Cleanup(func() { FlagToken, FlagURL = oldToken, oldURL })
	FlagToken = "example-token"
	var alias string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body struct {
			MetaData struct {
				Gateway struct {
					ModelAlias string `json:"model_alias"`
				} `json:"gateway"`
			} `json:"meta_data"`
		}
		json.NewDecoder(r.Body).Decode(&body)
		alias = body.MetaData.Gateway.ModelAlias
		fmt.Fprint(w, `{"id":"registration-1"}`)
	}))
	defer server.Close()
	FlagURL = server.URL
	var out bytes.Buffer
	found := []runnerLocalModel{{BaseURL: "http://localhost:8080/v1", Model: "classifier"}}
	if err := registerDiscoveredRunnerModels(found, &out, "local-classifier"); err != nil {
		t.Fatal(err)
	}
	if alias != "local-classifier" || !strings.Contains(out.String(), "as local-classifier") {
		t.Fatalf("alias %q, output %q", alias, out.String())
	}
}

func TestRunnerRename(t *testing.T) {
	t.Setenv("PRELOOP_RUNNER_STATE_DIR", t.TempDir())
	if err := writeRunnerState(&runnerState{ID: "example-runner", Token: "example-token", Name: "old-host"}); err != nil {
		t.Fatal(err)
	}
	restarted := 0
	restart := func() error { restarted++; return nil }
	var out bytes.Buffer
	if err := renameRunner(&out, "  build-box  ", func() bool { return true }, restart); err != nil {
		t.Fatal(err)
	}
	state, err := readRunnerState()
	if err != nil || state.Name != "build-box" || state.Token != "example-token" {
		t.Fatalf("state %+v %v", state, err)
	}
	if restarted != 1 || !strings.Contains(out.String(), `renamed to "build-box"`) {
		t.Fatalf("restarted %d, output %q", restarted, out.String())
	}

	out.Reset()
	if err := renameRunner(&out, "laptop", func() bool { return false }, restart); err != nil {
		t.Fatal(err)
	}
	if restarted != 1 || !strings.Contains(out.String(), "next time the runner connects") {
		t.Fatalf("foreground rename restarted a service: %d %q", restarted, out.String())
	}

	failing := func() error { return errors.New("service manager unavailable") }
	if err := renameRunner(io.Discard, "desk", func() bool { return true }, failing); err == nil ||
		!strings.Contains(err.Error(), "restart the runner") {
		t.Fatalf("restart failure not reported: %v", err)
	}
	if state, _ := readRunnerState(); state.Name != "desk" {
		t.Fatalf("name not saved before restart failure: %+v", state)
	}

	for _, bad := range []string{"", "   ", "a\nb", strings.Repeat("x", runnerNameLimit+1)} {
		if err := renameRunner(io.Discard, bad, func() bool { return false }, restart); err == nil {
			t.Fatalf("accepted %q", bad)
		}
	}
}
