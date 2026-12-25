//go:build !windows

package cmd

import (
	"os"
	"syscall"
)

func privateHookFile(_ *os.File, info os.FileInfo) bool {
	st, ok := info.Sys().(*syscall.Stat_t)
	return ok && int(st.Uid) == os.Geteuid() && info.Mode().Perm()&0077 == 0
}

func writePrivateHookFile(path string, data []byte) error {
	return os.WriteFile(path, data, 0600)
}
