//go:build !windows

package cmd

import "syscall"

// pluginHookDetachAttr puts the refresh child in its own session, so it
// outlives the hook and Claude Code's signals to the hook's process group.
func pluginHookDetachAttr() *syscall.SysProcAttr {
	return &syscall.SysProcAttr{Setsid: true}
}
