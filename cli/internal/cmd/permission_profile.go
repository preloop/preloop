package cmd

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// permissionRoute is scoped to one hook invocation. Its zero value preserves
// normal credential discovery. An explicit route never tries a second identity.
type permissionRoute struct {
	pinned     *permissionHookCredential
	spoolDir   string
	tlsTimeout time.Duration
}

func (route permissionRoute) credential(source string) (permissionHookCredential, error) {
	if route.pinned != nil {
		return *route.pinned, nil
	}
	return resolvePermissionHookCredential(source)
}

func pinnedPermissionRoute(path, source string) (permissionRoute, error) {
	if os.Getenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED") == "1" {
		return permissionRoute{}, fmt.Errorf("--credential-file cannot replace a required flow credential")
	}
	if !filepath.IsAbs(path) || filepath.Clean(path) != path {
		return permissionRoute{}, fmt.Errorf("--credential-file requires a clean absolute path")
	}
	// Open via the same protected, non-following reader used for inventory.
	root, err := os.OpenRoot(filepath.Dir(path))
	if err != nil {
		return permissionRoute{}, fmt.Errorf("cannot open --credential-file directory")
	}
	defer root.Close()
	file, err := openInventoryConfig(root, filepath.Base(path))
	if err != nil {
		return permissionRoute{}, fmt.Errorf("cannot open --credential-file as a private regular file")
	}
	defer file.Close()
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() || !privateHookFile(file, info) {
		return permissionRoute{}, fmt.Errorf("--credential-file must be a private regular file owned by the current user")
	}
	const limit = 1 << 20
	data, err := io.ReadAll(io.LimitReader(file, limit+1))
	var cred permissionHookCredential
	if err != nil || len(data) > limit || json.Unmarshal(data, &cred) != nil || normalizePermissionSource(cred.Source) != source || strings.TrimSpace(cred.Token) == "" {
		return permissionRoute{}, fmt.Errorf("invalid --credential-file or mismatched hook source")
	}
	// Do not infer a destination for a profile's token.
	base, err := url.Parse(cred.BaseURL)
	if err != nil || base.Hostname() == "" || base.User != nil || base.RawQuery != "" || base.Fragment != "" || base.ForceQuery {
		return permissionRoute{}, fmt.Errorf("invalid --credential-file base_url")
	}
	loopback := net.ParseIP(base.Hostname()).IsLoopback() || strings.EqualFold(base.Hostname(), "localhost")
	if base.Scheme != "https" && !(base.Scheme == "http" && loopback) {
		return permissionRoute{}, fmt.Errorf("--credential-file requires an HTTPS base_url or loopback HTTP")
	}
	key := sha256.Sum256([]byte(path + "\x00" + cred.BaseURL + "\x00" + cred.Token))
	return permissionRoute{pinned: &cred, spoolDir: fmt.Sprintf("%x", key[:16])}, nil
}

// validTLSSeconds also guards the conversion to time.Duration against overflow.
func validTLSSeconds(seconds int) bool {
	return seconds > 0 && int64(seconds) <= int64((1<<63-1)/time.Second)
}
