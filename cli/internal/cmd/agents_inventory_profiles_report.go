package cmd

import (
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
	"time"

	"github.com/preloop/preloop/cli/internal/config"
	"github.com/preloop/preloop/cli/internal/version"
)

// These narrow DTOs implement DiscoveryEvidence v2. No local path or parsed
// config value can enter this serializer.
type inventoryReportControl struct {
	Axis                  string `json:"axis"`
	Supported             string `json:"supported"`
	Configured            string `json:"configured"`
	ConfigurationEvidence string `json:"configuration_evidence"`
	Method                string `json:"method"`
}

type inventoryReportApplication struct {
	ClaudeOrgPolicy *claudeOrgPolicy `json:"claude_org_policy,omitempty"`
	// CodexManagedPolicy needs evidence schema 8; older servers get it stripped.
	CodexManagedPolicy *codexManagedPolicy      `json:"codex_managed_policy,omitempty"`
	AgentKind          string                   `json:"agent_kind"`
	ConfigPathHash     string                   `json:"config_path_hash"`
	ProfileRef         string                   `json:"profile_ref,omitempty"`
	Installed          string                   `json:"installed"`
	Configured         string                   `json:"configured"`
	ConfigScope        string                   `json:"config_scope,omitempty"`
	Controls           []inventoryReportControl `json:"controls,omitempty"`
	Extensions         *[]inventoryExtension    `json:"extensions,omitempty"`
	Completeness       string                   `json:"completeness,omitempty"`
	// KindCompleteness lets the server reconcile removals of one extension
	// kind when another kind's collection was partial.
	KindCompleteness map[string]string `json:"kind_completeness,omitempty"`
}
type inventoryReportEvidence struct {
	ExtensionErrors       []string                     `json:"extension_errors,omitempty"`
	ScopeCompleteness     map[string]string            `json:"scope_completeness,omitempty"`
	ExtensionCompleteness string                       `json:"extension_completeness,omitempty"`
	SchemaVersion         int                          `json:"schema_version"`
	ObservationID         string                       `json:"observation_id"`
	CollectorVersion      string                       `json:"collector_version,omitempty"`
	OSFamily              string                       `json:"os_family"`
	DetectorVersion       string                       `json:"detector_version"`
	SourceEnvironment     string                       `json:"source_environment"`
	StartedAt             time.Time                    `json:"started_at"`
	EndedAt               time.Time                    `json:"ended_at"`
	ScanScope             []string                     `json:"scan_scope"`
	Completeness          string                       `json:"completeness"`
	Errors                []string                     `json:"errors"`
	Profiles              []inventoryProfileResult     `json:"profiles"`
	Applications          []inventoryReportApplication `json:"applications"`
}

func buildAllUsersReport(salt, machineID, observationID string, scan inventoryEnvelope, ended time.Time) discoveryReportRequest {
	report := discoveryReportRequest{WorkstationFingerprint: workstationFingerprint(salt, machineID), OS: discoveryOSFamily(), Device: collectDiscoveryDevice(), Candidates: []discoveryReportCandidate{}}
	evidence := inventoryReportEvidence{SchemaVersion: 5, ObservationID: observationID, OSFamily: report.OS, DetectorVersion: inventoryDetectorVersion, SourceEnvironment: "unknown", StartedAt: scan.ObservedAt, EndedAt: ended, ScanScope: []string{"user_config"}, Completeness: scan.Completeness, Errors: []string{}, Profiles: scan.Profiles, Applications: []inventoryReportApplication{}}
	evidence.ExtensionErrors = inventoryExtensionErrors(scan)
	evidence.ExtensionCompleteness = "complete"
	if len(evidence.ExtensionErrors) > 0 {
		evidence.ExtensionCompleteness = "partial"
	}
	if scan.Scope.ErrorCode != "" || scan.Completeness == "failed" {
		evidence.ExtensionCompleteness = "partial"
	}
	for _, profile := range scan.Profiles {
		if profile.Completeness == "failed" {
			evidence.ExtensionCompleteness = "partial"
		}
	}
	for _, app := range scan.Apps {
		if app.Completeness != "complete" {
			evidence.ExtensionCompleteness = "partial"
		}
	}
	if discoveryVersionPattern.MatchString(version.Version) {
		report.CLIVersion = version.Version
		evidence.CollectorVersion = version.Version
	}
	if evidence.Completeness != "complete" {
		evidence.Errors = append(evidence.Errors, "unavailable")
	}
	for _, app := range scan.Apps {
		if app.Presence != "present" {
			continue
		}
		kind := ""
		for name, id := range inventoryAppIDs {
			if id == app.AppID {
				kind = managedAgentKindForAgent(name)
				break
			}
		}
		if !discoveryKindPattern.MatchString(kind) {
			continue
		}
		if len(evidence.Applications) == 100 {
			evidence.ExtensionCompleteness = "partial"
			evidence.Completeness = "partial"
			evidence.Errors = []string{"unavailable"}
			break
		}
		// Aggregate each app within one profile; do not imply enrollment or actual
		// runtime usage. The separate namespace prevents collisions with v1 paths.
		hash := hmacHex(salt, "preloop-profile-app:v2:"+app.ProfileRef+":"+app.AppID)

		policy := app.ClaudeOrgPolicy
		evidence.SchemaVersion = max(evidence.SchemaVersion, claudeOrgPolicySchema(policy), codexManagedPolicySchema(app.CodexManagedPolicy))
		evidence.Applications = append(evidence.Applications, inventoryReportApplication{CodexManagedPolicy: app.CodexManagedPolicy, ClaudeOrgPolicy: policy, Extensions: &app.Extensions, Completeness: app.Completeness, KindCompleteness: app.KindCompleteness, AgentKind: kind, ConfigPathHash: hash, ProfileRef: app.ProfileRef, Installed: "unknown", Configured: inventoryConfiguredState(app), Controls: inventoryReportControls(app.Controls)})
		report.Candidates = append(report.Candidates, discoveryReportCandidate{Extensions: &app.Extensions, AgentKind: kind, ConfigPathHash: hash, MCPServerCount: app.MCPCounts.Servers, Enrolled: app.enrolled})

	}
	report.Evidence = &evidence
	return report
}

func sendAllUsersInventory(w io.Writer, deviceRefs ...string) error {
	config.Select(FlagProfile, FlagAccount)
	client := authenticatedDiscoveryClient()
	if client == nil {
		return errors.New("discovery reporting requires a Preloop login or token")
	}
	if err := checkInstanceCompatibility(client.BaseURL()); err != nil {
		return err
	}
	settings, err := fetchDiscoverySettings(client)
	if err != nil {
		return err
	}
	salt, err := settings.saltForReporting()
	if err != nil {
		if errors.Is(err, errInventoryDisabled) {
			fmt.Fprintln(os.Stderr, inventoryDisabledNotice) //nolint:errcheck
			return runAllUsersInventory(w, false)
		}
		return err
	}
	deviceRef := ""
	if len(deviceRefs) > 0 {
		deviceRef = deviceRefs[0]
	}
	report, scan, err := collectDiscoveryInventoryReport(salt, deviceRef, client.BaseURL(), true)
	if err != nil {
		return err
	}
	response, _, err := sendInventoryReportWithContent(client, os.Stderr, report, salt, true, nil, nil)
	if inventoryDisabledByServer(err) {
		fmt.Fprintln(os.Stderr, inventoryDisabledNotice) //nolint:errcheck
	} else if err != nil {
		return fmt.Errorf("failed to send profile inventory: %w", err)
	}
	if response.LegacyEvidence {
		fmt.Fprintln(os.Stderr, legacyInventoryNotice)
	}
	// Emit only the safe inventory DTO, even with --verbose or --json.
	enc := json.NewEncoder(w)
	enc.SetIndent("", "  ")
	return enc.Encode(scan)
}

// collectDiscoveryInventoryReport is the read-only collector shared by manual
// profile reporting and scheduled runner reports. It never resolves credentials
// or invokes the onboarding command, even when confirmation is enabled.
func collectDiscoveryInventoryReport(salt, deviceRef, preloopURL string, allUsers bool, projects ...string) (discoveryReportRequest, inventoryEnvelope, error) {
	var machineID string
	var err error
	if allUsers {
		// An elevated all-users scan never writes state.
		machineID = strings.TrimSpace(deviceRef)
		if machineID == "" {
			if machineID, err = readInventoryMachineID(); err != nil {
				return discoveryReportRequest{}, inventoryEnvelope{}, errors.New("could not determine workstation identity without writing state; supply --device-ref")
			}
		}
	} else if machineID, err = deviceMachineID(deviceRef); err != nil {
		return discoveryReportRequest{}, inventoryEnvelope{}, errors.New("could not determine workstation identity: the Preloop config directory is not writable; supply --device-ref")
	}
	id := make([]byte, 16)
	if _, err = rand.Read(id); err != nil {
		return discoveryReportRequest{}, inventoryEnvelope{}, errors.New("could not generate observation identity")
	}
	id[6] = (id[6] & 15) | 64
	id[8] = (id[8] & 63) | 128
	observationID := fmt.Sprintf("%x-%x-%x-%x-%x", id[:4], id[4:6], id[6:8], id[8:10], id[10:])
	deps, err := discoveryInventoryProbes(projects)
	if err != nil {
		return discoveryReportRequest{}, inventoryEnvelope{}, err
	}
	deps.PreloopHost = codexPreloopHost(preloopURL)
	if deps.GOOS == "darwin" {
		if allUsers {
			deps.CodexOwnerLogin = lookupCodexOwnerLogin
		} else {
			deps.CodexLogin = codexCurrentLogin
		}
	}
	var scan inventoryEnvelope
	if allUsers {
		scan = collectAllUsersInventory(deps, inventoryProfiles, salt, workstationFingerprint(salt, machineID))
	} else {
		deps.ExtensionSalt = salt
		scan = collectAgentInventory(deps)
		home, homeErr := deps.Home()
		if homeErr != nil {
			return discoveryReportRequest{}, scan, errors.New("could not determine current profile")
		}
		ref := inventoryProfileRef(salt, workstationFingerprint(salt, machineID), home)
		scan.Profiles = []inventoryProfileResult{probedProfileResult(ref, scan.Completeness)}
		for i := range scan.Apps {
			scan.Apps[i].ProfileRef = ref
		}
	}
	report := buildAllUsersReport(salt, machineID, observationID, scan, inventoryProbes.Now().UTC())
	if !allUsers {
		home, _ := deps.Home()
		hashes := map[string]string{}
		for _, app := range scan.Apps {
			old := hmacHex(salt, "preloop-profile-app:v2:"+app.ProfileRef+":"+app.AppID)
			hashes[old] = configPathHash(salt, home, app.configPath)
		}
		for i := range report.Candidates {
			report.Candidates[i].ConfigPathHash = hashes[report.Candidates[i].ConfigPathHash]
		}
		for i := range report.Evidence.Applications {
			report.Evidence.Applications[i].ConfigPathHash = hashes[report.Evidence.Applications[i].ConfigPathHash]
		}
	}
	if allUsers {
		appendManagedConfigurationEvidence(&report, salt, inventoryProbes.GOOS, readManagedInventoryConfig)
	}
	appendCodexManagedConfigurationEvidence(report.Evidence, salt, scan)
	if !allUsers {
		report.ReplacesWorkstationID = replacedWorkstationID(machineID)
	}
	report.Evidence.EndedAt = inventoryProbes.Now().UTC()
	return report, scan, nil
}

func inventoryConfiguredState(app inventoryApp) string {
	if app.MCPCounts.Configs > 0 {
		return "true"
	}
	return "unknown"
}
