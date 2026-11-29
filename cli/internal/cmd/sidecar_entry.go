package cmd

import (
	"bytes"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
)

const sidecarEntryEnv = "PRELOOP_SIDECAR_ENTRY"

func servicePluginEntry(spec agentControlSidecarSpec) string {
	return filepath.Join(runtimePrefix(spec.Command), spec.BinName)
}

// Publish a stable absolute entry for the service. Global npm shims can
// point into several different prefixes, including removed installations.
func activateSidecarEntry(spec agentControlSidecarSpec, pkg runtimePackage, repairLinks bool) (bool, error) {
	if runtime.GOOS == "windows" {
		return false, nil
	}
	entry := servicePluginEntry(spec)
	lock, err := os.OpenFile(entry+".lock", os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return false, err
	}
	defer lock.Close()
	if err := lockOperatorNoteFile(lock); err != nil {
		return false, err
	}
	defer unlockOperatorNoteFile(lock)
	// Another installer may have published a newer version while we waited.
	newest, err := managedRuntimePackage(spec.Command, spec.PackageName)
	if err != nil {
		return false, err
	}
	if newerPlugin(newest.version, pkg.version) {
		pkg = newest
	}
	target := filepath.Join(pkg.dir, "dist", "index.js")
	if info, err := os.Stat(target); err != nil || !info.Mode().IsRegular() {
		return false, fmt.Errorf("managed entry missing: %s", target)
	}
	changed, err := replaceSidecarLink(entry, target)
	if err != nil || !repairLinks {
		return changed, err
	}
	shims, err := userSidecarShims(spec)
	if err != nil {
		return changed, err
	}
	for _, shim := range shims {
		updated, err := replaceSidecarLink(shim, entry)
		if err != nil {
			return changed, err
		}
		changed = changed || updated
	}
	return changed, nil
}

func userSidecarShims(spec agentControlSidecarSpec) ([]string, error) {
	var shims []string
	home, err := os.UserHomeDir()
	if err != nil {
		return nil, err
	}
	home, err = filepath.EvalSymlinks(home)
	if err != nil {
		return nil, err
	}
	dirs := filepath.SplitList(os.Getenv("PATH"))
	for _, root := range claudeNpmGlobalRootsFunc() {
		dirs = append(dirs, filepath.Join(filepath.Dir(filepath.Dir(root)), "bin"))
	}
	for _, dir := range dirs {
		dir, err = filepath.EvalSymlinks(dir)
		if err != nil || !filepath.IsAbs(dir) {
			continue
		}
		rel, err := filepath.Rel(home, dir)
		if err != nil || !filepath.IsLocal(rel) {
			continue
		}
		shim := filepath.Join(dir, spec.BinName)
		old, err := os.Readlink(shim)
		if err != nil || old == servicePluginEntry(spec) {
			continue
		}
		// Rewrite only recognizable npm bin links, including dangling ones.
		// System package-manager directories and custom launcher scripts stay
		// under their respective installers' ownership.
		if !strings.HasSuffix(filepath.ToSlash(filepath.Clean(old)), "/node_modules/"+spec.PackageName+"/dist/index.js") {
			continue
		}
		shims = append(shims, shim)
	}
	return shims, nil
}

func replaceSidecarLink(link, target string) (bool, error) {
	old, err := os.Readlink(link)
	if err == nil && old == target {
		return false, nil
	}
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return false, fmt.Errorf("inspect plugin link %s: %w", link, err)
	}
	tmp, err := os.MkdirTemp(filepath.Dir(link), ".link-")
	if err != nil {
		return false, err
	}
	defer os.RemoveAll(tmp)
	staged := filepath.Join(tmp, "entry")
	if err := os.Symlink(target, staged); err != nil {
		return false, err
	}
	if err := os.Rename(staged, link); err != nil {
		return false, err
	}
	return true, nil
}

// Preserve local service settings. launchd reads the new variable on its next
// bootstrap. Already loaded jobs also resolve this same absolute entry through
// the CLI supervisor, so kickstart suffices without unloading a live job.
func pinInstalledSidecarService(spec agentControlSidecarSpec) (bool, error) {
	path := agentControlSidecarServiceFile(spec)
	entry := servicePluginEntry(spec)
	if runtime.GOOS == "linux" {
		body, err := os.ReadFile(path)
		if err != nil {
			return false, err
		}
		line := "Environment=" + systemdQuote(sidecarEntryEnv+"="+entry) + "\n"
		if bytes.Contains(body, []byte(line)) {
			return false, nil
		}
		override := filepath.Join(path+".d", "50-preloop-plugin.conf")
		data := []byte("[Service]\n" + line)
		if old, _ := os.ReadFile(override); bytes.Equal(old, data) {
			return false, nil
		}
		if err := os.MkdirAll(filepath.Dir(override), 0700); err != nil {
			return false, err
		}
		if err := writeFileAtomic(override, data, 0600); err != nil {
			return false, err
		}
		if err := runSidecarServiceManager("systemctl", "--user", "daemon-reload"); err != nil {
			_ = os.Remove(override)
			return false, err
		}
		return true, nil
	}
	key := "EnvironmentVariables." + sidecarEntryEnv
	const plutil = "/usr/bin/plutil"
	out, err := exec.Command(plutil, "-extract", key, "raw", "-o", "-", path).Output()
	if err == nil && strings.TrimSuffix(string(out), "\n") == entry {
		return false, nil
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return false, err
	}
	tmp, err := os.CreateTemp(filepath.Dir(path), ".sidecar-*.plist")
	if err != nil {
		return false, err
	}
	defer os.Remove(tmp.Name())
	if _, err = tmp.Write(data); err != nil {
		tmp.Close()
		return false, err
	}
	if err := tmp.Close(); err != nil {
		return false, err
	}
	// Older service definitions may predate EnvironmentVariables.
	_ = exec.Command(plutil, "-insert", "EnvironmentVariables", "-xml", "<dict/>", tmp.Name()).Run()
	if err := exec.Command(plutil, "-replace", key, "-string", entry, tmp.Name()).Run(); err != nil {
		return false, fmt.Errorf("pin service plugin path: %w", err)
	}
	return true, os.Rename(tmp.Name(), path)
}
