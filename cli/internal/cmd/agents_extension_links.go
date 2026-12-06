package cmd

// Linked extensions.
//
// Some skill kits install one checkout and link each skill into the agent's
// skills directory: either the skill directory itself is a symlink, or it is
// a real directory whose SKILL.md and helper files are absolute symlinks into
// the checkout. Discovery follows a link inside an extension only while its
// target stays inside the extension directory it was found in (the skills or
// commands directory of the agent, or a plugin's own install tree) and on the
// device the link itself is stored on. A link anywhere else in the home, such
// as a file under ~/.ssh, is never followed: it contributes its path alone, and
// the scan reports partial coverage for it.
//
// An entry that is itself a link (a skill directory or command file linked in
// from a kit such as ~/kit) may point anywhere in the scanned root, the home or
// the project, except into a hidden top-level directory; inside the agent's
// own directory only its skills, commands and agents directories. It is read there, read-only, and listed with its origin. An
// entry link that leads anywhere else is listed without content (hash status
// unreadable); only that extension is incomplete.

import (
	"os"
	"path/filepath"
	"strings"
)

const (
	// extensionLinkHops bounds how many links one path may pass through.
	extensionLinkHops = 8

	linkFollowed = "followed"
	// linkOutsideRoot: the target is outside the extension directory the link
	// was found in. The wire value predates that narrower boundary.
	linkOutsideRoot = "outside_root"
	linkOtherDevice = "other_device"
	linkDangling    = "dangling"
	linkLoop        = "loop"
)

// sameDevice compares the devices of two entries; a variable so that a test
// can stand in for a second filesystem.
var sameDevice = sameDeviceOS

// extensionRealPath resolves name, a root-relative path that may pass through
// symlinks, to the symlink-free root-relative path of the entry it names. The
// result must lie strictly inside bound, a root-relative directory. It returns
// that path with the entry's Lstat info, or a refusal reason: one of
// linkOutsideRoot, linkOtherDevice, linkDangling or linkLoop.
func extensionRealPath(root *os.Root, name, bound string) (string, os.FileInfo, string) {
	if bound == "" {
		return "", nil, linkOutsideRoot
	}
	origin, err := root.Lstat(name)
	if err != nil {
		return "", nil, linkDangling
	}
	remaining := splitRootPath(name)
	done := ""
	hops := 0
	for len(remaining) > 0 {
		component := remaining[0]
		remaining = remaining[1:]
		switch component {
		case "", ".":
			continue
		case "..":
			if done == "" {
				return "", nil, linkOutsideRoot
			}
			done = filepath.Dir(done)
			if done == "." {
				done = ""
			}
			continue
		}
		next := filepath.Join(done, component)
		info, err := root.Lstat(next)
		if err != nil {
			return "", nil, linkDangling
		}
		if info.Mode()&os.ModeSymlink == 0 {
			done = next
			continue
		}
		hops++
		if hops > extensionLinkHops {
			return "", nil, linkLoop
		}
		target, err := root.Readlink(next)
		if err != nil || target == "" {
			return "", nil, linkDangling
		}
		if filepath.IsAbs(target) || filepath.VolumeName(target) != "" {
			relative, ok := rootRelativePath(root, target)
			if !ok {
				return "", nil, linkOutsideRoot
			}
			done = ""
			remaining = append(splitRootPath(relative), remaining...)
			continue
		}
		remaining = append(splitRootPath(target), remaining...)
	}
	if relative, err := filepath.Rel(bound, done); err != nil || !filepath.IsLocal(relative) {
		// Outside the extension directory: elsewhere in the home, or the
		// directory itself.
		return "", nil, linkOutsideRoot
	}
	info, err := root.Lstat(done)
	if err != nil {
		return "", nil, linkDangling
	}
	// A link must not lead off the device it is stored on. The root itself
	// may be on another one: a profile whose .claude is a mounted volume
	// keeps both its links and their targets on that volume.
	if hops > 0 && !sameDevice(origin, info) {
		return "", nil, linkOtherDevice
	}
	return done, info, ""
}

func splitRootPath(name string) []string {
	return strings.Split(filepath.Clean(name), string(filepath.Separator))
}

// rootRelativePath maps an absolute link target to a path inside root. The
// root is matched by the path it was opened with and by that path with its
// own links resolved (a temporary directory on macOS lives under /private),
// never by resolving anything in the target.
func rootRelativePath(root *os.Root, target string) (string, bool) {
	bases := []string{root.Name()}
	if resolved, err := filepath.EvalSymlinks(root.Name()); err == nil && resolved != root.Name() {
		bases = append(bases, resolved)
	}
	for _, base := range bases {
		relative, err := filepath.Rel(base, filepath.Clean(target))
		if err == nil && relative != "." && filepath.IsLocal(relative) {
			return relative, true
		}
	}
	return "", false
}

// resolve returns the symlink-free path for a root-relative path whose
// components may be links, inside the current link bound. The path is returned
// unchanged when nothing on it is a link. A refused link is recorded as
// extension_symlink.
func (r *extensionRoot) resolve(path string) (string, bool) {
	resolved, _, reason := extensionRealPath(r.root, path, r.linkBound)
	if reason != "" {
		if reason == linkDangling {
			if _, err := r.root.Lstat(path); os.IsNotExist(err) {
				// Nothing is there at all; not a link problem.
				return "", false
			}
		}
		r.scan.fail("extension_symlink")
		return "", false
	}
	return resolved, true
}

// withLinkBound runs fn with links followed only into bound.
func (r *extensionRoot) withLinkBound(bound string, fn func()) {
	previous := r.linkBound
	r.linkBound = bound
	defer func() { r.linkBound = previous }()
	fn()
}

// readLinked reads a definition file that may itself be a link, as a relinked
// skill's SKILL.md is. Without a link it is read.
func (r *extensionRoot) readLinked(path string) []byte {
	info, err := r.root.Lstat(path)
	if err == nil && info.Mode()&os.ModeSymlink != 0 {
		resolved, ok := r.resolve(path)
		if !ok {
			return nil
		}
		path = resolved
	}
	return r.read(path)
}

// resolveEntryLink resolves an extension entry that is itself a link: a skill
// directory or a command file linked in from a kit checkout. Such a target may
// lie anywhere in the scanned root (the home or the project), except in a
// hidden top-level directory other than the agent's own, such as ~/.ssh. Links
// inside the target are then followed only within the target itself. It
// returns the symlink-free root-relative path, or a refusal reason.
func (r *extensionRoot) resolveEntryLink(path, base string) (string, string) {
	if resolved, _, reason := extensionRealPath(r.root, path, base); reason == "" {
		return resolved, ""
	}
	resolved, _, reason := extensionRealPath(r.root, path, ".")
	if reason != "" {
		return "", reason
	}
	parts := splitRootPath(resolved)
	first := parts[0]
	if resolved == "" || first == "." || (strings.HasPrefix(first, ".") && first != splitRootPath(base)[0]) {
		return "", linkOutsideRoot
	}
	// Inside the agent's own directory only its extension directories may be
	// linked: the rest holds credentials (.credentials.json, auth.json) and
	// settings.
	if strings.HasPrefix(first, ".") {
		if len(parts) < 3 {
			return "", linkOutsideRoot
		}
		claudeSharedSkill := base == filepath.Join(".claude", "skills") && parts[1] == "shared"
		if !extensionLinkSubtrees[parts[1]] && !claudeSharedSkill {
			return "", linkOutsideRoot
		}
	}
	return resolved, ""
}

// extensionLinkSubtrees are the directories of an agent's own hidden
// directory an entry link may lead into.
var extensionLinkSubtrees = map[string]bool{"skills": true, "commands": true, "agents": true}

// linkOrigin is where a followed entry link leads, for the local listing:
// home-relative inside the home, otherwise absolute.
func (r *extensionRoot) linkOrigin(resolved string) string {
	if filepath.Clean(r.root.Name()) == filepath.Clean(r.scan.home) {
		return "~/" + filepath.ToSlash(resolved)
	}
	return filepath.Join(r.root.Name(), resolved)
}
