package cmd

import (
	"regexp"
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"
)

// Which hook commands are Preloop's own.
//
// Onboarding writes hooks into agent settings, and the console treats those as
// approved without a decision. So a command counts as Preloop's own only when
// all of it is one that Preloop writes: one program named preloop, written the
// way an installer writes it, and one of the argument lists below. Nothing may
// stand before, after or inside it.
//
// The server holds the same rules for the command text it stores
// (backend/preloop/services/preloop_hooks.py). Both are tested against
// testdata/preloop-hook-commands.json.

// preloopHookArguments is every argument list Preloop puts behind its own
// program in a hook file. An installer that writes a new one adds it here, in
// the server's list and in the test data.
var preloopHookArguments = []string{
	// Claude Code, in user settings and `preloop agents onboard`.
	"agents permission-hook --source claude_code",
	"agents permission-hook --source claude_code --hook-event PermissionRequest",
	"agents permission-hook session --source claude_code",
	"agents permission-hook stop --source claude_code",
	"agents permission-hook session-end --source claude_code",
	"agents permission-hook activity --source claude_code",
	"agents subscription-sync",
	"agents subscription-sync --after-tool",
	// Claude Code, in settings an organization manages.
	"agents permission-hook --source claude-code",
	"agents permission-hook session --source claude-code",
	// Codex.
	"agents permission-hook --source codex_cli",
	"agents permission-hook --source codex_cli --hook-event PreToolUse",
	"agents permission-hook session --source codex_cli",
	"agents permission-hook stop --source codex_cli",
	"agents permission-hook session-end --source codex_cli",
	// Codex, in the private home of a flow or an employee agent.
	"agents permission-hook --source codex_cli --hook-event PreToolUse --require-flow-credential",
	"agents permission-hook --source codex_cli --require-flow-credential",
	"agents permission-hook --source codex_cli --require-flow-credential --hook-event PreToolUse",
	// Cursor.
	"agents permission-hook --source cursor",
	"agents permission-hook session --source cursor",
	"agents permission-hook stop --source cursor",
	"agents permission-hook session-end --source cursor",
	"usage hook --from cursor",
	"usage hook --from cursor --store-transcript",
	// Copilot CLI.
	"agents permission-hook --source copilot_cli",
	"agents permission-hook session --source copilot_cli",
	"agents permission-hook session-end --source copilot_cli",
	"usage hook --from copilot",
	// Devin CLI.
	"agents permission-hook --source devin_cli",
	"agents permission-hook session --source devin_cli",
}

// orgHookExecutable is the program in the settings block the console gives to
// an organization. It is the only command with an expansion Preloop writes.
const orgHookExecutable = `"$HOME/.local/bin/preloop"`

var windowsDrivePath = regexp.MustCompile(`^[A-Za-z]:[\\/]`)

// preloopHookProgram returns the program name of a hook command that is
// Preloop's own, or "" for every other command.
func preloopHookProgram(command string) string {
	for _, arguments := range preloopHookArguments {
		if program, ok := strings.CutSuffix(command, " "+arguments); ok {
			return preloopProgramName(program)
		}
	}
	return ""
}

// preloopProgramName reads the one shell word an installer writes in front of
// the arguments. It returns "preloop" or "preloop.exe", or "" when the word is
// anything but a bare or absolute path to a file of that name.
func preloopProgramName(word string) string {
	if word == orgHookExecutable {
		return "preloop"
	}
	// Control and invisible characters, and every space but the plain one.
	if !utf8.ValidString(word) || strings.ContainsFunc(word, func(r rune) bool {
		return r != ' ' && unicode.In(r, unicode.Z, unicode.C)
	}) {
		return ""
	}
	path, posix, windows := word, true, true
	quoted := func(quote string) bool {
		if len(path) < 2 || !strings.HasPrefix(path, quote) || !strings.HasSuffix(path, quote) {
			return false
		}
		path = path[1 : len(path)-1]
		return true
	}
	switch {
	case strings.HasPrefix(word, "& "):
		// PowerShell: a literal string behind the call operator.
		path, posix = word[2:], false
		if !quoted("'") {
			return ""
		}
		if strings.Contains(strings.ReplaceAll(path, "''", ""), "'") {
			return ""
		}
		path = strings.ReplaceAll(path, "''", "'")
	case strings.HasPrefix(word, "'"):
		// A POSIX shell takes everything in single quotes literally.
		windows = false
		if !quoted("'") {
			return ""
		}
		path = strings.ReplaceAll(strings.ReplaceAll(path, `'\''`, "\x00"), `'"'"'`, "\x00")
		if strings.Contains(path, "'") {
			return ""
		}
		path = strings.ReplaceAll(path, "\x00", "'")
	case strings.HasPrefix(word, `"`):
		if !quoted(`"`) || strings.ContainsAny(path, "\"'$`%!^&|;<>") {
			return ""
		}
	default:
		if strings.ContainsAny(word, " \"'$`%!^&|;<>()*?[]{}#~") {
			return ""
		}
	}
	return preloopPathName(path, posix, windows)
}

// preloopPathName checks the unquoted path: bare, or absolute without a step
// back, so that it never depends on the project the agent works in.
func preloopPathName(path string, posix, windows bool) string {
	names := []string{"preloop", "preloop.exe"}
	if slices.Contains(names, path) {
		return path
	}
	var steps []string
	switch {
	case posix && strings.HasPrefix(path, "/") && !strings.Contains(path, `\`):
		steps = strings.Split(path[1:], "/")
	case windows && windowsDrivePath.MatchString(path) && !strings.ContainsAny(path[2:], `:*?"<>|`):
		steps = strings.Split(strings.ReplaceAll(path[3:], `\`, "/"), "/")
	default:
		return ""
	}
	for _, step := range steps {
		if step == "" || step == "." || step == ".." {
			return ""
		}
	}
	if name := steps[len(steps)-1]; slices.Contains(names, name) {
		return name
	}
	return ""
}
