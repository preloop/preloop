package cmd

import (
	"reflect"
	"strings"
	"testing"
)

// A model the server renamed: configs on users' machines still hold oldAlias.
const (
	renamedOldAlias = "oldhost/example-v4-hosted"
	renamedNewAlias = "builtin/example-v4"
)

func renamedTestModels() []aiModelResponse {
	renamed := refreshTestModel("m-renamed", "deepseek", "example-flash", renamedNewAlias)
	gateway := renamed.MetaData["gateway"].(map[string]interface{})
	gateway["previous_aliases"] = []interface{}{renamedOldAlias, nil, " "}
	fallback := refreshTestModel("m-default", "openai", "gpt-5.4", "openai/gpt-5.4")
	fallback.IsDefault = true
	return []aiModelResponse{fallback, renamed}
}

func TestCurrentGatewayAlias(t *testing.T) {
	models := renamedTestModels()
	authorized := authorizedGatewayModelAliases(models, nil)
	for alias, want := range map[string]string{
		renamedOldAlias:              renamedNewAlias,
		"preloop/" + renamedOldAlias: renamedNewAlias,
		renamedNewAlias:              renamedNewAlias,
		"openai/gpt-5.4":             "openai/gpt-5.4",
		"vendor/unknown":             "vendor/unknown",
		"":                           "",
	} {
		if got := currentGatewayAlias(alias, models, authorized); got != want {
			t.Errorf("currentGatewayAlias(%q) = %q, want %q", alias, got, want)
		}
	}
	// A model that uses the name today wins over one that had it before.
	models = append(models, refreshTestModel("m-now", "vendor", "x", renamedOldAlias))
	authorized = authorizedGatewayModelAliases(models, nil)
	if got := currentGatewayAlias(renamedOldAlias, models, authorized); got != renamedOldAlias {
		t.Errorf("current alias must win, got %q", got)
	}
}

func TestRefreshMovesARenamedModelToItsNewName(t *testing.T) {
	openCode := openCodeRefreshFixtureDoc()
	openCode["model"] = "preloop/" + renamedOldAlias
	outcome, err := refreshOpenCodeManagedModelDocument(
		AgentConfig{Name: "OpenCode"}, openCode, renamedTestModels(), nil,
	)
	if err != nil {
		t.Fatal(err)
	}
	if outcome.Doc["model"] != "preloop/"+renamedNewAlias || len(outcome.Warnings) != 0 {
		t.Errorf("OpenCode: got %#v, warnings %#v", outcome.Doc["model"], outcome.Warnings)
	}

	hermes := map[string]interface{}{"model": map[string]interface{}{
		"provider": "custom",
		"base_url": "https://preloop.example/openai/v1",
		"api_key":  "hermes-durable-token",
		"default":  renamedOldAlias,
	}}
	outcome, err = refreshHermesManagedModelDocument(
		AgentConfig{Name: "Hermes"}, hermes, renamedTestModels(), nil,
	)
	if err != nil {
		t.Fatal(err)
	}
	if got := lookupString(outcome.Doc, "model", "default"); got != renamedNewAlias || strings.Contains(strings.Join(outcome.Warnings, " "), "no longer authorized") {
		t.Errorf("Hermes: got %q, warnings %#v", got, outcome.Warnings)
	}

	openClaw := openClawRefreshFixtureDoc()
	provider := lookupValue(openClaw, "models", "providers", "preloop").(map[string]interface{})
	provider["models"] = []interface{}{map[string]interface{}{
		"id": renamedOldAlias, "name": renamedOldAlias, "contextWindow": float64(200000),
	}}
	rewriteOpenClawModelTargets(openClaw, map[string]string{
		"preloop/anthropic/claude-fable-5": "preloop/" + renamedOldAlias,
	})
	outcome, err = refreshOpenClawManagedModelDocument(
		AgentConfig{Name: "OpenClaw"}, openClaw, renamedTestModels(), nil,
	)
	if err != nil {
		t.Fatal(err)
	}
	if got := lookupString(outcome.Doc, "agents", "defaults", "model"); got != "preloop/"+renamedNewAlias {
		t.Errorf("OpenClaw selector: got %q", got)
	}
	if outcome.Selected != renamedNewAlias || len(outcome.Warnings) != 0 {
		t.Errorf("OpenClaw: selected %q, warnings %#v", outcome.Selected, outcome.Warnings)
	}
	provider = lookupValue(outcome.Doc, "models", "providers", "preloop").(map[string]interface{})
	for _, raw := range provider["models"].([]interface{}) {
		entry := raw.(map[string]interface{})
		if entry["id"] != renamedNewAlias {
			continue
		}
		if entry["name"] != renamedNewAlias || entry["contextWindow"] != float64(200000) {
			t.Errorf("OpenClaw entry: got %#v", entry)
		}
		return
	}
	t.Error("OpenClaw: the renamed model is missing from the provider")
}

func TestPickerAcceptsAPreviousAlias(t *testing.T) {
	models := renamedTestModels()
	choices := []gatewayModelChoice{}
	for i := range models {
		choices = append(choices, gatewayModelChoice{
			Alias: gatewayAliasForAIModel(models[i]), Model: &models[i],
		})
	}
	for _, name := range []string{renamedOldAlias, "preloop/" + renamedOldAlias, renamedNewAlias} {
		choice := findGatewayModelChoice(choices, name)
		if choice == nil || choice.Alias != renamedNewAlias {
			t.Errorf("%q: got %#v", name, choice)
		}
	}
	if choice := findGatewayModelChoice(choices, "vendor/unknown"); choice != nil {
		t.Errorf("unknown alias must not match, got %#v", choice)
	}
	if isCanonicalGatewayProvider("builtin") {
		t.Error("builtin is an alias prefix, not a provider")
	}
}

func TestAllowlistNamesARenamedModelByEveryAlias(t *testing.T) {
	model := &renamedTestModels()[1]
	for _, entry := range []string{
		renamedOldAlias, "example-v4-hosted", renamedNewAlias, "example-v4",
	} {
		if !allowlistEntryNames(entry, renamedNewAlias, model) {
			t.Errorf("entry %q must name the model", entry)
		}
	}
	if allowlistEntryNames("oldhost/other", renamedNewAlias, model) {
		t.Error("an unrelated entry must not name the model")
	}
	model.MetaData["gateway"].(map[string]interface{})["enabled"] = false
	if got := previousGatewayAliases(*model); !reflect.DeepEqual(got, []string(nil)) {
		t.Errorf("no previous aliases while the gateway is off, got %#v", got)
	}
}

func TestClaudeRefreshMovesARenamedModel(t *testing.T) {
	models := renamedTestModels()
	authorized := authorizedGatewayModelAliases(models, nil)
	options := claudeRefreshOptions{}
	got, note := options.newerSelection(renamedOldAlias, renamedOldAlias, models, authorized)
	if got != renamedNewAlias || note != "" {
		t.Errorf("got %q, note %q", got, note)
	}
}
