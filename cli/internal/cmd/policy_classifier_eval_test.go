package cmd

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"

	"github.com/preloop/preloop/cli/internal/testenv"
)

const classifierEvalDataset = `{"id": "a", "text": "Project Bluegill slips", "label": "sensitive", "category": "program_name", "tags": ["plain"]}

{"id": 2, "text": "the build is green", "label": "clean", "category": "ignored", "tags": ["plain"]}
`

type classifierEvalFake struct {
	server   *httptest.Server
	mu       sync.Mutex
	tests    []map[string]interface{}
	report   map[string]interface{}
	conflict bool
}

func newClassifierEvalFake(t *testing.T) *classifierEvalFake {
	t.Helper()
	t.Setenv("PRELOOP_DISABLE_TELEMETRY", "true")
	testenv.SetTempHome(t)
	fake := &classifierEvalFake{}
	fake.server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		var payload map[string]interface{}
		_ = json.Unmarshal(body, &payload)
		fake.mu.Lock()
		defer fake.mu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/api/v1/policies/classifiers/program_secrets/test":
			if fake.conflict {
				w.WriteHeader(http.StatusConflict)
				_, _ = w.Write([]byte(`{"detail": "The classifier detector is off."}`))
				return
			}
			fake.tests = append(fake.tests, payload)
			verdict := "clean"
			if strings.Contains(payload["text"].(string), "Bluegill") {
				verdict = "sensitive"
			}
			_ = json.NewEncoder(w).Encode(map[string]interface{}{
				"classifier": "program_secrets", "model": "local-classifier",
				"threshold": 0.7, "max_chunk_chars": 4000, "verdict": verdict,
				"confidence": 0.9, "latency_ms": 812.5, "calls": 1,
			})
		case "/api/v1/policies/classifiers/eval/report":
			fake.report = payload
			_, _ = w.Write([]byte(`{"report": {"overall": {"tp": 1}}, "markdown": "# Classifier evaluation: program_secrets\n"}`))
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(fake.server.Close)
	originalURL, originalToken := FlagURL, FlagToken
	FlagURL, FlagToken = fake.server.URL, "tok"
	t.Cleanup(func() { FlagURL, FlagToken = originalURL, originalToken })
	return fake
}

func runClassifierEval(t *testing.T, args ...string) (string, error) {
	t.Helper()
	cmd := policyClassifierEvalCmd
	var stdout, stderr bytes.Buffer
	cmd.SetOut(&stdout)
	cmd.SetErr(&stderr)
	for _, name := range []string{"classifier", "dataset", "out", "policy"} {
		_ = cmd.Flags().Set(name, "")
	}
	_ = cmd.Flags().Set("limit", "0")
	_ = cmd.Flags().Set("timeout-ms", "0")
	_ = cmd.Flags().Set("first-timeout-ms", "120000")
	if err := cmd.ParseFlags(args); err != nil {
		t.Fatal(err)
	}
	err := cmd.RunE(cmd, nil)
	return stdout.String(), err
}

// protects=section 11 CLI flow; fails_when=item text reaches the report
// request, labels/ids/sizes are lost, or the report files are not written;
// no_claim=report maths (server tests).
func TestClassifierEvalSendsTextOnlyToTestAndWritesReport(t *testing.T) {
	fake := newClassifierEvalFake(t)
	dir := t.TempDir()
	dataset := filepath.Join(dir, "set.jsonl")
	if err := os.WriteFile(dataset, []byte(classifierEvalDataset), 0o600); err != nil {
		t.Fatal(err)
	}
	out := filepath.Join(dir, "reports", "run")
	stdout, err := runClassifierEval(t, "--classifier", "program_secrets", "--dataset", dataset, "--out", out, "--timeout-ms", "5000")
	if err != nil {
		t.Fatalf("eval: %v", err)
	}
	if len(fake.tests) != 2 {
		t.Fatalf("test calls = %d, want 2", len(fake.tests))
	}
	if fake.tests[0]["timeout_ms"].(float64) != 120000 || fake.tests[1]["timeout_ms"].(float64) != 5000 {
		t.Fatalf("timeouts = %v, %v", fake.tests[0]["timeout_ms"], fake.tests[1]["timeout_ms"])
	}
	encoded, _ := json.Marshal(fake.report)
	if strings.Contains(string(encoded), "Bluegill") || strings.Contains(string(encoded), "build is green") {
		t.Fatalf("report request carries item text: %s", encoded)
	}
	predictions := fake.report["predictions"].([]interface{})
	second := predictions[1].(map[string]interface{})
	if second["id"] != "2" || second["category"] != nil || second["chars"].(float64) != 18 {
		t.Fatalf("second prediction = %v", second)
	}
	if fake.report["max_chunk_chars"].(float64) != 4000 || fake.report["dataset"] != "set.jsonl" {
		t.Fatalf("report header = %v", fake.report)
	}
	for _, suffix := range []string{".json", ".md"} {
		if _, err := os.Stat(out + suffix); err != nil {
			t.Fatalf("missing %s: %v", suffix, err)
		}
	}
	if !strings.Contains(stdout, "# Classifier evaluation: program_secrets") {
		t.Fatalf("stdout = %q", stdout)
	}
}

// protects=flag-off guidance; fails_when=a 409 is reported as a generic
// item failure; no_claim=none.
func TestClassifierEvalExplainsTheFeatureFlag(t *testing.T) {
	fake := newClassifierEvalFake(t)
	fake.conflict = true
	dataset := filepath.Join(t.TempDir(), "set.jsonl")
	_ = os.WriteFile(dataset, []byte(classifierEvalDataset), 0o600)
	_, err := runClassifierEval(t, "--classifier", "program_secrets", "--dataset", dataset, "--out", filepath.Join(t.TempDir(), "r"))
	if err == nil || !strings.Contains(err.Error(), "PRELOOP_CLASSIFIER_DETECTOR=true") {
		t.Fatalf("err = %v", err)
	}
}

// protects=dataset validation before any call; fails_when=a malformed line
// is sent to the server; no_claim=none.
func TestClassifierEvalDatasetValidation(t *testing.T) {
	cases := map[string]string{
		`{"id": "1", "text": "x", "label": "maybe"}`:                                                             "label",
		`{"id": "1", "text": "", "label": "clean"}`:                                                              "text",
		`{"id": "1", "text": "x", "label": "sensitive"}`:                                                         "category",
		`{"text": "x", "label": "clean"}`:                                                                        "id",
		"{\"id\": 1, \"text\": \"x\", \"label\": \"clean\"}\n{\"id\": 1, \"text\": \"y\", \"label\": \"clean\"}": "duplicate",
	}
	for input, want := range cases {
		_, _, err := loadClassifierDataset(strings.NewReader(input), 0)
		if err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%s: err = %v, want %q", input, err, want)
		}
	}
	items, _, err := loadClassifierDataset(strings.NewReader(classifierEvalDataset), 1)
	if err != nil || len(items) != 1 {
		t.Fatalf("limit: %v %d", err, len(items))
	}
}

// protects=--policy draft lookup; fails_when=the wrong or a missing
// classifier is sent; no_claim=server-side validation of the draft.
func TestDraftClassifierLookup(t *testing.T) {
	policy := []byte("sensitive_data:\n  detectors:\n    classifiers:\n      - name: other\n      - name: program_secrets\n        model: local-classifier\n")
	draft, err := draftClassifier(policy, "program_secrets")
	if err != nil || draft["model"] != "local-classifier" {
		t.Fatalf("draft = %v, %v", draft, err)
	}
	if _, err := draftClassifier(policy, "missing"); err == nil {
		t.Fatal("missing classifier accepted")
	}
}

// protects=report limits enforced before any model call; fails_when=an
// over-limit dataset is classified and then rejected by the report
// endpoint; no_claim=server-side validation.
func TestClassifierEvalDatasetLimits(t *testing.T) {
	var big strings.Builder
	for i := 0; i <= classifierEvalMaxItems; i++ {
		fmt.Fprintf(&big, "{\"id\": %d, \"text\": \"x\", \"label\": \"clean\"}\n", i)
	}
	if _, _, err := loadClassifierDataset(strings.NewReader(big.String()), 0); err == nil || !strings.Contains(err.Error(), "more than 5000 items") {
		t.Fatalf("over-limit dataset: err = %v", err)
	}
	if items, _, err := loadClassifierDataset(strings.NewReader(big.String()), 10); err != nil || len(items) != 10 {
		t.Fatalf("--limit keeps a big dataset usable: %v", err)
	}
	if _, _, err := loadClassifierDataset(strings.NewReader(big.String()), classifierEvalMaxItems+1); err == nil || !strings.Contains(err.Error(), "--limit") {
		t.Fatalf("over-limit --limit: err = %v", err)
	}
	longTag := `{"id": 1, "text": "x", "label": "clean", "tags": ["` + strings.Repeat("t", 65) + `"]}`
	if _, _, err := loadClassifierDataset(strings.NewReader(longTag), 0); err == nil || !strings.Contains(err.Error(), "tag exceeds") {
		t.Fatalf("long tag: err = %v", err)
	}
	dup := `{"id": 1, "text": "x", "label": "clean", "tags": ["a", "a"]}`
	items, _, err := loadClassifierDataset(strings.NewReader(dup), 0)
	if err != nil || len(items[0].Tags) != 1 {
		t.Fatalf("duplicate tags not collapsed: %v %v", err, items)
	}
}
