package cmd

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
)

// Every test states its card: protects / fails_when / no_claim. Fixture
// policy files are written under t.TempDir(); no real machine config is read.

type codexFixture struct {
	t     *testing.T
	home  string
	root  string
	paths codexPolicyPaths
}

func newCodexFixture(t *testing.T) *codexFixture {
	t.Helper()
	base, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	f := &codexFixture{t: t, home: filepath.Join(base, "home", "jane"), root: filepath.Join(base, "system")}
	f.paths = codexManagedPolicyPaths("darwin", f.home, "jane").under(f.root)
	for _, dir := range []string{f.home, f.root} {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	return f
}

func (f *codexFixture) write(path, content string) {
	f.t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		f.t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
		f.t.Fatal(err)
	}
}

func (f *codexFixture) user(relative, content string) {
	f.write(filepath.Join(f.home, relative), content)
}

func (f *codexFixture) policy(host string) *codexManagedPolicy {
	return inspectCodexManagedPolicy(readManagedInventoryConfig, f.paths, host)
}

func (f *codexFixture) scan(p *codexManagedPolicy, projects ...string) []inventoryExtension {
	f.t.Helper()
	scan := newExtensionScan(f.home, "codex-cli", "salt", false)
	scan.codexPolicy = p
	extensions, _ := scan.collect(false, projects...)
	return extensions
}

func codexLoadStates(extensions []inventoryExtension, kind string) map[string]string {
	states := map[string]string{}
	for _, ext := range extensions {
		if ext.Kind == kind {
			key := ext.ID
			if kind == "hook" {
				key = ext.Scope + ":" + ext.Event
			}
			states[key] = ext.LoadState
		}
	}
	return states
}

func codexPlist(entries map[string]string) string {
	var b strings.Builder
	b.WriteString(`<?xml version="1.0" encoding="UTF-8"?>` + "\n" + `<plist version="1.0"><dict>`)
	for key, value := range entries {
		b.WriteString("<key>" + key + "</key><string>" + base64.StdEncoding.EncodeToString([]byte(value)) + "</string>")
	}
	b.WriteString("</dict></plist>\n")
	return b.String()
}

// protects=a requirements allowlist marks only the unlisted user MCP server;
// fails_when=the listed server is marked, the unlisted one is not, or the
// block id is missing; no_claim=says nothing about a cloud-layer allowlist;
// temp-dir files stand in for /etc/codex and ~/.codex.
func TestCodexPolicyMCPAllowlistMarksUnlistedServer(t *testing.T) {
	f := newCodexFixture(t)
	// Exercise the identifier redaction seen with drive letters on Windows.
	f.home = filepath.Join(f.home, "docs")
	f.write(f.paths.Requirements, "[mcp_servers.docs.identity]\ncommand = \"docs-mcp\"\n")
	f.user(".codex/config.toml", "[mcp_servers.docs]\ncommand = \"docs-mcp\"\n[mcp_servers.scratch]\ncommand = \"scratch-mcp\"\n")
	p := f.policy("")
	// Inspect local names so report redaction cannot obscure which server
	// received each policy state.
	scan := newExtensionScan(f.home, "codex-cli", "salt", true)
	scan.codexPolicy = p
	extensions, _ := scan.collect(false)
	states := codexLoadStates(extensions, "mcp_server")
	if got, ok := states["docs"]; !ok || got != "" {
		t.Fatalf("listed server: %q present=%v", got, ok)
	}
	if len(states) != 2 || states["scratch"] != excludedByOrg {
		t.Fatalf("want only the unlisted server blocked, got %v", states)
	}
	if !slices.Contains(p.Blocks, codexBlockMCP) || p.Incomplete || p.Cloud != "not_inspected" {
		t.Fatalf("policy = %+v", p)
	}
	if !slices.Equal(p.Sources, []string{codexSourceRequirements}) || !slices.Equal(p.Keys, []string{"mcp_servers"}) {
		t.Fatalf("sources=%v keys=%v", p.Sources, p.Keys)
	}
}

// protects=each documented identity form admits a matching server and blocks
// a non-matching one, and an empty table blocks all; fails_when=a form is
// evaluated loosely (prefix as exact, unanchored regex, unordered args);
// no_claim=vendor-documented matcher fixtures stand in for a live Codex run.
func TestCodexPolicyMCPIdentityForms(t *testing.T) {
	cases := []struct {
		name, entry string
		match, miss MCPDef
	}{
		{"string command", `identity = { command = "docs-mcp" }`, MCPDef{Command: "docs-mcp"}, MCPDef{Command: "other-mcp"}},
		{"structured exact", `identity = { command = { executable = "npx", args = [{ match = "exact", value = "-y" }, { match = "exact", value = "docs-mcp" }] } }`, MCPDef{Command: "npx", Args: []string{"-y", "docs-mcp"}}, MCPDef{Command: "npx", Args: []string{"docs-mcp", "-y"}}},
		{"structured prefix", `identity = { command = { executable = "npx", args = [{ match = "prefix", value = "@example/" }] } }`, MCPDef{Command: "npx", Args: []string{"@example/docs"}}, MCPDef{Command: "npx", Args: []string{"@other/docs"}}},
		{"structured regex", `identity = { command = { executable = "npx", args = [{ match = "regex", expression = "docs-v[0-9]+" }] } }`, MCPDef{Command: "npx", Args: []string{"docs-v2"}}, MCPDef{Command: "npx", Args: []string{"docs-v2-evil"}}},
		{"url string", `identity = { url = "https://mcp.example.com/v1" }`, MCPDef{URL: "https://mcp.example.com/v1"}, MCPDef{URL: "https://mcp.example.com/v2"}},
		{"url prefix", `identity = { url = { match = "prefix", value = "https://mcp.example.com/" } }`, MCPDef{URL: "https://mcp.example.com/v1"}, MCPDef{URL: "https://mcp.example.net/v1"}},
		{"url regex", `identity = { url = { match = "regex", expression = "https://[a-z]+\\.example\\.com/v1" } }`, MCPDef{URL: "https://mcp.example.com/v1"}, MCPDef{URL: "https://mcp.example.com.evil.test/v1"}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			f := newCodexFixture(t)
			f.write(f.paths.Requirements, "[mcp_servers.docs]\n"+tc.entry+"\n")
			p := f.policy("")
			if p.excludesMCP("docs", tc.match) {
				t.Fatal("matching server was blocked")
			}
			if !p.excludesMCP("docs", tc.miss) {
				t.Fatal("non-matching server was admitted")
			}
			if p.Incomplete {
				t.Fatal("evaluable matcher marked the policy incomplete")
			}
		})
	}
	t.Run("empty table blocks all", func(t *testing.T) {
		f := newCodexFixture(t)
		f.write(f.paths.Requirements, "[mcp_servers]\n")
		p := f.policy("")
		if !p.excludesMCP("docs", MCPDef{Command: "docs-mcp"}) || !slices.Contains(p.Blocks, codexBlockMCP) {
			t.Fatalf("empty allowlist admitted a server: %+v", p)
		}
	})
	t.Run("unknown matcher is partial, not a guess", func(t *testing.T) {
		f := newCodexFixture(t)
		f.write(f.paths.Requirements, "[mcp_servers.docs]\nidentity = { url = { glob = \"https://*.example.com\" } }\n")
		p := f.policy("")
		if p.excludesMCP("docs", MCPDef{URL: "https://mcp.example.com"}) || !p.Incomplete {
			t.Fatalf("unknown matcher: incomplete=%v", p.Incomplete)
		}
	})
}

// protects=the collector marks user and project hooks under managed-only,
// then marks all observed hook scopes under hooks-off;
// fails_when=an expected hook is absent or has the wrong load state;
// no_claim=synthetic hook files are inspected without running the hook.
func TestCodexPolicyHookBlocks(t *testing.T) {
	f := newCodexFixture(t)
	const body = `{"hooks":{"PreToolUse":[{"matcher":"*","hooks":[{"type":"command","command":"/usr/local/bin/audit-fixture"}]}]}}`
	f.user(".codex/hooks.json", body)
	project := filepath.Join(f.root, "project")
	f.write(filepath.Join(project, ".codex", "hooks.json"), body)
	f.write(f.paths.Hooks, body)
	for _, test := range []struct {
		name, requirements, block, managedState string
	}{
		{"managed hooks only", "allow_managed_hooks_only = true", codexBlockHooksOnly, ""},
		{"hooks off", "[features]\nhooks = false", codexBlockHooksOff, excludedByOrg},
	} {
		t.Run(test.name, func(t *testing.T) {
			f.write(f.paths.Requirements, test.requirements)
			p := f.policy("")
			states := codexLoadStates(f.scan(p, project), "hook")
			if len(states) != 3 || states["user:PreToolUse"] != excludedByOrg ||
				states["project:PreToolUse"] != excludedByOrg || states["managed:PreToolUse"] != test.managedState {
				t.Fatalf("hook states: %v", states)
			}
			if !slices.Equal(p.Blocks, []string{test.block}) {
				t.Fatalf("blocks: %v", p.Blocks)
			}
		})
	}
}

// protects=both cached plugins and their bundled entries reflect policy;
// fails_when=features-off leaves a plugin or bundle loaded, the listed source
// is blocked, or an unlisted source is admitted;
// no_claim=synthetic cache entries and Git URLs, with no network fetch or load.
func TestCodexPolicyPluginBlocks(t *testing.T) {
	f := newCodexFixture(t)
	for _, market := range []string{"listed", "unlisted"} {
		path := ".codex/plugins/cache/" + market + "/" + market + "/1.0.0/"
		f.user(path+".codex-plugin/plugin.json", `{"name":"`+market+`"}`)
		f.user(path+"skills/review/SKILL.md", "---\nname: review\n---\nSynthetic skill")
		f.user(path+"hooks/hooks.json", `{"hooks":{"Stop":[{"hooks":[{"command":"/opt/fixture/audit"}]}]}}`)
	}
	f.user(".codex/config.toml", `
[marketplaces.listed]
source_type = "git"
source = "https://git.example.com/example/plugins"
[marketplaces.unlisted]
source_type = "git"
source = "https://git.example.com/other/plugins"
`)
	f.write(f.paths.Requirements, "[features]\nplugins = false\n")
	p := f.policy("")
	exts := f.scan(p)
	if len(exts) != 6 || !slices.Contains(p.Blocks, codexBlockPlugins) {
		t.Fatalf("expected both installed plugins and their bundled hooks and skills: %+v", exts)
	}
	for _, ext := range exts {
		if ext.LoadState != excludedByOrg {
			t.Fatalf("features.plugins=false did not mark %s", ext.ID)
		}
	}

	f.write(f.paths.Requirements, `
[marketplaces]
restrict_to_allowed_sources = true
[marketplaces.allowed_sources.listed]
source = "git"
url = "https://git.example.com/example/plugins.git"
`)
	p = f.policy("")
	exts = f.scan(p)
	if len(exts) != 6 || p.Incomplete || !slices.Contains(p.Blocks, codexBlockMarkets) {
		t.Fatalf("marketplace policy incomplete or missing: %+v, extensions=%+v", p, exts)
	}
	for _, ext := range exts {
		want := ""
		if strings.HasPrefix(ext.ID, "unlisted") {
			want = excludedByOrg
		}
		if ext.LoadState != want {
			t.Fatalf("%s load_state: got %q want %q", ext.ID, ext.LoadState, want)
		}
	}
	f.write(f.paths.Requirements, "allow_managed_hooks_only = true")
	for _, ext := range f.scan(f.policy("")) {
		if (ext.LoadState == excludedByOrg) != (ext.Kind == "hook") {
			t.Fatalf("managed-hooks-only should block only the bundled hooks: %+v", ext)
		}
	}
	if p.excludesPlugin(codexMarketplace{}) || !p.Incomplete {
		t.Fatal("an unknown source must be marked partial")
	}
}

// protects=the documented order system < legacy < MDM with scalar replace and
// table merge; fails_when=a lower layer wins, or a table from one layer
// replaces the other's keys; no_claim=the cloud layer, which sits between
// system and legacy, is not read; an XML plist stands in for the managed
// preferences file (binary plist decoding has its own fixture).
func TestCodexPolicyLayerPrecedence(t *testing.T) {
	f := newCodexFixture(t)
	f.write(f.paths.Requirements, "allow_managed_hooks_only = true\nmodel_provider = \"system\"\n[mcp_servers.docs.identity]\ncommand = \"docs-mcp\"\n")
	f.write(f.paths.Legacy, "model_provider = \"legacy\"\n[features]\nplugins = false\n")
	p := f.policy("")
	if p.effective["model_provider"] != "legacy" {
		t.Fatalf("legacy must override system, got %v", p.effective["model_provider"])
	}
	f.write(f.paths.Plists[1], codexPlist(map[string]string{
		"requirements_toml_base64": "allow_managed_hooks_only = false\nmodel_provider = \"mdm\"\n[mcp_servers.search.identity]\nurl = \"https://search.example.com/mcp\"\n",
		"config_toml_base64":       "model = \"fixture\"\n",
	}))
	p = f.policy("")
	if p.effective["model_provider"] != "mdm" || p.managedHooksOnly() {
		t.Fatalf("MDM must override lower layers: %v", p.effective)
	}
	servers, _ := codexTable(p.effective, "mcp_servers")
	if len(servers) != 2 || servers["docs"] == nil || servers["search"] == nil {
		t.Fatalf("tables must merge by key, got %v", servers)
	}
	if !p.pluginsOff() {
		t.Fatal("legacy table key was lost in the merge")
	}
	want := []string{codexSourceRequirements, codexSourceLegacy, codexSourceMDMReqs, codexSourceMDMConfig}
	if !slices.Equal(p.Sources, want) || p.Incomplete {
		t.Fatalf("sources = %v incomplete=%v", p.Sources, p.Incomplete)
	}
}

// protects=provider classification by enrolled host or header name;
// fails_when=another host is reported as Preloop, or an enforced provider is
// reported as none; no_claim=does not prove traffic actually flows through
// Preloop, only what the readable layers enforce.
func TestCodexPolicyProvider(t *testing.T) {
	provider := func(body string) string {
		f := newCodexFixture(t)
		if body != "" {
			f.write(f.paths.Requirements, body)
		}
		return f.policy("preloop.example.com").Provider
	}
	if got := provider("model_provider = \"gw\"\n[model_providers.gw]\nbase_url = \"https://preloop.example.com/openai/v1\"\n"); got != "preloop" {
		t.Fatalf("enrolled host = %q", got)
	}
	if got := provider("model_provider = \"gw\"\n[model_providers.gw]\nbase_url = \"https://llm.example.net/v1\"\n"); got != "other" {
		t.Fatalf("other host = %q", got)
	}
	if got := provider("model_provider = \"gw\"\n[model_providers.gw]\nbase_url = \"https://llm.example.net/v1\"\n[model_providers.gw.http_headers]\nX-Preloop-ChatGPT-Workspace = \"ws-fixture\"\n"); got != "preloop" {
		t.Fatalf("header name = %q", got)
	}
	if got := provider("[model_providers.gw]\nbase_url = \"https://preloop.example.com/openai/v1\"\n"); got != "none" {
		t.Fatalf("no model_provider = %q", got)
	}
	if got := provider(""); got != "none" {
		t.Fatalf("no files = %q", got)
	}
}

// protects=a symlinked, malformed or binary source is an error and never
// absence, while a missing file is clean absence; fails_when=a refused source
// yields a complete policy or its content is used; no_claim=other sources on
// the same device are still reported.
func TestCodexPolicyRefusals(t *testing.T) {
	t.Run("symlink", func(t *testing.T) {
		f := newCodexFixture(t)
		target := filepath.Join(f.root, "elsewhere.toml")
		f.write(target, "allow_managed_hooks_only = true\n")
		if err := os.MkdirAll(filepath.Dir(f.paths.Requirements), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.Symlink(target, f.paths.Requirements); err != nil {
			t.Skip("symlinks unavailable")
		}
		p := f.policy("")
		if !p.Incomplete || len(p.errorCodes) != 1 || len(p.Sources) != 0 || len(p.Blocks) != 0 {
			t.Fatalf("symlinked source: %+v codes=%v", p, p.errorCodes)
		}
	})
	t.Run("malformed", func(t *testing.T) {
		f := newCodexFixture(t)
		f.write(f.paths.Requirements, "allow_managed_hooks_only = = true\n")
		f.write(f.paths.Legacy, "[features]\nhooks = false\n")
		p := f.policy("")
		if !p.Incomplete || !slices.Equal(p.errorCodes, []string{"parse_failed"}) || !slices.Equal(p.Sources, []string{codexSourceLegacy}) {
			t.Fatalf("malformed source: %+v codes=%v", p, p.errorCodes)
		}
	})
	t.Run("binary plist", func(t *testing.T) {
		f := newCodexFixture(t)
		f.write(f.paths.Plists[0], "bplist00\x00\x01")
		p := f.policy("")
		if !p.Incomplete || !slices.Equal(p.errorCodes, []string{"parse_failed"}) {
			t.Fatalf("binary plist: %+v codes=%v", p, p.errorCodes)
		}
	})
	t.Run("missing", func(t *testing.T) {
		p := newCodexFixture(t).policy("")
		if p.Incomplete || len(p.Sources) != 0 || len(p.Blocks) != 0 || len(p.Keys) != 0 || p.Provider != "none" || p.Cloud != "not_inspected" {
			t.Fatalf("missing files: %+v", p)
		}
	})
}

// protects=the full report sends the Codex safe vocabulary, managed extension
// rows and one system context; fails_when=policy values, paths or private keys
// leak through the wire DTO, the host is unwired or the cloud note disappears;
// no_claim=fixture files and authenticated client stand in for live enrollment.
func TestCodexPolicyReportCarriesNoValues(t *testing.T) {
	f := newCodexFixture(t)
	f.write(f.paths.Requirements, `
model_provider = "fixture"
secret_setting = "private-setting"
[mcp_servers.docs.identity]
url = { match = "regex", expression = "https://rule-pattern[.]example[.]com/.*" }
[rules]
prefix_rules = ["fixture-policy-pattern"]
`)
	f.write(f.paths.Config, `
[model_providers.fixture]
base_url = "https://preloop.example.net/private-route"
[model_providers.fixture.http_headers]
X-Fixture-Token = "header-value-fixture"
[mcp_servers.preloop]
url = "https://preloop.example.net/private-mcp"
`)
	f.write(f.paths.Hooks, `{"hooks":{"PreToolUse":[{"hooks":[{"command":"/opt/fixture/preloop agents permission-hook --secret fixture-argument"}]}]}}`)
	f.user(".codex/config.toml", `[mcp_servers.docs]
url = "https://mcp.example.com/private-user-route"
`)
	deps := inventoryTestDependencies(t, f.home)
	old := inventoryProbes
	t.Cleanup(func() { inventoryProbes = old })
	deps.CodexPaths = func(home, _ string) codexPolicyPaths {
		if home != f.home {
			t.Fatalf("unexpected profile %q", home)
		}
		return f.paths
	}
	inventoryProbes = deps
	oldUsername := deviceProbes.Username
	t.Cleanup(func() { deviceProbes.Username = oldUsername })
	deviceProbes.Username = func() (string, error) { return "fixture-login", nil }
	client := api.NewClientWithToken("https://preloop.example.net:8443", "fixture")
	report, _, err := collectDiscoveryInventoryReport("fixture-salt", "test-device", client.BaseURL(), false)
	if err != nil {
		t.Fatal(err)
	}
	if report.Evidence.SchemaVersion != 8 || len(report.Evidence.Applications) != 2 || len(report.Candidates) != 1 {
		t.Fatalf("report contexts: %+v", report.Evidence)
	}
	app := report.Evidence.Applications[0]
	p := app.CodexManagedPolicy
	system := report.Evidence.Applications[1]
	if app.AgentKind != "codex" || p == nil || p.Provider != "preloop" || p.Incomplete || system.AgentKind != "codex" ||
		system.ConfigScope != "managed_config" || system.ProfileRef != "" || system.Extensions != nil {
		t.Fatalf("Codex applications: %+v", report.Evidence.Applications)
	}
	var managed int
	for _, ext := range *app.Extensions {
		if ext.Scope == "managed" {
			managed++
			if ext.LoadState != "" || ext.ContentHash == "" {
				t.Fatalf("managed extension: %+v", ext)
			}
		}
	}
	if managed != 2 {
		t.Fatalf("managed scope missing: %+v", *app.Extensions)
	}
	if len(reportedContentPairs(report)) != 0 {
		t.Fatal("managed policy definitions must remain metadata-only")
	}
	data, err := json.Marshal(report)
	if err != nil {
		t.Fatal(err)
	}
	var review bytes.Buffer
	writeCodexManagedPolicy(&review, p)
	for _, output := range []string{string(data), review.String()} {
		for _, leak := range []string{"https://", "private-route", "private-mcp", "private-user-route", "private-setting", "header-value", "fixture-policy-pattern", "fixture-argument", "rule-pattern", "secret_setting", "X-Fixture", f.root, f.home, "/opt/fixture", "/etc/codex", "prefix_rules"} {
			if strings.Contains(output, leak) {
				t.Fatalf("%q leaked into report or local policy summary", leak)
			}
		}
	}
	if !slices.Equal(p.Keys, []string{"model_provider", "mcp_servers", "rules"}) ||
		!strings.Contains(string(data), `"cloud":"not_inspected"`) ||
		!strings.Contains(review.String(), "Workspace (cloud) policy is not inspected on the device") {
		t.Fatalf("policy fields: %+v, review: %s", p, review.String())
	}
}

type codexSchema7Client struct {
	attempts int
	stored   []byte
}

func (c *codexSchema7Client) Post(_ string, body any, response any) error {
	c.attempts++
	report := body.(discoveryReportRequest)
	if report.Evidence.SchemaVersion > 7 {
		return &api.APIError{StatusCode: 422, Body: `{"detail":[{"loc":["body","evidence","schema_version"],"input":8,"type":"literal_error"}]}`}
	}
	var err error
	c.stored, err = json.Marshal(report)
	if err == nil {
		response.(*discoveryReportResponse).Received = len(report.Candidates)
	}
	return err
}

// protects=schema 7 receives the two candidates and retains Claude's org
// policy and load state; fails_when=the compatibility retry fails, retains
// any schema 8 Codex fields or mutates the original report;
// no_claim=the transport is pinned to the schema 7 validation error.
func TestCodexPolicySchema8Downgrade(t *testing.T) {
	codex := []inventoryExtension{
		{Kind: "plugin", ID: "review", Scope: "user", LoadState: excludedByOrg},
		{Kind: "hook", ID: "Stop", Scope: "managed"},
	}
	claude := []inventoryExtension{{Kind: "hook", ID: "Stop", Scope: "user", LoadState: excludedByOrg}}
	report := discoveryReportRequest{
		Candidates: []discoveryReportCandidate{
			{AgentKind: "codex", ConfigPathHash: "shared", Extensions: &codex},
			{AgentKind: "claude_code", ConfigPathHash: "shared", Extensions: &claude},
		},
		Evidence: &inventoryReportEvidence{
			SchemaVersion: 8,
			StartedAt:     time.Unix(1, 0),
			Applications: []inventoryReportApplication{
				{AgentKind: "codex", ConfigPathHash: "shared", CodexManagedPolicy: &codexManagedPolicy{Cloud: codexCloudNotInspected}, Extensions: &codex},
				{AgentKind: "claude_code", ConfigPathHash: "shared", ClaudeOrgPolicy: &claudeOrgPolicy{OrgPlugin: "present"}, Extensions: &claude},
				{AgentKind: "codex", ConfigPathHash: "system", ConfigScope: "managed_config"},
			},
		},
	}
	client := &codexSchema7Client{}
	var response discoveryReportResponse
	if err := postInventoryReport(client, report, &response); err != nil {
		t.Fatal(err)
	}
	got := string(client.stored)
	if client.attempts != 2 || response.Received != 2 ||
		!strings.Contains(got, `"schema_version":7`) ||
		!strings.Contains(got, `"org_plugin":"present"`) ||
		strings.Count(got, `"load_state":"installed_but_not_loaded"`) != 2 ||
		strings.Count(got, `"id":"review"`) != 2 ||
		strings.Contains(got, "codex_managed_policy") || strings.Contains(got, "managed_config") ||
		strings.Contains(got, `"scope":"managed"`) {
		t.Fatalf("old fixture stored unexpected report: %s", got)
	}
	if report.Evidence.Applications[0].CodexManagedPolicy == nil || len(codex) != 2 || codex[0].LoadState == "" {
		t.Fatal("retry changed the original report")
	}
}

// protects=the documented file locations per OS; fails_when=a path outside
// the allowlist is read or the per-user managed preferences path is dropped;
// no_claim=does not prove the vendor still reads these paths.
func TestCodexManagedPolicyPaths(t *testing.T) {
	darwin := codexManagedPolicyPaths("darwin", "/Users/jane", "jane")
	if darwin.Requirements != "/private/etc/codex/requirements.toml" || darwin.Legacy != "/private/etc/codex/managed_config.toml" || len(darwin.Plists) != 2 || darwin.Plists[1] != "/Library/Managed Preferences/jane/com.openai.codex.plist" {
		t.Fatalf("darwin = %+v", darwin)
	}
	if linux := codexManagedPolicyPaths("linux", "/home/jane", "jane"); len(linux.Plists) != 0 || linux.Hooks != "/etc/codex/hooks.json" {
		t.Fatalf("linux = %+v", linux)
	}
	if traversal := codexManagedPolicyPaths("darwin", "/Users/jane", ".."); len(traversal.Plists) != 1 {
		t.Fatalf("login must not traverse: %+v", traversal)
	}
	t.Setenv("ProgramData", `C:\ProgramData`)
	windows := codexManagedPolicyPaths("windows", `C:\Users\jane`, "jane")
	if !strings.Contains(windows.Requirements, "OpenAI") || !strings.HasSuffix(windows.Legacy, "managed_config.toml") || len(windows.Plists) != 0 {
		t.Fatalf("windows = %+v", windows)
	}
}

// protects=the collector reads binary system managed preferences without spawning a process;
// fails_when=the decoded requirement is missing or the policy is partial;
// no_claim=the fixture stands in for a macOS MDM payload.
func TestCodexPolicyBinaryPlist(t *testing.T) {
	f := newCodexFixture(t)
	// Binary plist generated with Python's plistlib, including a string
	// requirement, a data config and an unrelated nested preference.
	data, err := base64.StdEncoding.DecodeString(
		"YnBsaXN0MDDTAQIDBAUGXxASY29uZmlnX3RvbWxfYmFzZTY0XxAYcmVxdWlyZW1lbnRzX3RvbWxfYmFzZTY0WXVucmVsYXRlZE8QEm1vZGVsID0gJ2ZpeHR1cmUnCl8QLFlXeHNiM2RmYldGdVlXZGxaRjlvYjI5cmMxOXZibXg1SUQwZ2RISjFaUW890QcIVGxpc3SiCQoQAFdmaXh0dXJlCA8kP0lejZCVmJoAAAAAAAABAQAAAAAAAAALAAAAAAAAAAAAAAAAAAAAog==",
	)
	if err != nil {
		t.Fatal(err)
	}
	f.write(f.paths.Plists[0], string(data))
	p := f.policy("")
	if p.Incomplete || !p.managedHooksOnly() || !slices.Equal(p.Sources, []string{codexSourceMDMReqs, codexSourceMDMConfig}) {
		t.Fatalf("binary policy: %+v", p)
	}
}

// protects=the discover command renders the managed policy in text and JSON;
// fails_when=the normal discovery path drops the policy or exposes its values;
// no_claim=synthetic home, local policy files and a mocked discovery endpoint.
func TestCodexPolicyDiscoverCommand(t *testing.T) {
	codexSpec := specByName(t, "Codex CLI")
	setupDiscoveryHome(t)
	f := newCodexFixture(t)
	f.user(".codex/config.toml", `model = "fixture"`)
	f.write(f.paths.Requirements, `
model_provider = "preloop"
[model_providers.preloop]
name = "Preloop"
base_url = "https://preloop.example.com/openai/v1"
wire_api = "responses"
requires_openai_auth = true
supports_websockets = false
[model_providers.preloop.http_headers]
X-Preloop-ChatGPT-Workspace = "fixture-private-header"

[mcp_servers.preloop]
identity = { url = "https://preloop.example.com/mcp/v1" }
`)
	deps := inventoryTestDependencies(t, f.home)
	deps.CodexPaths = func(string, string) codexPolicyPaths { return f.paths }
	old := inventoryProbes
	t.Cleanup(func() { inventoryProbes = old })
	inventoryProbes = deps
	agentSpecs = []agentSpec{codexSpec}
	codexKeychainPresenceProbe = func() bool { return false }
	server, _ := newDiscoveryServer(t)
	useDiscoveryServer(t, server.URL)
	cmd := newDiscoverTestCmd(t, "--no-onboard-prompt")
	out := captureStdout(t, func() error { return runAgentsDiscover(cmd, nil) })
	note := "Workspace (cloud) policy is not inspected on the device"
	for _, want := range []string{"Codex CLI", "Managed policy", "Routed through Preloop by policy: yes", note, "MCP allowlist"} {
		if !strings.Contains(out, want) {
			t.Fatalf("discover output missing %q", want)
		}
	}
	jsonCmd := newDiscoverTestCmd(t, "--json")
	var jsonOutput bytes.Buffer
	jsonCmd.SetOut(&jsonOutput)
	if err := runAgentsDiscover(jsonCmd, nil); err != nil {
		t.Fatal(err)
	}
	for _, raw := range []string{out, jsonOutput.String()} {
		if strings.Contains(raw, "fixture-private-header") || strings.Contains(raw, "preloop.example.com") {
			t.Fatal("local policy output contained a protected value")
		}
	}
	var rows []discoveryJSON
	if err := json.Unmarshal(jsonOutput.Bytes(), &rows); err != nil {
		t.Fatal(err)
	}
	if len(rows) != 1 || rows[0].CodexManagedPolicy == nil ||
		rows[0].CodexManagedPolicy.Provider != "preloop" ||
		rows[0].CodexManagedPolicy.Cloud != codexCloudNotInspected {
		t.Fatalf("unexpected safe discovery rows: %s", &jsonOutput)
	}

	// The initial command showed the same agent row with no managed policy
	// details. Keep the equivalent synthetic CLI comparison free of paths.
	for _, line := range strings.Split(out, "\n") {
		if strings.Contains(line, "Codex CLI") || strings.HasPrefix(line, "  Managed policy") ||
			strings.HasPrefix(line, "    Sources:") || strings.HasPrefix(line, "    Blocks:") ||
			strings.HasPrefix(line, "    Routed through") || strings.HasPrefix(line, "    Workspace (cloud)") {
			if !strings.Contains(line, f.home) {
				t.Log(line)
			}
		}
	}
}

// protects=macOS managed preferences use the account login for a custom home;
// fails_when=the collector reads the plist under the home basename, uses the
// reporter's login for another profile or silently claims complete coverage;
// no_claim=synthetic account lookup and local fixture files stand in for MDM.
func TestCodexManagedPolicyUsesProfileLogin(t *testing.T) {
	f := newCodexFixture(t)
	originalSpecs := agentSpecs
	agentSpecs = []agentSpec{specByName(t, "Codex CLI")}
	t.Cleanup(func() { agentSpecs = originalSpecs })
	const login = "fixture-login"
	f.user(".codex/config.toml", "model = 'fixture'\n")
	deps := inventoryTestDependencies(t, f.home)
	deps.CodexPaths = func(home, login string) codexPolicyPaths {
		return codexManagedPolicyPaths("darwin", home, login).under(f.root)
	}
	withLogin := deps.CodexPaths(f.home, login)
	f.write(withLogin.Plists[1], codexPlist(map[string]string{
		"requirements_toml_base64": "allow_managed_hooks_only = true",
	}))
	f.write(f.paths.Plists[1], codexPlist(map[string]string{
		"requirements_toml_base64": "[features]\nhooks = false",
	}))

	t.Setenv("LOGNAME", "different-session")
	oldUsername := deviceProbes.Username
	t.Cleanup(func() { deviceProbes.Username = oldUsername })
	deviceProbes.Username = func() (string, error) { return login, nil }
	deps.CodexLogin = codexCurrentLogin
	p := deps.inspectCodexPolicy(f.home)
	if p.Incomplete || !p.managedHooksOnly() || p.hooksOff() {
		t.Fatalf("current user policy: %+v", p)
	}

	homeInfo, err := os.Lstat(f.home)
	if err != nil {
		t.Fatal(err)
	}
	deps.CodexOwnerLogin = func(info os.FileInfo) string {
		if !os.SameFile(homeInfo, info) {
			t.Fatal("owner lookup must use the observed profile directory")
		}
		return login
	}
	profileDeps := inventoryProfileDependencies{
		Profiles: func() ([]inventoryProfile, bool, error) {
			return []inventoryProfile{{Home: f.home}}, false, nil
		},
		OpenRoot: os.OpenRoot,
	}
	deviceProbes.Username = func() (string, error) {
		t.Fatal("all-profile inventory must not reuse the reporter's login")
		return "", nil
	}
	scan := collectAllUsersInventory(deps, profileDeps, "fixture-salt", "fixture-device")
	if len(scan.Apps) != 1 || scan.Apps[0].CodexManagedPolicy == nil ||
		!scan.Apps[0].CodexManagedPolicy.managedHooksOnly() ||
		scan.Apps[0].CodexManagedPolicy.Incomplete {
		t.Fatal("profile policy should follow the directory owner's login")
	}

	deps.CodexLogin = nil
	if p := deps.inspectCodexPolicy(f.home); !p.Incomplete {
		t.Fatal("fallback path claimed full per-profile coverage with only the home basename")
	}
}
