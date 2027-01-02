package cmd

import (
	"encoding/json"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
)

// hookCommandCorpus is shared with the server's matcher, see
// backend/tests/test_preloop_hook_commands.py.
type hookCommandCorpus struct {
	Arguments   []string `json:"arguments"`
	Executables []struct {
		Text  string `json:"text"`
		Place string `json:"place"`
	} `json:"executables"`
	Foreign []string `json:"foreign"`
}

func readHookCommandCorpus(t *testing.T) hookCommandCorpus {
	t.Helper()
	data, err := os.ReadFile("testdata/preloop-hook-commands.json")
	if err != nil {
		t.Fatal(err)
	}
	var corpus hookCommandCorpus
	if err := json.Unmarshal(data, &corpus); err != nil {
		t.Fatal(err)
	}
	if len(corpus.Arguments) == 0 || len(corpus.Executables) == 0 || len(corpus.Foreign) == 0 {
		t.Fatal("empty corpus")
	}
	return corpus
}

// protects=a hook is reported as Preloop's own only when the whole command is;
// fails_when=anything is appended, prepended or expanded around a Preloop hook;
// no_claim=which program an absolute path named preloop really is.
func TestOnlyAWholePreloopHookCommandIsPreloops(t *testing.T) {
	corpus := readHookCommandCorpus(t)
	scan := &extensionScan{home: "/home/example"}
	for _, command := range corpus.Foreign {
		if scan.hookCommand(command, "user").PreloopManaged {
			t.Errorf("reported as Preloop's own: %q", command)
		}
	}
	for _, executable := range corpus.Executables {
		for _, arguments := range corpus.Arguments {
			command := executable.Text + " " + arguments
			if got := scan.hookCommand(command, "user").PreloopManaged; got != (executable.Place != "no") {
				t.Errorf("%q: managed=%v, place=%s", command, got, executable.Place)
				break
			}
		}
	}
}

// hookCommandsIn returns every command of every hook file under dir, whatever
// key and nesting the agent uses.
func hookCommandsIn(t *testing.T, dir string) []string {
	t.Helper()
	var found []string
	var walk func(value any)
	walk = func(value any) {
		switch v := value.(type) {
		case []any:
			for _, one := range v {
				walk(one)
			}
		case map[string]any:
			for key, one := range v {
				if text, ok := one.(string); ok && (key == "command" || key == "bash" || key == "powershell") {
					found = append(found, text)
				}
				walk(one)
			}
		}
	}
	err := filepath.WalkDir(dir, func(path string, entry fs.DirEntry, err error) error {
		if err != nil || entry.IsDir() || filepath.Ext(path) != ".json" {
			return err
		}
		data, err := os.ReadFile(path)
		if err != nil {
			return err
		}
		var doc map[string]any
		if json.Unmarshal(data, &doc) == nil {
			walk(doc["hooks"])
		}
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	return found
}

// protects=every hook command an installer writes is recognised as Preloop's
// own; fails_when=an installer gains a command, flag or quoting the matcher
// does not know, a permission source gains no installer here, or the matcher
// keeps a command nothing writes; no_claim=the two writers outside the CLI,
// which backend/tests/test_preloop_hook_commands.py reads.
func TestEveryInstalledHookCommandIsRecognised(t *testing.T) {
	const posix = "/home/jane/.local/bin/preloop"
	const spaced = "/opt/Example's Tools/preloop"
	const windows = `C:\Program Files\Preloop\preloop.exe`
	previous := hookExecutablePath
	t.Cleanup(func() { hookExecutablePath = previous })

	written := map[string]bool{}
	check := func(command string) {
		t.Helper()
		if preloopHookProgram(command) == "" {
			t.Errorf("an installer writes a command the matcher does not know: %q", command)
			return
		}
		for _, arguments := range preloopHookArguments {
			if strings.HasSuffix(command, " "+arguments) {
				written[arguments] = true
			}
		}
	}

	agents := map[string]AgentConfig{
		permissionSourceClaudeCode: {Name: "Claude Code"},
		permissionSourceCodexCLI:   {Name: "Codex CLI"},
		permissionSourceCursor:     {Name: "Cursor"},
		permissionSourceCopilotCLI: {Name: "Copilot CLI"},
		permissionSourceDevinCLI:   {Name: "Devin"},
		// A plugin inside OpenCode gates its tools; there is no hook command.
		permissionSourceOpenCode: {},
	}
	source, err := os.ReadFile("agents_permission_hook.go")
	if err != nil {
		t.Fatal(err)
	}
	for _, match := range regexp.MustCompile(`permissionSource\w+\s*= "(\w+)"`).FindAllStringSubmatch(string(source), -1) {
		if _, ok := agents[match[1]]; !ok {
			t.Errorf("permission source %q has no installer in this test", match[1])
		}
	}

	for name, agent := range agents {
		if agent.Name == "" {
			continue
		}
		if permissionSourceForAgent(agent) != name {
			t.Fatalf("%s: wrong agent %q", name, agent.Name)
		}
		home := testenv.SetTempHome(t)
		for _, variable := range []string{"CODEX_HOME", "COPILOT_HOME", "CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME"} {
			t.Setenv(variable, "")
		}
		pointManagedSettings(t)
		hookExecutablePath = func() (string, error) { return posix, nil }
		for _, step := range []error{
			installApprovalHooks(agent, "https://preloop.example", "agt_synthetic", nil),
			installCopilotUsageHooks(agent, nil),
			installCursorUsageHooks(agent, false, nil),
		} {
			if step != nil {
				t.Fatalf("%s: %v", name, step)
			}
		}
		commands := hookCommandsIn(t, home)
		if err := installCursorUsageHooks(agent, true, nil); err != nil {
			t.Fatal(err)
		}
		if name == permissionSourceClaudeCode {
			if err := installClaudeSubscriptionHooks(filepath.Join(home, ".claude", "settings.json")); err != nil {
				t.Fatal(err)
			}
		}
		commands = append(commands, hookCommandsIn(t, home)...)
		if len(commands) == 0 {
			t.Fatalf("%s: no hook was written", name)
		}
		for _, command := range commands {
			check(command)
		}
	}

	// Settings an organization manages.
	for platform, executable := range map[string]string{"darwin": spaced, "linux": posix, "windows": windows} {
		command, _, err := managedClaudeHookInvocation(platform, executable)
		if err != nil {
			t.Fatal(err)
		}
		check(command)
	}
	var fix struct {
		Hooks map[string][]managedHookGroup `json:"hooks"`
	}
	if err := json.Unmarshal([]byte(orgHookFix()), &fix); err != nil {
		t.Fatal(err)
	}
	for _, groups := range fix.Hooks {
		for _, group := range groups {
			for _, hook := range group.Hooks {
				check(hook.Command)
			}
		}
	}

	for _, arguments := range preloopHookArguments {
		// Flow and employee homes are written by the server and its plugin.
		if !written[arguments] && !strings.Contains(arguments, "--require-flow-credential") {
			t.Errorf("trusted, but no installer writes it: %q", arguments)
		}
	}

	// The spelling of each agent on the other system.
	hookExecutablePath = func() (string, error) { return windows, nil }
	codex, err := codexHookExecutable("windows", windows)
	if err != nil {
		t.Fatal(err)
	}
	for _, arguments := range preloopHookArguments {
		check(copilotHookInvocationFor("windows", arguments))
		check(codex + " " + arguments)
		check(claudeHookExecutableFor("windows", windows) + " " + arguments)
		check(claudeHookExecutableFor("linux", spaced) + " " + arguments)
	}
	hookExecutablePath = func() (string, error) { return "", os.ErrNotExist }
	check(copilotHookInvocationFor("windows", "usage hook --from copilot"))
	check(copilotHookInvocationFor("linux", "usage hook --from copilot"))
}

// protects=the matcher, the shared test data and the installers hold one list;
// fails_when=a command is added to one of them only.
func TestPreloopHookArgumentsMatchTheSharedList(t *testing.T) {
	want := slices.Clone(readHookCommandCorpus(t).Arguments)
	got := slices.Clone(preloopHookArguments)
	slices.Sort(want)
	slices.Sort(got)
	if !slices.Equal(got, want) {
		t.Fatalf("matcher and testdata differ:\n%q\n%q", got, want)
	}
}
