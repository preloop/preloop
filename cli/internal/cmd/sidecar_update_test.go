package cmd

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/preloop/preloop/cli/internal/version"
	"net"
	"os"
	"path/filepath"
	"reflect"
	"runtime"
	"strings"
	"sync/atomic"
	"testing"
	"testing/fstest"
	"time"

	"github.com/preloop/preloop/cli/internal/testenv"
	"github.com/spf13/cobra"
)

func writeRuntimeFixture(t *testing.T, dir, name, version, entry string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(filepath.Join(dir, entry)), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, entry), []byte("// package entry\n"), 0600); err != nil {
		t.Fatal(err)
	}
	data, _ := json.Marshal(map[string]string{"name": name, "version": version})
	if err := os.WriteFile(filepath.Join(dir, "package.json"), data, 0600); err != nil {
		t.Fatal(err)
	}
}

func TestRuntimePinsMatchManifests(t *testing.T) {
	for _, r := range []string{"harness", "opencode", "codex", "claude", "openclaw"} {
		name := "@preloop-ai/" + r + "-plugin"
		pkg, err := readRuntimePackage(filepath.Join("..", "..", "..", "runtime-plugins", r+"-preloop"), name)
		if err != nil || pkg.version == "" || runtimePins[name] != pkg.version {
			t.Fatalf("%s: regenerate runtime pins", r)
		}
	}
}

func TestRuntimeInstallStagedAndRetried(t *testing.T) {
	testenv.SetTempHome(t)
	spec := claudeAgentControlSidecarSpec()
	pin := runtimePins[spec.PackageName]
	legacy := t.TempDir()
	writeRuntimeFixture(t, filepath.Join(legacy, spec.PackageName), spec.PackageName, "0.0.1", "dist/index.js")
	pinClaudeNpmGlobalRoots(t, []string{legacy})
	original, assets := installRuntimeNPM, runtimeBundles
	t.Cleanup(func() { installRuntimeNPM, runtimeBundles = original, assets })
	runtimeBundles = fstest.MapFS{runtimeTarball(spec.PackageName, pin): &fstest.MapFile{Data: []byte("release bundle")}}
	calls := 0
	installRuntimeNPM = func(ctx context.Context, prefix, target string) error {
		calls++
		if data, err := os.ReadFile(target); err != nil || string(data) != "release bundle" {
			t.Fatal("expected embedded tarball")
		}
		writeRuntimeFixture(t, packageDir(prefix, spec.PackageName), spec.PackageName, pin, "dist/index.js")
		if calls == 1 {
			return errors.New("interrupted install")
		}
		return nil
	}
	if _, _, err := prepareSidecar(t.Context(), spec, pin, false); err == nil {
		t.Fatal("expected install failure")
	}
	if pkg, err := managedRuntimePackage("claude", spec.PackageName); err != nil || pkg.version != "" {
		t.Fatal("partial installation visible")
	}
	for i := 0; i < 2; i++ {
		pkg, changed, err := prepareSidecar(t.Context(), spec, pin, false)
		if err != nil || changed != (i == 0) || pkg.version != pin || calls != 2 {
			t.Fatalf("retry %d: changed=%t error=%v", i, changed, err)
		}
	}
}

func TestSidecarUpdateDrainsRunningVersionOnRetry(t *testing.T) {
	if runtime.GOOS != "darwin" && runtime.GOOS != "linux" {
		t.Skip("user services")
	}
	home, err := os.MkdirTemp("/tmp", "pl-drain-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(home) })
	testenv.SetHome(t, home)
	spec := claudeAgentControlSidecarSpec()
	spec.ServiceSlug = "test-runtime-update"
	pin := runtimePins[spec.PackageName]
	writeRuntimeFixture(t, packageDir(filepath.Join(runtimePrefix("claude"), pin), spec.PackageName), spec.PackageName, pin, "dist/index.js")
	file := agentControlSidecarServiceFile(spec)
	if err := os.MkdirAll(filepath.Dir(file), 0700); err != nil {
		t.Fatal(err)
	}
	env := agentControlSidecarServiceEnv{Home: home, PluginEntry: servicePluginEntry(spec)}
	body := renderAgentControlSidecarLaunchd(spec, "/bin/preloop", env)
	if runtime.GOOS == "linux" {
		body = renderAgentControlSidecarSystemd(spec, "/bin/preloop", env)
	}
	expected, err := filepath.EvalSymlinks(filepath.Join(packageDir(filepath.Join(runtimePrefix("claude"), pin), spec.PackageName), "dist", "index.js"))
	if err != nil {
		t.Fatal(err)
	}
	pinClaudeNpmGlobalRoots(t, []string{t.TempDir()})
	if err := os.WriteFile(file, []byte(body), 0600); err != nil {
		t.Fatal(err)
	}
	ln, err := net.Listen("unix", spec.socketPath()+".update")
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	var active, restarts, drains atomic.Int32
	active.Store(2)
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			go func() {
				defer c.Close()
				sc := bufio.NewScanner(c)
				for sc.Scan() {
					v, pid := "0.0.1", 10
					if restarts.Load() > 0 {
						v, pid = pin, 11
					}
					if sc.Text() == "drain" {
						drains.Add(1)
					}
					fmt.Fprintf(c, "{\"version\":%q,\"plugin_path\":%q,\"supervisor\":40,\"pid\":%d,\"active\":%d}\n", v, expected, pid, active.Load())
				}
			}()
		}
	}()
	oldOut, oldRun, oldBound := agentControlSidecarServiceManagerOutput, runSidecarServiceManager, sidecarDrainWindow
	t.Cleanup(func() {
		agentControlSidecarServiceManagerOutput, runSidecarServiceManager, sidecarDrainWindow = oldOut, oldRun, oldBound
	})
	sidecarDrainWindow = 0
	agentControlSidecarServiceManagerOutput = func(agentControlSidecarSpec) (string, error) { return "MainPID=40\nActiveState=active", nil }
	runSidecarServiceManager = func(name string, args ...string) error {
		if !strings.Contains(strings.Join(args, " "), "test-runtime-update") || active.Load() != 0 || drains.Load() == 0 {
			t.Fatal("unsafe restart")
		}
		restarts.Add(1)
		return nil
	}
	cmd := &cobra.Command{}
	cmd.SetContext(t.Context())
	cmd.Flags().Bool("yes", true, "")
	action, err := refreshSidecar(cmd, spec)
	if err != nil || !strings.Contains(action, "2 active turns") || restarts.Load() != 0 {
		t.Fatalf("defer = %q, %v", action, err)
	}
	active.Store(0)
	action, err = refreshSidecar(cmd, spec)
	if err != nil || !strings.Contains(action, "restarted") || restarts.Load() != 1 {
		t.Fatalf("retry = %q, %v", action, err)
	}
	if action, err = refreshSidecar(cmd, spec); err != nil || action != "" || restarts.Load() != 1 {
		t.Fatalf("no-op = %q, %v", action, err)
	}
	// A loaded job can have no PID after a failed launchd start. A CLI
	// replacement must still register it and verify the worker answers.
	previousUsesBinary := sidecarUsesCurrentBinary
	t.Cleanup(func() { sidecarUsesCurrentBinary = previousUsesBinary })
	sidecarUsesCurrentBinary = func(agentControlSidecarSpec) (bool, error) { return true, nil }
	agentControlSidecarServiceManagerOutput = func(agentControlSidecarSpec) (string, error) {
		if restarts.Load() == 1 {
			return "MainPID=0\nActiveState=failed", nil
		}
		return "MainPID=40\nActiveState=active", nil
	}
	runSidecarServiceManager = func(name string, args ...string) error {
		command := strings.Join(args, " ")
		if strings.HasPrefix(command, "print ") {
			return errors.New("job not loaded")
		}
		if strings.HasPrefix(command, "bootstrap ") || strings.HasPrefix(command, "--user restart ") {
			restarts.Add(1)
		}
		return nil
	}
	cmd.Use = postUpdateSetupCommand
	action, err = refreshSidecar(cmd, spec)
	if err != nil || !strings.Contains(action, "re-registered and verified") || restarts.Load() != 2 {
		t.Fatalf("replacement = %q, %v", action, err)
	}
	t.Logf("Runtime plugins: %s %s", spec.DisplayName, action)

	cmd.Use = ""
	ln.Close()
	if action, err = refreshSidecar(cmd, spec); err != nil || !strings.Contains(action, "unknown") || restarts.Load() != 2 {
		t.Fatalf("legacy = %q, %v", action, err)
	}
}

func TestRuntimeUpdateChecksInstalledIntegrationsWithYes(t *testing.T) {
	resetUpdateFlags(t)
	withVersionCheckServer(t, "1.2.3")
	oldVersion := version.Version
	version.Version = "1.2.3"
	t.Cleanup(func() { version.Version = oldVersion })
	old := reconcileRuntimePackages
	calls := 0
	reconcileRuntimePackages = func(*cobra.Command) error { calls++; return nil }
	t.Cleanup(func() { reconcileRuntimePackages = old })
	updateCmd.Flags().Set("yes", "true")
	for _, check := range []string{"true", "false"} {
		updateCmd.Flags().Set("check", check)
		if err := runUpdate(updateCmd, nil); err != nil {
			t.Fatal(err)
		}
	}
	if calls != 1 {
		t.Fatalf("expected one runtime reconciliation, got %d", calls)
	}
}

func TestRegisteredHostPluginsUseReleasePins(t *testing.T) {
	testenv.SetTempHome(t)
	writeRuntimeFixture(t, packageDir(harnessPluginRoot(), harnessPluginPackage), harnessPluginPackage, "0.0.1", "pi.mjs")
	if err := writeOpenCodeUserConfig(map[string]any{"plugin": []string{"keep", openCodePluginPackageName}}); err != nil {
		t.Fatal(err)
	}
	old := installRuntimeNPM
	t.Cleanup(func() { installRuntimeNPM = old })
	count := 0
	installRuntimeNPM = func(_ context.Context, prefix, target string) error {
		name, v, _ := strings.Cut(strings.TrimPrefix(target, "@"), "@")
		name = "@" + name
		entry := "dist/plugin.js"
		if name == harnessPluginPackage {
			entry = "pi.mjs"
		}
		writeRuntimeFixture(t, packageDir(prefix, name), name, v, entry)
		count++
		return nil
	}
	for _, fn := range []func(context.Context) (string, error){refreshHarness, refreshOpenCode} {
		if _, err := fn(t.Context()); err != nil {
			t.Fatal(err)
		}
		if action, err := fn(t.Context()); err != nil || action != "" {
			t.Fatalf("expected no-op: %q %v", action, err)
		}
	}
	doc, _, err := loadOpenCodeUserConfig()
	if err != nil || count != 2 || openCodeManagedVersion(openCodeRegisteredSpec(doc)) != runtimePins[openCodePluginPackageName] {
		t.Fatal("OpenCode registration missing")
	}
	if !removeOpenCodePluginRegistration(doc) || fmt.Sprint(doc["plugin"]) != "[keep]" {
		t.Fatal("unrelated registration changed")
	}
}

func TestRuntimeCapabilityUpdateScopedByPolicy(t *testing.T) {
	testenv.SetTempHome(t)
	spec := codexAgentControlSidecarSpec()
	pinClaudeNpmGlobalRoots(t, nil)
	old := installRuntimeNPM
	t.Cleanup(func() { installRuntimeNPM = old })
	calls := 0
	installRuntimeNPM = func(_ context.Context, prefix, target string) error {
		if target != spec.PackageName+"@2.0.0" {
			t.Fatalf("target %q", target)
		}
		writeRuntimeFixture(t, packageDir(prefix, spec.PackageName), spec.PackageName, "2.0.0", "dist/index.js")
		calls++
		return nil
	}
	cmd := &cobra.Command{}
	cmd.SetContext(t.Context())
	var out bytes.Buffer
	cmd.SetOut(&out)
	path := filepath.Join(t.TempDir(), "managed.yaml")
	t.Setenv("PRELOOP_MANAGED_CONFIG", path)
	for _, policy := range []string{"{}", "sidecar: {auto_update: true}"} {
		if err := os.WriteFile(path, []byte(policy), 0600); err != nil {
			t.Fatal(err)
		}
		if err := updateRuntimePackageCmd.RunE(cmd, []string{"codex", "1.0.0", "2.0.0"}); err != nil {
			t.Fatal(err)
		}
		if policy == "{}" && calls != 0 {
			t.Fatal("managed installation did not opt in")
		}
	}
	if calls != 1 || strings.TrimSpace(out.String()) != "restart" {
		t.Fatal("missing restart request")
	}
	if err := updateRuntimePackageCmd.RunE(cmd, []string{"codex", "1.0.0", "file:../fixture"}); err == nil {
		t.Fatal("accepted a package source from the wire")
	}
}

func TestSidecarServiceRestartCommands(t *testing.T) {
	spec := codexAgentControlSidecarSpec()
	prev := runSidecarServiceManager
	t.Cleanup(func() { runSidecarServiceManager = prev })
	for platform, want := range map[string]string{
		"linux":  "systemctl --user try-restart preloop-codex-sidecar.service",
		"darwin": fmt.Sprintf("launchctl kickstart -k gui/%d/ai.preloop.codex-sidecar", os.Getuid()),
	} {
		got := ""
		runSidecarServiceManager = func(name string, args ...string) error { got = name + " " + strings.Join(args, " "); return nil }
		if err := restartSidecarService(spec, platform); err != nil || got != want {
			t.Errorf("restart %s = %q, %v", platform, got, err)
		}
	}
}

func TestReplacementReregistersBothLaunchdSidecars(t *testing.T) {
	testenv.SetTempHome(t)
	previous := runSidecarServiceManager
	t.Cleanup(func() { runSidecarServiceManager = previous })
	for _, spec := range sidecarSpecs() {
		var calls []string
		runSidecarServiceManager = func(name string, args ...string) error {
			calls = append(calls, name+" "+strings.Join(args, " "))
			if args[0] == "bootout" || args[0] == "print" {
				return errors.New("job was not loaded")
			}
			return nil
		}
		if err := reregisterSidecarService(spec, "darwin"); err != nil {
			t.Fatal(err)
		}
		domain := fmt.Sprintf("gui/%d", os.Getuid())
		want := []string{
			"launchctl bootout " + domain + "/ai.preloop." + spec.ServiceSlug,
			"launchctl print " + domain + "/ai.preloop." + spec.ServiceSlug,
			"launchctl bootstrap " + domain + " " + spec.launchdPath(),
		}
		if !reflect.DeepEqual(calls, want) {
			t.Errorf("%s re-registration = %v, want %v", spec.Command, calls, want)
		}
	}
}

// fakeLaunchd models launchd's label table: bootout returns before the job
// is gone, and bootstrap of a label that is still loaded fails with 5.
type fakeLaunchd struct {
	loaded       map[string]bool
	exitingPolls map[string]int
	bootstraps   []string
}

func (f *fakeLaunchd) run(name string, args ...string) error {
	if name != "launchctl" {
		return fmt.Errorf("unexpected %s", name)
	}
	switch args[0] {
	case "bootout":
		if !f.loaded[args[1]] {
			return errors.New("exit status 3: Boot-out failed: 3: No such process")
		}
		f.exitingPolls[args[1]] = 3
		return errors.New("exit status 36: Boot-out failed: 36: Operation now in progress")
	case "print":
		if f.exitingPolls[args[1]] > 0 {
			f.exitingPolls[args[1]]--
			if f.exitingPolls[args[1]] == 0 {
				f.loaded[args[1]] = false
			}
		}
		if f.loaded[args[1]] {
			return nil
		}
		return errors.New("exit status 113: Could not find service")
	case "bootstrap":
		f.bootstraps = append(f.bootstraps, args[2])
		for target, on := range f.loaded {
			if on && strings.HasSuffix(args[2], strings.TrimPrefix(target, args[1]+"/")+".plist") {
				return errors.New("exit status 5: Bootstrap failed: 5: Input/output error")
			}
		}
		return nil
	}
	return nil
}

func TestReregisterWaitsForBootoutOfEveryLaunchdSidecar(t *testing.T) {
	testenv.SetTempHome(t)
	previous, prevPoll := runSidecarServiceManager, launchdPoll
	t.Cleanup(func() { runSidecarServiceManager, launchdPoll = previous, prevPoll })
	launchdPoll = time.Millisecond
	domain := fmt.Sprintf("gui/%d", os.Getuid())
	fake := &fakeLaunchd{loaded: map[string]bool{}, exitingPolls: map[string]int{}}
	for _, spec := range sidecarSpecs() {
		fake.loaded[domain+"/ai.preloop."+spec.ServiceSlug] = true
	}
	runSidecarServiceManager = fake.run
	for _, spec := range sidecarSpecs() {
		if err := reregisterSidecarService(spec, "darwin"); err != nil {
			t.Fatalf("%s: %v", spec.Command, err)
		}
		if fake.loaded[domain+"/ai.preloop."+spec.ServiceSlug] {
			t.Fatalf("%s still loaded before bootstrap", spec.Command)
		}
	}
	if len(fake.bootstraps) != len(sidecarSpecs()) {
		t.Fatalf("bootstraps = %v", fake.bootstraps)
	}
}

func TestReregisterReportsAJobThatNeverUnloads(t *testing.T) {
	testenv.SetTempHome(t)
	previous, prevPoll, prevWait := runSidecarServiceManager, launchdPoll, launchdUnloadWait
	t.Cleanup(func() {
		runSidecarServiceManager, launchdPoll, launchdUnloadWait = previous, prevPoll, prevWait
	})
	launchdPoll, launchdUnloadWait = time.Millisecond, 20*time.Millisecond
	bootstrapped := false
	runSidecarServiceManager = func(name string, args ...string) error {
		bootstrapped = bootstrapped || args[0] == "bootstrap"
		return nil // bootout "succeeds" and print keeps finding the job
	}
	err := reregisterSidecarService(claudeAgentControlSidecarSpec(), "darwin")
	if err == nil || bootstrapped {
		t.Fatalf("err=%v bootstrapped=%v", err, bootstrapped)
	}
}

func TestOpenClawUpdateUsesNativeInstaller(t *testing.T) {
	skipNoShebangOnWindows(t, "fake marketplace binaries")
	state := t.TempDir()
	t.Setenv("OPENCLAW_STATE_DIR", state)
	const name = "@preloop-ai/openclaw-plugin"
	dir := filepath.Join(state, "extensions", "preloop-plugin")
	writeRuntimeFixture(t, dir, name, "0.0.1", "dist/index.js")
	bin := t.TempDir()
	t.Setenv("PATH", bin)
	t.Setenv("TEST_REQUIRED", runtimePins[name])
	writeExecutableForTest(t, filepath.Join(bin, "npm"), `#!/bin/sh
[ "$1" = pack ] && [ "$2" = "@preloop-ai/openclaw-plugin@$TEST_REQUIRED" ] || exit 1
: > plugin.tgz
`)
	writeExecutableForTest(t, filepath.Join(bin, "openclaw"), `#!/bin/sh
[ "$1 $2" = "plugins install" ] && [ -f "$3" ] || exit 1
printf '{"name":"@preloop-ai/openclaw-plugin","version":"%s"}' "$TEST_REQUIRED" > "$OPENCLAW_STATE_DIR/extensions/preloop-plugin/package.json"
`)
	if action, err := refreshOpenClaw(); err != nil || action == "" {
		t.Fatalf("install: %q %v", action, err)
	}
	if action, err := refreshOpenClaw(); err != nil || action != "" {
		t.Fatalf("no-op: %q %v", action, err)
	}
}

func TestDuplicateNpmPrefixesAndDanglingUserShim(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("npm Unix bin links")
	}
	home := testenv.SetTempHome(t)
	spec := claudeAgentControlSidecarSpec()
	pin := runtimePins[spec.PackageName]
	pkg := runtimePackage{pin, packageDir(filepath.Join(runtimePrefix("claude"), pin), spec.PackageName)}
	writeRuntimeFixture(t, pkg.dir, spec.PackageName, pin, "dist/index.js")
	var roots, dirs []string
	for i := 0; i < 3; i++ {
		prefix := filepath.Join(home, fmt.Sprintf("prefix-%d", i))
		root := filepath.Join(prefix, "lib", "node_modules")
		dir := filepath.Join(prefix, "bin")
		if err := os.MkdirAll(dir, 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.Symlink("../lib/node_modules/"+spec.PackageName+"/dist/index.js", filepath.Join(dir, spec.BinName)); err != nil {
			t.Fatal(err)
		}
		if i != 0 {
			writeRuntimeFixture(t, filepath.Join(root, spec.PackageName), spec.PackageName, fmt.Sprintf("0.0.%d", i), "dist/index.js")
		}
		roots = append(roots, root)
		dirs = append(dirs, dir)
	}
	pinClaudeNpmGlobalRoots(t, roots)
	t.Setenv("PATH", strings.Join(dirs, string(os.PathListSeparator)))
	all, err := globalSidecarPackages(spec)
	if err != nil || len(all) != 2 {
		t.Fatalf("installed copies: %d %v", len(all), err)
	}
	if changed, err := activateSidecarEntry(spec, pkg, true); err != nil || !changed {
		t.Fatalf("activation: %v, %v", changed, err)
	}
	want, err := filepath.EvalSymlinks(filepath.Join(pkg.dir, "dist", "index.js"))
	if err != nil {
		t.Fatal(err)
	}
	for _, dir := range dirs {
		got, err := filepath.EvalSymlinks(filepath.Join(dir, spec.BinName))
		if err != nil || got != want {
			t.Fatalf("shim = %q %v", got, err)
		}
	}
	env := agentControlSidecarServiceEnvFor(spec)
	for _, body := range []string{renderAgentControlSidecarLaunchd(spec, "/bin/preloop", env), renderAgentControlSidecarSystemd(spec, "/bin/preloop", env)} {
		if !strings.Contains(body, sidecarEntryEnv) || !strings.Contains(body, servicePluginEntry(spec)) {
			t.Fatal("service did not pin absolute entry")
		}
	}
}

func TestOpenCodeUpdateKeepsNewerNativeInstall(t *testing.T) {
	testenv.SetTempHome(t)
	cache := t.TempDir()
	t.Setenv("XDG_CACHE_HOME", cache)
	if err := writeOpenCodeUserConfig(map[string]any{"plugin": []string{openCodePluginPackageName}}); err != nil {
		t.Fatal(err)
	}
	prefix := filepath.Join(cache, "opencode", "packages", openCodePluginPackageName+"@latest")
	writeRuntimeFixture(t, packageDir(prefix, openCodePluginPackageName), openCodePluginPackageName, "9.0.0", "dist/plugin.js")
	if action, err := refreshOpenCode(t.Context()); action != "" || err != nil {
		t.Fatalf("newer native installation changed: %q %v", action, err)
	}
}

func TestSidecarManagerReportedState(t *testing.T) {
	original := agentControlSidecarServiceManagerOutput
	t.Cleanup(func() { agentControlSidecarServiceManagerOutput = original })
	for _, tc := range []struct {
		reported, state string
		pid             int
	}{
		{`"PID" = 42;`, "running", 42},
		{"MainPID=24\nActiveState=active", "running", 24},
		{"MainPID=0\nActiveState=failed", "failed", 0},
		{"", "stopped", 0},
		{`"PID" = bogus;`, "stopped", 0},
	} {
		agentControlSidecarServiceManagerOutput = func(agentControlSidecarSpec) (string, error) { return tc.reported, nil }
		state, pid := sidecarServiceState(claudeAgentControlSidecarSpec())
		if state != tc.state || pid != tc.pid {
			t.Errorf("%q produced %q %d", tc.reported, state, pid)
		}
	}
}

func TestPinExistingServicePreservesSettingsAndStatus(t *testing.T) {
	if runtime.GOOS != "darwin" && runtime.GOOS != "linux" {
		t.Skip("user service definitions")
	}
	home := testenv.SetTempHome(t)
	spec := codexAgentControlSidecarSpec()
	spec.ServiceSlug = "scratch-pin-test"
	file := agentControlSidecarServiceFile(spec)
	if err := os.MkdirAll(filepath.Dir(file), 0700); err != nil {
		t.Fatal(err)
	}
	env := agentControlSidecarServiceEnv{Home: home, Path: "/custom/bin"}
	body := renderAgentControlSidecarLaunchd(spec, "/bin/preloop", env)
	if runtime.GOOS == "linux" {
		body = renderAgentControlSidecarSystemd(spec, "/bin/preloop", env)
	}
	if err := os.WriteFile(file, []byte(body), 0600); err != nil {
		t.Fatal(err)
	}
	for _, want := range []bool{true, false} {
		changed, err := pinInstalledSidecarService(spec)
		if err != nil || changed != want {
			t.Fatalf("pin changed=%v error=%v", changed, err)
		}
	}
	data, err := os.ReadFile(file)
	if err != nil || !strings.Contains(string(data), "/custom/bin") {
		t.Fatal("lost original service setting")
	}
	if runtime.GOOS == "linux" {
		data, err = os.ReadFile(filepath.Join(file+".d", "50-preloop-plugin.conf"))
	}
	if err != nil || !strings.Contains(string(data), sidecarEntryEnv) || !strings.Contains(string(data), servicePluginEntry(spec)) {
		t.Fatal("missing absolute pin")
	}
	pkg := packageDir(filepath.Join(runtimePrefix("codex"), "1.0.0"), spec.PackageName)
	writeRuntimeFixture(t, pkg, spec.PackageName, "1.0.0", "dist/index.js")
	pinClaudeNpmGlobalRoots(t, []string{t.TempDir()})
	old := agentControlSidecarServiceManagerOutput
	t.Cleanup(func() { agentControlSidecarServiceManagerOutput = old })
	agentControlSidecarServiceManagerOutput = func(agentControlSidecarSpec) (string, error) { return "MainPID=0\nActiveState=inactive", nil }
	cmd := &cobra.Command{}
	var out bytes.Buffer
	cmd.SetOut(&out)
	if err := runAgentControlSidecarStatus(spec, cmd, nil); err != nil {
		t.Fatal(err)
	}
	for _, s := range []string{"installed 1.0.0, required " + runtimePins[spec.PackageName], filepath.Join(pkg, "dist", "index.js"), "service state: inactive", "socket: down"} {
		if !strings.Contains(out.String(), s) {
			t.Fatalf("status missing %q", s)
		}
	}
}

// launchd can still answer 5 for a bootstrap right after print stops finding
// the job; the bootstrap is retried until the deadline, then reported.
func TestReregisterRetriesABootstrapThatRacesTheTeardown(t *testing.T) {
	testenv.SetTempHome(t)
	previous, prevPoll, prevWait := runSidecarServiceManager, launchdPoll, launchdUnloadWait
	t.Cleanup(func() {
		runSidecarServiceManager, launchdPoll, launchdUnloadWait = previous, prevPoll, prevWait
	})
	launchdPoll = time.Millisecond
	for _, tc := range []struct {
		name     string
		failures int
		wait     time.Duration
		ok       bool
	}{
		{"succeeds on retry", 1, time.Second, true},
		{"reported after the deadline", 1 << 30, 20 * time.Millisecond, false},
	} {
		launchdUnloadWait = tc.wait
		bootstraps := 0
		runSidecarServiceManager = func(name string, args ...string) error {
			switch args[0] {
			case "print":
				return errors.New("exit status 113: Could not find service")
			case "bootstrap":
				bootstraps++
				if bootstraps <= tc.failures {
					return errors.New("exit status 5: Bootstrap failed: 5: Input/output error")
				}
			}
			return nil
		}
		err := reregisterSidecarService(claudeAgentControlSidecarSpec(), "darwin")
		if (err == nil) != tc.ok || bootstraps < 2 {
			t.Fatalf("%s: err=%v bootstraps=%d", tc.name, err, bootstraps)
		}
	}
}

func TestCodexPinSupportsDaemonThreadIDs(t *testing.T) {
	// 0.2.1 only reports the combined reachable_session_ids list.
	if newerPlugin("0.2.2", runtimePins[codexAgentControlSidecarSpec().PackageName]) {
		t.Fatal("live thread steering requires Codex plugin 0.2.2 or newer")
	}
}
