package cmd

// A pinned skill, command or subagent is hashed with the inventory hasher
// when it is called. On macOS that hasher opens every path component of
// every file on its own (os.Root resolves paths in user space there), which
// costs about 60 ms for a 500-file skill. So the hook keeps the last result
// in a small memo, valid only while a stat walk of every directory the
// definition could be loaded from is unchanged: path, type, size, mtime,
// change time, inode and device of each entry. A write to any file moves its
// change time, which a user cannot set back, so an edit always forces a
// fresh hash. The memo is not used when the walk meets a symbolic link (a
// linked skill can live anywhere in the home), when it is too large, or on
// Windows, where Lstat has no change time.

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

const (
	pluginHookMemoFile    = "hash-memo.json"
	pluginHookMemoEntries = 64
	// pluginHookStampLimit bounds the stat walk; a larger tree is hashed.
	pluginHookStampLimit = 20000
)

// pluginHookMemoEntry is one remembered definition hash.
type pluginHookMemoEntry struct {
	Stamp  string    `json:"stamp"`
	Found  bool      `json:"found"`
	Hash   string    `json:"hash,omitempty"`
	Status string    `json:"status,omitempty"`
	Used   time.Time `json:"used"`
}

// pluginHookDefinitionHash resolves and hashes the definition a call invokes,
// through the memo when the stamp allows it.
func pluginHookDefinitionHash(env pluginHookEnv, deps pluginHookDeps, project, kind, id string) (claudeDefinition, bool) {
	stamp, usable := pluginHookDefinitionStamp(env.Home, project, strings.Contains(id, ":"))
	key := kind + "\x00" + id + "\x00" + project
	path := filepath.Join(env.Dir, pluginHookMemoFile)
	memo := map[string]pluginHookMemoEntry{}
	if usable {
		_ = readPluginHookJSON(path, &memo)
		if entry, ok := memo[key]; ok && entry.Stamp == stamp {
			return claudeDefinition{Kind: kind, ID: id, Hash: entry.Hash, Status: entry.Status}, entry.Found
		}
	}
	// The stamp was taken before hashing: an edit made meanwhile changes the
	// next call's stamp and forces another hash.
	def, found := deps.resolve(env.Home, project, []string{kind}, id)
	if !usable {
		return def, found
	}
	memo[key] = pluginHookMemoEntry{Stamp: stamp, Found: found, Hash: def.Hash, Status: def.Status, Used: env.Now.UTC()}
	if len(memo) > pluginHookMemoEntries {
		keys := make([]string, 0, len(memo))
		for k := range memo {
			keys = append(keys, k)
		}
		sort.Slice(keys, func(i, j int) bool { return memo[keys[i]].Used.Before(memo[keys[j]].Used) })
		for _, k := range keys[:len(memo)-pluginHookMemoEntries] {
			delete(memo, k)
		}
	}
	_ = writePluginHookJSON(path, memo)
	return def, found
}

// pluginHookDefinitionStamp summarizes every place a skill, command or
// subagent of this name could be loaded from. usable is false when the memo
// must not be trusted.
func pluginHookDefinitionStamp(home, project string, plugin bool) (string, bool) {
	roots := []string{}
	for _, base := range []string{home, project} {
		if base == "" || !filepath.IsAbs(base) {
			continue
		}
		for _, rel := range []string{".claude/skills", ".claude/commands", ".claude/agents", ".claude/settings.json", ".claude/settings.local.json"} {
			roots = append(roots, filepath.Join(base, filepath.FromSlash(rel)))
		}
	}
	if plugin {
		roots = append(roots, filepath.Join(home, ".claude", "plugins"))
	}
	hash := sha256.New()
	entries := 0
	usable := true
	for _, root := range roots {
		fmt.Fprintf(hash, "root\x00%s\n", root)
		err := filepath.WalkDir(root, func(path string, entry fs.DirEntry, err error) error {
			if err != nil {
				if path == root && os.IsNotExist(err) {
					fmt.Fprintf(hash, "absent\n")
					return nil
				}
				usable = false
				return filepath.SkipAll
			}
			entries++
			if entries > pluginHookStampLimit || entry.Type()&fs.ModeSymlink != 0 {
				usable = false
				return filepath.SkipAll
			}
			info, err := entry.Info()
			if err != nil {
				usable = false
				return filepath.SkipAll
			}
			change, ok := fileChangeStamp(info)
			if !ok {
				usable = false
				return filepath.SkipAll
			}
			fmt.Fprintf(hash, "%s\x00%o\x00%d\x00%d\x00%s\n", path, info.Mode(), info.Size(), info.ModTime().UnixNano(), change)
			return nil
		})
		if err != nil || !usable {
			return "", false
		}
	}
	return hex.EncodeToString(hash.Sum(nil)), true
}
