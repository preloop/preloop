//go:build windows

package cmd

import "os"

// fileChangeStamp: Lstat on Windows carries no change time, so the hash memo
// is never used there and every pinned call is hashed.
func fileChangeStamp(os.FileInfo) (string, bool) {
	return "", false
}
