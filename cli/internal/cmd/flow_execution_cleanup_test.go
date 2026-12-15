package cmd

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
)

func TestExecutionCleanup(t *testing.T) {
	testenv.SetHome(t, t.TempDir())
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "POST" || r.URL.Path != "/api/v1/flows/executions/"+showExecID+"/cleanup" {
			t.Errorf("unexpected request %v", r.URL)
		}
		var body map[string]string
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			t.Error(err)
		}
		if len(body) == 0 {
			_, _ = w.Write([]byte(`{"confirmation":"preview"}`))
			return
		}
		if len(body) != 1 || body["confirmation"] != "preview" {
			t.Errorf("unexpected body %v", body)
		}
		_, _ = w.Write([]byte(`{"receipt_id":"done"}`))
	}))
	defer server.Close()
	oldToken, oldURL := FlagToken, FlagURL
	FlagToken, FlagURL = "tok", server.URL
	t.Cleanup(func() { FlagToken, FlagURL = oldToken, oldURL })
	invoke := func(args ...string) (string, error) {
		cmd := newFlowExecutionsCmd()
		var buf bytes.Buffer
		cmd.SetOut(&buf)
		cmd.SetErr(&buf)
		cmd.SetArgs(args)
		err := cmd.Execute()
		return buf.String(), err
	}
	out, err := invoke("cleanup", showExecID)
	if err != nil || !strings.Contains(out, "preview") {
		t.Fatalf("preview: %v %s", err, out)
	}
	out, err = invoke("cleanup", showExecID, "--confirm", "preview")
	if err != nil || !strings.Contains(out, "done") {
		t.Fatalf("apply: %v %s", err, out)
	}
	if _, err = invoke("cleanup", "../bad"); err == nil {
		t.Fatal("accepted invalid id")
	}
}
