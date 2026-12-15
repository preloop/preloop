package cmd

import (
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"sort"
	"strings"

	toml "github.com/pelletier/go-toml/v2"
)

// codexManagedPolicy is the administrator's side of a Codex install: which
// managed layers exist on the device and which extensions they stop from
// loading. Only fixed vocabulary crosses the device; values, URLs, header
// values, hook commands and rule text are never stored.
//
// The workspace (cloud) requirements layer is not readable on the device, so
// Cloud is always "not_inspected" and a block id only asserts what a readable
// layer proves. An absent block never proves the extension loads.
type codexManagedPolicy struct {
	Sources    []string `json:"sources"`
	Keys       []string `json:"keys"`
	Blocks     []string `json:"blocks"`
	Provider   string   `json:"provider"`
	Cloud      string   `json:"cloud"`
	Incomplete bool     `json:"incomplete,omitempty"`

	effective    map[string]any
	defaults     map[string]any
	managedHooks json.RawMessage
	systemPath   string
	errorCodes   []string
}

const (
	codexCloudNotInspected = "not_inspected"

	codexSourceRequirements = "system_requirements"
	codexSourceConfig       = "system_config"
	codexSourceHooks        = "system_hooks"
	codexSourceLegacy       = "legacy_managed_config"
	codexSourceMDMReqs      = "mdm_requirements"
	codexSourceMDMConfig    = "mdm_config"

	codexBlockMCP       = "mcp_servers.allowlist"
	codexBlockHooksOnly = "allow_managed_hooks_only"
	codexBlockHooksOff  = "features.hooks_off"
	codexBlockPlugins   = "features.plugins_off"
	codexBlockMarkets   = "marketplaces.restricted"
	codexBlockProvider  = "model_provider.enforced"

	codexPreloopWorkspaceHeader = "x-preloop-chatgpt-workspace"
)

// codexPolicyKeys is the complete set of key names a report may carry.
var codexPolicyKeys = []string{
	"model_provider", "model_providers", "mcp_servers", "plugins", "marketplaces",
	"allow_managed_hooks_only", "features.hooks", "features.plugins", "hooks",
	"otel", "rules", "allowed_approval_policies", "allowed_sandbox_modes",
	"config_server",
}

// codexPolicyPaths is the allowlist of absolute files the collector may read.
type codexPolicyPaths struct {
	Requirements string
	Config       string
	Hooks        string
	Legacy       string
	Plists       []string
}

// codexManagedPolicyPaths returns the documented locations for an OS. login is
// the profile's login name, used for the per-user managed preferences file.
func codexManagedPolicyPaths(goos, home, login string) codexPolicyPaths {
	switch goos {
	case "windows":
		base := os.Getenv("ProgramData")
		if base == "" {
			base = `C:\ProgramData`
		}
		dir := filepath.Join(base, "OpenAI", "Codex")
		return codexPolicyPaths{
			Requirements: filepath.Join(dir, "requirements.toml"),
			Config:       filepath.Join(dir, "config.toml"),
			Hooks:        filepath.Join(dir, "hooks.json"),
			Legacy:       filepath.Join(home, ".codex", "managed_config.toml"),
		}
	case "darwin", "linux":
		paths := codexPolicyPaths{
			Requirements: "/etc/codex/requirements.toml",
			Config:       "/etc/codex/config.toml",
			Hooks:        "/etc/codex/hooks.json",
			Legacy:       "/etc/codex/managed_config.toml",
		}
		if goos == "darwin" {
			// macOS exposes /etc through a system symlink. Start at its fixed
			// physical path so the confined reader follows no symlinks.
			paths.Requirements = "/private" + paths.Requirements
			paths.Config = "/private" + paths.Config
			paths.Hooks = "/private" + paths.Hooks
			paths.Legacy = "/private" + paths.Legacy
			paths.Plists = []string{"/Library/Managed Preferences/com.openai.codex.plist"}
			if validCodexLogin(login) {
				paths.Plists = append(paths.Plists, path.Join("/Library/Managed Preferences", login, "com.openai.codex.plist"))
			}
		}
		return paths
	}
	return codexPolicyPaths{}
}

// under re-roots every path below a fixture directory. Tests only.
func (p codexPolicyPaths) under(root string) codexPolicyPaths {
	join := func(path string) string {
		if path == "" {
			return ""
		}
		return filepath.Join(root, strings.TrimPrefix(filepath.ToSlash(path), "/"))
	}
	out := codexPolicyPaths{Requirements: join(p.Requirements), Config: join(p.Config), Hooks: join(p.Hooks), Legacy: join(p.Legacy)}
	for _, plist := range p.Plists {
		out.Plists = append(out.Plists, join(plist))
	}
	return out
}

func (p *codexManagedPolicy) fail(code string) {
	p.Incomplete = true
	if !slices.Contains(p.errorCodes, code) {
		p.errorCodes = append(p.errorCodes, code)
	}
}

// readSource returns nil for a missing file, which proves absence for that
// source only. Any other failure marks the policy incomplete.
func (p *codexManagedPolicy) readSource(read func(string) ([]byte, error), path string) []byte {
	if path == "" {
		return nil
	}
	if !filepath.IsAbs(path) || strings.HasPrefix(filepath.VolumeName(path), `\\`) {
		p.fail("unavailable")
		return nil
	}
	data, err := read(path)
	switch {
	case err == nil:
		if len(data) > inventoryConfigLimit {
			p.fail("parse_failed")
			return nil
		}
		return data
	case errors.Is(err, os.ErrNotExist):
		return nil
	case errors.Is(err, os.ErrPermission):
		p.fail("permission_denied")
	default:
		// Includes a symlink or a non-regular file in any path component.
		p.fail("unavailable")
	}
	return nil
}

func (p *codexManagedPolicy) tomlSource(read func(string) ([]byte, error), path, source string) map[string]any {
	data := p.readSource(read, path)
	if data == nil {
		return nil
	}
	return p.tomlLayer(data, source)
}

func (p *codexManagedPolicy) tomlLayer(data []byte, source string) map[string]any {
	doc := map[string]any{}
	if err := toml.Unmarshal(data, &doc); err != nil {
		p.fail("parse_failed")
		return nil
	}
	if !slices.Contains(p.Sources, source) {
		p.Sources = append(p.Sources, source)
	}
	return doc
}

func validCodexLogin(login string) bool {
	return login != "" && login != "." && login != ".." && !strings.ContainsAny(login, "/\\:\x00")
}

// Offline inventory uses the login supplied by the session and avoids
// account-service lookups, which can resolve network accounts.
func codexSessionLogin() string {
	for _, key := range []string{"LOGNAME", "USER"} {
		if login := os.Getenv(key); validCodexLogin(login) {
			return login
		}
	}
	return ""
}

// Authenticated discovery can use the platform's account record, just as
// the ordinary device report does.
func codexCurrentLogin() string {
	if deviceProbes.Username != nil {
		if name, err := deviceProbes.Username(); err == nil && validCodexLogin(name) {
			return name
		}
	}
	return codexSessionLogin()
}

// inspectCodexPolicy uses the profile's managed preferences and machine policy.
func (deps inventoryProbeDependencies) inspectCodexPolicy(home string) *codexManagedPolicy {
	goos := deps.GOOS
	if goos == "" {
		goos = runtime.GOOS
	}
	login := ""
	if goos == "darwin" && deps.CodexLogin != nil {
		login = deps.CodexLogin()
	}
	loginKnown := validCodexLogin(login)
	if !loginKnown {
		login = filepath.Base(home)
	}
	paths := codexManagedPolicyPaths(goos, home, login)
	if deps.CodexPaths != nil {
		paths = deps.CodexPaths(home, login)
	}
	policy := inspectCodexManagedPolicy(readManagedInventoryConfig, paths, deps.PreloopHost)
	if goos == "darwin" && !loginKnown && len(paths.Plists) > 0 {
		// The conventional home basename can find a plist, but it does not
		// establish that the inspected per-user preference path is correct.
		policy.fail("unavailable")
	}
	return policy
}

func codexPreloopHost(baseURL string) string {
	parsed, err := url.Parse(baseURL)
	if err != nil {
		return ""
	}
	return parsed.Hostname()
}

// inspectCodexManagedPolicy reads the allowlisted managed files, computes the
// effective requirements in the documented order (system, legacy, MDM) and
// summarizes them. enrolledHost is the Preloop host this device is enrolled
// with, or "" when unknown. It never executes a program and never writes.
func inspectCodexManagedPolicy(read func(string) ([]byte, error), paths codexPolicyPaths, enrolledHost string) *codexManagedPolicy {
	p := &codexManagedPolicy{Sources: []string{}, Keys: []string{}, Blocks: []string{}, Provider: "none", Cloud: codexCloudNotInspected, effective: map[string]any{}, defaults: map[string]any{}, systemPath: paths.Requirements}
	layers := []map[string]any{p.tomlSource(read, paths.Requirements, codexSourceRequirements)}
	// System defaults are recorded as a source; they are not requirements.
	codexMergeLayer(p.defaults, p.tomlSource(read, paths.Config, codexSourceConfig))
	if data := p.readSource(read, paths.Hooks); data != nil {
		var doc map[string]json.RawMessage
		if json.Unmarshal(data, &doc) == nil && doc != nil {
			p.managedHooks = doc["hooks"]
			if p.managedHooks == nil {
				p.managedHooks = data
			}
			p.Sources = append(p.Sources, codexSourceHooks)
		} else {
			p.fail("parse_failed")
		}
	}
	// The cloud bundle sits here in the vendor order and is not inspected.
	layers = append(layers, p.tomlSource(read, paths.Legacy, codexSourceLegacy))
	for _, plist := range paths.Plists {
		data := p.readSource(read, plist)
		if data == nil {
			continue
		}
		values, err := codexPlistStrings(data, "requirements_toml_base64", "config_toml_base64")
		if err != nil {
			p.fail("parse_failed")
			continue
		}
		if encoded, ok := values["requirements_toml_base64"]; ok {
			if decoded, ok := codexBase64(encoded); ok {
				layers = append(layers, p.tomlLayer(decoded, codexSourceMDMReqs))
			} else {
				p.fail("parse_failed")
			}
		}
		if encoded, ok := values["config_toml_base64"]; ok {
			if decoded, ok := codexBase64(encoded); ok {
				codexMergeLayer(p.defaults, p.tomlLayer(decoded, codexSourceMDMConfig))
			} else {
				p.fail("parse_failed")
			}
		}
	}
	for _, layer := range layers {
		codexMergeLayer(p.effective, layer)
	}
	p.summarize(enrolledHost)
	return p
}

// codexManagedPolicySchema is the evidence schema a report needs to carry p.
func codexManagedPolicySchema(p *codexManagedPolicy) int {
	if p == nil {
		return 0
	}
	return 8
}

func codexBase64(value string) ([]byte, bool) {
	compact := strings.Join(strings.Fields(value), "")
	decoded, err := base64.StdEncoding.DecodeString(compact)
	if err != nil {
		decoded, err = base64.RawStdEncoding.DecodeString(compact)
	}
	return decoded, err == nil
}

// codexMergeLayer applies a higher layer: tables merge by key, scalars and
// lists are replaced.
func codexMergeLayer(dst, src map[string]any) {
	for key, value := range src {
		upper, upperOK := value.(map[string]any)
		lower, lowerOK := dst[key].(map[string]any)
		if upperOK && lowerOK {
			codexMergeLayer(lower, upper)
			continue
		}
		if upperOK {
			copied := map[string]any{}
			codexMergeLayer(copied, upper)
			dst[key] = copied
			continue
		}
		dst[key] = value
	}
}

func codexTable(doc map[string]any, key string) (map[string]any, bool) {
	table, ok := doc[key].(map[string]any)
	return table, ok
}

func (p *codexManagedPolicy) summarize(enrolledHost string) {
	r := p.effective
	features, _ := codexTable(r, "features")
	set := map[string]bool{}
	for key := range r {
		set[key] = true
	}
	for key := range features {
		set["features."+key] = true
	}
	p.Keys = []string{}
	for _, key := range codexPolicyKeys {
		if set[key] {
			p.Keys = append(p.Keys, key)
		}
	}
	p.Blocks = []string{}
	if _, ok := codexTable(r, "mcp_servers"); ok {
		p.Blocks = append(p.Blocks, codexBlockMCP)
	}
	if p.managedHooksOnly() {
		p.Blocks = append(p.Blocks, codexBlockHooksOnly)
	}
	if p.hooksOff() {
		p.Blocks = append(p.Blocks, codexBlockHooksOff)
	}
	if p.pluginsOff() {
		p.Blocks = append(p.Blocks, codexBlockPlugins)
	}
	if p.marketplacesRestricted() {
		p.Blocks = append(p.Blocks, codexBlockMarkets)
	}
	p.Provider = "none"
	if id, ok := r["model_provider"].(string); ok && id != "" {
		p.Blocks = append(p.Blocks, codexBlockProvider)
		p.Provider = "other"
		providers := map[string]any{}
		defaults, _ := codexTable(p.defaults, "model_providers")
		required, _ := codexTable(r, "model_providers")
		codexMergeLayer(providers, defaults)
		codexMergeLayer(providers, required)
		if table, ok := codexTable(providers, id); ok && codexProviderIsPreloop(table, enrolledHost) {
			p.Provider = "preloop"
		}
	}
}

func codexProviderIsPreloop(table map[string]any, enrolledHost string) bool {
	if base, ok := table["base_url"].(string); ok && enrolledHost != "" {
		if parsed, err := url.Parse(base); err == nil && strings.EqualFold(parsed.Hostname(), enrolledHost) {
			return true
		}
	}
	// The header name alone identifies the route; its value is never read.
	for _, field := range []string{"http_headers", "env_http_headers"} {
		headers, ok := codexTable(table, field)
		if !ok {
			continue
		}
		for name := range headers {
			if strings.ToLower(name) == codexPreloopWorkspaceHeader {
				return true
			}
		}
	}
	return false
}

func (p *codexManagedPolicy) managedHooksOnly() bool {
	return p != nil && p.effective["allow_managed_hooks_only"] == true
}

func (p *codexManagedPolicy) feature(name string) (bool, bool) {
	if p == nil {
		return false, false
	}
	features, _ := codexTable(p.effective, "features")
	value, ok := features[name].(bool)
	return value, ok
}

func (p *codexManagedPolicy) hooksOff() bool {
	value, ok := p.feature("hooks")
	return ok && !value
}

func (p *codexManagedPolicy) pluginsOff() bool {
	value, ok := p.feature("plugins")
	return ok && !value
}

func (p *codexManagedPolicy) marketplacesRestricted() bool {
	if p == nil {
		return false
	}
	markets, _ := codexTable(p.effective, "marketplaces")
	return markets["restrict_to_allowed_sources"] == true
}

// excludesHook reports whether a readable layer stops a hook from loading.
// scope is the extension scope; "managed" hooks survive managed-hooks-only.
func (p *codexManagedPolicy) excludesHook(scope string) bool {
	return p.hooksOff() || (p.managedHooksOnly() && scope != "managed")
}

type codexMatch int

const (
	codexMatchYes codexMatch = iota
	codexMatchNo
	codexMatchUnknown
)

// excludesMCP applies the effective allowlist to a user or project server.
// A matcher the collector cannot evaluate marks the policy incomplete and
// leaves the server unmarked instead of guessing.
func (p *codexManagedPolicy) excludesMCP(name string, server MCPDef) bool {
	if p == nil {
		return false
	}
	allowed, ok := codexTable(p.effective, "mcp_servers")
	if !ok {
		return false
	}
	entry, listed := allowed[name]
	if !listed {
		return true
	}
	switch codexMCPIdentity(entry, server) {
	case codexMatchNo:
		return true
	case codexMatchUnknown:
		p.fail("policy_unevaluated")
	}
	return false
}

func codexMCPIdentity(entry any, server MCPDef) codexMatch {
	table, ok := entry.(map[string]any)
	if !ok {
		return codexMatchUnknown
	}
	identity, ok := codexTable(table, "identity")
	if !ok || len(identity) != 1 {
		return codexMatchUnknown
	}
	table = identity
	command, hasCommand := table["command"]
	target, hasURL := table["url"]
	switch {
	case hasCommand && hasURL, !hasCommand && !hasURL:
		return codexMatchUnknown
	case hasCommand:
		matched := codexCommandMatch(command, server)
		if server.Command == "" && matched == codexMatchYes {
			return codexMatchNo
		}
		return matched
	}
	matched := codexValueMatch(target, server.URL)
	if server.URL == "" && matched == codexMatchYes {
		return codexMatchNo
	}
	return matched
}

func codexCommandMatch(matcher any, server MCPDef) codexMatch {
	switch value := matcher.(type) {
	case string:
		if value == server.Command {
			return codexMatchYes
		}
		return codexMatchNo
	case map[string]any:
		executable, ok := value["executable"].(string)
		if !ok {
			return codexMatchUnknown
		}
		for key := range value {
			if key != "executable" && key != "args" {
				return codexMatchUnknown
			}
		}
		var matchers []any
		if raw, present := value["args"]; present {
			if matchers, ok = raw.([]any); !ok {
				return codexMatchUnknown
			}
		}
		// Still validate matcher syntax when the command or argument count
		// differs. An unsupported matcher makes the policy partial.
		matched := executable == server.Command && len(matchers) == len(server.Args)
		for i, matcher := range matchers {
			actual := ""
			if i < len(server.Args) {
				actual = server.Args[i]
			}
			switch codexValueMatch(matcher, actual) {
			case codexMatchUnknown:
				return codexMatchUnknown
			case codexMatchNo:
				matched = false
			}
		}
		if matched {
			return codexMatchYes
		}
		return codexMatchNo
	}
	return codexMatchUnknown
}

// codexValueMatch evaluates a string (exact) or a single-key table matcher:
// match with value for exact/prefix and expression for regex.
func codexValueMatch(matcher any, actual string) codexMatch {
	result := func(ok bool) codexMatch {
		if ok {
			return codexMatchYes
		}
		return codexMatchNo
	}
	switch value := matcher.(type) {
	case string:
		return result(value == actual)
	case map[string]any:
		kind, ok := value["match"].(string)
		if !ok || len(value) != 2 {
			return codexMatchUnknown
		}
		pattern, hasValue := value["value"].(string)
		switch kind {
		case "exact", "prefix":
			if !hasValue {
				return codexMatchUnknown
			}
			if kind == "exact" {
				return result(pattern == actual)
			}
			return result(strings.HasPrefix(actual, pattern))
		case "regex":
			expression, ok := value["expression"].(string)
			if !ok || len(expression) > 1024 {
				return codexMatchUnknown
			}
			compiled, err := regexp.Compile(`\A(?:` + expression + `)\z`)
			if err != nil {
				return codexMatchUnknown
			}
			return result(compiled.MatchString(actual))
		}
	}
	return codexMatchUnknown
}

type codexMarketplace struct {
	Source string `toml:"source"`
	Type   string `toml:"source_type"`
	Ref    string `toml:"ref"`
}

// excludesPlugin applies the readable plugin and marketplace requirements.
func (p *codexManagedPolicy) excludesPlugin(source codexMarketplace) bool {
	if p.pluginsOff() {
		return true
	}
	if !p.marketplacesRestricted() {
		return false
	}
	if source.Type == "" {
		switch {
		case filepath.IsAbs(source.Source):
			source.Type = "local"
		case codexGitRepository(source.Source) != "":
			source.Type = "git"
		}
	}
	if source.Source == "" || (source.Type != "git" && source.Type != "local") {
		p.fail("policy_unevaluated")
		return false
	}
	markets, _ := codexTable(p.effective, "marketplaces")
	entries, ok := codexTable(markets, "allowed_sources")
	if !ok && markets["allowed_sources"] != nil {
		p.fail("policy_unevaluated")
		return false
	}
	unknown := false
	for _, entry := range entries {
		switch codexMarketplaceMatch(entry, source) {
		case codexMatchYes:
			return false
		case codexMatchUnknown:
			unknown = true
		}
	}
	if unknown {
		p.fail("policy_unevaluated")
	}
	return !unknown
}

func codexMarketplaceMatch(entry any, source codexMarketplace) codexMatch {
	rule, _ := entry.(map[string]any)
	switch rule["source"] {
	case "git":
		raw, _ := rule["url"].(string)
		repository := codexGitRepository(raw)
		ref, hasRef := rule["ref"].(string)
		if repository == "" || (rule["ref"] != nil && !hasRef) {
			return codexMatchUnknown
		}
		if source.Type != "git" || (hasRef && ref != source.Ref) {
			return codexMatchNo
		}
		configured := codexGitRepository(source.Source)
		if configured == "" {
			return codexMatchUnknown
		}
		if repository == configured {
			return codexMatchYes
		}
	case "local":
		path, _ := rule["path"].(string)
		if !filepath.IsAbs(path) {
			return codexMatchUnknown
		}
		if source.Type == "local" {
			if !filepath.IsAbs(source.Source) {
				return codexMatchUnknown
			}
			if filepath.Clean(path) == filepath.Clean(source.Source) {
				return codexMatchYes
			}
		}
	case "host_pattern":
		pattern, _ := rule["host_pattern"].(string)
		if pattern == "" || len(pattern) > 1024 {
			return codexMatchUnknown
		}
		compiled, err := regexp.Compile(`\A(?:` + pattern + `)\z`)
		if err != nil {
			return codexMatchUnknown
		}
		if source.Type == "git" {
			host, _, ok := strings.Cut(codexGitRepository(source.Source), "/")
			if !ok {
				return codexMatchUnknown
			}
			if compiled.MatchString(host) {
				return codexMatchYes
			}
		}
	default:
		return codexMatchUnknown
	}
	return codexMatchNo
}

// Compare Git repository identities without changing case in the repository path.
func codexGitRepository(source string) string {
	source = strings.TrimPrefix(strings.TrimSpace(source), "git+")
	if hostPath, ok := strings.CutPrefix(source, "git@"); ok && !strings.Contains(source, "://") {
		host, path, ok := strings.Cut(hostPath, ":")
		if ok {
			source = "ssh://git@" + host + "/" + path
		}
	}
	parsed, err := url.Parse(source)
	if err != nil || parsed.Host == "" || parsed.RawQuery != "" || parsed.Fragment != "" {
		return ""
	}
	switch parsed.Scheme {
	case "https", "http", "ssh", "git":
	default:
		return ""
	}
	path := strings.TrimSuffix(strings.Trim(parsed.EscapedPath(), "/"), ".git")
	if path == "" {
		return ""
	}
	return strings.ToLower(parsed.Host) + "/" + path
}

var codexBlockWords = map[string]string{
	codexBlockMCP:       "MCP allowlist",
	codexBlockHooksOnly: "Managed hooks only",
	codexBlockHooksOff:  "Hooks off",
	codexBlockPlugins:   "Plugins off",
	codexBlockMarkets:   "Marketplaces restricted",
	codexBlockProvider:  "Model provider enforced",
}

// writeCodexManagedPolicy prints the local "Managed policy" block.
func writeCodexManagedPolicy(w io.Writer, p *codexManagedPolicy) {
	if p == nil {
		return
	}
	fmt.Fprintln(w, "  Managed policy")
	sources := "none found"
	if len(p.Sources) > 0 {
		sorted := slices.Clone(p.Sources)
		sort.Strings(sorted)
		sources = strings.Join(sorted, ", ")
	}
	fmt.Fprintf(w, "    Sources: %s\n", sources)
	words := []string{}
	for _, block := range p.Blocks {
		words = append(words, codexBlockWords[block])
	}
	if len(words) == 0 {
		words = []string{"none in the layers read"}
	}
	fmt.Fprintf(w, "    Blocks: %s\n", strings.Join(words, ", "))
	routed := map[string]string{"preloop": "yes", "other": "other provider", "none": "no"}[p.Provider]
	fmt.Fprintf(w, "    Routed through Preloop by policy: %s\n", routed)
	fmt.Fprintln(w, "    Workspace (cloud) policy is not inspected on the device")
	if p.Incomplete {
		fmt.Fprintln(w, "    Incomplete: a managed source could not be read or evaluated")
	}
}
