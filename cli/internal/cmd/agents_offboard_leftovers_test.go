package cmd

import (
	"os"
	"path/filepath"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
)

// protects=offboarding Claude Code removes the plugin bundle, its session
// hand-off files and note spools/locks, and an empty enrollment state
// directory, and keeps another agent's files; fails_when=any of those stays
// under ~/.preloop after offboard; no_claim=the server-side archive.
func TestRemoveOffboardLeftoversClaudeCode(t *testing.T) {
	home := testenv.SetTempHome(t)
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	root := filepath.Join(home, ".preloop")
	write := func(rel, body string) string {
		path := filepath.Join(root, rel)
		if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		return path
	}
	claude := AgentConfig{Name: "Claude Code"}
	source := permissionSourceForAgent(claude)
	bundle := write("runtime-plugins/claude/0.2.1/node_modules/x/package.json", "{}")
	other := write("runtime-plugins/codex/0.2.1/package.json", "{}")
	session := write("sessions/abc.json", `{"agent_kind":"`+source+`"}`)
	codexSession := write("sessions/def.json", `{"agent_kind":"codex"}`)
	lock := write("agents/hook-notes/"+source+"-0123456789abcdef.json.lock", "")
	if err := os.MkdirAll(filepath.Join(root, "agents", "state"), 0o700); err != nil {
		t.Fatal(err)
	}

	if err := removeOffboardLeftovers(claude); err != nil {
		t.Fatalf("removeOffboardLeftovers: %v", err)
	}
	for _, gone := range []string{
		filepath.Dir(filepath.Dir(filepath.Dir(filepath.Dir(bundle)))),
		session,
		lock,
		filepath.Dir(lock),
		filepath.Join(root, "agents", "state"),
	} {
		if _, err := os.Stat(gone); !os.IsNotExist(err) {
			t.Errorf("%s still exists (err=%v)", gone, err)
		}
	}
	for _, kept := range []string{other, codexSession} {
		if _, err := os.Stat(kept); err != nil {
			t.Errorf("%s was removed: %v", kept, err)
		}
	}
}
