package cmd

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"slices"
	"sort"
	"strings"

	"github.com/preloop/preloop/cli/internal/api"
)

// approvalEditForm is what the server says a person can change.
type approvalEditForm struct {
	ArgumentsVersion int                        `json:"arguments_version"`
	Arguments        map[string]json.RawMessage `json:"arguments"`
	Schema           struct {
		Properties map[string]json.RawMessage `json:"properties"`
	} `json:"schema"`
	Fixed   map[string]string `json:"fixed"`
	Changes []struct {
		Name   string          `json:"name"`
		Before json.RawMessage `json:"before"`
		After  json.RawMessage `json:"after"`
	} `json:"changes"`
}

// approvalChanges is the part of an approval that corrects the call.
type approvalChanges struct {
	version int
	edited  map[string]json.RawMessage
	removed []string
}

// readApprovalChanges turns --set and --remove into the changes to send.
//
// seen is the version the person looked at, or -1. Somebody else may have
// changed the call since, and a correction on top of values nobody looked at
// would approve those too, so such a request needs its version named.
func readApprovalChanges(
	client *api.Client, out io.Writer, requestID string, set, remove []string, seen int,
) (*approvalChanges, error) {
	var form approvalEditForm
	if err := client.Get(fmt.Sprintf("%s/%s/edit-form", approvalRequestsPath, requestID), &form); err != nil {
		var refused *api.APIError
		if errors.As(err, &refused) && refused.StatusCode == http.StatusNotFound {
			return nil, fmt.Errorf("request not found, or this server cannot approve with changes yet: %w", err)
		}
		return nil, fmt.Errorf("this request cannot be changed: %w", err)
	}
	if seen < 0 && form.ArgumentsVersion > 0 {
		var changes strings.Builder
		for _, change := range form.Changes {
			fmt.Fprintf(&changes, "\n  %s: %s -> %s", terminalSafe(change.Name), shownJSON(change.Before), shownJSON(change.After))
		}
		return nil, fmt.Errorf(
			"somebody already changed this request:%s\nLook at it, then repeat the command with --arguments-version %d",
			changes.String(), form.ArgumentsVersion,
		)
	}
	if seen >= 0 && seen != form.ArgumentsVersion {
		return nil, fmt.Errorf("the request is at version %d of its arguments, not %d; look at it again", form.ArgumentsVersion, seen)
	}
	changes := &approvalChanges{version: form.ArgumentsVersion, edited: map[string]json.RawMessage{}}
	for _, assignment := range set {
		name, text, ok := strings.Cut(assignment, "=")
		if !ok || name == "" {
			return nil, fmt.Errorf("--set needs name=value, not %q", assignment)
		}
		if _, twice := changes.edited[name]; twice {
			return nil, fmt.Errorf("--set names %s twice", terminalSafe(name))
		}
		value, err := argumentValue(form.Schema.Properties[name], text)
		if err != nil {
			return nil, fmt.Errorf("--set %s: %w", terminalSafe(name), err)
		}
		changes.edited[name] = value
	}
	for _, name := range remove {
		if _, both := changes.edited[name]; both {
			return nil, fmt.Errorf("%s is in both --set and --remove", terminalSafe(name))
		}
		changes.removed = append(changes.removed, name)
	}
	names := make([]string, 0, len(changes.edited))
	for name := range changes.edited {
		names = append(names, name)
	}
	sort.Strings(names)
	for _, name := range names {
		fmt.Fprintf(out, "  %s: %s -> %s\n", terminalSafe(name), shownJSON(form.Arguments[name]), shownJSON(changes.edited[name])) //nolint:errcheck
	}
	for _, name := range changes.removed {
		fmt.Fprintf(out, "  %s: %s -> (removed)\n", terminalSafe(name), shownJSON(form.Arguments[name])) //nolint:errcheck
	}
	return changes, nil
}

// argumentValue reads a value the way the tool declares the argument: text as
// it is typed, everything else as JSON.
func argumentValue(schema json.RawMessage, text string) (json.RawMessage, error) {
	kinds := schemaKinds(schema)
	quoted, err := json.Marshal(text)
	if err != nil {
		return nil, err
	}
	if len(kinds) == 1 && kinds[0] == "string" {
		return quoted, nil
	}
	if json.Valid([]byte(text)) {
		return json.RawMessage(strings.TrimSpace(text)), nil
	}
	if len(kinds) == 0 || slices.Contains(kinds, "string") {
		return quoted, nil
	}
	return nil, fmt.Errorf("the tool expects %s, written as JSON", strings.Join(kinds, " or "))
}

// schemaKinds lists the JSON types a declared argument accepts, as far as its
// definition says so directly. The server checks the rest.
func schemaKinds(schema json.RawMessage) []string {
	var declared struct {
		Type  json.RawMessage   `json:"type"`
		Enum  []interface{}     `json:"enum"`
		AnyOf []json.RawMessage `json:"anyOf"`
		OneOf []json.RawMessage `json:"oneOf"`
	}
	if json.Unmarshal(schema, &declared) != nil {
		return nil
	}
	var one string
	var many []string
	if json.Unmarshal(declared.Type, &one) == nil && one != "" {
		return []string{one}
	}
	if json.Unmarshal(declared.Type, &many) == nil && len(many) > 0 {
		return slices.DeleteFunc(many, func(kind string) bool { return kind == "null" })
	}
	for _, option := range append(declared.AnyOf, declared.OneOf...) {
		for _, kind := range schemaKinds(option) {
			if kind != "null" && !slices.Contains(many, kind) {
				many = append(many, kind)
			}
		}
	}
	return many
}

// shownJSON prints one value on one line.
func shownJSON(value json.RawMessage) string {
	if len(value) == 0 {
		return "(not set)"
	}
	text := []rune(terminalSafe(string(value)))
	if len(text) > 200 {
		text = append(text[:197], '.', '.', '.')
	}
	return string(text)
}
