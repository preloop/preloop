package cmd

import "os"

// tryOrgBootstrapLock takes ~/.preloop/org-bootstrap/cli.lock. The returned
// release closes it; the lock also ends with the process.
func tryOrgBootstrapLock(path string) (release func(), busy bool, err error) {
	file, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0o600) //nolint:gosec
	if err != nil {
		return nil, false, err
	}
	busy, err = tryLockFile(file)
	if err != nil || busy {
		_ = file.Close()
		return nil, busy, err
	}
	return func() {
		_ = unlockOperatorNoteFile(file)
		_ = file.Close()
	}, false, nil
}
