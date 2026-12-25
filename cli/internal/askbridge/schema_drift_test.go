package askbridge

import (
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"testing"
)

// The bridge embeds its ask_user schema so tools/list works offline. These
// tests fail when the embedded schema and the backend's definitions disagree:
// the builtin ask_user tool (builtin_defs.py) and the human-item argument
// model (schemas/human_items.py).

func backendFile(t *testing.T, rel string) string {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "backend", "preloop", rel))
	if err != nil {
		t.Fatalf("read backend source %s: %v", rel, err)
	}
	return string(raw)
}

func embeddedProps(t *testing.T) map[string]any {
	t.Helper()
	return AskUserSchema()["properties"].(map[string]any)
}

func sortedKeys(m map[string]bool) []string {
	out := make([]string, 0, len(m))
	for k := range m {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}

// pydanticFields returns the annotated field names of one class body.
func pydanticFields(t *testing.T, src, class string) map[string]bool {
	t.Helper()
	start := regexp.MustCompile(`(?m)^class ` + class + `\(`).FindStringIndex(src)
	if start == nil {
		t.Fatalf("class %s not found", class)
	}
	body := src[start[1]:]
	if nl := strings.IndexByte(body, '\n'); nl >= 0 {
		body = body[nl:]
	}
	if next := regexp.MustCompile(`(?m)^\S`).FindStringIndex(body[1:]); next != nil {
		body = body[:next[0]+1]
	}
	fields := map[string]bool{}
	for _, m := range regexp.MustCompile(`(?m)^    ([a-z_][a-z0-9_]*): `).FindAllStringSubmatch(body, -1) {
		fields[m[1]] = true
	}
	return fields
}

func addRouteAliases(fields map[string]bool, src string) {
	for _, pair := range regexp.MustCompile(`(?m)^    "([a-z_]+)": "([a-z_]+)",\r?$`).FindAllStringSubmatch(src, -1) {
		if fields[pair[1]] {
			fields[pair[2]] = true
		}
	}
}

func TestRouteAliasesMatchCRLF(t *testing.T) {
	fields := map[string]bool{"approval_workflow": true}
	src := backendFile(t, "route_fields.py")
	crlf := strings.ReplaceAll(strings.ReplaceAll(src, "\r\n", "\n"), "\n", "\r\n")
	addRouteAliases(fields, crlf)
	if !fields["approval_route"] {
		t.Fatal("approval_route alias was not found in CRLF source")
	}
}

func TestEmbeddedSchemaMatchesHumanItemArguments(t *testing.T) {
	src := backendFile(t, filepath.Join("schemas", "human_items.py"))
	want := pydanticFields(t, src, "HumanItemArguments")
	// RouteFields exposes the canonical spellings alongside the annotated fields.
	if strings.Contains(src, "class HumanItemArguments(RouteFields):") {
		addRouteAliases(want, backendFile(t, "route_fields.py"))
	}
	got := map[string]bool{}
	for k := range embeddedProps(t) {
		got[k] = true
	}
	if strings.Join(sortedKeys(want), ",") != strings.Join(sortedKeys(got), ",") {
		t.Fatalf("ask_user schema drift:\n backend HumanItemArguments: %v\n embedded: %v",
			sortedKeys(want), sortedKeys(got))
	}

	wantCont := pydanticFields(t, src, "HumanItemContinuation")
	gotCont := map[string]bool{}
	cont := embeddedProps(t)["continuation"].(map[string]any)["properties"].(map[string]any)
	for k := range cont {
		gotCont[k] = true
	}
	if strings.Join(sortedKeys(wantCont), ",") != strings.Join(sortedKeys(gotCont), ",") {
		t.Fatalf("continuation drift: backend %v, embedded %v", sortedKeys(wantCont), sortedKeys(gotCont))
	}
}

func TestEmbeddedSchemaCoversBuiltinAskUser(t *testing.T) {
	src := backendFile(t, filepath.Join("tools", "builtin_defs.py"))
	start := strings.Index(src, `"name": "ask_user"`)
	if start < 0 {
		t.Fatal("ask_user not found in builtin_defs.py")
	}
	block := src[start:]
	if end := strings.Index(block, `"required": ["question"]`); end > 0 {
		block = block[:end]
	}
	props := embeddedProps(t)
	builtin := map[string]bool{}
	for _, m := range regexp.MustCompile(`(?m)^            "([a-z_]+)": `).FindAllStringSubmatch(block, -1) {
		builtin[m[1]] = true
	}
	if len(builtin) == 0 {
		t.Fatal("no ask_user properties parsed from builtin_defs.py")
	}
	for name := range builtin {
		if _, ok := props[name]; !ok {
			t.Errorf("builtin ask_user has %q, the bridge schema does not", name)
		}
	}
	// Every property that both define must agree on its JSON type.
	for name := range builtin {
		re := regexp.MustCompile(`(?m)^            "` + name + `": \{\s*"type": "([a-z]+)"`)
		m := re.FindStringSubmatch(block)
		if m == nil {
			continue
		}
		p, _ := props[name].(map[string]any)
		if p == nil || p["type"] != m[1] {
			t.Errorf("type of %q: backend %s, embedded %v", name, m[1], p["type"])
		}
	}
	if req := AskUserSchema()["required"].([]any); len(req) != 1 || req[0] != "question" {
		t.Errorf("required: %v", req)
	}
}
