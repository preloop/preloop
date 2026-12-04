package cmd

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strconv"
	"strings"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/config"
)

// Opted-in project roots are scanned by every report from this device: the
// runner's scheduled and change-triggered reports, and 'agents discover
// --report'. Claude's own registry (~/.claude.json) only lists projects where
// Claude has run, and a sandbox often starts with an empty one.
const (
	discoveryProjectsEnv  = "PRELOOP_DISCOVERY_PROJECTS"
	discoveryProjectsFile = "discovery-projects.json"
	discoveryProjectLimit = 100
	// discoveryWatchEntryLimit bounds the per-minute change check; past it
	// the fingerprint covers the first entries and the schedule covers the rest.
	discoveryWatchEntryLimit = 20000
	discoveryNudgeFile       = "discovery-nudge"
)

type savedDiscoveryProjects struct {
	Projects []string `json:"projects"`
}

func discoveryProjectsPath() (string, error) {
	dir, err := config.GetConfigDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(dir, discoveryProjectsFile), nil
}

func readSavedDiscoveryProjects() ([]string, error) {
	path, err := discoveryProjectsPath()
	if err != nil {
		return nil, err
	}
	data, err := os.ReadFile(path)
	if os.IsNotExist(err) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var doc savedDiscoveryProjects
	if err := json.Unmarshal(data, &doc); err != nil {
		return nil, fmt.Errorf("%s is not valid JSON", discoveryProjectsFile)
	}
	return doc.Projects, nil
}

func writeSavedDiscoveryProjects(projects []string) error {
	path, err := discoveryProjectsPath()
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	data, err := json.MarshalIndent(savedDiscoveryProjects{Projects: projects}, "", "  ")
	if err != nil {
		return err
	}
	file, err := os.CreateTemp(filepath.Dir(path), ".discovery-projects-*")
	if err != nil {
		return err
	}
	defer os.Remove(file.Name())
	if _, err := file.Write(append(data, '\n')); err != nil {
		file.Close()
		return err
	}
	if err := file.Close(); err != nil {
		return err
	}
	return os.Rename(file.Name(), path)
}

// normalizeDiscoveryProjects keeps absolute, cleaned, unique roots, sorted,
// at most discoveryProjectLimit of them.
func normalizeDiscoveryProjects(paths []string) []string {
	seen := map[string]bool{}
	out := []string{}
	for _, path := range paths {
		path = strings.TrimSpace(path)
		if path == "" || !filepath.IsAbs(path) {
			continue
		}
		path = filepath.Clean(path)
		if !seen[path] {
			seen[path] = true
			out = append(out, path)
		}
	}
	sort.Strings(out)
	if len(out) > discoveryProjectLimit {
		out = out[:discoveryProjectLimit]
	}
	return out
}

// optedInDiscoveryProjects unions the saved roots, runner.discovery.projects
// and PRELOOP_DISCOVERY_PROJECTS (a path list). Unreadable sources add none.
func optedInDiscoveryProjects(cfg *config.Config) []string {
	paths, _ := readSavedDiscoveryProjects()
	if cfg != nil {
		paths = append(paths, cfg.Runner.Discovery.Projects...)
	}
	if env := os.Getenv(discoveryProjectsEnv); env != "" {
		paths = append(paths, filepath.SplitList(env)...)
	}
	return normalizeDiscoveryProjects(paths)
}

// discoveryWatchPaths are the files and directories whose changes alter a
// report: user scope, then each opted-in project. ~/.claude.json is left out
// because Claude rewrites it on every start; session starts cover it.
func discoveryWatchPaths(home string, projects []string) []string {
	paths := []string{}
	for _, rel := range []string{
		".claude/skills", ".claude/commands", ".claude/hooks", ".claude/settings.json",
		".claude/plugins/installed_plugins.json", ".codex/skills", ".codex/hooks.json",
		".codex/config.toml", ".agents/skills",
	} {
		paths = append(paths, filepath.Join(home, rel))
	}
	for _, project := range projects {
		for _, rel := range []string{
			".claude/skills", ".claude/commands", ".claude/hooks", ".claude/settings.json",
			".claude/settings.local.json", ".mcp.json", ".codex/skills", ".codex/config.toml",
			".agents/skills",
		} {
			paths = append(paths, filepath.Join(project, rel))
		}
	}
	return paths
}

// discoveryWatchFingerprint summarizes paths and modes along with file sizes
// and modification times. It reads no file content, follows no symbolic link,
// and stops after discoveryWatchEntryLimit entries.
func discoveryWatchFingerprint(home string, projects []string) string {
	hash := sha256.New()
	for _, project := range projects {
		fmt.Fprintf(hash, "root\x00%s\n", project)
	}
	entries := 0
	for _, root := range discoveryWatchPaths(home, projects) {
		_ = filepath.WalkDir(root, func(path string, entry fs.DirEntry, err error) error {
			if entries >= discoveryWatchEntryLimit {
				return filepath.SkipAll
			}
			entries++
			if err != nil {
				fmt.Fprintf(hash, "error\x00%s\n", path)
				return nil
			}
			info, err := entry.Info()
			if err != nil {
				fmt.Fprintf(hash, "error\x00%s\n", path)
				return nil
			}
			// The walk already records child paths. Directory size and write time
			// can change as the filesystem settles, even with the same children.
			if info.IsDir() {
				fmt.Fprintf(hash, "%s\x00%s\n", path, strconv.FormatUint(uint64(info.Mode()), 8))
				return nil
			}
			fmt.Fprintf(hash, "%s\x00%d\x00%d\x00%s\n", path, info.Size(), info.ModTime().UnixNano(), strconv.FormatUint(uint64(info.Mode()), 8))
			return nil
		})
	}
	return hex.EncodeToString(hash.Sum(nil))
}

// discoveryNudgePath is the file a SessionStart hook touches to ask a running
// runner for a fresh report. It sits beside the runner's state.
func discoveryNudgePath() (string, error) {
	path, err := runnerStatePath()
	if err != nil {
		return "", err
	}
	return filepath.Join(filepath.Dir(path), discoveryNudgeFile), nil
}

// nudgeRunnerDiscovery records a session start for the runner. It never
// blocks and never fails the caller: one small write, errors ignored.
func nudgeRunnerDiscovery() {
	path, err := discoveryNudgePath()
	if err != nil {
		return
	}
	if _, err := os.Stat(filepath.Dir(path)); err != nil {
		return
	}
	file, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o600)
	if err != nil {
		return
	}
	_ = file.Close()
}

var agentsDiscoverProjectsCmd = &cobra.Command{
	Use:   "projects [list|add|remove] [directory...]",
	Short: "Choose project roots every discovery report from this device scans",
	Long: `Project-scope skills, commands, hooks and MCP servers live inside each
project. Claude Code lists only the projects it has run in, so a project in a
fresh sandbox is not scanned until you include it.

Roots added here are saved on this device and scanned by every report: the
runner's scheduled and change-triggered reports and 'agents discover --report'.
An image owner can also set runner.discovery.projects in the Preloop config or
PRELOOP_DISCOVERY_PROJECTS (a path list) in the environment.

  preloop agents discover projects add .
  preloop agents discover projects list
  preloop agents discover projects remove /work/app`,
	Args: cobra.ArbitraryArgs,
	RunE: func(cmd *cobra.Command, args []string) error {
		action := "list"
		if len(args) > 0 {
			action, args = args[0], args[1:]
		}
		return runDiscoverProjects(cmd.OutOrStdout(), action, args)
	},
}

func runDiscoverProjects(out io.Writer, action string, args []string) error {
	saved, err := readSavedDiscoveryProjects()
	if err != nil {
		return err
	}
	switch action {
	case "list":
		if len(args) > 0 {
			return errors.New("list takes no directories")
		}
		cfg, _ := config.Load()
		all := optedInDiscoveryProjects(cfg)
		if len(all) == 0 {
			fmt.Fprintln(out, "No project roots are included. Add one with: preloop agents discover projects add .")
			return nil
		}
		savedSet := map[string]bool{}
		for _, path := range normalizeDiscoveryProjects(saved) {
			savedSet[path] = true
		}
		for _, path := range all {
			source := "config or environment"
			if savedSet[path] {
				source = "saved"
			}
			fmt.Fprintf(out, "%s\t%s\n", extensionDisplayText(path), source)
		}
		return nil
	case "add", "remove":
		if len(args) == 0 {
			return fmt.Errorf("%s requires a directory", action)
		}
		paths := make([]string, 0, len(args))
		for _, arg := range args {
			path, err := filepath.Abs(arg)
			if err != nil {
				return fmt.Errorf("could not resolve %s", extensionDisplayText(arg))
			}
			if action == "add" {
				info, err := os.Stat(path)
				if err != nil || !info.IsDir() {
					return fmt.Errorf("%s is not a directory", extensionDisplayText(path))
				}
			}
			paths = append(paths, path)
		}
		next := normalizeDiscoveryProjects(saved)
		if action == "add" {
			union := map[string]bool{}
			for _, path := range append(slices.Clone(next), paths...) {
				union[filepath.Clean(path)] = true
			}
			if len(union) > discoveryProjectLimit {
				return fmt.Errorf("at most %d project roots can be included", discoveryProjectLimit)
			}
			next = normalizeDiscoveryProjects(append(next, paths...))
		} else {
			drop := map[string]bool{}
			for _, path := range paths {
				drop[filepath.Clean(path)] = true
			}
			kept := next[:0]
			for _, path := range next {
				if !drop[path] {
					kept = append(kept, path)
				}
			}
			next = kept
		}
		if err := writeSavedDiscoveryProjects(next); err != nil {
			return fmt.Errorf("could not save project roots: %w", err)
		}
		verb := "Included"
		if action == "remove" {
			verb = "Removed"
		}
		for _, path := range paths {
			fmt.Fprintf(out, "%s %s\n", verb, extensionDisplayText(path))
		}
		if action == "add" {
			fmt.Fprintln(out, "A running runner reports the change within a few minutes; 'preloop agents discover --report' includes it now.")
		}
		return nil
	}
	return fmt.Errorf("unknown action %q: use list, add or remove", action)
}

func init() {
	agentsDiscoverCmd.AddCommand(agentsDiscoverProjectsCmd)
}

// unscannedProjectRoots lists project roots whose project-scope extensions
// no report from here would scan: the current directory when it holds agent
// configuration (.claude, .mcp.json), and project roots an installed plugin
// names. Roots in projects are scanned already and are not listed. The scan
// is a probe: it lists directories and reads agent configuration, but hashes
// and captures no extension content. A test replaces it.
var unscannedProjectRoots = func(projects []string) []string {
	home, err := os.UserHomeDir()
	if err != nil {
		return nil
	}
	found := map[string]bool{}
	for _, app := range defaultExtensionApps() {
		scan := newExtensionScan(home, app.id, "", true)
		// No definition is named "/": nothing is hashed or captured.
		scan.want = probeOnlyDefinition
		_, _ = scan.collect(false, projects...)
		for path, reason := range scan.unscanned {
			if reason != "extension_project_unscanned" || !filepath.IsAbs(path) {
				continue
			}
			if info, err := os.Stat(path); err == nil && info.IsDir() {
				found[filepath.Clean(path)] = true
			}
		}
	}
	out := make([]string, 0, len(found))
	for path := range found {
		out = append(out, path)
	}
	sort.Strings(out)
	return out
}

// probeOnlyDefinition is a definition name no extension can have (names
// never contain a slash), so a scan wanting it hashes nothing.
const probeOnlyDefinition = "/"

// addProjectsCommand is the command that includes roots in every report.
func addProjectsCommand(paths []string) string {
	quoted := make([]string, 0, len(paths))
	for _, path := range paths {
		quoted = append(quoted, extensionDisplayText(shellQuoteArg(path)))
	}
	return "preloop agents discover projects add " + strings.Join(quoted, " ")
}

// displayPaths joins paths for one line of output.
func displayPaths(paths []string) string {
	shown := make([]string, 0, len(paths))
	for _, path := range paths {
		shown = append(shown, extensionDisplayText(path))
	}
	return strings.Join(shown, ", ")
}
