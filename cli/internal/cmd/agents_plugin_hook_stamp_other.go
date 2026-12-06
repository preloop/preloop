//go:build !darwin && !windows

package cmd

import (
	"fmt"
	"os"
	"syscall"
)

// fileChangeStamp is the inode change time, inode and device of an Lstat
// result.
func fileChangeStamp(info os.FileInfo) (string, bool) {
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok {
		return "", false
	}
	return fmt.Sprintf("%d.%d\x00%d\x00%d", st.Ctim.Sec, st.Ctim.Nsec, st.Ino, st.Dev), true
}
