package cmd

import (
	"bytes"
	"encoding/json"
	"reflect"
	"strings"
)

// A person can correct a held call before approving it. The server then sends
// the complete input to run instead, and only to a hook that said it can make
// the agent use it. Which hooks can is decided here, for each event and tool,
// from the documentation of each agent.

// acceptsUpdatedInput reports whether this answer can replace the input of
// this call. When it cannot, Preloop offers no editing.
func acceptsUpdatedInput(source string, event map[string]interface{}, req permissionCheckRequest) bool {
	if req.ToolInput == nil || !objectInput(event["tool_input"]) {
		return false
	}
	raw, err := json.Marshal(event)
	if err != nil || callerLineageInput(raw) != nil {
		// Preloop already replaces the input of these calls.
		return false
	}
	switch source {
	case permissionSourceClaudeCode:
		if isCursorHostInvokingClaudeHook() {
			return false
		}
		return req.HookEventName == "PreToolUse" || req.HookEventName == claudePromptHookEvent
	case permissionSourceCodexCLI:
		// PermissionRequest fails closed on updatedInput. Shell commands and
		// patches need their command as text.
		if req.HookEventName != "PreToolUse" {
			return false
		}
		if req.ToolName == "Bash" || req.ToolName == "apply_patch" {
			_, text := req.ToolInput["command"].(string)
			return text
		}
		return true
	case permissionSourceCursor:
		// beforeShellExecution and beforeMCPExecution only allow or deny.
		return req.HookEventName == "preToolUse" && cursorDedicatedBeforeHookEvent(event, req.ToolName) == ""
	case permissionSourceDevinCLI:
		return true
	default:
		return false
	}
}

// objectInput reports whether an agent sent its tool input as an object. Input
// in another form could not be given back in the form the agent expects.
func objectInput(value interface{}) bool {
	_, ok := value.(map[string]interface{})
	return ok
}

// changedInput builds the input the agent runs. Values the server says nobody
// changed keep the exact text the agent sent: a long number loses digits when
// it is decoded. A changed value is always the server's, also when it differs
// only in such digits. Nil means the answer is not about this call, so it must
// not be allowed.
func changedInput(raw []byte, updated json.RawMessage, outcome *approvalOutcome) map[string]interface{} {
	var event, sentInput, changed map[string]json.RawMessage
	if json.Unmarshal(raw, &event) != nil || json.Unmarshal(event["tool_input"], &sentInput) != nil ||
		json.Unmarshal(updated, &changed) != nil || changed == nil || len(changed) != len(sentInput) {
		return nil
	}
	edited := map[string]bool{}
	told := outcome != nil && len(outcome.ChangedArguments) > 0
	if told {
		for _, argument := range outcome.ChangedArguments {
			edited[argument.Name] = true
			// A name the agent did not use: which value changed is unknown.
			if _, known := sentInput[argument.Name]; !known {
				told = false
			}
		}
	}
	result := make(map[string]interface{}, len(changed))
	for name, value := range changed {
		sent, known := sentInput[name]
		if !known {
			return nil
		}
		if told && !edited[name] && roundedAlike(sent, value) {
			value = sent
		}
		result[name] = value
	}
	return result
}

// roundedAlike compares two values the way the server received them, so with
// long numbers rounded. It cannot tell whether a person changed the value.
func roundedAlike(left, right json.RawMessage) bool {
	var a, b interface{}
	return json.Unmarshal(left, &a) == nil && json.Unmarshal(right, &b) == nil && reflect.DeepEqual(a, b)
}

// withChangedInput applies a corrected input to an approval. An approval that
// says the call was changed, without an input this hook can use, is a denial:
// the call the agent sent was not approved.
func withChangedInput(
	decision hookDecision, raw []byte, accepted bool, updated json.RawMessage, note string,
) hookDecision {
	hasInput := len(updated) > 0 && !bytes.Equal(bytes.TrimSpace(updated), []byte("null"))
	wasChanged := decision.ApprovalOutcome != nil && len(decision.ApprovalOutcome.ChangedArguments) > 0
	if decision.Behavior != "allow" || (!hasInput && !wasChanged) {
		return decision
	}
	if hasInput && accepted {
		if input := changedInput(raw, updated, decision.ApprovalOutcome); input != nil {
			decision.UpdatedInput = input
			decision.InputChanged = true
			if text := strings.TrimSpace(note); text != "" {
				decision.Reason = text
				decision.SystemMessage = strings.TrimSpace(decision.SystemMessage + " with changes.")
			}
			return decision
		}
	}
	decision.Behavior = "deny"
	decision.UpdatedInput = nil
	decision.SystemMessage = ""
	decision.Reason = "A person changed the arguments of this call in Preloop before approving it, " +
		"and this hook could not apply the change. The original call was not approved."
	return decision
}
