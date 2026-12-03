//go:build !windows

package cmd

import (
	"os"
	"syscall"
)

// sameDeviceOS reports whether two entries live on the same filesystem.
func sameDeviceOS(a, b os.FileInfo) bool {
	sa, okA := a.Sys().(*syscall.Stat_t)
	sb, okB := b.Sys().(*syscall.Stat_t)
	return okA && okB && sa.Dev == sb.Dev
}
