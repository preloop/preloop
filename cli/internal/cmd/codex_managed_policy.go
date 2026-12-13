package cmd

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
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

	effective  map[string]any
	errorCodes []string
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
			paths.Plists = []string{"/Library/Managed Preferences/com.openai.codex.plist"}
			if login != "" && !strings.ContainsAny(login, `/\`) && login != "." && login != ".." {
				paths.Plists = append(paths.Plists, filepath.Join("/Library/Managed Preferences", login, "com.openai.codex.plist"))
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

// inspectCodexManagedPolicy reads the allowlisted managed files, computes the
// effective requirements in the documented order (system, legacy, MDM) and
// summarizes them. enrolledHost is the Preloop host this device is enrolled
// with, or "" when unknown. It never executes a program and never writes.
func inspectCodexManagedPolicy(read func(string) ([]byte, error), paths codexPolicyPaths, enrolledHost string) *codexManagedPolicy {
	p := &codexManagedPolicy{Sources: []string{}, Keys: []string{}, Blocks: []string{}, Provider: "none", Cloud: codexCloudNotInspected, effective: map[string]any{}}
	layers := []map[string]any{p.tomlSource(read, paths.Requirements, codexSourceRequirements)}
	// System defaults are recorded as a source; they are not requirements.
	p.tomlSource(read, paths.Config, codexSourceConfig)
	if data := p.readSource(read, paths.Hooks); data != nil {
		if json.Valid(data) && strings.HasPrefix(strings.TrimSpace(string(data)), "{") {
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
				p.tomlLayer(decoded, codexSourceMDMConfig)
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

// codexPlistStrings extracts top-level string or data values from an XML
// property list using only the standard library. A binary property list is
// reported as an error and never as absence: the standard library cannot
// decode it and the collector does not run plutil or defaults.
func codexPlistStrings(data []byte, keys ...string) (map[string]string, error) {
	if bytes.HasPrefix(data, []byte("bplist")) {
		return nil, errors.New("binary property list is not supported")
	}
	decoder := xml.NewDecoder(bytes.NewReader(data))
	decoder.Strict = true
	result := map[string]string{}
	depth, key, sawDict := 0, "", false
	for {
		token, err := decoder.Token()
		if err == io.EOF {
			break
		}
		if err != nil {
			return nil, err
		}
		switch element := token.(type) {
		case xml.StartElement:
			depth++
			name := element.Name.Local
			if depth == 2 && name == "dict" {
				sawDict = true
			}
			// plist > dict > (key, value)*: only top-level entries count.
			if depth != 3 {
				continue
			}
			var text string
			if name == "key" || name == "string" || name == "data" {
				if err := decoder.DecodeElement(&text, &element); err != nil {
					return nil, err
				}
				depth--
			}
			switch {
			case name == "key":
				key = text
			case (name == "string" || name == "data") && slices.Contains(keys, key):
				result[key] = text
				key = ""
			default:
				key = ""
			}
		case xml.EndElement:
			depth--
		}
	}
	if !sawDict {
		return nil, errors.New("property list has no top-level dictionary")
	}
	return result, nil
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
		providers, _ := codexTable(r, "model_providers")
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
	for _, value := range table {
		headers, ok := value.(map[string]any)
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
	if identity, ok := codexTable(table, "identity"); ok {
		table = identity
	}
	command, hasCommand := table["command"]
	target, hasURL := table["url"]
	switch {
	case hasCommand && hasURL, !hasCommand && !hasURL:
		return codexMatchUnknown
	case hasCommand:
		if server.Command == "" {
			return codexMatchNo
		}
		return codexCommandMatch(command, server)
	}
	if server.URL == "" {
		return codexMatchNo
	}
	return codexValueMatch(target, server.URL)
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
		// Evaluate every matcher first: an unknown form must not be hidden
		// behind an executable or length mismatch on another device.
		results := make([]func(string) codexMatch, len(matchers))
		for i, arg := range matchers {
			arg := arg
			if codexValueMatch(arg, "") == codexMatchUnknown {
				return codexMatchUnknown
			}
			results[i] = func(actual string) codexMatch { return codexValueMatch(arg, actual) }
		}
		if executable != server.Command || len(matchers) != len(server.Args) {
			return codexMatchNo
		}
		for i, match := range results {
			if match(server.Args[i]) != codexMatchYes {
				return codexMatchNo
			}
		}
		return codexMatchYes
	}
	return codexMatchUnknown
}

// codexValueMatch evaluates a string (exact) or a single-key table matcher:
// exact, prefix or regex. A regex must match the whole value.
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
		if len(value) != 1 {
			return codexMatchUnknown
		}
		for kind, raw := range value {
			pattern, ok := raw.(string)
			if !ok {
				return codexMatchUnknown
			}
			switch kind {
			case "exact":
				return result(pattern == actual)
			case "prefix":
				return result(strings.HasPrefix(actual, pattern))
			case "regex":
				if len(pattern) > 1024 {
					return codexMatchUnknown
				}
				compiled, err := regexp.Compile(`^(?:` + pattern + `)$`)
				if err != nil {
					return codexMatchUnknown
				}
				return result(compiled.MatchString(actual))
			}
		}
	}
	return codexMatchUnknown
}

// excludesPlugin applies features.plugins and the marketplace restriction.
// source is the plugin's marketplace source from the user configuration.
func (p *codexManagedPolicy) excludesPlugin(source string) bool {
	if p == nil || p.pluginsOff() {
		// features.plugins is applied to every plugin where it is added.
		return false
	}
	if !p.marketplacesRestricted() {
		return false
	}
	if source == "" {
		p.fail("policy_unevaluated")
		return false
	}
	markets, _ := codexTable(p.effective, "marketplaces")
	entries, ok := markets["allowed_sources"].([]any)
	if !ok {
		if _, present := markets["allowed_sources"]; present {
			p.fail("policy_unevaluated")
			return false
		}
		return true
	}
	unknown := false
	for _, entry := range entries {
		allowed := ""
		switch value := entry.(type) {
		case string:
			allowed = value
		case map[string]any:
			for _, key := range []string{"source", "url", "repo"} {
				if text, ok := value[key].(string); ok {
					allowed = text
				}
			}
		}
		if allowed == "" {
			unknown = true
			continue
		}
		if codexMarketSource(allowed) == codexMarketSource(source) {
			return false
		}
	}
	if unknown {
		p.fail("policy_unevaluated")
		return false
	}
	return true
}

// codexMarketSource normalizes a Git or path source for comparison only.
func codexMarketSource(source string) string {
	source = strings.TrimSuffix(strings.TrimRight(strings.TrimSpace(source), "/"), ".git")
	for _, prefix := range []string{"https://", "git+https://", "ssh://git@", "git@"} {
		if strings.HasPrefix(source, prefix) {
			return strings.ToLower(strings.Replace(strings.TrimPrefix(source, prefix), ":", "/", 1))
		}
	}
	return source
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
