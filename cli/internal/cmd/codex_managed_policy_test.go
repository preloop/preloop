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
	f.write(f.paths.Requirements, "[mcp_servers.docs.identity]\ncommand = \"docs-mcp\"\n")
	f.user(".codex/config.toml", "[mcp_servers.docs]\ncommand = \"docs-mcp\"\n[mcp_servers.scratch]\ncommand = \"scratch-mcp\"\n")
	p := f.policy("")
	states := codexLoadStates(f.scan(p), "mcp_server")
	if got, ok := states["docs"]; !ok || got != "" {
		t.Fatalf("listed server: %q present=%v", got, ok)
	}
	// The collector reports an unrecognized server name as a salted hash.
	delete(states, "docs")
	if len(states) != 1 {
		t.Fatalf("want exactly one other server, got %v", states)
	}
	for id, state := range states {
		if state != excludedByOrg {
			t.Fatalf("unlisted server %s load_state = %q", id, state)
		}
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
// no_claim=the entry shapes follow the issue text, not a live Codex run.
func TestCodexPolicyMCPIdentityForms(t *testing.T) {
	cases := []struct {
		name, entry string
		match, miss MCPDef
	}{
		{"string command", `identity = { command = "docs-mcp" }`, MCPDef{Command: "docs-mcp"}, MCPDef{Command: "other-mcp"}},
		{"structured exact", `identity = { command = { executable = "npx", args = [{ exact = "-y" }, { exact = "docs-mcp" }] } }`, MCPDef{Command: "npx", Args: []string{"-y", "docs-mcp"}}, MCPDef{Command: "npx", Args: []string{"docs-mcp", "-y"}}},
		{"structured prefix", `identity = { command = { executable = "npx", args = [{ prefix = "@example/" }] } }`, MCPDef{Command: "npx", Args: []string{"@example/docs"}}, MCPDef{Command: "npx", Args: []string{"@other/docs"}}},
		{"structured regex", `identity = { command = { executable = "npx", args = [{ regex = "docs-v[0-9]+" }] } }`, MCPDef{Command: "npx", Args: []string{"docs-v2"}}, MCPDef{Command: "npx", Args: []string{"docs-v2-evil"}}},
		{"url string", `identity = { url = "https://mcp.example.com/v1" }`, MCPDef{URL: "https://mcp.example.com/v1"}, MCPDef{URL: "https://mcp.example.com/v2"}},
		{"url prefix", `identity = { url = { prefix = "https://mcp.example.com/" } }`, MCPDef{URL: "https://mcp.example.com/v1"}, MCPDef{URL: "https://mcp.example.net/v1"}},
		{"url regex", `identity = { url = { regex = "https://[a-z]+\\.example\\.com/v1" } }`, MCPDef{URL: "https://mcp.example.com/v1"}, MCPDef{URL: "https://mcp.example.com.evil.test/v1"}},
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

// protects=managed-hooks-only marks a user hook and spares managed scope, and
// features.hooks=false marks every scope; fails_when=a user hook stays
// unmarked or a managed hook is marked under hooks-only; no_claim=the project
// and managed scopes are checked at the predicate, because the collector does
// not yet enumerate Codex project hooks or managed-layer hooks.
func TestCodexPolicyHookBlocks(t *testing.T) {
	f := newCodexFixture(t)
	f.user(".codex/hooks.json", `{"hooks":{"PreToolUse":[{"matcher":"*","hooks":[{"type":"command","command":"/usr/local/bin/audit-fixture"}]}]}}`)
	f.write(f.paths.Requirements, "allow_managed_hooks_only = true\n")
	p := f.policy("")
	if got := codexLoadStates(f.scan(p), "hook")["user:PreToolUse"]; got != excludedByOrg {
		t.Fatalf("user hook load_state = %q", got)
	}
	if !p.excludesHook("user") || !p.excludesHook("project") || p.excludesHook("managed") {
		t.Fatal("managed-hooks-only scope predicate is wrong")
	}
	if !slices.Contains(p.Blocks, codexBlockHooksOnly) || slices.Contains(p.Blocks, codexBlockHooksOff) {
		t.Fatalf("blocks = %v", p.Blocks)
	}
	f.write(f.paths.Requirements, "[features]\nhooks = false\n")
	p = f.policy("")
	if got := codexLoadStates(f.scan(p), "hook")["user:PreToolUse"]; got != excludedByOrg {
		t.Fatalf("user hook load_state with hooks off = %q", got)
	}
	if !p.excludesHook("user") || !p.excludesHook("project") || !p.excludesHook("managed") {
		t.Fatal("features.hooks=false must mark every scope")
	}
	if !slices.Equal(p.Blocks, []string{codexBlockHooksOff}) || !slices.Equal(p.Keys, []string{"features.hooks"}) {
		t.Fatalf("blocks=%v keys=%v", p.Blocks, p.Keys)
	}
	if got := codexLoadStates(f.scan(nil), "hook")["user:PreToolUse"]; got != "" {
		t.Fatalf("no policy must not mark hooks, got %q", got)
	}
}

// protects=features.plugins=false marks every plugin, and a marketplace
// restriction marks a source that is not listed while admitting a listed Git
// source; fails_when=a listed source is marked or an unlisted one is not;
// no_claim=the allowed_sources entry shape follows the issue text; an entry
// the collector cannot read marks the policy partial instead.
func TestCodexPolicyPluginBlocks(t *testing.T) {
	f := newCodexFixture(t)
	f.write(f.paths.Requirements, "[features]\nplugins = false\n")
	p := f.policy("")
	if !p.pluginsOff() || !slices.Contains(p.Blocks, codexBlockPlugins) {
		t.Fatalf("policy = %+v", p)
	}
	scan := newExtensionScan(f.home, "codex-cli", "salt", false)
	scan.codexPolicy = p
	scan.add(inventoryExtension{Kind: "plugin", ID: "fixture", SourceKind: "marketplace", Scope: "user", Enabled: "true"})
	if scan.extensions[0].LoadState != excludedByOrg {
		t.Fatalf("plugin load_state = %q", scan.extensions[0].LoadState)
	}

	f.write(f.paths.Requirements, "[marketplaces]\nrestrict_to_allowed_sources = true\nallowed_sources = [\"https://git.example.com/acme/plugins.git\"]\n")
	p = f.policy("")
	if !slices.Contains(p.Blocks, codexBlockMarkets) {
		t.Fatalf("blocks = %v", p.Blocks)
	}
	if p.excludesPlugin("https://git.example.com/acme/plugins") {
		t.Fatal("listed Git source was blocked")
	}
	if !p.excludesPlugin("https://git.example.com/other/plugins.git") {
		t.Fatal("unlisted source was admitted")
	}
	if p.Incomplete {
		t.Fatal("known sources must not mark the policy incomplete")
	}
	if p.excludesPlugin("") || !p.Incomplete {
		t.Fatal("an unknown plugin source must mark the policy partial, not blocked")
	}
}

// protects=the documented order system < legacy < MDM with scalar replace and
// table merge; fails_when=a lower layer wins, or a table from one layer
// replaces the other's keys; no_claim=the cloud layer, which sits between
// system and legacy, is not read; an XML plist stands in for the managed
// preferences file (binary plists are refused, see the next test).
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

// protects=the serialized policy and local block carry fixed vocabulary only;
// fails_when=a URL, header value, hook command, rule pattern, file path or a
// key outside the fixed list appears; no_claim=covers the policy record, not
// the extension list, whose redaction has its own tests.
func TestCodexPolicyReportCarriesNoValues(t *testing.T) {
	f := newCodexFixture(t)
	f.write(f.paths.Requirements, strings.Join([]string{
		"model_provider = \"gw\"", "secret_setting = \"hunter2-fixture\"",
		"[model_providers.gw]", "base_url = \"https://llm.example.net/v1\"",
		"[model_providers.gw.http_headers]", "X-Fixture-Token = \"header-value-fixture\"",
		"[mcp_servers.docs.identity]", "url = { regex = \"https://rule-pattern\\\\.example\\\\.com/.*\" }",
		"[rules]", "prefix_rules = [\"rm-rf-fixture\"]",
		"[hooks]", "PreToolUse = \"/opt/fixture/hook-command\"", "",
	}, "\n"))
	p := f.policy("")
	data, err := json.Marshal(p)
	if err != nil {
		t.Fatal(err)
	}
	var review bytes.Buffer
	writeCodexManagedPolicy(&review, p)
	for _, text := range []string{string(data), review.String()} {
		for _, leak := range []string{"example.net", "example.com", "hunter2", "header-value", "rule-pattern", "rm-rf", "hook-command", "secret_setting", "X-Fixture", f.root, "/etc/codex", "prefix_rules"} {
			if strings.Contains(text, leak) {
				t.Fatalf("%q leaked into %s", leak, text)
			}
		}
	}
	for _, key := range p.Keys {
		if !slices.Contains(codexPolicyKeys, key) {
			t.Fatalf("key %q is outside the fixed list", key)
		}
	}
	if !strings.Contains(string(data), `"cloud":"not_inspected"`) || !strings.Contains(review.String(), "Workspace (cloud) policy is not inspected on the device") {
		t.Fatalf("cloud limit missing: %s\n%s", data, review.String())
	}
}

// protects=the documented file locations per OS; fails_when=a path outside
// the allowlist is read or the per-user managed preferences path is dropped;
// no_claim=does not prove the vendor still reads these paths.
func TestCodexManagedPolicyPaths(t *testing.T) {
	darwin := codexManagedPolicyPaths("darwin", "/Users/jane", "jane")
	if darwin.Requirements != "/etc/codex/requirements.toml" || darwin.Legacy != "/etc/codex/managed_config.toml" || len(darwin.Plists) != 2 || darwin.Plists[1] != "/Library/Managed Preferences/jane/com.openai.codex.plist" {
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
