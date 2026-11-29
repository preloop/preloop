package cmd

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"io"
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
	Fetched          bool     `json:"fetched"`
	CachedKeys       []string `json:"cached_keys"`
	ManagedKeys      []string `json:"managed_keys,omitempty"`
	Blocks           []string `json:"blocks"`
	Incomplete       bool     `json:"incomplete,omitempty"`
	remoteUnreadable bool
	effective        claudePolicyRules
}

const (
	orgHooks        = "allowManagedHooksOnly"
	orgMCP          = "allowManagedMcpServersOnly"
	orgDeny         = "deniedMcpServers"
	orgTools        = "permissions.deny"
	orgMarket       = "strictKnownMarketplaces"
	orgRouteWarning = "Routing through Preloop on this device stops Claude Code from fetching and applying your organization's remote managed settings."
	orgRouteGuide   = "https://docs.preloop.ai/guide/clients/claude-code/#organization-managed-routing"
	orgRouteJSON    = `{"env":{"ANTHROPIC_BASE_URL":"https://<preloop-host>/anthropic"},"allowedMcpServers":[{"serverName":"preloop"}]}`
	orgAllowFix     = `{"allowedMcpServers":[{"serverName":"preloop"}]}`
	orgMarketFix    = `{"strictKnownMarketplaces":[{"source":"github","repo":"preloop/preloop"}]}`
	orgPolicyFlag   = "accept-claude-policy-loss"
	excludedByOrg   = "installed_but_not_loaded"
)

// Unknown settings can contain arbitrary keys or credentials. Skip the JSON
// value, including nested objects, without unmarshalling any of its contents.
type skippedPolicyValue struct{}

func (*skippedPolicyValue) UnmarshalJSON([]byte) error { return nil }

type claudeMCPSelector struct {
	Name string `json:"serverName"`
}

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
		return (m.Repo == "preloop/preloop" || m.Repo == "preloop/*") && m.Ref == "" && m.Path == ""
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
	HooksOnly   *bool               `json:"allowManagedHooksOnly"`
	MCPOnly     *bool               `json:"allowManagedMcpServersOnly"`
	Allowed     []claudeMCPSelector `json:"allowedMcpServers"`
	Denied      []claudeMCPSelector `json:"deniedMcpServers"`
	Permissions struct {
		Deny []string `json:"deny"`
	} `json:"permissions"`
	Markets         []claudeMarketplace `json:"strictKnownMarketplaces"`
	ManagedApproval bool                `json:"-"`
	SourcesBehavior string              `json:"managedSourcesBehavior"`
}

func (r *claudePolicyRules) merge(next claudePolicyRules) {
	if next.SourcesBehavior != "" {
		r.SourcesBehavior = next.SourcesBehavior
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
	return slices.Compact(keys), rules, err
}

func truePolicyFlag(flag *bool) bool { return flag != nil && *flag }

func (r claudePolicyRules) excludesMCP(name string) bool {
	if slices.Contains(r.Denied, claudeMCPSelector{Name: name}) {
		return true
	}
	if !truePolicyFlag(r.MCPOnly) || r.Allowed == nil {
		return false
	}
	// A URL or command selector could admit this server. Do not infer a
	// name-based exclusion from a selector we do not inspect.
	return !slices.Contains(r.Allowed, claudeMCPSelector{Name: name}) && !slices.Contains(r.Allowed, claudeMCPSelector{})
}

func (p *claudeOrgPolicy) summarize() {
	r := p.effective
	if truePolicyFlag(r.HooksOnly) && !r.ManagedApproval {
		p.Blocks = append(p.Blocks, orgHooks)
	}
	allowOnly := r
	allowOnly.Denied = nil
	if allowOnly.excludesMCP("preloop") {
		p.Blocks = append(p.Blocks, orgMCP)
	}
	if slices.Contains(r.Denied, claudeMCPSelector{Name: "preloop"}) {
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

func currentClaudeOrgPolicy() *claudeOrgPolicy {
	home, err := os.UserHomeDir()
	if err != nil {
		return &claudeOrgPolicy{CachedKeys: []string{}, Blocks: []string{}, Incomplete: true, remoteUnreadable: true}
	}
	return inspectClaudeOrgPolicy(home, inventoryProbes, claudeManagedSettingsPath())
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
	if len(p.CachedKeys) > 0 && !p.remoteUnreadable {
		p.Fetched = claudeRemoteEligible(dir, read, !deps.ProfileOnly)
	}
	if managedPath != "" {
		local = p.readDeviceRules(managedPath, deps.GOOS)
	}
	p.effective = local
	if p.Fetched {
		p.effective = remote
		if remote.SourcesBehavior == "merge" {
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
	p.summarize()
	return p
}

// A custom route in the user's environment disables remote policy. The same
// setting in a managed source does not participate in the eligibility check.
func claudeRemoteEligible(dir string, read func(string) ([]byte, error), currentUser bool) bool {
	var base string
	for _, file := range []string{"settings.json", "settings.local.json"} {
		data, err := read(filepath.Join(dir, file))
		if err != nil {
			continue
		}
		var route struct {
			Env struct {
				BaseURL string `json:"ANTHROPIC_BASE_URL"`
			}
		}
		if json.Unmarshal(data, &route) == nil && route.Env.BaseURL != "" {
			base = route.Env.BaseURL
		}
	}
	if currentUser && os.Getenv("ANTHROPIC_BASE_URL") != "" {
		base = os.Getenv("ANTHROPIC_BASE_URL")
	}
	return base == "" || base == "https://api.anthropic.com"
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

func (p *claudeOrgPolicy) remotePolicyPossible() bool {
	return p != nil && (len(p.CachedKeys) > 0 || p.remoteUnreadable)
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
		if instance := inventoryHTTPURL(routeURL); instance != nil {
			fmt.Fprintf(w, "Ask your admin to connect your Claude organization at %s://%s/console/settings/claude-organization.\n", instance.Scheme, instance.Host)
		}
		fmt.Fprintln(w, "For servers without that page, review this JSON in Claude organization Managed settings. Preserve existing entries; introducing an MCP allowlist restricts other servers.")
		fmt.Fprintln(w, orgRouteJSON)
		fmt.Fprintln(w, orgRouteGuide, "·", "https://claude.ai/admin-settings/claude-code")
	}
	for _, block := range p.Blocks {
		switch block {
		case orgHooks:
			fmt.Fprintln(w, "allowManagedHooksOnly: user-installed Preloop approvals will not run. Merge these hooks into managed settings (use the installed CLI path on each device):")
			fmt.Fprintln(w, orgHookFix())
		case orgMCP:
			fmt.Fprintln(w, "allowManagedMcpServersOnly: the Preloop MCP server is excluded. Add this entry to the managed allowlist:", orgAllowFix)
		case orgDeny:
			fmt.Fprintln(w, `deniedMcpServers: the Preloop MCP server is denied. Remove {"serverName":"preloop"} from deniedMcpServers and add the allowlist entry:`, orgAllowFix)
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
