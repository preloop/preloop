package cmd

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/askbridge"
)

// Human items ("Needs you") for Claude Code: the bridge MCP entry, the
// ask-user header on the Preloop HTTP entry, and AskUserQuestion on the deny
// list so the model uses the bridge's ask_user instead of the built-in tool.
// Onboarding installs them when the account has human items enabled, which
// it reads from GET /account/approval-readiness (human_items.enabled).
// --human-items asks for them explicitly; it never overrides the account.

const (
	askUserHeaderName  = "X-Preloop-Ask-User"
	askUserHeaderValue = "bridge"
	askUserBuiltinTool = "AskUserQuestion"
	// humanItemsStateFile records whether onboarding added AskUserQuestion
	// to the deny list, so removal never drops a deny the user wrote.
	humanItemsStateFile = "human_items.json"

	askBridgeSelfTestTimeout = 5 * time.Second
)

type humanItemsState struct {
	DenyAdded bool `json:"deny_added"`
}

// claudeUserMCPConfigPath is ~/.claude.json, or $CLAUDE_CONFIG_DIR/.claude.json.
var claudeUserMCPConfigPath = func() string {
	if dir := strings.TrimSpace(os.Getenv("CLAUDE_CONFIG_DIR")); dir != "" {
		return filepath.Join(dir, ".claude.json")
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return ""
	}
	return filepath.Join(home, ".claude.json")
}

var claudeUserSettingsPath = func() string {
	return filepath.Join(claudeConfigHome(), "settings.json")
}

var humanItemsStatePath = func() string {
	dir, err := permissionHookAgentsDir()
	if err != nil {
		return ""
	}
	return filepath.Join(dir, humanItemsStateFile)
}

// askBridgeSelfTest spawns `<exe> mcp-bridge` and completes the handshake and
// tools/list. It is a variable so tests can run the bridge in process.
var askBridgeSelfTest = func(exe string) error {
	ctx, cancel := context.WithTimeout(context.Background(), askBridgeSelfTestTimeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, exe, "mcp-bridge")
	cmd.Env = append(os.Environ(), "PRELOOP_DISABLE_TELEMETRY=true")
	stdin, err := cmd.StdinPipe()
	if err != nil {
		return err
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	if err := cmd.Start(); err != nil {
		return fmt.Errorf("start bridge: %w", err)
	}
	result := make(chan error, 1)
	go func() { result <- askBridgeHandshake(stdin, stdout) }()
	select {
	case err = <-result:
	case <-ctx.Done():
		err = fmt.Errorf("bridge did not answer within %s", askBridgeSelfTestTimeout)
	}
	_ = stdin.Close()
	_ = cmd.Process.Kill()
	_ = cmd.Wait()
	return err
}

// askBridgeHandshake drives initialize, notifications/initialized and
// tools/list against a bridge and checks what the agent depends on.
func askBridgeHandshake(w io.Writer, r io.Reader) error {
	lines := bufio.NewScanner(r)
	lines.Buffer(make([]byte, 64*1024), 4*1024*1024)
	readID := func(want int) (map[string]any, error) {
		for lines.Scan() {
			var msg map[string]any
			if json.Unmarshal(lines.Bytes(), &msg) != nil {
				return nil, fmt.Errorf("bridge wrote a non-JSON line")
			}
			if id, ok := msg["id"].(float64); ok && int(id) == want {
				if msg["error"] != nil {
					return nil, fmt.Errorf("bridge returned an error for request %d", want)
				}
				res, _ := msg["result"].(map[string]any)
				return res, nil
			}
		}
		return nil, fmt.Errorf("bridge closed its output")
	}
	send := func(s string) error {
		_, err := io.WriteString(w, s+"\n")
		return err
	}
	if err := send(`{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"` + askbridge.ProtocolVersion + `","capabilities":{"elicitation":{}},"clientInfo":{"name":"preloop-self-test","version":"1"}}}`); err != nil {
		return err
	}
	init, err := readID(1)
	if err != nil {
		return err
	}
	if v, _ := init["protocolVersion"].(string); v != askbridge.ProtocolVersion {
		return fmt.Errorf("bridge negotiated protocol %q, want %s", v, askbridge.ProtocolVersion)
	}
	if err := send(`{"jsonrpc":"2.0","method":"notifications/initialized"}`); err != nil {
		return err
	}
	if err := send(`{"jsonrpc":"2.0","id":2,"method":"tools/list"}`); err != nil {
		return err
	}
	list, err := readID(2)
	if err != nil {
		return err
	}
	tools, _ := list["tools"].([]any)
	for _, t := range tools {
		tool, _ := t.(map[string]any)
		if tool["name"] != askbridge.ToolName {
			continue
		}
		meta, _ := tool["_meta"].(map[string]any)
		if meta["anthropic/alwaysLoad"] != true {
			return fmt.Errorf("ask_user lacks anthropic/alwaysLoad")
		}
		return nil
	}
	return fmt.Errorf("bridge does not list ask_user")
}

func fileWritable(path string) error {
	_, err := os.Stat(path)
	if os.IsNotExist(err) {
		dir := filepath.Dir(path)
		if dinfo, derr := os.Stat(dir); derr == nil && dinfo.IsDir() {
			probe, perr := os.CreateTemp(dir, ".preloop-write-probe-*")
			if perr != nil {
				return fmt.Errorf("%s is not writable", dir)
			}
			name := probe.Name()
			_ = probe.Close()
			_ = os.Remove(name)
		}
		return nil
	}
	if err != nil {
		return err
	}
	f, err := os.OpenFile(path, os.O_WRONLY, 0)
	if err != nil {
		return fmt.Errorf("%s is read-only", path)
	}
	return f.Close()
}

func askBridgeServerEntry(exe string) map[string]interface{} {
	return map[string]interface{}{
		"type":    "stdio",
		"command": exe,
		"args":    []interface{}{"mcp-bridge"},
		"env":     map[string]interface{}{},
	}
}

// installHumanItems wires the bridge into Claude Code. It runs the self-test
// first and changes nothing when the test fails or a file is read-only; the
// reason is printed as a warning and nil is returned.
func installHumanItems(out io.Writer) error {
	exe := preloopExecutableForHooks()
	if err := askBridgeSelfTest(exe); err != nil {
		fmt.Fprintf(out, "  Warning: \"Needs you\" not enabled: the ask_user bridge self-test failed (%v). Nothing was changed.\n", err) //nolint:errcheck
		return nil
	}
	mcpPath, settingsPath, statePath := claudeUserMCPConfigPath(), claudeUserSettingsPath(), humanItemsStatePath()
	for _, p := range []string{mcpPath, settingsPath, statePath} {
		if p == "" {
			fmt.Fprintln(out, "  Warning: \"Needs you\" not enabled: cannot resolve the Claude Code config paths. Nothing was changed.") //nolint:errcheck
			return nil
		}
		if err := fileWritable(p); err != nil {
			fmt.Fprintf(out, "  Warning: \"Needs you\" not enabled: %v. Nothing was changed.\n", err) //nolint:errcheck
			return nil
		}
	}

	mcpDoc, err := loadJSONDocumentOrEmpty(mcpPath)
	if err != nil {
		fmt.Fprintf(out, "  Warning: \"Needs you\" not enabled: %v. Nothing was changed.\n", err) //nolint:errcheck
		return nil
	}
	settingsDoc, err := loadJSONDocumentOrEmpty(settingsPath)
	if err != nil {
		fmt.Fprintf(out, "  Warning: \"Needs you\" not enabled: %v. Nothing was changed.\n", err) //nolint:errcheck
		return nil
	}

	servers := ensureObjectChild(mcpDoc, "mcpServers")
	servers[askBridgeServerName] = askBridgeServerEntry(exe)
	if preloop, ok := asObjectMap(servers["preloop"]); ok {
		ensureObjectChild(preloop, "headers")[askUserHeaderName] = askUserHeaderValue
	}

	state := readHumanItemsState(statePath)
	permissions := ensureObjectChild(settingsDoc, "permissions")
	deny := asArrayValue(permissions["deny"])
	if !containsAnyString(deny, askUserBuiltinTool) {
		permissions["deny"] = append(deny, askUserBuiltinTool)
		state.DenyAdded = true
	}

	if err := writeJSONDocument(mcpPath, mcpDoc); err != nil {
		return err
	}
	if err := writeJSONDocument(settingsPath, settingsDoc); err != nil {
		return err
	}
	if err := writeHumanItemsState(statePath, state); err != nil {
		return err
	}
	fmt.Fprintf(out, "  \"Needs you\" enabled: ask_user is served by %s.\n", askBridgeServerName) //nolint:errcheck
	return nil
}

// removeHumanItems undoes installHumanItems. Missing files are fine.
func removeHumanItems() error {
	mcpPath, settingsPath, statePath := claudeUserMCPConfigPath(), claudeUserSettingsPath(), humanItemsStatePath()
	if mcpPath != "" {
		// A file that does not parse holds nothing this CLI wrote that it
		// can safely edit; offboarding must not stop on it.
		doc, existed, err := loadJSONDocumentIfExists(mcpPath)
		if err != nil {
			doc, existed = map[string]interface{}{}, false
		}
		changed := false
		if servers, ok := asObjectMap(doc["mcpServers"]); ok {
			if _, ok := servers[askBridgeServerName]; ok {
				delete(servers, askBridgeServerName)
				changed = true
			}
			if preloop, ok := asObjectMap(servers["preloop"]); ok {
				if headers, ok := asObjectMap(preloop["headers"]); ok {
					if _, ok := headers[askUserHeaderName]; ok {
						delete(headers, askUserHeaderName)
						changed = true
					}
				}
			}
		}
		if existed && changed {
			if err := writeJSONDocument(mcpPath, doc); err != nil {
				return err
			}
		}
	}
	if statePath == "" {
		return nil
	}
	state := readHumanItemsState(statePath)
	if state.DenyAdded && settingsPath != "" {
		doc, existed, err := loadJSONDocumentIfExists(settingsPath)
		if err != nil {
			existed = false
		}
		if permissions, ok := asObjectMap(doc["permissions"]); ok && existed {
			deny := asArrayValue(permissions["deny"])
			kept := make([]interface{}, 0, len(deny))
			for _, v := range deny {
				if s, _ := v.(string); s != askUserBuiltinTool {
					kept = append(kept, v)
				}
			}
			if len(kept) != len(deny) {
				if len(kept) == 0 {
					delete(permissions, "deny")
				} else {
					permissions["deny"] = kept
				}
				if err := writeJSONDocument(settingsPath, doc); err != nil {
					return err
				}
			}
		}
	}
	if err := os.Remove(statePath); err != nil && !os.IsNotExist(err) {
		return err
	}
	return nil
}

// humanItemsInstalled reports whether the bridge entry is registered.
func humanItemsInstalled() bool {
	path := claudeUserMCPConfigPath()
	if path == "" {
		return false
	}
	doc, existed, err := loadJSONDocumentIfExists(path)
	if err != nil || !existed {
		return false
	}
	servers, ok := asObjectMap(doc["mcpServers"])
	if !ok {
		return false
	}
	_, ok = servers[askBridgeServerName]
	return ok
}

// askBridgeSessionWarning repeats the self-test at session start when the
// bridge is registered, and returns a warning with the restoring command
// when it fails ("" when all is well or the bridge is not installed).
func askBridgeSessionWarning() string {
	if !humanItemsInstalled() {
		return ""
	}
	path := claudeUserMCPConfigPath()
	doc, _, _ := loadJSONDocumentIfExists(path)
	exe := lookupString(doc, "mcpServers", askBridgeServerName, "command")
	if exe == "" {
		exe = preloopExecutableForHooks()
	}
	if err := askBridgeSelfTest(exe); err != nil {
		return fmt.Sprintf("preloop: the ask_user bridge (%s) failed its self-test: %v. "+
			"Questions fall back to Preloop only. Restore it with: "+
			"preloop agents onboard --agents claude-code --approvals --human-items", askBridgeServerName, err)
	}
	return ""
}

func readHumanItemsState(path string) humanItemsState {
	var s humanItemsState
	if raw, err := os.ReadFile(path); err == nil {
		_ = json.Unmarshal(raw, &s)
	}
	return s
}

func writeHumanItemsState(path string, s humanItemsState) error {
	raw, err := json.Marshal(s)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	return os.WriteFile(path, raw, 0o600)
}

func containsAnyString(list []interface{}, want string) bool {
	for _, v := range list {
		if s, _ := v.(string); s == want {
			return true
		}
	}
	return false
}

// humanItemsAccount is what the account says about human items.
type humanItemsAccount struct {
	// Known is false when the readiness call failed or the backend does not
	// report human items; nothing is installed or removed then.
	Known   bool
	Enabled bool
}

// fetchHumanItemsAccount reads human_items.enabled from the account's
// approval readiness. A failed call or an older backend is "not known".
var fetchHumanItemsAccount = func(client *api.Client) humanItemsAccount {
	if client == nil || !client.IsAuthenticated() {
		return humanItemsAccount{}
	}
	var readiness struct {
		HumanItems *struct {
			Enabled bool `json:"enabled"`
		} `json:"human_items"`
	}
	if err := client.Get(api.RESTPrefix+"/account/approval-readiness", &readiness); err != nil || readiness.HumanItems == nil {
		return humanItemsAccount{}
	}
	return humanItemsAccount{Known: true, Enabled: readiness.HumanItems.Enabled}
}

// applyHumanItemsSetting installs the bridge when the account has human
// items enabled and removes it when the account does not, so turning the
// account setting off and onboarding again turns the feature off. requested
// is --human-items: it cannot enable the feature for an account that lacks
// it, and only makes the refusal explicit.
func applyHumanItemsSetting(account humanItemsAccount, requested bool, out io.Writer) error {
	switch {
	case !account.Known:
		if requested {
			fmt.Fprintln(out, "  \"Needs you\" not changed: could not read whether this account has human items enabled "+ //nolint:errcheck
				"(approval readiness was unavailable). Run onboarding again when Preloop is reachable.")
		}
		return nil
	case account.Enabled:
		return installHumanItems(out)
	default:
		if requested {
			fmt.Fprintln(out, "  \"Needs you\" not enabled: this account does not have human items turned on, "+ //nolint:errcheck
				"and --human-items cannot turn it on. Enable human items for the account, then run onboarding again.")
		}
		return removeHumanItems()
	}
}

// onboardHumanItems is the onboarding step for Claude Code: it reads the
// account setting from Preloop and installs or removes the bridge to match.
func onboardHumanItems(client *api.Client, requested bool, out io.Writer) error {
	return applyHumanItemsSetting(fetchHumanItemsAccount(client), requested, out)
}
