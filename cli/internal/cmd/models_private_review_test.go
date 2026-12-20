package cmd

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"context"
	"crypto/sha256"
	"fmt"
	"github.com/preloop/preloop/cli/internal/api"
	"io"
	"os"
	"path/filepath"
	"sync/atomic"
	"time"
)

func TestPrivateReviewPreflight(t *testing.T) {
	const alias = "openai/example+test"
	for _, tc := range []struct {
		name, key string
		value     any
	}{
		{"supported", "", nil}, {"missing storage", "store", nil}, {"summaries", "automatic_summaries", true}, {"other alias", "alias", "other"}, {"no pin", "pin", ""}, {"fallback", "fallback", true}, {"wrong host", "endpoint", "https://example.com"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method != "GET" || r.URL.Path != "/openai/v1/private-review" || r.URL.Query().Get("model") != alias || r.ContentLength != 0 {
					t.Errorf("unexpected preflight %s %s", r.Method, r.URL)
				}
				facts := map[string]any{"alias": alias, "provider": "openai-codex", "model": "example", "endpoint": "https://chatgpt.com/backend-api/codex/responses", "credential_reference": "cred-" + strings.Repeat("a", 20), "store": false, "tools": false, "fallback": false, "gateway_content_previews": false, "automatic_summaries": false, "zdr_verified": false, "pin": strings.Repeat("b", 64), "unexpected": "hidden"}
				if tc.key != "" {
					facts[tc.key] = tc.value
				}
				_ = json.NewEncoder(w).Encode(facts)
			}))
			defer server.Close()
			var out bytes.Buffer
			facts, err := checkPrivateRoute(t.Context(), api.NewClientWithToken(server.URL, "synthetic"), alias)
			if err == nil {
				err = json.NewEncoder(&out).Encode(facts)
			}
			if tc.key != "" {
				if err == nil || out.Len() != 0 {
					t.Fatal("printed an unverified pin")
				}
				return
			}
			if err != nil || !strings.Contains(out.String(), `"store":false`) || strings.Contains(out.String(), "hidden") {
				t.Fatalf("output %s error %v", out.String(), err)
			}
		})
	}
}

func TestPrivateReviewInvocation(t *testing.T) {
	const input = "synthetic untrusted fixture\n"
	const alias = "openai/example"
	pin := strings.Repeat("b", 64)
	for _, scenario := range []string{
		"approved", "anonymous", "unidentified", "unknown approver", "legacy gateway",
		"notes enabled", "operator note", "conflicting decision", "conflicting outcome", "cancel",
		"denied", "unknown", "release", "parked", "no record", "expired", "AI", "wrong record",
		"wrong request", "auto", "policy", "redirect approval", "redirect gateway",
		"redirect preflight", "gateway error", "no request id", "tool result", "stale pin",
		"missing pin", "approval error", "empty text", "timeout", "lost reply",
	} {
		t.Run(scenario, func(t *testing.T) {
			ctx, cancel := context.WithCancel(t.Context())
			defer cancel()
			var checks, posts, expiries atomic.Int32
			var requested atomic.Value
			s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				body, _ := io.ReadAll(r.Body)
				if r.Header.Get("Authorization") != "Bearer synthetic-token" {
					t.Error("wrong credential")
				}
				switch r.URL.Path {
				case "/openai/v1/private-review":
					if r.Method != "GET" || r.URL.Query().Get("model") != alias || len(body) != 0 {
						t.Error("bad preflight")
					}
					if scenario == "redirect preflight" {
						http.Redirect(w, r, "/elsewhere", 307)
						return
					}
					facts := map[string]any{"alias": alias, "model": "example", "provider": "openai-codex", "endpoint": "https://chatgpt.com/backend-api/codex/responses", "credential_reference": "cred-" + strings.Repeat("a", 20), "store": false, "tools": false, "fallback": false, "gateway_content_previews": false, "automatic_summaries": false, "zdr_verified": false, "pin": pin}
					if scenario != "legacy gateway" {
						facts["operator_notes"] = scenario == "notes enabled"
					}
					_ = json.NewEncoder(w).Encode(facts)
				case permissionCheckPath:
					checks.Add(1)
					if bytes.Contains(body, []byte("synthetic untrusted")) || bytes.Contains(body, []byte(pin)) || r.Header.Get("X-Preloop-Review-Pin") != "" {
						t.Error("approval exposed content or pin")
					}
					var q permissionCheckRequest
					if json.Unmarshal(body, &q) != nil || q.ApprovalRequestID == "" || q.ToolInput["input_sha256"] != fmt.Sprintf("%x", sha256.Sum256([]byte(input))) || q.ToolInput["pin_sha256"] != fmt.Sprintf("%x", sha256.Sum256([]byte(pin))) || q.ToolName != "PrivateReview" || q.ClientDecision != "ask" || q.EvaluationPhase != "permission_request" {
						t.Error("incorrect approval binding")
					}
					requested.Store(q.ApprovalRequestID)
					a := permissionCheckResponse{Decision: "allow", RequestID: q.ApprovalRequestID, DecidedBy: "Jane", ApprovalOutcome: &approvalOutcome{Required: true, Status: "approved", DecidedBy: "Jane", RequestID: q.ApprovalRequestID}}
					switch scenario {
					case "anonymous", "unidentified", "unknown approver":
						a.ApprovalOutcome.DecidedBy = scenario
						a.DecidedBy = scenario
					case "cancel":
						cancel()
						<-r.Context().Done()
						return
					case "timeout":
						<-r.Context().Done()
						return
					case "lost reply":
						w.WriteHeader(http.StatusBadGateway)
						return
					case "conflicting decision":
						data, _ := json.Marshal(a)
						fmt.Fprint(w, strings.Replace(string(data), `"decision":"allow"`, `"decision":"deny","Decision":"allow"`, 1))
						return
					case "conflicting outcome":
						data, _ := json.Marshal(a)
						fmt.Fprint(w, strings.Replace(string(data), `"status":"approved"`, `"status":"declined","status":"approved"`, 1))
						return
					case "redirect approval":
						http.Redirect(w, r, "/elsewhere", 307)
						return
					case "approval error":
						http.Error(w, input, 401)
						return
					case "denied":
						a.Decision = "deny"
					case "unknown":
						a.Decision = ""
					case "operator note":
						note := "unrelated"
						a.OperatorNote = &note
					case "release":
						a.NativeHookReleased = true
					case "parked":
						a.Parked = true
					case "no record":
						a.ApprovalOutcome = nil
					case "expired":
						a.TimedOut = true
					case "wrong record":
						a.ApprovalOutcome.RequestID = "stale"
					case "wrong request":
						a.RequestID = "stale"
					case "auto":
						a.ApprovalOutcome.AutoApprovedReason = "timeout"
					case "AI":
						a.ApprovalOutcome.DecidedBy = "AI review"
						a.DecidedBy = "AI review"
					case "policy":
						a.ApprovalOutcome.DecidedBy = "policy"
						a.DecidedBy = "policy"
					}
					_ = json.NewEncoder(w).Encode(a)
				case "/openai/v1/private-review/responses":
					posts.Add(1)
					var payload map[string]any
					if checks.Load() != 1 || json.Unmarshal(body, &payload) != nil || payload["store"] != false || payload["tools"] != nil || payload["model"] != alias || r.Header.Get("X-Preloop-Review-Pin") != pin || !bytes.Contains(body, []byte("synthetic untrusted fixture")) {
						t.Error("incorrect review dispatch")
					}
					if scenario == "redirect gateway" {
						http.Redirect(w, r, "/elsewhere", 307)
						return
					}
					if scenario == "gateway error" {
						http.Error(w, input, 502)
						return
					}
					if scenario != "no request id" {
						w.Header().Set("X-Preloop-Gateway-Request-Id", strings.Repeat("a", 32))
					}
					item, text := "message", "Synthetic finding"
					if scenario == "tool result" {
						item = "function_call"
					}
					if scenario == "empty text" {
						text = ""
					}
					_ = json.NewEncoder(w).Encode(map[string]any{"status": "completed", "model": alias, "output_text": text, "output": []map[string]string{{"type": item}}})
				default:
					if id, ok := requested.Load().(string); ok && r.URL.Path == fmt.Sprintf(approvalHookExpirePathFormat, id) {
						expiries.Add(1)
						if r.Method != "POST" || r.Header.Get("X-Preloop-Review-Pin") != "" || string(body) != `{"reason":"hook_deadline"}` {
							t.Error("unexpected expiry payload")
						}
						if scenario == "lost reply" {
							http.Redirect(w, r, "/elsewhere", 307)
						} else {
							fmt.Fprint(w, `{"status":"approved"}`)
						}
						return
					}
					t.Errorf("unexpected fallback or redirect %s", r.URL.Path)
				}
			}))
			defer s.Close()
			file := filepath.Join(t.TempDir(), "permission_hook.json")
			data := []byte(fmt.Sprintf(`{"base_url":%q,"source":"codex_cli","token":"synthetic-token"}`, s.URL))
			if err := writePrivateHookFile(file, data); err != nil {
				t.Fatal(err)
			}
			cmd := newPrivateReviewCommand(false)
			var out, diagnostics bytes.Buffer
			cmd.SetOut(&out)
			cmd.SetErr(&diagnostics)
			cmd.SetIn(strings.NewReader(input))
			args := []string{alias, "--credential-file", file}
			if scenario != "missing pin" {
				p := pin
				if scenario == "stale pin" {
					p = strings.Repeat("c", 64)
				}
				args = append(args, "--pin", p)
			}
			if scenario == "timeout" {
				args = append(args, "--timeout", "1s")
			}
			cmd.SetArgs(args)
			err := cmd.ExecuteContext(ctx)
			after, _ := os.ReadFile(file)
			if !bytes.Equal(after, data) {
				t.Error("credential changed")
			}
			if scenario == "approved" {
				if err != nil || out.String() != "Synthetic finding\n" || !strings.Contains(diagnostics.String(), strings.Repeat("a", 32)) {
					t.Fatalf("missing output %q, %v, %s", out.String(), err, diagnostics.String())
				}
			} else if err == nil || out.Len() != 0 {
				t.Fatal("unapproved or unverified output")
			}
			if strings.Contains(diagnostics.String(), "synthetic untrusted") || strings.Contains(diagnostics.String(), "synthetic-token") {
				t.Fatal("sensitive diagnostic")
			}
			switch scenario {
			case "cancel", "timeout", "lost reply", "approval error", "conflicting decision", "conflicting outcome", "redirect approval":
				if expiries.Load() != 1 {
					t.Fatalf("expected expiry after uncertain approval, got %d", expiries.Load())
				}
			default:
				if expiries.Load() != 0 {
					t.Fatal("unexpected expiry")
				}
			}
			if scenario == "lost reply" && !strings.Contains(err.Error(), "502") {
				t.Fatal("expiry hid delivery error")
			}
			var expected int32
			switch scenario {
			case "approved", "gateway error", "redirect gateway", "no request id", "tool result", "empty text":
				expected = 1
			}
			if posts.Load() != expected {
				t.Fatalf("saw %d review requests, expected %d", posts.Load(), expected)
			}
			if (scenario == "missing pin" || scenario == "stale pin" || scenario == "legacy gateway" || scenario == "notes enabled") && checks.Load() != 0 {
				t.Fatal("unapproved route reached approval")
			}
		})
	}
}

func TestPrivateReviewInputBound(t *testing.T) {
	for _, input := range []string{"", " ", "\x00", "\xff", strings.Repeat("x", reviewInputLimit+1)} {
		if _, err := readPrivateInput(t.Context(), strings.NewReader(input)); err == nil {
			t.Fatal("accepted invalid stdin")
		}
	}
	r, w := io.Pipe()
	defer r.Close()
	defer w.Close()
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Millisecond)
	defer cancel()
	if _, err := readPrivateInput(ctx, r); err != context.DeadlineExceeded {
		t.Fatal("stdin deadline not applied")
	}
}
