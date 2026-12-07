package version

import (
	"os"
	"testing"
)

// A service's stdin is /dev/null: a character device, but not a terminal.
// Treating it as one printed "Update now? [y/N]" into the service journal.
func TestDevNullStdinIsNotATerminal(t *testing.T) {
	devnull, err := os.Open(os.DevNull)
	if err != nil {
		t.Skip(err)
	}
	defer devnull.Close()
	prev := os.Stdin
	os.Stdin = devnull
	defer func() { os.Stdin = prev }()
	if defaultStdinIsTerminal() {
		t.Fatal("stdin on /dev/null was treated as a terminal")
	}
}
