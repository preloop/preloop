package cmd

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

const restPreviewJSON = `{"title":"Example CRM","digest":"d1","base_urls":["https://api.example.com"],
"auth":{"auth_type":"api_key","key_name":"X-Example-Key","key_in":"header"},
"operations":[
{"key":"GET /profiles","method":"GET","path":"/profiles","tool_name":"list_profiles","read_only":true,"state":"new"},
{"key":"POST /profiles","method":"POST","path":"/profiles","tool_name":"create_profile","read_only":false,"state":"new"},
{"key":"GET /export","method":"GET","path":"/export","tool_name":"export","read_only":true,"state":"new","unsupported":"Uses the matrix parameter style"}]}`

const restDetailsJSON = `{"base_url":"https://api.example.com","read_only":true,"revision":"r1","pending_review":PENDING,
"operations":[
{"key":"GET /profiles","tool_name":"list_profiles","read_only":true,"selected":true,"state":"changed","changes":["New required query parameter team"]},
{"key":"GET /teams","tool_name":"list_teams","read_only":true,"selected":false,"state":"new"},
{"key":"GET /old","tool_name":"old","read_only":true,"selected":true,"state":"removed"}]}`

type restStub struct {
	pending string
	bodies  map[string]map[string]any
}

func newRestStub(t *testing.T) *restStub {
	t.Helper()
	stub := &restStub{pending: "3", bodies: map[string]map[string]any{}}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		raw, _ := io.ReadAll(r.Body)
		if r.Method != http.MethodGet {
			var body map[string]any
			_ = json.Unmarshal(raw, &body)
			stub.bodies[r.Method+" "+strings.TrimPrefix(r.URL.Path, mcpServersPath)] = body
		}
		switch r.Method + " " + strings.TrimPrefix(r.URL.Path, mcpServersPath) {
		case "GET ":
			_, _ = w.Write([]byte(`[{"id":"s1","name":"crm","status":"active"}]`))
		case "POST /rest-api/preview":
			_, _ = w.Write([]byte(restPreviewJSON))
		case "POST /rest-api":
			w.WriteHeader(http.StatusCreated)
			_, _ = w.Write([]byte(`{"server":{"id":"s1","name":"Example CRM","status":"active"}}`))
		case "GET /s1/rest-api", "PUT /s1/rest-api":
			_, _ = w.Write([]byte(strings.Replace(restDetailsJSON, "PENDING", stub.pending, 1)))
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(server.Close)
	pointCLIAt(t, server.URL)
	return stub
}

func TestAddRestPrintsOperationsAndSavesNothing(t *testing.T) {
	stub := newRestStub(t)
	out, err := runMCP(t, mcpServersAddRestCmd, "--openapi", "https://api.example.com/openapi.json")
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"GET /profiles", "create_profile", "write", "not available: Uses the matrix", "Nothing was added"} {
		if !strings.Contains(out, want) {
			t.Fatalf("missing %q:\n%s", want, out)
		}
	}
	if _, posted := stub.bodies["POST /rest-api"]; posted {
		t.Fatal("nothing should be saved without a selection")
	}
}

func TestAddRestPublishesReadsFromAFile(t *testing.T) {
	stub := newRestStub(t)
	document := filepath.Join(t.TempDir(), "openapi.json")
	if err := os.WriteFile(document, []byte(`{"openapi":"3.0.0"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	out, err := runMCP(t, mcpServersAddRestCmd, "--openapi", document, "--api-key", "synthetic-key", "--all-reads")
	if err != nil {
		t.Fatal(err)
	}
	want := map[string]any{
		"content": `{"openapi":"3.0.0"}`, "name": "Example CRM", "base_url": "https://api.example.com",
		"auth_type":   "api_key",
		"auth_config": map[string]any{"api_key": "synthetic-key", "key_name": "X-Example-Key", "key_in": "header"},
		"read_only":   true, "operations": []any{"GET /profiles"}, "spec_digest": "d1",
	}
	if got := stub.bodies["POST /rest-api"]; !reflect.DeepEqual(got, want) {
		t.Fatalf("unexpected body:\n%#v\nwant\n%#v", got, want)
	}
	if strings.Contains(out, "synthetic-key") || !strings.Contains(out, "1 of 3 operations published") {
		t.Fatalf("unexpected output:\n%s", out)
	}
}

func TestAddRestRefusesUnclearRequests(t *testing.T) {
	for name, test := range map[string]struct {
		args []string
		want string
	}{
		"typo":            {[]string{"--operation", "GET /profile", "--api-key", "x"}, "no operation"},
		"no credential":   {[]string{"--all-reads"}, "asks for api_key"},
		"two credentials": {[]string{"--all-reads", "--api-key", "x", "--bearer-token", "y"}, "one kind"},
		"member":          {[]string{"--all-reads", "--api-key", "x", "--per-member"}, "their own credential"},
	} {
		t.Run(name, func(t *testing.T) {
			stub := newRestStub(t)
			_, err := runMCP(t, mcpServersAddRestCmd, append([]string{"--openapi", "https://api.example.com/o.json"}, test.args...)...)
			if err == nil || !strings.Contains(err.Error(), test.want) {
				t.Fatalf("want %q, got %v", test.want, err)
			}
			if _, posted := stub.bodies["POST /rest-api"]; posted {
				t.Fatal("nothing should be saved")
			}
		})
	}
}

func TestAddRestSaysWhenWritesAreRefused(t *testing.T) {
	stub := newRestStub(t)
	args := []string{"--openapi", "https://api.example.com/o.json", "--per-member", "--operation", "post /profiles"}
	out, err := runMCP(t, mcpServersAddRestCmd, args...)
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out, "refused while the API is read-only") {
		t.Fatalf("missing warning:\n%s", out)
	}
	body := stub.bodies["POST /rest-api"]
	if body["connection_mode"] != "per_member" || !reflect.DeepEqual(body["operations"], []any{"POST /profiles"}) {
		t.Fatalf("unexpected body: %#v", body)
	}
}

func TestOperationsShowsWhatChanged(t *testing.T) {
	newRestStub(t)
	out, err := runMCP(t, mcpServersOperationsCmd, "crm")
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"changed; New required query parameter team", "removed", "read-only", "changed in the document: 3"} {
		if !strings.Contains(out, want) {
			t.Fatalf("missing %q:\n%s", want, out)
		}
	}
}

func TestSelectOperationsPublishesTheReviewedRevision(t *testing.T) {
	stub := newRestStub(t)
	if _, err := runMCP(t, mcpServersSelectOperationsCmd, "crm", "--all-reads", "--read-only=false"); err != nil {
		t.Fatal(err)
	}
	want := map[string]any{"revision": "r1", "read_only": false, "operations": []any{"GET /profiles", "GET /teams"}}
	if got := stub.bodies["PUT /s1/rest-api"]; !reflect.DeepEqual(got, want) {
		t.Fatalf("unexpected body: %#v", got)
	}
}

func TestReadOnlyAloneNeverAcceptsChangedOperations(t *testing.T) {
	stub := newRestStub(t)
	_, err := runMCP(t, mcpServersSelectOperationsCmd, "crm", "--read-only=false")
	if err == nil || !strings.Contains(err.Error(), "changed in the document") {
		t.Fatalf("want a refusal, got %v", err)
	}
	stub.pending = "0"
	if _, err := runMCP(t, mcpServersSelectOperationsCmd, "crm", "--read-only=false"); err != nil {
		t.Fatal(err)
	}
	if got := stub.bodies["PUT /s1/rest-api"]["operations"]; !reflect.DeepEqual(got, []any{"GET /profiles", "GET /old"}) {
		t.Fatalf("the selection should stay: %#v", got)
	}
}
