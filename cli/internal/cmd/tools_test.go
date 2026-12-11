package cmd

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/mcpclient"
)

func TestFindToolByName_ExactMatch(t *testing.T) {
	tools := []mcpclient.Tool{
		{Name: "github.search"},
		{Name: "shell"},
	}

	tool, err := findToolByName(tools, "github.search")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if tool.Name != "github.search" {
		t.Fatalf("expected github.search, got %q", tool.Name)
	}
}

func TestFindToolByName_CaseInsensitive(t *testing.T) {
	tools := []mcpclient.Tool{
		{Name: "GitHub.Search"},
	}

	tool, err := findToolByName(tools, "github.search")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if tool.Name != "GitHub.Search" {
		t.Fatalf("expected GitHub.Search, got %q", tool.Name)
	}
}

func TestFindToolByName_NotFound(t *testing.T) {
	tools := []mcpclient.Tool{
		{Name: "github.search"},
	}

	_, err := findToolByName(tools, "nonexistent")
	if err == nil {
		t.Fatal("expected error for nonexistent tool")
	}
	if !strings.Contains(err.Error(), "Available tools: github.search") {
		t.Fatalf("unexpected error: %v", err)
	}
}

func TestDecodeToolArguments_JSONObject(t *testing.T) {
	arguments, err := decodeToolArguments([]byte(`{"query":"preloop","limit":5}`))
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if query, _ := arguments["query"].(string); query != "preloop" {
		t.Fatalf("unexpected query: %#v", arguments)
	}
	if limit, _ := arguments["limit"].(float64); limit != 5 {
		t.Fatalf("unexpected limit: %#v", arguments)
	}
}

func TestDecodeToolArguments_RejectsArrays(t *testing.T) {
	_, err := decodeToolArguments([]byte(`["not","an","object"]`))
	if err == nil {
		t.Fatal("expected an error for non-object arguments")
	}
}

func TestSchemaFields(t *testing.T) {
	required, optional := schemaFields(map[string]any{
		"properties": map[string]any{
			"limit": map[string]any{"type": "number"},
			"query": map[string]any{"type": "string"},
			"sort":  map[string]any{"type": "string"},
		},
		"required": []any{"query"},
	})

	if strings.Join(required, ",") != "query" {
		t.Fatalf("unexpected required fields: %v", required)
	}
	if strings.Join(optional, ",") != "limit,sort" {
		t.Fatalf("unexpected optional fields: %v", optional)
	}
}

func TestToolsExecRequestsServerDecisionForUnlistedName(t *testing.T) {
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	t.Setenv("PRELOOP_CONFIG_DIR", t.TempDir())
	called := make(chan string, 1)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var req struct {
			Method string
			ID     any
			Params struct{ Name string }
		}
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			t.Errorf("decode request: %v", err)
			return
		}
		var result any
		switch req.Method {
		case "initialize":
			result = map[string]any{"protocolVersion": "2025-11-25", "capabilities": map[string]any{}, "serverInfo": map[string]string{"name": "fixture", "version": "1"}}
		case "notifications/initialized":
			w.WriteHeader(http.StatusAccepted)
			return
		case "tools/list":
			result = map[string]any{"tools": []any{}}
		case "tools/call":
			called <- req.Params.Name
			result = map[string]any{"isError": true, "content": []map[string]string{{"type": "text", "text": "tool_set_denied"}}}
		default:
			t.Errorf("unexpected method %s", req.Method)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		if err := json.NewEncoder(w).Encode(map[string]any{"jsonrpc": "2.0", "id": req.ID, "result": result}); err != nil {
			t.Errorf("encode reply: %v", err)
		}
	}))
	defer server.Close()
	previousURL, previousToken := FlagURL, FlagToken
	FlagURL, FlagToken = server.URL, "fixture"
	t.Cleanup(func() { FlagURL, FlagToken = previousURL, previousToken })
	err := runToolsExec(toolsExecCmd, []string{"engineering_read"})
	if err == nil || !strings.Contains(err.Error(), "reported an error") {
		t.Fatalf("expected a server refusal, got %v", err)
	}
	select {
	case name := <-called:
		if name != "engineering_read" {
			t.Fatalf("unexpected tool name %q", name)
		}
	default:
		t.Fatal("the server never received the explicit invocation")
	}
}
