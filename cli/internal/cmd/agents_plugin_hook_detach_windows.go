//go:build windows

package cmd

import "syscall"

// detachedProcess is DETACHED_PROCESS: the child gets no console.
const detachedProcess = 0x00000008

// pluginHookDetachAttr starts the refresh child with no console, in its own
// process group, so it outlives the hook.
func pluginHookDetachAttr() *syscall.SysProcAttr {
	return &syscall.SysProcAttr{
		CreationFlags: syscall.CREATE_NEW_PROCESS_GROUP | detachedProcess,
		HideWindow:    true,
	}
}
