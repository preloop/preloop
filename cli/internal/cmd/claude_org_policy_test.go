package cmd

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/api"
)

func TestClaudeOrgPolicyRemoteAndLocal(t *testing.T) {
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	t.Setenv("ANTHROPIC_BASE_URL", "")
	t.Setenv("CLAUDE_CONFIG_DIR", "")
	dir := filepath.Join("testdata", "claude-org-policy")
	home := t.TempDir()
	deps := inventoryTestDependencies(t, home)
	data, err := os.ReadFile(filepath.Join(dir, "remote-settings.json"))
	if err != nil {
		t.Fatal(err)
	}
	writeInventoryFixture(t, home, ".claude/remote-settings.json", string(data))
	p := inspectClaudeOrgPolicy(home, deps, filepath.Join(dir, "managed-settings.json"))
	want := []string{"allowManagedHooksOnly", "allowManagedMcpServersOnly", "deniedMcpServers", "permissions.deny", "strictKnownMarketplaces"}
	if !p.Fetched || !slices.Equal(p.Blocks, want) {
		t.Fatalf("unexpected policy summary: %+v", p)
	}
	var out bytes.Buffer
	p.writeReview(&out, "https://example.com")
	if !strings.Contains(out.String(), "https://example.com/console/settings/claude-organization") || !strings.Contains(out.String(), orgRouteJSON) {
		t.Fatal("the organization route needs the instance console link and the JSON fallback")
	}
	serialized, _ := json.Marshal(p)
	for _, secret := range []string{"fixture-value-must-stay-local", "EXAMPLE_PRIVATE_VALUE"} {
		if strings.Contains(out.String()+string(serialized), secret) {
			t.Fatal("private setting escaped policy parser")
		}
	}
	writeInventoryFixture(t, home, ".claude/settings.json", `{"env":{"ANTHROPIC_BASE_URL":"https://example.com/anthropic"}}`)
	p = inspectClaudeOrgPolicy(home, deps, filepath.Join(dir, "managed-settings.json"))
	if p.Fetched || len(p.CachedKeys) == 0 || !slices.Equal(p.Blocks, want[:2]) {
		t.Fatalf("expected only local file restrictions: %+v", p)
	}
}

func TestClaudeOrgPolicyRequiresIndependentRoutingChoice(t *testing.T) {
	for _, tc := range []struct {
		name, input                      string
		auto, accept, mcpOnly, wantRoute bool
	}{
		{name: "default declines", input: "\n\n"},
		{name: "general yes declines", input: "yes\nno\n"},
		{name: "explicit yes", input: "\nyes\n", wantRoute: true},
		{name: "unattended refuses", auto: true},
		{name: "unattended explicit flag", auto: true, accept: true, wantRoute: true},
		{name: "MCP only preserves remote delivery", auto: true, mcpOnly: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
			t.Setenv("ANTHROPIC_BASE_URL", "")
			t.Setenv("CLAUDE_CONFIG_DIR", "")
			f := newClaudeSubscriptionFixture(t)
			// Use a synthetic API key so subscription custody is independent
			// of the routing consent exercised here.
			t.Setenv("ANTHROPIC_API_KEY", "synthetic-api-key")
			if err := os.Remove(filepath.Join(f.home.home, ".claude", ".credentials.json")); err != nil {
				t.Fatal(err)
			}
			writeInventoryFixture(t, f.home.home, ".claude/remote-settings.json", `{"env":{"EXAMPLE_PRIVATE_VALUE":"fixture-value-must-stay-local"}}`)
			f.home.agent.RuntimeState = string(agentRuntimeStatePresent)
			sel := testSelection("tools")
			sel.ModelRouting = !tc.mcpOnly
			sel.ReportExtensions = false
			r := newRealOnboardRun(t, f, []AgentConfig{f.home.agent}, sel, tc.input, tc.auto)
			r.run.single = true
			r.run.base.AcceptClaudePolicyLoss = tc.accept
			initial, err := os.ReadFile(f.home.settings)
			if err != nil {
				t.Fatal(err)
			}
			err = r.run.execute()
			after, readErr := os.ReadFile(f.home.settings)
			if readErr != nil {
				t.Fatal(readErr)
			}
			if got := bytes.Contains(after, []byte("ANTHROPIC_BASE_URL")); got != tc.wantRoute {
				t.Fatalf("route written=%v; expected %v; run error=%v", got, tc.wantRoute, err)
			}
			if tc.mcpOnly || tc.wantRoute {
				if err != nil {
					t.Fatal(err)
				}
			} else if err == nil || len(f.rig.mutations()) != 0 || !bytes.Equal(after, initial) {
				t.Fatal("declining routing must stop before local or account changes")
			}
			if !tc.mcpOnly && (!strings.Contains(r.out.String(), orgRouteWarning) || !strings.Contains(r.out.String(), orgRouteJSON)) {
				t.Fatal("missing remote policy warning or managed route JSON")
			}
		})
	}
}

func TestClaudeOrgPolicyInventoryAndReport(t *testing.T) {
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	t.Setenv("CLAUDE_CONFIG_DIR", "")
	t.Setenv("ANTHROPIC_BASE_URL", "")
	home := t.TempDir()
	deps := inventoryTestDependencies(t, home)
	for _, file := range []string{"managed-settings.json", "managed-settings.d/20-hooks.json"} {
		data, err := os.ReadFile(filepath.Join("testdata", "claude-org-policy", file))
		if err != nil {
			t.Fatal(err)
		}
		writeInventoryFixture(t, home, file, string(data))
	}
	managed, err := filepath.EvalSymlinks(filepath.Join(home, "managed-settings.json"))
	if err != nil {
		t.Fatal(err)
	}
	previous := claudeManagedSettingsPath
	claudeManagedSettingsPath = func() string { return managed }
	t.Cleanup(func() { claudeManagedSettingsPath = previous })
	writeInventoryFixture(t, home, ".claude/settings.json", `{"hooks":{"PreToolUse":[{"hooks":[{"type":"command","command":"preloop agents permission-hook --source claude_code"}]}]}}`)
	writeInventoryFixture(t, home, ".claude.json", `{"mcpServers":{"preloop":{"type":"http","url":"https://example.com/mcp/v1"},"example":{"command":"example"}}}`)
	scan := collectAgentInventory(deps)
	report := buildAllUsersReport("fixture-salt", "fixture-device", "fixture-id", scan, deps.Now())
	count := 0
	for _, app := range report.Evidence.Applications {
		if app.AgentKind != "claude_code" {
			continue
		}
		if report.Evidence.SchemaVersion != 7 || app.ClaudeOrgPolicy == nil || app.ClaudeOrgPolicy.OrgPlugin != "not_expected" || app.ClaudeOrgPolicy.Fetched {
			t.Fatal("device-only evidence missing or misclassified")
		}
		for _, ext := range *app.Extensions {
			switch {
			case ext.Kind == "hook" || ext.ID == "preloop":
				if ext.LoadState != excludedByOrg {
					t.Fatal("missing policy exclusion")
				}
				count++
			case ext.ID == "example":
				if ext.LoadState != "" {
					t.Fatal("allowlisted server marked excluded")
				}
			}
		}
	}
	if count != 2 {
		t.Fatalf("expected one hook and one excluded server; found %d", count)
	}
}

func TestClaudeOrgPolicyScopedReadsAndRepairs(t *testing.T) {
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	t.Setenv("CLAUDE_CONFIG_DIR", "")
	t.Setenv("ANTHROPIC_BASE_URL", "")
	home := t.TempDir()
	deps := inventoryTestDependencies(t, home)
	for _, tc := range []struct {
		doc                      string
		blocked, remote, partial bool
	}{
		{`{}`, false, false, false},
		{`{"newPolicy":true}`, false, true, false},
		{`{"allowManagedHooksOnly":false,"allowManagedMcpServersOnly":true,"allowedMcpServers":[{"serverName":"preloop"}],"deniedMcpServers":[{"serverName":"example"}],"strictKnownMarketplaces":[{"source":"github","repo":"preloop/claude-plugins"}],"permissions":{"deny":["mcp__example__*"]}}`, false, true, false},
		// The product repository is not the plugin marketplace (#2863).
		{`{"strictKnownMarketplaces":[{"source":"github","repo":"preloop/preloop"}]}`, true, true, false},
		{`{"permissions":{"deny":["mcp__preloop__write*"]}}`, true, true, false},
		{`{"strictKnownMarketplaces":[{"source":"github","repo":"preloop/*"}]}`, false, true, false},
		{`{"strictKnownMarketplaces":[{"source":"hostPattern","hostPattern":"^github[.]com$"}]}`, false, true, false},
		{`{"strictKnownMarketplaces":[{"source":"github","repo":"preloop/claude-plugins","ref":"other"}]}`, true, true, false},
		{`{"allowManagedHooksOnly":true,`, false, true, true},
	} {
		writeInventoryFixture(t, home, ".claude/remote-settings.json", tc.doc)
		p := inspectClaudeOrgPolicy(home, deps, "")
		if (len(p.Blocks) > 0) != tc.blocked || p.remotePolicyPossible() != tc.remote || p.Incomplete != tc.partial {
			t.Fatalf("unexpected facts: keys=%v blocks=%v partial=%v", p.CachedKeys, p.Blocks, p.Incomplete)
		}
	}
}

func TestClaudeOrgPolicySchemaFallbackKeepsOriginal(t *testing.T) {
	exts := []inventoryExtension{{Kind: "hook", ID: "PreToolUse", LoadState: excludedByOrg}}
	apps := []inventoryReportApplication{{AgentKind: "claude_code", ClaudeOrgPolicy: &claudeOrgPolicy{Fetched: true}, Extensions: &exts}}
	report := discoveryReportRequest{Evidence: &inventoryReportEvidence{SchemaVersion: 6, Applications: apps}, Candidates: []discoveryReportCandidate{{Extensions: &exts}}}
	var response discoveryReportResponse
	client := &rejectOrgPolicySchema{}
	if err := postInventoryReport(client, report, &response); err != nil {
		t.Fatal(err)
	}
	if !response.OrgPolicyOmitted || len(client.requests) != 2 {
		t.Fatal("server compatibility retry missing")
	}
	legacy, _ := json.Marshal(client.requests[1])
	if bytes.Contains(legacy, []byte("claude_org_policy")) || bytes.Contains(legacy, []byte("load_state")) || client.requests[1].Evidence.SchemaVersion != 5 {
		t.Fatal("older server received unsupported fields")
	}
	if exts[0].LoadState == "" || apps[0].ClaudeOrgPolicy == nil || report.Evidence.SchemaVersion != 6 {
		t.Fatal("compatibility retry mutated original observations")
	}
}

type rejectOrgPolicySchema struct{ requests []discoveryReportRequest }

func (c *rejectOrgPolicySchema) Post(_ string, body interface{}, _ interface{}) error {
	report := body.(discoveryReportRequest)
	c.requests = append(c.requests, report)
	if report.Evidence.SchemaVersion == 6 {
		return &api.APIError{StatusCode: 422, Body: `{"detail":[{"loc":["body","evidence","schema_version"],"type":"literal_error","input":6}]}`}
	}
	return nil
}

func TestClaudeProviderCacheEligibility(t *testing.T) {
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	t.Setenv("CLAUDE_CONFIG_DIR", "")
	t.Setenv("ANTHROPIC_BASE_URL", "")
	home := t.TempDir()
	deps := inventoryTestDependencies(t, home)
	writeInventoryFixture(t, home, ".claude/remote-settings.json", `{"allowManagedHooksOnly":true}`)
	bedrock, err := os.ReadFile(filepath.Join("testdata", "claude-org-policy", "provider-settings.json"))
	if err != nil {
		t.Fatal(err)
	}
	writeInventoryFixture(t, home, ".claude/settings.json", string(bedrock))
	p := inspectClaudeOrgPolicy(home, deps, "")
	if p.Fetched || p.remotePolicyPossible() || len(p.Blocks) > 0 || len(p.CachedKeys) == 0 {
		t.Fatal("Bedrock settings should retain cache evidence without applying remote policy or requiring consent")
	}
	writeInventoryFixture(t, home, ".claude/settings.json", `{"disableAllHooks":true}`)
	for _, key := range []string{"CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_MANTLE", "CLAUDE_CODE_USE_ANTHROPIC_AWS"} {
		t.Run(key, func(t *testing.T) {
			t.Setenv(key, "1")
			p := inspectClaudeOrgPolicy(home, deps, "")
			if p.Fetched || p.remotePolicyPossible() || !slices.Equal(p.Blocks, []string{orgDisableHooks}) {
				t.Fatal("process provider should exclude remote restrictions and retain local hook restrictions")
			}
			root, err := os.OpenRoot(home)
			if err != nil {
				t.Fatal(err)
			}
			defer root.Close()
			scoped := profileInventoryDependencies(deps, root, home)
			if !inspectClaudeOrgPolicy(home, scoped, "").Fetched {
				t.Fatal("another profile inherited the scanner's provider")
			}
		})
	}
}

func TestClaudeMCPSelectorsAndPluginOnlySurfaces(t *testing.T) {
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	for _, tc := range []struct {
		name, policy string
		server       MCPDef
		want         []string
		partial      bool
	}{
		{"url deny", `{"deniedMcpServers":[{"serverUrl":"https://example.com/*"}]}`, MCPDef{URL: "https://example.com/mcp/v1"}, []string{orgDeny}, false},
		{"other URL", `{"deniedMcpServers":[{"serverUrl":"https://example.com/*"}]}`, MCPDef{URL: "https://different.example.com/mcp/v1"}, nil, false},
		{"host case and default port", `{"deniedMcpServers":[{"serverUrl":"HTTPS://EXAMPLE.COM.:443/*"}]}`, MCPDef{URL: "https://example.com/mcp"}, []string{orgDeny}, false},
		{"case sensitive path", `{"deniedMcpServers":[{"serverUrl":"https://example.com/MCP/*"}]}`, MCPDef{URL: "https://example.com/mcp/v1"}, nil, false},
		{"exact host default port only", `{"deniedMcpServers":[{"serverUrl":"*://example.com/*"}]}`, MCPDef{URL: "http://example.com:8080/mcp"}, nil, false},
		{"exact host any port and path", `{"deniedMcpServers":[{"serverUrl":"*://example.com:*"}]}`, MCPDef{URL: "http://example.com:8080/mcp"}, []string{orgDeny}, false},
		{"wildcard host any port", `{"deniedMcpServers":[{"serverUrl":"https://*.EXAMPLE.COM/*"}]}`, MCPDef{URL: "https://mcp.example.com.:8443/mcp"}, []string{orgDeny}, false},
		{"variable URL deny", `{"deniedMcpServers":[{"serverUrl":"https://${HOST:-example.com}/*"}]}`, MCPDef{URL: "https://example.com/mcp"}, nil, true},
		{"variable URL allow", `{"allowManagedMcpServersOnly":true,"allowedMcpServers":[{"serverUrl":"https://${HOST}/*"}]}`, MCPDef{URL: "https://example.com/mcp"}, nil, true},
		{"variable command", `{"deniedMcpServers":[{"serverCommand":["${HOME}/bin/example"]}]}`, MCPDef{Command: "/home/example/bin/example"}, nil, true},
		{"variable argument on both sides", `{"deniedMcpServers":[{"serverCommand":["example","${ARG}"]}]}`, MCPDef{Command: "example", Args: []string{"${ARG}"}}, nil, true},
		{"command deny", `{"deniedMcpServers":[{"serverCommand":["example","fixture-private-arg"]}]}`, MCPDef{Command: "example", Args: []string{"fixture-private-arg"}}, []string{orgDeny}, false},
		{"other args", `{"deniedMcpServers":[{"serverCommand":["example","fixture-private-arg"]}]}`, MCPDef{Command: "example", Args: []string{"other"}}, nil, false},
		{"typed allow wins over name", `{"allowManagedMcpServersOnly":true,"allowedMcpServers":[{"serverName":"preloop"},{"serverUrl":"https://example.com/*"}]}`, MCPDef{URL: "https://other.example.com/mcp/v1"}, []string{orgMCP}, false},
		{"indeterminate", `{"deniedMcpServers":[{"serverUrl":"https://example.com/*"}]}`, MCPDef{}, nil, true},
		{"all plugin surfaces", `{"strictPluginOnlyCustomization":true}`, MCPDef{}, []string{orgPluginHooks, orgPluginMCP}, false},
		{"plugin hooks only", `{"strictPluginOnlyCustomization":["hooks"]}`, MCPDef{}, []string{orgPluginHooks}, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			_, r, err := readClaudePolicyFile([]byte(tc.policy), "linux")
			if err != nil {
				t.Fatal(err)
			}
			p := &claudeOrgPolicy{effective: r}
			p.observeMCP("preloop", tc.server)
			p.summarize()
			if !slices.Equal(p.Blocks, tc.want) || p.Incomplete != tc.partial {
				t.Fatalf("wrong blocks %v or incomplete %v", p.Blocks, p.Incomplete)
			}
			raw, _ := json.Marshal(p)
			var w bytes.Buffer
			p.writeReview(&w, "")
			for _, secret := range []string{"fixture-private-arg", "https://example.com/*"} {
				if bytes.Contains(raw, []byte(secret)) || strings.Contains(w.String(), secret) {
					t.Fatal("MCP selector escaped")
				}
			}
		})
	}
}

func TestClaudeOrgPolicyManagedHookPrecedence(t *testing.T) {
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	t.Setenv("CLAUDE_CONFIG_DIR", "")
	home := t.TempDir()
	deps := inventoryTestDependencies(t, home)
	managed, err := os.ReadFile(filepath.Join("testdata", "claude-org-policy", "managed-approvals.json"))
	if err != nil {
		t.Fatal(err)
	}
	writeInventoryFixture(t, home, ".claude/settings.json", `{"disableAllHooks":true}`)
	for _, tc := range []struct {
		name, override         string
		blocked, localExcluded bool
	}{
		{"user disables local hooks", `{}`, false, true},
		{"managed false takes precedence", `{"disableAllHooks":false}`, false, false},
		{"managed disables all hooks", `{"disableAllHooks":true}`, true, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			file := writeInventoryFixture(t, home, "managed-settings.json", string(managed))
			file, err := filepath.EvalSymlinks(file)
			if err != nil {
				t.Fatal(err)
			}
			writeInventoryFixture(t, home, "managed-settings.d/10-lock.json", tc.override)
			p := inspectClaudeOrgPolicy(home, deps, file)
			if !p.effective.ManagedApproval || slices.Contains(p.Blocks, orgDisableHooks) != tc.blocked {
				t.Fatalf("managed approval block mismatch: %v", p.Blocks)
			}
			scan := extensionScan{orgPolicy: p, home: home}
			scan.add(inventoryExtension{Kind: "hook", ID: "PreToolUse", SourceKind: "local"})
			if (scan.extensions[0].LoadState == excludedByOrg) != tc.localExcluded {
				t.Fatal("incorrect load state for the user hook")
			}
		})
	}
}

// protects=org_plugin derives from org-enabled plugin ids and the profile's
// installed plugin registry; fails_when=an enablement in the cached remote
// settings or the device managed settings is ignored, a non-Preloop or false
// entry counts as expected, or an installed entry is not seen;
// no_claim=whether Claude Code actually loads the installed plugin.
func TestClaudeOrgPluginStatus(t *testing.T) {
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	t.Setenv("CLAUDE_CONFIG_DIR", "")
	t.Setenv("ANTHROPIC_BASE_URL", "")
	installed := `{"version":2,"plugins":{"preloop@preloop":[{"scope":"user","installPath":"/plugins/preloop","version":"1.0.0"}]}}`
	strict := `{"version":2,"plugins":{"preloop-strict@preloop":[{"scope":"user","installPath":"/plugins/strict","version":"1.0.0"}]}}`
	for _, tc := range []struct {
		name, remote, managed, registry, want string
	}{
		{"no source", `{"model":"example"}`, "", installed, "not_expected"},
		{"disabled or other plugin", `{"enabledPlugins":{"preloop@preloop":false,"example@example":true}}`, "", "", "not_expected"},
		{"remote missing", `{"enabledPlugins":{"preloop@preloop":true}}`, "", "", "missing"},
		{"remote other variant installed", `{"enabledPlugins":{"preloop@preloop":true}}`, "", strict, "missing"},
		{"remote present", `{"enabledPlugins":{"preloop@preloop":true}}`, "", installed, "present"},
		{"strict present", `{"enabledPlugins":{"preloop-strict@preloop":true}}`, "", strict, "present"},
		{"managed missing", "", `{"enabledPlugins":{"preloop-strict@preloop":true}}`, "", "missing"},
		{"managed present", "", `{"enabledPlugins":{"preloop@preloop":true}}`, installed, "present"},
		{"unreadable registry", `{"enabledPlugins":{"preloop@preloop":true}}`, "", `{"plugins":`, "missing"},
		// An id with no installation record is malformed (as the extension
		// inventory treats it), so the plugin is not installed.
		{"empty install record", `{"enabledPlugins":{"preloop@preloop":true}}`, "", `{"version":2,"plugins":{"preloop@preloop":[]}}`, "missing"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			home := t.TempDir()
			deps := inventoryTestDependencies(t, home)
			if tc.remote != "" {
				writeInventoryFixture(t, home, ".claude/remote-settings.json", tc.remote)
			}
			if tc.registry != "" {
				writeInventoryFixture(t, home, ".claude/plugins/installed_plugins.json", tc.registry)
			}
			managed := ""
			if tc.managed != "" {
				writeInventoryFixture(t, home, "managed-settings.json", tc.managed)
				resolved, err := filepath.EvalSymlinks(filepath.Join(home, "managed-settings.json"))
				if err != nil {
					t.Fatal(err)
				}
				managed = resolved
			}
			if got := inspectClaudeOrgPolicy(home, deps, managed).OrgPlugin; got != tc.want {
				t.Fatalf("org_plugin = %q, want %q", got, tc.want)
			}
		})
	}
}

// protects=a server without org plugin status still records the schema 6
// policy summary; fails_when=the 7 to 6 retry keeps org_plugin, drops the
// policy, or mutates the caller's report; no_claim=fallbacks below schema 6.
func TestClaudeOrgPluginSchemaFallback(t *testing.T) {
	exts := []inventoryExtension{{Kind: "hook", ID: "PreToolUse", LoadState: excludedByOrg}}
	apps := []inventoryReportApplication{{AgentKind: "claude_code", ClaudeOrgPolicy: &claudeOrgPolicy{Fetched: true, OrgPlugin: "missing"}, Extensions: &exts}}
	report := discoveryReportRequest{Evidence: &inventoryReportEvidence{SchemaVersion: 7, Applications: apps}, Candidates: []discoveryReportCandidate{{Extensions: &exts}}}
	var response discoveryReportResponse
	client := &rejectSchemaAbove{max: 6}
	if err := postInventoryReport(client, report, &response); err != nil {
		t.Fatal(err)
	}
	if len(client.requests) != 2 || response.OrgPolicyOmitted {
		t.Fatalf("expected one 7 to 6 retry; got %d requests", len(client.requests))
	}
	sent, _ := json.Marshal(client.requests[1])
	if bytes.Contains(sent, []byte("org_plugin")) || !bytes.Contains(sent, []byte("claude_org_policy")) || !bytes.Contains(sent, []byte("load_state")) || client.requests[1].Evidence.SchemaVersion != 6 {
		t.Fatalf("schema 6 retry has the wrong shape: %s", sent)
	}
	if apps[0].ClaudeOrgPolicy.OrgPlugin != "missing" || report.Evidence.SchemaVersion != 7 {
		t.Fatal("compatibility retry mutated original observations")
	}
}

type rejectSchemaAbove struct {
	max      int
	requests []discoveryReportRequest
}

func (c *rejectSchemaAbove) Post(_ string, body interface{}, _ interface{}) error {
	report := body.(discoveryReportRequest)
	c.requests = append(c.requests, report)
	if report.Evidence.SchemaVersion > c.max {
		return &api.APIError{StatusCode: 422, Body: `{"detail":[{"loc":["body","evidence","schema_version"],"type":"literal_error","input":7}]}`}
	}
	return nil
}
