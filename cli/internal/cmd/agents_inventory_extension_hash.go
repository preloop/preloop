package cmd

// Content hashes bind an account approval to the exact files a reviewer saw.
// The inventory carries only the final digest. The content pass of a report
// may upload the file list and redacted text behind it; see
// agents_extension_content.go.
import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"os"
	"path"
	"path/filepath"
	"sort"
)

const (
	extensionHashFileLimit  = 500
	extensionHashByteLimit  = 16 << 20
	extensionHashDepthLimit = 8
	// Every directory entry enumerated, of any type, counts here so that wide
	// or deeply branched trees of empty directories stay bounded too.
	extensionHashScanLimit = 4 * extensionHashFileLimit
	extensionHashReadChunk = 256

	contentHashOK         = "ok"
	contentHashTooLarge   = "too_large"
	contentHashUnreadable = "unreadable"
)

var (
	errExtensionTooLarge   = errors.New("extension content exceeds hash bounds")
	errExtensionUnreadable = errors.New("extension content unreadable")
)

type extensionTreeWalk struct {
	root *os.Root
	base string
	// bound is the directory a followed link must stay inside.
	bound   string
	entries [][]byte
	total   int64
	scanned int
	// records mirrors entries in structured form for the content collector.
	// It is filled only when keep is set, so plain hashing allocates nothing.
	keep    bool
	records []extensionTreeRecord
}

// extensionTreeRecord is one hashed entry: a regular file with its digest and
// size, or a symlink that was not followed and has neither. A file reached
// through a followed link keeps its logical Path, hashes exactly like a file
// stored there, and records where it was read in Target. Link is
// linkFollowed for such a file and the refusal reason for a symlink.
type extensionTreeRecord struct {
	Path    string
	Digest  string
	Size    int64
	Symlink bool
	Target  string
	Link    string
}

// fileDigest streams one regular file and rejects a size that changed between
// stat and read; there is no retry, a racing writer yields "unreadable".
func fileDigest(root *os.Root, name string, info os.FileInfo) (string, error) {
	file, err := openInventoryConfig(root, filepath.Clean(name))
	if err != nil {
		return "", errExtensionUnreadable
	}
	defer file.Close()
	opened, err := file.Stat()
	if err != nil || !os.SameFile(info, opened) {
		return "", errExtensionUnreadable
	}
	sum := sha256.New()
	n, err := io.Copy(sum, io.LimitReader(file, info.Size()+1))
	if err != nil || n != info.Size() {
		return "", errExtensionUnreadable
	}
	return hex.EncodeToString(sum.Sum(nil)), nil
}

// walk hashes the directory dir (root-relative, symlink-free) under the
// logical slash-separated path rel. linked is set below a followed link.
func (w *extensionTreeWalk) walk(rel, dir string, depth int, linked bool) error {
	before, err := w.root.Lstat(dir)
	if err != nil || !before.IsDir() {
		return errExtensionUnreadable
	}
	handle, err := w.root.Open(dir)
	if err != nil {
		return errExtensionUnreadable
	}
	defer handle.Close()
	after, err := handle.Stat()
	if err != nil || !os.SameFile(before, after) {
		return errExtensionUnreadable
	}
	var entries []os.DirEntry
	for {
		chunk, err := handle.ReadDir(extensionHashReadChunk)
		w.scanned += len(chunk)
		if w.scanned > extensionHashScanLimit {
			return errExtensionTooLarge
		}
		entries = append(entries, chunk...)
		if err == io.EOF || (err == nil && len(chunk) == 0) {
			break
		}
		if err != nil {
			return errExtensionUnreadable
		}
	}
	for _, entry := range entries {
		name := path.Join(rel, entry.Name())
		full := filepath.Join(dir, entry.Name())
		info, err := w.root.Lstat(full)
		if err != nil {
			return errExtensionUnreadable
		}
		entryLinked := linked
		if info.Mode()&os.ModeSymlink != 0 {
			target, targetInfo, reason := extensionRealPath(w.root, full, w.bound)
			if reason != "" {
				// Not followed: the link's path is the whole contribution.
				if len(w.entries) == extensionHashFileLimit {
					return errExtensionTooLarge
				}
				w.entries = append(w.entries, []byte(name+"\x00symlink\n"))
				if w.keep {
					w.records = append(w.records, extensionTreeRecord{Path: name, Symlink: true, Link: reason})
				}
				continue
			}
			full, info, entryLinked = target, targetInfo, true
		}
		switch {
		case info.IsDir():
			if depth+1 > extensionHashDepthLimit {
				return errExtensionTooLarge
			}
			if err := w.walk(name, full, depth+1, entryLinked); err != nil {
				return err
			}
		case info.Mode().IsRegular():
			if len(w.entries) == extensionHashFileLimit {
				return errExtensionTooLarge
			}
			w.total += info.Size()
			if w.total > extensionHashByteLimit {
				return errExtensionTooLarge
			}
			digest, err := fileDigest(w.root, full, info)
			if err != nil {
				return err
			}
			w.entries = append(w.entries, []byte(name+"\x00"+digest+"\n"))
			if w.keep {
				record := extensionTreeRecord{Path: name, Digest: digest, Size: info.Size()}
				if entryLinked {
					record.Target, record.Link = full, linkFollowed
				}
				w.records = append(w.records, record)
			}
		default:
			// Sockets, devices and FIFOs are not content an agent loads.
			return errExtensionUnreadable
		}
	}
	return nil
}

// treeHash returns the canonical tree digest of base inside root, or an empty
// hash with status "too_large" or "unreadable". Entries are sorted by their
// slash-separated relative path as raw bytes, so listing order never matters.
// Links are followed only into bound: the extension directory base was found
// in, or base itself for a plugin.
func treeHash(root *os.Root, base, bound string) (string, string) {
	hash, status, _ := treeHashRecords(root, base, bound, false)
	return hash, status
}

// treeHashRecords is treeHash that can also return the hashed entries, sorted
// by path, so the content collector lists exactly the files behind the hash.
func treeHashRecords(root *os.Root, base, bound string, keep bool) (string, string, []extensionTreeRecord) {
	info, err := root.Lstat(base)
	if err != nil || info.Mode()&os.ModeSymlink != 0 || !info.IsDir() {
		return "", contentHashUnreadable, nil
	}
	w := &extensionTreeWalk{root: root, base: base, bound: bound, keep: keep}
	if err := w.walk("", base, 0, false); err != nil {
		if errors.Is(err, errExtensionTooLarge) {
			return "", contentHashTooLarge, nil
		}
		return "", contentHashUnreadable, nil
	}
	sort.Slice(w.entries, func(i, j int) bool {
		a, b := w.entries[i], w.entries[j]
		return bytes.Compare(a[:bytes.IndexByte(a, 0)], b[:bytes.IndexByte(b, 0)]) < 0
	})
	sort.Slice(w.records, func(i, j int) bool { return w.records[i].Path < w.records[j].Path })
	return extensionHash(bytes.Join(w.entries, nil)), contentHashOK, w.records
}

// singleFileHash hashes one command file under the same byte bound.
func singleFileHash(root *os.Root, name string) (string, string) {
	info, err := root.Lstat(name)
	if err != nil || !info.Mode().IsRegular() {
		return "", contentHashUnreadable
	}
	if info.Size() > extensionHashByteLimit {
		return "", contentHashTooLarge
	}
	digest, err := fileDigest(root, name, info)
	if err != nil {
		return "", contentHashUnreadable
	}
	return "sha256:" + digest, contentHashOK
}
