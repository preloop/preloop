//go:build windows

package cmd

import "os"

// sameDeviceOS cannot compare volumes from Lstat info on Windows. Paths inside
// one os.Root share its volume unless a junction intervenes, and junctions
// are not followed by the scan.
func sameDeviceOS(a, b os.FileInfo) bool {
	return a != nil && b != nil
}
