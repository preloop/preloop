package cmd

import "os"

// Windows enforces access through ACLs, not Unix permission bits.
func privateHookFile(info os.FileInfo) bool { return info.Mode().IsRegular() }
