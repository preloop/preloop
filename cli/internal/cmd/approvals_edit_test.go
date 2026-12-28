package cmd

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/testenv"
)

// approveWith runs `approvals approve` against a server with one request.
func approveWith(t *testing.T, version int, status string, flags map[string][]string) (string, error) {
	t.Helper()
	testenv.SetTempHome(t)
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	var posted string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/edit-form") {
			_ = json.NewEncoder(w).Encode(map[string]interface{}{
				"request_id": "abc", "arguments_version": version,
				"arguments": map[string]interface{}{"amount": 120, "note": "12", "tags": []string{"a"}},
				"schema": map[string]interface{}{"properties": map[string]interface{}{
					"amount": map[string]interface{}{"type": "integer"},
					"note":   map[string]interface{}{"type": "string"},
					"tags":   map[string]interface{}{"type": "array"},
					"limit":  map[string]interface{}{"anyOf": []interface{}{map[string]string{"type": "number"}, map[string]string{"type": "null"}}},
				}},
				"changes": []map[string]interface{}{{"name": "amount", "before": 200, "after": 120}},
			})
			return
		}
		var body json.RawMessage
		_ = json.NewDecoder(r.Body).Decode(&body)
		posted = string(body)
		_ = json.NewEncoder(w).Encode(map[string]string{"tool_name": "create_refund", "status": status})
	}))
	t.Cleanup(server.Close)
	oldURL, oldToken := FlagURL, FlagToken
	FlagURL, FlagToken = server.URL, "synthetic"
	t.Cleanup(func() { FlagURL, FlagToken = oldURL, oldToken })
	cmd := &cobra.Command{}
	cmd.Flags().String("reason", "", "")
	cmd.Flags().StringArray("set", nil, "")
	cmd.Flags().StringArray("remove", nil, "")
	cmd.Flags().Int("arguments-version", -1, "")
	for name, values := range flags {
		for _, value := range values {
			if err := cmd.Flags().Set(name, value); err != nil {
				t.Fatal(err)
			}
		}
	}
	err := runApprovalsApprove(cmd, []string{"abc"})
	return posted, err
}

// Values keep the type the tool declares: a note of digits stays text, and a
// long number is sent with every digit.
func TestApproveWithChangesSendsDeclaredTypes(t *testing.T) {
	posted, err := approveWith(t, 0, "approved", map[string][]string{
		"set":    {"amount=9007199254740993", "note=80=x", `tags=["b"]`, "limit=1.50"},
		"remove": {"cc"},
	})
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{
		`"amount":9007199254740993`, `"note":"80=x"`, `"tags":["b"]`, `"limit":1.50`,
		`"removed_arguments":["cc"]`, `"arguments_version":0`,
	} {
		if !strings.Contains(posted, want) {
			t.Errorf("%s is missing in %s", want, posted)
		}
	}
}

func TestApproveWithChangesRefusesWhatItCannotRead(t *testing.T) {
	for name, flags := range map[string]map[string][]string{
		"not a number":  {"set": {"amount=many"}},
		"no value":      {"set": {"amount"}},
		"named twice":   {"set": {"amount=1", "amount=2"}},
		"set and gone":  {"set": {"note=a"}, "remove": {"note"}},
		"other version": {"set": {"note=a"}, "arguments-version": {"3"}},
	} {
		if posted, err := approveWith(t, 0, "approved", flags); err == nil || posted != "" {
			t.Errorf("%s: posted %q, error %v", name, posted, err)
		}
	}
}

// A request somebody else changed is not approved unseen.
func TestApproveWithChangesNeedsTheVersionOfAChangedRequest(t *testing.T) {
	posted, err := approveWith(t, 1, "approved", map[string][]string{"set": {"note=a"}})
	if err == nil || posted != "" || !strings.Contains(err.Error(), "amount: 200 -> 120") ||
		!strings.Contains(err.Error(), "--arguments-version 1") {
		t.Fatalf("posted %q, error %v", posted, err)
	}
	posted, err = approveWith(t, 1, "pending", map[string][]string{"set": {"note=a"}, "arguments-version": {"1"}})
	if err != nil || !strings.Contains(posted, `"arguments_version":1`) {
		t.Fatalf("posted %q, error %v", posted, err)
	}
}
