package cmd

import (
	"context"
	"embed"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"golang.org/x/mod/semver"
)

//go:embed runtime-packages/*
var runtimeAssets embed.FS

var runtimeBundles fs.ReadFileFS = runtimeAssets

var runtimePins = func() map[string]string {
	data, err := runtimeBundles.ReadFile("runtime-packages/versions.json")
	var pins map[string]string
	if err != nil || json.Unmarshal(data, &pins) != nil {
		panic("invalid embedded runtime package versions")
	}
	return pins
}()

func runtimePrefix(runtime string) string {
	home, _ := os.UserHomeDir()
	return filepath.Join(home, ".preloop", "runtime-plugins", runtime)
}

func validPluginVersion(v string) bool {
	return semver.IsValid("v"+v) && semver.Canonical("v"+v) == "v"+v
}

func newerPlugin(a, b string) bool { return semver.Compare("v"+a, "v"+b) > 0 }

type runtimePackage struct {
	version string
	dir     string
}

func readRuntimePackage(dir, name string) (runtimePackage, error) {
	data, err := os.ReadFile(filepath.Join(dir, "package.json"))
	if errors.Is(err, fs.ErrNotExist) {
		return runtimePackage{}, nil
	}
	if err != nil {
		return runtimePackage{}, err
	}
	var manifest struct{ Name, Version string }
	if json.Unmarshal(data, &manifest) != nil || manifest.Name != name || !validPluginVersion(manifest.Version) {
		return runtimePackage{}, fmt.Errorf("invalid %s manifest in %s", name, dir)
	}
	return runtimePackage{manifest.Version, dir}, nil
}

func packageDir(prefix, name string) string {
	return filepath.Join(prefix, "node_modules", filepath.FromSlash(name))
}

// Each release is installed in isolation. A rename publishes a complete tree
// and lazy imports in a draining process can still use the previous one.
func managedRuntimePackage(runtime, name string) (runtimePackage, error) {
	root := runtimePrefix(runtime)
	entries, err := os.ReadDir(root)
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return runtimePackage{}, err
	}
	var latest runtimePackage
	for _, e := range entries {
		if !e.IsDir() || !validPluginVersion(e.Name()) || !newerPlugin(e.Name(), latest.version) {
			continue
		}
		pkg, err := readRuntimePackage(packageDir(filepath.Join(root, e.Name()), name), name)
		if err != nil {
			return latest, err
		}
		if pkg.version != e.Name() {
			return latest, fmt.Errorf("incomplete %s install at %s", name, filepath.Join(root, e.Name()))
		}
		latest = pkg
	}
	return latest, nil
}

func globalSidecarPackages(spec agentControlSidecarSpec) ([]runtimePackage, error) {
	var dirs []string
	if bin, err := resolveRuntimeExecutable(spec.BinName); err == nil {
		if entry, err := filepath.EvalSymlinks(bin); err == nil && filepath.Base(entry) == "index.js" && filepath.Base(filepath.Dir(entry)) == "dist" {
			dirs = append(dirs, filepath.Dir(filepath.Dir(entry)))
		}
	}
	for _, root := range claudeNpmGlobalRootsFunc() {
		dirs = append(dirs, filepath.Join(root, spec.PackageName))
	}
	var packages []runtimePackage
	seen := map[string]bool{}
	for _, dir := range dirs {
		real, err := filepath.EvalSymlinks(dir)
		if errors.Is(err, fs.ErrNotExist) {
			continue
		}
		if err != nil {
			return nil, err
		}
		if seen[real] {
			continue
		}
		seen[real] = true
		pkg, err := readRuntimePackage(real, spec.PackageName)
		if err != nil {
			return nil, err
		}
		if pkg.version != "" {
			packages = append(packages, pkg)
		}
	}
	return packages, nil
}

var installRuntimeNPM = func(ctx context.Context, prefix, target string) error {
	npm, err := resolveRuntimeExecutable("npm")
	if err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(ctx, 2*time.Minute)
	defer cancel()
	cmd := exec.CommandContext(ctx, npm, "install", "--ignore-scripts", "--no-save", "--no-package-lock", "--no-audit", "--no-fund", "--prefix", prefix, target)
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("npm install failed: %w", err)
	}
	return nil
}

func runtimeTarball(name, v string) string {
	return "runtime-packages/" + strings.ReplaceAll(strings.TrimPrefix(name, "@"), "/", "-") + "-" + v + ".tgz"
}

// Released CLIs carry compiled packages. A source build can also keep using
// the managed tree created by an earlier update.
func packagedSidecar(agent AgentConfig) (agentControlSidecarSpec, bool) {
	for _, spec := range sidecarSpecs() {
		if spec.PackageName != agentControlPluginPackageName(agent) {
			continue
		}
		if _, err := fs.Stat(runtimeBundles, runtimeTarball(spec.PackageName, runtimePins[spec.PackageName])); err == nil {
			return spec, true
		}
		pkg, err := managedRuntimePackage(spec.Command, spec.PackageName)
		return spec, err == nil && pkg.version != ""
	}
	return agentControlSidecarSpec{}, false
}

func installPinnedRuntime(ctx context.Context, prefix, name, v string) error {
	target := name + "@" + v
	tgz := runtimeTarball(name, v)
	if data, err := runtimeBundles.ReadFile(tgz); err == nil {
		dir, err := os.MkdirTemp("", "preloop-npm-")
		if err != nil {
			return err
		}
		defer os.RemoveAll(dir)
		target = filepath.Join(dir, filepath.Base(tgz))
		if err := os.WriteFile(target, data, 0600); err != nil {
			return err
		}
	}
	if err := installRuntimeNPM(ctx, prefix, target); err != nil {
		return fmt.Errorf("install %s@%s: %w", name, v, err)
	}
	return nil
}

func installRuntimeRelease(ctx context.Context, runtime, name, v, entry string) (runtimePackage, error) {
	if !validPluginVersion(v) || runtimePins[name] == "" {
		return runtimePackage{}, fmt.Errorf("invalid runtime package or version")
	}
	root := runtimePrefix(runtime)
	if err := os.MkdirAll(root, 0700); err != nil {
		return runtimePackage{}, err
	}
	tmp, err := os.MkdirTemp(root, ".install-")
	if err != nil {
		return runtimePackage{}, err
	}
	defer os.RemoveAll(tmp)
	if err := installPinnedRuntime(ctx, tmp, name, v); err != nil {
		return runtimePackage{}, err
	}
	pkg, err := readRuntimePackage(packageDir(tmp, name), name)
	if err != nil {
		return runtimePackage{}, err
	}
	if pkg.version != v {
		return runtimePackage{}, fmt.Errorf("npm did not install %s@%s", name, v)
	}
	if info, err := os.Stat(filepath.Join(pkg.dir, entry)); err != nil || !info.Mode().IsRegular() {
		return runtimePackage{}, fmt.Errorf("%s@%s missing %s", name, v, entry)
	}
	dst := filepath.Join(root, v)
	if err := os.Rename(tmp, dst); err != nil {
		// Another installer may have finished the same immutable release.
		other, readErr := readRuntimePackage(packageDir(dst, name), name)
		if readErr != nil || other.version != v {
			return runtimePackage{}, err
		}
	}
	return runtimePackage{v, packageDir(dst, name)}, nil
}

func prepareSidecar(ctx context.Context, spec agentControlSidecarSpec, floor string, explicit bool) (runtimePackage, bool, error) {
	current, err := managedRuntimePackage(spec.Command, spec.PackageName)
	if err != nil {
		return current, false, err
	}
	if current.version != "" && !newerPlugin(floor, current.version) {
		changed, err := activateSidecarEntry(spec, current, !explicit)
		return current, changed, err
	}
	globals, err := globalSidecarPackages(spec)
	if err != nil {
		return current, false, err
	}
	if !explicit && current.version == "" && len(globals) == 0 {
		if _, err := os.Stat(agentControlSidecarServiceFile(spec)); err != nil {
			if _, binErr := resolveRuntimeExecutable(spec.BinName); binErr != nil {
				shims, err := userSidecarShims(spec)
				if err != nil || len(shims) == 0 {
					return current, false, err
				}
			}
		}
	}
	for _, global := range globals {
		if newerPlugin(global.version, floor) {
			floor = global.version
		}
	}
	pkg, err := installRuntimeRelease(ctx, spec.Command, spec.PackageName, floor, "dist/index.js")
	if err != nil {
		return pkg, false, err
	}
	_, err = activateSidecarEntry(spec, pkg, true)
	return pkg, true, err
}
