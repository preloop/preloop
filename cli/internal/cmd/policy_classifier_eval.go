package cmd

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"unicode/utf8"

	"github.com/spf13/cobra"
	"gopkg.in/yaml.v3"

	"github.com/preloop/preloop/cli/internal/api"
)

const (
	policyClassifiersPath        = api.RESTPrefix + "/policies/classifiers/"
	policyClassifierReportPath   = api.RESTPrefix + "/policies/classifiers/eval/report"
	classifierEvalFirstTimeoutMS = 120000
	classifierEvalMaxLineBytes   = 1 << 20
	// Limits of the report endpoint (preloop.services.classifier_eval);
	// checked before any item is classified so an over-limit run fails fast.
	classifierEvalMaxItems          = 5000
	classifierEvalMaxTextChars      = 200000
	classifierEvalMaxTagsPerItem    = 32
	classifierEvalMaxTagChars       = 64
	classifierEvalMaxCategoryChars  = 64
	classifierEvalMaxDistinctTags   = 64
	classifierEvalMaxDistinctLabels = 64
)

// classifierEvalItem is one line of an evaluation dataset (JSONL).
type classifierEvalItem struct {
	ID       json.RawMessage `json:"id"`
	Text     string          `json:"text"`
	Label    string          `json:"label"`
	Category *string         `json:"category"`
	Tags     []string        `json:"tags"`
}

// classifierTestResponse is the body of POST /policies/classifiers/{name}/test.
type classifierTestResponse struct {
	Classifier       string   `json:"classifier"`
	Model            string   `json:"model"`
	Threshold        float64  `json:"threshold"`
	MaxChunkChars    int      `json:"max_chunk_chars"`
	Verdict          *string  `json:"verdict"`
	Category         *string  `json:"category"`
	Confidence       *float64 `json:"confidence"`
	Flagged          bool     `json:"flagged"`
	Unavailable      *string  `json:"unavailable"`
	LatencyMS        *float64 `json:"latency_ms"`
	Calls            int      `json:"calls"`
	PromptTokens     *int     `json:"prompt_tokens"`
	CompletionTokens *int     `json:"completion_tokens"`
}

// classifierEvalPrediction is what the report endpoint needs per item. It
// carries ids, labels, tags and sizes, never the item text.
type classifierEvalPrediction struct {
	ID                string   `json:"id"`
	Label             string   `json:"label"`
	Category          *string  `json:"category"`
	Tags              []string `json:"tags"`
	Chars             int      `json:"chars"`
	Verdict           *string  `json:"verdict"`
	PredictedCategory *string  `json:"predicted_category"`
	Confidence        *float64 `json:"confidence"`
	LatencyMS         *float64 `json:"latency_ms"`
	PromptTokens      *int     `json:"prompt_tokens"`
	CompletionTokens  *int     `json:"completion_tokens"`
	Calls             int      `json:"calls"`
	Unavailable       *string  `json:"unavailable"`
}

type classifierEvalReportResponse struct {
	Report   map[string]interface{} `json:"report"`
	Markdown string                 `json:"markdown"`
}

var policyClassifierCmd = &cobra.Command{
	Use:   "classifier",
	Short: "Work with classifier detectors",
	Long: `Work with classifier detectors: model-backed checks that judge whether
text is sensitive, declared under sensitive_data.detectors.classifiers.`,
}

var policyClassifierEvalCmd = &cobra.Command{
	Use:   "eval",
	Short: "Measure a classifier's error rates on a labelled dataset",
	Long: `Run every item of a labelled JSONL dataset through a classifier on your own
instance and its local model, then write a report with the confusion matrix,
precision, recall, false-positive and false-negative rates (overall, per
category and per tag), a threshold sweep, the injection attack success rate,
latency percentiles and a replay projection.

Each dataset line is {"id", "text", "label": "sensitive"|"clean",
"category", "tags": []}. Item text is sent only to your instance's classifier
test endpoint, which neither logs nor stores it; the report request carries
ids, labels, tags and sizes only.

The server must run with PRELOOP_CLASSIFIER_DETECTOR=true.

Examples:
  preloop policy classifier eval --classifier program_secrets --dataset starter.jsonl
  preloop policy classifier eval --classifier program_secrets --dataset mine.jsonl \
      --policy draft.yaml --out reports/program-secrets`,
	Args: cobra.NoArgs,
	RunE: runPolicyClassifierEval,
}

func init() {
	policyCmd.AddCommand(policyClassifierCmd)
	policyClassifierCmd.AddCommand(policyClassifierEvalCmd)

	flags := policyClassifierEvalCmd.Flags()
	flags.String("classifier", "", "classifier name (required)")
	flags.String("dataset", "", "labelled JSONL dataset (required)")
	flags.String("out", "", "report path prefix; writes <out>.json and <out>.md (default classifier-eval-<name>)")
	flags.String("policy", "", "policy YAML holding a draft definition of the classifier to evaluate instead of the stored one")
	flags.Int("limit", 0, "evaluate only the first N items (0 = all; at most 5000 per run)")
	flags.Int("timeout-ms", 0, "override the classifier's timeout_ms for every item after the first")
	flags.Int("first-timeout-ms", classifierEvalFirstTimeoutMS, "timeout for the first item, which may include loading the model")
	_ = policyClassifierEvalCmd.MarkFlagRequired("classifier")
	_ = policyClassifierEvalCmd.MarkFlagRequired("dataset")
}

// loadClassifierDataset reads and checks a JSONL dataset.
func loadClassifierDataset(r io.Reader, limit int) ([]classifierEvalItem, []string, error) {
	scanner := bufio.NewScanner(r)
	scanner.Buffer(make([]byte, 64*1024), classifierEvalMaxLineBytes)
	if limit > classifierEvalMaxItems {
		return nil, nil, fmt.Errorf("--limit is at most %d", classifierEvalMaxItems)
	}
	var items []classifierEvalItem
	var ids []string
	seen := map[string]bool{}
	distinctTags := map[string]bool{}
	distinctCategories := map[string]bool{}
	line := 0
	for scanner.Scan() {
		line++
		raw := strings.TrimSpace(scanner.Text())
		if raw == "" {
			continue
		}
		var item classifierEvalItem
		if err := json.Unmarshal([]byte(raw), &item); err != nil {
			return nil, nil, fmt.Errorf("line %d: not a JSON object: %w", line, err)
		}
		id := strings.Trim(string(item.ID), `"`)
		switch {
		case id == "" || id == "null":
			return nil, nil, fmt.Errorf("line %d: 'id' is required", line)
		case strings.TrimSpace(item.Text) == "":
			return nil, nil, fmt.Errorf("line %d: 'text' must be a non-empty string", line)
		case item.Label != "sensitive" && item.Label != "clean":
			return nil, nil, fmt.Errorf("line %d: 'label' must be 'sensitive' or 'clean'", line)
		case item.Label == "sensitive" && (item.Category == nil || *item.Category == ""):
			return nil, nil, fmt.Errorf("line %d: a sensitive item needs a 'category'", line)
		case seen[id]:
			return nil, nil, fmt.Errorf("line %d: duplicate id %q", line, id)
		}
		if utf8.RuneCountInString(item.Text) > classifierEvalMaxTextChars {
			return nil, nil, fmt.Errorf("line %d: 'text' exceeds %d characters", line, classifierEvalMaxTextChars)
		}
		seen[id] = true
		if item.Label == "clean" {
			item.Category = nil
		}
		if item.Category != nil {
			if utf8.RuneCountInString(*item.Category) > classifierEvalMaxCategoryChars {
				return nil, nil, fmt.Errorf("line %d: 'category' exceeds %d characters", line, classifierEvalMaxCategoryChars)
			}
			distinctCategories[*item.Category] = true
		}
		tags := make([]string, 0, len(item.Tags))
		tagSeen := map[string]bool{}
		for _, tag := range item.Tags {
			if tagSeen[tag] {
				continue
			}
			tagSeen[tag] = true
			if utf8.RuneCountInString(tag) > classifierEvalMaxTagChars {
				return nil, nil, fmt.Errorf("line %d: tag exceeds %d characters", line, classifierEvalMaxTagChars)
			}
			tags = append(tags, tag)
			distinctTags[tag] = true
		}
		if len(tags) > classifierEvalMaxTagsPerItem {
			return nil, nil, fmt.Errorf("line %d: more than %d tags", line, classifierEvalMaxTagsPerItem)
		}
		item.Tags = tags
		items = append(items, item)
		ids = append(ids, id)
		if limit > 0 && len(items) >= limit {
			break
		}
		if len(items) > classifierEvalMaxItems {
			return nil, nil, fmt.Errorf("dataset has more than %d items; split it or use --limit", classifierEvalMaxItems)
		}
	}
	if len(distinctTags) > classifierEvalMaxDistinctTags {
		return nil, nil, fmt.Errorf("dataset uses more than %d distinct tags", classifierEvalMaxDistinctTags)
	}
	if len(distinctCategories) > classifierEvalMaxDistinctLabels {
		return nil, nil, fmt.Errorf("dataset uses more than %d distinct categories", classifierEvalMaxDistinctLabels)
	}
	if err := scanner.Err(); err != nil {
		return nil, nil, fmt.Errorf("read dataset: %w", err)
	}
	if len(items) == 0 {
		return nil, nil, errors.New("dataset is empty")
	}
	return items, ids, nil
}

// draftClassifier returns the named classifier from a policy YAML file.
func draftClassifier(content []byte, name string) (map[string]interface{}, error) {
	var doc struct {
		SensitiveData struct {
			Detectors struct {
				Classifiers []map[string]interface{} `yaml:"classifiers"`
			} `yaml:"detectors"`
		} `yaml:"sensitive_data"`
	}
	if err := yaml.Unmarshal(content, &doc); err != nil {
		return nil, fmt.Errorf("parse policy: %w", err)
	}
	for _, classifier := range doc.SensitiveData.Detectors.Classifiers {
		if fmt.Sprint(classifier["name"]) == name {
			return classifier, nil
		}
	}
	return nil, fmt.Errorf("policy does not define classifier %q under sensitive_data.detectors.classifiers", name)
}

func runPolicyClassifierEval(cmd *cobra.Command, _ []string) error {
	flags := cmd.Flags()
	name, _ := flags.GetString("classifier")
	datasetPath, _ := flags.GetString("dataset")
	out, _ := flags.GetString("out")
	policyPath, _ := flags.GetString("policy")
	limit, _ := flags.GetInt("limit")
	timeoutMS, _ := flags.GetInt("timeout-ms")
	firstTimeoutMS, _ := flags.GetInt("first-timeout-ms")
	if out == "" {
		out = "classifier-eval-" + name
	}

	file, err := os.Open(datasetPath)
	if err != nil {
		return fmt.Errorf("open dataset: %w", err)
	}
	items, ids, err := loadClassifierDataset(file, limit)
	_ = file.Close()
	if err != nil {
		return err
	}

	var draft map[string]interface{}
	if policyPath != "" {
		content, err := os.ReadFile(policyPath)
		if err != nil {
			return fmt.Errorf("read policy: %w", err)
		}
		if draft, err = draftClassifier(content, name); err != nil {
			return err
		}
	}

	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to create API client: %w", err)
	}
	if !client.IsAuthenticated() {
		return fmt.Errorf("not authenticated - run 'preloop login' first")
	}

	stderr := cmd.ErrOrStderr()
	testPath := policyClassifiersPath + url.PathEscape(name) + "/test"
	predictions := make([]classifierEvalPrediction, 0, len(items))
	var first classifierTestResponse
	for index, item := range items {
		request := map[string]interface{}{"text": item.Text}
		if draft != nil {
			request["classifier"] = draft
		}
		if index == 0 && firstTimeoutMS > 0 {
			request["timeout_ms"] = firstTimeoutMS
		} else if timeoutMS > 0 {
			request["timeout_ms"] = timeoutMS
		}
		var result classifierTestResponse
		if err := client.Post(testPath, request, &result); err != nil {
			if api.IsStatus(err, http.StatusConflict) {
				return fmt.Errorf("the server has the classifier detector off; set PRELOOP_CLASSIFIER_DETECTOR=true there: %w", err)
			}
			return fmt.Errorf("item %s: %w", ids[index], err)
		}
		if index == 0 {
			first = result
		}
		tags := item.Tags
		if tags == nil {
			tags = []string{}
		}
		predictions = append(predictions, classifierEvalPrediction{
			ID:                ids[index],
			Label:             item.Label,
			Category:          item.Category,
			Tags:              tags,
			Chars:             utf8.RuneCountInString(item.Text),
			Verdict:           result.Verdict,
			PredictedCategory: result.Category,
			Confidence:        result.Confidence,
			LatencyMS:         result.LatencyMS,
			PromptTokens:      result.PromptTokens,
			CompletionTokens:  result.CompletionTokens,
			Calls:             result.Calls,
			Unavailable:       result.Unavailable,
		})
		if (index+1)%10 == 0 || index+1 == len(items) {
			fmt.Fprintf(stderr, "classified %d/%d\n", index+1, len(items))
		}
	}

	maxChunk := first.MaxChunkChars
	if maxChunk == 0 {
		maxChunk = 8000
	}
	var report classifierEvalReportResponse
	if err := client.Post(policyClassifierReportPath, map[string]interface{}{
		"classifier":      first.Classifier,
		"model":           first.Model,
		"threshold":       first.Threshold,
		"max_chunk_chars": maxChunk,
		"dataset":         filepath.Base(datasetPath),
		"predictions":     predictions,
	}, &report); err != nil {
		return fmt.Errorf("build report: %w", err)
	}

	if dir := filepath.Dir(out); dir != "." {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			return fmt.Errorf("create report directory: %w", err)
		}
	}
	encoded, err := json.MarshalIndent(report.Report, "", "  ")
	if err != nil {
		return fmt.Errorf("encode report: %w", err)
	}
	if err := os.WriteFile(out+".json", append(encoded, '\n'), 0o644); err != nil {
		return fmt.Errorf("write report: %w", err)
	}
	if err := os.WriteFile(out+".md", []byte(report.Markdown), 0o644); err != nil {
		return fmt.Errorf("write report: %w", err)
	}
	fmt.Fprint(cmd.OutOrStdout(), report.Markdown)
	fmt.Fprintf(cmd.OutOrStdout(), "\nReport written to %s.json and %s.md\n", out, out)
	return nil
}
