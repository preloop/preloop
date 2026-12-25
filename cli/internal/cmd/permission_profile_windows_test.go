package cmd

import (
	"path/filepath"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
	"golang.org/x/sys/windows"
)

func TestPrivateHookACL(t *testing.T) {
	user, err := windows.StringToSid("S-1-5-21-1-2-3-1001")
	if err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		sddl string
		want bool
	}{
		{"O:S-1-5-21-1-2-3-1001D:P(A;;FA;;;S-1-5-21-1-2-3-1001)(A;;FA;;;SY)(A;;FA;;;BA)", true},
		{"O:SYD:P(A;;FA;;;SY)", false},
		{"O:S-1-5-21-1-2-3-1001D:P(A;;FW;;;WD)", false},
		{"O:S-1-5-21-1-2-3-1001D:P(A;;FR;;;BU)", false},
		{"O:S-1-5-21-1-2-3-1001", false},
	} {
		sd, err := windows.SecurityDescriptorFromString(tc.sddl)
		if err != nil {
			t.Fatal(err)
		}
		if privateHookACL(sd, user) != tc.want {
			t.Errorf("unexpected access for %s", tc.sddl)
		}
	}
}

func TestPrivateHookCredentialLifecycle(t *testing.T) {
	home := t.TempDir()
	testenv.SetHome(t, home)
	t.Setenv("PRELOOP_FLOW_CREDENTIAL_REQUIRED", "")
	agent := AgentConfig{Name: "Codex CLI", ConfigPath: filepath.Join(home, "config.toml")}
	path, err := permissionHookCredentialPath(agent)
	if err != nil {
		t.Fatal(err)
	}
	user, err := windows.GetCurrentProcessToken().GetTokenUser()
	if err != nil {
		t.Fatal(err)
	}
	check := func(token string, transcript bool) {
		t.Helper()
		route, err := pinnedPermissionRoute(path, permissionSourceCodexCLI)
		if err != nil {
			t.Fatal(err)
		}
		cred := route.pinned
		if cred.Token != token || (cred.StoreTranscript != nil && *cred.StoreTranscript) != transcript {
			t.Fatal("unexpected credential after update")
		}
		sd, err := windows.GetNamedSecurityInfo(path, windows.SE_FILE_OBJECT,
			windows.OWNER_SECURITY_INFORMATION|windows.DACL_SECURITY_INFORMATION)
		if err != nil {
			t.Fatal(err)
		}
		control, _, err := sd.Control()
		if err != nil || control&windows.SE_DACL_PROTECTED == 0 || !privateHookACL(sd, user.User.Sid) {
			t.Fatal("expected current-user ownership and a protected private DACL")
		}
	}
	for _, token := range []string{"original", "rotated"} {
		if err := writePermissionHookCredential(agent, permissionSourceCodexCLI,
			"https://localhost", token, 300, nil, ""); err != nil {
			t.Fatal(err)
		}
		check(token, false)
	}
	if err := setPermissionHookCredentialStoreTranscript(agent, true); err != nil {
		t.Fatal(err)
	}
	check("rotated", true)
}
