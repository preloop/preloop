package cmd

import (
	"strings"
	"testing"

	"github.com/pelletier/go-toml/v2"
)

// protects=a Codex config.toml keeps its integers through onboarding;
// fails_when=cloning the document turns `request_max_retries = 0` into
// `0.0`, which Codex rejects ("expected u64") and then loads no config.
func TestDeepCopyMapKeepsTOMLIntegers(t *testing.T) {
	doc, err := parseDocumentFromTOML([]byte("model = \"m\"\n[model_providers.stub]\nrequest_max_retries = 0\nstream_idle_timeout_ms = 300000\ntemperature = 0.5\n"))
	if err != nil {
		t.Fatal(err)
	}
	clone, err := deepCopyMap(doc)
	if err != nil {
		t.Fatal(err)
	}
	data, err := toml.Marshal(clone)
	if err != nil {
		t.Fatal(err)
	}
	out := string(data)
	for _, want := range []string{"request_max_retries = 0\n", "stream_idle_timeout_ms = 300000\n", "temperature = 0.5\n"} {
		if !strings.Contains(out, want) {
			t.Errorf("missing %q in:\n%s", want, out)
		}
	}
}
