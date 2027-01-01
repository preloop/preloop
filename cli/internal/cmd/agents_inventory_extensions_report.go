package cmd

import (
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"slices"

	"github.com/preloop/preloop/cli/internal/api"
)

// The same safe DTO appears in candidates and evidence. The server verifies
// equality so a context cannot reconcile another candidate's extension list.
func addDiscoveryExtensions(report *discoveryReportRequest, salt, home string, deps inventoryProbeDependencies) error {
	id := make([]byte, 16)
	if _, err := rand.Read(id); err != nil {
		return errors.New("could not generate observation identity")
	}
	id[6] = (id[6] & 15) | 64
	id[8] = (id[8] & 63) | 128
	deps.ExtensionSalt = salt
	scan := collectAgentInventory(deps)
	ref := inventoryProfileRef(salt, report.WorkstationFingerprint, home)
	evidence := &inventoryReportEvidence{SchemaVersion: 5, ObservationID: fmt.Sprintf("%x-%x-%x-%x-%x", id[:4], id[4:6], id[6:8], id[8:10], id[10:]), CollectorVersion: report.CLIVersion, OSFamily: report.OS, DetectorVersion: inventoryDetectorVersion, SourceEnvironment: "unknown", StartedAt: scan.ObservedAt, EndedAt: deps.Now().UTC(), ScanScope: []string{"user_config"}, Completeness: "complete", Errors: []string{}, Profiles: []inventoryProfileResult{{ProfileRef: ref, Completeness: "complete"}}, Applications: []inventoryReportApplication{}}
	// Extension coverage follows the supported collectors, independently of
	// unrelated application/runtime probes and missing discovery candidates.
	evidence.ExtensionErrors = inventoryExtensionErrors(scan)
	evidence.ExtensionCompleteness = "complete"
	if len(evidence.ExtensionErrors) > 0 {
		evidence.ExtensionCompleteness = "partial"
	}
	reportedKinds := map[string]bool{}
	for _, candidate := range report.Candidates {
		reportedKinds[candidate.AgentKind] = true
	}
	for _, app := range scan.Apps {
		supported, ok := extensionAppByID(app.AppID)
		if !ok {
			continue
		}
		if app.Completeness != "complete" || (len(app.Extensions) > 0 && !reportedKinds[supported.kind]) {
			evidence.ExtensionCompleteness = "partial"
		}
	}
	apps := map[string]inventoryApp{}
	for _, app := range scan.Apps {
		for name, appID := range inventoryAppIDs {
			if appID == app.AppID {
				apps[managedAgentKindForAgent(name)] = app
				break
			}
		}
	}
	if len(report.Candidates) > 100 {
		report.Candidates = report.Candidates[:100]
		evidence.Completeness = "partial"
		evidence.ExtensionCompleteness = "partial"
		evidence.Errors = []string{"unavailable"}
	}
	for i := range report.Candidates {
		candidate := &report.Candidates[i]
		app, ok := apps[candidate.AgentKind]
		if !ok {
			app = inventoryApp{Extensions: []inventoryExtension{}, Completeness: "partial"}
		}
		candidate.Extensions = &app.Extensions
		policy := app.ClaudeOrgPolicy
		evidence.SchemaVersion = max(evidence.SchemaVersion, claudeOrgPolicySchema(policy), codexManagedPolicySchema(app.CodexManagedPolicy))
		evidence.Applications = append(evidence.Applications, inventoryReportApplication{CodexManagedPolicy: app.CodexManagedPolicy, ClaudeOrgPolicy: policy, AgentKind: candidate.AgentKind, ConfigPathHash: candidate.ConfigPathHash, ProfileRef: ref, Installed: "unknown", Configured: "unknown", Completeness: app.Completeness, KindCompleteness: app.KindCompleteness, Extensions: &app.Extensions})
		if app.Completeness != "complete" {
			evidence.Completeness = "partial"
			evidence.Errors = []string{"unavailable"}
			evidence.Profiles[0].Completeness = "partial"
			evidence.Profiles[0].ErrorCode = "probe_incomplete"
		}
	}
	appendCodexManagedConfigurationEvidence(evidence, salt, scan)
	report.Evidence = evidence
	return nil
}

type inventoryReportClient interface {
	Post(string, interface{}, interface{}) error
}

func postInventoryReport(client inventoryReportClient, report discoveryReportRequest, response *discoveryReportResponse) error {
	err := postReportWithRetry(client, report, response)
	if err != nil && report.ReplacesWorkstationID != "" && fieldRejected(err, "replaces_workstation_id") {
		// A server from before device reconciliation forbids the field.
		report.ReplacesWorkstationID = ""
		return postInventoryReport(client, report, response)
	}
	if err != nil && report.Device != nil && deviceRejected(err) {
		// A server from before device identification forbids the field;
		// retry once without it rather than losing the whole report.
		report.Device = nil
		err = postInventoryReport(client, report, response)
		if err == nil {
			response.DeviceOmitted = true
		}
		return err
	}
	if err == nil || report.Evidence == nil || report.Evidence.SchemaVersion < 3 {
		return inventoryReportError(err)
	}
	var apiErr *api.APIError
	if !errors.As(err, &apiErr) || apiErr.StatusCode != 422 {
		return inventoryReportError(err)
	}
	// Older evidence services required a candidate for machine settings. A
	// setting alone cannot establish installation. Keep the user inventory
	// and explicitly mark the omitted machine scope partial on the retry.
	var rejection struct {
		Detail string `json:"detail"`
	}
	if json.Unmarshal([]byte(apiErr.Body), &rejection) == nil && rejection.Detail == candidateMismatchReason {
		evidence := *report.Evidence
		evidence.Applications = slices.DeleteFunc(slices.Clone(evidence.Applications), func(app inventoryReportApplication) bool {
			return app.ConfigScope == "managed_config"
		})
		if len(evidence.Applications) < len(report.Evidence.Applications) {
			evidence.ScopeCompleteness = maps.Clone(evidence.ScopeCompleteness)
			evidence.Errors = slices.Clone(evidence.Errors)
			markManagedInventoryIncomplete(&evidence, "unavailable")
			report.Evidence = &evidence
			err := postInventoryReport(client, report, response)
			response.ManagedConfigOmitted = err == nil
			return inventoryReportError(err)
		}
	}
	var validation struct {
		Detail []struct {
			Loc   []any  `json:"loc"`
			Input any    `json:"input"`
			Type  string `json:"type"`
		} `json:"detail"`
	}
	if json.Unmarshal([]byte(apiErr.Body), &validation) != nil {
		return err
	}
	rejectedDiagnostics := false
	rejectedSchema := false
	rejectedReasons := false
	// A server from before per-kind reconciliation rejects kind_completeness.
	// The report stays valid without those claims, which only ever widened
	// what it removes.
	rejectedKindCompleteness := false
	// A server older than a kind refuses the whole report; resend without
	// the kinds it named so everything else is still recorded.
	rejectedKinds := map[string]bool{}
	for _, detail := range validation.Detail {
		if n := len(detail.Loc); detail.Type == "extra_forbidden" && n >= 2 && detail.Loc[n-2] == "details" && (detail.Loc[n-1] == "read_problem" || detail.Loc[n-1] == "skill_origin") {
			rejectedDiagnostics = true
		}
		if detail.Type == "extra_forbidden" && len(detail.Loc) > 0 && detail.Loc[len(detail.Loc)-1] == "kind_completeness" {
			rejectedKindCompleteness = true
		}
		if kind, ok := detail.Input.(string); ok && detail.Type == "literal_error" && (kind == "mcp_server" || kind == "subagent") && extensionKindLocation(detail.Loc) {
			rejectedKinds[kind] = true
		}
		if len(detail.Loc) == 3 && detail.Loc[0] == "body" && detail.Loc[1] == "evidence" && detail.Loc[2] == "extension_errors" && detail.Type == "extra_forbidden" {
			rejectedReasons = true
		}
		if len(detail.Loc) == 3 && detail.Loc[0] == "body" && detail.Loc[1] == "evidence" && detail.Loc[2] == "schema_version" && detail.Type == "literal_error" {
			rejectedSchema = true
		}
	}
	if rejectedDiagnostics {
		changed := false
		compatible, _ := projectReportExtensions(report, func(exts []inventoryExtension) []inventoryExtension {
			for i := range exts {
				if d := exts[i].Details; d != nil && (d.SkillOrigin != "" || d.ReadProblem != "") {
					copy := *d
					copy.SkillOrigin, copy.ReadProblem = "", ""
					exts[i].Details = &copy
					changed = true
				}
			}
			return exts
		})
		if changed {
			return postInventoryReport(client, compatible, response)
		}
	}
	if rejectedKindCompleteness {
		evidence := *report.Evidence
		evidence.Applications = slices.Clone(evidence.Applications)
		for i := range evidence.Applications {
			evidence.Applications[i].KindCompleteness = nil
		}
		report.Evidence = &evidence
		return postInventoryReport(client, report, response)
	}
	if !rejectedSchema && len(rejectedKinds) > 0 {
		dropped := map[string]int{}
		for _, candidate := range report.Candidates {
			if candidate.Extensions != nil {
				for _, ext := range *candidate.Extensions {
					if rejectedKinds[ext.Kind] {
						dropped[ext.Kind]++
					}
				}
			}
		}
		compatible, omitted := projectReportExtensions(report, func(exts []inventoryExtension) []inventoryExtension {
			return slices.DeleteFunc(exts, func(ext inventoryExtension) bool { return rejectedKinds[ext.Kind] })
		})
		if omitted > 0 {
			err := postInventoryReport(client, compatible, response)
			if err == nil {
				response.MCPServersOmitted += dropped["mcp_server"]
				response.SubagentsOmitted += dropped["subagent"]
			}
			return err
		}
	}
	if !rejectedSchema && rejectedReasons && len(report.Evidence.ExtensionErrors) > 0 {
		evidence := *report.Evidence
		evidence.ExtensionErrors = nil
		report.Evidence = &evidence
		return postInventoryReport(client, report, response)
	}
	if !rejectedSchema {
		return err
	}
	if report.Evidence.SchemaVersion == 8 {
		return postInventoryReport(client, withoutCodexManagedPolicy(report), response)
	}
	if report.Evidence.SchemaVersion == 7 {
		// A server from before org plugin status: keep the v6 policy summary.
		evidence := *report.Evidence
		evidence.Applications = slices.Clone(evidence.Applications)
		for i := range evidence.Applications {
			if policy := evidence.Applications[i].ClaudeOrgPolicy; policy != nil {
				downgraded := *policy
				downgraded.OrgPlugin = ""
				evidence.Applications[i].ClaudeOrgPolicy = &downgraded
			}
		}
		evidence.SchemaVersion = 6
		report.Evidence = &evidence
		return postInventoryReport(client, report, response)
	}
	if report.Evidence.SchemaVersion == 6 {
		report, _ = projectReportExtensions(report, func(exts []inventoryExtension) []inventoryExtension {
			for i := range exts {
				exts[i].LoadState = ""
			}
			return exts
		})
		for i := range report.Evidence.Applications {
			report.Evidence.Applications[i].ClaudeOrgPolicy = nil
		}
		report.Evidence.SchemaVersion = 5
		if err := postInventoryReport(client, report, response); err != nil {
			return err
		}
		response.OrgPolicyOmitted = true
		return nil
	}
	if report.Evidence.SchemaVersion == 5 {
		// A server from before decision metadata: keep the v4 details.
		report, _ = projectReportExtensions(report, func(exts []inventoryExtension) []inventoryExtension {
			for i := range exts {
				exts[i].Details = exts[i].Details.schema4()
			}
			return exts
		})
		report.Evidence.SchemaVersion = 4
		return postInventoryReport(client, report, response)
	}
	if report.Evidence.SchemaVersion == 4 {
		report, _ = projectReportExtensions(report, func(exts []inventoryExtension) []inventoryExtension {
			for i := range exts {
				exts[i].Details = nil
			}
			return exts
		})
		report.Evidence.SchemaVersion = 3
		response.DetailsOmitted = true
		return postInventoryReport(client, report, response)
	}
	// Rollback compatibility is one retry, only for a version rejection. Remove
	// every v3 field without changing the caller's evidence or offline output.
	report = downgradeInventoryReport(report)
	err = inventoryReportError(client.Post(discoveryReportPath, report, response))
	if err == nil {
		response.LegacyEvidence = true
	}
	return err
}

// deviceRejected reports a 422 whose validation errors include the
// top-level "device" field as forbidden.
func deviceRejected(err error) bool { return fieldRejected(err, "device") }

// fieldRejected reports whether a 422 names the top-level body field.
func fieldRejected(err error, field string) bool {
	var apiErr *api.APIError
	if !errors.As(err, &apiErr) || apiErr.StatusCode != 422 {
		return false
	}
	var validation struct {
		Detail []struct {
			Loc  []any  `json:"loc"`
			Type string `json:"type"`
		} `json:"detail"`
	}
	if json.Unmarshal([]byte(apiErr.Body), &validation) != nil {
		return false
	}
	for _, detail := range validation.Detail {
		if len(detail.Loc) >= 2 && detail.Loc[0] == "body" && detail.Loc[1] == field {
			return true
		}
	}
	return false
}

// inventoryReportError distinguishes a missing evidence service from a
// transient HTTP error. Keep the report intact instead of silently dropping it.
func inventoryReportError(err error) error {
	var apiErr *api.APIError
	if errors.As(err, &apiErr) && apiErr.StatusCode == 503 {
		var response struct {
			Detail string `json:"detail"`
		}
		if json.Unmarshal([]byte(apiErr.Body), &response) == nil && response.Detail == "Discovery evidence service unavailable" {
			return fmt.Errorf("this server cannot store discovery evidence; the report was not saved. Ask the administrator to enable discovery evidence support, or run without --report to keep discovery local")
		}
	}
	return err
}

const candidateMismatchReason = "Evidence application must match a reported candidate"

const legacyInventoryNotice = "Server accepted legacy inventory only; extension identifiers, hashes and managed configuration were not reported."

func downgradeInventoryReport(report discoveryReportRequest) discoveryReportRequest {
	report.Device = nil
	evidence := *report.Evidence
	evidence.SchemaVersion = 2
	evidence.ScopeCompleteness = nil
	evidence.ExtensionCompleteness = ""
	evidence.ExtensionErrors = nil
	evidence.Applications = append([]inventoryReportApplication{}, evidence.Applications...)
	report.Candidates = append([]discoveryReportCandidate{}, report.Candidates...)
	legacyApps := []inventoryReportApplication{}
	for _, app := range evidence.Applications {
		if app.ConfigScope == "managed_config" {
			continue
		}
		app.Extensions, app.Controls = nil, nil
		app.Completeness, app.ConfigScope = "", ""
		app.KindCompleteness = nil
		legacyApps = append(legacyApps, app)
	}
	evidence.Applications = legacyApps
	evidence.ScanScope = []string{}
	for _, scope := range report.Evidence.ScanScope {
		if scope != "managed_config" {
			evidence.ScanScope = append(evidence.ScanScope, scope)
		}
	}
	for i := range report.Candidates {
		report.Candidates[i].Extensions = nil
	}
	report.Evidence = &evidence
	evidence.DetectorVersion = "2"
	return report
}

// Preserve only fixed extension failure codes, never probe text or paths.
func inventoryExtensionErrors(scan inventoryEnvelope) []string {
	var codes []string
	seen := map[string]bool{}
	for _, probe := range scan.ProbeResults {
		if probe.Kind != "extensions" {
			continue
		}
		switch probe.ErrorCode {
		case "extension_file_limit", "extension_hook_unbound", "extension_limit", "extension_malformed", "extension_project_unscanned", "extension_symlink", "extension_unreadable", "extension_unsafe_path", "extension_unsupported_scope", "extension_unsupported_version":
			if !seen[probe.ErrorCode] {
				codes = append(codes, probe.ErrorCode)
				seen[probe.ErrorCode] = true
			}
		}
	}
	return codes
}

// extensionKindLocation recognizes only the two wire locations for extension kinds.
func extensionKindLocation(loc []any) bool {
	if len(loc) == 7 && loc[0] == "body" && loc[1] == "evidence" && loc[2] == "applications" {
		loc = loc[3:]
	} else if len(loc) == 6 && loc[0] == "body" && loc[1] == "candidates" {
		loc = loc[2:]
	} else {
		return false
	}
	return loc[1] == "extensions" && loc[3] == "kind"
}

// Project both sides of the candidate/evidence contract for an older server.
// An omitted kind makes that application's list insufficient to prove removals.
func projectReportExtensions(report discoveryReportRequest, project func([]inventoryExtension) []inventoryExtension) (discoveryReportRequest, int) {
	evidence := *report.Evidence
	evidence.Applications = slices.Clone(evidence.Applications)
	report.Candidates = slices.Clone(report.Candidates)
	apply := func(list **[]inventoryExtension) int {
		if *list == nil {
			return 0
		}
		original := **list
		projected := project(append([]inventoryExtension{}, original...))
		*list = &projected
		return len(original) - len(projected)
	}
	for i := range evidence.Applications {
		app := &evidence.Applications[i]
		if apply(&app.Extensions) > 0 && app.Completeness == "complete" {
			app.Completeness = "partial"
		}
	}
	omitted := 0
	for i := range report.Candidates {
		omitted += apply(&report.Candidates[i].Extensions)
	}
	if omitted > 0 {
		if evidence.Completeness == "complete" {
			evidence.Completeness = "partial"
		}
		if evidence.ExtensionCompleteness != "failed" {
			evidence.ExtensionCompleteness = "partial"
		}
		if evidence.ScopeCompleteness["user_config"] == "complete" {
			evidence.ScopeCompleteness = maps.Clone(evidence.ScopeCompleteness)
			evidence.ScopeCompleteness["user_config"] = "partial"
		}
	}
	report.Evidence = &evidence
	return report, omitted
}

// withoutCodexManagedPolicy projects schema 8 reports onto an older schema.
// Keep candidate and evidence lists identical and preserve Claude evidence.
func withoutCodexManagedPolicy(report discoveryReportRequest) discoveryReportRequest {
	evidence := *report.Evidence
	evidence.Applications = slices.Clone(evidence.Applications)
	evidence.SchemaVersion = 5
	type context struct{ kind, hash string }
	projected := map[context]*[]inventoryExtension{}
	evidence.Applications = slices.DeleteFunc(evidence.Applications, func(app inventoryReportApplication) bool {
		return app.AgentKind == "codex" && app.ConfigScope == "managed_config"
	})
	if !slices.ContainsFunc(evidence.Applications, func(app inventoryReportApplication) bool {
		return app.ConfigScope == "managed_config"
	}) {
		evidence.ScanScope = slices.DeleteFunc(slices.Clone(evidence.ScanScope), func(scope string) bool { return scope == "managed_config" })
		evidence.ScopeCompleteness = nil
	}
	for i := range evidence.Applications {
		app := &evidence.Applications[i]
		evidence.SchemaVersion = max(evidence.SchemaVersion, claudeOrgPolicySchema(app.ClaudeOrgPolicy))
		if app.CodexManagedPolicy == nil {
			continue
		}
		app.CodexManagedPolicy = nil
		if app.Extensions != nil {
			extensions := slices.DeleteFunc(slices.Clone(*app.Extensions), func(ext inventoryExtension) bool {
				return ext.Scope == "managed"
			})
			for j := range extensions {
				extensions[j].LoadState = ""
			}
			app.Extensions = &extensions
			projected[context{app.AgentKind, app.ConfigPathHash}] = app.Extensions
		}
	}
	report.Candidates = slices.Clone(report.Candidates)
	for i, candidate := range report.Candidates {
		if extensions, ok := projected[context{candidate.AgentKind, candidate.ConfigPathHash}]; ok {
			report.Candidates[i].Extensions = extensions
		}
	}
	report.Evidence = &evidence
	return report
}
