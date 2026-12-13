package cmd

// Extension discovery has a deliberately narrow output type. Parsed files,
// command strings, source locations and project roots never enter the DTO.
// Extension text for review is gathered separately, by the content pass of a
// report, and never through this DTO (agents_extension_content.go).
import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strings"
	"unicode"
	"unicode/utf8"

	toml "github.com/pelletier/go-toml/v2"
	"gopkg.in/yaml.v3"
)

const inventoryExtensionLimit = 200
const inventoryExtensionDirectoryLimit = 256

type inventoryExtension struct {
	LoadState      string `json:"load_state,omitempty"`
	Kind           string `json:"kind"`
	ID             string `json:"id"`
	Version        string `json:"version,omitempty"`
	SourceKind     string `json:"source_kind"`
	SourceRefHash  string `json:"source_ref_hash,omitempty"`
	Scope          string `json:"scope"`
	ProjectRefHash string `json:"project_ref_hash,omitempty"`
	Enabled        string `json:"enabled"`
	ContentHash    string `json:"content_hash,omitempty"`
	HashStatus     string `json:"content_hash_status,omitempty"`
	Event          string `json:"event,omitempty"`
	Count          int    `json:"count,omitempty"`
	IDHashed       bool   `json:"id_hashed"`
	// PolicyID is the identifier an inventory report stores. Listings keep
	// the clear name in ID and do not print this field.
	PolicyID string                     `json:"-"`
	Details  *inventoryExtensionDetails `json:"details,omitempty"`
	Local    *extensionLocalDetail      `json:"-"`
	Bundled  []inventoryExtension       `json:"-"`
}

type extensionScan struct {
	orgPolicy    *claudeOrgPolicy
	codexPolicy  *codexManagedPolicy
	home, salt   string
	agent        string
	hookDetails  map[string][]extensionHookMatcher
	hookLocal    map[string][]string
	localDisplay bool
	// hashOnly is set when a hook resolves one definition to hash it: the
	// descriptive details (file lists, dates, front matter) are skipped,
	// since only the content hash is used.
	hashOnly bool
	// capture is set only by the content pass of a report; see
	// agents_extension_content.go. A plain scan reads no extension text.
	capture     *contentCapture
	hookContent map[string][]contentHookSource
	extensions  []inventoryExtension
	errors      map[string]bool
	// phase names the extension kind being collected. A failure inside a
	// phase leaves the other kinds' lists complete; a failure outside any
	// phase (registries, plugins, project roots) affects every kind.
	phase        string
	kindErrors   map[string]bool
	hookHashes   map[string][]string
	projectPaths map[string]string
	unscanned    map[string]string
	// want, when set, limits hashing to the one definition a runtime check
	// resolves; see agents_extension_runtime.go. Inventory scans leave it "".
	want string
	// marketEntries holds each installed plugin's marketplace listing, keyed
	// by "name@marketplace", read from the local marketplace checkout.
	marketEntries map[string]map[string]json.RawMessage
}

type extensionRoot struct {
	root *os.Root
	scan *extensionScan
	// linkBound is the directory links may lead into while one extension
	// directory is read; empty refuses every link. See agents_extension_links.go.
	linkBound string
}

func extensionHash(data []byte) string {
	sum := sha256.Sum256(data)
	return "sha256:" + hex.EncodeToString(sum[:])
}

func (s *extensionScan) fail(code string) {
	s.errors[code] = true
	if s.kindErrors == nil {
		s.kindErrors = map[string]bool{}
	}
	if s.phase == "" {
		s.kindErrors["*"] = true
	} else {
		s.kindErrors[s.phase] = true
	}
}

// failAll records a failure that can hide extensions of any kind.
func (s *extensionScan) failAll(code string) {
	phase := s.phase
	s.phase = ""
	s.fail(code)
	s.phase = phase
}

// inPhase runs collect with failures attributed to one extension kind.
func (s *extensionScan) inPhase(kind string, collect func()) {
	previous := s.phase
	s.phase = kind
	defer func() { s.phase = previous }()
	collect()
}

// extensionKinds are the kinds a report reconciles independently.
var extensionKinds = []string{"command", "hook", "mcp_server", "plugin", "skill"}

// kindCompleteness says, per extension kind, whether this scan's list of that
// kind is complete. The server may then reconcile removals of a complete kind
// even when another kind's collection was partial.
func (s *extensionScan) kindCompleteness() map[string]string {
	result := make(map[string]string, len(extensionKinds))
	// An error recorded without a kind fails closed for every kind.
	unattributed := len(s.errors) > 0 && len(s.kindErrors) == 0
	for _, kind := range extensionKinds {
		result[kind] = "complete"
		if unattributed || s.kindErrors["*"] || s.kindErrors[kind] {
			result[kind] = "partial"
		}
	}
	return result
}

// wants reports whether a definition id is hashed by this scan.
func (s *extensionScan) wants(id string) bool { return s.want == "" || s.want == id }

// wantsPlugin reports whether a plugin's tree is hashed by this scan: only the
// plugin named before ":" in the wanted id.
func (s *extensionScan) wantsPlugin(pluginID string) bool {
	prefix, _, ok := strings.Cut(s.want, ":")
	return s.want == "" || (ok && prefix == strings.Split(pluginID, "@")[0])
}

func (s *extensionScan) skipProject(path, reason string) {
	s.fail(reason)
	if s.localDisplay {
		s.unscanned[path] = reason
	}
}

func (s *extensionScan) open(path string) *extensionRoot {
	info, err := os.Lstat(path)
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		s.fail("extension_unreadable")
		return nil
	}
	if info.Mode()&os.ModeSymlink != 0 {
		s.fail("extension_symlink")
		return nil
	}
	if !info.IsDir() {
		s.fail("extension_malformed")
		return nil
	}
	root, err := os.OpenRoot(path)
	if err != nil {
		s.fail("extension_unreadable")
		return nil
	}
	opened, err := root.Stat(".")
	if err != nil || !os.SameFile(info, opened) {
		root.Close()
		s.fail("extension_unreadable")
		return nil
	}
	return &extensionRoot{root: root, scan: s}
}

func (r *extensionRoot) stat(path string) (os.FileInfo, error) {
	if !filepath.IsLocal(path) {
		r.scan.fail("extension_unsafe_path")
		return nil, os.ErrPermission
	}
	part := ""
	var info os.FileInfo
	for _, component := range strings.Split(filepath.Clean(path), string(filepath.Separator)) {
		part = filepath.Join(part, component)
		var err error
		info, err = r.root.Lstat(part)
		if os.IsNotExist(err) {
			return nil, err
		}
		if err != nil {
			r.scan.fail("extension_unreadable")
			return nil, err
		}
		if info.Mode()&os.ModeSymlink != 0 {
			r.scan.fail("extension_symlink")
			return nil, os.ErrPermission
		}
	}
	return info, nil
}

func (r *extensionRoot) read(path string) []byte {
	before, err := r.stat(path)
	if err != nil {
		return nil
	}
	if !before.Mode().IsRegular() {
		r.scan.fail("extension_unreadable")
		return nil
	}
	if before.Size() > inventoryConfigLimit {
		r.scan.fail("extension_file_limit")
		return nil
	}
	file, err := openInventoryConfig(r.root, path)
	if err != nil {
		r.scan.fail("extension_unreadable")
		return nil
	}
	defer file.Close()
	after, err := file.Stat()
	if err != nil || !os.SameFile(before, after) {
		r.scan.fail("extension_unreadable")
		return nil
	}
	data, err := io.ReadAll(io.LimitReader(file, inventoryConfigLimit+1))
	if err != nil {
		r.scan.fail("extension_unreadable")
		return nil
	}
	if len(data) > inventoryConfigLimit {
		r.scan.fail("extension_file_limit")
		return nil
	}
	return data
}

func (r *extensionRoot) dirs(path string) []os.DirEntry {
	before, err := r.stat(path)
	if err != nil {
		return nil
	}
	if !before.IsDir() {
		r.scan.fail("extension_malformed")
		return nil
	}
	file, err := r.root.Open(path)
	if err != nil {
		r.scan.fail("extension_unreadable")
		return nil
	}
	defer file.Close()
	after, err := file.Stat()
	if err != nil || !os.SameFile(before, after) {
		r.scan.fail("extension_unreadable")
		return nil
	}
	entries, err := file.ReadDir(inventoryExtensionDirectoryLimit + 1)
	if err != nil && err != io.EOF {
		r.scan.fail("extension_unreadable")
	}
	if len(entries) > inventoryExtensionDirectoryLimit {
		r.scan.fail("extension_limit")
		entries = entries[:inventoryExtensionDirectoryLimit]
	}
	sort.Slice(entries, func(i, j int) bool { return entries[i].Name() < entries[j].Name() })
	return entries
}

func (r *extensionRoot) document(path string) map[string]json.RawMessage {
	data := r.read(path)
	if data == nil {
		return nil
	}
	var doc map[string]json.RawMessage
	if json.Unmarshal(data, &doc) != nil || doc == nil {
		r.scan.fail("extension_malformed")
		return nil
	}
	return doc
}

func extensionString(raw json.RawMessage) string {
	var value string
	_ = json.Unmarshal(raw, &value)
	return value
}

func extensionIdentifier(value string) string {
	value = strings.Map(func(r rune) rune {
		if unicode.IsControl(r) {
			return -1
		}
		return r
	}, value)
	if len(value) > 128 {
		value = value[:128]
		for !utf8.ValidString(value) {
			value = value[:len(value)-1]
		}
	}
	return value
}

// knownHookEvents are the hook event names Claude Code and Codex define.
var knownHookEvents = map[string]bool{
	"PreToolUse": true, "PostToolUse": true, "PostToolUseFailure": true,
	"PermissionRequest": true, "PermissionDenied": true, "Notification": true,
	"UserPromptSubmit": true, "UserPromptExpansion": true, "Stop": true,
	"StopFailure": true, "SubagentStart": true, "SubagentStop": true,
	"SessionStart": true, "SessionEnd": true, "PreCompact": true,
	"PostCompact": true, "Setup": true, "TeammateIdle": true,
	"TaskCreated": true, "TaskCompleted": true, "InstructionsLoaded": true,
	"ConfigChange": true, "CwdChanged": true, "FileChanged": true,
	"WorktreeCreate": true, "WorktreeRemove": true, "Elicitation": true,
	"ElicitationResult": true,
}

func (s *extensionScan) add(ext inventoryExtension) {
	if len(s.extensions) == inventoryExtensionLimit {
		s.failAll("extension_limit")
		return
	}
	if s.codexPolicy != nil && ext.Kind == "hook" && s.codexPolicy.excludesHook(ext.Scope) {
		ext.LoadState = excludedByOrg
	}
	if s.codexPolicy != nil && ext.Kind == "plugin" && s.codexPolicy.pluginsOff() {
		ext.LoadState = excludedByOrg
	}
	if s.orgPolicy != nil {
		rules := &s.orgPolicy.effective
		if ext.Kind == "hook" && (truePolicyFlag(rules.HooksOnly) || truePolicyFlag(rules.DisableHooks) || s.orgPolicy.userDisablesHooks || (ext.SourceKind == "local" && slices.Contains(rules.PluginOnly, "hooks"))) {
			ext.LoadState = excludedByOrg
		}
	}
	rawID := ext.ID
	ext.ID = extensionIdentifier(ext.ID)
	if ext.ID == "" || strings.ContainsAny(ext.ID, `/\`) {
		s.fail("extension_malformed")
		return
	}
	// Inventory reports hash identifiers that contain a home-path segment.
	// A local listing keeps those identifiers in clear: nothing is sent.
	// PolicyID stays the report identifier so a check can match the export.
	ext.PolicyID = ext.ID
	// A hook's identifier is its event name, never a path: an event such as
	// SubagentStop must not be hashed because the home is /home/agent.
	eventName := ext.Kind == "hook" && knownHookEvents[rawID]
	if !eventName && (ext.SourceKind == "local" || ext.SourceKind == "git" || ext.Scope == "project") && !(ext.Kind == "plugin" && strings.HasSuffix(ext.SourceKind, "marketplace")) {
		for _, segment := range strings.FieldsFunc(filepath.ToSlash(s.home), func(r rune) bool { return r == '/' || r == '\\' || r == ':' }) {
			if segment != "" && strings.Contains(strings.ToLower(rawID), strings.ToLower(segment)) {
				ext.PolicyID = "hash:" + strings.TrimPrefix(extensionHash([]byte(rawID)), "sha256:")[:16]
				break
			}
		}
	}
	if !s.localDisplay {
		ext.ID = ext.PolicyID
		ext.IDHashed = ext.PolicyID != extensionIdentifier(rawID)
	}
	if ext.Enabled == "" {
		ext.Enabled = "unknown"
	}
	if !discoveryVersionPattern.MatchString(ext.Version) {
		ext.Version = ""
	}
	for i, old := range s.extensions {
		if old.Kind == ext.Kind && old.ID == ext.ID && old.Scope == ext.Scope && old.ProjectRefHash == ext.ProjectRefHash {
			s.extensions[i] = ext
			return
		}
	}
	s.extensions = append(s.extensions, ext)
}

func (s *extensionScan) projectHash(project string) string {
	if s.salt != "" {
		return "sha256:" + configPathHash(s.salt, s.home, project)
	}
	return extensionHash([]byte(homeRelativeConfigPath(s.home, project)))
}

// housekeepingSkillDirs are folders that skill sync tools keep inside a skills
// directory to hold copies of other skills; they are not skills themselves.
// The organization plugin's inventory.sh and inventory.ps1 skip the same names;
// runtime-plugins/claude-org-governance/tests/skill-exclusions/cases.json is
// the shared fixture.
var housekeepingSkillDirs = []string{"synced"}

// skillDirExcluded reports whether a skills directory entry is housekeeping
// rather than a skill: a hidden folder such as .trash or .git, or a known
// housekeeping name.
func skillDirExcluded(name string) bool {
	return strings.HasPrefix(name, ".") || slices.Contains(housekeepingSkillDirs, name)
}

func (r *extensionRoot) localFiles(base, scope, project string, skills bool) {
	r.withLinkBound(base, func() { r.localFilesIn(base, scope, project, skills) })
}

func (r *extensionRoot) localFilesIn(base, scope, project string, skills bool) {
	for _, entry := range r.dirs(base) {
		path := filepath.Join(base, entry.Name())
		// Codex's .system container is descended into by localEntry.
		codexSystem := r.scan.agent == "codex-cli" && base == filepath.Join(".codex", "skills") && entry.Name() == ".system"
		if skills && !codexSystem && skillDirExcluded(entry.Name()) {
			continue
		}
		kindName := map[bool]string{true: "skill", false: "command"}[skills]
		// bound is where links inside the extension may lead, origin where
		// an entry link that leaves the extension directory points.
		bound, origin := base, ""
		if entry.Type()&os.ModeSymlink != 0 {
			// A linked skill or command is read where it points, if that is
			// inside this root; see agents_extension_links.go.
			resolved, reason := r.resolveEntryLink(path, base)
			switch {
			case reason == linkDangling:
				if _, err := r.root.Lstat(path); err == nil {
					r.scan.fail("extension_symlink")
				}
				continue
			case reason != "":
				// Listed under its name, without content: only this item
				// is incomplete.
				r.refusedEntryLink(path, entry.Name(), kindName, scope, project, reason)
				continue
			}
			if relative, err := filepath.Rel(base, resolved); err != nil || !filepath.IsLocal(relative) {
				bound, origin = resolved, r.linkOrigin(resolved)
				if !skills {
					bound = filepath.Dir(resolved)
				}
			}
			path = resolved
		}
		// An entry that is itself a link is the extension it points to: that
		// extension's content exclusions apply to it too.
		targetExcluded := path != filepath.Join(base, entry.Name()) && r.linkedExcluded(kindName, base, path)
		if origin != "" && r.scan.capture != nil {
			_, markerErr := r.root.Lstat(filepath.Join(bound, contentMarkerFile))
			targetExcluded = markerErr == nil || r.scan.capture.excluded(kindName, strings.TrimSuffix(filepath.Base(path), filepath.Ext(path)))
		}
		r.withLinkBound(bound, func() { r.localEntry(path, entry.Name(), base, bound, origin, scope, project, skills, targetExcluded) })
	}
}

// refusedEntryLink lists an extension whose entry links outside the roots a
// scan reads. Its content is not read, so its hash status is unreadable.
func (r *extensionRoot) refusedEntryLink(path, name, kind, scope, project, reason string) {
	id := name
	if kind == "command" {
		if !strings.EqualFold(filepath.Ext(name), ".md") {
			return
		}
		id = strings.TrimSuffix(name, filepath.Ext(name))
	}
	if !r.scan.wants(id) {
		return
	}
	target, _ := r.root.Readlink(path)
	local := &extensionLocalDetail{LinkRefused: reason}
	if r.scan.localDisplay {
		local.LinkOrigin = target
	}
	r.scan.add(inventoryExtension{Local: local, Kind: kind, ID: id, SourceKind: "local", Scope: scope, ProjectRefHash: project, HashStatus: contentHashUnreadable})
}

// localEntry inventories one skill directory or command file.
func (r *extensionRoot) localEntry(path, name, base, bound, origin, scope, project string, skills, targetExcluded bool) {
	info, err := r.stat(path)
	if err != nil {
		return
	}
	kind, id := "command", strings.TrimSuffix(name, filepath.Ext(name))
	if skills {
		kind, id = "skill", name
	}
	if !r.scan.wants(id) {
		return
	}
	var hash, status string
	if skills {
		if !info.IsDir() {
			return
		}
		// Codex's .system is a container, not a skill itself.
		if r.scan.agent == "codex-cli" && base == filepath.Join(".codex", "skills") && name == ".system" {
			r.localFiles(path, scope, project, true)
			return
		}
		// The whole skill directory: scripts and references beside SKILL.md
		// change behaviour as much as SKILL.md itself does.
		hash, status = treeHash(r.root, path, bound)
		r.captureTreeWith(targetExcluded, kind, id, path, bound, hash)
	} else {
		if !info.Mode().IsRegular() || !strings.EqualFold(filepath.Ext(path), ".md") {
			return
		}
		hash, status = singleFileHash(r.root, path)
		link := ""
		if path != filepath.Join(base, name) {
			link = linkFollowed
		}
		r.captureFile(targetExcluded, "command", id, name, path, link, hash)
	}
	details, local := r.markdownDetails(path, id, skills, "")
	if r.scan.localDisplay {
		local.LinkOrigin = origin
	}
	r.scan.add(inventoryExtension{Details: details, Local: local, Version: local.Version, Kind: kind, ID: id, SourceKind: "local", Scope: scope, ProjectRefHash: project, ContentHash: hash, HashStatus: status})
}

// localAgents reports Claude Code custom subagent definitions, one Markdown file
// each. Claude names an agent by its front matter name, falling back to the
// file name, and that name is what an Agent call's subagent_type carries.
func (r *extensionRoot) localAgents(base, scope, project string) {
	for _, entry := range r.dirs(base) {
		path := filepath.Join(base, entry.Name())
		info, err := r.stat(path)
		if err != nil || !info.Mode().IsRegular() || !strings.EqualFold(filepath.Ext(path), ".md") {
			continue
		}
		id := markdownFrontName(r.read(path), strings.TrimSuffix(entry.Name(), filepath.Ext(entry.Name())))
		if !r.scan.wants(id) {
			continue
		}
		hash, status := singleFileHash(r.root, path)
		r.captureFile(false, "subagent", id, filepath.Base(path), path, "", hash)
		details, local := r.markdownDetails(path, id, false, "")
		details.Invocation = agentInvocation
		r.scan.add(inventoryExtension{Details: details, Local: local, Version: local.Version, Kind: "subagent", ID: id, SourceKind: "local", Scope: scope, ProjectRefHash: project, ContentHash: hash, HashStatus: status})
	}
}

// agentInvocation describes how Claude Code starts a custom subagent.
const agentInvocation = "started by the model as a subagent"

// markdownFrontName returns the front matter name, or fallback when the file
// has none or it cannot be parsed.
func markdownFrontName(data []byte, fallback string) string {
	text := strings.ReplaceAll(string(data), "\r\n", "\n")
	if !strings.HasPrefix(text, "---\n") {
		return fallback
	}
	end := strings.Index(text[4:], "\n---")
	if end < 0 {
		return fallback
	}
	var front struct {
		Name string `yaml:"name"`
	}
	if yaml.Unmarshal([]byte(text[4:4+end]), &front) != nil || strings.TrimSpace(front.Name) == "" {
		return fallback
	}
	return strings.TrimSpace(front.Name)
}

var extensionEventPattern = regexp.MustCompile(`^[A-Za-z][A-Za-z0-9_-]{0,31}$`)

func (r *extensionRoot) hooks(raw json.RawMessage, scope, project string, files ...string) {
	if raw == nil {
		return
	}
	var events map[string]json.RawMessage
	if json.Unmarshal(raw, &events) != nil || events == nil {
		r.scan.fail("extension_malformed")
		return
	}
	names := make([]string, 0, len(events))
	for event := range events {
		names = append(names, event)
	}
	sort.Strings(names)
	for _, event := range names {
		if !extensionEventPattern.MatchString(event) {
			r.scan.fail("extension_malformed")
			continue
		}
		var groups []json.RawMessage
		if json.Unmarshal(events[event], &groups) != nil {
			r.scan.fail("extension_malformed")
			continue
		}
		hashes := []string{}
		matchers := []extensionHookMatcher{}
		commands := []string{}
		captured := []contentHookSource{}
		for _, group := range groups {
			var obj struct {
				Matcher string `json:"matcher"`
				Command string `json:"command"`
				Hooks   []struct {
					Command string `json:"command"`
				} `json:"hooks"`
			}
			if json.Unmarshal(group, &obj) != nil {
				r.scan.fail("extension_malformed")
				continue
			}
			matcher, hidden := r.scan.detailText(obj.Matcher)
			item := extensionHookMatcher{Matcher: matcher, MatcherWithheld: hidden, Commands: []extensionHookCommand{}}
			for _, hook := range append([]struct {
				Command string `json:"command"`
			}{{Command: obj.Command}}, obj.Hooks...) {
				if hook.Command != "" && r.scan.capture != nil {
					captured = append(captured, contentHookSource{Matcher: obj.Matcher, Command: hook.Command})
				}
			}
			if obj.Command != "" {
				item.Commands = append(item.Commands, r.scan.hookCommand(obj.Command, scope))
				commands = append(commands, obj.Command)
				hashes = append(hashes, extensionHash([]byte(obj.Command)))
			}
			for _, hook := range obj.Hooks {
				if hook.Command != "" {
					item.Commands = append(item.Commands, r.scan.hookCommand(hook.Command, scope))
					commands = append(commands, hook.Command)
					hashes = append(hashes, extensionHash([]byte(hook.Command)))
				}
			}
			item.Count = len(item.Commands)
			if item.Count > 0 {
				matchers = append(matchers, item)
			}
		}
		if len(hashes) == 0 {
			continue
		}
		if len(hashes) > 10000 {
			r.scan.fail("extension_limit")
			continue
		}
		key := scope + "\x00" + project + "\x00" + event
		if r.scan.hookHashes == nil {
			r.scan.hookHashes = map[string][]string{}
			r.scan.hookDetails = map[string][]extensionHookMatcher{}
			r.scan.hookLocal = map[string][]string{}
		}
		hashes = append(r.scan.hookHashes[key], hashes...)
		if len(hashes) > 10000 {
			r.scan.fail("extension_limit")
			continue
		}
		r.scan.hookHashes[key] = hashes
		if r.scan.capture != nil {
			if r.scan.hookContent == nil {
				r.scan.hookContent = map[string][]contentHookSource{}
			}
			r.scan.hookContent[key] = append(r.scan.hookContent[key], captured...)
		}
		r.scan.hookDetails[key] = append(r.scan.hookDetails[key], matchers...)
		var local *extensionLocalDetail
		if r.scan.localDisplay {
			r.scan.hookLocal[key] = append(r.scan.hookLocal[key], commands...)
			local = &extensionLocalDetail{Commands: r.scan.hookLocal[key], Files: files}
			for _, old := range r.scan.extensions {
				if old.Kind == "hook" && old.Event == event && old.Scope == scope && old.ProjectRefHash == project && old.Local != nil {
					local.Files = uniqueSorted(append(local.Files, old.Local.Files...))
				}
			}
		}
		sort.Strings(hashes)
		r.scan.add(inventoryExtension{Details: &inventoryExtensionDetails{Invocation: "Runs on " + event, HookMatchers: r.scan.hookDetails[key]}, Local: local, Kind: "hook", ID: event, SourceKind: "local", Scope: scope, ProjectRefHash: project, Event: event, Count: len(hashes), ContentHash: extensionHash([]byte(strings.Join(hashes, "\n"))), HashStatus: contentHashOK})
	}
}

func (r *extensionRoot) hookDirectory(base, scope, project string) {
	// Standalone hook directories have no standard event binding. Read only
	// JSON event maps; unbound scripts make coverage partial, never invent events.
	for _, entry := range r.dirs(base) {
		path := filepath.Join(base, entry.Name())
		if _, err := r.stat(path); err != nil {
			continue
		}
		if !entry.IsDir() && filepath.Ext(path) == ".json" {
			doc := r.document(path)
			if hooks, ok := doc["hooks"]; ok {
				r.hooks(hooks, scope, project, path)
			} else if doc != nil {
				data, _ := json.Marshal(doc)
				r.hooks(data, scope, project, path)
			}
		} else {
			r.scan.fail("extension_hook_unbound")
		}
	}
}

func (r *extensionRoot) extensionEnabled(doc map[string]json.RawMessage) map[string]bool {
	raw, ok := doc["enabledPlugins"]
	if !ok {
		return nil
	}
	var values map[string]*bool
	if json.Unmarshal(raw, &values) != nil || values == nil {
		r.scan.fail("extension_malformed")
		return nil
	}
	enabled := map[string]bool{}
	for id, value := range values {
		if value == nil {
			r.scan.fail("extension_malformed")
			continue
		}
		enabled[id] = *value
	}
	return enabled
}

func (r *extensionRoot) plugin(id, marketplace string, record map[string]json.RawMessage, enabled map[string]bool, codex bool) inventoryExtension {
	name := extensionString(record["name"])
	if name == "" {
		name = strings.Split(id, "@")[0]
	}
	if marketplace == "" {
		marketplace = extensionString(record["marketplace"])
	}
	if strings.Contains(id, "@") {
		parts := strings.SplitN(id, "@", 2)
		name, marketplace = parts[0], parts[1]
	}
	kind := "unknown"
	if marketplace != "" {
		kind = "third_party_marketplace"
	}
	if (!codex && marketplace == "claude-plugins-official") || (codex && marketplace == "openai-curated-remote") {
		kind = "official_marketplace"
	}
	source := extensionString(record["source"])
	var sourceObj struct {
		Source string `json:"source"`
		URL    string `json:"url"`
		Repo   string `json:"repo"`
		Path   string `json:"path"`
	}
	_ = json.Unmarshal(record["source"], &sourceObj)
	if marketplace == "" {
		if sourceObj.Source == "git" || sourceObj.Source == "github" || strings.HasPrefix(source, "https://") || strings.HasPrefix(source, "git@") {
			kind = "git"
		}
		if sourceObj.Source == "directory" || sourceObj.Source == "file" {
			kind = "local"
		}
	}
	var builtin bool
	_ = json.Unmarshal(record["builtin"], &builtin)
	if builtin {
		kind = "builtin"
	}
	if marketplace != "" {
		id = name + "@" + marketplace
	} else {
		id = name
	}
	ext := inventoryExtension{Kind: "plugin", ID: id, SourceKind: kind, Scope: "user", Version: extensionString(record["version"])}
	if raw := record["source"]; len(raw) > 0 {
		ext.SourceRefHash = extensionHash(raw)
	}
	path := extensionString(record["installPath"])
	if path == "" {
		path = extensionString(record["installLocation"])
	}
	if path != "" {
		if filepath.IsAbs(path) {
			path, _ = filepath.Rel(r.scan.home, path)
		}
		if !filepath.IsLocal(path) {
			r.scan.fail("extension_unsafe_path")
		} else if _, err := r.stat(path); err == nil && r.scan.wantsPlugin(id) {
			var manifest map[string]json.RawMessage
			if codex {
				manifest = r.document(filepath.Join(path, "plugin.json"))
				if manifest == nil {
					manifest = r.document(filepath.Join(path, ".codex-plugin", "plugin.json"))
				}
			}
			if manifest == nil {
				manifest = r.document(filepath.Join(path, ".claude-plugin", "plugin.json"))
			}
			if version := extensionString(manifest["version"]); version != "" {
				ext.Version = version
			}
			ext.ContentHash, ext.HashStatus = treeHash(r.root, path, path)
			r.captureTree("plugin", id, path, path, ext.ContentHash)
			r.withLinkBound(path, func() { r.pluginDetails(path, manifest, &ext) })
		}
	}
	if ext.HashStatus == "" {
		ext.HashStatus = contentHashUnreadable
	}
	if value, ok := enabled[id]; ok {
		if value {
			ext.Enabled = "true"
		} else {
			ext.Enabled = "false"
		}
	}
	return ext
}

func collectInventoryExtensions(home, agent, salt string, profileOnly bool, projects ...string) ([]inventoryExtension, []string) {
	return collectExtensions(home, agent, salt, profileOnly, false, projects...)
}

// collectDisplayExtensions is the inventory collector with identifiers left in
// clear for a local listing. Report hashing is unchanged.
func collectDisplayExtensions(home, agent, salt string, profileOnly bool, projects ...string) ([]inventoryExtension, []string) {
	return collectExtensions(home, agent, salt, profileOnly, true, projects...)
}

func collectExtensions(home, agent, salt string, profileOnly, localDisplay bool, explicitProjects ...string) ([]inventoryExtension, []string) {
	return collectExtensionsWith(nil, home, agent, salt, profileOnly, localDisplay, explicitProjects...)
}

// collectExtensionsWith runs the scan and, when capture is set, also gathers
// redacted content for the hashes capture wants.
func collectExtensionsWith(capture *contentCapture, home, agent, salt string, profileOnly, localDisplay bool, explicitProjects ...string) ([]inventoryExtension, []string) {
	scan := newExtensionScan(home, agent, salt, localDisplay)
	scan.capture = capture
	return scan.collect(profileOnly, explicitProjects...)
}

func newExtensionScan(home, agent, salt string, localDisplay bool) *extensionScan {
	return &extensionScan{home: home, salt: salt, agent: agent, localDisplay: localDisplay, extensions: []inventoryExtension{}, errors: map[string]bool{}, projectPaths: map[string]string{}, unscanned: map[string]string{}}
}

func (scan *extensionScan) collect(profileOnly bool, explicitProjects ...string) ([]inventoryExtension, []string) {
	home, agent := scan.home, scan.agent
	if agent != "claude-code" && agent != "codex-cli" {
		return scan.extensions, nil
	}
	root := scan.open(home)
	if root == nil {
		// Nothing was listed, so no kind can prove a removal.
		scan.failAll("extension_unreadable")
		return scan.extensions, []string{"extension_unreadable"}
	}
	defer root.root.Close()
	if agent == "claude-code" {
		settings := root.document(filepath.Join(".claude", "settings.json"))
		enabled := root.extensionEnabled(settings)
		plugins := root.claudePlugins(enabled, profileOnly)
		root.claudeBuiltinPlugins(enabled)
		installedProjects := map[string]bool{}
		for _, plugin := range plugins {
			if plugin.Scope == "project" {
				installedProjects[plugin.ProjectRefHash+"\x00"+plugin.ID] = true
			}
		}
		scan.inPhase("skill", func() { root.localFiles(filepath.Join(".claude", "skills"), "user", "", true) })
		scan.inPhase("command", func() { root.localFiles(filepath.Join(".claude", "commands"), "user", "", false) })
		scan.inPhase("subagent", func() { root.localAgents(filepath.Join(".claude", "agents"), "user", "") })
		scan.inPhase("hook", func() {
			root.hooks(settings["hooks"], "user", "", ".claude/settings.json")
			root.hookDirectory(filepath.Join(".claude", "hooks"), "user", "")
		})
		doc := root.document(".claude.json")
		scan.inPhase("mcp_server", func() { root.mcpServers(doc["mcpServers"], "user", "", ".claude.json") })
		if !profileOnly {
			var projects map[string]json.RawMessage
			if raw := doc["projects"]; raw != nil && json.Unmarshal(raw, &projects) != nil {
				scan.fail("extension_malformed")
			}
			// Explicit roots opt into the same bounded walk without modifying
			// Claude's configuration or broadening other users' profile scans.
			if projects == nil {
				projects = map[string]json.RawMessage{}
			}
			for _, path := range explicitProjects {
				if _, known := projects[path]; !known {
					projects[path] = nil
				}
			}
			// The user root has already been scanned. Recognize filesystem
			// aliases too, without following them for a second content walk.
			homeInfo, _ := root.root.Stat(".")
			isHome := func(path string) bool {
				info, err := os.Stat(path)
				return err == nil && homeInfo != nil && os.SameFile(homeInfo, info)
			}
			projectHashes := map[string]bool{scan.projectHash(home): true}
			for path := range projects {
				projectHashes[scan.projectHash(path)] = true
			}
			for _, plugin := range plugins {
				if plugin.Scope == "project" && !projectHashes[plugin.ProjectRefHash] {
					scan.skipProject(scan.projectPaths[plugin.ProjectRefHash], "extension_project_unscanned")
				}
			}
			// Detect a local project omitted from the registry without walking
			// its contents. The caller can explicitly include it with --project.
			if cwd, err := os.Getwd(); err != nil {
				scan.fail("extension_unreadable")
			} else if !isHome(cwd) && !projectHashes[scan.projectHash(cwd)] && !sameAsAnyProject(cwd, projects) {
				for _, name := range []string{".claude", ".mcp.json"} {
					if _, err := os.Lstat(filepath.Join(cwd, name)); err == nil {
						scan.skipProject(cwd, "extension_project_unscanned")
					} else if !os.IsNotExist(err) {
						scan.skipProject(cwd, "extension_unreadable")
					}
				}
			}
			paths := make([]string, 0, len(projects))
			for path := range projects {
				if filepath.IsAbs(path) && isHome(path) {
					continue
				}
				paths = append(paths, path)
			}
			sort.Strings(paths)
			if len(paths) > 100 {
				for _, path := range paths[100:] {
					scan.skipProject(path, "extension_limit")
				}
				paths = paths[:100]
				scan.fail("extension_limit")
			}
			for _, path := range paths {
				if !filepath.IsAbs(path) {
					scan.skipProject(path, "extension_unsafe_path")
					continue
				}
				hash := scan.projectHash(path)
				var local map[string]json.RawMessage
				if raw := projects[path]; raw != nil {
					if json.Unmarshal(raw, &local) != nil || local == nil {
						scan.fail("extension_malformed")
					}
				}
				project := scan.open(path)
				if project == nil {
					// Local-scope definitions live in the readable user registry.
					scan.inPhase("mcp_server", func() { root.mcpServers(local["mcpServers"], "project", hash, ".claude.json") })
					scan.skipProject(path, "extension_unreadable")
					continue
				}
				settings := project.document(filepath.Join(".claude", "settings.json"))
				overrides := project.extensionEnabled(settings)
				localSettings := project.document(filepath.Join(".claude", "settings.local.json"))
				for id, value := range project.extensionEnabled(localSettings) {
					if overrides == nil {
						overrides = map[string]bool{}
					}
					overrides[id] = value
				}
				for _, plugin := range plugins {
					if value, ok := overrides[plugin.ID]; ok && plugin.Scope == "user" && !installedProjects[hash+"\x00"+plugin.ID] {
						plugin.Scope = "project"
						plugin.ProjectRefHash = hash
						plugin.Enabled = "false"
						if value {
							plugin.Enabled = "true"
						}
						scan.add(plugin)
					}
				}
				scan.inPhase("skill", func() { project.localFiles(filepath.Join(".claude", "skills"), "project", hash, true) })
				scan.inPhase("command", func() { project.localFiles(filepath.Join(".claude", "commands"), "project", hash, false) })
				scan.inPhase("subagent", func() { project.localAgents(filepath.Join(".claude", "agents"), "project", hash) })
				scan.inPhase("hook", func() {
					project.hooks(settings["hooks"], "project", hash, ".claude/settings.json")
					project.hooks(localSettings["hooks"], "project", hash, ".claude/settings.local.json")
					project.hookDirectory(filepath.Join(".claude", "hooks"), "project", hash)
				})
				scan.inPhase("mcp_server", func() {
					mcp := project.document(".mcp.json")
					project.mcpServers(mcp["mcpServers"], "project", hash, ".mcp.json")
					// Claude's local scope is project-bound, as for local plugins.
					// Local definitions override same-name project definitions.
					root.mcpServers(local["mcpServers"], "project", hash, ".claude.json")
				})
				project.root.Close()
			}
		}
	} else {
		root.codexPlugins()
		scan.inPhase("skill", func() {
			root.localFiles(filepath.Join(".codex", "skills"), "user", "", true)
			root.localFiles(filepath.Join(".agents", "skills"), "user", "", true)
		})
		if !profileOnly {
			for _, path := range explicitProjects {
				project := scan.open(path)
				if project == nil {
					scan.skipProject(path, "extension_unreadable")
					continue
				}
				hash := scan.projectHash(path)
				scan.inPhase("skill", func() {
					project.localFiles(filepath.Join(".codex", "skills"), "project", hash, true)
					project.localFiles(filepath.Join(".agents", "skills"), "project", hash, true)
				})
				scan.inPhase("mcp_server", func() { project.codexMCPConfig(filepath.Join(".codex", "config.toml"), "project", hash) })
				project.root.Close()
			}
		}
		scan.inPhase("hook", func() {
			doc := root.document(filepath.Join(".codex", "hooks.json"))
			if hooks, ok := doc["hooks"]; ok {
				root.hooks(hooks, "user", "", ".codex/hooks.json")
			} else if doc != nil {
				data, _ := json.Marshal(doc)
				root.hooks(data, "user", "", ".codex/hooks.json")
			}
		})
		if data := root.read(filepath.Join(".codex", "config.toml")); data != nil {
			var doc map[string]any
			if toml.Unmarshal(data, &doc) != nil {
				scan.fail("extension_malformed")
			} else {
				if hooks, ok := doc["hooks"]; ok {
					raw, _ := json.Marshal(hooks)
					root.hooks(raw, "user", "", ".codex/config.toml")
				}
				if servers, ok := doc["mcp_servers"]; ok {
					raw, _ := json.Marshal(servers)
					root.mcpServers(raw, "user", "", ".codex/config.toml")
				}
			}
		}
	}
	scan.inPhase("hook", scan.captureHooks)
	for _, plugin := range append([]inventoryExtension{}, scan.extensions...) {
		for _, bundled := range plugin.Bundled {
			bundled.Scope = plugin.Scope
			bundled.ProjectRefHash = plugin.ProjectRefHash
			bundled.Enabled = plugin.Enabled
			bundled.SourceKind = plugin.SourceKind
			scan.add(bundled)
		}
	}
	sort.Slice(scan.extensions, func(i, j int) bool {
		a, b := scan.extensions[i], scan.extensions[j]
		return a.Kind+"\x00"+a.ID+"\x00"+a.Scope+a.ProjectRefHash < b.Kind+"\x00"+b.ID+"\x00"+b.Scope+b.ProjectRefHash
	})
	errors := make([]string, 0, len(scan.errors))
	for code := range scan.errors {
		errors = append(errors, code)
	}
	sort.Strings(errors)
	return scan.extensions, errors
}

// sameAsAnyProject reports whether dir is one of the scanned project roots
// reached through another path, such as a symlink or a macOS /tmp alias.
func sameAsAnyProject(dir string, projects map[string]json.RawMessage) bool {
	info, err := os.Stat(dir)
	if err != nil {
		return false
	}
	for path := range projects {
		if !filepath.IsAbs(path) {
			continue
		}
		if other, err := os.Stat(path); err == nil && os.SameFile(info, other) {
			return true
		}
	}
	return false
}
