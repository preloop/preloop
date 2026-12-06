//go:build !windows

package cmd

import (
	"errors"
	"os"
	"runtime"

	"golang.org/x/sys/unix"
)

// tryLockFile takes an exclusive lock without waiting. busy is true when
// another process holds it.
func tryLockFile(f *os.File) (busy bool, err error) {
	err = unix.Flock(int(f.Fd()), unix.LOCK_EX|unix.LOCK_NB)
	runtime.KeepAlive(f)
	if errors.Is(err, unix.EWOULDBLOCK) {
		return true, nil
	}
	return false, err
}
