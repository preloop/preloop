package cmd

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"sort"
	"strings"
)

// The report carries fixed vocabulary only. Fetched means a non-empty cache
// was found and local routing does not disable it, never a live fetch probe.
type claudeOrgPolicy struct {
	Fetched           bool     `json:"fetched"`
	CachedKeys        []string `json:"cached_keys"`
	ManagedKeys       []string `json:"managed_keys,omitempty"`
	Blocks            []string `json:"blocks"`
	Incomplete        bool     `json:"incomplete,omitempty"`
	OrgPlugin         string   `json:"org_plugin,omitempty"`
	remoteUnreadable  bool
	providerSelected  bool
	userDisablesHooks bool
	fileIncomplete    bool
	observedPreloop   bool
	preloopMCP        claudeMCPDecision
	effective         claudePolicyRules
}

const (
	orgDisableHooks         = "disableAllHooks"
	orgPluginHooks          = "strictPluginOnlyCustomization.hooks"
	orgPluginMCP            = "strictPluginOnlyCustomization.mcp"
	orgHooks                = "allowManagedHooksOnly"
	orgMCP                  = "allowManagedMcpServersOnly"
	orgDeny                 = "deniedMcpServers"
	orgTools                = "permissions.deny"
	orgMarket               = "strictKnownMarketplaces"
	organizationRouteNotice = "Claude organization settings already route through Preloop. Keeping organization routing and the existing model login."
	orgRouteWarning         = "Routing through Preloop on this device stops Claude Code from fetching and applying your organization's remote managed settings."
	orgRouteGuide           = "https://docs.preloop.ai/guide/clients/claude-code/#organization-managed-routing"
	orgRouteJSON            = `{"env":{"ANTHROPIC_BASE_URL":"https://<preloop-host>/anthropic"},"allowedMcpServers":[{"serverName":"preloop"}]}`
	orgAllowFix             = `{"allowedMcpServers":[{"serverName":"preloop"}]}`
	orgMarketFix            = `{"strictKnownMarketplaces":[{"source":"github","repo":"preloop/claude-plugins"}]}`
	orgPolicyFlag           = "accept-claude-policy-loss"
	excludedByOrg           = "installed_but_not_loaded"
)

// Unknown settings can contain arbitrary keys or credentials. Skip the JSON
// value, including nested objects, without unmarshalling any of its contents.
type skippedPolicyValue struct{}

func (*skippedPolicyValue) UnmarshalJSON([]byte) error { return nil }

// Selectors are evaluated locally; command arguments and URL patterns never
// enter the report or remediation text.
type claudeMCPSelector struct {
	Name    string   `json:"serverName"`
	URL     string   `json:"serverUrl"`
	Command []string `json:"serverCommand"`
}

type claudeMCPDecision struct{ denied, unlisted, unknown bool }

// Claude permits wildcards in the scheme, host, port and path of a selector.
// A concrete hostname with an omitted port matches only the default port.
var claudeURLSelector = regexp.MustCompile(`^([a-zA-Z][a-zA-Z0-9+.-]*|\*)://(\[[^\]]+\]|[^:/?#@]+)(?::([0-9]+|\*))?([/?#].*)?$`)

func matchClaudeServerURL(pattern, target string) (matched, unknown bool) {
	if hasClaudeVariable(pattern) || hasClaudeVariable(target) {
		return false, true
	}
	parts := claudeURLSelector.FindStringSubmatch(pattern)
	u, err := url.Parse(target)
	if len(parts) == 0 || err != nil || u.Hostname() == "" {
		return false, true
	}
	if parts[1] != "*" && !strings.EqualFold(parts[1], u.Scheme) {
		return false, false
	}
	hostname := strings.ToLower(strings.TrimSuffix(strings.Trim(parts[2], "[]"), "."))
	if !globMatch(hostname, strings.ToLower(strings.TrimSuffix(u.Hostname(), "."))) {
		return false, false
	}
	defaultPort := ""
	switch u.Scheme {
	case "https":
		defaultPort = "443"
	case "http":
		defaultPort = "80"
	}
	port := u.Port()
	if port == "" {
		port = defaultPort
	}
	wantPort := parts[3]
	if wantPort == "" && !strings.Contains(hostname, "*") {
		wantPort = defaultPort
	}
	if wantPort != "" && wantPort != "*" && port != wantPort {
		return false, false
	}
	return parts[4] == "" || globMatch(parts[4], u.RequestURI()), false
}

// The scanner cannot reconstruct the pinned and live environments that Claude
// uses for policy entries and configured servers respectively.
func hasClaudeVariable(value string) bool { return strings.Contains(value, "${") }

func matchClaudeMCPSelectors(selectors []claudeMCPSelector, name string, server MCPDef, allowlist bool) (matched, unknown bool) {
	named, typed := false, false
	for _, sel := range selectors {
		switch {
		case sel.Name != "":
			named = named || sel.Name == name
		case sel.URL != "" && server.URL != "":
			typed = true
			matched, partial := matchClaudeServerURL(sel.URL, server.URL)
			if matched {
				return true, false
			}
			unknown = unknown || partial
		case len(sel.Command) > 0 && server.Command != "":
			typed = true
			if slices.ContainsFunc(sel.Command, hasClaudeVariable) || hasClaudeVariable(server.Command) || slices.ContainsFunc(server.Args, hasClaudeVariable) {
				unknown = true
			} else if sel.Command[0] == server.Command && slices.Equal(sel.Command[1:], server.Args) {
				return true, false
			}
		case server.Command == "" && server.URL == "" || sel.URL == "" && len(sel.Command) == 0:
			unknown = true
		}
	}
	if named && (!allowlist || (!typed && !unknown)) {
		return true, false
	}
	return false, unknown
}

type pluginOnlySurfaces []string

func (s *pluginOnlySurfaces) UnmarshalJSON(data []byte) error {
	switch string(data) {
	case "true":
		*s = pluginOnlySurfaces{"skills", "agents", "hooks", "mcp"}
		return nil
	case "false", "null":
		*s = pluginOnlySurfaces{}
		return nil
	}
	var surfaces []string
	if err := json.Unmarshal(data, &surfaces); err != nil {
		return err
	}
	*s = surfaces
	return nil
}

// claudePluginMarketplaceRepo is the public marketplace that carries the
// Preloop Claude Code plugins. It is published from runtime-plugins/ in the
// product repository, which is too large for every seat to clone.
const claudePluginMarketplaceRepo = "preloop/claude-plugins"

type claudeMarketplace struct {
	Source      string
	Repo        string
	Ref         string
	Path        string
	HostPattern string
}

func (m claudeMarketplace) admitsPreloop() bool {
	switch m.Source {
	case "github":
		return (m.Repo == claudePluginMarketplaceRepo || m.Repo == "preloop/*") && m.Ref == "" && m.Path == ""
	case "hostPattern":
		if m.HostPattern == "" {
			return false
		}
		match, err := regexp.MatchString(m.HostPattern, "github.com")
		return err == nil && match
	}
	return false
}

type claudePolicyRules struct {
	DisableHooks *bool               `json:"disableAllHooks"`
	PluginOnly   pluginOnlySurfaces  `json:"strictPluginOnlyCustomization"`
	HooksOnly    *bool               `json:"allowManagedHooksOnly"`
	MCPOnly      *bool               `json:"allowManagedMcpServersOnly"`
	Allowed      []claudeMCPSelector `json:"allowedMcpServers"`
	Denied       []claudeMCPSelector `json:"deniedMcpServers"`
	Permissions  struct {
		Deny []string `json:"deny"`
	} `json:"permissions"`
	Markets         []claudeMarketplace `json:"strictKnownMarketplaces"`
	ManagedApproval bool                `json:"-"`
	SourcesBehavior string              `json:"managedSourcesBehavior"`
	EnabledPlugins  map[string]bool     `json:"-"`
}

// Org-enabled Preloop plugin ids, in the marketplace's plugin@marketplace form.
var preloopOrgPluginIDs = []string{"preloop@preloop", "preloop-strict@preloop"}

func (r claudePolicyRules) enabledPreloopPlugins() []string {
	var ids []string
	for _, id := range preloopOrgPluginIDs {
		if r.EnabledPlugins[id] {
			ids = append(ids, id)
		}
	}
	return ids
}

// orgPluginStatus reports whether an org-enabled Preloop plugin is installed
// in the profile's plugin registry. Only the fixed vocabulary leaves the device.
func orgPluginStatus(dir string, read func(string) ([]byte, error), expected []string) string {
	if len(expected) == 0 {
		return "not_expected"
	}
	var registry struct {
		Plugins map[string][]json.RawMessage `json:"plugins"`
	}
	// An id with no installation record is malformed, as the extension
	// inventory treats it, so it does not count as installed.
	if data, err := read(filepath.Join(dir, "plugins", "installed_plugins.json")); err == nil && json.Unmarshal(data, &registry) == nil {
		for _, id := range expected {
			if len(registry.Plugins[id]) > 0 {
				return "present"
			}
		}
	}
	return "missing"
}

func (r *claudePolicyRules) merge(next claudePolicyRules) {
	if next.SourcesBehavior != "" {
		r.SourcesBehavior = next.SourcesBehavior
	}
	if next.DisableHooks != nil {
		r.DisableHooks = next.DisableHooks
	}
	if next.PluginOnly != nil {
		r.PluginOnly = next.PluginOnly
	}
	if next.HooksOnly != nil {
		r.HooksOnly = next.HooksOnly
	}
	if next.MCPOnly != nil {
		r.MCPOnly = next.MCPOnly
	}
	if r.Allowed == nil {
		r.Allowed = next.Allowed
	} else {
		r.Allowed = append(r.Allowed, next.Allowed...)
	}
	r.Denied = append(r.Denied, next.Denied...)
	r.Permissions.Deny = append(r.Permissions.Deny, next.Permissions.Deny...)
	if r.Markets == nil {
		r.Markets = next.Markets
	} else {
		r.Markets = append(r.Markets, next.Markets...)
	}
	r.ManagedApproval = r.ManagedApproval || next.ManagedApproval
	for id, enabled := range next.EnabledPlugins {
		if r.EnabledPlugins == nil {
			r.EnabledPlugins = map[string]bool{}
		}
		r.EnabledPlugins[id] = r.EnabledPlugins[id] || enabled
	}
}

func readClaudePolicyFile(data []byte, goos string) ([]string, claudePolicyRules, error) {
	var fields map[string]skippedPolicyValue
	var rules claudePolicyRules
	if err := json.Unmarshal(data, &fields); err != nil || fields == nil {
		return nil, rules, errors.New("invalid managed settings object")
	}
	keys := []string{}
	for key := range fields {
		switch key {
		case orgHooks, orgMCP, orgDeny, orgMarket, "allowedMcpServers", "permissions",
			"env", "hooks", "availableModels", "model", "blockedMarketplaces",
			"enabledPlugins", "managedSourcesBehavior", "disableAllHooks",
			"allowManagedPermissionRulesOnly", "strictPluginOnlyCustomization",
			"managedMcpServers":
		default:
			key = "other"
		}
		keys = append(keys, key)
	}
	sort.Strings(keys)
	err := json.Unmarshal(data, &rules)
	rules.Permissions.Deny = preloopToolDenials(rules.Permissions.Deny)
	if _, ok := fields["hooks"]; ok {
		rules.ManagedApproval, _ = managedInventoryHookPresent(data, goos)
	}
	if _, ok := fields["enabledPlugins"]; ok {
		// Only boolean entries enable a plugin; other shapes are ignored.
		var plugins struct {
			Enabled map[string]json.RawMessage `json:"enabledPlugins"`
		}
		if json.Unmarshal(data, &plugins) == nil {
			for _, id := range preloopOrgPluginIDs {
				if string(plugins.Enabled[id]) == "true" {
					if rules.EnabledPlugins == nil {
						rules.EnabledPlugins = map[string]bool{}
					}
					rules.EnabledPlugins[id] = true
				}
			}
		}
	}
	return slices.Compact(keys), rules, err
}

func truePolicyFlag(flag *bool) bool { return flag != nil && *flag }

func (r *claudePolicyRules) mcpDecision(name string, server MCPDef) claudeMCPDecision {
	denied, unknown := matchClaudeMCPSelectors(r.Denied, name, server, false)
	result := claudeMCPDecision{denied: denied, unknown: unknown}
	if truePolicyFlag(r.MCPOnly) && r.Allowed != nil {
		allowed, unknown := matchClaudeMCPSelectors(r.Allowed, name, server, true)
		result.unlisted = !allowed && !unknown
		result.unknown = result.unknown || unknown
	}
	return result
}

func (p *claudeOrgPolicy) excludesLocalMCP(name string, server MCPDef) bool {
	d := p.effective.mcpDecision(name, server)
	return d.denied || d.unlisted || slices.Contains(p.effective.PluginOnly, "mcp")
}

// Multiple projects can declare the same server name with different targets.
func (p *claudeOrgPolicy) observeMCP(name string, server MCPDef) {
	d := p.effective.mcpDecision(name, server)
	p.fileIncomplete = p.fileIncomplete || d.unknown
	if name == "preloop" || inventoryClassifyRoute(name, server, true).Managed > 0 {
		p.observedPreloop = true
		p.preloopMCP.denied = p.preloopMCP.denied || d.denied
		p.preloopMCP.unlisted = p.preloopMCP.unlisted || d.unlisted
	}
}

func (p *claudeOrgPolicy) summarize() {
	p.Blocks = []string{}
	r := &p.effective
	result := p.preloopMCP
	if !p.observedPreloop {
		result = r.mcpDecision("preloop", MCPDef{})
	}
	p.Incomplete = p.fileIncomplete || result.unknown
	if truePolicyFlag(r.HooksOnly) && !r.ManagedApproval {
		p.Blocks = append(p.Blocks, orgHooks)
	}
	if truePolicyFlag(r.DisableHooks) || (p.userDisablesHooks && !r.ManagedApproval) {
		p.Blocks = append(p.Blocks, orgDisableHooks)
	}
	if slices.Contains(r.PluginOnly, "hooks") && !r.ManagedApproval {
		p.Blocks = append(p.Blocks, orgPluginHooks)
	}
	if slices.Contains(r.PluginOnly, "mcp") {
		p.Blocks = append(p.Blocks, orgPluginMCP)
	}
	if result.unlisted {
		p.Blocks = append(p.Blocks, orgMCP)
	}
	if result.denied {
		p.Blocks = append(p.Blocks, orgDeny)
	}
	if len(r.Permissions.Deny) > 0 {
		p.Blocks = append(p.Blocks, orgTools)
	}
	if r.Markets != nil && !slices.ContainsFunc(r.Markets, claudeMarketplace.admitsPreloop) {
		p.Blocks = append(p.Blocks, orgMarket)
	}
}

var mcpToolDenyPattern = regexp.MustCompile(`^mcp__([a-zA-Z0-9*_-]+?)(?:__([a-zA-Z0-9*_-]+))?$`)

func preloopToolDenials(rules []string) []string {
	var matches []string
	for _, rule := range rules {
		match := mcpToolDenyPattern.FindStringSubmatch(rule)
		if rule == "*" || (len(match) > 0 && len(rule) <= 128 && globMatch(match[1], "preloop")) {
			matches = append(matches, rule)
		}
	}
	return matches
}

func currentClaudeOrgPolicy(agent AgentConfig, routeBase string) *claudeOrgPolicy {
	home, err := os.UserHomeDir()
	if err != nil {
		return &claudeOrgPolicy{CachedKeys: []string{}, Blocks: []string{}, Incomplete: true, remoteUnreadable: true}
	}
	p := inspectClaudeOrgPolicy(home, inventoryProbes, claudeManagedSettingsPath())
	for name, server := range agent.MCPServers {
		p.observeMCP(name, server)
	}
	if routeBase != "" {
		p.observeMCP("preloop", MCPDef{URL: strings.TrimRight(routeBase, "/") + "/mcp/v1"})
	}
	p.summarize()
	return p
}

// Use the profile collector's confined reader even in a single-user scan.
// System paths are opened independently of the selected user's profile.
func inspectClaudeOrgPolicy(home string, deps inventoryProbeDependencies, managedPath string) *claudeOrgPolicy {
	p := &claudeOrgPolicy{CachedKeys: []string{}, Blocks: []string{}}
	dir := filepath.Join(home, ".claude")
	read := deps.ReadFile
	// For --all-users the reader is already anchored to that profile. Never
	// follow its .claude symlink or consult the scanning user's environment.
	if !deps.ProfileOnly {
		rootDir := home
		if override := os.Getenv("CLAUDE_CONFIG_DIR"); override != "" {
			dir = override
			rootDir = dir
		}
		root, err := os.OpenRoot(rootDir)
		if err == nil {
			defer root.Close()
			read = profileInventoryDependencies(deps, root, rootDir).ReadFile
		} else {
			read = func(string) ([]byte, error) { return nil, err }
		}
	}
	cache, err := read(filepath.Join(dir, "remote-settings.json"))
	var remote, local claudePolicyRules
	if err == nil {
		p.CachedKeys, remote, err = readClaudePolicyFile(cache, deps.GOOS)
	}
	if err != nil && !os.IsNotExist(err) {
		p.Incomplete = true
		p.remoteUnreadable = true
		if p.CachedKeys == nil {
			p.CachedKeys = []string{}
		}
	}
	user := readClaudeUserPolicy(dir, read, !deps.ProfileOnly)
	p.providerSelected = user.thirdParty()
	p.Fetched = len(p.CachedKeys) > 0 && !p.remoteUnreadable && !p.providerSelected && (user.Env.BaseURL == "" || user.Env.BaseURL == "https://api.anthropic.com")
	if managedPath != "" {
		local = p.readDeviceRules(managedPath, deps.GOOS)
	}
	p.effective = local
	if p.Fetched {
		p.effective = remote
		if remote.SourcesBehavior == "merge" {
			if remote.DisableHooks == nil {
				p.effective.DisableHooks = local.DisableHooks
			}
			if remote.PluginOnly == nil {
				p.effective.PluginOnly = local.PluginOnly
			}
			if remote.HooksOnly == nil {
				p.effective.HooksOnly = local.HooksOnly
			}
			p.effective.ManagedApproval = remote.ManagedApproval || local.ManagedApproval
			p.effective.Permissions.Deny = append(remote.Permissions.Deny, local.Permissions.Deny...)
			if remote.Markets == nil {
				p.effective.Markets = local.Markets
			}
		}
		// The MCP lock and denials span admin sources. The highest ranked
		// source with an explicit allowlist supplies the whole locked list.
		if truePolicyFlag(local.MCPOnly) {
			p.effective.MCPOnly = local.MCPOnly
		}
		if truePolicyFlag(p.effective.MCPOnly) && remote.Allowed == nil {
			p.effective.Allowed = local.Allowed
		}
		p.effective.Denied = append(remote.Denied, local.Denied...)
	}
	p.userDisablesHooks = p.effective.DisableHooks == nil && user.DisableHooks
	// A cached remote enablement counts even when local routing stops its use:
	// the plugin is what the organization expects on this profile.
	expected := slices.Concat(remote.enabledPreloopPlugins(), local.enabledPreloopPlugins())
	p.OrgPlugin = orgPluginStatus(dir, read, expected)
	p.fileIncomplete = p.Incomplete
	p.summarize()
	return p
}

// A custom route in the user's environment disables remote policy. The same
// setting in a managed source does not participate in the eligibility check.
type claudeUserPolicy struct {
	DisableHooks bool `json:"disableAllHooks"`
	Env          struct {
		BaseURL      string `json:"ANTHROPIC_BASE_URL"`
		Bedrock      string `json:"CLAUDE_CODE_USE_BEDROCK"`
		Mantle       string `json:"CLAUDE_CODE_USE_MANTLE"`
		Vertex       string `json:"CLAUDE_CODE_USE_VERTEX"`
		Foundry      string `json:"CLAUDE_CODE_USE_FOUNDRY"`
		AnthropicAWS string `json:"CLAUDE_CODE_USE_ANTHROPIC_AWS"`
	}
}

func readClaudeUserPolicy(dir string, read func(string) ([]byte, error), currentUser bool) claudeUserPolicy {
	var user claudeUserPolicy
	for _, file := range []string{"settings.json", "settings.local.json"} {
		if data, err := read(filepath.Join(dir, file)); err == nil {
			_ = json.Unmarshal(data, &user)
		}
	}
	if currentUser {
		for key, dest := range map[string]*string{
			"ANTHROPIC_BASE_URL":            &user.Env.BaseURL,
			"CLAUDE_CODE_USE_BEDROCK":       &user.Env.Bedrock,
			"CLAUDE_CODE_USE_MANTLE":        &user.Env.Mantle,
			"CLAUDE_CODE_USE_VERTEX":        &user.Env.Vertex,
			"CLAUDE_CODE_USE_FOUNDRY":       &user.Env.Foundry,
			"CLAUDE_CODE_USE_ANTHROPIC_AWS": &user.Env.AnthropicAWS,
		} {
			if value, ok := os.LookupEnv(key); ok && value != "" {
				*dest = value
			}
		}
	}
	return user
}
func (p claudeUserPolicy) thirdParty() bool {
	for _, v := range []string{p.Env.Bedrock, p.Env.Mantle, p.Env.Vertex, p.Env.Foundry, p.Env.AnthropicAWS} {
		if v == "1" || strings.EqualFold(v, "true") || strings.EqualFold(v, "yes") {
			return true
		}
	}
	return false
}

func (p *claudeOrgPolicy) readDeviceRules(managedPath, goos string) claudePolicyRules {
	var local claudePolicyRules
	paths := []string{managedPath}
	dropins := filepath.Join(filepath.Dir(managedPath), "managed-settings.d")
	entries, err := os.ReadDir(dropins)
	if err != nil && !os.IsNotExist(err) {
		p.Incomplete = true
	}
	for _, entry := range entries {
		if !entry.IsDir() && !strings.HasPrefix(entry.Name(), ".") && strings.HasSuffix(entry.Name(), ".json") {
			paths = append(paths, filepath.Join(dropins, entry.Name()))
		}
	}
	for _, path := range paths {
		absolute, err := filepath.Abs(path)
		if err != nil {
			p.Incomplete = true
			continue
		}
		data, err := readManagedInventoryConfig(absolute)
		if os.IsNotExist(err) {
			continue
		}
		if err != nil {
			p.Incomplete = true
			continue
		}
		keys, rules, err := readClaudePolicyFile(data, goos)
		if err != nil {
			p.Incomplete = true
			continue
		}
		p.ManagedKeys = append(p.ManagedKeys, keys...)
		local.merge(rules)
	}
	sort.Strings(p.ManagedKeys)
	p.ManagedKeys = slices.Compact(p.ManagedKeys)
	return local
}

// claudeOrgPolicySchema is the evidence schema a policy summary requires:
// schema 6 introduced the summary and schema 7 its org_plugin status.
func claudeOrgPolicySchema(p *claudeOrgPolicy) int {
	switch {
	case p == nil:
		return 0
	case p.OrgPlugin != "":
		return 7
	}
	return 6
}

func (p *claudeOrgPolicy) remotePolicyPossible() bool {
	return p != nil && !p.providerSelected && (len(p.CachedKeys) > 0 || p.remoteUnreadable)
}

func (s *enrollmentPlanState) writeOrgPolicyReview(w io.Writer) {
	routeURL := ""
	if s.mcp.ManagedModelAlias != "" {
		routeURL = s.baseURL
	}
	s.orgPolicy.writeReview(w, routeURL)
}

func (p *claudeOrgPolicy) writeReview(w io.Writer, routeURL string) {
	if p == nil {
		return
	}
	if routeURL == "" {
		switch {
		case p.Fetched:
			fmt.Fprintln(w, "Claude organization policy: remote managed settings cached.")
		case len(p.CachedKeys) > 0 && !p.remoteUnreadable:
			fmt.Fprintln(w, "Claude organization policy: remote settings cached; local routing disables their use.")
		case len(p.ManagedKeys) > 0:
			fmt.Fprintln(w, "Claude organization policy: device-managed settings present.")
		}
	}
	if p.Incomplete {
		fmt.Fprintln(w, "Claude organization policy could not be fully inspected. Check Claude Code /status.")
	}
	if routeURL != "" && p.remotePolicyPossible() {
		fmt.Fprintln(w, orgRouteWarning)
		fmt.Fprintln(w, "Ask your Claude admin to review this JSON in organization Managed settings. Preserve existing entries; introducing an MCP allowlist restricts other servers.")
		fmt.Fprintln(w, orgRouteJSON)
		fmt.Fprintln(w, orgRouteGuide, "·", "https://claude.ai/admin-settings/claude-code")
		if instance := inventoryHTTPURL(routeURL); instance != nil {
			fmt.Fprintf(w, "On Preloop instances with Settings > Claude organization, generate the managed settings at %s://%s/console/settings/claude-organization.\n", instance.Scheme, instance.Host)
		}
	}
	for _, block := range p.Blocks {
		switch block {
		case orgDisableHooks:
			fmt.Fprintln(w, `disableAllHooks: Preloop approvals cannot run. In the settings source disabling hooks, set {"disableAllHooks":false}.`)
		case orgPluginHooks:
			fmt.Fprintln(w, "strictPluginOnlyCustomization: local approval hooks cannot run. Add the hooks to managed settings:", orgHookFix())
		case orgPluginMCP:
			retained := []string{}
			for _, surface := range []string{"skills", "agents", "hooks"} {
				if slices.Contains(p.effective.PluginOnly, surface) {
					retained = append(retained, surface)
				}
			}
			fix, _ := json.Marshal(map[string][]string{"strictPluginOnlyCustomization": retained})
			fmt.Fprintf(w, "strictPluginOnlyCustomization: local MCP servers cannot load. To allow local MCP while preserving the other locked surfaces, use %s\n", fix)
		case orgHooks:
			fmt.Fprintln(w, "allowManagedHooksOnly: user-installed Preloop approvals will not run. Merge these hooks into managed settings (use the installed CLI path on each device):")
			fmt.Fprintln(w, orgHookFix())
		case orgMCP:
			fmt.Fprintln(w, "allowManagedMcpServersOnly: the Preloop MCP server is excluded. Add this entry to a name-based managed allowlist:", orgAllowFix)
			if slices.ContainsFunc(p.effective.Allowed, func(s claudeMCPSelector) bool { return s.URL != "" }) {
				fmt.Fprintln(w, `For a URL-based allowlist, add {"serverUrl":"https://<preloop-host>/mcp/v1"} using your gateway host.`)
			}
			if slices.ContainsFunc(p.effective.Allowed, func(s claudeMCPSelector) bool { return len(s.Command) > 0 }) {
				fmt.Fprintln(w, `For a command-based allowlist and a stdio server, add {"serverCommand":["<executable>","<argument>"]} using its exact command and arguments.`)
			}
		case orgDeny:
			fmt.Fprintln(w, `deniedMcpServers: the Preloop MCP server is denied. Remove the matching serverUrl, serverCommand or {"serverName":"preloop"} entry from deniedMcpServers and add the allowlist entry:`, orgAllowFix)
		case orgTools:
			denials, _ := json.Marshal(p.effective.Permissions.Deny)
			fmt.Fprintf(w, "permissions.deny: matching Preloop MCP tools are denied. Remove the matching entries from permissions.deny: %s\n", denials)
		case orgMarket:
			fmt.Fprintln(w, "strictKnownMarketplaces: the Preloop plugin marketplace is blocked. Add this source to the existing list:", orgMarketFix)
		}
	}
}

func orgHookFix() string {
	exe := "/opt/preloop/bin/preloop"
	if runtime.GOOS == "windows" {
		exe = `C:\Program Files\Preloop\preloop.exe`
	}
	command, shell, _ := managedClaudeHookInvocation(runtime.GOOS, exe)
	hooks := managedSettings{Hooks: map[string][]managedHookGroup{"PreToolUse": {{Matcher: "*", Hooks: []managedHook{{Type: "command", Command: command, Timeout: 300, Shell: shell}}}}}}
	session := strings.Replace(command, " agents permission-hook --", " agents permission-hook session --", 1)
	for _, event := range sessionHookEvents {
		hooks.Hooks[event] = []managedHookGroup{{Hooks: []managedHook{{Type: "command", Command: session, Timeout: sessionHookTimeoutSeconds, Shell: shell}}}}
	}
	data, _ := json.Marshal(hooks)
	return string(data)
}

func (s *enrollmentPlanState) needsOrgRouteChoice() bool {
	return s != nil && s.mcp.ManagedModelAlias != "" && s.orgPolicy.remotePolicyPossible() && !s.opts.AcceptClaudePolicyLoss
}

func (s *enrollmentPlanState) confirmOrgRoute(input *bufio.Reader, w io.Writer, interactive bool) error {
	if !s.needsOrgRouteChoice() {
		return nil
	}
	if interactive {
		answer, err := promptForTextInput(input, w, "Route this device through Preloop and stop applying remote Claude organization policy? [y/N]: ")
		if err == nil && (strings.EqualFold(strings.TrimSpace(answer), "y") || strings.EqualFold(strings.TrimSpace(answer), "yes")) {
			s.opts.AcceptClaudePolicyLoss = true
			return nil
		}
	}
	return fmt.Errorf("Claude model routing requires explicit consent; use --no-model-routing to keep the organization route or --%s to accept the policy loss", orgPolicyFlag)
}

// claudeOrganizationRoutes reads only the managed route. An unrelated provider
// or a different instance must never be treated as this organization's route.
func claudeOrganizationRoutes(home, baseURL string) bool {
	dir := claudeStatusDir(home)
	data, err := os.ReadFile(filepath.Join(dir, "remote-settings.json"))
	var remote claudeUserPolicy
	if err != nil || json.Unmarshal(data, &remote) != nil || remote.thirdParty() {
		return false
	}
	base := strings.TrimRight(baseURL, "/")
	user := readClaudeUserPolicy(dir, os.ReadFile, true)
	local := strings.TrimRight(user.Env.BaseURL, "/")
	if user.thirdParty() || (local != "" && local != "https://api.anthropic.com" && local != base+"/anthropic") {
		return false
	}
	return base != "" && strings.TrimRight(remote.Env.BaseURL, "/") == base+"/anthropic"
}
