package cmd

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
)

const hermesSampleConfig = `# Sample Hermes Agent config
mcp_servers:
  github:
    command: "npx"
    args:
      - "-y"
      - "@modelcontextprotocol/server-github"
    env:
      GITHUB_PERSONAL_ACCESS_TOKEN: "ghp_existing"
  remote_api:
    url: "https://mcp.example.com/mcp"
    headers:
      Authorization: "Bearer existing-token"
`

func TestParseHermesConfig_StdioAndHTTPServers(t *testing.T) {
	dir := t.TempDir()
	configPath := filepath.Join(dir, "config.yaml")
	if err := os.WriteFile(configPath, []byte(hermesSampleConfig), 0644); err != nil {
		t.Fatalf("failed to write Hermes config: %v", err)
	}

	servers, err := parseHermesConfig(configPath)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}

	github, ok := servers["github"]
	if !ok {
		t.Fatalf("expected github stdio server, got %+v", servers)
	}
	if github.Command != "npx" {
		t.Fatalf("unexpected github command: %q", github.Command)
	}
	if len(github.Args) != 2 || github.Args[0] != "-y" {
		t.Fatalf("unexpected github args: %+v", github.Args)
	}
	if github.Env["GITHUB_PERSONAL_ACCESS_TOKEN"] != "ghp_existing" {
		t.Fatalf("unexpected github env: %+v", github.Env)
	}

	remote, ok := servers["remote_api"]
	if !ok {
		t.Fatalf("expected remote_api HTTP server, got %+v", servers)
	}
	if remote.URL != "https://mcp.example.com/mcp" {
		t.Fatalf("unexpected remote_api URL: %q", remote.URL)
	}
	if remote.Headers["Authorization"] != "Bearer existing-token" {
		t.Fatalf("unexpected remote_api headers: %+v", remote.Headers)
	}
}

func TestParseHermesConfig_EmptyOrMissingDocument(t *testing.T) {
	dir := t.TempDir()

	emptyPath := filepath.Join(dir, "empty.yaml")
	if err := os.WriteFile(emptyPath, []byte(""), 0644); err != nil {
		t.Fatalf("failed to write empty Hermes config: %v", err)
	}
	servers, err := parseHermesConfig(emptyPath)
	if err != nil {
		t.Fatalf("unexpected error parsing empty config: %v", err)
	}
	if len(servers) != 0 {
		t.Fatalf("expected no servers from empty config, got %+v", servers)
	}

	commentsOnly := filepath.Join(dir, "comments.yaml")
	if err := os.WriteFile(commentsOnly, []byte("# only comments\n"), 0644); err != nil {
		t.Fatalf("failed to write commented Hermes config: %v", err)
	}
	servers, err = parseHermesConfig(commentsOnly)
	if err != nil {
		t.Fatalf("unexpected error parsing comments-only config: %v", err)
	}
	if len(servers) != 0 {
		t.Fatalf("expected no servers from comments-only config, got %+v", servers)
	}
}

func TestRuntimeSessionSourceTypeForHermesAgent(t *testing.T) {
	if got := runtimeSessionSourceTypeForAgent("Hermes"); got != hermesSourceType {
		t.Fatalf("expected source type %q, got %q", hermesSourceType, got)
	}
	if got := runtimeSessionSourceTypeForAgent("hermes"); got != hermesSourceType {
		t.Fatalf("expected source type %q, got %q", hermesSourceType, got)
	}
}

func TestDiscoverAgentsFindsHermesYAMLConfig(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)

	configPath := filepath.Join(home, ".hermes", "config.yaml")
	if err := os.MkdirAll(filepath.Dir(configPath), 0755); err != nil {
		t.Fatalf("failed to create hermes dir: %v", err)
	}
	if err := os.WriteFile(configPath, []byte(hermesSampleConfig), 0644); err != nil {
		t.Fatalf("failed to write hermes config: %v", err)
	}

	discovered, err := discoverAgents(io.Discard, false)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}

	for _, agent := range discovered {
		if agent.Name != hermesAgentName {
			continue
		}
		if agent.ConfigPath != configPath {
			t.Fatalf("expected hermes config path %q, got %q", configPath, agent.ConfigPath)
		}
		if _, ok := agent.MCPServers["github"]; !ok {
			t.Fatalf("expected discovered hermes mcp servers to include github, got %+v", agent.MCPServers)
		}
		return
	}
	t.Fatalf("expected Hermes to be discovered, got %#v", discovered)
}

func TestDiscoverAgentsFindsInstalledHermesWithoutConfig(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)

	if err := os.MkdirAll(filepath.Join(home, ".hermes", "sessions"), 0755); err != nil {
		t.Fatalf("failed to create hermes install marker: %v", err)
	}

	discovered, err := discoverAgents(io.Discard, false)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	for _, agent := range discovered {
		if agent.Name != hermesAgentName {
			continue
		}
		wantPath := filepath.Join(home, hermesBootstrapConfigPath)
		if agent.ConfigPath != wantPath {
			t.Fatalf("expected synthesized Hermes config path %q, got %q", wantPath, agent.ConfigPath)
		}
		if len(agent.MCPServers) != 0 {
			t.Fatalf("expected empty MCP server set for unconfigured Hermes, got %+v", agent.MCPServers)
		}
		return
	}
	t.Fatalf("expected Hermes to be discovered from install markers, got %#v", discovered)
}

func TestBuildManagedMCPEnrollmentPlan_HermesAddsPreloopServer(t *testing.T) {
	dir := t.TempDir()
	configPath := filepath.Join(dir, "config.yaml")
	if err := os.WriteFile(configPath, []byte(hermesSampleConfig), 0644); err != nil {
		t.Fatalf("failed to write hermes config: %v", err)
	}

	plan, err := buildManagedMCPEnrollmentPlan(AgentConfig{
		Name:       hermesAgentName,
		ConfigPath: configPath,
	}, "https://preloop.example", "hermes-durable-token")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}

	servers, ok := plan.ManagedDocument["mcp_servers"].(map[string]interface{})
	if !ok {
		t.Fatalf("expected mcp_servers map in managed Hermes config, got %#v", plan.ManagedDocument)
	}
	if _, ok := servers["github"]; !ok {
		t.Fatalf("expected existing github server to be preserved, got %#v", servers)
	}
	preloop, ok := servers["preloop"].(map[string]interface{})
	if !ok {
		t.Fatalf("expected preloop server entry, got %#v", servers)
	}
	if preloop["url"] != "https://preloop.example/mcp/v1" {
		t.Fatalf("unexpected Preloop URL: %#v", preloop)
	}
	headers, ok := preloop["headers"].(map[string]interface{})
	if !ok {
		t.Fatalf("expected headers in preloop server, got %#v", preloop)
	}
	if headers["Authorization"] != "Bearer hermes-durable-token" {
		t.Fatalf("unexpected Authorization header: %+v", headers)
	}
	if enabled, _ := preloop["enabled"].(bool); !enabled {
		t.Fatalf("expected preloop server to be enabled, got %#v", preloop)
	}
	preloopConfig, ok := plan.ManagedDocument["preloop"].(map[string]interface{})
	if !ok {
		t.Fatalf("expected preloop config block, got %#v", plan.ManagedDocument)
	}
	control, ok := preloopConfig["control"].(map[string]interface{})
	if !ok {
		t.Fatalf("expected control config block, got %#v", preloopConfig)
	}
	if control["control_ws_url"] != "wss://preloop.example/api/v1/agents/control/ws" {
		t.Fatalf("unexpected Hermes control WebSocket URL: %#v", control)
	}
	if control["bearer_token"] != "hermes-durable-token" {
		t.Fatalf("unexpected Hermes control bearer token: %#v", control)
	}
	if control["adapter_package"] != "preloop-hermes-plugin" ||
		control["runtime"] != hermesSourceType {
		t.Fatalf("unexpected Hermes control adapter metadata: %#v", control)
	}

	sanitizedServers, ok := plan.SanitizedManaged["mcp_servers"].(map[string]interface{})
	if !ok {
		t.Fatalf("expected sanitized mcp_servers map, got %#v", plan.SanitizedManaged)
	}
	sanitizedPreloop := sanitizedServers["preloop"].(map[string]interface{})
	sanitizedHeaders := sanitizedPreloop["headers"].(map[string]interface{})
	if sanitizedHeaders["Authorization"] != "<redacted>" {
		t.Fatalf("expected sanitized auth header, got %+v", sanitizedHeaders)
	}

	sanitizedExisting := sanitizedServers["remote_api"].(map[string]interface{})
	existingHeaders := sanitizedExisting["headers"].(map[string]interface{})
	if existingHeaders["Authorization"] != "<redacted>" {
		t.Fatalf("expected upstream Authorization header to be redacted, got %+v", existingHeaders)
	}
	sanitizedPreloopConfig := plan.SanitizedManaged["preloop"].(map[string]interface{})
	sanitizedControl := sanitizedPreloopConfig["control"].(map[string]interface{})
	if sanitizedControl["bearer_token"] != "<redacted>" {
		t.Fatalf("expected sanitized control bearer token, got %+v", sanitizedControl)
	}
}

func TestBuildManagedMCPEnrollmentPlan_HermesAllowsMissingConfig(t *testing.T) {
	dir := t.TempDir()
	configPath := filepath.Join(dir, ".hermes", "config.yaml")

	plan, err := buildManagedMCPEnrollmentPlan(AgentConfig{
		Name:       hermesAgentName,
		ConfigPath: configPath,
	}, "https://preloop.example", "hermes-durable-token")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	servers := plan.ManagedDocument["mcp_servers"].(map[string]interface{})
	preloop := servers["preloop"].(map[string]interface{})
	if preloop["url"] != "https://preloop.example/mcp/v1" {
		t.Fatalf("unexpected Preloop URL: %#v", preloop)
	}
	headers := preloop["headers"].(map[string]interface{})
	if headers["Authorization"] != "Bearer hermes-durable-token" {
		t.Fatalf("unexpected Authorization header: %+v", headers)
	}
}

func TestWriteHermesAgentConfigDocument_RoundTripsThroughYAML(t *testing.T) {
	dir := t.TempDir()
	configPath := filepath.Join(dir, "nested", "config.yaml")

	doc := map[string]interface{}{
		"mcp_servers": map[string]interface{}{
			"preloop": map[string]interface{}{
				"url": "https://preloop.example/mcp/v1",
				"headers": map[string]interface{}{
					"Authorization": "Bearer round-trip-token",
				},
			},
		},
	}

	if err := writeHermesAgentConfigDocument(configPath, doc); err != nil {
		t.Fatalf("failed to write hermes config: %v", err)
	}

	written, err := os.ReadFile(configPath)
	if err != nil {
		t.Fatalf("failed to read back hermes config: %v", err)
	}
	if !strings.Contains(string(written), "mcp_servers:") {
		t.Fatalf("expected mcp_servers key in written YAML, got %q", string(written))
	}

	reloaded, err := loadHermesAgentConfigDocument(configPath)
	if err != nil {
		t.Fatalf("failed to reload hermes config: %v", err)
	}
	servers, ok := reloaded["mcp_servers"].(map[string]interface{})
	if !ok {
		t.Fatalf("expected mcp_servers to round-trip, got %#v", reloaded)
	}
	preloop, ok := servers["preloop"].(map[string]interface{})
	if !ok {
		t.Fatalf("expected preloop server to round-trip, got %#v", servers)
	}
	if preloop["url"] != "https://preloop.example/mcp/v1" {
		t.Fatalf("unexpected reloaded URL: %#v", preloop)
	}
}

func TestHermesAdapterValidateManagedConfig_Passes(t *testing.T) {
	adapter := managedMCPAdapterForAgent(AgentConfig{Name: hermesAgentName})
	doc := map[string]interface{}{
		"mcp_servers": map[string]interface{}{
			"preloop": adapter.BuildManagedServer("https://preloop.example", "hermes-token"),
		},
	}
	result := adapter.ValidateManagedConfig(doc, "https://preloop.example")
	if passed, _ := result["validation_passed"].(bool); !passed {
		t.Fatalf("expected hermes adapter validation to pass, got %#v", result)
	}
	if result["adapter_key"] != hermesSourceType {
		t.Fatalf("expected adapter key %q, got %q", hermesSourceType, result["adapter_key"])
	}
	if result["control_channel_configured"] != false {
		t.Fatalf("expected missing control config to be reported separately, got %#v", result)
	}
	if result["control_config_written"] != false {
		t.Fatalf("expected missing control config to remain explicit, got %#v", result)
	}
}

func TestHermesAdapterValidateManagedConfig_PassesWithControlChannel(t *testing.T) {
	// This is the missing-plugin case, independent of installed host runtimes.
	testenv.SetTempHome(t)
	t.Setenv("HERMES_HOME", "")
	t.Setenv("PATH", t.TempDir())
	stubRuntimeProbes(t, nil)
	agent := AgentConfig{
		Name:       hermesAgentName,
		ConfigPath: "/tmp/hermes/config.yaml",
	}
	adapter := managedMCPAdapterForAgent(agent)
	doc := map[string]interface{}{
		"mcp_servers": map[string]interface{}{
			"preloop": adapter.BuildManagedServer("https://preloop.example", "hermes-token"),
		},
	}
	applyAgentControlConfigToDocument(
		agent,
		doc,
		buildManagedAgentControlConfig(agent, "https://preloop.example", "hermes-token", nil, nil, nil),
	)

	result := adapter.ValidateManagedConfig(doc, "https://preloop.example")
	if passed, _ := result["validation_passed"].(bool); !passed {
		t.Fatalf("expected hermes adapter validation to pass, got %#v", result)
	}
	if result["control_config_written"] != true ||
		result["control_ws_url_ok"] != true ||
		result["control_bearer_token_ok"] != true ||
		result["control_adapter_package_ok"] != true {
		t.Fatalf("expected Hermes control config validation to pass, got %#v", result)
	}
	if result["control_plugin_installed"] != false ||
		result["control_plugin_verified"] != false ||
		result["control_channel_configured"] != false {
		t.Fatalf("expected Hermes runtime plugin to remain unverified, got %#v", result)
	}
}

func TestInstallAgentControlRuntimePluginInstallsAndVerifiesHermes(t *testing.T) {
	skipNoShebangOnWindows(t, "Hermes runtime-plugin install+verify flow")
	dir := t.TempDir()
	pluginsRoot := filepath.Join(dir, "runtime-plugins")
	sourcePath := filepath.Join(pluginsRoot, "hermes-preloop")
	if err := os.MkdirAll(sourcePath, 0755); err != nil {
		t.Fatalf("failed to create Hermes plugin source dir: %v", err)
	}
	t.Setenv("PRELOOP_RUNTIME_PLUGINS_DIR", pluginsRoot)

	binDir := filepath.Join(dir, "bin")
	if err := os.MkdirAll(binDir, 0755); err != nil {
		t.Fatalf("failed to create bin dir: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(binDir, "hermes"),
		[]byte("#!/bin/sh\n[ \"$1\" = plugins ] && [ \"$2\" = install ] && [ -d \"$3\" ]\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake Hermes installer: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(binDir, "preloop-hermes-plugin"),
		[]byte("#!/bin/sh\n[ \"$1\" = verify ] && [ \"$2\" = --config ]\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake Hermes verifier: %v", err)
	}
	t.Setenv("PATH", binDir+string(os.PathListSeparator)+os.Getenv("PATH"))

	result := installAgentControlRuntimePlugin(
		AgentConfig{Name: hermesAgentName, ConfigPath: filepath.Join(dir, "config.yaml")},
		io.Discard,
	)
	if result["control_plugin_install_status"] != "installed_and_verified" ||
		result["control_plugin_installed"] != true ||
		result["control_plugin_verified"] != true {
		t.Fatalf("expected Hermes install and verify success, got %#v", result)
	}
}

func TestInstallAgentControlRuntimePluginFindsHermesInUserLocalBin(t *testing.T) {
	skipNoShebangOnWindows(t, "Hermes discovery in ~/.local/bin")
	dir := t.TempDir()
	home := filepath.Join(dir, "home")
	localBin := filepath.Join(home, ".local", "bin")
	pluginsRoot := filepath.Join(dir, "runtime-plugins")
	sourcePath := filepath.Join(pluginsRoot, "hermes-preloop")
	if err := os.MkdirAll(sourcePath, 0755); err != nil {
		t.Fatalf("failed to create Hermes plugin source dir: %v", err)
	}
	if err := os.MkdirAll(localBin, 0755); err != nil {
		t.Fatalf("failed to create local bin dir: %v", err)
	}
	testenv.SetHome(t, home)
	t.Setenv("PRELOOP_RUNTIME_PLUGINS_DIR", pluginsRoot)
	t.Setenv("PATH", filepath.Join(dir, "empty-path"))

	if err := os.WriteFile(
		filepath.Join(localBin, "hermes"),
		[]byte("#!/bin/sh\n[ \"$1\" = plugins ] && [ \"$2\" = install ] && [ -d \"$3\" ]\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake Hermes installer: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(localBin, "preloop-hermes-plugin"),
		[]byte("#!/bin/sh\n[ \"$1\" = verify ] && [ \"$2\" = --config ]\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake Hermes verifier: %v", err)
	}

	result := installAgentControlRuntimePlugin(
		AgentConfig{Name: hermesAgentName, ConfigPath: filepath.Join(home, ".hermes", "config.yaml")},
		io.Discard,
	)
	if result["control_plugin_install_status"] != "installed_and_verified" ||
		result["control_plugin_installer"] != "hermes" ||
		result["control_plugin_installed"] != true ||
		result["control_plugin_verified"] != true {
		t.Fatalf("expected Hermes install from ~/.local/bin to verify, got %#v", result)
	}
}

func TestInstallAgentControlRuntimePluginFallsBackToPipWhenHermesRejectsIdentifier(t *testing.T) {
	skipNoShebangOnWindows(t, "Hermes pip fallback path")
	dir := t.TempDir()
	// Point the plugin source root at an empty directory so the install target
	// falls back to the PyPI package name, matching an end-user install.
	t.Setenv("PRELOOP_RUNTIME_PLUGINS_DIR", filepath.Join(dir, "runtime-plugins"))
	testenv.SetHome(t, filepath.Join(dir, "home"))

	binDir := filepath.Join(dir, "bin")
	if err := os.MkdirAll(binDir, 0755); err != nil {
		t.Fatalf("failed to create bin dir: %v", err)
	}
	// Real Hermes rejects PyPI package names: reproduce its marketplace error.
	if err := os.WriteFile(
		filepath.Join(binDir, "hermes"),
		[]byte("#!/bin/sh\necho \"Error: Invalid plugin identifier: '$3'. Use a Git URL or owner/repo shorthand\" >&2\nexit 1\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake Hermes installer: %v", err)
	}
	// Fake python3 next to the hermes executable records the pip invocation.
	// The interpreter next to hermes only counts as Hermes' environment when
	// the parent directory is a real virtualenv, so mark it with pyvenv.cfg.
	if err := os.WriteFile(filepath.Join(dir, "pyvenv.cfg"), []byte("home = /usr\n"), 0644); err != nil {
		t.Fatalf("failed to write pyvenv.cfg: %v", err)
	}
	pipArgsFile := filepath.Join(dir, "pip-args.txt")
	if err := os.WriteFile(
		filepath.Join(binDir, "python3"),
		[]byte("#!/bin/sh\nprintf '%s' \"$*\" > "+pipArgsFile+"\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake python3: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(binDir, "preloop-hermes-plugin"),
		[]byte("#!/bin/sh\n[ \"$1\" = verify ] && [ \"$2\" = --config ]\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake Hermes verifier: %v", err)
	}
	t.Setenv("PATH", binDir)

	result := installAgentControlRuntimePlugin(
		AgentConfig{Name: hermesAgentName, ConfigPath: filepath.Join(dir, "config.yaml")},
		io.Discard,
	)
	if result["control_plugin_install_status"] != "installed_and_verified" ||
		result["control_plugin_installed"] != true ||
		result["control_plugin_verified"] != true {
		t.Fatalf("expected pip fallback install and verify success, got %#v", result)
	}
	if result["control_plugin_installer"] != "pip" {
		t.Fatalf("expected installer to be recorded as pip, got %#v", result)
	}
	marketplaceError, _ := result["control_plugin_marketplace_install_error"].(string)
	if !strings.Contains(marketplaceError, "Invalid plugin identifier") {
		t.Fatalf("expected marketplace error to be preserved, got %#v", result)
	}
	pipArgs, err := os.ReadFile(pipArgsFile)
	if err != nil {
		t.Fatalf("expected pip fallback to invoke python3: %v", err)
	}
	if string(pipArgs) != "-m pip install --upgrade preloop-hermes-plugin" {
		t.Fatalf("unexpected pip invocation: %q", string(pipArgs))
	}
}

func TestClassifyRuntimePluginInstallFailureHermesInvalidIdentifier(t *testing.T) {
	dir := t.TempDir()
	home := filepath.Join(dir, "home")
	testenv.SetHome(t, home)
	t.Setenv("PATH", filepath.Join(dir, "empty-path"))

	status, remediation := classifyRuntimePluginInstallFailure(
		"hermes",
		"Agent Control plugin install failed: Error: Invalid plugin identifier: 'preloop-hermes-plugin'. Use a Git URL or owner/repo shorthand",
	)
	if status != "runtime_marketplace_rejected_identifier" {
		t.Fatalf("unexpected status: %q", status)
	}
	// The remediation must be copy-pasteable with the full venv pip path —
	// never a bare `pip install`, which hits the system interpreter and fails
	// PEP 668 on stock Debian.
	expectedPip := filepath.Join(home, ".hermes", "hermes-agent", "venv", "bin", "pip")
	if !strings.Contains(remediation, expectedPip+" install --upgrade preloop-hermes-plugin") {
		t.Fatalf("expected venv pip remediation with full path %q, got %q", expectedPip, remediation)
	}
	if !strings.Contains(remediation, "hermes plugins enable preloop --allow-tool-override") {
		t.Fatalf("expected plugin enable step in remediation, got %q", remediation)
	}
}

func TestHermesInstallDirFromVersionOutput(t *testing.T) {
	output := "Hermes Agent 1.2.3\n  Install directory: /usr/local/lib/hermes-agent\nPython 3.11.2\n"
	if got := hermesInstallDirFromVersionOutput(output); got != "/usr/local/lib/hermes-agent" {
		t.Fatalf("expected install dir from version banner, got %q", got)
	}
	if got := hermesInstallDirFromVersionOutput("Hermes Agent 1.2.3\n"); got != "" {
		t.Fatalf("expected empty install dir when banner lacks the line, got %q", got)
	}
	if got := hermesInstallDirFromVersionOutput(""); got != "" {
		t.Fatalf("expected empty install dir for empty output, got %q", got)
	}
}

func TestResolveHermesPipPythonDiscoversVenvFromVersionOutput(t *testing.T) {
	skipNoShebangOnWindows(t, "Hermes venv discovery from `hermes --version` output")
	dir := t.TempDir()
	home := filepath.Join(dir, "home")
	testenv.SetHome(t, home)

	// Simulate a stock Debian layout: hermes on PATH reports its install
	// directory, and the venv python lives under <install-dir>/venv/bin.
	installDir := filepath.Join(dir, "usr", "local", "lib", "hermes-agent")
	venvBin := filepath.Join(installDir, "venv", "bin")
	if err := os.MkdirAll(venvBin, 0755); err != nil {
		t.Fatalf("failed to create venv bin dir: %v", err)
	}
	venvPython := filepath.Join(venvBin, "python3")
	if err := os.WriteFile(venvPython, []byte("#!/bin/sh\n"), 0755); err != nil {
		t.Fatalf("failed to write fake venv python: %v", err)
	}

	binDir := filepath.Join(dir, "bin")
	if err := os.MkdirAll(binDir, 0755); err != nil {
		t.Fatalf("failed to create bin dir: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(binDir, "hermes"),
		[]byte("#!/bin/sh\necho \"Hermes Agent 1.2.3\"\necho \"Install directory: "+installDir+"\"\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake hermes: %v", err)
	}
	t.Setenv("PATH", binDir)

	resolved, err := resolveHermesPipPython()
	if err != nil {
		t.Fatalf("unexpected python resolution error: %v", err)
	}
	if resolved != venvPython {
		t.Fatalf("expected venv python %q from version banner, got %q", venvPython, resolved)
	}
}

func TestResolveHermesPipPythonNeverFallsBackToSystemPython(t *testing.T) {
	skipNoShebangOnWindows(t, "Hermes pip interpreter refusing system python")
	dir := t.TempDir()
	home := filepath.Join(dir, "home")
	testenv.SetHome(t, home)

	// A system python3 is on PATH, but no Hermes venv exists anywhere. The
	// resolver must fail with a copy-pasteable venv pip hint instead of
	// returning the system interpreter (PEP 668 would reject the install).
	binDir := filepath.Join(dir, "bin")
	if err := os.MkdirAll(binDir, 0755); err != nil {
		t.Fatalf("failed to create bin dir: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(binDir, "python3"), []byte("#!/bin/sh\n"), 0755,
	); err != nil {
		t.Fatalf("failed to write fake system python: %v", err)
	}
	installDir := filepath.Join(dir, "usr", "local", "lib", "hermes-agent")
	if err := os.WriteFile(
		filepath.Join(binDir, "hermes"),
		[]byte("#!/bin/sh\necho \"Install directory: "+installDir+"\"\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake hermes: %v", err)
	}
	t.Setenv("PATH", binDir)

	_, err := resolveHermesPipPython()
	if err == nil {
		t.Fatalf("expected resolution to fail rather than use the system python")
	}
	expectedPip := filepath.Join(installDir, "venv", "bin", "pip")
	if !strings.Contains(err.Error(), expectedPip+" install --upgrade preloop-hermes-plugin") {
		t.Fatalf("expected error to carry full venv pip path %q, got %q", expectedPip, err.Error())
	}
}

func TestRunAgentsInstallPluginHermesDryRunPrintsVenvPipCommand(t *testing.T) {
	skipManagedLauncherOnWindows(t, "Hermes install-plugin dry-run venv pip command")
	dir := t.TempDir()
	home := filepath.Join(dir, "home")
	testenv.SetHome(t, home)
	t.Setenv("PATH", filepath.Join(dir, "empty-path"))
	t.Setenv("PRELOOP_RUNTIME_PLUGINS_DIR", filepath.Join(dir, "runtime-plugins"))

	cmd := agentsInstallPluginCmd
	if err := cmd.Flags().Set("dry-run", "true"); err != nil {
		t.Fatalf("failed to set dry-run flag: %v", err)
	}
	t.Cleanup(func() {
		_ = cmd.Flags().Set("dry-run", "false")
		cmd.SetOut(nil)
	})
	buf := &bytes.Buffer{}
	cmd.SetOut(buf)

	if err := runAgentsInstallPlugin(cmd, []string{"hermes"}); err != nil {
		t.Fatalf("dry run failed: %v", err)
	}
	printed := strings.TrimSpace(buf.String())
	// The dry-run must print the actual working command: Hermes'
	// `plugins install` rejects PyPI names, so the command is a venv pip
	// install plus the plugin enable.
	expectedPip := filepath.Join(home, ".hermes", "hermes-agent", "venv", "bin", "pip")
	expected := expectedPip + " install --upgrade preloop-hermes-plugin && hermes plugins enable preloop --allow-tool-override"
	if printed != expected {
		t.Fatalf("unexpected dry-run command:\n  got:  %q\n  want: %q", printed, expected)
	}
	if strings.Contains(printed, "hermes plugins install") {
		t.Fatalf("dry-run must not print the broken marketplace command, got %q", printed)
	}
}

func TestVerifyAgentControlRuntimePluginDetectsHermesEntryPointInstall(t *testing.T) {
	skipNoShebangOnWindows(t, "Hermes entry-point plugin detection via `hermes plugins list`")
	dir := t.TempDir()
	home := filepath.Join(dir, "home")
	testenv.SetHome(t, home)

	// No `preloop-hermes-plugin` console script anywhere: the plugin was
	// installed via `venv/bin/pip install preloop-hermes-plugin` and is only
	// visible through Hermes' own plugin registry.
	binDir := filepath.Join(dir, "bin")
	if err := os.MkdirAll(binDir, 0755); err != nil {
		t.Fatalf("failed to create bin dir: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(binDir, "hermes"),
		[]byte("#!/bin/sh\nif [ \"$1\" = plugins ] && [ \"$2\" = list ]; then\n"+
			"  echo \"preloop    enabled    Preloop Agent Control\"\n  exit 0\nfi\n"+
			"echo \"Hermes Agent 1.2.3\"\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake hermes: %v", err)
	}
	t.Setenv("PATH", binDir)

	result := verifyAgentControlRuntimePlugin(AgentConfig{
		Name:       hermesAgentName,
		ConfigPath: filepath.Join(home, ".hermes", "config.yaml"),
	})
	if result["control_plugin_installed"] != true {
		t.Fatalf("expected entry-point plugin to be detected as installed, got %#v", result)
	}
	if result["control_plugin_verified"] != true {
		t.Fatalf("expected enabled entry-point plugin to verify, got %#v", result)
	}
	if result["control_plugin_verification"] != "hermes_entry_point_plugin_enabled" {
		t.Fatalf("unexpected verification detail: %#v", result)
	}
}

func TestVerifyAgentControlRuntimePluginReportsDisabledHermesEntryPointInstall(t *testing.T) {
	skipNoShebangOnWindows(t, "Hermes disabled entry-point plugin detection")
	dir := t.TempDir()
	home := filepath.Join(dir, "home")
	testenv.SetHome(t, home)

	binDir := filepath.Join(dir, "bin")
	if err := os.MkdirAll(binDir, 0755); err != nil {
		t.Fatalf("failed to create bin dir: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(binDir, "hermes"),
		[]byte("#!/bin/sh\nif [ \"$1\" = plugins ] && [ \"$2\" = list ]; then\n"+
			"  echo \"preloop    disabled    Preloop Agent Control\"\n  exit 0\nfi\n"+
			"echo \"Hermes Agent 1.2.3\"\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake hermes: %v", err)
	}
	t.Setenv("PATH", binDir)

	result := verifyAgentControlRuntimePlugin(AgentConfig{
		Name:       hermesAgentName,
		ConfigPath: filepath.Join(home, ".hermes", "config.yaml"),
	})
	if result["control_plugin_installed"] != true {
		t.Fatalf("expected disabled entry-point plugin to still count as installed, got %#v", result)
	}
	if result["control_plugin_verified"] != false {
		t.Fatalf("expected disabled plugin to fail verification, got %#v", result)
	}
	remediation, _ := result["control_plugin_install_remediation"].(string)
	if !strings.Contains(remediation, "hermes plugins enable preloop --allow-tool-override") {
		t.Fatalf("expected enable remediation for disabled plugin, got %#v", result)
	}
}

func TestVerifyAgentControlRuntimePluginFindsHermesVenvConsoleScript(t *testing.T) {
	skipNoShebangOnWindows(t, "Hermes venv console-script verification")
	dir := t.TempDir()
	home := filepath.Join(dir, "home")
	testenv.SetHome(t, home)

	// The plugin's console script lives only inside Hermes' venv bin
	// (reported via `hermes --version`), not on PATH.
	installDir := filepath.Join(dir, "opt", "hermes-agent")
	venvBin := filepath.Join(installDir, "venv", "bin")
	if err := os.MkdirAll(venvBin, 0755); err != nil {
		t.Fatalf("failed to create venv bin dir: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(venvBin, "preloop-hermes-plugin"),
		[]byte("#!/bin/sh\n[ \"$1\" = verify ] && [ \"$2\" = --config ]\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake venv verifier: %v", err)
	}
	binDir := filepath.Join(dir, "bin")
	if err := os.MkdirAll(binDir, 0755); err != nil {
		t.Fatalf("failed to create bin dir: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(binDir, "hermes"),
		[]byte("#!/bin/sh\necho \"Install directory: "+installDir+"\"\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake hermes: %v", err)
	}
	t.Setenv("PATH", binDir)

	result := verifyAgentControlRuntimePlugin(AgentConfig{
		Name:       hermesAgentName,
		ConfigPath: filepath.Join(home, ".hermes", "config.yaml"),
	})
	if result["control_plugin_installed"] != true ||
		result["control_plugin_verified"] != true ||
		result["control_plugin_verification"] != "verified" {
		t.Fatalf("expected venv console script to verify, got %#v", result)
	}
}

func TestResolveHermesPipPythonPrefersHermesEnvironment(t *testing.T) {
	skipManagedLauncherOnWindows(t, "preferring the Hermes-bundled Python interpreter")
	dir := t.TempDir()
	home := filepath.Join(dir, "home")
	venvBin := filepath.Join(home, ".hermes", "hermes-agent", "venv", "bin")
	if err := os.MkdirAll(venvBin, 0755); err != nil {
		t.Fatalf("failed to create Hermes venv bin dir: %v", err)
	}
	venvPython := filepath.Join(venvBin, "python3")
	if err := os.WriteFile(venvPython, []byte("#!/bin/sh\n"), 0755); err != nil {
		t.Fatalf("failed to write fake venv python: %v", err)
	}
	testenv.SetHome(t, home)
	t.Setenv("PATH", filepath.Join(dir, "empty-path"))

	resolved, err := resolveHermesPipPython()
	if err != nil {
		t.Fatalf("unexpected python resolution error: %v", err)
	}
	if resolved != venvPython {
		t.Fatalf("expected Hermes venv python %q, got %q", venvPython, resolved)
	}
}

func TestRuntimeExecutableSearchDescriptionIncludesHermesUserLocalBin(t *testing.T) {
	home := filepath.Join(t.TempDir(), "home")
	testenv.SetHome(t, home)

	description := runtimeExecutableSearchDescription("hermes")
	if !strings.Contains(description, "PATH") {
		t.Fatalf("expected PATH in search description, got %q", description)
	}
	if !strings.Contains(description, filepath.Join(home, ".local", "bin", "hermes")) {
		t.Fatalf("expected ~/.local/bin/hermes in search description, got %q", description)
	}
}

func TestAgentControlPluginInstallCommandFallsBackToHermesPackage(t *testing.T) {
	pluginsRoot := t.TempDir()
	t.Setenv("PRELOOP_RUNTIME_PLUGINS_DIR", pluginsRoot)

	command, args, err := agentControlPluginInstallCommand(hermesAgentName)
	if err != nil {
		t.Fatalf("unexpected install command error: %v", err)
	}
	if command != "hermes" {
		t.Fatalf("expected hermes installer, got %q", command)
	}
	if len(args) != 3 ||
		args[0] != "plugins" ||
		args[1] != "install" ||
		args[2] != "preloop-hermes-plugin" {
		t.Fatalf("unexpected marketplace install args: %#v", args)
	}
}

func TestHermesAdapterValidateManagedConfig_FailsWithoutPreloopEntry(t *testing.T) {
	adapter := managedMCPAdapterForAgent(AgentConfig{Name: hermesAgentName})
	doc := map[string]interface{}{
		"mcp_servers": map[string]interface{}{
			"github": map[string]interface{}{
				"url": "https://example.com/mcp",
			},
		},
	}
	result := adapter.ValidateManagedConfig(doc, "https://preloop.example")
	if passed, _ := result["validation_passed"].(bool); passed {
		t.Fatalf("expected validation to fail without Preloop entry, got %#v", result)
	}
}

func TestSupportsManagedGateway_IncludesHermes(t *testing.T) {
	if !supportsManagedGateway(AgentConfig{Name: hermesAgentName}) {
		t.Fatalf("expected Hermes to support the managed gateway")
	}
	if !supportsManagedGateway(AgentConfig{Name: "hermes"}) {
		t.Fatalf("expected lowercase hermes to support the managed gateway")
	}
}

func TestApplyHermesManagedGateway_RewritesModelBlock(t *testing.T) {
	plan := managedMCPEnrollmentPlan{
		ManagedDocument: map[string]interface{}{
			"model": map[string]interface{}{
				"default":  "gpt-5.4",
				"provider": "openai-codex",
				"base_url": "https://chatgpt.com/backend-api/codex",
			},
			"mcp_servers": map[string]interface{}{
				"preloop": map[string]interface{}{
					"url": "https://preloop.example/mcp/v1",
					"headers": map[string]interface{}{
						"Authorization": "Bearer hermes-durable-token",
					},
				},
			},
		},
	}

	plan, err := applyHermesManagedGateway(
		plan,
		"https://preloop.example",
		"hermes-durable-token",
		"openai/gpt-5.4",
	)
	if err != nil {
		t.Fatalf("unexpected gateway apply error: %v", err)
	}

	model, ok := plan.ManagedDocument["model"].(map[string]interface{})
	if !ok {
		t.Fatalf("expected model mapping in managed doc, got %#v", plan.ManagedDocument["model"])
	}
	if model["provider"] != hermesGatewayProviderName {
		t.Fatalf("expected provider %q, got %#v", hermesGatewayProviderName, model["provider"])
	}
	if model["base_url"] != "https://preloop.example/openai/v1" {
		t.Fatalf("unexpected hermes gateway base_url: %#v", model["base_url"])
	}
	if model["api_key"] != "hermes-durable-token" {
		t.Fatalf("unexpected hermes gateway api_key: %#v", model["api_key"])
	}
	if model["default"] != "openai/gpt-5.4" {
		t.Fatalf("unexpected hermes gateway model default: %#v", model["default"])
	}
	if _, exists := model["model"]; exists {
		t.Fatalf("expected stale `model` shorthand to be cleared")
	}
	if plan.ManagedModelAlias != "openai/gpt-5.4" {
		t.Fatalf("unexpected ManagedModelAlias: %q", plan.ManagedModelAlias)
	}
	if plan.ManagedProviderName != "preloop" {
		t.Fatalf("unexpected ManagedProviderName: %q", plan.ManagedProviderName)
	}

	servers := plan.ManagedDocument["mcp_servers"].(map[string]interface{})
	preloop := servers["preloop"].(map[string]interface{})
	if preloop["url"] != "https://preloop.example/mcp/v1" {
		t.Fatalf("expected pre-existing MCP entry to be preserved, got %#v", preloop)
	}
}

func TestParseHermesManagedGatewayUpstreamResolvesProviderSpecificEnvKey(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	t.Setenv("DEEPSEEK_API_KEY", "")
	configPath := filepath.Join(home, ".hermes", "config.yaml")
	if err := os.MkdirAll(filepath.Dir(configPath), 0o755); err != nil {
		t.Fatalf("failed to create Hermes config dir: %v", err)
	}
	if err := os.WriteFile(
		configPath,
		[]byte(`model:
  default: deepseek-v4-pro
  provider: deepseek
  base_url: https://api.deepseek.com/v1
`),
		0o600,
	); err != nil {
		t.Fatalf("failed to write Hermes config: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(home, hermesEnvFile),
		[]byte("DEEPSEEK_API_KEY=deepseek-secret\n"),
		0o600,
	); err != nil {
		t.Fatalf("failed to write Hermes env file: %v", err)
	}

	upstream, err := parseHermesManagedGatewayUpstream(AgentConfig{
		Name:       hermesAgentName,
		ConfigPath: configPath,
	})
	if err != nil {
		t.Fatalf("unexpected Hermes upstream parse error: %v", err)
	}
	if upstream == nil {
		t.Fatal("expected Hermes upstream to be resolved")
	}
	if !upstream.CanRouteThroughGateway() {
		t.Fatalf("expected deepseek upstream to be gateway-routable, got %#v", upstream)
	}
	if upstream.ProviderName != "deepseek" {
		t.Fatalf("expected provider deepseek, got %q", upstream.ProviderName)
	}
	if upstream.ModelIdentifier != "deepseek-v4-pro" {
		t.Fatalf("expected model id deepseek-v4-pro, got %q", upstream.ModelIdentifier)
	}
	if upstream.APIKey != "deepseek-secret" {
		t.Fatalf("expected provider-specific env key to resolve, got %q", upstream.APIKey)
	}
	if upstream.ManagedModelAlias != "deepseek/deepseek-v4-pro" {
		t.Fatalf("unexpected managed model alias %q", upstream.ManagedModelAlias)
	}
}

func TestApplyHermesManagedGateway_CreatesModelBlockWhenMissing(t *testing.T) {
	plan := managedMCPEnrollmentPlan{
		ManagedDocument: map[string]interface{}{},
	}

	plan, err := applyHermesManagedGateway(
		plan,
		"https://preloop.example/",
		"hermes-token",
		"openai/gpt-5.4",
	)
	if err != nil {
		t.Fatalf("unexpected gateway apply error: %v", err)
	}

	model, ok := plan.ManagedDocument["model"].(map[string]interface{})
	if !ok {
		t.Fatalf("expected applyHermesManagedGateway to materialise the model block, got %#v", plan.ManagedDocument)
	}
	if model["base_url"] != "https://preloop.example/openai/v1" {
		t.Fatalf("expected trailing slash to be stripped from base URL, got %#v", model["base_url"])
	}
}

func TestHermesAdapterValidateManagedConfig_PassesWithGatewayConfigured(t *testing.T) {
	adapter := managedMCPAdapterForAgent(AgentConfig{Name: hermesAgentName})
	doc := map[string]interface{}{
		"mcp_servers": map[string]interface{}{
			"preloop": adapter.BuildManagedServer("https://preloop.example", "hermes-token"),
		},
		"model": map[string]interface{}{
			"provider": hermesGatewayProviderName,
			"base_url": "https://preloop.example/openai/v1",
			"api_key":  "hermes-token",
			"default":  "openai/gpt-5.4",
		},
	}
	result := adapter.ValidateManagedConfig(doc, "https://preloop.example")
	if passed, _ := result["validation_passed"].(bool); !passed {
		t.Fatalf("expected gateway-configured validation to pass, got %#v", result)
	}
	if result["gateway_provider_ok"] != true {
		t.Fatalf("expected gateway_provider_ok=true, got %#v", result)
	}
	if result["gateway_base_url_ok"] != true {
		t.Fatalf("expected gateway_base_url_ok=true, got %#v", result)
	}
	if result["gateway_model_alias"] != "openai/gpt-5.4" {
		t.Fatalf("unexpected gateway alias surfaced by validation: %#v", result["gateway_model_alias"])
	}
}

func TestHermesAdapterValidateManagedConfig_FailsWhenGatewayBaseURLWrong(t *testing.T) {
	adapter := managedMCPAdapterForAgent(AgentConfig{Name: hermesAgentName})
	doc := map[string]interface{}{
		"mcp_servers": map[string]interface{}{
			"preloop": adapter.BuildManagedServer("https://preloop.example", "hermes-token"),
		},
		"model": map[string]interface{}{
			"provider": hermesGatewayProviderName,
			"base_url": "https://chatgpt.com/backend-api/codex",
			"default":  "openai/gpt-5.4",
		},
	}
	result := adapter.ValidateManagedConfig(doc, "https://preloop.example")
	if passed, _ := result["validation_passed"].(bool); passed {
		t.Fatalf("expected validation to fail when gateway base_url is wrong, got %#v", result)
	}
}

func TestExtractHermesModelSelection_StringShorthand(t *testing.T) {
	modelRef, providerHint, baseURL := extractHermesModelSelection(map[string]interface{}{
		"model": "anthropic/claude-opus-4.6",
	})
	if modelRef != "anthropic/claude-opus-4.6" || providerHint != "" || baseURL != "" {
		t.Fatalf("unexpected shorthand parse: model=%q hint=%q baseURL=%q", modelRef, providerHint, baseURL)
	}
}

func TestExtractHermesModelSelection_StructuredMapping(t *testing.T) {
	modelRef, providerHint, baseURL := extractHermesModelSelection(map[string]interface{}{
		"model": map[string]interface{}{
			"default":  "gpt-5.4",
			"provider": "openai-codex",
			"base_url": "https://chatgpt.com/backend-api/codex",
		},
	})
	if modelRef != "gpt-5.4" || providerHint != "openai-codex" ||
		baseURL != "https://chatgpt.com/backend-api/codex" {
		t.Fatalf("unexpected structured parse: model=%q hint=%q baseURL=%q", modelRef, providerHint, baseURL)
	}
}

func TestSplitHermesModelRef_PrefersExplicitProviderHint(t *testing.T) {
	provider, model := splitHermesModelRef("anthropic/claude-opus-4.6", "openrouter")
	if provider != "openrouter" || model != "anthropic/claude-opus-4.6" {
		t.Fatalf("OpenRouter knows the model by its vendor-prefixed id, got provider=%q model=%q", provider, model)
	}
	provider, model = splitHermesModelRef("openai/gpt-5.4", "openai-codex")
	if provider != "openai-codex" || model != "gpt-5.4" {
		t.Fatalf("expected explicit provider hint to win, got provider=%q model=%q", provider, model)
	}
}

func TestSplitHermesModelRef_DefaultsToOpenRouterWhenAuto(t *testing.T) {
	provider, model := splitHermesModelRef("hermes-3-llama-3.1-405b", "auto")
	if provider != "openrouter" || model != "hermes-3-llama-3.1-405b" {
		t.Fatalf("expected auto to default to openrouter, got provider=%q model=%q", provider, model)
	}
}

func TestNormalizeHermesManagedAlias_CollapsesCodexProvider(t *testing.T) {
	if got := normalizeHermesManagedAlias("gpt-5.4", "openai-codex", "gpt-5.4"); got != "openai/gpt-5.4" {
		t.Fatalf("expected openai/gpt-5.4, got %q", got)
	}
	if got := normalizeHermesManagedAlias("anthropic/claude-opus-4.6", "anthropic", "claude-opus-4.6"); got != "anthropic/claude-opus-4.6" {
		t.Fatalf("expected pre-existing slashed alias to round-trip, got %q", got)
	}
}

func TestParseHermesManagedGatewayUpstream_ImportsCodexOAuth(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)

	configPath := filepath.Join(home, hermesBootstrapConfigPath)
	if err := os.MkdirAll(filepath.Dir(configPath), 0755); err != nil {
		t.Fatalf("failed to create hermes dir: %v", err)
	}
	configBody := `model:
  default: gpt-5.4
  provider: openai-codex
  base_url: https://chatgpt.com/backend-api/codex
`
	if err := os.WriteFile(configPath, []byte(configBody), 0644); err != nil {
		t.Fatalf("failed to seed hermes config: %v", err)
	}

	jwtPayload := base64.RawURLEncoding.EncodeToString([]byte(`{"exp":1893456000,"https://api.openai.com/auth":{"chatgpt_account_id":"acct-test"}}`))
	accessToken := "header." + jwtPayload + ".sig"
	authJSON := `{
        "version": 1,
        "providers": {
            "openai-codex": {
                "auth_mode": "chatgpt",
                "tokens": {
                    "access_token": "` + accessToken + `",
                    "refresh_token": "refresh-token"
                }
            }
        },
        "active_provider": "openai-codex"
    }`
	authPath := filepath.Join(home, hermesAuthFile)
	if err := os.WriteFile(authPath, []byte(authJSON), 0600); err != nil {
		t.Fatalf("failed to seed hermes auth.json: %v", err)
	}

	upstream, err := parseHermesManagedGatewayUpstream(AgentConfig{
		Name:       hermesAgentName,
		ConfigPath: configPath,
	})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if upstream == nil {
		t.Fatal("expected hermes upstream to resolve")
	}
	if upstream.CredentialType != "oauth_openai_codex" {
		t.Fatalf("expected oauth_openai_codex credentials, got %#v", upstream.CredentialType)
	}
	if upstream.ProviderName != "openai-codex" {
		t.Fatalf("expected openai-codex provider name, got %q", upstream.ProviderName)
	}
	if upstream.ManagedModelAlias != "openai/gpt-5.4" {
		t.Fatalf("expected gateway alias openai/gpt-5.4, got %q", upstream.ManagedModelAlias)
	}
	if upstream.ModelIdentifier != "gpt-5.4" {
		t.Fatalf("expected model identifier gpt-5.4, got %q", upstream.ModelIdentifier)
	}
	if upstream.APIEndpoint != "https://chatgpt.com/backend-api/codex" {
		t.Fatalf("unexpected API endpoint: %q", upstream.APIEndpoint)
	}
	if got := upstream.CredentialPayload["access"]; got != accessToken {
		t.Fatalf("expected access token in payload, got %#v", got)
	}
	if got := upstream.CredentialPayload["account_id"]; got != "acct-test" {
		t.Fatalf("expected account_id from JWT, got %#v", got)
	}
	if !upstream.CanRouteThroughGateway() {
		t.Fatalf("expected upstream to be routable, got %#v", upstream)
	}
}

func TestParseHermesManagedGatewayUpstream_ImportsCredentialPoolCodexOAuth(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)

	configPath := filepath.Join(home, hermesBootstrapConfigPath)
	if err := os.MkdirAll(filepath.Dir(configPath), 0755); err != nil {
		t.Fatalf("failed to create hermes dir: %v", err)
	}
	configBody := `model:
  default: gpt-5.5
  provider: openai-codex
  base_url: https://chatgpt.com/backend-api/codex
`
	if err := os.WriteFile(configPath, []byte(configBody), 0644); err != nil {
		t.Fatalf("failed to seed hermes config: %v", err)
	}

	jwtPayload := base64.RawURLEncoding.EncodeToString([]byte(`{"exp":1893456000}`))
	accessToken := "header." + jwtPayload + ".sig"
	authJSON := `{
        "version": 2,
        "providers": {
            "openai-codex": {
                "auth_mode": "chatgpt",
                "tokens": {}
            }
        },
        "credential_pool": {
            "openai-codex": [
                {
                    "auth_type": "oauth",
                    "access_token": "` + accessToken + `",
                    "refresh_token": "refresh-token",
                    "last_refresh": "2026-06-07T22:00:00Z"
                }
            ]
        },
        "active_provider": "openai-codex"
    }`
	authPath := filepath.Join(home, hermesAuthFile)
	if err := os.WriteFile(authPath, []byte(authJSON), 0600); err != nil {
		t.Fatalf("failed to seed hermes auth.json: %v", err)
	}

	upstream, err := parseHermesManagedGatewayUpstream(AgentConfig{
		Name:       hermesAgentName,
		ConfigPath: configPath,
	})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if upstream == nil || !upstream.CanRouteThroughGateway() {
		t.Fatalf("expected credential_pool OAuth to be routable, got %#v", upstream)
	}
	if upstream.CredentialType != "oauth_openai_codex" {
		t.Fatalf("expected oauth_openai_codex credentials, got %#v", upstream.CredentialType)
	}
	if got := upstream.CredentialPayload["access"]; got != accessToken {
		t.Fatalf("expected access token from credential_pool, got %#v", got)
	}
	if upstream.ManagedModelAlias != "openai/gpt-5.5" {
		t.Fatalf("expected gateway alias openai/gpt-5.5, got %q", upstream.ManagedModelAlias)
	}
}

func TestParseHermesManagedGatewayUpstream_ResolvesOpenAIKeyFromEnvFile(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)

	for _, key := range []string{"OPENAI_API_KEY", "OPENROUTER_API_KEY"} {
		old, present := os.LookupEnv(key)
		_ = os.Unsetenv(key)
		defer func(k, v string, p bool) {
			if p {
				_ = os.Setenv(k, v)
			} else {
				_ = os.Unsetenv(k)
			}
		}(key, old, present)
	}

	configPath := filepath.Join(home, hermesBootstrapConfigPath)
	if err := os.MkdirAll(filepath.Dir(configPath), 0755); err != nil {
		t.Fatalf("failed to create hermes dir: %v", err)
	}
	configBody := `model:
  default: gpt-5.4
  provider: openai
`
	if err := os.WriteFile(configPath, []byte(configBody), 0644); err != nil {
		t.Fatalf("failed to seed hermes config: %v", err)
	}

	envPath := filepath.Join(home, hermesEnvFile)
	if err := os.MkdirAll(filepath.Dir(envPath), 0755); err != nil {
		t.Fatalf("failed to create hermes dir: %v", err)
	}
	if err := os.WriteFile(envPath, []byte("OPENAI_API_KEY=sk-test-1234\n"), 0600); err != nil {
		t.Fatalf("failed to seed hermes .env: %v", err)
	}

	upstream, err := parseHermesManagedGatewayUpstream(AgentConfig{
		Name:       hermesAgentName,
		ConfigPath: configPath,
	})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if upstream == nil {
		t.Fatal("expected upstream resolution from .env API key")
	}
	if upstream.APIKey != "sk-test-1234" {
		t.Fatalf("expected API key from .env, got %q", upstream.APIKey)
	}
	if upstream.ManagedModelAlias != "openai/gpt-5.4" {
		t.Fatalf("expected openai/gpt-5.4 alias, got %q", upstream.ManagedModelAlias)
	}
	if !upstream.CanRouteThroughGateway() {
		t.Fatalf("expected upstream to route through gateway, got %#v", upstream)
	}
}

func TestParseHermesManagedGatewayUpstream_SkipsAlreadyManagedConfig(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)

	configPath := filepath.Join(home, hermesBootstrapConfigPath)
	if err := os.MkdirAll(filepath.Dir(configPath), 0755); err != nil {
		t.Fatalf("failed to create hermes dir: %v", err)
	}
	body := `model:
  default: preloop/openai/gpt-5.4
  provider: custom
  base_url: https://preloop.example/openai/v1
`
	if err := os.WriteFile(configPath, []byte(body), 0644); err != nil {
		t.Fatalf("failed to seed hermes config: %v", err)
	}

	upstream, err := parseHermesManagedGatewayUpstream(AgentConfig{
		Name:       hermesAgentName,
		ConfigPath: configPath,
	})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if upstream != nil {
		t.Fatalf("expected nil upstream when already pointed at preloop, got %#v", upstream)
	}
}

func TestManagedGatewayBindingConfigKey_Hermes(t *testing.T) {
	got := managedGatewayBindingConfigKey(AgentConfig{Name: hermesAgentName})
	if got != "model.default" {
		t.Fatalf("expected model.default, got %q", got)
	}
}

func TestRestartHermesGatewayAfterReconfigSkipsNonHermes(t *testing.T) {
	result := restartHermesGatewayAfterReconfig(
		AgentConfig{Name: "OpenClaw"},
		io.Discard,
	)
	if len(result) != 0 {
		t.Fatalf("expected empty result for non-Hermes agent, got %#v", result)
	}
}

func TestRestartHermesGatewayAfterReconfigHermesNotFound(t *testing.T) {
	t.Setenv("PATH", filepath.Join(t.TempDir(), "empty-path"))

	result := restartHermesGatewayAfterReconfig(
		AgentConfig{Name: hermesAgentName},
		io.Discard,
	)
	if result["gateway_restart_status"] != "skipped" ||
		result["gateway_restart_skip_reason"] != "hermes_not_found" ||
		result["gateway_restarted"] != false {
		t.Fatalf("expected skipped restart when hermes is missing, got %#v", result)
	}
}

func TestRestartHermesGatewayAfterReconfigSuccess(t *testing.T) {
	skipNoShebangOnWindows(t, "Hermes gateway restart success path")
	dir := t.TempDir()
	binDir := filepath.Join(dir, "bin")
	if err := os.MkdirAll(binDir, 0755); err != nil {
		t.Fatalf("failed to create bin dir: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(binDir, "hermes"),
		[]byte("#!/bin/sh\n[ \"$1\" = gateway ] && [ \"$2\" = restart ]\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake Hermes binary: %v", err)
	}
	t.Setenv("PATH", binDir+string(os.PathListSeparator)+os.Getenv("PATH"))

	result := restartHermesGatewayAfterReconfig(
		AgentConfig{Name: hermesAgentName},
		io.Discard,
	)
	if result["gateway_restart_status"] != "restarted" ||
		result["gateway_restarted"] != true {
		t.Fatalf("expected successful Hermes gateway restart, got %#v", result)
	}
}

func TestRestartHermesGatewayAfterReconfigFailure(t *testing.T) {
	skipNoShebangOnWindows(t, "Hermes gateway restart failure path")
	dir := t.TempDir()
	binDir := filepath.Join(dir, "bin")
	if err := os.MkdirAll(binDir, 0755); err != nil {
		t.Fatalf("failed to create bin dir: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(binDir, "hermes"),
		[]byte("#!/bin/sh\necho restart failed 1>&2\nexit 1\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake Hermes binary: %v", err)
	}
	t.Setenv("PATH", binDir+string(os.PathListSeparator)+os.Getenv("PATH"))

	result := restartHermesGatewayAfterReconfig(
		AgentConfig{Name: hermesAgentName},
		io.Discard,
	)
	if result["gateway_restart_status"] != "failed" ||
		result["gateway_restarted"] != false ||
		!strings.Contains(result["gateway_restart_error"].(string), "restart failed") {
		t.Fatalf("expected failed Hermes gateway restart, got %#v", result)
	}
}

func TestParseHermesSystemdUnitNames(t *testing.T) {
	output := strings.Join([]string{
		"hermes-gateway.service loaded active running Hermes Gateway",
		"hermes-matrix-monitor.service loaded active running Hermes Matrix",
		"unrelated.service loaded active running Other",
		"",
	}, "\n")
	got := parseHermesSystemdUnitNames(output)
	if len(got) != 2 {
		t.Fatalf("expected 2 hermes units, got %#v", got)
	}
	if got[0] != "hermes-gateway.service" || got[1] != "hermes-matrix-monitor.service" {
		t.Fatalf("unexpected units: %#v", got)
	}
}

func TestRestartHermesGatewayAfterReconfigPrintsSystemdUnits(t *testing.T) {
	skipNoShebangOnWindows(t, "Hermes systemd unit listing")
	previousGOOS := hermesSystemdGOOS
	hermesSystemdGOOS = "linux"
	t.Cleanup(func() { hermesSystemdGOOS = previousGOOS })

	dir := t.TempDir()
	binDir := filepath.Join(dir, "bin")
	if err := os.MkdirAll(binDir, 0755); err != nil {
		t.Fatalf("failed to create bin dir: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(binDir, "hermes"),
		[]byte("#!/bin/sh\n[ \"$1\" = gateway ] && [ \"$2\" = restart ]\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake Hermes binary: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(binDir, "systemctl"),
		[]byte("#!/bin/sh\n"+
			"for arg in \"$@\"; do\n"+
			"  if [ \"$arg\" = --all ]; then saw_all=1; fi\n"+
			"done\n"+
			"if [ \"$1\" = --user ] && [ \"$2\" = list-units ] && [ -n \"$saw_all\" ]; then\n"+
			"  echo 'hermes-gateway.service loaded active running Hermes Gateway'\n"+
			"  echo 'hermes-matrix-monitor.service loaded inactive dead Hermes Matrix'\n"+
			"  exit 0\nfi\nexit 1\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake systemctl: %v", err)
	}
	t.Setenv("PATH", binDir)

	var buf bytes.Buffer
	result := restartHermesGatewayAfterReconfig(
		AgentConfig{Name: hermesAgentName},
		&buf,
	)
	if result["gateway_restart_status"] != "restarted" || result["gateway_restarted"] != true {
		t.Fatalf("expected successful restart, got %#v", result)
	}
	units, _ := result["systemd_user_units"].([]string)
	if len(units) != 2 {
		t.Fatalf("expected systemd units in result, got %#v", result)
	}
	printed := buf.String()
	if !strings.Contains(printed, "systemctl --user restart hermes-gateway.service hermes-matrix-monitor.service") {
		t.Fatalf("expected exact restart command, got %q", printed)
	}
	if !strings.Contains(printed, "systemctl --user stop hermes-gateway.service hermes-matrix-monitor.service") {
		t.Fatalf("expected exact stop command, got %q", printed)
	}
}

func TestRestartHermesGatewayAfterReconfigSkipsSystemdOffLinux(t *testing.T) {
	previousGOOS := hermesSystemdGOOS
	hermesSystemdGOOS = "darwin"
	t.Cleanup(func() { hermesSystemdGOOS = previousGOOS })
	if units := listHermesSystemdUserUnits(); len(units) != 0 {
		t.Fatalf("expected no systemd probe off Linux, got %#v", units)
	}
}

func TestRunAgentsRestoreRestartsHermesGateway(t *testing.T) {
	skipNoShebangOnWindows(t, "Hermes restore gateway restart")
	home := testenv.SetTempHome(t)
	configPath := filepath.Join(home, hermesBootstrapConfigPath)
	if err := os.MkdirAll(filepath.Dir(configPath), 0755); err != nil {
		t.Fatalf("failed to create hermes dir: %v", err)
	}
	if err := os.WriteFile(configPath, []byte("model: {}\n"), 0644); err != nil {
		t.Fatalf("failed to write config: %v", err)
	}
	backupPath := filepath.Join(home, "backup.yaml")
	if err := os.WriteFile(backupPath, []byte("model:\n  default: local\n"), 0644); err != nil {
		t.Fatalf("failed to write backup: %v", err)
	}
	agent := normalizeDiscoveredAgent(AgentConfig{
		Name:       hermesAgentName,
		ConfigPath: configPath,
	})
	if err := saveLocalEnrollmentState(&localEnrollmentState{
		AgentName:          agent.Name,
		ConfigPath:         configPath,
		BackupPath:         backupPath,
		ConfigExisted:      true,
		RuntimePrincipalID: runtimePrincipalIDForAgent(agent),
	}); err != nil {
		t.Fatalf("saveLocalEnrollmentState: %v", err)
	}

	binDir := filepath.Join(t.TempDir(), "bin")
	if err := os.MkdirAll(binDir, 0755); err != nil {
		t.Fatalf("failed to create bin dir: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(binDir, "hermes"),
		[]byte("#!/bin/sh\n[ \"$1\" = gateway ] && [ \"$2\" = restart ]\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake Hermes binary: %v", err)
	}
	t.Setenv("PATH", binDir)

	cmd := agentsRestoreCmd
	if err := cmd.Flags().Set("yes", "true"); err != nil {
		t.Fatalf("failed to set yes flag: %v", err)
	}
	t.Cleanup(func() {
		_ = cmd.Flags().Set("yes", "false")
	})

	out := captureStdout(t, func() error {
		return runAgentsRestore(cmd, []string{"Hermes"})
	})
	if !strings.Contains(out, "Hermes gateway restarted") {
		t.Fatalf("expected gateway restart after restore, got:\n%s", out)
	}
}

func TestExecuteOffboardRestartsHermesGateway(t *testing.T) {
	skipNoShebangOnWindows(t, "Hermes offboard gateway restart")
	home := testenv.SetTempHome(t)
	configPath := filepath.Join(home, hermesBootstrapConfigPath)
	if err := os.MkdirAll(filepath.Dir(configPath), 0755); err != nil {
		t.Fatalf("failed to create hermes dir: %v", err)
	}
	if err := os.WriteFile(configPath, []byte("model: {}\n"), 0644); err != nil {
		t.Fatalf("failed to write config: %v", err)
	}
	backupPath := filepath.Join(home, "backup.yaml")
	if err := os.WriteFile(backupPath, []byte("model:\n  default: local\n"), 0644); err != nil {
		t.Fatalf("failed to write backup: %v", err)
	}
	agent := normalizeDiscoveredAgent(AgentConfig{
		Name:       hermesAgentName,
		ConfigPath: configPath,
	})
	principalID := runtimePrincipalIDForAgent(agent)
	if err := saveLocalEnrollmentState(&localEnrollmentState{
		AgentName:          agent.Name,
		DisplayName:        resolveAgentDisplayName(agent),
		ConfigPath:         configPath,
		BackupPath:         backupPath,
		ConfigExisted:      true,
		RuntimePrincipalID: principalID,
	}); err != nil {
		t.Fatalf("saveLocalEnrollmentState: %v", err)
	}

	binDir := filepath.Join(t.TempDir(), "bin")
	if err := os.MkdirAll(binDir, 0755); err != nil {
		t.Fatalf("failed to create bin dir: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(binDir, "hermes"),
		[]byte("#!/bin/sh\n[ \"$1\" = gateway ] && [ \"$2\" = restart ]\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake Hermes binary: %v", err)
	}
	t.Setenv("PATH", binDir)

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch {
		case r.Method == http.MethodGet && r.URL.Path == "/api/v1/agents":
			_ = json.NewEncoder(w).Encode(managedAgentListResponse{
				Items: []managedAgentSummary{{
					ID:                "mgr-hermes-1",
					DisplayName:       hermesAgentName,
					SessionSourceType: hermesSourceType,
					SessionSourceID:   principalID,
					LifecycleState:    "active",
				}},
			})
		case r.Method == http.MethodGet && r.URL.Path == "/api/v1/agents/mgr-hermes-1":
			_ = json.NewEncoder(w).Encode(managedAgentDetailResponse{
				Agent: managedAgentSummary{
					ID:                "mgr-hermes-1",
					DisplayName:       hermesAgentName,
					SessionSourceType: hermesSourceType,
					SessionSourceID:   principalID,
					LifecycleState:    "active",
				},
			})
		case r.Method == http.MethodPatch && r.URL.Path == "/api/v1/agents/mgr-hermes-1":
			_ = json.NewEncoder(w).Encode(managedAgentSummary{
				ID:             "mgr-hermes-1",
				LifecycleState: "decommissioned",
			})
		case r.Method == http.MethodGet && r.URL.Path == "/api/v1/mcp-servers":
			_ = json.NewEncoder(w).Encode([]interface{}{})
		case r.Method == http.MethodGet && r.URL.Path == "/api/v1/ai-models":
			_ = json.NewEncoder(w).Encode([]interface{}{})
		case r.Method == http.MethodGet && strings.HasPrefix(r.URL.Path, "/api/v1/flows"):
			_ = json.NewEncoder(w).Encode([]interface{}{})
		default:
			if r.Method == http.MethodGet && strings.HasPrefix(r.URL.Path, "/api/v1/") {
				_ = json.NewEncoder(w).Encode(map[string]interface{}{"items": []interface{}{}})
				return
			}
			http.NotFound(w, r)
		}
	}))
	defer server.Close()

	originalURL, originalToken := FlagURL, FlagToken
	FlagURL = server.URL
	FlagToken = "tok"
	t.Cleanup(func() {
		FlagURL = originalURL
		FlagToken = originalToken
	})

	out := captureStdout(t, func() error {
		return executeOffboard(agent, true, offboardCleanupNo, offboardCleanupNo, offboardFlowOptions{})
	})
	if !strings.Contains(out, "Hermes gateway restarted") {
		t.Fatalf("expected gateway restart after offboard, got:\n%s", out)
	}
}

func TestRunAgentsInstallPluginHermesRestartsGateway(t *testing.T) {
	skipNoShebangOnWindows(t, "Hermes install-plugin gateway restart")
	dir := t.TempDir()
	home := filepath.Join(dir, "home")
	testenv.SetHome(t, home)
	t.Setenv("PRELOOP_RUNTIME_PLUGINS_DIR", filepath.Join(dir, "runtime-plugins"))

	installDir := filepath.Join(dir, "hermes-agent")
	venvBin := filepath.Join(installDir, "venv", "bin")
	if err := os.MkdirAll(venvBin, 0755); err != nil {
		t.Fatalf("failed to create venv bin: %v", err)
	}
	if err := os.WriteFile(
		filepath.Join(venvBin, "python3"),
		[]byte("#!/bin/sh\nexit 0\n"),
		0755,
	); err != nil {
		t.Fatalf("failed to write fake venv python: %v", err)
	}

	binDir := filepath.Join(dir, "bin")
	if err := os.MkdirAll(binDir, 0755); err != nil {
		t.Fatalf("failed to create bin dir: %v", err)
	}
	restartMarker := filepath.Join(dir, "restarted")
	script := "#!/bin/sh\n" +
		"if [ \"$1\" = gateway ] && [ \"$2\" = restart ]; then\n" +
		"  : > \"" + restartMarker + "\"\n" +
		"  exit 0\n" +
		"fi\n" +
		"if [ \"$1\" = plugins ] && [ \"$2\" = enable ]; then\n" +
		"  exit 0\n" +
		"fi\n" +
		"echo \"Hermes Agent 1.2.3\"\n" +
		"echo \"Install directory: " + installDir + "\"\n"
	if err := os.WriteFile(filepath.Join(binDir, "hermes"), []byte(script), 0755); err != nil {
		t.Fatalf("failed to write fake hermes: %v", err)
	}
	t.Setenv("PATH", binDir)

	cmd := agentsInstallPluginCmd
	if err := cmd.Flags().Set("dry-run", "false"); err != nil {
		t.Fatalf("failed to clear dry-run: %v", err)
	}
	buf := &bytes.Buffer{}
	cmd.SetOut(buf)
	cmd.SetErr(buf)
	t.Cleanup(func() {
		cmd.SetOut(nil)
		cmd.SetErr(nil)
	})

	if err := runAgentsInstallPlugin(cmd, []string{"hermes"}); err != nil {
		t.Fatalf("install-plugin failed: %v\n%s", err, buf.String())
	}
	if _, err := os.Stat(restartMarker); err != nil {
		t.Fatalf("expected hermes gateway restart, marker missing: %v\n%s", err, buf.String())
	}
	if !strings.Contains(buf.String(), "Hermes gateway restarted") {
		t.Fatalf("expected restart message, got %q", buf.String())
	}
}

func TestResolveHermesPipPythonFollowsPipxLauncherSymlink(t *testing.T) {
	skipNoShebangOnWindows(t, "pipx launcher symlink")
	home := t.TempDir()
	testenv.SetHome(t, home)
	bin := filepath.Join(home, ".local", "bin")
	venv := filepath.Join(home, ".local", "share", "pipx", "venvs", "hermes-agent")
	for _, dir := range []string{bin, filepath.Join(venv, "bin")} {
		if err := os.MkdirAll(dir, 0755); err != nil {
			t.Fatal(err)
		}
	}
	for path, content := range map[string]string{
		filepath.Join(venv, "pyvenv.cfg"):     "home=/usr/bin",
		filepath.Join(venv, "bin", "hermes"):  "#!/bin/sh\necho 'Install directory: /irrelevant/site-packages'\n",
		filepath.Join(venv, "bin", "python3"): "#!/bin/sh\n",
	} {
		if err := os.WriteFile(path, []byte(content), 0755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.Symlink(filepath.Join(venv, "bin", "hermes"), filepath.Join(bin, "hermes")); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin)
	got, err := resolveHermesPipPython()
	if err != nil {
		t.Fatal(err)
	}
	want, err := filepath.EvalSymlinks(filepath.Join(venv, "bin", "python3"))
	if err != nil {
		t.Fatal(err)
	}
	if got != want {
		t.Fatalf("got %q, want venv interpreter %q", got, want)
	}
}

func TestHermesPluginInstallUsesManagedUVWhenVenvHasNoPip(t *testing.T) {
	skipNoShebangOnWindows(t, "Hermes managed uv")
	home := t.TempDir()
	testenv.SetHome(t, home)
	t.Setenv("HERMES_HOME", "")
	t.Setenv("PATH", t.TempDir())
	bin := filepath.Join(home, ".hermes", "hermes-agent", "venv", "bin")
	uvBin := filepath.Join(home, ".hermes", "bin")
	for _, dir := range []string{bin, uvBin} {
		if err := os.MkdirAll(dir, 0755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(bin, "python3"), []byte("#!/bin/sh\necho 'No module named pip' >&2\nexit 1\n"), 0755); err != nil {
		t.Fatal(err)
	}
	capture := filepath.Join(home, "uv-args")
	if err := os.WriteFile(filepath.Join(uvBin, "uv"), []byte("#!/bin/sh\nprintf '%s\\n' \"$@\" > '"+capture+"'\n"), 0755); err != nil {
		t.Fatal(err)
	}
	installed, message := installHermesPluginViaPip("preloop-hermes-plugin", io.Discard)
	if !installed {
		t.Fatalf("uv fallback failed: %s", message)
	}
	args, err := os.ReadFile(capture)
	if err != nil {
		t.Fatal(err)
	}
	want := "pip\ninstall\n--python\n" + filepath.Join(bin, "python3") + "\n--upgrade\npreloop-hermes-plugin\n"
	if string(args) != want {
		t.Fatalf("uv must target Hermes' interpreter: %q", args)
	}
}

// Re-onboarding must not resurrect the restore snapshot's removed model.
func TestHermesReonboardingUsesCurrentModel(t *testing.T) {
	for _, managed := range []bool{false, true} {
		t.Run(fmt.Sprintf("managed=%v", managed), func(t *testing.T) {
			home := testenv.SetTempHome(t)
			agent := AgentConfig{Name: "Hermes", ConfigPath: filepath.Join(home, ".hermes", "config.yaml")}
			original := map[string]interface{}{"model": map[string]interface{}{
				"default": "gpt-5.6-sol", "provider": "openai", "api_key": "synthetic-upstream-key",
			}}
			current, err := deepCopyMap(original)
			if err != nil {
				t.Fatal(err)
			}
			model := current["model"].(map[string]interface{})
			model["default"] = "gpt-6.1-sol"
			if managed {
				model["default"] = "openai/gpt-6.1-sol"
				model["provider"] = "custom"
				model["base_url"] = "https://example.com/openai/v1"
				model["api_key"] = "synthetic-preloop-token"
			}
			if err := writeHermesAgentConfigDocument(agent.ConfigPath, current); err != nil {
				t.Fatal(err)
			}
			state := &localEnrollmentState{AgentName: agent.Name, ConfigPath: agent.ConfigPath,
				DiscoveredConfig: original, ManagedServerURL: "https://example.com/mcp/v1"}
			if err := saveLocalEnrollmentState(state); err != nil {
				t.Fatal(err)
			}
			upstream, err := parseHermesManagedGatewayUpstream(agent)
			if err != nil {
				t.Fatal(err)
			}
			if upstream == nil || upstream.ManagedModelAlias != "openai/gpt-6.1-sol" || upstream.ModelIdentifier != "gpt-6.1-sol" {
				t.Fatalf("current model lost: %#v", upstream)
			}
			if managed {
				if upstream.APIKey != "" || upstream.CanRouteThroughGateway() || !upstream.AllowServerCredentialReuse {
					t.Fatalf("managed bearer must only reuse account credentials: %#v", upstream)
				}
				// The old model is absent: reuse the configured model without recreating it.
				match := findReusableManagedGatewayAIModel([]aiModelResponse{{
					ID: "model-new", ProviderName: "openai", ModelIdentifier: "gpt-6.1-sol", HasAPIKey: true,
				}}, upstream, agent)
				if match == nil || match.ID != "model-new" {
					t.Fatalf("did not reuse current account model: %#v", match)
				}
			}
		})
	}
}

func TestHermesManagedFallbackReconciliation(t *testing.T) {
	for _, chain := range []bool{false, true} {
		t.Run(fmt.Sprintf("chain=%v", chain), func(t *testing.T) {
			testenv.SetTempHome(t)
			gateway := "https://example.com/openai/v1"
			stale := map[string]interface{}{"provider": "custom", "model": "openai/gpt-5.6-sol", "base_url": gateway, "api_key": "old-token", "extra": "keep"}
			userFallback := map[string]interface{}{"provider": "openai", "model": "openai/gpt-5.6-sol", "api_key": "user-key"}
			otherManagedFallback := map[string]interface{}{"provider": "custom", "model": "openai/another-model", "base_url": gateway}
			var fallback interface{} = stale
			if chain {
				fallback = []interface{}{stale, userFallback, otherManagedFallback}
			}
			plan := managedMCPEnrollmentPlan{ManagedDocument: map[string]interface{}{
				"model":          map[string]interface{}{"provider": "custom", "base_url": gateway, "default": "openai/gpt-5.6-sol", "temperature": 0.5, "model": "openai/gpt-5.6-sol", "name": "openai/gpt-5.6-sol"},
				"fallback_model": fallback, "unrelated": "keep",
			}}
			updated, err := applyHermesManagedGateway(plan, "https://example.com", "new-token", "openai/gpt-6.1-sol")
			if err != nil {
				t.Fatal(err)
			}
			if stale["model"] != "openai/gpt-6.1-sol" || stale["api_key"] != "new-token" || stale["extra"] != "keep" {
				t.Fatalf("stale fallback: %#v", stale)
			}
			if userFallback["model"] != "openai/gpt-5.6-sol" || userFallback["api_key"] != "user-key" || otherManagedFallback["model"] != "openai/another-model" {
				t.Fatal("user fallback changed")
			}
			model := updated.ManagedDocument["model"].(map[string]interface{})
			if model["model"] != nil || model["name"] != nil {
				t.Fatalf("stale model aliases: %#v", model)
			}
			if model["temperature"] != 0.5 || updated.ManagedDocument["unrelated"] != "keep" {
				t.Fatal("unrelated config changed")
			}
			// Snapshot before the second apply, which mutates the document in place.
			before, err := deepCopyMap(updated.ManagedDocument)
			if err != nil {
				t.Fatal(err)
			}
			again, err := applyHermesManagedGateway(updated, "https://example.com", "new-token", "openai/gpt-6.1-sol")
			if err != nil {
				t.Fatal(err)
			}
			if !reflect.DeepEqual(before, again.ManagedDocument) {
				t.Fatal("reconciliation is not idempotent")
			}
		})
	}
}

func TestHermesFallbackReconciliationUsesLastManagedSelection(t *testing.T) {
	home := testenv.SetTempHome(t)
	agent := AgentConfig{Name: "Hermes", ConfigPath: filepath.Join(home, ".hermes/config.yaml")}
	previous := map[string]interface{}{"model": map[string]interface{}{"provider": "custom", "base_url": "https://example.com/openai/v1", "default": "openai/gpt-5.6-sol"}}
	if err := saveLocalEnrollmentState(&localEnrollmentState{AgentName: agent.Name, ConfigPath: agent.ConfigPath, ManagedConfig: previous, ManagedServerURL: "https://example.com/mcp/v1"}); err != nil {
		t.Fatal(err)
	}
	fallback := map[string]interface{}{"provider": "custom", "base_url": "https://example.com/openai/v1", "model": "openai/gpt-5.6-sol"}
	plan := managedMCPEnrollmentPlan{Agent: agent, ManagedDocument: map[string]interface{}{
		"model":          map[string]interface{}{"provider": "custom", "base_url": "https://example.com/openai/v1", "default": "openai/gpt-6.1-sol"},
		"fallback_model": fallback,
	}}
	_, err := applyHermesManagedGateway(plan, "https://example.com", "synthetic-token", "openai/gpt-6.1-sol")
	if err != nil {
		t.Fatal(err)
	}
	if fallback["model"] != "openai/gpt-6.1-sol" {
		t.Fatalf("last managed fallback survived: %#v", fallback)
	}
}
