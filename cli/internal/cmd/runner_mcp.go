package cmd

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/spf13/cobra"
)

const mcpLimit = 512 << 10

var mcpName = regexp.MustCompile(`^[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,62}$`)
var credentialOption = regexp.MustCompile(`(?i)(password|passwd|secret|token|key|auth|credential)`)
var errLocalMCP = errors.New("cannot use local MCP configuration")

// Never serialize this type to a control-plane request or diagnostic.
type localMCP struct {
	Proof    string `json:"proof"`
	Disabled bool   `json:"disabled,omitempty"`

	ID      string            `json:"id"`
	Name    string            `json:"name"`
	Command string            `json:"command,omitempty"`
	Args    []string          `json:"args,omitempty"`
	Env     map[string]string `json:"env,omitempty"`
	URL     string            `json:"url,omitempty"`
	Headers map[string]string `json:"headers,omitempty"`
}

func (e localMCP) valid() bool {
	if e.Disabled || len(e.Headers)+len(e.Env)+len(e.Args) > 256 {
		return false
	}
	if e.Command != "" {
		return e.URL == "" && len(e.Headers) == 0
	}
	u, err := url.Parse(e.URL)
	if err != nil || u.User != nil || u.Fragment != "" || len(e.Args)+len(e.Env) > 0 {
		return false
	}
	_, err = normalizeRunnerModelURL(u.Scheme + "://" + u.Host + "/v1")
	return err == nil
}

func readMCPFile(path string, value any) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	b, err := io.ReadAll(io.LimitReader(f, mcpLimit+1))
	if err != nil || len(b) > mcpLimit || json.Unmarshal(b, value) != nil {
		return errLocalMCP
	}
	return nil
}

func mcpEntries() (map[string]localMCP, string, error) {
	path, err := runnerStatePath()
	entries := map[string]localMCP{}
	if err != nil {
		return nil, "", errLocalMCP
	}
	path += ".mcp"
	err = readMCPFile(path, &entries)
	if os.IsNotExist(err) {
		err = nil
	}
	if entries == nil {
		return nil, "", errLocalMCP
	}
	return entries, path, err
}

func editMCP(change func(map[string]localMCP) error) error {
	return withRunnerStateLock(func() error {
		entries, path, err := mcpEntries()
		if err != nil {
			return errLocalMCP
		}
		if err = change(entries); err != nil {
			return err
		}
		b, err := json.Marshal(entries)
		if err != nil || len(b) > mcpLimit || len(entries) > 64 {
			return errLocalMCP
		}
		return writeFileAtomic(path, b, 0600)
	})
}

// A copied allowlist is inert after a runner identity or token change.
func (e localMCP) proof(state *runnerState) string {
	key := fmt.Sprintf("%x", sha256.Sum256([]byte(state.Token)))
	mac := hmac.New(sha256.New, []byte(key))
	fmt.Fprintf(mac, "mcp-v1/%s/%s/%s", state.ID, e.ID, e.Name)
	return fmt.Sprintf("%x", mac.Sum(nil))
}

func approvedMCP() map[string]localMCP {
	entries, _, err := mcpEntries()
	if err != nil {
		return nil
	}
	state, err := readRunnerState()
	if err != nil || state == nil || state.ID == "" || state.Token == "" {
		return nil
	}
	for id, e := range entries {
		if id != e.ID || !hmac.Equal([]byte(e.Proof), []byte(e.proof(state))) {
			delete(entries, id)
		}
	}
	return entries
}

func saveMCP(e localMCP) error {
	return editMCP(func(entries map[string]localMCP) error {
		state, err := readRunnerState()
		if err != nil || state == nil || e.Proof != e.proof(state) {
			return errLocalMCP
		}
		for _, v := range entries {
			if v.Name == e.Name {
				return errors.New("remove the existing local entry first")
			}
		}
		entries[e.ID] = e
		return nil
	})
}

func removeMCP(name string) error {
	return editMCP(func(entries map[string]localMCP) error {
		for id, e := range entries {
			if e.Name == name {
				delete(entries, id)
				return nil
			}
		}
		return errors.New("no such local MCP entry")
	})
}

func discoverMCP(file string) (map[string][]localMCP, error) {
	home, err := os.UserHomeDir()
	if err != nil {
		return nil, errLocalMCP
	}
	paths := []string{".cursor/mcp.json", ".claude.json", "Library/Application Support/Claude/claude_desktop_config.json", ".config/Claude/claude_desktop_config.json"}
	if file != "" {
		paths = []string{file}
	}
	found := map[string][]localMCP{}
	for _, path := range paths {
		if file == "" {
			path = filepath.Join(home, path)
		}
		var doc struct {
			Servers map[string]localMCP `json:"mcpServers"`
		}
		if err := readMCPFile(path, &doc); err != nil {
			if file != "" {
				return nil, errLocalMCP
			}
			continue
		}
		for name, e := range doc.Servers {
			if mcpName.MatchString(name) && e.valid() && !e.containsSecret(name) {
				e.Name = name
				found[name] = append(found[name], e)
			}
		}
	}
	return found, nil
}

func (e localMCP) containsSecret(value string) bool {
	for _, fields := range []map[string]string{e.Env, e.Headers} {
		for _, s := range fields {
			if scheme, token, ok := strings.Cut(s, " "); ok && (strings.EqualFold(scheme, "Bearer") || strings.EqualFold(scheme, "Basic")) {
				s = token
			}
			if s != "" && strings.Contains(value, s) {
				return true
			}
		}
	}
	for i, s := range e.Args {
		credential := i > 0 && credentialOption.MatchString(e.Args[i-1])
		if key, v, ok := strings.Cut(s, "="); ok {
			credential = credential || credentialOption.MatchString(key)
			s = v
		}
		if s != "" && (credential || len(s) >= 8) && strings.Contains(value, s) {
			return true
		}
	}
	if e.URL != "" {
		u, err := url.Parse(e.URL)
		if err != nil {
			return true
		}
		for _, values := range u.Query() {
			for _, v := range values {
				if v != "" && strings.Contains(value, v) {
					return true
				}
			}
		}
		if strings.Contains(value, e.URL) {
			return true
		}
	}
	return false
}

func registerLocalMCP(e localMCP) error {
	state, err := readRunnerState()
	if err != nil || state == nil || state.Token == "" || state.ID == "" {
		return errors.New("set up this runner first")
	}
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return errors.New("sign in as the runner owner first")
	}
	e.ID, err = newSessionUUID()
	if err != nil {
		return errLocalMCP
	}
	// Prove possession without giving a second endpoint the runner token.
	e.Proof = e.proof(state)
	if e.Command != "" {
		path, err := exec.LookPath(e.Command)
		if err != nil || !filepath.IsAbs(path) {
			return errors.New("use an installed command or absolute executable in the local configuration")
		}
		e.Command = path
	}
	if err = saveMCP(e); err != nil {
		return err
	}
	var response struct {
		ID string `json:"id"`
	}
	err = client.Post(api.RESTPrefix+"/runners/"+state.ID+"/mcp", map[string]string{"id": e.ID, "name": e.Name, "proof": e.Proof}, &response)
	if err != nil || response.ID != e.ID {
		_ = editMCP(func(entries map[string]localMCP) error { delete(entries, e.ID); return nil })
		return errors.New("registration failed. Check runner ownership, server name and server support for runner MCP v1")
	}
	return nil
}

func init() {
	root := &cobra.Command{Use: "mcp", Short: "Manage MCP servers on this machine"}
	var file string
	root.PersistentFlags().StringVar(&file, "config-file", "", "local client JSON file containing mcpServers")
	root.AddCommand(&cobra.Command{Use: "discover", Short: "List available names without sharing", Args: cobra.NoArgs, RunE: func(cmd *cobra.Command, args []string) error {
		entries, err := discoverMCP(file)
		if err != nil {
			return err
		}
		names := []string{}
		for name := range entries {
			names = append(names, name)
		}
		sort.Strings(names)
		for _, name := range names {
			fmt.Fprintln(cmd.OutOrStdout(), name)
		}
		fmt.Fprintln(cmd.OutOrStdout(), "Nothing shared. Select with preloop runner mcp add <name>.")
		return nil
	}}, &cobra.Command{Use: "add <name>", Short: "Allow a trusted local server to run as you, private by default", Args: cobra.ExactArgs(1), RunE: func(cmd *cobra.Command, args []string) error {
		entries, err := discoverMCP(file)
		if err != nil {
			return err
		}
		matches := entries[args[0]]
		if len(matches) != 1 {
			return errors.New("select one supported entry by name. Use --config-file for duplicates")
		}
		if err = registerLocalMCP(matches[0]); err != nil {
			return err
		}
		fmt.Fprintln(cmd.OutOrStdout(), "Private server registered. Scan it in Tools. Calls run on this machine with your access.")
		return nil
	}}, &cobra.Command{Use: "remove <name>", Short: "Revoke local access and stop the server", Args: cobra.ExactArgs(1), RunE: func(cmd *cobra.Command, args []string) error {
		if err := removeMCP(args[0]); err != nil {
			return err
		}
		fmt.Fprintln(cmd.OutOrStdout(), "Local access revoked. Delete the registration in Tools.")
		return nil
	}})
	runnerCmd.AddCommand(root)
}
