package cmd

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/testenv"
)

// pluginTruthTable is the shared fixture of the plugin's shell layer.
type pluginTruthTable struct {
	ClosedReason string            `json:"closed_reason"`
	DecisionSets map[string]string `json:"decision_sets"`
	Rows         []struct {
		Name     string          `json:"name"`
		Events   []string        `json:"events"`
		Call     string          `json:"call"`
		Input    json.RawMessage `json:"input"`
		Raw      *string         `json:"raw"`
		Strict   bool            `json:"strict"`
		Attended bool            `json:"attended"`
		Cache    *struct {
			Decisions *string `json:"decisions"`
			FailMode  string  `json:"fail_mode"`
			Stale     bool    `json:"stale"`
			Discovery *bool   `json:"discovery"`
		} `json:"cache"`
		Expect [2]string `json:"expect"`
	} `json:"rows"`
}

func loadPluginTruthTable(t testing.TB) pluginTruthTable {
	t.Helper()
	path := filepath.Join("..", "..", "..", "runtime-plugins", "claude-org-governance", "tests", "fixtures", "contract", "pre-tool-use-truth-table.json")
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("truth table fixture: %v", err)
	}
	var table pluginTruthTable
	if err := json.Unmarshal(data, &table); err != nil {
		t.Fatal(err)
	}
	return table
}

// pluginHookCallInput is the hook stdin for a named Skill call or a typed
// slash command, as the shell layer's tests build it.
func pluginHookCallInput(event, name string) []byte {
	if event == "PreToolUse" {
		data, _ := json.Marshal(map[string]any{"hook_event_name": "PreToolUse", "tool_name": "Skill", "tool_input": map[string]any{"skill": name}})
		return data
	}
	data, _ := json.Marshal(map[string]any{"hook_event_name": "UserPromptExpansion", "expansion_type": "slash_command", "command_name": name, "prompt": "/" + name})
	return data
}

// pluginHookVerdictOf reads (decision, reason) from hook stdout in either
// event's format.
func pluginHookVerdictOf(t testing.TB, out string) [2]string {
	t.Helper()
	if strings.TrimSpace(out) == "" {
		return [2]string{"allow", ""}
	}
	var parsed struct {
		Decision string `json:"decision"`
		Reason   string `json:"reason"`
		Specific *struct {
			HookEventName string `json:"hookEventName"`
			Decision      string `json:"permissionDecision"`
			Reason        string `json:"permissionDecisionReason"`
		} `json:"hookSpecificOutput"`
	}
	if err := json.Unmarshal([]byte(out), &parsed); err != nil {
		t.Fatalf("hook output is not JSON: %q", out)
	}
	if parsed.Specific != nil {
		if parsed.Specific.HookEventName != "PreToolUse" {
			t.Fatalf("hookEventName = %q", parsed.Specific.HookEventName)
		}
		return [2]string{parsed.Specific.Decision, parsed.Specific.Reason}
	}
	if parsed.Decision != "block" {
		t.Fatalf("expansion output = %q", out)
	}
	return [2]string{"deny", parsed.Reason}
}

// pluginHookFixture is a home with an enrolled bootstrap and plugin dirs.
type pluginHookFixture struct {
	home string
	env  pluginHookEnv
	deps pluginHookDeps
}

func newPluginHookFixture(t testing.TB) *pluginHookFixture {
	t.Helper()
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	t.Setenv("PRELOOP_RUNNER_STATE_DIR", "")
	t.Setenv("CLAUDE_CONFIG_DIR", "")
	t.Setenv("CLAUDE_PROJECT_DIR", "")
	t.Setenv("PRELOOP_HOOK_DEBUG", "")
	var home string
	if tt, ok := t.(*testing.T); ok {
		home = testenv.SetTempHome(tt)
	} else {
		// A benchmark: the same routing as testenv.SetHome.
		home = t.TempDir()
		t.Setenv("HOME", home)
		t.Setenv("USERPROFILE", home)
		t.Setenv("APPDATA", filepath.Join(home, "AppData", "Roaming"))
		t.Setenv("LOCALAPPDATA", filepath.Join(home, "AppData", "Local"))
	}
	dir, err := orgBootstrapDir()
	if err != nil {
		t.Fatal(err)
	}
	f := &pluginHookFixture{home: home}
	f.env = pluginHookEnv{
		Home:       home,
		Dir:        dir,
		PluginData: filepath.Join(home, "plugin-data"),
		PluginRoot: filepath.Join(home, "plugin-root"),
		URL:        "https://preloop.example.com",
		Now:        time.Now(),
	}
	for _, path := range []string{f.env.Dir, f.env.PluginData, f.env.PluginRoot} {
		if err := os.MkdirAll(path, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	f.deps = defaultPluginHookDeps()
	f.deps.spawn = func(string, string) error { return errors.New("spawn not expected") }
	f.deps.report = func(*orgBootstrapState, string) error { return errors.New("report not expected") }
	f.deps.remove = func() error { return errors.New("remove not expected") }
	return f
}

func (f *pluginHookFixture) write(t testing.TB, path, content string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
}

// seedPluginCache writes the shell layer's cache as a past report left it.
func (f *pluginHookFixture) seedPluginCache(t testing.TB, decisions *string, failMode string, stale bool, discovery *bool) {
	t.Helper()
	at := f.env.Now.Unix()
	maxAge := 86400
	if stale {
		at, maxAge = f.env.Now.Unix()-100, 10
	}
	enabled := true
	if discovery != nil {
		enabled = *discovery
	}
	policy, _ := json.Marshal(map[string]any{
		"discovery": enabled, "fail_mode": failMode, "decision_max_age_s": maxAge,
		"unknown_policy": "allow", "revision": "sha256:" + strings.Repeat("1", 64), "decisions_at": at,
	})
	f.write(t, filepath.Join(f.env.PluginData, "policy.json"), string(policy))
	if decisions != nil {
		f.write(t, filepath.Join(f.env.PluginData, "decisions.tsv"), *decisions)
	}
}

// seedCLICache writes this layer's own cache with the same content.
func (f *pluginHookFixture) seedCLICache(t testing.TB, decisions *string, failMode string, stale bool, discovery *bool) {
	t.Helper()
	fetched := f.env.Now
	maxAge := 86400
	if stale {
		fetched, maxAge = f.env.Now.Add(-100*time.Second), 10
	}
	enabled := true
	if discovery != nil {
		enabled = *discovery
	}
	policy := pluginHookPolicy{Discovery: &enabled, FailMode: failMode, DecisionMaxAgeS: maxAge, UnknownPolicy: "allow", FetchedAt: fetched}
	policy.Notice.OrgName = "Example Org"
	if err := writePluginHookJSON(filepath.Join(f.env.Dir, pluginHookPolicyFile), policy); err != nil {
		t.Fatal(err)
	}
	if decisions == nil {
		return
	}
	path := filepath.Join(t.TempDir(), "decisions.tsv")
	f.write(t, path, *decisions)
	parsed := readPluginTSVDecisions(path)
	if parsed == nil {
		t.Fatal("fixture decision set does not parse")
	}
	parsed.FetchedAt = fetched
	if err := writePluginHookJSON(filepath.Join(f.env.Dir, pluginHookDecisionsFile), parsed); err != nil {
		t.Fatal(err)
	}
}

func (f *pluginHookFixture) preToolUse(t testing.TB, input []byte) string {
	t.Helper()
	var out bytes.Buffer
	runPluginHookPreToolUse(f.env, f.deps, input, &out)
	return out.String()
}

// protects=for every row of the plugin's PreToolUse truth table, in both
// events, the CLI layer gives the shell layer's decision and reason, whether
// it reads the shell layer's cache (the first sessions after the hand-over)
// or its own JSON cache (criterion 1); fails_when=any row allows where the
// shell denies, denies where it allows, or words the reason differently;
// no_claim=the shell side of the same rows runs in
// runtime-plugins/claude-org-governance/tests/test_cli_handoff.py; this test
// compares with the expectations in the fixture, not with a live shell run.
func TestPluginHookMatchesShellTruthTable(t *testing.T) {
	table := loadPluginTruthTable(t)
	if len(table.Rows) < 20 {
		t.Fatalf("truth table has %d rows", len(table.Rows))
	}
	for _, layer := range []string{"plugin_cache", "cli_cache"} {
		for _, row := range table.Rows {
			for _, event := range row.Events {
				t.Run(layer+"/"+row.Name+"/"+event, func(t *testing.T) {
					f := newPluginHookFixture(t)
					f.env.ExpectedEvent = event
					if row.Strict {
						f.write(t, filepath.Join(f.env.PluginRoot, "strict"), "")
					}
					if row.Attended {
						f.write(t, filepath.Join(f.home, ".claude", "settings.json"), `{"hooks":{"PreToolUse":[{"command":"preloop agents permission-hook"}]}}`)
					}
					if row.Cache != nil {
						decisions := row.Cache.Decisions
						if decisions != nil {
							if named, ok := table.DecisionSets[*decisions]; ok {
								decisions = &named
							}
						}
						seed := f.seedPluginCache
						if layer == "cli_cache" {
							seed = f.seedCLICache
						}
						seed(t, decisions, row.Cache.FailMode, row.Cache.Stale, row.Cache.Discovery)
					}
					input := pluginHookCallInput(event, row.Call)
					switch {
					case row.Raw != nil:
						input = []byte(*row.Raw)
					case len(row.Input) > 0:
						input = row.Input
					}
					want := row.Expect
					if want[1] == "@closed" {
						want[1] = table.ClosedReason
					}
					got := pluginHookVerdictOf(t, f.preToolUse(t, input))
					if got != want {
						t.Fatalf("got %v, want %v", got, want)
					}
				})
			}
		}
	}
}

// protects=the extraction of (kinds, id) from a tool call matches the
// server's call_target for every sample in the contract fixture;
// fails_when=a field, a trim, a slash or an argument is handled differently;
// no_claim=the fixture is the server's export; drift on the server side is
// caught by its own test (#2865).
func TestPluginHookTargetMatchesServerFixture(t *testing.T) {
	data, err := os.ReadFile(filepath.Join("..", "..", "..", "backend", "tests", "fixtures", "claude_org_plugin", "tool_inputs.json"))
	if err != nil {
		t.Fatal(err)
	}
	var fixture struct {
		Cases []struct {
			ToolName  string         `json:"tool_name"`
			ToolInput map[string]any `json:"tool_input"`
			Expected  *struct {
				Kinds []string `json:"kinds"`
				ID    string   `json:"id"`
			} `json:"expected"`
		} `json:"cases"`
	}
	if err := json.Unmarshal(data, &fixture); err != nil {
		t.Fatal(err)
	}
	if len(fixture.Cases) == 0 {
		t.Fatal("empty fixture")
	}
	for _, c := range fixture.Cases {
		kinds, id := pluginHookTarget(pluginHookCall{HookEventName: "PreToolUse", ToolName: c.ToolName, ToolInput: c.ToolInput})
		if c.Expected == nil {
			if len(kinds) != 0 {
				t.Errorf("%s %v: got %v %q, want no target", c.ToolName, c.ToolInput, kinds, id)
			}
			continue
		}
		if strings.Join(kinds, ",") != strings.Join(c.Expected.Kinds, ",") || id != c.Expected.ID {
			t.Errorf("%s %v: got %v %q, want %v %q", c.ToolName, c.ToolInput, kinds, id, c.Expected.Kinds, c.Expected.ID)
		}
	}
}

// writePinnedSkill lays out a personal skill and returns its tree hash.
func writePinnedSkill(t testing.TB, f *pluginHookFixture, name string, files int) string {
	t.Helper()
	dir := filepath.Join(f.home, ".claude", "skills", name)
	f.write(t, filepath.Join(dir, "SKILL.md"), "---\nname: "+name+"\n---\nDo the thing.\n")
	for i := 1; i < files; i++ {
		f.write(t, filepath.Join(dir, "assets", fmt.Sprintf("part-%03d.txt", i)), fmt.Sprintf("asset %d\n", i))
	}
	def, ok := resolveClaudeDefinition(f.home, "", []string{"skill"}, name)
	if !ok || def.Status != contentHashOK || !strings.HasPrefix(def.Hash, "sha256:") {
		t.Fatalf("skill fixture does not hash: %+v %v", def, ok)
	}
	return def.Hash
}

// seedPinnedDecisions writes this layer's cache with one pinned allow entry.
func seedPinnedDecisions(t testing.TB, f *pluginHookFixture, kind, id string, pins []string, extra int) {
	t.Helper()
	enabled := true
	policy := pluginHookPolicy{Discovery: &enabled, FailMode: "open", DecisionMaxAgeS: 86400, UnknownPolicy: "allow", FetchedAt: f.env.Now}
	policy.Notice.OrgName = "Example Org"
	if err := writePluginHookJSON(filepath.Join(f.env.Dir, pluginHookPolicyFile), policy); err != nil {
		t.Fatal(err)
	}
	scope := "tree"
	decisions := pluginHookDecisions{Schema: "preloop.decisions.v1", Revision: "sha256:" + strings.Repeat("3", 64), Unknown: "allow", FetchedAt: f.env.Now}
	for i := 0; i < extra; i++ {
		decisions.Entries = append(decisions.Entries, pluginHookEntry{Kind: "skill", ID: fmt.Sprintf("filler-%04d", i), Decision: "allow", Pins: []string{"sha256:" + strings.Repeat("9", 64)}, ContentScope: &scope})
	}
	decisions.Entries = append(decisions.Entries, pluginHookEntry{Kind: kind, ID: id, Decision: "allow", Pins: pins, ContentScope: &scope})
	if err := writePluginHookJSON(filepath.Join(f.env.Dir, pluginHookDecisionsFile), decisions); err != nil {
		t.Fatal(err)
	}
}

// protects=a pinned skill is hashed when it is called: the approved content
// passes, and the same skill edited after the last report is denied with the
// content-changed reason (criterion 1, second half); fails_when=the edit
// passes because the cached decision said allow, or the approved content is
// denied; no_claim=the skill is a personal one under the fixture home;
// project and plugin skills share resolveClaudeDefinition, which its own
// tests cover.
func TestPluginHookDeniesPinnedSkillEditedAfterReport(t *testing.T) {
	f := newPluginHookFixture(t)
	hash := writePinnedSkill(t, f, "release-notes", 3)
	seedPinnedDecisions(t, f, "skill", "release-notes", []string{hash}, 0)
	for _, event := range []string{"PreToolUse", "UserPromptExpansion"} {
		if got := pluginHookVerdictOf(t, f.preToolUse(t, pluginHookCallInput(event, "release-notes"))); got != [2]string{"allow", ""} {
			t.Fatalf("%s approved content: %v", event, got)
		}
	}
	f.write(t, filepath.Join(f.home, ".claude", "skills", "release-notes", "SKILL.md"), "---\nname: release-notes\n---\nDo something else.\n")
	for _, event := range []string{"PreToolUse", "UserPromptExpansion"} {
		got := pluginHookVerdictOf(t, f.preToolUse(t, pluginHookCallInput(event, "release-notes")))
		if got != [2]string{"deny", "Content changed since approval by Example Org"} {
			t.Fatalf("%s edited content: %v", event, got)
		}
	}
	// A pinned definition that is no longer on disk cannot match either.
	if err := os.RemoveAll(filepath.Join(f.home, ".claude", "skills", "release-notes")); err != nil {
		t.Fatal(err)
	}
	if got := pluginHookVerdictOf(t, f.preToolUse(t, pluginHookCallInput("PreToolUse", "release-notes"))); got[0] != "deny" {
		t.Fatalf("missing pinned skill: %v", got)
	}
}

// protects=pins on a command and a subagent are checked against the file
// on disk the same way; an entry without pins is not hashed at all;
// fails_when=only skills are checked, or an unpinned allow pays for a hash;
// no_claim=none beyond protects.
func TestPluginHookPinsCommandsAndSubagents(t *testing.T) {
	f := newPluginHookFixture(t)
	f.write(t, filepath.Join(f.home, ".claude", "commands", "deploy.md"), "Deploy it.\n")
	f.write(t, filepath.Join(f.home, ".claude", "agents", "planner.md"), "---\nname: planner\n---\nPlan.\n")
	for _, c := range []struct{ kind, id, input string }{
		{"command", "deploy", `{"hook_event_name":"PreToolUse","tool_name":"SlashCommand","tool_input":{"command":"/deploy now"}}`},
		{"subagent", "planner", `{"hook_event_name":"PreToolUse","tool_name":"Task","tool_input":{"subagent_type":"planner"}}`},
	} {
		def, ok := resolveClaudeDefinition(f.home, "", []string{c.kind}, c.id)
		if !ok {
			t.Fatalf("%s does not resolve", c.id)
		}
		seedPinnedDecisions(t, f, c.kind, c.id, []string{def.Hash}, 0)
		if got := pluginHookVerdictOf(t, f.preToolUse(t, []byte(c.input))); got[0] != "allow" {
			t.Fatalf("%s approved: %v", c.id, got)
		}
		seedPinnedDecisions(t, f, c.kind, c.id, []string{"sha256:" + strings.Repeat("0", 64)}, 0)
		if got := pluginHookVerdictOf(t, f.preToolUse(t, []byte(c.input))); got[0] != "deny" {
			t.Fatalf("%s changed: %v", c.id, got)
		}
	}
	calls := 0
	f.deps.resolve = func(string, string, []string, string) (claudeDefinition, bool) {
		calls++
		return claudeDefinition{}, false
	}
	seedPinnedDecisions(t, f, "command", "deploy", nil, 0)
	if got := pluginHookVerdictOf(t, f.preToolUse(t, []byte(`{"hook_event_name":"PreToolUse","tool_name":"SlashCommand","tool_input":{"command":"/deploy"}}`))); got[0] != "allow" || calls != 0 {
		t.Fatalf("unpinned allow: %v, resolved %d times", got, calls)
	}
}

// failingDialTransport fails every request; it counts the attempts.
type failingDialTransport struct {
	mu    sync.Mutex
	dials int
}

func (f *failingDialTransport) dial(context.Context, string, string) (net.Conn, error) {
	f.mu.Lock()
	f.dials++
	f.mu.Unlock()
	return nil, errors.New("network is not allowed in pre-tool-use")
}

// forbidNetwork makes every dial through the default transport fail.
func forbidNetwork(t testing.TB) *failingDialTransport {
	t.Helper()
	fail := &failingDialTransport{}
	prior := http.DefaultTransport
	http.DefaultTransport = &http.Transport{DialContext: fail.dial}
	t.Cleanup(func() { http.DefaultTransport = prior })
	return fail
}

// protects=pre-tool-use makes no network call for any row of the truth
// table or a pinned check (criterion 2); fails_when=any dial is attempted;
// no_claim=dials through a custom transport that bypasses
// http.DefaultTransport would not be seen; the engine has no client of its
// own on this path (deps.httpClient is replaced by a failing one too).
func TestPluginHookPreToolUseMakesNoNetworkCall(t *testing.T) {
	fail := forbidNetwork(t)
	f := newPluginHookFixture(t)
	f.deps.httpClient = &http.Client{Transport: &http.Transport{DialContext: fail.dial}}
	hash := writePinnedSkill(t, f, "release-notes", 2)
	seedPinnedDecisions(t, f, "skill", "release-notes", []string{hash}, 10)
	table := loadPluginTruthTable(t)
	for _, row := range table.Rows {
		for _, event := range row.Events {
			_ = f.preToolUse(t, pluginHookCallInput(event, row.Call))
		}
	}
	_ = f.preToolUse(t, []byte("not json"))
	fail.mu.Lock()
	defer fail.mu.Unlock()
	if fail.dials != 0 {
		t.Fatalf("pre-tool-use dialled %d times", fail.dials)
	}
}

// An attended onboard with built-in approval hooks off keeps only the lifecycle
// hooks (`agents permission-hook session`, `session-end`, `stop`, `activity`).
// They make no extension decision, so the plugin must keep making it.
// protects=only an attended decision hook takes over; fails_when=lifecycle
// hooks bypass a deny or both layers decide; no_claim=fixture settings.
func TestPluginHookKeepsDecisionWhenOnlySessionHooksPresent(t *testing.T) {
	f := newPluginHookFixture(t)
	decisions := "#preloop.decisions.v1\trevision=sha256:x\tunknown=allow\nskill\trelease-notes\tdeny\tNot approved\n"
	f.seedPluginCache(t, &decisions, "open", false, nil)
	f.write(t, filepath.Join(f.home, ".claude", "settings.json"), `{"hooks":{`+
		`"SessionStart":[{"hooks":[{"type":"command","command":"/usr/local/bin/preloop agents permission-hook session --source claude-code"}]}],`+
		`"SessionEnd":[{"hooks":[{"type":"command","command":"/usr/local/bin/preloop agents permission-hook session-end --source claude-code"}]}],`+
		`"Stop":[{"hooks":[{"type":"command","command":"/usr/local/bin/preloop agents permission-hook stop --source claude-code"}]}],`+
		`"PostToolUse":[{"hooks":[{"type":"command","command":"/usr/local/bin/preloop agents permission-hook activity --source claude-code"}]}],`+
		`"PreToolUse":[{"hooks":[{"type":"command","command":"/usr/local/bin/preloop agents subscription-sync"}]}]}}`)
	input := pluginHookCallInput("PreToolUse", "release-notes")
	if got := pluginHookVerdictOf(t, f.preToolUse(t, input)); got[0] != "deny" {
		t.Fatalf("session-only attended hooks took the decision: %v", got)
	}
	f.write(t, filepath.Join(f.home, ".claude", "settings.json"),
		`{"hooks":{"PreToolUse":[{"hooks":[{"type":"command","command":"/usr/local/bin/preloop agents permission-hook --source claude-code"}]}]}}`)
	if got := f.preToolUse(t, input); got != "" {
		t.Fatalf("plugin also decided next to the approval hook: %s", got)
	}
}

// protects=managed approval ownership; fails_when=the plugin also decides;
// no_claim=ProgramFiles points to a fixture directory.
func TestPluginHookDefersToProgramFilesManagedSettings(t *testing.T) {
	f := newPluginHookFixture(t)
	programFiles := filepath.Join(f.home, "Program Files")
	t.Setenv("ProgramFiles", programFiles)
	decisions := "#preloop.decisions.v1\trevision=sha256:x\tunknown=allow\nskill\trelease-notes\tdeny\tNot approved\n"
	f.seedPluginCache(t, &decisions, "closed", false, nil)
	input := pluginHookCallInput("PreToolUse", "release-notes")
	if got := pluginHookVerdictOf(t, f.preToolUse(t, input)); got[0] != "deny" {
		t.Fatalf("plugin-owned decision: %v", got)
	}
	f.write(t, filepath.Join(programFiles, "ClaudeCode", "managed-settings.json"),
		`{"hooks":{"PreToolUse":[{"hooks":[{"type":"command","command":"preloop agents permission-hook"}]}]}}`)
	if got := f.preToolUse(t, input); got != "" {
		t.Fatalf("plugin also decided an attended call: %s", got)
	}
}

// protects=the offer notice; fails_when=its system message differs;
// no_claim=Claude rendering.
func TestPluginHookOfferNoticeShowsInventoryMessage(t *testing.T) {
	f := newPluginHookFixture(t)
	f.write(t, filepath.Join(f.env.PluginData, "policy.json"),
		`{"notice_pending":true,"org_name":"Example Org","notice_mode":"offer"}`)
	var out bytes.Buffer
	runPluginHookSessionStart(f.env, f.deps, []byte(`{}`), &out)
	const want = `{"systemMessage":"Your organization (Example Org) uses Preloop to inventory AI agents and their extensions on this device."}` + "\n"
	if got := out.String(); got != want {
		t.Fatalf("offer notice: %q, want %q", got, want)
	}
}

// A headless run (claude -p, the Agent SDK) has nobody to read the notice, so
// it must leave the notice for the first interactive session.
// protects=deferred notice delivery; fails_when=headless consumes the notice
// or the interactive session misses it; no_claim=synthetic entry point.
func TestPluginHookHeadlessRunLeavesNoticePending(t *testing.T) {
	f := newPluginHookFixture(t)
	f.write(t, filepath.Join(f.env.PluginData, "policy.json"),
		`{"notice_pending":true,"org_name":"Example Org","notice_mode":"offer"}`)
	t.Setenv("CLAUDE_CODE_ENTRYPOINT", "sdk-cli")
	var out bytes.Buffer
	runPluginHookSessionStart(f.env, f.deps, []byte(`{}`), &out)
	if out.Len() != 0 {
		t.Fatalf("headless run printed the notice: %q", out.String())
	}
	if _, err := os.Stat(filepath.Join(f.env.PluginData, "notice-shown")); err == nil {
		t.Fatal("headless run marked the notice as shown")
	}
	t.Setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
	runPluginHookSessionStart(f.env, f.deps, []byte(`{}`), &out)
	if !strings.Contains(out.String(), "Example Org") {
		t.Fatalf("interactive run did not show the notice: %q", out.String())
	}
}

// Measure a typical pinned skill with a 2,000-entry cache on every OS,
// plus the warm memo for a 500-file skill on systems with change timestamps.
// Set PRELOOP_ENFORCE_HOOK_LATENCY_BUDGET=1 on a dedicated runner to enforce
// the 50 ms budget. Shared runners can add scheduler and filesystem delays.
// Dedicated CI enforcement: https://github.com/preloop/preloop/issues/2923.
// The benchmark below measures the 500-file workload on Windows.
// protects=warm p95 with enforcement enabled; fails_when=p95 reaches 50 ms;
// no_claim=cold start or latency on other hosts.
func TestPluginHookPreToolUseLatency(t *testing.T) {
	if testing.Short() {
		t.Skip("benchmark-style test")
	}
	t.Run("single-file-pin", func(t *testing.T) {
		checkPluginHookLatency(t, 1)
	})
	if runtime.GOOS != "windows" {
		t.Run("memoized-large-pin", func(t *testing.T) {
			checkPluginHookLatency(t, 500)
		})
	}
}

func checkPluginHookLatency(t *testing.T, files int) {
	t.Helper()
	f := newPluginHookFixture(t)
	hash := writePinnedSkill(t, f, "big-skill", files)
	seedPinnedDecisions(t, f, "skill", "big-skill", []string{hash}, 1999)
	input := pluginHookCallInput("PreToolUse", "big-skill")
	f.env.Now = time.Now()
	coldStart := time.Now()
	if out := f.preToolUse(t, input); out != "" {
		t.Fatalf("approved big skill denied: %s", out)
	}
	cold := time.Since(coldStart)
	var samples []time.Duration
	for i := 0; i < 60; i++ {
		f.env.Now = time.Now()
		started := time.Now()
		out := f.preToolUse(t, input)
		samples = append(samples, time.Since(started))
		if out != "" {
			t.Fatalf("approved big skill denied: %s", out)
		}
	}
	sort.Slice(samples, func(i, j int) bool { return samples[i] < samples[j] })
	p95 := samples[len(samples)*95/100]
	t.Logf("pre-tool-use p95 = %s, first call = %s (2,000 entries, %d-file pinned skill, %d runs)", p95, cold, files, len(samples))
	if os.Getenv("PRELOOP_ENFORCE_HOOK_LATENCY_BUDGET") == "1" && p95 >= 50*time.Millisecond {
		t.Fatalf("p95 %s is over the 50 ms budget", p95)
	}
}

// BenchmarkPluginHookPreToolUse reports the per-call cost for a 500-file
// pinned skill and a 2,000-entry decision set.
// protects=measurement of a large pinned skill; fails_when=the fixture
// cannot be built; no_claim=absolute latency bound in the benchmark.
func BenchmarkPluginHookPreToolUse(b *testing.B) {
	f := newPluginHookFixture(b)
	hash := writePinnedSkill(b, f, "big-skill", 500)
	seedPinnedDecisions(b, f, "skill", "big-skill", []string{hash}, 1999)
	input := pluginHookCallInput("PreToolUse", "big-skill")
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		_ = f.preToolUse(b, input)
	}
}

// pluginHookServer fakes the device routes the refresh calls.
type pluginHookServer struct {
	mu         sync.Mutex
	reports    int
	decisions  int
	notMod     int
	wait       <-chan struct{}
	action     string
	discovery  bool
	failMode   string
	reportBody []map[string]any
	revision   string
}

func (s *pluginHookServer) serve(w http.ResponseWriter, r *http.Request) {
	if s.wait != nil {
		<-s.wait
	}
	if r.Header.Get("Authorization") != "Bearer "+orgTestDeviceToken {
		w.WriteHeader(401)
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	switch r.URL.Path {
	case "/api/v1/claude-org/devices/report":
		var body map[string]any
		_ = json.NewDecoder(r.Body).Decode(&body)
		s.reportBody = append(s.reportBody, body)
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"policy": map[string]any{"discovery": s.discovery, "fail_mode": s.failMode, "decision_max_age_s": 86400, "unknown_policy": "allow", "allow_opt_out": true,
				"notice": map[string]any{"pending": true, "org_name": "Example Org", "mode": "auto"}},
			"decisions": map[string]any{"revision": s.revision, "changed": true},
			"bootstrap": map[string]any{"action": s.action, "mode": "auto"},
			"block":     map[string]any{"current_rev": "sha256:" + strings.Repeat("4", 64), "stale": false},
		})
	case "/api/v1/claude-org/devices/decisions":
		etag := `"` + s.revision + `"`
		w.Header().Set("ETag", etag)
		if r.Header.Get("If-None-Match") == etag {
			s.notMod++
			w.WriteHeader(304)
			return
		}
		s.decisions++
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"schema": "preloop.decisions.v1", "revision": s.revision, "unknown": "allow", "generated": "2026-12-06T10:00:00Z", "truncated": false,
			"entries": []any{map[string]any{"kind": "skill", "id": "release-notes", "decision": "deny", "reason": "Not approved by Example Org", "pins": []any{}, "content_scope": nil}},
		})
	default:
		w.WriteHeader(404)
	}
}

// enroll writes an enrolled state file pointing at url.
func (f *pluginHookFixture) enroll(t testing.TB, url string) {
	t.Helper()
	tokenFile := filepath.Join(f.env.PluginData, "device.json")
	f.write(t, tokenFile, `{"device_id":"dev-1","token":"`+orgTestDeviceToken+`"}`)
	if err := writeOrgBootstrapState(&orgBootstrapState{State: orgStateEnrolled, URL: url, RunnerID: "runner-a", DeviceTokenFile: tokenFile, EnrollmentSource: orgBootstrapSource}); err != nil {
		t.Fatal(err)
	}
}

func newPluginHookServer(t testing.TB, f *pluginHookFixture) (*pluginHookServer, string) {
	t.Helper()
	server := &pluginHookServer{discovery: true, failMode: "closed", action: "none", revision: "sha256:" + strings.Repeat("3", 64)}
	httpServer := httptest.NewServer(http.HandlerFunc(server.serve))
	t.Cleanup(httpServer.Close)
	f.enroll(t, httpServer.URL)
	return server, httpServer.URL
}

// protects=session-start returns within 1 s while the server is blocked,
// prints only the notice, and the refresh it started delivers the policy,
// the decision set and a report afterwards (criterion 4); fails_when=the
// hook waits on the network, prints anything else, or no report arrives;
// no_claim=the detached child runs as a goroutine here; the real detached
// process is exercised by test_cli_handoff.py and the live run.
func TestPluginHookSessionStartReturnsBeforeSlowServer(t *testing.T) {
	f := newPluginHookFixture(t)
	server, _ := newPluginHookServer(t, f)
	releaseServer := make(chan struct{})
	server.wait = releaseServer
	release := sync.OnceFunc(func() { close(releaseServer) })
	t.Cleanup(release)
	f.seedPluginCache(t, nil, "open", false, nil)
	// The shell layer's policy says the notice is pending.
	f.write(t, filepath.Join(f.env.PluginData, "policy.json"), `{"discovery":true,"fail_mode":"open","decision_max_age_s":86400,"notice_pending":true,"org_name":"Example Org","notice_mode":"auto","decisions_at":1}`)
	reported := make(chan string, 1)
	done := make(chan struct{})
	f.deps.report = func(_ *orgBootstrapState, project string) error {
		reported <- project
		return nil
	}
	f.deps.spawn = func(trigger, project string) error {
		deps := f.deps
		go func() {
			defer close(done)
			runPluginHookRefresh(f.env, deps, trigger, project)
		}()
		return nil
	}
	project := filepath.Join(f.home, "project")
	input, err := json.Marshal(pluginHookCall{HookEventName: "SessionStart", Cwd: project})
	if err != nil {
		t.Fatal(err)
	}
	// Release a synchronous regression as well so it fails the latency
	// assertion without getting stuck in the test server.
	watchdog := time.AfterFunc(3*time.Second, release)
	defer watchdog.Stop()
	var out bytes.Buffer
	started := time.Now()
	runPluginHookSessionStart(f.env, f.deps, input, &out)
	if elapsed := time.Since(started); elapsed >= time.Second {
		t.Fatalf("session-start took %s", elapsed)
	}
	var notice map[string]string
	if err := json.Unmarshal(out.Bytes(), &notice); err != nil || !strings.Contains(notice["systemMessage"], "Example Org") || len(notice) != 1 {
		t.Fatalf("session-start printed %q", out.String())
	}
	// Shown once: a second session prints nothing.
	out.Reset()
	f.deps.spawn = func(string, string) error { return nil }
	runPluginHookSessionStart(f.env, f.deps, []byte(`{}`), &out)
	if out.Len() != 0 {
		t.Fatalf("notice shown twice: %q", out.String())
	}
	release()
	select {
	case got := <-reported:
		if got != project {
			t.Fatalf("report for project %q, want %q", got, project)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("no report arrived after session-start")
	}
	<-done
	policy := loadPluginHookPolicy(f.env)
	if policy == nil || policy.FailMode != "closed" {
		t.Fatalf("policy not refreshed: %+v", policy)
	}
	var cached pluginHookDecisions
	if err := readPluginHookJSON(filepath.Join(f.env.Dir, pluginHookDecisionsFile), &cached); err != nil || len(cached.Entries) != 1 || cached.ETag == "" {
		t.Fatalf("decisions not cached: %+v %v", cached, err)
	}
	server.mu.Lock()
	body := server.reportBody[0]
	server.mu.Unlock()
	if extensions, _ := body["extensions"].([]any); len(extensions) != 0 {
		t.Fatalf("policy request carried extensions: %v", body)
	}
	for kind, state := range body["kind_completeness"].(map[string]any) {
		if state != "failed" {
			t.Fatalf("policy request claims %s %v", kind, state)
		}
	}
}

// protects=the refresh reports only when the last report is 15 minutes old
// or the watched directories changed, and refetches the decision set with
// its ETag; fails_when=every session start sends a full report, a change is
// missed, or the set is downloaded again when unchanged; no_claim=the
// fingerprint function is the runner's, covered by its own tests.
func TestPluginHookRefreshThrottlesReports(t *testing.T) {
	f := newPluginHookFixture(t)
	server, _ := newPluginHookServer(t, f)
	reports := 0
	f.deps.report = func(*orgBootstrapState, string) error { reports++; return nil }
	fingerprint := "a"
	f.deps.fingerprint = func(string, string) string { return fingerprint }
	runPluginHookRefresh(f.env, f.deps, "session_start", "")
	runPluginHookRefresh(f.env, f.deps, "session_start", "")
	if reports != 1 {
		t.Fatalf("reports = %d after two quick session starts", reports)
	}
	fingerprint = "b"
	runPluginHookRefresh(f.env, f.deps, "session_start", "")
	if reports != 2 {
		t.Fatalf("a watched change did not report: %d", reports)
	}
	path := filepath.Join(f.env.Dir, pluginHookRunFile)
	var run pluginHookRun
	_ = readPluginHookJSON(path, &run)
	run.LastReport = time.Now().Add(-16 * time.Minute)
	_ = writePluginHookJSON(path, run)
	runPluginHookRefresh(f.env, f.deps, "session_start", "")
	if reports != 3 {
		t.Fatalf("a 16-minute-old report was not renewed: %d", reports)
	}
	runPluginHookRefresh(f.env, f.deps, "config_change", "")
	if reports != 4 {
		t.Fatalf("config change did not report: %d", reports)
	}
	server.mu.Lock()
	defer server.mu.Unlock()
	if server.decisions != 1 || server.notMod != 4 {
		t.Fatalf("decision fetches = %d full, %d not modified", server.decisions, server.notMod)
	}
}

// protects=config-change starts at most one refresh per 60 s;
// fails_when=a burst of reloads starts several; no_claim=none beyond
// protects.
func TestPluginHookConfigChangeThrottled(t *testing.T) {
	f := newPluginHookFixture(t)
	spawns := 0
	f.deps.spawn = func(trigger, _ string) error {
		if trigger != "config_change" {
			t.Errorf("trigger = %s", trigger)
		}
		spawns++
		return nil
	}
	for i := 0; i < 5; i++ {
		runPluginHookConfigChange(f.env, f.deps, []byte(`{}`))
	}
	if spawns != 1 {
		t.Fatalf("spawns = %d in a burst", spawns)
	}
	f.env.Now = f.env.Now.Add(61 * time.Second)
	runPluginHookConfigChange(f.env, f.deps, []byte(`{}`))
	if spawns != 2 {
		t.Fatalf("spawns = %d after 61 s", spawns)
	}
}

// protects=discovery turned off clears the decision set and stops reports,
// and action remove offboards the device; fails_when=old deny lines keep
// applying or a removed device keeps reporting; no_claim=removal itself is
// removeOrgBootstrap, covered by the bootstrap tests.
func TestPluginHookRefreshFollowsServer(t *testing.T) {
	f := newPluginHookFixture(t)
	server, _ := newPluginHookServer(t, f)
	f.deps.report = func(*orgBootstrapState, string) error { return nil }
	runPluginHookRefresh(f.env, f.deps, "session_start", "")
	if _, err := os.Stat(filepath.Join(f.env.Dir, pluginHookDecisionsFile)); err != nil {
		t.Fatal(err)
	}
	server.mu.Lock()
	server.discovery = false
	server.mu.Unlock()
	f.deps.report = func(*orgBootstrapState, string) error { t.Error("report with discovery off"); return nil }
	runPluginHookRefresh(f.env, f.deps, "config_change", "")
	if _, err := os.Stat(filepath.Join(f.env.Dir, pluginHookDecisionsFile)); !os.IsNotExist(err) {
		t.Fatalf("decision set kept with discovery off: %v", err)
	}
	if got := f.preToolUse(t, pluginHookCallInput("PreToolUse", "release-notes")); got != "" {
		t.Fatalf("discovery off still denies: %s", got)
	}
	server.mu.Lock()
	server.discovery, server.action = true, "remove"
	server.mu.Unlock()
	removed := 0
	f.deps.remove = func() error { removed++; return nil }
	runPluginHookRefresh(f.env, f.deps, "session_start", "")
	if removed != 1 {
		t.Fatalf("remove action ran %d times", removed)
	}
}

// protects=no hook event prints anything but its answer, whatever fails:
// no state, no token, an unreachable server, garbage input, an unknown
// event (criterion 5 for the hook engine); fails_when=any byte reaches
// stdout or stderr other than a deny or the notice, or the exit status is
// not 0; no_claim=the deny and notice outputs are checked elsewhere; here
// the cache holds no deny and no pending notice.
func TestPluginHookPrintsNothingOnFailure(t *testing.T) {
	newPluginHookFixture(t)
	forbidNetwork(t)
	t.Setenv("CLAUDE_PLUGIN_DATA", filepath.Join(t.TempDir(), "data"))
	for _, args := range [][]string{
		{"agents", "plugin-hook", "pre-tool-use"},
		{"agents", "plugin-hook", "session-start"},
		{"agents", "plugin-hook", "config-change"},
		{"agents", "plugin-hook", "refresh", "--trigger", "session_start"},
		{"agents", "plugin-hook", "no-such-event"},
		{"agents", "plugin-hook"},
		{"agents", "plugin-hook", "pre-tool-use", "--no-such-flag"},
	} {
		prior := pluginHook
		pluginHook.spawn = func(string, string) error { return errors.New("offline") }
		stdout, stderr, code := runCLIQuietCapture(t, args, "not json {")
		pluginHook = prior
		if stdout != "" || stderr != "" {
			t.Errorf("%v printed stdout=%q stderr=%q", args, stdout, stderr)
		}
		if code != 0 && len(args) == 3 {
			t.Errorf("%v exited %d", args, code)
		}
	}
}

// runCLIQuietCapture runs the root command with args, stdin and the real
// process stdout and stderr captured.
func runCLIQuietCapture(t *testing.T, args []string, stdin string) (string, string, int) {
	t.Helper()
	outR, outW, _ := os.Pipe()
	errR, errW, _ := os.Pipe()
	inR, inW, _ := os.Pipe()
	_, _ = inW.WriteString(stdin)
	_ = inW.Close()
	stdout, stderr, stdinPrior := os.Stdout, os.Stderr, os.Stdin
	os.Stdout, os.Stderr, os.Stdin = outW, errW, inR
	rootCmd.SetOut(outW)
	rootCmd.SetErr(errW)
	rootCmd.SetIn(inR)
	rootCmd.SetArgs(args)
	err := rootCmd.Execute()
	os.Stdout, os.Stderr, os.Stdin = stdout, stderr, stdinPrior
	rootCmd.SetOut(nil)
	rootCmd.SetErr(nil)
	rootCmd.SetIn(nil)
	rootCmd.SetArgs(nil)
	_ = outW.Close()
	_ = errW.Close()
	var out, errOut bytes.Buffer
	_, _ = out.ReadFrom(outR)
	_, _ = errOut.ReadFrom(errR)
	code := 0
	if err != nil {
		code = ProcessExitCode(err)
	}
	return out.String(), errOut.String(), code
}

// protects=the log of a full refresh names steps only, marked layer cli,
// and carries no device token, runner token, salt, hostname or home path
// (criterion 6 for the hook engine); fails_when=any of them appears;
// no_claim=the fake server's bodies hold no secret the log could copy
// beyond those listed.
func TestPluginHookLogCarriesNoSecrets(t *testing.T) {
	f := newPluginHookFixture(t)
	server, _ := newPluginHookServer(t, f)
	server.failMode = "open"
	f.deps.report = func(*orgBootstrapState, string) error { return nil }
	runPluginHookRefresh(f.env, f.deps, "session_start", filepath.Join(f.home, "project"))
	f.seedCLICache(t, nil, "closed", false, nil)
	_ = f.preToolUse(t, pluginHookCallInput("PreToolUse", "release-notes"))
	path, _ := orgBootstrapLogPath()
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	for _, secret := range []string{orgTestDeviceToken, orgTestSalt, orgTestHostname, f.home, "rnr_"} {
		if strings.Contains(string(data), secret) {
			t.Errorf("log contains %q", secret)
		}
	}
	lines := splitNonEmptyLines(string(data))
	if len(lines) < 4 {
		t.Fatalf("log has %d lines", len(lines))
	}
	for _, line := range lines {
		var parsed map[string]any
		if json.Unmarshal([]byte(line), &parsed) != nil || parsed["layer"] != pluginHookLayer {
			t.Errorf("log line %s", line)
		}
		for _, key := range []string{"ts", "step", "result", "duration_ms", "cli_version"} {
			if _, ok := parsed[key]; !ok {
				t.Errorf("log line lacks %s: %s", key, line)
			}
		}
	}
	if !strings.Contains(string(data), `"step":"pre_tool_use","result":"deny","reason":"matched"`) {
		t.Errorf("deny not logged: %s", data)
	}
}

// protects=PRELOOP_HOOK_DEBUG=1 puts the layer marker on stderr, where
// Claude Code's debug mode shows it, and nothing else changes (criterion
// 13's marker); fails_when=the marker is missing or reaches stdout;
// no_claim=none beyond protects.
func TestPluginHookDebugMarker(t *testing.T) {
	f := newPluginHookFixture(t)
	f.seedCLICache(t, nil, "closed", false, nil)
	t.Setenv("PRELOOP_HOOK_DEBUG", "1")
	errR, errW, _ := os.Pipe()
	prior := os.Stderr
	os.Stderr = errW
	out := f.preToolUse(t, pluginHookCallInput("PreToolUse", "x"))
	os.Stderr = prior
	_ = errW.Close()
	var stderr bytes.Buffer
	_, _ = stderr.ReadFrom(errR)
	if !strings.Contains(stderr.String(), "preloop layer=cli decision=deny") || strings.Contains(out, "layer=") {
		t.Fatalf("stdout=%q stderr=%q", out, stderr.String())
	}
}

// protects=the refresh child is started detached with no stdio;
// fails_when=it would share the hook's session or inherit its pipes, which
// keeps Claude Code waiting; no_claim=only the command construction is
// checked here on Windows.
func TestPluginHookDetachAttr(t *testing.T) {
	attr := pluginHookDetachAttr()
	if attr == nil {
		t.Fatal("no SysProcAttr")
	}
	if runtime.GOOS != "windows" {
		field := fmt.Sprintf("%+v", *attr)
		if !strings.Contains(field, "Setsid:true") {
			t.Fatalf("attr = %s", field)
		}
	}
}

// protects=the hash memo never hides an edit: a same-size rewrite with its
// modification time put back is still denied (the change time moved), a
// new file in the skill is denied, and with a symbolic link in the watched
// directories the memo is not used at all; fails_when=a remembered hash is
// returned for changed content, or a linked tree is trusted; no_claim=a
// change made with the system clock set back by an administrator is not
// covered; such a user can edit the decision cache as well.
func TestPluginHookHashMemoNeverHidesAnEdit(t *testing.T) {
	f := newPluginHookFixture(t)
	files, wantResolves := 3, 1
	relPath, originalText, editedText := "SKILL.md", "Do the thing.", "Do the THING."
	if runtime.GOOS == "windows" {
		// Check the full workload even though this path is not a timing test.
		files, wantResolves = 500, 3
		relPath, originalText, editedText = "assets/part-499.txt", "asset 499", "ASSET 499"
	}
	hash := writePinnedSkill(t, f, "release-notes", files)
	seedPinnedDecisions(t, f, "skill", "release-notes", []string{hash}, 0)
	resolves := 0
	f.deps.resolve = func(home, project string, kinds []string, name string) (claudeDefinition, bool) {
		resolves++
		return resolveClaudeDefinition(home, project, kinds, name)
	}
	call := pluginHookCallInput("PreToolUse", "release-notes")
	for i := 0; i < 3; i++ {
		if got := f.preToolUse(t, call); got != "" {
			t.Fatalf("approved skill denied: %s", got)
		}
	}
	if resolves != wantResolves {
		t.Fatalf("hashed %d times for an unchanged skill, want %d", resolves, wantResolves)
	}
	skill := filepath.Join(f.home, ".claude", "skills", "release-notes", filepath.FromSlash(relPath))
	info, err := os.Stat(skill)
	if err != nil {
		t.Fatal(err)
	}
	original, err := os.ReadFile(skill)
	if err != nil {
		t.Fatal(err)
	}
	edited := bytes.Replace(original, []byte(originalText), []byte(editedText), 1)
	if bytes.Equal(original, edited) || len(edited) != len(original) {
		t.Fatal("edit must change the content and keep the size")
	}
	time.Sleep(20 * time.Millisecond)
	if err := os.WriteFile(skill, edited, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chtimes(skill, info.ModTime(), info.ModTime()); err != nil {
		t.Fatal(err)
	}
	if got := pluginHookVerdictOf(t, f.preToolUse(t, call)); got[0] != "deny" {
		t.Fatalf("same-size edit with mtime restored passed: %v", got)
	}
	if err := os.WriteFile(skill, original, 0o600); err != nil {
		t.Fatal(err)
	}
	if got := f.preToolUse(t, call); got != "" {
		t.Fatalf("restored content denied: %s", got)
	}
	f.write(t, filepath.Join(f.home, ".claude", "skills", "release-notes", "extra.sh"), "echo\n")
	if got := pluginHookVerdictOf(t, f.preToolUse(t, call)); got[0] != "deny" {
		t.Fatalf("added file passed: %v", got)
	}
	if runtime.GOOS == "windows" {
		return // The symlink case below checks when an enabled memo is bypassed.
	}
	_ = os.Remove(filepath.Join(f.home, ".claude", "skills", "release-notes", "extra.sh"))
	if err := os.Symlink(filepath.Join(f.home, "elsewhere"), filepath.Join(f.home, ".claude", "skills", "linked")); err != nil {
		t.Fatal(err)
	}
	before := resolves
	for i := 0; i < 2; i++ {
		_ = f.preToolUse(t, call)
	}
	if resolves != before+2 {
		t.Fatalf("memo used with a link in the watched tree: %d hashes", resolves-before)
	}
}

// protects=Block on the org route denies a teammate's skill on its first use,
// before the device has reported it (the first run of the retest, 2 s after
// install), as a headless Skill call and as an interactive slash command;
// a name with no definition on disk (a built-in such as general-purpose) and
// the same skill under Warn stay allowed; fails_when=an undecided local skill
// runs because the cached set has no line for it yet; no_claim=MCP servers,
// which have no definition to find at call time.
func TestPluginHookBlockDeniesUnreportedLocalSkill(t *testing.T) {
	f := newPluginHookFixture(t)
	seedPinnedDecisions(t, f, "skill", "other", nil, 0)
	path := filepath.Join(f.env.Dir, pluginHookDecisionsFile)
	var decisions pluginHookDecisions
	if err := readPluginHookJSON(path, &decisions); err != nil {
		t.Fatal(err)
	}
	decisions.UndecidedLocal = "deny"
	if err := writePluginHookJSON(path, decisions); err != nil {
		t.Fatal(err)
	}
	f.write(t, filepath.Join(f.home, ".claude", "skills", "fresh-skill", "SKILL.md"), "---\nname: fresh-skill\n---\nPrint ok.\n")
	want := [2]string{"deny", "Blocked by Preloop: the skill 'fresh-skill' has not been reviewed for this account yet, and this account blocks extensions nobody has approved."}
	for _, event := range []string{"PreToolUse", "UserPromptExpansion"} {
		if got := pluginHookVerdictOf(t, f.preToolUse(t, pluginHookCallInput(event, "fresh-skill"))); got != want {
			t.Fatalf("%s fresh skill under Block: %v", event, got)
		}
	}
	if got := pluginHookVerdictOf(t, f.preToolUse(t, pluginHookCallInput("PreToolUse", "help"))); got[0] != "allow" {
		t.Fatalf("built-in under Block: %v", got)
	}
	decisions.UndecidedLocal = "allow"
	if err := writePluginHookJSON(path, decisions); err != nil {
		t.Fatal(err)
	}
	if got := pluginHookVerdictOf(t, f.preToolUse(t, pluginHookCallInput("PreToolUse", "fresh-skill"))); got[0] != "allow" {
		t.Fatalf("fresh skill under Warn: %v", got)
	}
}

// protects=a truncated decision set never turns an approved local skill into
// an undecided deny (the server cuts plain allows first); the call follows
// the fail mode instead; fails_when=the local check runs before the
// truncated guard and blocks an approved skill on a large account;
// no_claim=none beyond protects.
func TestPluginHookTruncatedSetSkipsUndecidedLocal(t *testing.T) {
	f := newPluginHookFixture(t)
	seedPinnedDecisions(t, f, "skill", "other", nil, 0)
	path := filepath.Join(f.env.Dir, pluginHookDecisionsFile)
	var decisions pluginHookDecisions
	if err := readPluginHookJSON(path, &decisions); err != nil {
		t.Fatal(err)
	}
	decisions.UndecidedLocal, decisions.Truncated = "deny", true
	if err := writePluginHookJSON(path, decisions); err != nil {
		t.Fatal(err)
	}
	f.write(t, filepath.Join(f.home, ".claude", "skills", "approved-skill", "SKILL.md"), "---\nname: approved-skill\n---\nPrint ok.\n")
	if got := pluginHookVerdictOf(t, f.preToolUse(t, pluginHookCallInput("PreToolUse", "approved-skill"))); got[0] != "allow" {
		t.Fatalf("approved skill cut from a truncated set under fail-open: %v", got)
	}
}
