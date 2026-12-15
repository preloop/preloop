package cmd

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
)

func TestReviewCleanup(t *testing.T) {
	testenv.SetHome(t, t.TempDir())
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "POST" || r.URL.Path != "/api/v1/retention/reviews/"+reviewExecutionID+"/cleanup" {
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
	out, err := runReviewPosting(t, "cleanup", reviewExecutionID)
	if err != nil || !strings.Contains(out, "preview") {
		t.Fatalf("preview: %v %s", err, out)
	}
	out, err = runReviewPosting(t, "cleanup", reviewExecutionID, "--confirm", "preview")
	if err != nil || !strings.Contains(out, "done") {
		t.Fatalf("apply: %v %s", err, out)
	}
	if _, err = runReviewPosting(t, "cleanup", "../bad"); err == nil {
		t.Fatal("accepted invalid id")
	}
}
