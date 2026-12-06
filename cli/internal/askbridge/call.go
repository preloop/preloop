package askbridge

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"
)

const (
	choiceField = "choice"
	textField   = "answer"
)

// dialogForm maps the arguments to an elicitation form, or errNoDialog when
// the question can only be answered in Preloop: it has items, or an
// input_schema that is not a flat object of scalar fields.
func dialogForm(args map[string]any) (string, map[string]any, error) {
	question, _ := args["question"].(string)
	if strings.TrimSpace(question) == "" {
		return "", nil, errNoDialog
	}
	if items, ok := args["items"].([]any); ok && len(items) > 0 {
		return "", nil, errNoDialog
	}
	message := question
	if ctx, _ := args["context"].(string); strings.TrimSpace(ctx) != "" {
		message += "\n\n" + ctx
	}
	if raw, ok := args["input_schema"]; ok && raw != nil {
		schema, ok := raw.(map[string]any)
		if !ok || !isFlatSchema(schema) {
			return "", nil, errNoDialog
		}
		return message, schema, nil
	}
	allowFree := true
	if v, ok := args["allow_free_text"].(bool); ok {
		allowFree = v
	}
	var options []string
	if list, ok := args["options"].([]any); ok {
		for _, o := range list {
			if s, ok := o.(string); ok && strings.TrimSpace(s) != "" {
				options = append(options, s)
			}
		}
	}
	props := map[string]any{}
	required := []any{}
	if len(options) > 0 {
		enum := make([]any, len(options))
		for i, o := range options {
			enum[i] = o
		}
		props[choiceField] = map[string]any{"type": "string", "title": "Choose", "enum": enum}
		if !allowFree {
			required = append(required, choiceField)
		}
	}
	if allowFree || len(options) == 0 {
		title := "Your answer"
		if len(options) > 0 {
			title = "Or type an answer"
		}
		props[textField] = map[string]any{"type": "string", "title": title}
		if len(options) == 0 {
			required = append(required, textField)
		}
	}
	return message, map[string]any{"type": "object", "properties": props, "required": required}, nil
}

func isFlatSchema(schema map[string]any) bool {
	if t, _ := schema["type"].(string); t != "object" {
		return false
	}
	props, ok := schema["properties"].(map[string]any)
	if !ok || len(props) == 0 {
		return false
	}
	for _, p := range props {
		field, ok := p.(map[string]any)
		if !ok {
			return false
		}
		switch field["type"] {
		case "string", "number", "integer", "boolean":
		default:
			return false
		}
		if _, ok := field["x-autofill"]; ok {
			return false
		}
	}
	return true
}

// formAnswer turns accepted form content into answer text.
func formAnswer(args map[string]any, content map[string]any) string {
	if raw, ok := args["input_schema"]; ok && raw != nil {
		out, _ := json.Marshal(content)
		return string(out)
	}
	if text, _ := content[textField].(string); strings.TrimSpace(text) != "" {
		return text
	}
	choice, _ := content[choiceField].(string)
	return choice
}

func pendingText(id string) string {
	return fmt.Sprintf("Pending, item %s. Carry on with other work; the answer arrives as a "+
		"note at a later session start.", id)
}

func whereText(id string) string {
	return fmt.Sprintf("It can be answered in Preloop (console or mobile) or with "+
		"`preloop answer %s <answer>`.", id)
}

func byWhom(via, by string) string {
	parts := []string{}
	if strings.TrimSpace(by) != "" {
		parts = append(parts, by)
	}
	if strings.TrimSpace(via) != "" {
		parts = append(parts, "via "+via)
	}
	if len(parts) == 0 {
		return "someone"
	}
	return strings.Join(parts, " ")
}

func (s *Server) handleCall(ctx context.Context, id json.RawMessage, args map[string]any) {
	result, ackID := s.answer(ctx, args)
	if ctx.Err() != nil && result == nil {
		return
	}
	s.write(response{JSONRPC: "2.0", ID: id, Result: result})
	if ackID != "" {
		ackCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		if err := s.backend.Ack(ackCtx, ackID); err != nil {
			s.debugf("ack failed item=%s", ackID)
		}
	}
}

// answer runs one ask_user call and returns the tool result and the item to
// acknowledge once it is written ("" for none).
func (s *Server) answer(ctx context.Context, args map[string]any) (map[string]any, string) {
	if args == nil {
		args = map[string]any{}
	}
	message, form, formErr := dialogForm(args)
	wantDialog := formErr == nil && s.elicitationSupported()

	filed, err := s.backend.File(ctx, args, wantDialog)
	if err != nil {
		if !errors.Is(err, ErrUnreachable) {
			return textResult(err.Error(), true), ""
		}
		s.debugf("file failed: unreachable")
		if !wantDialog {
			return textResult("Preloop is unreachable and this terminal cannot show the "+
				"question, so it could not be asked. Try again later.", true), ""
		}
		return s.offlineDialog(ctx, message, form, args), ""
	}

	showDialog := wantDialog && filed.TerminalAnswerAllowed
	var dialogID int64
	var replies chan elicitationReply
	var sentAt time.Time
	if showDialog {
		dialogID, replies = s.elicit(message, form)
		sentAt = time.Now()
	}
	hold := time.NewTimer(s.opts.Hold)
	defer hold.Stop()
	poll := time.NewTicker(s.opts.PollInterval)
	defer poll.Stop()

	closeDialog := func(reason string) {
		if replies != nil {
			s.withdraw(dialogID, reason)
			replies = nil
		}
	}
	for {
		select {
		case <-ctx.Done():
			closeDialog("tool call cancelled")
			return nil, ""
		case <-hold.C:
			closeDialog("no answer yet; the question stays open in Preloop")
			return textResult(pendingText(filed.ID)+" "+whereText(filed.ID), false), ""
		case reply := <-replies:
			replies = nil
			if reply.Err || reply.Action != "accept" {
				if reply.Err || time.Since(sentAt) < s.opts.NoTerminalWindow {
					// No terminal: keep waiting for Preloop.
					s.debugf("dialog dismissed at once: no terminal")
					continue
				}
				return textResult(pendingText(filed.ID), false), ""
			}
			text := formAnswer(args, reply.Content)
			state, conflict, err := s.backend.TerminalAnswer(ctx, filed.ID, filed.Token, text)
			switch {
			case err != nil:
				return textResult(text+"\n\n(Answered in the terminal; not recorded in Preloop.)", false), ""
			case conflict != nil:
				recorded := ""
				if conflict.Answer != nil {
					recorded = *conflict.Answer
				}
				return textResult(fmt.Sprintf("%s\n\n(The terminal answer was not used: the item "+
					"was already answered in Preloop by %s.)", recorded,
					byWhom(conflict.AnsweredVia, conflict.AnsweredBy)), false), filed.ID
			default:
				if state.Answered() {
					text = state.AnswerText()
				}
				return textResult(text, false), filed.ID
			}
		case <-poll.C:
			state, err := s.backend.Get(ctx, filed.ID, filed.Token)
			if err != nil || !state.Decided() {
				continue
			}
			if state.Declined() {
				closeDialog("declined in Preloop")
				return textResult(fmt.Sprintf("The question was declined in Preloop by %s "+
					"without an answer. Do not ask it again; carry on without it.",
					byWhom(state.AnsweredVia, state.AnsweredBy)), false), filed.ID
			}
			closeDialog("answered in Preloop")
			return textResult(fmt.Sprintf("%s\n\n(Answered in Preloop by %s.)", state.AnswerText(),
				byWhom(state.AnsweredVia, state.AnsweredBy)), false), filed.ID
		}
	}
}

// offlineDialog shows the dialog when Preloop could not be reached.
func (s *Server) offlineDialog(ctx context.Context, message string, form map[string]any, args map[string]any) map[string]any {
	id, replies := s.elicit(message, form)
	sentAt := time.Now()
	hold := time.NewTimer(s.opts.Hold)
	defer hold.Stop()
	noTerminal := textResult("Preloop is unreachable and this terminal cannot show the "+
		"question, so it could not be asked. Try again later.", true)
	select {
	case <-ctx.Done():
		s.withdraw(id, "tool call cancelled")
		return nil
	case <-hold.C:
		s.withdraw(id, "no answer")
		return textResult("No answer in the terminal and Preloop is unreachable; the "+
			"question was not recorded. Carry on with other work and ask again later.", false)
	case reply := <-replies:
		if reply.Err || (reply.Action != "accept" && time.Since(sentAt) < s.opts.NoTerminalWindow) {
			return noTerminal
		}
		if reply.Action != "accept" {
			return textResult("The question was dismissed in the terminal and was not "+
				"recorded in Preloop (unreachable). Carry on with other work.", false)
		}
		return textResult(formAnswer(args, reply.Content)+
			"\n\n(Answered in the terminal; not recorded in Preloop.)", false)
	}
}
