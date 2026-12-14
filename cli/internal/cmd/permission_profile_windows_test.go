package cmd

import (
	"golang.org/x/sys/windows"
	"testing"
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
