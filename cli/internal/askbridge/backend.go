package askbridge

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/version"
)

// ItemTokenHeader carries an item's one-time token on reads.
const ItemTokenHeader = "X-Preloop-Item-Token"

// ErrUnreachable marks a filing failure the bridge treats as "Preloop is not
// there": a network error, a timeout or a 5xx.
var ErrUnreachable = errors.New("preloop unreachable")

// Filed is the response of POST /agents/items.
type Filed struct {
	ID                    string   `json:"id"`
	Token                 string   `json:"token"`
	TerminalAnswerAllowed bool     `json:"terminal_answer_allowed"`
	Status                string   `json:"status"`
	Warnings              []string `json:"warnings"`
}

// ItemState is one item as GET /agents/items/{id} returns it.
type ItemState struct {
	ID               string         `json:"id"`
	Status           string         `json:"status"`
	Question         string         `json:"question,omitempty"`
	Options          []string       `json:"options,omitempty"`
	Kind             string         `json:"kind,omitempty"`
	Urgency          string         `json:"urgency,omitempty"`
	EffectiveUrgency string         `json:"effective_urgency,omitempty"`
	DueAt            string         `json:"due_at,omitempty"`
	RepoKey          string         `json:"repo_key,omitempty"`
	RequestedAt      string         `json:"requested_at,omitempty"`
	ResolvedAt       string         `json:"resolved_at,omitempty"`
	Answer           *string        `json:"answer"`
	StructuredAnswer map[string]any `json:"structured_answer,omitempty"`
	AnsweredVia      string         `json:"answered_via,omitempty"`
	Outcome          string         `json:"outcome,omitempty"`
	AnsweredBy       string         `json:"answered_by,omitempty"`
	Unverified       bool           `json:"unverified,omitempty"`
	PickedUpAt       string         `json:"picked_up_at,omitempty"`
	DefaultedAt      string         `json:"defaulted_at,omitempty"`
	HeldAt           string         `json:"held_at,omitempty"`
}

// Answered reports whether the item carries an answer.
func (s ItemState) Answered() bool {
	return s.Answer != nil || s.StructuredAnswer != nil
}

// Declined reports whether the item was declined without an answer: a
// decline with no comment carries status "declined" and a null answer.
func (s ItemState) Declined() bool {
	return s.Status == "declined" && !s.Answered()
}

// Decided reports whether the item is final: answered, approved or declined.
func (s ItemState) Decided() bool {
	return s.Answered() || s.Status == "approved" || s.Status == "declined"
}

// AnswerText renders the answer for a tool result. A decided item with no
// answer text (a bare approve) is described by its outcome instead.
func (s ItemState) AnswerText() string {
	if s.Answer != nil && *s.Answer != "" {
		return *s.Answer
	}
	if s.StructuredAnswer != nil {
		raw, _ := json.Marshal(s.StructuredAnswer)
		return string(raw)
	}
	if s.Status == "approved" {
		switch s.Outcome {
		case "done", "skipped", "dismissed":
			return fmt.Sprintf("The question was marked %s in Preloop without an answer.", s.Outcome)
		}
		return "The question was approved in Preloop without an answer."
	}
	return ""
}

// Conflict is the 409 body of terminal-answer: the item was already answered.
type Conflict struct {
	Code        string  `json:"code"`
	Status      string  `json:"status"`
	Answer      *string `json:"answer"`
	AnsweredVia string  `json:"answered_via"`
	AnsweredBy  string  `json:"answered_by"`
}

// Backend is the part of the Preloop API the bridge uses.
type Backend interface {
	File(ctx context.Context, args map[string]any, dialogShown bool) (Filed, error)
	Get(ctx context.Context, id, token string) (ItemState, error)
	TerminalAnswer(ctx context.Context, id, token, answer string) (ItemState, *Conflict, error)
	Ack(ctx context.Context, id string) error
}

// HTTPBackend talks to /agents/items with the agent's runtime bearer.
type HTTPBackend struct {
	BaseURL    string
	Token      string
	Repository any
	Client     *http.Client
}

// FileTimeout bounds POST /agents/items.
var FileTimeout = 5 * time.Second

func (b *HTTPBackend) do(ctx context.Context, method, path string, body any, header map[string]string) (int, []byte, error) {
	var reader io.Reader
	if body != nil {
		raw, err := json.Marshal(body)
		if err != nil {
			return 0, nil, err
		}
		reader = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, method, strings.TrimRight(b.BaseURL, "/")+path, reader)
	if err != nil {
		return 0, nil, err
	}
	req.Header.Set("Accept", "application/json")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	version.SetClientIdentityHeaders(req.Header)
	req.Header.Set("Authorization", "Bearer "+b.Token)
	for k, v := range header {
		req.Header.Set(k, v)
	}
	client := b.Client
	if client == nil {
		client = &http.Client{Timeout: 30 * time.Second}
	}
	resp, err := client.Do(req)
	if err != nil {
		return 0, nil, err
	}
	defer resp.Body.Close() //nolint:errcheck
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	return resp.StatusCode, raw, err
}

// File posts the item. Network errors, timeouts and 5xx wrap ErrUnreachable.
func (b *HTTPBackend) File(ctx context.Context, args map[string]any, dialogShown bool) (Filed, error) {
	ctx, cancel := context.WithTimeout(ctx, FileTimeout)
	defer cancel()
	body := make(map[string]any, len(args)+2)
	for k, v := range args {
		body[k] = v
	}
	if b.Repository != nil {
		body["repository"] = b.Repository
	}
	body["dialog_shown"] = dialogShown
	code, raw, err := b.do(ctx, http.MethodPost, api.RESTPrefix+"/agents/items", body, nil)
	if err != nil {
		return Filed{}, fmt.Errorf("%w: %v", ErrUnreachable, err)
	}
	if code >= 500 {
		return Filed{}, fmt.Errorf("%w: status %d", ErrUnreachable, code)
	}
	if code < 200 || code >= 300 {
		return Filed{}, fmt.Errorf("Preloop refused the question (status %d): %s", code, apiDetail(raw))
	}
	var filed Filed
	if err := json.Unmarshal(raw, &filed); err != nil {
		return Filed{}, fmt.Errorf("%w: bad response: %v", ErrUnreachable, err)
	}
	return filed, nil
}

// Get reads one item with its token.
func (b *HTTPBackend) Get(ctx context.Context, id, token string) (ItemState, error) {
	code, raw, err := b.do(ctx, http.MethodGet, api.RESTPrefix+"/agents/items/"+url.PathEscape(id), nil,
		map[string]string{ItemTokenHeader: token})
	if err != nil {
		return ItemState{}, err
	}
	if code != http.StatusOK {
		return ItemState{}, fmt.Errorf("status %d", code)
	}
	var state ItemState
	return state, json.Unmarshal(raw, &state)
}

// TerminalAnswer records the dialog's answer. A 409 returns the winner.
func (b *HTTPBackend) TerminalAnswer(ctx context.Context, id, token, answer string) (ItemState, *Conflict, error) {
	code, raw, err := b.do(ctx, http.MethodPost, api.RESTPrefix+"/agents/items/"+url.PathEscape(id)+"/terminal-answer",
		map[string]string{"token": token, "answer": answer}, nil)
	if err != nil {
		return ItemState{}, nil, err
	}
	switch {
	case code == http.StatusConflict:
		var c Conflict
		if err := json.Unmarshal(raw, &c); err != nil {
			// FastAPI wraps HTTPException bodies in {"detail": ...}.
			var wrapped struct {
				Detail Conflict `json:"detail"`
			}
			if json.Unmarshal(raw, &wrapped) != nil {
				return ItemState{}, nil, fmt.Errorf("bad 409 body")
			}
			c = wrapped.Detail
		} else if c.Code == "" {
			var wrapped struct {
				Detail Conflict `json:"detail"`
			}
			if json.Unmarshal(raw, &wrapped) == nil && wrapped.Detail.Code != "" {
				c = wrapped.Detail
			}
		}
		return ItemState{}, &c, nil
	case code >= 200 && code < 300:
		var state ItemState
		return state, nil, json.Unmarshal(raw, &state)
	default:
		return ItemState{}, nil, fmt.Errorf("status %d", code)
	}
}

// Ack records that the answer was picked up.
func (b *HTTPBackend) Ack(ctx context.Context, id string) error {
	code, _, err := b.do(ctx, http.MethodPost, api.RESTPrefix+"/agents/items/"+url.PathEscape(id)+"/ack", map[string]any{}, nil)
	if err != nil {
		return err
	}
	if code < 200 || code >= 300 {
		return fmt.Errorf("status %d", code)
	}
	return nil
}

func apiDetail(raw []byte) string {
	var body struct {
		Detail any `json:"detail"`
	}
	if json.Unmarshal(raw, &body) == nil && body.Detail != nil {
		if s, ok := body.Detail.(string); ok {
			return s
		}
		out, _ := json.Marshal(body.Detail)
		return string(out)
	}
	s := strings.TrimSpace(string(raw))
	if len(s) > 300 {
		s = s[:300]
	}
	return s
}

// JSON performs one agent-credential call and decodes a 2xx body into out.
func (b *HTTPBackend) JSON(ctx context.Context, method, path string, body, out any) error {
	code, raw, err := b.do(ctx, method, path, body, nil)
	if err != nil {
		return err
	}
	if code < 200 || code >= 300 {
		return fmt.Errorf("API error (status %d): %s", code, apiDetail(raw))
	}
	if out == nil {
		return nil
	}
	return json.Unmarshal(raw, out)
}
