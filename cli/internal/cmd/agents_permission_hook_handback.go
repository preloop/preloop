package cmd

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

// handedBackReason is what the person reads in the agent's own prompt after
// nobody answered in Preloop.
const handedBackReason = "Nobody answered this approval in Preloop in time, so it is yours to answer here."

// handBackMarkerTTL bounds how long a handed-back call is recognised when
// Claude Code raises its own prompt for it.
const handBackMarkerTTL = 10 * time.Minute

// unattendedEnv names processes with nobody at the agent's prompt: flow runs,
// sessions the Agent Control sidecar owns, and supervised background workers.
var unattendedEnv = []string{
	"PRELOOP_FLOW_CREDENTIAL_REQUIRED", "PRELOOP_FLOW_EXECUTION_ID", "PRELOOP_FLOW_ID",
	"PRELOOP_CONTROL_OWNED", "PRELOOP_SPAWN_TICKET", "CURSOR_CODE_REMOTE",
}

// acceptsLocalPrompt reports whether an unanswered approval may go back to the
// agent's own permission prompt. True only where the agent documents that this
// hook answer prompts a person; an answer it ignores would run the tool unasked:
//
//   - Claude Code: "ask" from PreToolUse prompts, except in the modes that
//     never prompt (dontAsk, bypassPermissions) and in print mode and the SDK.
//   - Codex: PermissionRequest without a decision continues to Codex's own
//     approval. Its PreToolUse does not support "ask".
//   - Cursor: "ask" is honoured by the shell and MCP hooks, not by preToolUse,
//     and nobody sees it in a print-mode or auto-approving Cursor CLI run.
func acceptsLocalPrompt(source string, event map[string]interface{}) bool {
	for _, name := range unattendedEnv {
		if strings.TrimSpace(os.Getenv(name)) != "" {
			return false
		}
	}
	hookEvent := firstStringField(event, "hook_event_name")
	switch source {
	case permissionSourceClaudeCode:
		if hookEvent != "PreToolUse" || sessionHookNonInteractive() {
			return false
		}
		switch firstStringField(event, "permission_mode") {
		case "default", "acceptEdits", "plan", "auto":
			return true
		}
		return false
	case permissionSourceCodexCLI:
		return hookEvent == "" || hookEvent == "PermissionRequest"
	case permissionSourceCursor:
		if hookEvent != "beforeShellExecution" && hookEvent != "beforeMCPExecution" {
			return false
		}
		return cursorPersonPresent()
	default:
		return false
	}
}

// cursorPersonPresent reports whether this hook runs under a Cursor that shows
// prompts. An unreadable process list counts as nobody.
func cursorPersonPresent() bool {
	ancestors, ok := hookAncestorCommands()
	return ok && !cursorRunsUnattended(ancestors)
}

// cursorRunsUnattended finds a Cursor CLI started to run without questions
// among the hook's parent processes.
func cursorRunsUnattended(ancestors []string) bool {
	for _, command := range ancestors {
		if !strings.Contains(command, "cursor-agent") {
			continue
		}
		for _, arg := range strings.Fields(command) {
			switch arg {
			case "-p", "--print", "-f", "--force", "--yolo":
				return true
			}
		}
	}
	return false
}

// hookAncestorCommands lists the command lines of this process's parents,
// nearest first; tests replace it.
var hookAncestorCommands = func() ([]string, bool) {
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, "ps", "-axww", "-o", "pid=,ppid=,args=").Output()
	if err != nil {
		return nil, false
	}
	return ancestorCommands(string(out), os.Getppid())
}

// ancestorCommands walks a "pid ppid args" listing up from pid.
func ancestorCommands(listing string, pid int) ([]string, bool) {
	type process struct {
		parent int
		args   string
	}
	processes := map[int]process{}
	for _, line := range strings.Split(listing, "\n") {
		fields := strings.Fields(line)
		if len(fields) < 3 {
			continue
		}
		id, idErr := strconv.Atoi(fields[0])
		parent, parentErr := strconv.Atoi(fields[1])
		if idErr == nil && parentErr == nil {
			processes[id] = process{parent: parent, args: strings.Join(fields[2:], " ")}
		}
	}
	var commands []string
	for range 64 {
		current, found := processes[pid]
		if !found {
			break
		}
		commands = append(commands, current.args)
		if current.parent == pid || pid <= 1 {
			break
		}
		pid = current.parent
	}
	return commands, len(commands) > 0
}

// handedBackDecision puts an unanswered call to the agent's own prompt. The
// expired approval is not reported to the model: the person has yet to decide.
func handedBackDecision(source string, raw []byte) hookDecision {
	decision := hookDecision{Behavior: "ask", Reason: handedBackReason, SystemMessage: handedBackReason}
	switch source {
	case permissionSourceCodexCLI:
		// No decision: Codex goes on to its own approval.
		decision.Behavior = hookBehaviorPass
	case permissionSourceClaudeCode:
		markHandedBack(raw)
	}
	return decision
}

// handBackMarkerPath identifies one call of one session. Claude Code's
// PermissionRequest event does not name the call, so its content does.
func handBackMarkerPath(raw []byte) (string, bool) {
	var event map[string]interface{}
	session := hookEventSessionID(raw)
	if json.Unmarshal(raw, &event) != nil || session == "" {
		return "", false
	}
	input, err := json.Marshal(event["tool_input"])
	if err != nil {
		return "", false
	}
	base, err := permissionHookAgentsDir()
	if err != nil {
		return "", false
	}
	key := sha256.Sum256([]byte(session + "\n" + firstStringField(event, "tool_name") + "\n" + string(input)))
	return filepath.Join(base, "hook-notices", "handback-"+hex.EncodeToString(key[:])[:16]), true
}

func markHandedBack(raw []byte) {
	path, ok := handBackMarkerPath(raw)
	if !ok || os.MkdirAll(filepath.Dir(path), 0o700) != nil {
		return
	}
	_ = os.WriteFile(path, nil, 0o600)
}

// takeHandedBack reports, once, that this call was just handed back, so Claude
// Code's prompt for it is not sent to Preloop a second time.
func takeHandedBack(raw []byte) bool {
	path, ok := handBackMarkerPath(raw)
	if !ok {
		return false
	}
	info, err := os.Stat(path)
	if err != nil {
		return false
	}
	_ = os.Remove(path)
	return time.Since(info.ModTime()) < handBackMarkerTTL
}
