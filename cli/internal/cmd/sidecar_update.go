package cmd

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/url"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/preloop/preloop/cli/internal/config"
	"github.com/spf13/cobra"
)

func sidecarSpecs() []agentControlSidecarSpec {
	return []agentControlSidecarSpec{claudeAgentControlSidecarSpec(), codexAgentControlSidecarSpec()}
}

// Invoked only by a supervised plugin after the server advertises a minimum.
var updateRuntimePackageCmd = &cobra.Command{
	Use: "runtime-package RUNTIME RUNNING REQUIRED", Hidden: true,
	Args:             cobra.ExactArgs(3),
	PersistentPreRun: updateSetupCmd.PersistentPreRun,
	RunE: func(cmd *cobra.Command, args []string) error {
		allowed, err := config.SidecarAutoUpdate()
		if err != nil || !allowed {
			return err
		}
		for _, spec := range sidecarSpecs() {
			if spec.Command != args[0] {
				continue
			}
			if !validPluginVersion(args[1]) || !validPluginVersion(args[2]) {
				return fmt.Errorf("invalid plugin version")
			}
			floor := runtimePins[spec.PackageName]
			if newerPlugin(args[2], floor) {
				floor = args[2]
			}
			if !newerPlugin(floor, args[1]) {
				return nil
			}
			_, _, err := prepareSidecar(cmd.Context(), spec, floor, true)
			if err == nil {
				fmt.Fprintln(cmd.OutOrStdout(), "restart")
			}
			return err
		}
		return fmt.Errorf("unsupported sidecar")
	},
}

type maintenanceStatus struct {
	LauncherAttached bool   `json:"launcher_attached"`
	Path             string `json:"plugin_path"`
	Version          string
	PID              int
	Supervisor       int
	Active           *int
	Error            string
}

type maintenanceClient struct {
	net.Conn
	reader *bufio.Reader
}

func dialMaintenance(spec agentControlSidecarSpec) (*maintenanceClient, error) {
	c, err := net.DialTimeout("unix", spec.socketPath()+".update", time.Second)
	if err != nil {
		return nil, err
	}
	return &maintenanceClient{c, bufio.NewReaderSize(c, 4096)}, nil
}

func (c *maintenanceClient) request(op string) (s maintenanceStatus, err error) {
	if err = c.SetDeadline(time.Now().Add(2 * time.Second)); err != nil {
		return
	}
	if _, err = fmt.Fprintln(c.Conn, op); err != nil {
		return
	}
	line, err := c.reader.ReadSlice('\n')
	if err != nil {
		return s, err
	}
	if err = json.Unmarshal(line, &s); err != nil {
		return
	}
	if s.Error != "" {
		return s, errors.New(s.Error)
	}
	if !validPluginVersion(s.Version) || s.Active == nil || *s.Active < 0 || s.Supervisor <= 0 || s.PID <= 0 {
		return s, fmt.Errorf("incomplete sidecar maintenance response")
	}
	return
}

func sidecarServiceState(spec agentControlSidecarSpec) (string, int) {
	out, err := agentControlSidecarServiceManagerOutput(spec)
	if err != nil {
		return "unavailable", 0
	}
	state := "stopped"
	var pid int
	for _, line := range strings.Split(out, "\n") {
		k, v, ok := strings.Cut(line, "=")
		if !ok {
			continue
		}
		switch strings.Trim(strings.TrimSpace(k), `"`) {
		case "PID", "MainPID":
			pid, _ = strconv.Atoi(strings.TrimSuffix(strings.TrimSpace(v), ";"))
		case "ActiveState":
			state = strings.TrimSpace(v)
		}
	}
	if pid > 0 {
		return "running", pid
	}
	return state, 0
}

func restartSidecarService(spec agentControlSidecarSpec, platform string) error {
	switch platform {
	case "darwin":
		return runSidecarServiceManager("launchctl", "kickstart", "-k", fmt.Sprintf("gui/%d/ai.preloop.%s", os.Getuid(), spec.ServiceSlug))
	case "linux":
		return runSidecarServiceManager("systemctl", "--user", "try-restart", spec.systemdUnit())
	default:
		return errAgentControlSidecarServiceUnsupported
	}
}

func askSidecar(cmd *cobra.Command, prompt string) bool {
	yes, _ := cmd.Flags().GetBool("yes")
	if yes || !loginTerminal() {
		return false
	}
	fmt.Fprint(cmd.OutOrStdout(), prompt+" [y/N] ")
	reader, ok := cmd.InOrStdin().(*bufio.Reader)
	if !ok {
		reader = bufio.NewReader(cmd.InOrStdin())
		cmd.SetIn(reader)
	}
	line, _ := reader.ReadString('\n')
	return strings.EqualFold(strings.TrimSpace(line), "y") || strings.EqualFold(strings.TrimSpace(line), "yes")
}

var sidecarDrainWindow = 30 * time.Second

func pauseSidecar(ctx context.Context) error {
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-time.After(250 * time.Millisecond):
		return nil
	}
}

func refreshSidecar(cmd *cobra.Command, spec agentControlSidecarSpec) (string, error) {
	pkg, changed, err := prepareSidecar(cmd.Context(), spec, runtimePins[spec.PackageName], false)
	if err != nil || pkg.version == "" {
		return "", err
	}
	var action string
	if changed {
		action = "installed " + pkg.version
	}
	if _, err := os.Stat(agentControlSidecarServiceFile(spec)); err != nil {
		return action, nil
	}
	pinned, err := pinInstalledSidecarService(spec)
	if err != nil {
		return action, err
	}
	if pinned {
		action = joinAction(action, "pinned service entry")
	}
	expectedPath := filepath.Join(pkg.dir, "dist", "index.js")
	if real, err := filepath.EvalSymlinks(expectedPath); err == nil {
		expectedPath = real
	}
	state, managerPID := sidecarServiceState(spec)
	if managerPID == 0 {
		if state == "unavailable" && changed {
			return action + " (service unavailable)", nil
		}
		return action, nil
	}
	c, err := dialMaintenance(spec)
	oldPID := 0
	if err != nil {
		if !errors.Is(err, os.ErrNotExist) && !errors.Is(err, syscall.ECONNREFUSED) {
			return action, err
		}
		// An old sidecar has no maintenance protocol. Silence on the socket
		// cannot establish that its sessions are idle.
		if !askSidecar(cmd, fmt.Sprintf("%s cannot report active turns or hand over sessions. Restart this legacy service now?", spec.DisplayName)) {
			return joinAction(action, "restart deferred (active turns unknown); retry preloop update interactively when idle"), nil
		}
	} else {
		defer c.Close()
		s, err := c.request("status")
		if err != nil {
			return action, err
		}
		if managerPID != s.Supervisor {
			return action, fmt.Errorf("maintenance socket belongs to a different process")
		}
		if newerPlugin(s.Version, pkg.version) || (s.Version == pkg.version && s.Path == expectedPath) {
			return action, nil
		}
		oldPID = s.PID
		deadline := time.Now().Add(sidecarDrainWindow)
		for {
			s, err = c.request("drain")
			if err != nil {
				return action, err
			}
			if s.LauncherAttached {
				return joinAction(action, "restart deferred (launcher attached); retry preloop update after closing the local launcher"), nil
			}
			if *s.Active == 0 {
				break
			}
			if !time.Now().Before(deadline) {
				if !askSidecar(cmd, fmt.Sprintf("%s has %d active turns. Wait another 30 seconds?", spec.DisplayName, *s.Active)) {
					return joinAction(action, fmt.Sprintf("restart deferred (%d active turns); retry preloop update after the turns finish", *s.Active)), nil
				}
				deadline = time.Now().Add(sidecarDrainWindow)
			}
			if err := pauseSidecar(cmd.Context()); err != nil {
				return action, err
			}
		}
	}
	if _, pid := sidecarServiceState(spec); pid != managerPID {
		return action, fmt.Errorf("service changed while preparing restart; retry preloop update")
	}
	if err := restartSidecarService(spec, runtime.GOOS); err != nil {
		return action, err
	}
	for deadline := time.Now().Add(20 * time.Second); time.Now().Before(deadline); {
		next, err := dialMaintenance(spec)
		if err == nil {
			s, e := next.request("status")
			next.Close()
			if e == nil && s.PID != oldPID && !newerPlugin(pkg.version, s.Version) && s.Path == expectedPath {
				_, pid := sidecarServiceState(spec)
				if pid == s.Supervisor {
					return joinAction(action, "restarted "+s.Version), nil
				}
			}
		}
		if err := pauseSidecar(cmd.Context()); err != nil {
			return action, err
		}
	}
	return action, fmt.Errorf("replacement service did not report %s; run preloop %s sidecar status", pkg.version, spec.Command)
}

func joinAction(a, b string) string {
	if a == "" {
		return b
	}
	return a + ", " + b
}

var reconcileRuntimePackages = runRuntimeReconciliation

func runRuntimeReconciliation(cmd *cobra.Command) error {
	var changes []string
	var errs []error
	record := func(name, action string, err error) {
		if action != "" {
			changes = append(changes, name+" "+action)
		}
		if err != nil {
			errs = append(errs, fmt.Errorf("%s: %w", name, err))
		}
	}
	for _, s := range sidecarSpecs() {
		action, err := refreshSidecar(cmd, s)
		record(s.DisplayName, action, err)
	}
	action, err := refreshOpenCode(cmd.Context())
	record("OpenCode", action, err)
	action, err = refreshHarness(cmd.Context())
	record("Harness", action, err)
	action, err = refreshOpenClaw()
	record("OpenClaw", action, err)
	if len(changes) == 0 {
		changes = append(changes, "no changes")
	}
	fmt.Fprintln(cmd.OutOrStdout(), "Runtime plugins:", strings.Join(changes, "; "))
	return errors.Join(errs...)
}

func autoPrepareSidecar(ctx context.Context, spec agentControlSidecarSpec, out io.Writer) {
	allowed, err := config.SidecarAutoUpdate()
	if err == nil && allowed {
		_, _, err = prepareSidecar(ctx, spec, runtimePins[spec.PackageName], true)
	}
	if err != nil {
		fmt.Fprintf(out, "%s plugin self-check failed: %v. Run preloop update.\n", spec.DisplayName, err)
	}
}

func refreshHarness(ctx context.Context) (string, error) {
	pkg, err := readRuntimePackage(packageDir(harnessPluginRoot(), harnessPluginPackage), harnessPluginPackage)
	floor := runtimePins[harnessPluginPackage]
	if err != nil || pkg.version == "" || !newerPlugin(floor, pkg.version) {
		return "", err
	}
	if err := installPinnedRuntime(ctx, harnessPluginRoot(), harnessPluginPackage, floor); err != nil {
		return "", err
	}
	pkg, err = readRuntimePackage(packageDir(harnessPluginRoot(), harnessPluginPackage), harnessPluginPackage)
	if err != nil {
		return "", err
	}
	if pkg.version != floor {
		return "", fmt.Errorf("npm did not install %s", floor)
	}
	return "installed " + floor, nil
}

func openCodeManagedURL(pkg runtimePackage) string {
	path := filepath.ToSlash(filepath.Join(pkg.dir, "dist", "plugin.js"))
	if filepath.VolumeName(pkg.dir) != "" {
		path = "/" + path
	}
	return (&url.URL{Scheme: "file", Path: path}).String()
}

func openCodeManagedVersion(entry string) string {
	u, err := url.Parse(entry)
	if err != nil || u.Scheme != "file" {
		return ""
	}
	path := filepath.FromSlash(u.Path)
	if runtime.GOOS == "windows" {
		path = strings.TrimPrefix(path, `\`)
	}
	rel, err := filepath.Rel(runtimePrefix("opencode"), path)
	if err != nil {
		return ""
	}
	version, _, _ := strings.Cut(filepath.ToSlash(rel), "/")
	pkg := runtimePackage{version, packageDir(filepath.Join(runtimePrefix("opencode"), version), openCodePluginPackageName)}
	if validPluginVersion(version) && openCodeManagedURL(pkg) == entry {
		return version
	}
	return ""
}

func refreshOpenCode(ctx context.Context) (string, error) {
	doc, exists, err := loadOpenCodeUserConfig()
	if err != nil || !exists || !openCodePluginRegistered(doc) {
		return "", err
	}
	pkg, err := managedRuntimePackage("opencode", openCodePluginPackageName)
	if err != nil {
		return "", err
	}
	floor := runtimePins[openCodePluginPackageName]
	registration := openCodeRegisteredSpec(doc)
	if v, ok := strings.CutPrefix(registration, openCodePluginPackageName+"@"); ok && validPluginVersion(v) && newerPlugin(v, floor) {
		floor = v
	}
	// OpenCode keys its native package cache by the registered npm spec.
	// A bare registration can already have resolved a newer release.
	if openCodeManagedVersion(registration) == "" {
		cache := os.Getenv("XDG_CACHE_HOME")
		if cache == "" {
			home, err := os.UserHomeDir()
			if err != nil {
				return "", err
			}
			cache = filepath.Join(home, ".cache")
		}
		cacheSpec := registration
		if cacheSpec == openCodePluginPackageName {
			cacheSpec += "@latest"
		}
		native, err := readRuntimePackage(packageDir(filepath.Join(cache, "opencode", "packages", cacheSpec), openCodePluginPackageName), openCodePluginPackageName)
		if err != nil {
			return "", err
		}
		if native.version != "" && !newerPlugin(floor, native.version) {
			return "", nil
		}
	}
	if newerPlugin(floor, pkg.version) {
		pkg, err = installRuntimeRelease(ctx, "opencode", openCodePluginPackageName, floor, "dist/plugin.js")
		if err != nil {
			return "", err
		}
	}
	entry := openCodeManagedURL(pkg)
	if registration == entry {
		return "", nil
	}
	list := asArrayValue(doc["plugin"])
	for i, item := range list {
		if name, ok := item.(string); ok && isOpenCodeRegistration(name) {
			list[i] = entry
		}
	}
	doc["plugin"] = list
	if err := writeOpenCodeUserConfig(doc); err != nil {
		return "", err
	}
	return "installed " + pkg.version + " for next launch", nil
}

// OpenClaw owns its extension directory and applies its native install checks.
func refreshOpenClaw() (string, error) {
	state := os.Getenv("OPENCLAW_STATE_DIR")
	if state == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return "", err
		}
		state = filepath.Join(home, ".openclaw")
	}
	const name = "@preloop-ai/openclaw-plugin"
	dir := filepath.Join(state, "extensions", "preloop-plugin")
	pkg, err := readRuntimePackage(dir, name)
	floor := runtimePins[name]
	if err != nil || pkg.version == "" || !newerPlugin(floor, pkg.version) {
		return "", err
	}
	installer, err := resolveRuntimeExecutable("openclaw")
	if err != nil {
		return "", err
	}
	ok, detail := installOpenClawPluginViaNpmTarball(installer, name+"@"+floor, nil)
	if !ok {
		return "", fmt.Errorf("OpenClaw update failed: %s", detail)
	}
	pkg, err = readRuntimePackage(dir, name)
	if err != nil {
		return "", err
	}
	if pkg.version != floor {
		return "", fmt.Errorf("OpenClaw did not install %s", floor)
	}
	return "installed " + floor + " for next launch", nil
}
