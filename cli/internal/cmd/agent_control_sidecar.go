package cmd

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"time"

	"github.com/spf13/cobra"
)

// agentControlSidecarSpec describes one npm-installed Agent Control sidecar.
// Claude and Codex share service-file rendering, start/stop, status probing,
// and the log path. Fields that appear in generated files are part of the
// Claude golden output and must stay stable.
type agentControlSidecarSpec struct {
	Command      string
	ServiceSlug  string
	SocketFile   string
	LogFile      string
	Description  string
	DisplayName  string
	BinName      string
	PackageName  string
	LaunchPhrase string
	OnboardHint  string
	ConfigPath   func() string
}

func claudeAgentControlSidecarSpec() agentControlSidecarSpec {
	return agentControlSidecarSpec{
		Command:      "claude",
		ServiceSlug:  "claude-sidecar",
		SocketFile:   "claude-control.sock",
		LogFile:      "claude-sidecar.log",
		Description:  "Preloop Claude Code Agent Control sidecar",
		DisplayName:  "Claude",
		BinName:      "preloop-claude-plugin",
		PackageName:  "@preloop-ai/claude-plugin",
		LaunchPhrase: "starting Claude sidecar",
		OnboardHint:  `preloop agents onboard "Claude Code"`,
		ConfigPath:   claudeControlConfigPath,
	}
}

func codexAgentControlSidecarSpec() agentControlSidecarSpec {
	return agentControlSidecarSpec{
		Command:      "codex",
		ServiceSlug:  "codex-sidecar",
		SocketFile:   "codex-control.sock",
		LogFile:      "codex-sidecar.log",
		Description:  "Preloop Codex CLI Agent Control sidecar",
		DisplayName:  "Codex",
		BinName:      "preloop-codex-plugin",
		PackageName:  "@preloop-ai/codex-plugin",
		LaunchPhrase: "starting Codex sidecar",
		OnboardHint:  `preloop agents onboard "Codex CLI"`,
		ConfigPath:   codexControlConfigPath,
	}
}

func (spec agentControlSidecarSpec) socketPath() string {
	home, _ := os.UserHomeDir()
	return filepath.Join(home, ".preloop", spec.SocketFile)
}

func (spec agentControlSidecarSpec) logPath() string {
	return filepath.Join(filepath.Dir(spec.socketPath()), "logs", spec.LogFile)
}

func (spec agentControlSidecarSpec) launchdPath() string {
	home, _ := os.UserHomeDir()
	return filepath.Join(home, "Library", "LaunchAgents", "ai.preloop."+spec.ServiceSlug+".plist")
}

func (spec agentControlSidecarSpec) systemdPath() string {
	home, _ := os.UserHomeDir()
	return filepath.Join(home, ".config", "systemd", "user", "preloop-"+spec.ServiceSlug+".service")
}

func (spec agentControlSidecarSpec) systemdUnit() string {
	return "preloop-" + spec.ServiceSlug + ".service"
}

// agentControlSidecarServiceEnv is what a service manager needs to run the
// sidecar outside a login shell: launchd and systemd start jobs with a
// minimal PATH that usually lacks node, and they discard output unless a log
// file is named.
type agentControlSidecarServiceEnv struct {
	PluginEntry string
	// Path is the PATH the service runs with. Empty leaves it unset.
	Path string
	// LogPath receives stdout and stderr. Empty leaves output unredirected.
	LogPath string
	// Home pins HOME to the enabling user's home, so the job reads the same
	// control config and socket the enabling shell does (#1531).
	Home      string
	CodexHome string
}

// npm and the plugin use env node, so Node must be on this process's PATH.
// Finding an installation in a fallback directory alone is not sufficient.
var lookupAgentControlNode = exec.LookPath

var readAgentControlNodeVersion = func(path string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	output, err := exec.CommandContext(ctx, path, "--version").Output()
	return strings.TrimSpace(string(output)), err
}

// agentControlNodeCandidates lists cheap, well-known places a Node.js
// install lives when it is not on PATH: Homebrew prefixes and the shim or
// default directories of common version managers. Only fixed paths and one
// nvm glob are checked; nothing is searched recursively.
var agentControlNodeCandidates = defaultAgentControlNodeCandidates

func defaultAgentControlNodeCandidates() []string {
	var candidates []string
	for _, prefix := range []string{"/opt/homebrew", "/usr/local"} {
		for _, formula := range []string{"node@24", "node@22", "node@20", "node"} {
			candidates = append(candidates, filepath.Join(prefix, "opt", formula, "bin", "node"))
		}
		candidates = append(candidates, filepath.Join(prefix, "bin", "node"))
	}
	if home, err := os.UserHomeDir(); err == nil && home != "" {
		candidates = append(candidates,
			filepath.Join(home, ".volta", "bin", "node"),
			filepath.Join(home, ".asdf", "shims", "node"),
			filepath.Join(home, ".local", "share", "mise", "shims", "node"),
			filepath.Join(home, ".nodenv", "shims", "node"),
			filepath.Join(home, ".local", "share", "fnm", "aliases", "default", "bin", "node"),
			filepath.Join(home, ".nvm", "current", "bin", "node"),
		)
		if matches, err := filepath.Glob(filepath.Join(home, ".nvm", "versions", "node", "*", "bin", "node")); err == nil {
			// Newest-looking version last in lexical order; try it first.
			for i := len(matches) - 1; i >= 0; i-- {
				candidates = append(candidates, matches[i])
			}
		}
	}
	return candidates
}

// agentControlNodeSupported reports whether the node at path runs and is
// at least the runtime plugin's minimum version.
func agentControlNodeSupported(path string) bool {
	version, versionErr := readAgentControlNodeVersion(path)
	majorText, _, hasMinor := strings.Cut(strings.TrimPrefix(version, "v"), ".")
	major, parseErr := strconv.Atoi(majorText)
	// Match runtime-plugins/claude-preloop/package.json engines.node.
	return versionErr == nil && parseErr == nil && hasMinor && major >= 20
}

// findAgentControlNodeOffPath returns the first supported node binary in a
// known location, or "" when there is none.
func findAgentControlNodeOffPath() string {
	for _, candidate := range agentControlNodeCandidates() {
		info, err := os.Stat(candidate)
		if err != nil || info.IsDir() || info.Mode()&0o111 == 0 {
			continue
		}
		if agentControlNodeSupported(candidate) {
			return candidate
		}
	}
	return ""
}

func preflightClaudeAgentControlNode(agent AgentConfig) error {
	if !isClaudeCodeAgent(agent) {
		return nil
	}
	if path, err := lookupAgentControlNode("node"); err == nil && agentControlNodeSupported(path) {
		return nil
	}
	const rerun = "then rerun `preloop agents onboard \"Claude Code\"`"
	if found := findAgentControlNodeOffPath(); found != "" {
		// An installed, current package runs as an absolute JS entry and
		// does not need an npm installer with a PATH-based node shebang.
		spec := claudeAgentControlSidecarSpec()
		current, err := managedRuntimePackage(spec.Command, spec.PackageName)
		if err == nil && current.version != "" && !newerPlugin(runtimePins[spec.PackageName], current.version) {
			return nil
		}
		return fmt.Errorf("Claude Code Agent Control requires Node.js 20 or newer on PATH. A supported Node.js is installed at %s but is not on PATH. Run `export PATH=\"%s:$PATH\"` in this shell, verify `node --version`, %s", found, filepath.Dir(found), rerun)
	}
	repair := "Install Node.js 20 or newer from https://nodejs.org and add its bin directory to PATH"
	if runtime.GOOS == "darwin" {
		repair = "Run `brew install node@22` and `export PATH=\"$(brew --prefix node@22)/bin:$PATH\"` in this shell"
	}
	return fmt.Errorf("Claude Code Agent Control requires a working Node.js 20 or newer on PATH. %s, verify `node --version`, %s", repair, rerun)
}

// preflightLocalAgentPrerequisites checks the local prerequisites of
// onboarding before any prompt, so a missing prerequisite fails before the
// operator answers questions and before anything is written. Manual mode
// (forced, or chosen because a target is not writable) does not install
// the runtime plugin, so it skips the Node check, as the apply step does.
func preflightLocalAgentPrerequisites(agent AgentConfig, opts managedEnrollmentOptions) error {
	if !isClaudeCodeAgent(agent) || opts.ForceManual || opts.NoAgentControl {
		// --no-agent-control installs no plugin, so nothing needs Node.
		return nil
	}
	if len(runWritabilityPreflight(onboardingWriteTargets(agent, opts)).blocked()) > 0 {
		return nil
	}
	return preflightClaudeAgentControlNode(agent)
}

// systemdLogPathUsable reports whether path can be written as a systemd
// "append:" target, which takes no quoting.
func systemdLogPathUsable(path string) bool {
	return path != "" && !strings.ContainsAny(path, " \t\n\"\\%")
}

// agentControlSidecarServicePath returns the PATH to write into the service
// file: the directories of the resolved plugin binary and node first, then
// the enabling shell's PATH, without duplicates.
func agentControlSidecarServicePath(spec agentControlSidecarSpec, shellPath string) string {
	var dirs []string
	seen := map[string]bool{}
	add := func(dir string) {
		dir = strings.TrimSpace(dir)
		if dir == "" || !filepath.IsAbs(dir) || seen[dir] {
			return
		}
		seen[dir] = true
		dirs = append(dirs, dir)
	}
	if invocation, err := resolveAgentControlSidecarInvocation(spec); err == nil {
		add(filepath.Dir(invocation.bin))
	}
	if node, err := resolveRuntimeExecutable("node"); err == nil {
		add(filepath.Dir(node))
	}
	for _, dir := range filepath.SplitList(shellPath) {
		add(dir)
	}
	for _, dir := range []string{"/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"} {
		add(dir)
	}
	return strings.Join(dirs, string(os.PathListSeparator))
}

func agentControlSidecarServiceEnvFor(spec agentControlSidecarSpec) agentControlSidecarServiceEnv {
	home, _ := os.UserHomeDir()
	var codexHome string
	if spec.Command == "codex" {
		codexHome = strings.TrimSpace(os.Getenv("CODEX_HOME"))
	}
	return agentControlSidecarServiceEnv{
		CodexHome:   codexHome,
		PluginEntry: servicePluginEntry(spec),
		Path:        agentControlSidecarServicePath(spec, os.Getenv("PATH")),
		LogPath:     spec.logPath(),
		Home:        home,
	}
}

func renderAgentControlSidecarLaunchd(spec agentControlSidecarSpec, bin string, env agentControlSidecarServiceEnv) string {
	escaped := xmlEscapeAttr(bin)
	var extra strings.Builder
	if env.CodexHome != "" || env.Path != "" || env.Home != "" || env.PluginEntry != "" {
		extra.WriteString("  <key>EnvironmentVariables</key>\n  <dict>")
		if env.CodexHome != "" {
			fmt.Fprintf(&extra, "<key>CODEX_HOME</key><string>%s</string>", xmlEscapeAttr(env.CodexHome))
		}
		if env.Home != "" {
			fmt.Fprintf(&extra, "<key>HOME</key><string>%s</string>", xmlEscapeAttr(env.Home))
		}
		if env.Path != "" {
			fmt.Fprintf(&extra, "<key>PATH</key><string>%s</string>", xmlEscapeAttr(env.Path))
		}
		if env.PluginEntry != "" {
			fmt.Fprintf(&extra, "<key>%s</key><string>%s</string>", sidecarEntryEnv, xmlEscapeAttr(env.PluginEntry))
		}
		extra.WriteString("</dict>\n")
	}
	if env.LogPath != "" {
		logPath := xmlEscapeAttr(env.LogPath)
		fmt.Fprintf(&extra, "  <key>StandardOutPath</key><string>%s</string>\n  <key>StandardErrorPath</key><string>%s</string>\n", logPath, logPath)
	}
	return fmt.Sprintf(`<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>ai.preloop.%s</string>
  <key>ProgramArguments</key>
  <array><string>%s</string><string>%s</string><string>sidecar</string><string>run</string></array>
%s  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict>
</plist>
`, spec.ServiceSlug, escaped, spec.Command, extra.String())
}

// systemdQuote quotes one value for a systemd unit line, escaping the
// characters systemd treats specially inside double quotes.
func systemdQuote(value string) string {
	replacer := strings.NewReplacer(`\`, `\\`, `"`, `\"`, "%", "%%", "\n", " ")
	return `"` + replacer.Replace(value) + `"`
}

func renderAgentControlSidecarSystemd(spec agentControlSidecarSpec, bin string, env agentControlSidecarServiceEnv) string {
	quoted, _ := json.Marshal(bin)
	var extra strings.Builder
	if env.PluginEntry != "" {
		fmt.Fprintf(&extra, "Environment=%s\n", systemdQuote(sidecarEntryEnv+"="+env.PluginEntry))
	}
	if env.CodexHome != "" {
		fmt.Fprintf(&extra, "Environment=%s\n", systemdQuote("CODEX_HOME="+env.CodexHome))
	}
	if env.Home != "" {
		fmt.Fprintf(&extra, "Environment=%s\n", systemdQuote("HOME="+env.Home))
	}
	if env.Path != "" {
		fmt.Fprintf(&extra, "Environment=%s\n", systemdQuote("PATH="+env.Path))
	}
	if systemdLogPathUsable(env.LogPath) {
		fmt.Fprintf(&extra, "StandardOutput=append:%s\nStandardError=append:%s\n", env.LogPath, env.LogPath)
	}
	return fmt.Sprintf(`[Unit]
Description=%s
After=network-online.target

[Service]
ExecStart=%s %s sidecar run
%sRestart=always
RestartSec=5

[Install]
WantedBy=default.target
`, spec.Description, string(quoted), spec.Command, extra.String())
}

func ensureAgentControlSidecarRunning(spec agentControlSidecarSpec, out io.Writer) error {
	socket := spec.socketPath()
	if _, err := os.Stat(socket); err == nil {
		if conn, dialErr := net.DialTimeout("unix", socket, 200*time.Millisecond); dialErr == nil {
			_ = conn.Close()
			return nil
		}
	}
	if spec.Command == "claude" {
		fmt.Fprintln(out, "Starting Claude Code sidecar...")
	} else {
		fmt.Fprintf(out, "Starting %s sidecar...\n", spec.DisplayName)
	}
	return startAgentControlSidecarProcess(spec)
}

var sidecarCLIExecutable = os.Executable

func startAgentControlSidecarProcess(spec agentControlSidecarSpec) error {
	invocation, err := resolveAgentControlSidecarInvocation(spec)
	if err != nil {
		return err
	}
	cli, err := sidecarCLIExecutable()
	if err != nil {
		return err
	}
	cmd := exec.Command(cli, spec.Command, "sidecar", "run")
	cmd.SysProcAttr = claudeSidecarSysProcAttr()
	logDir := filepath.Dir(spec.logPath())
	_ = os.MkdirAll(logDir, 0o700)
	stdout, err := os.OpenFile(spec.logPath(), os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
	if err != nil {
		return err
	}
	fmt.Fprintf(
		stdout,
		"[%s] launcher: %s: %s %s\n",
		time.Now().Format(time.RFC3339),
		spec.LaunchPhrase,
		invocation.bin,
		strings.Join(append(invocation.args, "run", "--config", spec.ConfigPath()), " "),
	)
	cmd.Stdout = stdout
	cmd.Stderr = stdout
	if err := cmd.Start(); err != nil {
		_ = stdout.Close()
		return err
	}
	go func() {
		_ = cmd.Wait()
		_ = stdout.Close()
	}()
	return nil
}

// Resolve an absolute interpreter for direct JS entry points. npm and env-node
// launchers still need a working node on PATH.
func sidecarNodeExecutable(spec agentControlSidecarSpec) (string, error) {
	if spec.Command != "claude" {
		return resolveRuntimeExecutable("node")
	}
	if node, err := lookupAgentControlNode("node"); err == nil && agentControlNodeSupported(node) {
		return node, nil
	}
	if node := findAgentControlNodeOffPath(); node != "" {
		return node, nil
	}
	return "", fmt.Errorf("live console control needs Node.js 20 or later")
}

func resolveAgentControlSidecarInvocation(spec agentControlSidecarSpec) (claudeSidecarInvocation, error) {
	pkg, err := managedRuntimePackage(spec.Command, spec.PackageName)
	if err != nil {
		return claudeSidecarInvocation{}, err
	}
	if pinned := os.Getenv(sidecarEntryEnv); pinned != "" {
		if pinned != servicePluginEntry(spec) {
			return claudeSidecarInvocation{}, fmt.Errorf("unexpected service plugin entry; run preloop update")
		}
		if _, err := os.Stat(pinned); err != nil {
			return claudeSidecarInvocation{}, fmt.Errorf("service plugin entry missing: run preloop update")
		}
		node, err := sidecarNodeExecutable(spec)
		return claudeSidecarInvocation{bin: node, args: []string{pinned}}, err
	}
	if pkg.version != "" {
		node, err := sidecarNodeExecutable(spec)
		if err != nil {
			return claudeSidecarInvocation{}, err
		}
		return claudeSidecarInvocation{bin: node, args: []string{filepath.Join(pkg.dir, "dist", "index.js")}}, nil
	}
	if bin, err := resolveRuntimeExecutable(spec.BinName); err == nil {
		return claudeSidecarInvocation{bin: bin}, nil
	}
	entry, found, err := findAgentControlSidecarPackageEntry(spec, claudeNpmGlobalRootsFunc())
	if err != nil {
		return claudeSidecarInvocation{}, err
	}
	if found {
		node, nodeErr := sidecarNodeExecutable(spec)
		if nodeErr != nil {
			return claudeSidecarInvocation{}, fmt.Errorf(
				"found the %s sidecar at %s but node was not found on %s",
				spec.DisplayName,
				entry,
				runtimeExecutableSearchDescription("node"),
			)
		}
		return claudeSidecarInvocation{bin: node, args: []string{entry}}, nil
	}
	return claudeSidecarInvocation{}, fmt.Errorf(
		"%s was not found on %s or in the npm global directory; run: %s",
		spec.BinName,
		runtimeExecutableSearchDescription(spec.BinName),
		spec.OnboardHint,
	)
}

func findAgentControlSidecarPackageEntry(
	spec agentControlSidecarSpec,
	roots []string,
) (string, bool, error) {
	scope, name, ok := strings.Cut(spec.PackageName, "/")
	if !ok || !strings.HasPrefix(scope, "@") || name == "" {
		return "", false, fmt.Errorf("invalid sidecar package name %q", spec.PackageName)
	}
	for _, root := range roots {
		pkgDir := filepath.Join(root, scope, name)
		info, err := os.Stat(pkgDir)
		if err != nil || !info.IsDir() {
			continue
		}
		entry := filepath.Join(pkgDir, "dist", "index.js")
		if entryInfo, entryErr := os.Stat(entry); entryErr == nil && !entryInfo.IsDir() {
			return entry, true, nil
		}
		return "", false, fmt.Errorf(
			"%s is installed at %s but its dist/index.js build output is missing; "+
				"rerun %s to rebuild it, "+
				"or run: npm install -g %s",
			spec.PackageName,
			pkgDir,
			spec.OnboardHint,
			spec.PackageName,
		)
	}
	return "", false, nil
}

func runAgentControlSidecarEnable(spec agentControlSidecarSpec, cmd *cobra.Command, _ []string) error {
	err := agentControlSidecarServiceInstaller(spec, cmd.OutOrStdout())
	if errors.Is(err, errAgentControlSidecarServiceStart) {
		// The unit file is written; a re-enable of an already loaded service
		// can fail here too, so warn instead of failing the command.
		fmt.Fprintf(cmd.ErrOrStderr(), "Warning: %v\n", err) //nolint:errcheck
	} else if err != nil {
		return err
	}
	// Explicit enable supersedes --no-sidecar or a declined update offer.
	// Automatic service repairs must not change the user's choice.
	agents, err := discoverAgentsWithAuth(io.Discard, false, false)
	if err != nil {
		fmt.Fprintf(cmd.ErrOrStderr(), "Warning: sidecar installed but could not discover agent: %v\n", err)
		return nil
	}
	if agent := sidecarUpdateAgent(spec, agents); agent.Name != "" {
		rememberEnabledControl(cmd.ErrOrStderr(), agent)
	}
	return nil
}

// errAgentControlSidecarServiceStart marks a service file that was written
// but whose service manager (launchctl, systemctl) did not start it.
var errAgentControlSidecarServiceStart = errors.New("sidecar service was installed but did not start")

// runSidecarServiceManager runs launchctl or systemctl. It is a variable so
// tests never touch the real user session.
var runSidecarServiceManager = runServiceManagerCommand

// runServiceManagerCommand returns what the command printed with its error.
func runServiceManagerCommand(name string, args ...string) error {
	output, err := exec.Command(name, args...).CombinedOutput()
	if err != nil {
		detail := strings.TrimSpace(string(output))
		if detail != "" {
			return fmt.Errorf("%s %s: %w: %s", name, strings.Join(args, " "), err, detail)
		}
		return fmt.Errorf("%s %s: %w", name, strings.Join(args, " "), err)
	}
	return nil
}

var errAgentControlSidecarServiceUnsupported = errors.New("sidecar service install is not implemented on this OS")

// agentControlSidecarServiceFile is the service definition path for this OS,
// or "" where no service manager is supported.
func agentControlSidecarServiceFile(spec agentControlSidecarSpec) string {
	switch runtime.GOOS {
	case "darwin":
		return spec.launchdPath()
	case "linux":
		return spec.systemdPath()
	default:
		return ""
	}
}

func validCodexHome(home string) bool {
	return filepath.IsAbs(home) && filepath.Clean(home) == home && strings.TrimSpace(home) == home && !strings.ContainsAny(home, "\r\n")
}

// Refuse to retarget an installed service during a refresh. Both the daemon
// start path and automatic service repair must respect the original profile.
func checkCodexServiceHome(spec agentControlSidecarSpec) error {
	if spec.Command != "codex" {
		return nil
	}
	home := os.Getenv("CODEX_HOME")
	if home != "" && !validCodexHome(home) {
		return fmt.Errorf("CODEX_HOME must be a clean absolute path")
	}
	path := agentControlSidecarServiceFile(spec)
	if path == "" {
		return nil
	}
	data, err := os.ReadFile(path)
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		return err
	}
	body := string(data)
	if strings.Contains(body, "CODEX_HOME=") || strings.Contains(body, "<key>CODEX_HOME</key>") {
		if home != "" {
			if runtime.GOOS == "linux" && strings.Contains(body, "\nEnvironment="+systemdQuote("CODEX_HOME="+home)+"\n") {
				return nil
			}
			if _, rest, ok := strings.Cut(body, "<key>CODEX_HOME</key>"); runtime.GOOS == "darwin" && ok && strings.HasPrefix(strings.TrimSpace(rest), "<string>"+xmlEscapeAttr(home)+"</string>") {
				return nil
			}
		}
		return fmt.Errorf("set CODEX_HOME to the installed Codex profile or disable the sidecar before switching profiles")
	}
	return nil
}

func installAgentControlSidecarService(spec agentControlSidecarSpec, out io.Writer) error {
	if err := checkCodexServiceHome(spec); err != nil {
		return err
	}
	self, err := os.Executable()
	if err != nil {
		return err
	}
	// Enabling again lifts a previous `sidecar disable`.
	_ = os.Remove(spec.disabledMarkerPath())
	if runtime.GOOS == "darwin" || runtime.GOOS == "linux" {
		if _, _, err := prepareSidecar(context.Background(), spec, runtimePins[spec.PackageName], true); err != nil {
			return err
		}
	}
	switch runtime.GOOS {
	case "darwin":
		return writeAgentControlSidecarLaunchd(spec, self, out)
	case "linux":
		return writeAgentControlSidecarSystemd(spec, self, out)
	default:
		return fmt.Errorf(
			"%w (%s); use preloop %s sidecar run",
			errAgentControlSidecarServiceUnsupported,
			runtime.GOOS,
			spec.Command,
		)
	}
}

// agentControlSidecarServiceInstaller installs and starts the sidecar
// service. It is a variable so tests never touch launchctl or systemctl.
var agentControlSidecarServiceInstaller = installAgentControlSidecarService

// codexSidecarManualHint is the command to print when onboarding does not
// start the service itself: enable where a service manager is supported,
// otherwise the foreground run command.
func codexSidecarManualHint(spec agentControlSidecarSpec) string {
	if agentControlSidecarServiceFile(spec) == "" {
		return "Run `preloop " + spec.Command + " sidecar run` to start the sidecar."
	}
	return "Run `preloop " + spec.Command + " sidecar enable` to keep the sidecar up."
}

// resolveCodexSidecarInvocation reports whether the sidecar binary can run.
// It is a variable so tests do not depend on the host's npm install.
var resolveCodexSidecarInvocation = func(spec agentControlSidecarSpec) error {
	_, err := resolveAgentControlSidecarInvocation(spec)
	return err
}

// codexSidecarRunning reports whether the service manager has a live
// sidecar process. It is a variable so tests never ask the real launchd or
// systemd.
var codexSidecarRunning = func(spec agentControlSidecarSpec) bool {
	_, pid := sidecarServiceState(spec)
	return pid > 0
}

// codexPluginInstallFailed reports whether onboarding tried and failed to
// install the runtime plugin the sidecar service would run.
func codexPluginInstallFailed(pluginResult map[string]interface{}) bool {
	status, _ := pluginResult["control_plugin_install_status"].(string)
	if status == "" || strings.HasPrefix(status, "installed") {
		return false
	}
	return pluginResult["control_plugin_verified"] != true
}

// maybeEnableCodexSidecarOnOnboard installs the Codex Agent Control sidecar
// service after onboarding wrote ~/.codex/preloop-control.json, so Talk can
// connect without a manual step. It is idempotent and honours --no-sidecar.
// It skips the install when the plugin is missing (the service would crash
// loop) and only prints the manual command on any failure; it never fails
// the enrollment.
func maybeEnableCodexSidecarOnOnboard(
	agent AgentConfig,
	opts managedEnrollmentOptions,
	pluginResult map[string]interface{},
	out io.Writer,
) {
	if !supportsAgentControlChannel(agent) {
		return
	}
	var spec agentControlSidecarSpec
	switch runtimeSessionSourceTypeForAgent(agent.Name) {
	case "codex":
		spec = codexAgentControlSidecarSpec()
	case "opencode":
		// Headless OpenCode, so control works with no window open.
		spec = openCodeAgentControlSidecarSpec()
	default:
		return
	}
	if !spec.controlConfigured() {
		return
	}
	hint := codexSidecarManualHint(spec)
	if opts.NoSidecar {
		fmt.Fprintf(out, "  %s Agent Control sidecar not started (--no-sidecar). %s\n", spec.DisplayName, hint) //nolint:errcheck
		return
	}
	path := agentControlSidecarServiceFile(spec)
	if path == "" {
		fmt.Fprintf(out, "  %s Agent Control sidecar service is not supported on %s. %s\n", spec.DisplayName, runtime.GOOS, hint) //nolint:errcheck
		return
	}
	_, statErr := os.Stat(path)
	existed := statErr == nil
	if existed && codexSidecarRunning(spec) {
		// A healthy service is left alone: reinstalling would restart it
		// in the middle of a turn. preloop update drains it instead.
		fmt.Fprintf(out, "  %s Agent Control sidecar service already running (%s)\n", spec.DisplayName, path) //nolint:errcheck
		return
	}
	if codexPluginInstallFailed(pluginResult) {
		fmt.Fprintf(out, "  %s Agent Control sidecar service not installed: the %s plugin did not install. Fix the plugin, then: %s\n", spec.DisplayName, spec.DisplayName, hint) //nolint:errcheck
		return
	}
	if err := resolveCodexSidecarInvocation(spec); err != nil {
		fmt.Fprintf(out, "  %s Agent Control sidecar service not installed: %v. %s\n", spec.DisplayName, err, hint) //nolint:errcheck
		return
	}
	if err := agentControlSidecarServiceInstaller(spec, out); err != nil {
		fmt.Fprintf(out, "  Warning: %s Agent Control sidecar service not started: %v. %s\n", spec.DisplayName, err, hint) //nolint:errcheck
		return
	}
	if existed {
		// Reinstalled rather than skipped: the old unit may have a stale
		// job or point at a removed binary.
		fmt.Fprintf(out, "  %s Agent Control sidecar service refreshed (%s)\n", spec.DisplayName, path) //nolint:errcheck
		return
	}
	fmt.Fprintf(out, "  %s Agent Control sidecar service enabled (remove with `preloop %s sidecar disable`; skip with --no-sidecar)\n", spec.DisplayName, spec.Command) //nolint:errcheck
}

func runAgentControlSidecarDisable(spec agentControlSidecarSpec, _ *cobra.Command, _ []string) error {
	return disableAgentControlSidecarService(spec)
}

func removeAgentControlSidecarService(spec agentControlSidecarSpec) error {
	switch runtime.GOOS {
	case "darwin":
		path := spec.launchdPath()
		_ = exec.Command("launchctl", "unload", path).Run()
		return os.Remove(path)
	case "linux":
		_ = exec.Command("systemctl", "--user", "disable", "--now", spec.systemdUnit()).Run()
		return os.Remove(spec.systemdPath())
	default:
		return fmt.Errorf("sidecar service install is not implemented on %s", runtime.GOOS)
	}
}

func runAgentControlSidecarStatus(spec agentControlSidecarSpec, cmd *cobra.Command, _ []string) error {
	pkg, err := managedRuntimePackage(spec.Command, spec.PackageName)
	if err != nil {
		return err
	}
	globals, err := globalSidecarPackages(spec)
	if err != nil {
		return err
	}
	if pkg.version == "" && len(globals) > 0 {
		pkg = globals[0]
	}
	for _, other := range globals {
		if other.dir != pkg.dir {
			fmt.Fprintf(cmd.OutOrStdout(), "alternate npm install: %s at %s\n", other.version, other.dir)
		}
	}
	entry := "missing"
	if pkg.dir != "" {
		entry = filepath.Join(pkg.dir, "dist", "index.js")
	}
	installed := pkg.version
	if installed == "" {
		installed = "missing"
	}
	state, _ := sidecarServiceState(spec)
	fmt.Fprintf(cmd.OutOrStdout(), "plugin: installed %s, required %s\nplugin path: %s\nservice state: %s\n", installed, runtimePins[spec.PackageName], entry, state)
	path := spec.launchdPath()
	if runtime.GOOS == "linux" {
		path = spec.systemdPath()
	}
	if _, err := os.Stat(path); err == nil {
		fmt.Fprintf(cmd.OutOrStdout(), "install: present (%s)\n", path)
	} else {
		fmt.Fprintln(cmd.OutOrStdout(), "install: missing")
	}
	// Connecting to the legacy socket would evict the current launcher.
	if c, err := dialMaintenance(spec); err == nil {
		defer c.Close()
		s, e := c.request("status")
		if e != nil {
			return e
		}
		fmt.Fprintf(cmd.OutOrStdout(), "running plugin: %s (%d active turns)\nrunning path: %s\nsocket: listening\n", s.Version, *s.Active, s.Path)
	} else if info, err := os.Stat(spec.socketPath()); err == nil && info.Mode()&os.ModeSocket != 0 {
		fmt.Fprintln(cmd.OutOrStdout(), "socket: present (legacy or inactive)")
	} else {
		fmt.Fprintln(cmd.OutOrStdout(), "socket: down")
		if line := agentControlSidecarServiceExitStatus(spec); line != "" {
			fmt.Fprintln(cmd.OutOrStdout(), line)
		}
		fmt.Fprintf(cmd.OutOrStdout(), "log: %s\n", spec.logPath())
	}
	return nil
}

// agentControlSidecarServiceManagerOutput runs the service manager query for
// the sidecar job. Tests replace it.
var agentControlSidecarServiceManagerOutput = func(spec agentControlSidecarSpec) (string, error) {
	switch runtime.GOOS {
	case "darwin":
		out, err := exec.Command("launchctl", "list", "ai.preloop."+spec.ServiceSlug).Output()
		return string(out), err
	case "linux":
		out, err := exec.Command(
			"systemctl", "--user", "show", spec.systemdUnit(),
			"--property=ExecMainStatus,ActiveState,MainPID",
		).Output()
		return string(out), err
	default:
		return "", fmt.Errorf("unsupported")
	}
}

// agentControlSidecarServiceExitStatus reports the last exit status the
// service manager recorded for the sidecar job, or "" when unknown.
func agentControlSidecarServiceExitStatus(spec agentControlSidecarSpec) string {
	out, err := agentControlSidecarServiceManagerOutput(spec)
	if err != nil {
		return ""
	}
	for _, line := range strings.Split(out, "\n") {
		line = strings.TrimSpace(line)
		// launchctl list <label>: "LastExitStatus" = 256;
		if strings.HasPrefix(line, `"LastExitStatus"`) {
			_, value, ok := strings.Cut(line, "=")
			if !ok {
				continue
			}
			value = strings.TrimSuffix(strings.TrimSpace(value), ";")
			return "last exit status: " + launchdExitStatusText(value)
		}
		// systemctl show: ExecMainStatus=1
		if value, ok := strings.CutPrefix(line, "ExecMainStatus="); ok {
			return "last exit status: " + strings.TrimSpace(value)
		}
	}
	return ""
}

// launchdExitStatusText turns launchd's wait(2) status into text: a
// non-zero low byte is the terminating signal, otherwise the high byte is
// the exit code. A non-numeric value is returned as is.
func launchdExitStatusText(raw string) string {
	var status int
	if _, err := fmt.Sscanf(raw, "%d", &status); err != nil {
		return raw
	}
	if status < 0 {
		return fmt.Sprintf("%d", status)
	}
	if signal := status & 0x7f; signal != 0 {
		return fmt.Sprintf("terminated by signal %d", signal)
	}
	return fmt.Sprintf("%d", status>>8)
}

func runAgentControlSidecarForeground(spec agentControlSidecarSpec, cmd *cobra.Command, _ []string) error {
	autoPrepareSidecar(cmd.Context(), spec, cmd.ErrOrStderr())
	if spec.Command == "codex" {
		ctx := cmd.Context()
		if ctx == nil {
			ctx = context.Background()
		}
		ctx, stop := context.WithCancel(ctx)
		defer stop()
		go keepCodexLogin(ctx, nil, nil)
	}
	for {
		invocation, err := resolveAgentControlSidecarInvocation(spec)
		if err != nil {
			return err
		}
		child := exec.Command(invocation.bin, append(invocation.args, "run", "--config", spec.ConfigPath())...)
		if cli, err := os.Executable(); err == nil {
			child.Env = append(os.Environ(), "PRELOOP_SIDECAR_CLI="+cli)
		}
		child.Stdout = cmd.OutOrStdout()
		child.Stderr = cmd.ErrOrStderr()
		err = child.Run()
		var exit *exec.ExitError
		if !errors.As(err, &exit) || exit.ExitCode() != 75 {
			return err
		}
		if _, pid := sidecarServiceState(spec); pid == os.Getpid() {
			// KeepAlive and Restart=always relaunch the service after a handoff.
			return nil
		}
	}

}

func writeAgentControlSidecarLaunchd(spec agentControlSidecarSpec, bin string, out io.Writer) error {
	path := spec.launchdPath()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	env := agentControlSidecarServiceEnvFor(spec)
	if err := os.MkdirAll(filepath.Dir(env.LogPath), 0o700); err != nil {
		return err
	}
	body := renderAgentControlSidecarLaunchd(spec, bin, env)
	if err := os.WriteFile(path, []byte(body), 0o644); err != nil {
		return err
	}
	fmt.Fprintf(out, "Installed %s\n", path)
	// A label left loaded by an earlier install (crashed, or pointing at a
	// removed binary) makes "launchctl load" a silent no-op, so replace the
	// job instead of loading on top of it.
	domain := fmt.Sprintf("gui/%d", os.Getuid())
	if err := rebootstrapLaunchdJob(domain, "ai.preloop."+spec.ServiceSlug, path); err != nil {
		return fmt.Errorf("%w: %v", errAgentControlSidecarServiceStart, err)
	}
	return nil
}

func writeAgentControlSidecarSystemd(spec agentControlSidecarSpec, bin string, out io.Writer) error {
	path := spec.systemdPath()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	env := agentControlSidecarServiceEnvFor(spec)
	if err := os.MkdirAll(filepath.Dir(env.LogPath), 0o700); err != nil {
		return err
	}
	if !systemdLogPathUsable(env.LogPath) {
		fmt.Fprintf(out, "Warning: %s cannot be a systemd log target (it has a space, quote or %%); read logs with: journalctl --user -u %s\n", env.LogPath, spec.systemdUnit())
	}
	body := renderAgentControlSidecarSystemd(spec, bin, env)
	if err := os.WriteFile(path, []byte(body), 0o644); err != nil {
		return err
	}
	fmt.Fprintf(out, "Installed %s\n", path)
	if err := runSidecarServiceManager("systemctl", "--user", "daemon-reload"); err != nil {
		return fmt.Errorf("%w: %v", errAgentControlSidecarServiceStart, err)
	}
	// A unit that hit its restart limit stays failed until reset, and
	// "enable --now" leaves an already running old process in place.
	_ = runSidecarServiceManager("systemctl", "--user", "reset-failed", spec.systemdUnit())
	for _, verb := range []string{"enable", "restart"} {
		if err := runSidecarServiceManager("systemctl", "--user", verb, spec.systemdUnit()); err != nil {
			return fmt.Errorf("%w: %v", errAgentControlSidecarServiceStart, err)
		}
	}
	return nil
}

func codexControlConfigPath() string {
	return filepath.Join(codexConfigHome(), "preloop-control.json")
}

// removeCodexAgentControlArtifacts drops the Codex control file and sidecar
// service. It does not touch ~/.codex/config.toml.
func removeCodexAgentControlArtifacts() error {
	if err := removeAgentControlSidecarService(codexAgentControlSidecarSpec()); err != nil && !os.IsNotExist(err) {
		if runtime.GOOS == "darwin" || runtime.GOOS == "linux" {
			return err
		}
	}
	if err := os.Remove(codexControlConfigPath()); err != nil && !os.IsNotExist(err) {
		return fmt.Errorf("failed to remove Codex Agent Control config: %w", err)
	}
	return nil
}

func npmSidecarPackageMissingReason(packageName string, detail string) string {
	detail = strings.TrimSpace(strings.Split(detail, "\n")[0])
	if detail == "" {
		return fmt.Sprintf(
			"Agent Control plugin %s is not available: no npm package and no local source directory",
			packageName,
		)
	}
	return fmt.Sprintf(
		"Agent Control plugin %s is not available: %s",
		packageName,
		detail,
	)
}

func npmSidecarUnavailableResult(installTarget, reason string) map[string]interface{} {
	return map[string]interface{}{
		"control_plugin_installed":      false,
		"control_plugin_verified":       false,
		"control_plugin_verification":   reason,
		"control_plugin_install_status": "plugin_not_available",
		"control_plugin_install_target": installTarget,
		"control_plugin_install_error":  reason,
	}
}

func installTargetIsLocalSource(installTarget string) bool {
	info, err := os.Stat(installTarget)
	return err == nil && info.IsDir()
}

// probeNpmPackageListed reports whether npm can see the registry package.
// A missing package is a clean miss. A missing npm binary is also a miss.
// Tests replace this seam so the check never depends on a published package.
var probeNpmPackageListed = func(packageName string) (bool, string) {
	npmPath, err := resolveRuntimeExecutable("npm")
	if err != nil {
		return false, "npm was not found and no local source directory is present"
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	output, cmdErr := exec.CommandContext(ctx, npmPath, "view", packageName, "version", "--json").CombinedOutput()
	if cmdErr != nil {
		message := strings.TrimSpace(string(output))
		if message == "" {
			message = cmdErr.Error()
		}
		return false, message
	}
	return true, ""
}
