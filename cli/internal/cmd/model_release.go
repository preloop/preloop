package cmd

import (
	"regexp"
	"slices"
	"strconv"
	"strings"
)

// The Go copy of backend/preloop/services/model_release.py. Both read the
// vectors in backend/tests/fixtures/model_release_vectors.json.

// modelRelease is one release of a model family.
type modelRelease struct {
	Group      string
	Family     string
	Version    []int
	Prerelease bool
	// Plain is false for a snapshot or context-size build of the release.
	Plain bool
}

// modelReleaseGroups maps provider names that share one id scheme.
var modelReleaseGroups = map[string]string{
	"anthropic":    "anthropic",
	"openai":       "openai",
	"openai-codex": "openai",
	"google":       "google",
	"gemini":       "google",
}

var modelPrerelease = regexp.MustCompile(`^(.+?)-(?:preview|experimental|exp|beta|alpha|rc)(?:[-.0-9].*)?$`)

// Every pattern captures stem, version, word and build marker by name.
var modelReleaseGrammars = []struct {
	group   string
	pattern *regexp.Regexp
}{
	{"anthropic", regexp.MustCompile(`^claude-(?P<word>[a-z]+)-(?P<version>[0-9]{1,6}(?:-[0-9]{1,6})*)(?P<build>(?:-[0-9]{8})?(?:\[1m\])?)$`)},
	{"openai", regexp.MustCompile(`^(?P<stem>gpt)-(?P<version>[0-9]{1,6}(?:\.[0-9]{1,6})?)(?:-(?P<word>[a-z]+))?(?P<build>(?:-[0-9]{4}-[0-9]{2}-[0-9]{2})?)$`)},
	{"openai", regexp.MustCompile(`^(?P<stem>o)(?P<version>[0-9]{1,6})(?:-(?P<word>[a-z]+))?(?P<build>(?:-[0-9]{4}-[0-9]{2}-[0-9]{2})?)$`)},
	{"google", regexp.MustCompile(`^(?P<stem>gemini)-(?P<version>[0-9]{1,6}(?:\.[0-9]{1,6})?)-(?P<word>[a-z]+(?:-lite)?)(?P<build>(?:-[0-9]{3})?)$`)},
}

func parseModelReleaseInGroup(group, identifier string) *modelRelease {
	prerelease := false
	if match := modelPrerelease.FindStringSubmatch(identifier); match != nil {
		identifier, prerelease = match[1], true
	}
	for _, grammar := range modelReleaseGrammars {
		if grammar.group != group {
			continue
		}
		match := grammar.pattern.FindStringSubmatch(identifier)
		if match == nil {
			continue
		}
		named := map[string]string{}
		for i, name := range grammar.pattern.SubexpNames() {
			named[name] = match[i]
		}
		// "latest" moves upstream, so it has no fixed version.
		if word, _, _ := strings.Cut(named["word"], "-"); word == "latest" {
			continue
		}
		version := []int{}
		for _, part := range strings.FieldsFunc(named["version"], func(r rune) bool { return r == '-' || r == '.' }) {
			number, err := strconv.Atoi(part)
			if err != nil {
				return nil
			}
			version = append(version, number)
		}
		for len(version) > 0 && version[len(version)-1] == 0 {
			version = version[:len(version)-1]
		}
		family := strings.Trim(named["stem"]+"-"+named["word"], "-")
		return &modelRelease{
			Group: group, Family: family, Version: version,
			Prerelease: prerelease, Plain: named["build"] == "" && !prerelease,
		}
	}
	return nil
}

// parseModelRelease parses a model row's identifier under its provider's id
// scheme. It returns nil when the id is only an exact name.
func parseModelRelease(provider, identifier string) *modelRelease {
	group := modelReleaseGroups[strings.ToLower(strings.TrimSpace(provider))]
	if group == "" {
		return nil
	}
	identifier = strings.TrimSpace(identifier)
	if prefix, tail, found := strings.Cut(identifier, "/"); found {
		if modelReleaseGroups[prefix] != group {
			return nil
		}
		identifier = tail
	}
	return parseModelReleaseInGroup(group, identifier)
}

// parseModelReleaseEntry parses an allowlist entry or gateway alias, whose
// provider prefix is optional.
func parseModelReleaseEntry(entry string) *modelRelease {
	entry = strings.TrimSpace(entry)
	if prefix, _, found := strings.Cut(entry, "/"); found {
		return parseModelRelease(prefix, entry)
	}
	for _, group := range []string{"anthropic", "openai", "google"} {
		if release := parseModelReleaseInGroup(group, entry); release != nil {
			return release
		}
	}
	return nil
}

func (r *modelRelease) sameFamily(other *modelRelease) bool {
	return r != nil && other != nil && r.Group == other.Group && r.Family == other.Family
}

// supersedes reports whether r is a final release newer than old.
func (r *modelRelease) supersedes(old *modelRelease) bool {
	return r.sameFamily(old) && !r.Prerelease && slices.Compare(r.Version, old.Version) > 0
}

// newerModelRelease reports whether candidate is a final, newer release of
// the family that current names.
func newerModelRelease(current, candidate string) bool {
	return parseModelReleaseEntry(candidate).supersedes(parseModelReleaseEntry(current))
}
