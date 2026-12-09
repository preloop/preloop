package cmd

import (
	"bufio"
	"bytes"
	"io"
	"strings"
	"testing"
)

func TestPrepareAgentForEnrollmentUsesHostDefault(t *testing.T) {
	agent := AgentConfig{Name: "Claude Code", ConfigPath: t.TempDir() + "/settings.json"}
	host, unavailable := enrollmentHostnameLabel()
	if unavailable {
		t.Skip("hostname unavailable")
	}
	var prompt bytes.Buffer
	prepared, err := prepareAgentForEnrollment(bufio.NewReader(strings.NewReader("\n")), &prompt, agent, false)
	if err != nil {
		t.Fatal(err)
	}
	name, isDefault := agentEnrollmentName(prepared)
	if want := "Claude Code on " + host; name != want || !isDefault || !strings.Contains(prompt.String(), want) {
		t.Fatalf("display name = %q, default = %t, want %q from prompt %q", name, isDefault, want, prompt.String())
	}
	custom, err := prepareAgentForEnrollment(bufio.NewReader(strings.NewReader("Test workspace\n")), io.Discard, agent, false)
	if err != nil {
		t.Fatal(err)
	}
	if name, isDefault := agentEnrollmentName(custom); name != "Test workspace" || isDefault {
		t.Fatal("explicit name was treated as a default")
	}
}
