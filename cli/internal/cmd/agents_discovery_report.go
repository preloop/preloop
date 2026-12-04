package cmd

// Discovery reporting for manual commands and resident runners. Both use the
// same read-only collector and privacy controls. Workstation and profile
// identities are account-salted hashes; the inventory DTOs keep application
// configuration and credentials out of reports. The reporting guide documents
// the extension data classes and their opt-outs.
// MCP identifiers and hashes are extension metadata; server definitions are not
// uploaded. Redacted extension text follows in a separate, opt-out content pass.

import (
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"sync"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/config"
	"github.com/preloop/preloop/cli/internal/version"
)

const (
	discoveryReportEnv       = "PRELOOP_DISCOVERY_REPORT"
	discoverySaltPath        = api.RESTPrefix + "/agents/discovery-salt"
	discoveryReportPath      = api.RESTPrefix + "/agents/discovery-reports"
	workstationFingerprintNS = "preloop-workstation:v1:"
	configPathHashNS         = "preloop-config-path:v1:"
	workstationIDFileName    = "workstation-id"
)

var (
	discoveryKindPattern    = regexp.MustCompile(`^[a-z0-9][a-z0-9_\-]{0,63}$`)
	discoveryVersionPattern = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9.+_\-]{0,63}$`)
)

// readMachineID returns the OS machine identifier. A package variable so
// tests can pin it.
var readMachineID = defaultReadMachineID

type discoverySaltResponse struct {
	Salt                    string `json:"salt"`
	Algorithm               string `json:"algorithm"`
	RetentionDays           int    `json:"retention_days"`
	InventoryEnabled        *bool  `json:"inventory_enabled"`
	ExtensionContentEnabled *bool  `json:"extension_content_enabled"`
}

// deviceDisclosurePrefix names the device fields a report carries.
const deviceDisclosurePrefix = "device name, OS user, OS version, hardware model and serial number, "

const inventoryDisabledNotice = "Your organisation has turned off the extension inventory. Nothing was sent."

var errInventoryDisabled = errors.New(inventoryDisabledNotice)

func inventoryDisabledByServer(err error) bool {
	var apiErr *api.APIError
	var response struct {
		Detail struct {
			Code string `json:"code"`
		} `json:"detail"`
	}
	return errors.As(err, &apiErr) && apiErr.StatusCode == http.StatusForbidden &&
		json.Unmarshal([]byte(apiErr.Body), &response) == nil && response.Detail.Code == "extension_inventory_disabled"
}

type discoveryReportCandidate struct {
	Extensions     *[]inventoryExtension `json:"extensions,omitempty"`
	AgentKind      string                `json:"agent_kind"`
	ConfigPathHash string                `json:"config_path_hash"`
	MCPServerCount int                   `json:"mcp_server_count"`
	Enrolled       bool                  `json:"enrolled"`
}

type discoveryReportRequest struct {
	WorkstationFingerprint string `json:"workstation_fingerprint"`
	// ReplacesWorkstationFingerprint names this machine's earlier identity
	// when a device reference took over, so the server merges the two.
	ReplacesWorkstationFingerprint string                     `json:"replaces_workstation_fingerprint,omitempty"`
	CLIVersion                     string                     `json:"cli_version,omitempty"`
	OS                             string                     `json:"os"`
	Device                         *discoveryReportDevice     `json:"device,omitempty"`
	Candidates                     []discoveryReportCandidate `json:"candidates"`
	Evidence                       *inventoryReportEvidence   `json:"evidence,omitempty"`
}

type discoveryReportResponse struct {
	OrgPolicyOmitted     bool `json:"-"`
	Received             int  `json:"received"`
	Created              int  `json:"created"`
	Updated              int  `json:"updated"`
	MCPServersOmitted    int  `json:"-"`
	SubagentsOmitted     int  `json:"-"`
	ManagedConfigOmitted bool `json:"-"`
	LegacyEvidence       bool `json:"-"`
	DetailsOmitted       bool `json:"-"`
	DeviceOmitted        bool `json:"-"`
}

// discoveryReportingRequested reports whether the user opted in, by flag or
// by environment variable.
func discoveryReportingRequested(flag bool) bool {
	if flag {
		return true
	}
	switch strings.ToLower(strings.TrimSpace(os.Getenv(discoveryReportEnv))) {
	case "1", "true", "yes", "on":
		return true
	}
	return false
}

func discoveryOSFamily() string {
	switch runtime.GOOS {
	case "darwin", "linux", "windows":
		return runtime.GOOS
	}
	return "other"
}

func hmacHex(salt, value string) string {
	mac := hmac.New(sha256.New, []byte(salt))
	mac.Write([]byte(value)) //nolint:errcheck // hash.Hash.Write never errors
	return hex.EncodeToString(mac.Sum(nil))
}

// workstationFingerprint keys the machine id with the account salt. The
// same machine and salt always give the same value; another account's salt
// gives an unrelated one, so fingerprints cannot be joined across accounts.
func workstationFingerprint(salt, machineID string) string {
	return hmacHex(salt, workstationFingerprintNS+strings.TrimSpace(machineID))
}

// homeRelativeConfigPath replaces the home directory prefix with "~" so the
// value that is hashed carries no user name. The hash is keyed, so even the
// relative path cannot be recovered by hashing guesses without the salt.
func homeRelativeConfigPath(home, path string) string {
	cleaned := filepath.ToSlash(filepath.Clean(path))
	if home != "" {
		homeSlash := filepath.ToSlash(filepath.Clean(home))
		if cleaned == homeSlash {
			return "~"
		}
		if strings.HasPrefix(cleaned, homeSlash+"/") {
			return "~" + strings.TrimPrefix(cleaned, homeSlash)
		}
	}
	return cleaned
}

func configPathHash(salt, home, path string) string {
	return hmacHex(salt, configPathHashNS+homeRelativeConfigPath(home, path))
}

// buildDiscoveryReport shapes the payload. It reads only the fields listed
// in the file comment; MCP definitions are counted, never copied.
func buildDiscoveryReport(salt, machineID, home string, agents []AgentConfig) discoveryReportRequest {
	report := discoveryReportRequest{
		WorkstationFingerprint: workstationFingerprint(salt, machineID),
		OS:                     discoveryOSFamily(),
		Device:                 collectDiscoveryDevice(),
		Candidates:             []discoveryReportCandidate{},
	}
	if discoveryVersionPattern.MatchString(version.Version) {
		report.CLIVersion = version.Version
	}
	for _, agent := range agents {
		kind := managedAgentKindForAgent(agent.Name)
		if !discoveryKindPattern.MatchString(kind) {
			continue
		}
		report.Candidates = append(report.Candidates, discoveryReportCandidate{
			AgentKind:      kind,
			ConfigPathHash: configPathHash(salt, home, agent.ConfigPath),
			MCPServerCount: discoveredMCPServerCount(agent),
			Enrolled:       agent.IsOnboarded,
		})
	}
	return report
}

func fetchDiscoverySettings(client *api.Client) (discoverySaltResponse, error) {
	var resp discoverySaltResponse
	if err := client.Get(discoverySaltPath, &resp); err != nil {
		return resp, fmt.Errorf("could not fetch the account discovery salt: %w", err)
	}
	return resp, nil
}

func fetchDiscoverySalt(client *api.Client) (string, error) {
	settings, err := fetchDiscoverySettings(client)
	if err != nil {
		return "", err
	}
	return settings.validatedSalt()
}

func (s discoverySaltResponse) saltForReporting() (string, error) {
	if s.InventoryEnabled != nil && !*s.InventoryEnabled {
		return "", errInventoryDisabled
	}
	return s.validatedSalt()
}

func (s discoverySaltResponse) validatedSalt() (string, error) {
	if len(strings.TrimSpace(s.Salt)) < 32 {
		return "", errors.New("server returned an unusable discovery salt")
	}
	return s.Salt, nil
}

// discoveryReportSummary counts what one report carried.
type discoveryReportSummary struct {
	Agents     int
	Extensions int
	// ContentUploaded is the number of extensions whose redacted text was
	// uploaded after the report.
	ContentUploaded int
	// ContentFailed is set when the upload of extension text did not
	// complete; the report itself was accepted.
	ContentFailed bool
}

// sendDiscoveryReport handles an explicit report from agents discover.
func sendDiscoveryReport(client *api.Client, w io.Writer, deviceRef string, projects ...string) error {
	prepared, err := prepareDiscoveryReport(client, deviceRef, false, projects...)
	if err == nil {
		_, err = prepared.send(client, w)
	}
	if errors.Is(err, errInventoryDisabled) {
		fmt.Fprintln(w, inventoryDisabledNotice) //nolint:errcheck
		return nil
	}
	return err
}

// preparedDiscoveryReport holds the same inventory that is shown at review
// and uploaded after confirmation. Onboarding also previews eligible text
// without consulting the server about any local hashes.
type preparedDiscoveryReport struct {
	report       discoveryReportRequest
	salt         string
	projects     []string
	preview      *contentCapture
	previewCount int
}

func prepareDiscoveryReport(client *api.Client, deviceRef string, review bool, projects ...string) (preparedDiscoveryReport, error) {
	var prepared preparedDiscoveryReport
	if client == nil {
		return prepared, errors.New("discovery reporting needs a Preloop login or token (PRELOOP_TOKEN); run 'preloop login' or pass --token")
	}
	settings, err := fetchDiscoverySettings(client)
	if err != nil {
		return prepared, err
	}
	salt, err := settings.saltForReporting()
	if err != nil {
		return prepared, err
	}
	report, _, err := collectDiscoveryInventoryReport(salt, deviceRef, false, projects...)
	if err != nil {
		return prepared, err
	}
	prepared = preparedDiscoveryReport{report: report, salt: salt, projects: projects}
	if review {
		// An empty preview prevents text uploads even if content collection
		// becomes enabled between the review and the send.
		prepared.preview = &contentCapture{}
		pairs := reportedContentPairs(report)
		disabled, _ := extensionContentDisabled()
		if !disabled && len(pairs) > 0 && (settings.ExtensionContentEnabled == nil || *settings.ExtensionContentEnabled) {
			if home, err := inventoryProbes.Home(); err == nil {
				prepared.preview = captureReportedExtensionContent(report, salt, home, projects, pairs, false)
				if prepared.preview.err == nil {
					items, _ := prepared.preview.itemsForUpload(pairs)
					for _, item := range items {
						if item.hasText() {
							prepared.previewCount++
						}
					}
				}
			}
		}
	}
	return prepared, nil
}

func (p preparedDiscoveryReport) summary() discoveryReportSummary {
	summary := discoveryReportSummary{Agents: len(p.report.Candidates)}
	for _, candidate := range p.report.Candidates {
		if candidate.Extensions != nil {
			summary.Extensions += len(*candidate.Extensions)
		}
	}
	return summary
}

func (p preparedDiscoveryReport) send(client *api.Client, w io.Writer) (discoveryReportSummary, error) {
	summary := p.summary()
	resp, content, err := sendInventoryReportWithContent(client, w, p.report, p.salt, false, p.projects, p.preview)
	if err != nil {
		if inventoryDisabledByServer(err) {
			return summary, errInventoryDisabled
		}
		return summary, fmt.Errorf("failed to send discovery report: %w", err)
	}
	summary.Extensions -= resp.MCPServersOmitted + resp.SubagentsOmitted
	disclosure := "inventory metadata, extension identifiers, descriptions and hashes"
	deps, _ := discoveryInventoryProbes(p.projects)
	if resp.DetailsOmitted || deps.NoExtensionDetails {
		disclosure = "inventory metadata, extension identifiers and hashes"
	}
	if resp.DetailsOmitted && !resp.LegacyEvidence {
		fmt.Fprintln(w, "Server accepted inventory without extension details; update the server to receive descriptions.")
	}
	if resp.LegacyEvidence {
		fmt.Fprintln(w, legacyInventoryNotice)
		disclosure = "inventory metadata"
	}
	if p.report.Device != nil && !resp.DeviceOmitted && !resp.LegacyEvidence {
		disclosure = deviceDisclosurePrefix + disclosure
	}
	summary.ContentUploaded = content.Uploaded
	summary.ContentFailed = content.Failed
	if content.Uploaded > 0 {
		fmt.Fprintf(w, "Reported %d agent(s) to Preloop (%d new). Sent %s, and the redacted text of %d extension(s) for review; credentials found in that text were replaced before upload.\n", resp.Received, resp.Created, disclosure, content.Uploaded) //nolint:errcheck
		return summary, nil
	}
	fmt.Fprintf(w, "Reported %d agent(s) to Preloop (%d new). Sent %s; no file bodies, hook arguments or credential files.\n", resp.Received, resp.Created, disclosure) //nolint:errcheck
	return summary, nil
}

var (
	discoveryLinkOnce sync.Once
	discoveryLinkSalt string
)

// discoveryLinkFields returns the salted workstation fingerprint and config
// path hash to attach to an enrollment validation, so a candidate reported
// from this workstation can be marked onboarded. Best effort: any failure
// (no permission for the salt, no machine id) yields nil and onboarding
// proceeds unchanged.
func discoveryLinkFields(client *api.Client, agent AgentConfig) map[string]string {
	if client == nil {
		return nil
	}
	discoveryLinkOnce.Do(func() {
		discoveryLinkSalt, _ = fetchDiscoverySalt(client)
	})
	if discoveryLinkSalt == "" {
		return nil
	}
	machineID, err := deviceMachineID("")
	if err != nil {
		return nil
	}
	home, _ := os.UserHomeDir()
	fields := map[string]string{
		"workstation_fingerprint": workstationFingerprint(discoveryLinkSalt, machineID),
		"config_path_hash":        configPathHash(discoveryLinkSalt, home, agent.ConfigPath),
		"os_family":               discoveryOSFamily(),
	}
	if discoveryVersionPattern.MatchString(version.Version) {
		fields["cli_version"] = version.Version
	}
	return fields
}

// defaultReadMachineID reads the platform machine id. When the platform
// gives none, it falls back to a random id persisted in the CLI config dir
// so the fingerprint stays stable across runs.
func defaultReadMachineID() (string, error) {
	return machineIDWithFallback(platformMachineID, true)
}

// Elevated inventory must not create state when the OS identity is missing.
// Reuse an existing fallback so it still correlates with runners and v1 reports.
var readInventoryMachineID = func() (string, error) {
	return machineIDWithFallback(platformMachineID, false)
}

func machineIDWithFallback(platform func() string, create bool) (string, error) {
	if id := platform(); id != "" {
		return id, nil
	}
	if create {
		return persistedWorkstationID()
	}
	dir, err := config.GetConfigDir()
	if err != nil {
		return "", err
	}
	root, err := os.OpenRoot(dir)
	if err != nil {
		return "", err
	}
	defer root.Close()
	file, err := openInventoryConfig(root, workstationIDFileName)
	if err != nil {
		return "", err
	}
	defer file.Close()
	data, err := io.ReadAll(io.LimitReader(file, 129))
	if err != nil {
		return "", err
	}
	id := strings.TrimSpace(string(data))
	if id == "" || len(data) > 128 {
		return "", errors.New("invalid workstation identity")
	}
	return id, nil
}

func parseIORegPlatformUUID(out string) string {
	for _, line := range strings.Split(out, "\n") {
		if !strings.Contains(line, "IOPlatformUUID") {
			continue
		}
		if _, value, ok := strings.Cut(line, "="); ok {
			return strings.Trim(strings.TrimSpace(value), `"`)
		}
	}
	return ""
}

func parseWindowsMachineGUID(out string) string {
	for _, line := range strings.Split(out, "\n") {
		fields := strings.Fields(line)
		if len(fields) >= 3 && strings.EqualFold(fields[0], "MachineGuid") {
			return fields[len(fields)-1]
		}
	}
	return ""
}

func persistedWorkstationID() (string, error) {
	dir, err := config.GetConfigDir()
	if err != nil {
		return "", err
	}
	path := filepath.Join(dir, workstationIDFileName)
	if data, err := os.ReadFile(path); err == nil {
		if id := strings.TrimSpace(string(data)); id != "" {
			return id, nil
		}
	}
	buf := make([]byte, 16)
	if _, err := rand.Read(buf); err != nil {
		return "", err
	}
	id := hex.EncodeToString(buf)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return "", err
	}
	if err := os.WriteFile(path, []byte(id+"\n"), 0o600); err != nil {
		return "", err
	}
	return id, nil
}
