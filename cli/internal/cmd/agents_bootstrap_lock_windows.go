//go:build windows

package cmd

import (
	"errors"
	"os"
	"runtime"

	"golang.org/x/sys/windows"
)

// tryLockFile takes an exclusive lock without waiting. busy is true when
// another process holds it.
func tryLockFile(f *os.File) (busy bool, err error) {
	var overlapped windows.Overlapped
	err = windows.LockFileEx(
		windows.Handle(f.Fd()),
		windows.LOCKFILE_EXCLUSIVE_LOCK|windows.LOCKFILE_FAIL_IMMEDIATELY,
		0,
		1,
		0,
		&overlapped,
	)
	runtime.KeepAlive(f)
	if errors.Is(err, windows.ERROR_LOCK_VIOLATION) {
		return true, nil
	}
	return false, err
}
