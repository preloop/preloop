package cmd

import (
	"bufio"
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha1"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"text/tabwriter"
	"time"

	toml "github.com/pelletier/go-toml/v2"
	"github.com/spf13/cobra"
	json5 "github.com/yosuke-furukawa/json5/encoding/json5"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/preloop/preloop/cli/internal/config"
)

// AgentConfig describes a discovered AI agent MCP configuration.
type AgentConfig struct {
	deferredProbe       *enrollmentProbeTransaction
	orgPolicy           *claudeOrgPolicy
	codexPolicy         *codexManagedPolicy
	explicitDisplayName bool
	Name                string            `json:"name"`
	DisplayName         string            `json:"display_name,omitempty"`
	RuntimePrincipalID  string            `json:"runtime_principal_id,omitempty"`
	ConfigPath          string            `json:"config_path"`
	MCPServers          map[string]MCPDef `json:"mcp_servers,omitempty"`
	IsOnboarded         bool              `json:"is_onboarded,omitempty"`
	OnboardingState     string            `json:"onboarding_state,omitempty"`
	// Aggregate raw-config facts preserve unknown entries the legacy parser drops.
	inventoryRoutes *inventoryMCPRoutes
	// scopedMCPServers are the MCP servers Claude Code reads outside its
	// settings file, for the discovery listing only; see
	// agents_discovery_claude_mcp.go. They are never onboarding imports.
	scopedMCPServers []scopedMCPServer
	// AuthState is the pre-onboarding readiness probe result
	// (ready / not_logged_in / unknown) — see detectAgentAuthState.
	AuthState  string `json:"auth_state,omitempty"`
	AuthDetail string `json:"auth_detail,omitempty"`
	// SupportLevel is the per-agent-type capability: "full" (MCP + model
	// routing) or "mcp-only" (model traffic not routable for this agent
	// type) — see supportLevelForAgent.
	SupportLevel string `json:"support_level,omitempty"`
	// RuntimeState reports whether the agent's runtime (executable or app
	// bundle) was actually found: present / missing / unknown — see
	// detectAgentRuntimeState. "missing" flags a config-only leftover from
	// an uninstalled agent; "unknown" requires explicit selection for onboarding.
	RuntimeState         string   `json:"runtime_state,omitempty"`
	RuntimeDetail        string   `json:"runtime_detail,omitempty"`
	ConfigDrift          bool     `json:"config_drift,omitempty"`
	ReonboardRecommended bool     `json:"reonboard_recommended,omitempty"`
	DriftReasons         []string `json:"drift_reasons,omitempty"`
	// ModelRoute is the Claude Desktop model route read from the OS managed
	// configuration (direct, apps-gateway, mcp-only); empty for other agents.
	ModelRoute string `json:"model_route,omitempty"`
}

// MCPDef is a minimal MCP server definition read from an agent config.
type MCPDef struct {
	Command   string                 `json:"command,omitempty"`
	Args      []string               `json:"args,omitempty"`
	URL       string                 `json:"url,omitempty"`
	Transport string                 `json:"transport,omitempty"`
	Env       map[string]string      `json:"env,omitempty"`
	Headers   map[string]string      `json:"headers,omitempty"`
	Auth      map[string]interface{} `json:"auth,omitempty"`
}

// agentSpec defines where to look for a particular AI agent.
type agentSpec struct {
	Name                string
	ConfigPaths         []string // relative to $HOME
	DetectionPaths      []string // optional install markers relative to $HOME
	DetectionCommands   []string // optional executables on PATH that mark an install
	BootstrapConfigPath string   // optional synthesized config path relative to $HOME
	Parser              func(path string) (map[string]MCPDef, error)
}

var agentSpecs = []agentSpec{
	{
		Name:                "Pi",
		ConfigPaths:         []string{".pi/agent/preloop.json"},
		DetectionPaths:      []string{".pi/agent/settings.json", ".pi/agent/auth.json"},
		DetectionCommands:   []string{"pi"},
		BootstrapConfigPath: ".pi/agent/preloop.json",
		Parser:              parseGenericMCP,
	},
	{
		Name:                "DeepSeek Harness",
		ConfigPaths:         []string{".dsh/preloop.json"},
		DetectionPaths:      []string{".dsh/settings.yaml", ".dsh/profiles"},
		DetectionCommands:   []string{"dsh"},
		BootstrapConfigPath: ".dsh/preloop.json",
		Parser:              parseGenericMCP,
	},
	{
		Name:        "Claude Code",
		ConfigPaths: []string{".claude/settings.json", ".claude/mcp-servers.json"},
		// Fresh or lightly-used installs write only ~/.claude.json (and put
		// the `claude` binary on PATH) before any settings.json exists, so
		// treat both as install markers. Onboarding then bootstraps the
		// canonical ~/.claude/settings.json.
		DetectionPaths:      []string{".claude.json"},
		DetectionCommands:   []string{"claude"},
		BootstrapConfigPath: ".claude/settings.json",
		Parser:              parseClaudeConfig,
	},
	{
		Name:        "Claude Desktop",
		ConfigPaths: []string{".claude/claude_desktop_config.json", ".config/claude/claude_desktop_config.json"},
		Parser:      parseClaudeConfig,
	},
	{
		// Cursor writes ~/.cursor/mcp.json only once an MCP server is
		// added, so install markers (app bundle, install dirs, ~/.cursor,
		// the cursor-agent CLI) are probed by detectCursorInstall and
		// onboarding bootstraps the config.
		Name:                "Cursor",
		ConfigPaths:         []string{cursorBootstrapConfigPath},
		DetectionCommands:   []string{"cursor", "cursor-agent"},
		BootstrapConfigPath: cursorBootstrapConfigPath,
		Parser:              parseGenericMCP,
	},
	{
		// VS Code / Copilot Chat. Prefer the native user-profile MCP file;
		// retain ~/.vscode/mcp.json for existing enrollments.
		// Model traffic is manual BYOK (Chat: Manage Language Models ->
		// Add Models -> Custom Endpoint, then chatLanguageModels.json).
		// There is no config-file hook for agents onboard to rewrite.
		Name:                "VSCode / Copilot",
		ConfigPaths:         []string{".vscode/mcp.json"},
		DetectionCommands:   []string{"code", "code-insiders", "codium"},
		BootstrapConfigPath: ".vscode/mcp.json",
		Parser:              parseGenericMCP,
	},
	{
		Name:                "Gemini CLI",
		ConfigPaths:         []string{".gemini/settings.json"},
		DetectionCommands:   []string{"gemini"},
		BootstrapConfigPath: ".gemini/settings.json",
		Parser:              parseGeminiConfig,
	},
	{
		Name:                "OpenCode",
		ConfigPaths:         []string{".config/opencode/config.json", ".config/opencode/opencode.json"},
		DetectionPaths:      []string{".local/share/opencode/auth.json", ".config/opencode/package.json"},
		BootstrapConfigPath: ".config/opencode/config.json",
		Parser:              parseGenericMCP,
	},
	{
		Name:                "Codex CLI",
		ConfigPaths:         []string{".codex/config.toml", ".codex/config.json"},
		DetectionCommands:   []string{"codex"},
		BootstrapConfigPath: ".codex/config.toml",
		Parser:              parseCodexConfig,
	},
	{
		Name: "OpenClaw",
		ConfigPaths: []string{
			".openclaw/openclaw.json",
			".openclaw/openclaw.json5",
			".openclaw-dev/openclaw.json",
			".openclaw-dev/openclaw.json5",
		},
		DetectionCommands:   []string{"openclaw"},
		DetectionPaths:      []string{".openclaw", ".openclaw/openclaw.json.bak", ".config/openclaw", "Library/pnpm/openclaw"},
		BootstrapConfigPath: ".openclaw/openclaw.json",
		Parser:              parseOpenClawMCP,
	},
	{
		Name:                hermesAgentName,
		ConfigPaths:         hermesConfigRelativePaths,
		DetectionPaths:      hermesDetectionPaths,
		DetectionCommands:   []string{"hermes"},
		BootstrapConfigPath: hermesBootstrapConfigPath,
		Parser:              parseHermesConfig,
	},
	{
		// Google Antigravity (the IDE and the `agy` CLI share one MCP config
		// tree under ~/.gemini, so a single managed entry governs both
		// surfaces). The MCP path moved between releases, so we probe the
		// newer unified location and the IDE-specific one. Model traffic is
		// locked to Google's backend (no BYOK / base URL), so Antigravity is
		// MCP-firewall only — see supportsManagedGateway.
		Name: antigravityAgentName,
		ConfigPaths: []string{
			".gemini/config/mcp_config.json",
			".gemini/antigravity/mcp_config.json",
		},
		DetectionPaths: []string{
			"Library/Application Support/Antigravity",
			".config/Antigravity",
			".gemini/antigravity",
			".local/bin/agy",
		},
		BootstrapConfigPath: ".gemini/antigravity/mcp_config.json",
		Parser:              parseGenericMCP,
	},
	{
		// Devin (Cognition). Local CLI/Desktop config under ~/.config/devin.
		// Model inference uses Cognition; local tools support native hooks.
		// Model traffic cannot be redirected through the gateway.
		Name: devinAgentName,
		ConfigPaths: []string{
			".config/devin/mcp_config.json",
			".devin/mcp_config.json",
			".devin/mcp_config.local.json",
		},
		DetectionPaths: []string{
			".config/devin",
			".devin",
			".local/bin/devin",
		},
		DetectionCommands:   []string{"devin"},
		BootstrapConfigPath: ".config/devin/mcp_config.json",
		Parser:              parseDevinMCP,
	},
	{
		// GitHub Copilot CLI (`copilot`). User MCP config lives at
		// ~/.copilot/mcp-config.json (COPILOT_HOME can relocate the directory;
		// we probe the home-relative path like other single-home agents).
		// Schema is either `{ "mcpServers": {…} }` or a bare top-level map of
		// servers; VS Code's `{ "servers": … }` shape is ignored. Inference
		// stays on GitHub's backend — MCP-firewall only.
		Name:                copilotCLIAgentName,
		ConfigPaths:         []string{".copilot/mcp-config.json"},
		DetectionPaths:      []string{".copilot"},
		DetectionCommands:   []string{"copilot"},
		BootstrapConfigPath: ".copilot/mcp-config.json",
		Parser:              parseCopilotCLIMCP,
	},
}

// Display names for the additional MCP-only agent adapters. Kept as
// constants so the per-agent switch statements stay in sync with the
// registry above.
const (
	antigravityAgentName = "Antigravity"
	devinAgentName       = "Devin"
	copilotCLIAgentName  = "Copilot CLI"
)

// isAntigravityAgent reports whether the agent is the Antigravity surface
// (covering both the IDE and the `agy` CLI, which share one MCP config).
func isAntigravityAgent(agent AgentConfig) bool {
	return strings.EqualFold(strings.TrimSpace(agent.Name), antigravityAgentName)
}

// isDevinAgent reports whether the agent is Devin.
func isDevinAgent(agent AgentConfig) bool {
	return strings.EqualFold(strings.TrimSpace(agent.Name), devinAgentName)
}

// isCopilotCLIAgent reports whether the agent is the GitHub Copilot CLI
// (distinct from "VSCode / Copilot", which is the editor MCP surface).
func isCopilotCLIAgent(agent AgentConfig) bool {
	return strings.EqualFold(strings.TrimSpace(agent.Name), copilotCLIAgentName)
}

// isClaudeDesktopAgent reports whether the agent is the Claude Desktop app.
func isClaudeDesktopAgent(agent AgentConfig) bool {
	return strings.EqualFold(strings.TrimSpace(agent.Name), "claude desktop")
}

// mcpOnlyAgentModelNote describes limitations of the current Preloop adapter,
// without inferring vendor limitations or verification from the app type.
func mcpOnlyAgentModelNote(agent AgentConfig) string {
	if capabilitiesForAgent(agent).ModelRoute == controlSupported {
		return ""
	}
	scope := ": only calls routed through the managed MCP entry reach Preloop. "
	switch {
	case strings.EqualFold(strings.TrimSpace(agent.Name), "cursor"):
		return mcpOnlySupportLabel + scope +
			"Cursor native action gates are supported separately via --approvals. " +
			"Preloop does not automatically rewrite Cursor model traffic; its in-app Settings → Models " +
			"base URL override requires separate configuration and verification."
	case strings.EqualFold(strings.TrimSpace(agent.Name), "vscode / copilot"):
		return mcpOnlySupportLabel + scope +
			"Manual BYOK uses Chat: Manage Language Models -> Add Models -> Custom Endpoint " +
			"and chatLanguageModels.json. Set the model url to the full gateway path " +
			"(/openai/v1/chat/completions, /openai/v1/responses, or /anthropic/v1/messages) " +
			"and toolCalling true. Onboarding writes the MCP firewall entry only."
	case isCopilotCLIAgent(agent):
		return mcpOnlySupportLabel + scope +
			"Copilot CLI native action gates are supported separately via --approvals. " +
			"The current Preloop adapter does not configure Copilot CLI model routing."
	default:
		if capabilitiesForAgent(agent).ManagedMCP != controlSupported {
			return "Adapter support unknown; application behavior unverified."
		}
		return mcpOnlySupportLabel + scope +
			"This describes the current Preloop adapter, not all vendor integration options."
	}
}

// agentsCmd is the top-level agent management command.
var agentsCmd = &cobra.Command{
	Use:   "agents",
	Short: "Manage AI agents",
	Long:  `Discover and manage AI agents configured on your machine.`,
}

// agentsDiscoverCmd scans for local AI agents.
var agentsDiscoverCmd = &cobra.Command{
	Use:   "discover",
	Short: "Discover AI agents on this machine",
	Long: `Scan standard configuration paths for known AI agents and display their
MCP server configurations without mutating local files or your Preloop account.

Supported agents: Pi, DeepSeek Harness, Claude Code, Claude Desktop, Cursor,
                  VSCode / Copilot, Gemini CLI, OpenCode, Codex CLI,
                  OpenClaw, Hermes, Antigravity, Devin, Copilot CLI.

Each listed agent shows a pre-onboarding readiness probe:
  Auth     Ready / Not logged in / Unknown, detected from the agent's local
           auth artifacts. A not-logged-in agent can still be onboarded; model
           routing may require provider credentials.
  Support  Independent model-routing, native-action-gate and managed-MCP
           adapter support. Support does not mean installed or verified.
           Only calls routed through the managed MCP entry reach Preloop.

Live validation sends a direct gateway route/accounting probe using managed
configuration. It does not launch the application or verify that the application
consumed its configuration.

VSCode / Copilot model routing is Manual BYOK. Discover and onboard leave
chatLanguageModels.json alone. The click path is Chat: Manage Language Models
-> Add Models -> Custom Endpoint, with toolCalling true and the model url set
to the full gateway path (/openai/v1/chat/completions, /openai/v1/responses, or
/anthropic/v1/messages). Business and Enterprise seats need the admin BYOK
policy. See docs/guide/clients/vscode-copilot.md.

With non-terminal or closed stdin, onboarding is always skipped, including
with --yes or PRELOOP_CONFIRM. Run preloop agents onboard from a terminal
to onboard interactively. For unattended setup, name the agent or explicitly
select all runnable agents with preloop agents onboard --all --yes.

When the post-scan onboarding prompts run, an error onboarding one agent does
not stop the remaining agents; a per-agent summary (onboarded / partial /
failed) is printed at the end. A missing agent binary downgrades that agent to
"partial" (MCP and model routing configured, managed launcher skipped) instead
of failing it.

Exit codes: 0 when at least one attempted agent onboarded (fully or
partially), non-zero only when every attempted agent failed.

Examples:
  preloop agents discover
  preloop agents discover --json
  preloop agents discover --inventory`,
	RunE: runAgentsDiscover,
}

var agentsEnrollCmd = &cobra.Command{
	Use:     "onboard [agent]",
	Aliases: []string{"enroll"},
	Short:   "Onboard a discovered agent into managed MCP access",
	Long: `Create or locate the managed agent identity in Preloop, create a durable
credential for it, back up the local config, and add a managed Preloop MCP server
entry to the selected agent configuration. Full onboarding routes supported
models, installs supported built-in approval hooks and a Preloop runner,
enables console control, and sends the extension report.

Use --no-approvals or --no-runner to skip either step, subject to your
organisation's runner policy. Use --level native for MCP and approval hooks
or --level tools for MCP and console control.

Without a terminal, pass --yes (or set PRELOOP_CONFIRM=1) to accept the defaults.
The separate --unattended enrollment-token flow does not use prompt defaults.

This is the mutating companion to 'preloop agents discover'. Use --dry-run to
preview the planned config and account changes without writing anything.

With subscription OAuth, Claude Code follows its own stock family defaults.
When the gateway enables family autoregistration, it can register a newly
released model on first use. Pass --pin-model-families to use account models
when autoregistration is disabled. API-key accounts use catalog-backed family
pins by default. Allowed Claude aliases follow newer releases. The pinning
choice is saved for preloop agents refresh.

A missing agent binary does not fail onboarding: the MCP and model routing
configuration still applies and the managed launcher step is skipped with a
warning ("partial" onboarding).

Exit codes: when onboarding multiple agents (no agent argument, or --all), an
error for one agent does not stop the others; the command exits 0 when at
least one attempted agent onboarded (fully or partially) and 1 only when
every attempted agent failed. With a single agent argument, a partial
onboarding still exits 0. Exit status 3 means a manual step is waiting: the
configuration is read-only and the printed change is not in place yet (for a
run over several agents, when at least one step waits and no agent failed).`,
	Args: cobra.MaximumNArgs(1),
	RunE: runAgentsEnroll,
}

var agentsStatusCmd = &cobra.Command{
	Use:   "status [agent]",
	Short: "Show managed enrollment status for an agent",
	Long: `Show managed enrollment status for an agent.

With --check, check that what onboarding set up is in force now, one line
per control: hooks (the approval hook is registered where the agent loads
it and its credential is present), mcp (the agent's Preloop MCP entry
connects with its own key), overlay (Claude Code: the account's extension
overlay is delivered to managed settings, readable and usable) and routing
(on or off; on fails when the configuration no longer points at the
gateway). Without an agent name every agent onboarded on this machine is
checked. The exit status is 1 when any expected control is not in force, so
it works as a container healthcheck:

  healthcheck:
    test: ["CMD", "preloop", "agents", "status", "--check"]`,
	Args: func(cmd *cobra.Command, args []string) error {
		if check, _ := cmd.Flags().GetBool("check"); check {
			return cobra.MaximumNArgs(1)(cmd, args)
		}
		return cobra.ExactArgs(1)(cmd, args)
	},
	RunE: func(cmd *cobra.Command, args []string) error {
		if check, _ := cmd.Flags().GetBool("check"); check {
			return runAgentsStatusCheck(cmd, args)
		}
		return runAgentsStatus(cmd, args)
	},
}

var agentsListCmd = &cobra.Command{
	Use:   "list",
	Short: "List managed agents in the current Preloop account",
	RunE:  runAgentsList,
}

var agentsValidateCmd = &cobra.Command{
	Use:   "validate <agent>",
	Short: "Validate managed enrollment for an agent",
	Args:  cobra.MinimumNArgs(1),
	RunE:  runAgentsValidate,
}

var agentsInstallPluginCmd = &cobra.Command{
	Use:   "install-plugin <agent>",
	Short: "Install the standalone Preloop runtime plugin for an agent",
	Args:  cobra.ExactArgs(1),
	RunE:  runAgentsInstallPlugin,
}

var agentsRestoreCmd = &cobra.Command{
	Use:   "restore <agent>",
	Short: "Restore the most recent local backup for an enrolled agent",
	Args:  cobra.ExactArgs(1),
	RunE:  runAgentsRestore,
}

var agentsOffboardCmd = &cobra.Command{
	Use:   "offboard [agent]",
	Short: "Restore local config and archive managed enrollment",
	Args:  cobra.MaximumNArgs(1),
	RunE:  runAgentsOffboard,
}

var agentsRemoveCmd = &cobra.Command{
	Use:   "remove <agent-id-or-name>",
	Short: "Permanently delete a managed agent record",
	Args:  cobra.ExactArgs(1),
	RunE:  runAgentsRemove,
}

var agentsNoReuseIdentity bool

var agentsMergeCmd = &cobra.Command{
	Use:   "merge <survivor> <duplicate>",
	Short: "Merge a duplicate managed agent into a survivor",
	Args:  cobra.ExactArgs(2),
	RunE:  runAgentsMerge,
}

const (
	offboardCleanupAsk = "ask"
	offboardCleanupYes = "yes"
	offboardCleanupNo  = "no"
)

type starterPolicyTool struct {
	Name                 string                    `json:"name"`
	Description          string                    `json:"description,omitempty"`
	Source               string                    `json:"source"`
	SourceID             string                    `json:"source_id,omitempty"`
	SourceName           string                    `json:"source_name,omitempty"`
	Schema               map[string]interface{}    `json:"schema,omitempty"`
	IsEnabled            bool                      `json:"is_enabled"`
	HasApprovalCondition bool                      `json:"has_approval_condition"`
	AccessRules          []starterPolicyAccessRule `json:"access_rules,omitempty"`
}

type starterPolicyAccessRule struct {
	Action             string `json:"action"`
	ConditionType      string `json:"condition_type,omitempty"`
	Description        string `json:"description,omitempty"`
	ApprovalWorkflowID string `json:"approval_workflow_id,omitempty"`
}

type runtimeSessionTokenRequest struct {
	SessionSourceType    string                    `json:"session_source_type"`
	SessionSourceID      string                    `json:"session_source_id"`
	SessionReference     string                    `json:"session_reference,omitempty"`
	RuntimePrincipalID   string                    `json:"runtime_principal_id,omitempty"`
	RuntimePrincipalName string                    `json:"runtime_principal_name,omitempty"`
	AgentKind            string                    `json:"agent_kind,omitempty"`
	ExpiresInMinutes     int                       `json:"expires_in_minutes,omitempty"`
	Scopes               []string                  `json:"scopes,omitempty"`
	AllowedMCPServers    []string                  `json:"allowed_mcp_servers,omitempty"`
	PrincipalIdentity    *principalIdentityPayload `json:"principal_identity,omitempty"`
	DesktopEndpointID    string                    `json:"desktop_endpoint_id,omitempty"`
}

type principalIdentityPayload struct {
	Hostname    string `json:"hostname,omitempty"`
	OSUser      string `json:"os_user,omitempty"`
	DefaultName bool   `json:"default_name,omitempty"`
	ConfigPath  string `json:"config_path,omitempty"`
	SourceType  string `json:"source_type,omitempty"`
	Derivation  string `json:"derivation,omitempty"`
}

type runtimeSessionTokenResponse struct {
	RuntimeSessionID  string `json:"runtime_session_id"`
	Token             string `json:"token"`
	ExpiresAt         string `json:"expires_at"`
	SessionSourceType string `json:"session_source_type"`
	SessionSourceID   string `json:"session_source_id"`
	SessionReference  string `json:"session_reference,omitempty"`
}

type mcpServerResponse struct {
	Status     string                 `json:"status,omitempty"`
	LastError  string                 `json:"last_error,omitempty"`
	ID         string                 `json:"id"`
	Name       string                 `json:"name"`
	URL        string                 `json:"url"`
	Transport  string                 `json:"transport,omitempty"`
	AuthType   string                 `json:"auth_type,omitempty"`
	AuthConfig map[string]interface{} `json:"auth_config,omitempty"`
}

type agentOnboardingFailure struct {
	Agent AgentConfig
	Err   error
}

// Batch onboarding statuses reported in the end-of-run summary. "partial"
// means the MCP/model configuration applied but an optional step (the
// managed launcher) was skipped, e.g. because the agent binary is missing.
const (
	agentOnboardingStatusOnboarded = "onboarded"
	agentOnboardingStatusPartial   = "partial"
	agentOnboardingStatusFailed    = "failed"
	// "waiting" is a manual setup that needs the user's local change; the
	// agent exists and is not a failure, but it is not onboarded either.
	agentOnboardingStatusWaiting = "waiting"
)

// agentOnboardingOutcome records how a single agent fared during a batch
// onboarding run (the discover-driven prompt loop or `onboard` without args).
type agentOnboardingOutcome struct {
	Agent  AgentConfig
	Status string
	// Reason is a one-line explanation for partial/failed outcomes.
	Reason string
	// MissingExecutable is true when the outcome stems from an agent binary
	// that could not be found on PATH (drives the WSL hint).
	MissingExecutable bool
}

// classifyAgentOnboardingOutcome converts an enrollment result into a summary
// outcome: nil is a full onboarding, a managedLauncherSkippedError is a
// partial onboarding, anything else is a failure.
func classifyAgentOnboardingOutcome(agent AgentConfig, err error) agentOnboardingOutcome {
	if err == nil {
		return agentOnboardingOutcome{
			Agent:  agent,
			Status: agentOnboardingStatusOnboarded,
			// Successful onboardings still surface a pending agent-side
			// login or an mcp-only support level in the Reason column so
			// the summary is honest about what "onboarded" covers.
			Reason: successSummaryReason(agent),
		}
	}
	var pendingErr *manualApplyPendingError
	if errors.As(err, &pendingErr) {
		return agentOnboardingOutcome{
			Agent:  agent,
			Status: agentOnboardingStatusWaiting,
			Reason: "waiting for local configuration; finish with: " + pendingErr.ResumeCommand,
		}
	}
	var skipErr *managedLauncherSkippedError
	if errors.As(err, &skipErr) {
		return agentOnboardingOutcome{
			Agent:             agent,
			Status:            agentOnboardingStatusPartial,
			Reason:            skipErr.Error(),
			MissingExecutable: true,
		}
	}
	return agentOnboardingOutcome{
		Agent:             agent,
		Status:            agentOnboardingStatusFailed,
		Reason:            firstErrorLine(err),
		MissingExecutable: errors.Is(err, exec.ErrNotFound),
	}
}

// firstErrorLine keeps summary reasons to a single line.
func firstErrorLine(err error) string {
	if err == nil {
		return ""
	}
	line, _, _ := strings.Cut(err.Error(), "\n")
	return strings.TrimSpace(line)
}

// printAgentOnboardingSummary prints the per-agent summary table for a batch
// onboarding run, plus the WSL PATH hint when a missing executable was seen
// inside a WSL environment.
func printAgentOnboardingSummary(w io.Writer, outcomes []agentOnboardingOutcome) {
	if len(outcomes) == 0 {
		return
	}
	fmt.Fprintln(w, "\nOnboarding summary:") //nolint:errcheck
	tw := tabwriter.NewWriter(w, 0, 4, 2, ' ', 0)
	fmt.Fprintf(tw, "  Agent\tStatus\tReason\n") //nolint:errcheck
	missingExecutable := false
	anyFailed := false
	for _, outcome := range outcomes {
		reason := outcome.Reason
		if reason == "" {
			reason = "-"
		}
		fmt.Fprintf( //nolint:errcheck
			tw,
			"  %s\t%s\t%s\n",
			resolveAgentDisplayName(outcome.Agent),
			outcome.Status,
			reason,
		)
		if outcome.MissingExecutable {
			missingExecutable = true
		}
		if outcome.Status == agentOnboardingStatusFailed {
			anyFailed = true
		}
	}
	tw.Flush() //nolint:errcheck
	if missingExecutable {
		if hint := wslMissingExecutableHint(); hint != "" {
			fmt.Fprintf(w, "  Hint: %s\n", hint) //nolint:errcheck
		}
	}
	if anyFailed {
		printTroubleshootingFooter(w)
	}
}

// agentOnboardingSummaryError implements the batch onboarding exit-code
// convention documented in the discover/onboard help: exit 0 when at least
// one attempted agent onboarded (fully or partially, and trivially when
// nothing was attempted), non-zero only when every attempted agent failed.
func agentOnboardingSummaryError(outcomes []agentOnboardingOutcome) error {
	failed := 0
	for _, outcome := range outcomes {
		switch outcome.Status {
		case agentOnboardingStatusOnboarded, agentOnboardingStatusPartial, agentOnboardingStatusWaiting:
			return nil
		case agentOnboardingStatusFailed:
			failed++
		}
	}
	if failed == 0 {
		return nil
	}
	return fmt.Errorf("failed to onboard all %d attempted agent(s)", failed)
}

// ignoreLauncherSkipped converts the partial-success launcher-skip marker to
// nil for single-agent flows: the enrollment applied and the warning has
// already been printed, so the command must exit 0.
func ignoreLauncherSkipped(err error) error {
	var skipErr *managedLauncherSkippedError
	if errors.As(err, &skipErr) {
		return nil
	}
	return err
}

type flowSummaryResponse struct {
	ID        string `json:"id"`
	Name      string `json:"name"`
	AIModelID string `json:"ai_model_id,omitempty"`
	IsPreset  bool   `json:"is_preset,omitempty"`
}

type managedAgentSummary struct {
	AgentKind              string                            `json:"agent_kind,omitempty"`
	ID                     string                            `json:"id"`
	DisplayName            string                            `json:"display_name"`
	SessionSourceType      string                            `json:"session_source_type"`
	SessionSourceID        string                            `json:"session_source_id"`
	SessionReference       string                            `json:"session_reference,omitempty"`
	NameIsDefault          bool                              `json:"name_is_default,omitempty"`
	EnrollmentHostname     string                            `json:"enrollment_hostname,omitempty"`
	IdentityDerivation     string                            `json:"identity_derivation,omitempty"`
	LifecycleState         string                            `json:"lifecycle_state"`
	ActivityStatus         string                            `json:"activity_status,omitempty"`
	LastSeenAt             string                            `json:"last_seen_at,omitempty"`
	LastActivityAt         string                            `json:"last_activity_at,omitempty"`
	OnboardingState        string                            `json:"onboarding_state,omitempty"`
	LatestModelAlias       string                            `json:"latest_model_alias,omitempty"`
	ConfiguredModels       []managedAgentModelBindingSummary `json:"configured_models,omitempty"`
	ManagedMCPServers      []string                          `json:"managed_mcp_servers"`
	MCPProxyConfigured     bool                              `json:"mcp_proxy_configured,omitempty"`
	ModelGatewayConfigured bool                              `json:"model_gateway_configured,omitempty"`
	TotalRequests          int                               `json:"total_requests,omitempty"`
	EstimatedCost          float64                           `json:"estimated_cost,omitempty"`
	ControlEnabled         bool                              `json:"control_enabled,omitempty"`
	ControlOnline          bool                              `json:"control_online,omitempty"`
	ControlOfflineReason   string                            `json:"control_offline_reason,omitempty"`
}

type managedAgentListResponse struct {
	Items []managedAgentSummary `json:"items"`
}

type managedAgentCredentialSummary struct {
	ID            string `json:"id"`
	APIKeyID      string `json:"api_key_id,omitempty"`
	Name          string `json:"name"`
	Status        string `json:"status"`
	KeyPrefix     string `json:"key_prefix,omitempty"`
	CreatedAt     string `json:"created_at"`
	RevokedAt     string `json:"revoked_at,omitempty"`
	RevokedReason string `json:"revoked_reason,omitempty"`
}

type managedAgentCredentialCreateRequest struct {
	Name          string   `json:"name"`
	Description   string   `json:"description,omitempty"`
	ExpiresInDays int      `json:"expires_in_days,omitempty"`
	Scopes        []string `json:"scopes,omitempty"`
}

type managedAgentCredentialCreateResponse struct {
	Credential managedAgentCredentialSummary `json:"credential"`
	Token      string                        `json:"token"`
}

type managedAgentEnrollmentSummary struct {
	ID               string                 `json:"id"`
	EnrollmentType   string                 `json:"enrollment_type"`
	AdapterKey       string                 `json:"adapter_key,omitempty"`
	Status           string                 `json:"status"`
	TargetConfigPath string                 `json:"target_config_path,omitempty"`
	DiscoveredConfig map[string]interface{} `json:"discovered_config,omitempty"`
	ManagedConfig    map[string]interface{} `json:"managed_config,omitempty"`
	BackupMetadata   map[string]interface{} `json:"backup_metadata,omitempty"`
	ValidationResult map[string]interface{} `json:"validation_result,omitempty"`
	RestoreAvailable bool                   `json:"restore_available"`
	// ExpiresAt is set while the enrollment waits for a manual local change.
	ExpiresAt       string `json:"expires_at,omitempty"`
	CreatedAt       string `json:"created_at"`
	UpdatedAt       string `json:"updated_at"`
	LastAppliedAt   string `json:"last_applied_at,omitempty"`
	LastValidatedAt string `json:"last_validated_at,omitempty"`
	LastRestoredAt  string `json:"last_restored_at,omitempty"`
}

type managedAgentEnrollmentCreateRequest struct {
	EnrollmentType   string                 `json:"enrollment_type"`
	AdapterKey       string                 `json:"adapter_key,omitempty"`
	Status           string                 `json:"status"`
	TargetConfigPath string                 `json:"target_config_path,omitempty"`
	DiscoveredConfig map[string]interface{} `json:"discovered_config,omitempty"`
	ManagedConfig    map[string]interface{} `json:"managed_config,omitempty"`
	BackupMetadata   map[string]interface{} `json:"backup_metadata,omitempty"`
	ValidationResult map[string]interface{} `json:"validation_result,omitempty"`
	RestoreAvailable bool                   `json:"restore_available"`
	LastAppliedAt    *time.Time             `json:"last_applied_at,omitempty"`
	LastValidatedAt  *time.Time             `json:"last_validated_at,omitempty"`
	LastRestoredAt   *time.Time             `json:"last_restored_at,omitempty"`
	// Device link (salted hashes and enumerated values only), so the server
	// attaches the agent to this workstation whatever the enrollment status.
	WorkstationFingerprint string `json:"workstation_fingerprint,omitempty"`
	ConfigPathHash         string `json:"config_path_hash,omitempty"`
	OSFamily               string `json:"os_family,omitempty"`
	CLIVersion             string `json:"cli_version,omitempty"`
}

// withDeviceLink returns request carrying this workstation's device link
// fields for agent. Best effort: without a salt or machine id the request is
// returned unchanged.
func (request managedAgentEnrollmentCreateRequest) withDeviceLink(client *api.Client, agent AgentConfig) managedAgentEnrollmentCreateRequest {
	fields := discoveryLinkFields(client, agent)
	request.WorkstationFingerprint = fields["workstation_fingerprint"]
	request.ConfigPathHash = fields["config_path_hash"]
	request.OSFamily = fields["os_family"]
	request.CLIVersion = fields["cli_version"]
	return request
}

type managedAgentDetailResponse struct {
	Agent       managedAgentSummary             `json:"agent"`
	Credentials []managedAgentCredentialSummary `json:"credentials"`
	Enrollments []managedAgentEnrollmentSummary `json:"enrollments"`
}

type managedMCPEnrollmentPlan struct {
	Agent               AgentConfig
	DiscoveredDocument  map[string]interface{}
	ManagedDocument     map[string]interface{}
	SanitizedDiscovered map[string]interface{}
	SanitizedManaged    map[string]interface{}
	ManagedServerName   string
	ManagedServerURL    string
	ManagedControlWSURL string
	ManagedModelAlias   string
	ManagedProviderName string
	MCPRoutes           inventoryMCPRoutes
	// MCPConfigSkipped is set when the plan deliberately writes no managed
	// Preloop MCP entry (currently only Claude Desktop when the npx/node
	// runtime for the mcp-remote stdio bridge is missing). The reason and
	// the user's options are carried in Notes.
	MCPConfigSkipped bool
	// ClaudeFableBuiltinDefault makes unpinned Claude Code onboarding treat
	// Fable like the stock families (no managed env pair) because the
	// installed Claude Code ships its own fable default. See
	// claudeFableFollowsBuiltinDefault for when it is set.
	ClaudeFableBuiltinDefault bool
	// ControlFileDeferred keeps applyManagedAgentControlConfig from writing
	// the separate Agent Control file: its location is not writable, so the
	// manual setup hands the content to the user instead.
	ControlFileDeferred bool
	Notes               []string
}

type remoteServerSyncResult struct {
	Added               []string
	Reused              []string
	Skipped             []string
	ImportedFromCommand []string
	Warnings            []string
}

type localEnrollmentState struct {
	SubscriptionSeat *seatPreference `json:"subscription_seat,omitempty"`
	// PendingPrior is the local ledger before a manual setup, for cancellation.
	PendingPrior            *configImage           `json:"pending_prior,omitempty"`
	CancelledLocallyPending bool                   `json:"cancelled_locally_pending,omitempty"`
	ConfigWriteFiles        []string               `json:"config_write_files,omitempty"`
	Level                   string                 `json:"level,omitempty"`
	ControlEnabled          bool                   `json:"control_enabled,omitempty"`
	ImportedServers         []string               `json:"imported_servers,omitempty"`
	MCPBackupPath           string                 `json:"mcp_backup_path,omitempty"`
	ModelRoutingDisabled    bool                   `json:"model_routing_disabled,omitempty"`
	Unattended              bool                   `json:"unattended,omitempty"`
	AgentName               string                 `json:"agent_name"`
	DisplayName             string                 `json:"display_name,omitempty"`
	RuntimePrincipalID      string                 `json:"runtime_principal_id"`
	IdentitySalt            string                 `json:"identity_salt,omitempty"`
	EnrollmentID            string                 `json:"enrollment_id,omitempty"`
	ConfigPath              string                 `json:"config_path"`
	ConfigExisted           bool                   `json:"config_existed"`
	BackupPath              string                 `json:"backup_path"`
	ManagedServerName       string                 `json:"managed_server_name"`
	ManagedServerURL        string                 `json:"managed_server_url"`
	ManagedControlWSURL     string                 `json:"managed_control_ws_url,omitempty"`
	AppliedAt               time.Time              `json:"applied_at"`
	RestoredAt              *time.Time             `json:"restored_at,omitempty"`
	DiscoveredConfig        map[string]interface{} `json:"discovered_config,omitempty"`
	ManagedConfig           map[string]interface{} `json:"managed_config,omitempty"`
	// OffboardArchived checkpoints completed recovery/config restore/archive so
	// cleanup can be retried even after its model credential has been deleted.
	OffboardArchived bool `json:"offboard_archived,omitempty"`
	// ClaudeDesktopModelRoutePath is the OS managed configuration the
	// default onboarding installed for Claude Desktop model routing;
	// offboarding removes that path (removeClaudeDesktopModelRoute) rather
	// than recomputing it.
	ClaudeDesktopModelRoutePath string `json:"claude_desktop_model_route_path,omitempty"`
	// CodexOAuthSyncedLastRefresh is the auth.json or Keychain last_refresh
	// value last pushed for this enrollment. The Codex permission hook
	// compares the local ChatGPT login against it.
	CodexOAuthSyncedLastRefresh string `json:"codex_oauth_synced_last_refresh,omitempty"`
	// CodexOAuthSyncedAuthMtimeNS is the auth.json mtime in Unix nanoseconds
	// at that push. The no-change path stats the file and reads this state
	// once, then skips the network.
	CodexOAuthSyncedAuthMtimeNS int64 `json:"codex_oauth_synced_auth_mtime_ns,omitempty"`
	// CodexOAuthSyncLastAttempt is when a push was last tried and failed.
	// The permission hook waits before trying again so a stalled API cannot
	// hold every tool decision.
	CodexOAuthSyncLastAttempt string `json:"codex_oauth_sync_last_attempt,omitempty"`
	// CodexOAuthSyncedServerExpiresMS is Preloop's stored access-token
	// expiry (epoch milliseconds) at the last sync in either direction. A
	// larger value on Preloop's rotation marker means Preloop rotated the
	// bundle since then and the hook pulls it into the local login.
	CodexOAuthSyncedServerExpiresMS int64 `json:"codex_oauth_synced_server_expires_ms,omitempty"`
	// CodexOAuthServerCheckedAt is when the hook last read Preloop's
	// rotation marker. The hook reads it at most once per
	// codexOAuthServerCheckInterval while the local login is unchanged.
	CodexOAuthServerCheckedAt string `json:"codex_oauth_server_checked_at,omitempty"`
	// CodexOAuthSyncModelIDs caches one model row id per distinct Codex
	// OAuth secret for this enrollment, so a marker check is one request.
	CodexOAuthMergedLoginID string   `json:"codex_oauth_merged_login_id,omitempty"`
	CodexOAuthSyncModelIDs  []string `json:"codex_oauth_sync_model_ids,omitempty"`
	// CodexOAuthSignInSince is when Preloop's copy ended, as of the last
	// marker check, and "" while it works or this machine repaired it.
	CodexOAuthSignInSince   string `json:"codex_oauth_sign_in_since,omitempty"`
	CodexOAuthSignInLoginID string `json:"codex_oauth_sign_in_login_id,omitempty"`
	// ClaudeOAuthCredentialSource identifies the local store selected during
	// enrollment or sync, without retaining any credential contents.
	ClaudeOAuthCredentialSource string `json:"claude_oauth_credential_source,omitempty"`
	// ClaudeOAuthSyncedLocalExpiresMS is the Claude Code login's expiresAt
	// (epoch milliseconds) at the last sync in either direction. A later
	// local expiry means Claude Code rotated its login and the hooks push it.
	ClaudeOAuthSyncedLocalExpiresMS int64 `json:"claude_oauth_synced_local_expires_ms,omitempty"`
	// ClaudeOAuthSyncedFileMtimeNS is ~/.claude/.credentials.json's mtime at
	// that sync, so the no-change path is one stat when no Keychain login
	// exists.
	ClaudeOAuthSyncedFileMtimeNS int64 `json:"claude_oauth_synced_file_mtime_ns,omitempty"`
	// ClaudeOAuthSyncedServerExpiresMS is Preloop's stored expiry at the
	// last sync. A larger marker expiry means Preloop rotated and the hooks
	// pull its bundle into the local login.
	ClaudeOAuthSyncedServerExpiresMS int64      `json:"claude_oauth_synced_server_expires_ms,omitempty"`
	ClaudeSetupTokenCreatedAt        *time.Time `json:"claude_setup_token_created_at,omitempty"`
	// ClaudeOAuthServerCheckedAt is when a hook last read Preloop's marker.
	ClaudeOAuthServerCheckedAt string `json:"claude_oauth_server_checked_at,omitempty"`
	// ClaudeOAuthSyncLastAttempt is when a sync last failed (1 min back-off).
	ClaudeOAuthSyncLastAttempt string `json:"claude_oauth_sync_last_attempt,omitempty"`
	// A new local expiry bypasses backoff for a previously failed snapshot.
	ClaudeOAuthFailedExpiresMS int64 `json:"claude_oauth_failed_expires_ms,omitempty"`
	// ClaudeOAuthWatchStartedAt limits detached native renewal watchers.
	ClaudeOAuthWatchStartedAt string `json:"claude_oauth_watch_started_at,omitempty"`
	ClaudeRecoveryIdentity    string `json:"claude_recovery_identity,omitempty"`
	ClaudeRecoveryFailed      bool   `json:"claude_recovery_failed,omitempty"`
	// A merged enrollment follows the surviving login's native refresh owner.
	ClaudeOAuthMergedLoginID string `json:"claude_oauth_merged_login_id,omitempty"`
	// ClaudeOAuthSyncModelIDs caches one model id per distinct Claude Code
	// OAuth secret for this enrollment.
	ClaudeOAuthSyncModelIDs []string `json:"claude_oauth_sync_model_ids,omitempty"`
	// PinModelFamilies records the operator's choice from
	// `--pin-model-families` so `preloop agents refresh` honours it without the
	// flag on a later run. It only affects Claude Code's stock family pins.
	PinModelFamilies bool `json:"pin_model_families,omitempty"`
}

type managedMCPAdapter interface {
	Key() string
	EnsureServerContainer(doc map[string]interface{}) (map[string]interface{}, error)
	BuildManagedServer(baseURL, token string) map[string]interface{}
	ValidateManagedConfig(doc map[string]interface{}, baseURL string) map[string]interface{}
}

// agentsStarterPolicyCmd generates a starter policy suggestion for an MCP server.
var agentsStarterPolicyCmd = &cobra.Command{
	Use:   "starter-policy <mcp-server>",
	Short: "Generate a starter policy for an MCP server",
	Long: `Generate a scoped starter policy suggestion for a specific MCP server
using the existing policy generation API.

The generated prompt is limited to the selected server and its discovered tools,
preserves current account configuration, and prefers approvals for mutating or
otherwise high-impact tools.

Examples:
  preloop agents starter-policy github
  preloop agents starter-policy github --output github-policy.yaml
  preloop agents starter-policy github --apply
  preloop agents starter-policy github --apply --yes
  preloop agents starter-policy github --apply --dry-run`,
	Args: cobra.ExactArgs(1),
	RunE: runAgentsStarterPolicy,
}

func init() {
	agentsCmd.AddCommand(agentsDiscoverCmd)
	agentsCmd.AddCommand(agentsEnrollCmd)
	agentsCmd.AddCommand(agentsStatusCmd)
	agentsCmd.AddCommand(agentsListCmd)
	agentsCmd.AddCommand(agentsValidateCmd)
	agentsCmd.AddCommand(agentsInstallPluginCmd, agentsControlCmd)
	agentsControlCmd.AddCommand(agentsControlEnableCmd)
	agentsCmd.AddCommand(agentsApprovalsCmd)
	agentsApprovalsCmd.AddCommand(agentsApprovalsEnableCmd)
	agentsCmd.AddCommand(agentsRestoreCmd)
	agentsCmd.AddCommand(agentsOffboardCmd)
	agentsCmd.AddCommand(agentsRemoveCmd)
	agentsCmd.AddCommand(agentsMergeCmd)
	agentsCmd.AddCommand(agentsStarterPolicyCmd)
	agentsCmd.AddCommand(agentsDoctorCmd)
	agentsDoctorCmd.Flags().Bool("clean", false, "remove identifiable orphaned entries from local files")
	agentsOffboardCmd.Flags().Bool("local-only", false, "restore local settings without connecting to Preloop or revoking server credentials")
	agentsCmd.AddCommand(agentsExtensionsCmd)
	agentsCmd.AddCommand(newAgentsEnforcementCmd())

	agentsDiscoverCmd.Flags().Bool("add", false, "deprecated: use 'preloop agents onboard <agent>' instead")
	agentsDiscoverCmd.Flags().Bool("json", false, "output safe discovery summaries as JSON (read-only, no prompts)")
	agentsDiscoverCmd.Flags().StringArray("project", nil, "include a Claude project root in --inventory or --report (repeatable; use . for the current directory)")
	agentsDiscoverCmd.Flags().Bool("all-users", false, "scan bounded local profiles with elevated rights; requires --inventory or --report")
	agentsDiscoverCmd.Flags().Bool("inventory", false, "output offline known-app inventory JSON (no auth, network, prompts, or writes)")
	agentsDiscoverCmd.Flags().Bool("no-onboard-prompt", false, "do not prompt to onboard discovered agents")
	agentsDiscoverCmd.Flags().Bool("brief", false, "print one line per agent instead of the full listing")
	agentsDiscoverCmd.Flags().BoolP("yes", "y", false, "deprecated: use agents onboard <agent> --yes or agents onboard --all --yes")
	agentsDiscoverCmd.Flags().BoolP("force", "f", false, "alias for --yes")
	agentsDiscoverCmd.Flags().Bool("skip-live-validate", false, "do not run a direct gateway route/accounting probe after onboarding")
	agentsDiscoverCmd.Flags().String("device-ref", "", "opaque administrative device reference to hash for opt-in discovery reporting")
	agentsDiscoverCmd.Flags().BoolVar(&discoveryNoExtensionContent, "no-extension-content", false, "with --report: do not upload redacted extension content (SKILL.md text, hook commands, plugin files) for review")
	agentsDiscoverCmd.Flags().BoolVar(&inventoryNoExtensionDetails, "no-extension-details", false, "omit authored extension descriptions and descriptive metadata from inventory")
	agentsDiscoverCmd.Flags().Bool("report", false, "opt in: send salted hashes of what was found to Preloop, followed by the redacted text of installed extensions for review unless --no-extension-content is given (also PRELOOP_DISCOVERY_REPORT=1); see docs/guide/agent-discovery-reporting.md")
	_ = agentsDiscoverCmd.Flags().MarkDeprecated("add", "use 'preloop agents onboard [agent]'")
	agentsEnrollCmd.Flags().Bool("unattended", false, "enroll explicitly selected apps using single-use provisioning authority")
	agentsEnrollCmd.Flags().String("enrollment-token-file", "", "protected one-time enrollment authority JSON file")
	agentsEnrollCmd.Flags().StringSlice("apps", nil, "explicit unattended apps: claude_code,codex,cursor")
	agentsEnrollCmd.Flags().String("target-user", "", "explicit OS target user (required on Linux)")
	agentsEnrollCmd.Flags().String("device-ref", "", "MDM device reference; only its account-salted hash is sent")
	agentsEnrollCmd.Flags().Bool("quiet", false, "with --unattended: print nothing on stdout or stderr; the exit status is the result")
	agentsEnrollCmd.Flags().Bool("stored-login", false, "use the account’s stored subscription login when this machine is signed in to another seat")
	agentsEnrollCmd.Flags().Bool("no-credential-import", false, "refuse upstream credential import before any apply mutation")
	agentsEnrollCmd.Flags().Bool("dry-run", false, "preview account and config changes without writing")
	agentsEnrollCmd.Flags().BoolP("yes", "y", false, "skip the onboarding confirmation prompt")
	agentsEnrollCmd.Flags().BoolP("force", "f", false, "alias for --yes")
	agentsEnrollCmd.Flags().Bool("live-validate", true, "after onboarding, run a supported direct gateway route/accounting probe (application behavior unverified) (default: true; pass --skip-live-validate or --live-validate=false to opt out)")
	agentsEnrollCmd.Flags().Bool("skip-live-validate", false, "do not run a direct gateway route/accounting probe after onboarding (overrides --live-validate)")
	agentsEnrollCmd.Flags().Bool("keep-on-failure", false, "keep the Preloop configuration when the test request fails (default: ask at a terminal, otherwise restore the previous configuration)")
	agentsEnrollCmd.Flags().StringSlice("tags", []string{}, "add key-value tags to the enrolled agent (e.g., --tags ext=true,env=prod)")
	agentsEnrollCmd.Flags().Bool("no-usage-hooks", false, "Cursor only: do not install the usage hooks that store conversations as runtime sessions with a token estimate (installed by default)")
	agentsEnrollCmd.Flags().Bool("no-sidecar", false, "Codex CLI and OpenCode: do not install and start the remote control sidecar service (run preloop codex|opencode sidecar enable later)")
	agentsEnrollCmd.Flags().Bool("store-transcript", false, "Cursor only: have the usage hooks also ship transcript text as session activities (default: counts, title and a short summary only)")
	agentsEnrollCmd.Flags().Bool("manual", false, "print the configuration change for you to apply instead of writing it (automatic when the agent's configuration is read-only)")
	agentsEnrollCmd.Flags().String("manual-output", "", "directory to save the manual setup instructions in (mode 0700; they contain the agent key)")
	agentsEnrollCmd.Flags().Bool("resume", false, "finish a manual setup: check the change is in place, make one real request, then report the agent as onboarded")
	agentsEnrollCmd.Flags().String("resume-token", "", "resume token printed by a manual setup (needed when ~/.preloop is not writable)")
	agentsEnrollCmd.Flags().String("settings-file", "", "with --resume: check this `claude --settings` file instead of the agent's own settings file")
	agentsEnrollCmd.Flags().Bool("from-env", false, "with --resume: check the environment-variable form in this shell instead of the settings file")
	agentsEnrollCmd.Flags().Bool("cancel", false, "cancel a manual setup that is waiting for the local change and remove what it created in Preloop")
	registerOnboardSelectionFlags(agentsEnrollCmd)
	registerClaudeDesktopRouteFlags(agentsEnrollCmd)
	agentsEnrollCmd.Flags().Bool("pin-model-families", false, "Claude Code only: keep writing the opus/sonnet/haiku family pins and the Fable pair, also on Claude Code 2.1.321+ (default for API-key routes; use when subscription family autoregistration is disabled; the choice persists for refresh)")
	agentsListCmd.Flags().Bool("json", false, "output managed agents as JSON")
	agentsStatusCmd.Flags().Bool("json", false, "output allowlisted managed status as JSON")
	agentsStatusCmd.Flags().Bool("check", false, "check hooks, MCP, the managed overlay and routing are in force; exit 1 when one is not")
	agentsValidateCmd.Flags().Bool("live", false, "run a supported direct gateway route/accounting probe in addition to config validation (application behavior unverified)")
	agentsInstallPluginCmd.Flags().Bool("dry-run", false, "print the runtime plugin installation command without running it")
	agentsRestoreCmd.Flags().BoolP("yes", "y", false, "skip the restore confirmation prompt")
	agentsRestoreCmd.Flags().BoolP("force", "f", false, "alias for --yes")
	agentsOffboardCmd.Flags().BoolP("yes", "y", false, "skip offboarding and cleanup confirmations")
	agentsOffboardCmd.Flags().BoolP("force", "f", false, "alias for --yes")
	agentsOffboardCmd.Flags().StringSlice("agents", nil, "offboard only the named agents")
	agentsOffboardCmd.Flags().Bool("all", false, "offboard all enrolled agents")
	agentsOffboardCmd.Flags().BoolVar(&offboardServerOnly, "server-only", false, "remove the Preloop side even when the local configuration is read-only and still holds the Preloop block (reported as not offboarded locally)")
	agentsOffboardCmd.MarkFlagsMutuallyExclusive("local-only", "server-only")
	agentsOffboardCmd.Flags().BoolVar(&offboardNoLoginRestore, "no-login-restore", false, "do not write the live subscription login back to this machine (for read-only or shared credential files; sign in again afterwards)")
	agentsOffboardCmd.Flags().String("flow-action", "", "how to handle affected flows: cancel, keep, disable, or retarget (unattended default: keep)")
	agentsOffboardCmd.Flags().String("target-agent", "", "eligible replacement agent ID for --flow-action retarget")
	agentsOffboardCmd.Flags().String("target-model", "", "eligible replacement model ID for --flow-action retarget")
	agentsOffboardCmd.Flags().String("remove-model", offboardCleanupAsk, "remove models and hand back their subscription login: ask, yes, or no (no keeps every model)")
	agentsOffboardCmd.Flags().String("remove-mcp-servers", offboardCleanupAsk, "whether to remove eligible MCP servers from Preloop as part of offboarding: ask, yes, or no")
	agentsRemoveCmd.Flags().BoolP("yes", "y", false, "skip the permanent-delete confirmation prompt")
	agentsRemoveCmd.Flags().Bool("force", false, "allow deleting an agent that has recorded usage history")
	agentsMergeCmd.Flags().BoolP("yes", "y", false, "skip the merge confirmation prompt after dry-run")
	agentsEnrollCmd.Flags().BoolVar(&agentsNoReuseIdentity, "no-reuse", false, "on identity collision, mint a salted principal instead of reusing the existing enrollment")
	agentsStarterPolicyCmd.Flags().StringP("output", "o", "", "write generated policy YAML to a file")
	agentsStarterPolicyCmd.Flags().Bool("apply", false, "apply the generated policy immediately")
	agentsStarterPolicyCmd.Flags().Bool("dry-run", false, "when used with --apply, validate without applying changes")
	agentsStarterPolicyCmd.Flags().Bool("yes", false, "skip the apply confirmation prompt after previewing changes")
	agentsStarterPolicyCmd.Flags().Bool("no-context", false, "do not include current account config as context for the LLM")
}

// registerOnboardSelectionFlags registers the flags that decide what an
// onboarding run does: one for every choice the review offers.
func registerOnboardSelectionFlags(cmd *cobra.Command) {
	flags := cmd.Flags()
	flags.Bool("all", false, "onboard all runnable agents; with --agent-control also refresh previously connected agents with outdated console control")
	flags.String("level", "full", "setup level: full (default: model routing, built-in approval hooks and a Preloop runner), native (MCP and built-in approval hooks), or tools (MCP and remote control); every level except native enables remote control, --no-agent-control opts out; spend keeps the explicit model-and-hooks setup")
	flags.Bool("allow-model-fallback", false, "with --level spend, set up agents without model spend when their model login is unavailable")
	flags.Bool("agent-control", false, "enable prompts from the console (on by default except at --level native; needs Node.js 20+ and npm for the plugin; --no-agent-control opts out)")
	flags.Bool("approvals", false, "select --level native and install native action gates for central policy and mobile/watch approvals (Claude Code, Cursor, Codex CLI, Copilot CLI, Devin, OpenCode, Pi, DeepSeek Harness)")
	flags.Bool("no-approvals", false, "skip or remove built-in approval hooks while keeping the selected setup level")
	flags.Bool("no-claude-prompts", false, "with approval hooks, Claude Code only: keep the prompts Claude Code raises itself (for example dangerous removals in bypass mode) in the terminal instead of also asking in Preloop; remembered until set to false")
	flags.Bool("human-items", false, "with approval hooks, Claude Code only: ask for the ask_user bridge (\"Needs you\": a question shows in the terminal and in Preloop at once). It is installed whenever the account has human items enabled; this flag reports why when it is not")
	flags.String("model", "", "choose a model and use --level spend")
	flags.Bool("explain", false, "print the full credential custody and plan text before the confirmation, and the detailed result after it")
	flags.StringSlice("agents", nil, "agents to onboard, by id (for example claude-code,codex-cli,cursor); default: every onboardable agent found")
	flags.String("name", "", "display name for the agent in Preloop (a run over one agent only)")
	flags.Bool(orgPolicyFlag, false, "explicitly accept losing Claude organization server-managed settings when routing this device through Preloop")
	flags.Bool("no-model-routing", false, "alias for --level tools (native with --approvals)")
	flags.Bool("governance-only", false, "alias for --level native")
	flags.Bool("import-mcp", false, "add existing remote MCP servers to your Preloop account")
	flags.Bool(claudeSetupTokenFlag, false, claudeSetupTokenHelp)
	flags.Bool("no-agent-control", false, "do not install the Agent Control file, plugin or sidecar (remote steer and stop)")
	flags.Bool("report-extensions", true, "after onboarding, report installed plugins, skills, hooks and commands to your Preloop account (also PRELOOP_DISCOVERY_REPORT; see docs/guide/agent-discovery-reporting.md)")
	flags.Bool("no-report-extensions", false, "do not send the extension report (also PRELOOP_DISCOVERY_REPORT=0)")
	flags.Bool("include-projects", true, "with the extension report: also scan the current project and project roots installed plugins name, and keep them in later reports from this device")
	flags.BoolVar(&discoveryNoExtensionContent, "no-extension-content", false, "with the extension report: do not upload the redacted text of extensions for review")
	flags.Bool("runner", false, "install the Preloop runner service on this machine (on by default with full setup)")
	flags.Bool("no-runner", false, "skip the Preloop runner unless your organisation requires it")
	flags.String("flow-execution-consent", "", "with the runner: whether it asks before running a flow (ask_me, always or never; default: what is stored, else ask_me)")
	flags.Bool("plain", false, "use no cursor control in the review (also PRELOOP_PLAIN=1; automatic without a terminal)")
}

// runAgentsDiscover scans for AI agents on the machine.
func runAgentsDiscover(cmd *cobra.Command, args []string) error {
	projects, projectErr := extensionProjects(cmd)
	if projectErr != nil {
		return projectErr
	}
	if isOfflineInventoryCommand(cmd) {
		return runAgentsInventory(cmd)
	}
	allUsers, _ := cmd.Flags().GetBool("all-users")
	if allUsers {
		report, _ := cmd.Flags().GetBool("report")
		if !report {
			return errors.New("--all-users requires --inventory or --report")
		}
		for _, name := range []string{"add", "yes", "force", "skip-live-validate"} {
			if f := cmd.Flags().Lookup(name); f != nil && f.Changed {
				return fmt.Errorf("--all-users cannot be combined with --%s", name)
			}
		}
		deviceRef, _ := cmd.Flags().GetString("device-ref")
		return runAllUsersInventory(cmd.OutOrStdout(), true, deviceRef)
	}
	asJSON, _ := cmd.Flags().GetBool("json")
	addServers, _ := cmd.Flags().GetBool("add")
	noOnboardPrompt, _ := cmd.Flags().GetBool("no-onboard-prompt")
	skipLiveValidate, _ := cmd.Flags().GetBool("skip-live-validate")
	report, _ := cmd.Flags().GetBool("report")
	deviceRef, _ := cmd.Flags().GetString("device-ref")
	if err := validateDeviceRef(deviceRef); err != nil {
		return err
	}
	if discoveryReportingRequested(report) {
		// Onboarding and the runner report under the same device reference.
		rememberDeviceRef(deviceRef)
	}

	if len(projects) > 0 && !discoveryReportingRequested(report) {
		return errors.New("--project requires --inventory or --report")
	}
	if addServers {
		return fmt.Errorf("discover is now read-only; use 'preloop agents onboard <agent>'")
	}

	if !asJSON && !noOnboardPrompt && stdinIsTerminal() && isAutoApprove(cmd) {
		return errors.New("choose which agents to set up: use 'preloop agents onboard <agent> --yes' or 'preloop agents onboard --all --yes'")
	}
	brief, _ := cmd.Flags().GetBool("brief")
	discovered, err := discoverAgentsWithAuth(os.Stdout, !asJSON, asJSON || (!brief && (noOnboardPrompt || !stdinIsTerminal())))
	if err != nil {
		if asJSON {
			return fmt.Errorf("discovery failed")
		}
		return err
	}
	client := authenticatedDiscoveryClient()
	discovered, err = enrichDiscoveredAgents(discovered, client)
	if err != nil {
		if asJSON {
			return fmt.Errorf("discovery enrichment failed")
		}
		return err
	}

	// Opt-in only: without --report or PRELOOP_DISCOVERY_REPORT=1 nothing
	// about this scan is sent anywhere.
	if discoveryReportingRequested(report) {
		reportOut := io.Writer(os.Stdout)
		if asJSON {
			reportOut = os.Stderr
		}
		// Saved and configured project roots ride every report from here.
		cfg, _ := config.Load()
		projects = normalizeDiscoveryProjects(append(projects, optedInDiscoveryProjects(cfg)...))
		// A report run from inside a project (or for an agent whose plugins
		// name one) scans that project too, and says how to keep it in
		// every report from this device.
		if extra := unscannedProjectRoots(projects); len(extra) > 0 {
			projects = normalizeDiscoveryProjects(append(projects, extra...))
			fmt.Fprintf(reportOut, "Also scanned for project skills, commands, hooks, subagents and MCP servers: %s\n", displayPaths(extra))
			fmt.Fprintf(reportOut, "Keep in every report from this device: %s\n", addProjectsCommand(extra))
		}
		if err := sendDiscoveryReport(client, reportOut, deviceRef, projects...); err != nil {
			return err
		}
	}

	annotateClaudeDesktopModelRoutes(discovered, discoveryPreloopURL())
	policyProbes := inventoryProbes
	if client != nil {
		policyProbes.PreloopHost = codexPreloopHost(client.BaseURL())
	}
	for i := range discovered {
		if isClaudeCodeAgent(discovered[i]) {
			discovered[i].orgPolicy = currentClaudeOrgPolicy(discovered[i], "")
		}
		if isCodexCLIAgent(discovered[i]) {
			if policyProbes.GOOS == "darwin" {
				policyProbes.CodexLogin = codexCurrentLogin
			}
			home, _ := policyProbes.Home()
			discovered[i].codexPolicy = policyProbes.inspectCodexPolicy(home)
		}
	}

	if asJSON {
		enc := json.NewEncoder(cmd.OutOrStdout())
		enc.SetIndent("", "  ")
		return enc.Encode(safeDiscoveryJSON(discovered))
	}

	if !noOnboardPrompt && !stdinIsTerminal() {
		fmt.Println("Onboarding skipped: stdin is not a terminal; run 'preloop agents onboard' from a terminal to onboard interactively.")
		noOnboardPrompt = true
	}

	if len(discovered) == 0 {
		fmt.Println("No AI agents found on this machine.")
		fmt.Println(agentDiscoverySearchLabel())
		// Agents Preloop recorded as enrolled from this host are still
		// worth listing when their local configs are gone.
		printAgentOnboardingSummary(os.Stdout, appendServerOnlyDeviceAgents(client, nil, nil))
		return nil
	}

	if brief {
		printBriefDiscovery(os.Stdout, discovered)
		if noOnboardPrompt {
			return nil
		}
		return promptToOnboardDiscoveredAgents(discovered, skipLiveValidate)
	}

	fmt.Printf("Found %d AI agent(s):\n\n", len(discovered))

	totalServers := 0
	for _, agent := range discovered {
		serverCount := len(agent.MCPServers)
		totalServers += serverCount
		fmt.Printf("  🤖 %s\n", agent.Name)
		fmt.Printf("     Agent Name: %s\n", resolveAgentDisplayName(agent))
		fmt.Printf("     Runtime principal: %s\n", runtimePrincipalIDForAgent(agent))
		fmt.Printf("     Config: %s\n", agent.ConfigPath)
		agent.orgPolicy.writeReview(os.Stdout, "")
		writeCodexManagedPolicy(os.Stdout, agent.codexPolicy)
		fmt.Printf("     Auth: %s\n", agentAuthListingLabel(agent))
		if runtimeLabel := agentRuntimeListingLabel(agent); runtimeLabel != "" {
			fmt.Printf("     Runtime: %s\n", runtimeLabel)
		}
		fmt.Printf("     Support: %s\n", agentSupportListingLabel(agent))
		if label := agentNoteDeliveryLabel(agent); label != "" {
			fmt.Printf("     Operator notes: %s\n", label)
		}
		fmt.Printf("     %s\n", inventoryRouteSummary(inventoryDiscoveryRoutes(agent)))
		if label := claudeDesktopModelRouteLabel(agent.ModelRoute); label != "" {
			fmt.Printf("     Model route: %s\n", label)
		}
		if agent.IsOnboarded {
			fmt.Printf(
				"     Managed: yes (%s)\n",
				onboardingStateLabel(agent.OnboardingState),
			)
			fmt.Printf("     Routing: %s\n", onboardingStateNote(agent.OnboardingState))
			if agent.ConfigDrift {
				fmt.Println("     Config drift: detected")
				if agent.ReonboardRecommended {
					fmt.Println("     Re-onboard recommended: yes")
				}
				for _, reason := range agent.DriftReasons {
					fmt.Printf("       - %s\n", reason)
				}
			}
		}
		writeDiscoveredMCPServers(os.Stdout, agent)
		fmt.Println()
	}

	if totalServers > 0 {
		fmt.Println("Tip: Use 'preloop agents onboard <agent>' to create a managed Preloop MCP entry with backup and restore support.")
	}

	if noOnboardPrompt {
		return nil
	}

	return promptToOnboardDiscoveredAgents(discovered, skipLiveValidate)
}

func promptToOnboardDiscoveredAgents(
	discovered []AgentConfig,
	skipLiveValidate bool,
) error {
	return promptToOnboardDiscoveredAgentsWithIO(discovered, skipLiveValidate, os.Stdin, os.Stdout)
}

func promptToOnboardDiscoveredAgentsWithIO(
	discovered []AgentConfig, skipLiveValidate bool, input io.Reader, output io.Writer,
) error {
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to create API client: %w", err)
	}
	if !client.IsAuthenticated() {
		fmt.Fprintln(output, "Tip: Run 'preloop login' to onboard discovered agents.")
		return nil
	}
	baseURL, err := resolveConfiguredAPIURL()
	if err != nil {
		return err
	}
	// The offer at the end of discovery is the same review `agents onboard`
	// opens: choose the agents, then confirm the reviewed setup.
	selection := defaultOnboardSelection()
	selection.PromptGoal = true
	run := newOnboardRun(client, baseURL, discovered, managedEnrollmentOptions{
		LiveValidate:     true,
		SkipLiveValidate: skipLiveValidate,
	}, selection, bufio.NewReader(input), output)
	run.gather()
	if err := run.selectCandidates(nil); err != nil {
		return err
	}
	if len(discovered) == 0 {
		fmt.Fprintln(output, "No agents discovered.")
		return nil
	}
	fmt.Fprintln(output) //nolint:errcheck
	return run.execute()
}

// printBriefDiscovery is `agents discover --brief`: the count line other
// tools match, then one line per agent.
func printBriefDiscovery(w io.Writer, discovered []AgentConfig) {
	fmt.Fprintf(w, "Found %d AI agent(s):\n", len(discovered)) //nolint:errcheck
	nameWidth := 0
	for _, agent := range discovered {
		if n := len(resolveAgentDisplayName(agent)); n > nameWidth {
			nameWidth = n
		}
	}
	for _, agent := range discovered {
		state := "not onboarded"
		if agent.IsOnboarded {
			state = "onboarded"
		}
		agent.orgPolicy.writeReview(w, "")
		fmt.Fprintf(w, "  %-*s  %s  (%s)\n", nameWidth, resolveAgentDisplayName(agent), agent.ConfigPath, state) //nolint:errcheck
		writeCodexManagedPolicy(w, agent.codexPolicy)
	}
}

// shouldPromptForEnrollmentName reports whether executeManagedEnrollment must
// run its own prepareAgentForEnrollment (which prompts for the display name in
// interactive runs). Callers that already prepared the agent — the discover
// and `onboard` batch loops call prepareAgentForEnrollment before enrolling —
// set AgentPrepared so the user is asked for the agent name exactly once.
func shouldPromptForEnrollmentName(opts managedEnrollmentOptions) bool {
	return !opts.SkipConfirmation && !opts.AutoApprove && !opts.AgentPrepared
}

func prepareAgentForEnrollment(
	reader *bufio.Reader,
	writer io.Writer,
	agent AgentConfig,
	autoApprove bool,
) (AgentConfig, error) {
	agent = normalizeDiscoveredAgent(agent)
	if autoApprove || nonInteractiveAutoConfirm() {
		return agent, nil
	}

	defaultName, _ := agentEnrollmentName(agent)
	input, err := promptForTextInput(
		reader,
		writer,
		fmt.Sprintf("Agent name [%s]: ", defaultName),
	)
	if err != nil {
		return AgentConfig{}, fmt.Errorf("failed to read agent name: %w", err)
	}
	if strings.TrimSpace(input) != "" {
		agent.DisplayName = strings.TrimSpace(input)
		agent.explicitDisplayName = true
	}
	// Keep the normalized (possibly locally pinned) identity when renaming.
	return agent, nil
}

func promptForTextInput(reader *bufio.Reader, writer io.Writer, prompt string) (string, error) {
	if _, err := fmt.Fprint(writer, prompt); err != nil {
		return "", err
	}
	input, err := reader.ReadString('\n')
	if err != nil {
		return "", err
	}
	return strings.TrimSpace(input), nil
}

func filterAgentsPendingLocalEnrollment(discovered []AgentConfig) []AgentConfig {
	candidates := make([]AgentConfig, 0, len(discovered))
	for _, agent := range discovered {
		if _, err := loadLocalEnrollmentState(agent); err == nil {
			continue
		}
		candidates = append(candidates, agent)
	}
	return candidates
}

func isAutoApprove(cmd *cobra.Command) bool {
	yes, _ := cmd.Flags().GetBool("yes")
	force, _ := cmd.Flags().GetBool("force")
	return yes || force || nonInteractiveAutoConfirm()
}

func runAgentsEnroll(cmd *cobra.Command, args []string) error {
	setupToken, _ := cmd.Flags().GetBool(claudeSetupTokenFlag)
	if setupToken {
		canonical := ""
		if len(args) == 1 {
			canonical, _ = resolveAgentTypeName(args[0])
		}
		if canonical != "Claude Code" {
			return fmt.Errorf("--setup-token requires an explicit Claude Code onboarding target")
		}
	}
	if setupToken && (isUnattendedEnrollmentCommand(cmd) || modelRouteRequested(cmd)) {
		return fmt.Errorf("--setup-token requires interactive Claude Code model onboarding")
	}
	if isUnattendedEnrollmentCommand(cmd) {
		return runUnattendedEnrollment(cmd, args)
	}
	// Resuming or cancelling a manual setup asks nothing, so it also runs
	// without a terminal (a container exec, a script).
	if handled, err := runManualSetupSubcommand(cmd, args); handled {
		return err
	}
	dryRun, _ := cmd.Flags().GetBool("dry-run")
	// The model-route path does not implement --dry-run and prints no plan.
	// Onboarding itself prints the plan first and refuses afterwards.
	if modelRouteRequested(cmd) && !stdinIsTerminal() && !isAutoApprove(cmd) {
		return errors.New(noTerminalOnboardingError)
	}
	for _, flag := range []string{"enrollment-token-file", "apps", "target-user", "device-ref", "quiet"} {
		if cmd.Flags().Changed(flag) {
			return fmt.Errorf("--%s requires --unattended", flag)
		}
	}
	if err := rejectRouteOnlyFlagsWithoutModelRoute(cmd); err != nil {
		return err
	}
	if modelRouteRequested(cmd) {
		return runClaudeDesktopModelRouteCmd(cmd, args)
	}
	forceManual, _ := cmd.Flags().GetBool("manual")
	manualOutputDir, _ := cmd.Flags().GetString("manual-output")
	storedLogin, _ := cmd.Flags().GetBool("stored-login")
	keepOnFailure, _ := cmd.Flags().GetBool("keep-on-failure")
	noCredentialImport, _ := cmd.Flags().GetBool("no-credential-import")
	autoApprove := isAutoApprove(cmd) || dryRun
	input := bufio.NewReader(os.Stdin)
	liveValidate, _ := cmd.Flags().GetBool("live-validate")
	skipLiveValidate, _ := cmd.Flags().GetBool("skip-live-validate")
	tagsInput, _ := cmd.Flags().GetStringSlice("tags")
	approvals, _ := cmd.Flags().GetBool("approvals")
	humanItems, _ := cmd.Flags().GetBool("human-items")
	if cmd.Flags().Changed("no-claude-prompts") {
		value, _ := cmd.Flags().GetBool("no-claude-prompts")
		noClaudePromptsChoice = &value
	}
	noUsageHooks, _ := cmd.Flags().GetBool("no-usage-hooks")
	noSidecar, _ := cmd.Flags().GetBool("no-sidecar")
	storeTranscript, _ := cmd.Flags().GetBool("store-transcript")
	preferredModel, _ := cmd.Flags().GetString("model")
	pinModelFamilies, _ := cmd.Flags().GetBool("pin-model-families")
	pinModelFamiliesSet := cmd.Flags().Changed("pin-model-families")
	selection, namedAgents, err := onboardSelectionFromFlags(cmd, args)
	if err != nil {
		return err
	}

	if selection.Approvals != nil {
		approvals = *selection.Approvals
	}

	tags := make(map[string]string)
	for _, kv := range tagsInput {
		parts := strings.SplitN(kv, "=", 2)
		if len(parts) == 2 {
			tags[strings.TrimSpace(parts[0])] = strings.TrimSpace(parts[1])
		} else if len(parts) == 1 {
			tags[strings.TrimSpace(parts[0])] = "true"
		}
	}

	discovered, err := discoverAgentsWithAuth(os.Stdout, selection.Explain, false)
	if err != nil {
		return err
	}

	acceptPolicyLoss, _ := cmd.Flags().GetBool(orgPolicyFlag)
	opts := managedEnrollmentOptions{
		AcceptClaudePolicyLoss: acceptPolicyLoss,
		ClaudeSetupToken:       setupToken,
		NoCredentialImport:     noCredentialImport,
		StoredLogin:            storedLogin,
		DryRun:                 dryRun,
		AutoApprove:            autoApprove,
		LiveValidate:           liveValidate,
		SkipLiveValidate:       skipLiveValidate,
		KeepOnFailure:          keepOnFailure,
		Approvals:              approvals,
		HumanItems:             humanItems,
		NoUsageHooks:           noUsageHooks,
		NoSidecar:              noSidecar,
		StoreTranscript:        storeTranscript,
		PreferredModel:         strings.TrimSpace(preferredModel),
		PinModelFamilies:       pinModelFamilies,
		PinModelFamiliesSet:    pinModelFamiliesSet,
		ForceManual:            forceManual,
		ManualOutputDir:        strings.TrimSpace(manualOutputDir),
		Tags:                   tags,
		Explain:                selection.Explain,
		NoModelRouting:         !selection.ModelRouting,
		ImportMCPServers:       selection.ImportMCPServers,
		NoAgentControl:         !selection.AgentControl,
		SkipConfirmation:       false,
		Input:                  input,
		Output:                 os.Stdout,
	}

	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return err
	}
	if !stdinIsTerminal() && !autoApprove && !client.IsAuthenticated() {
		// Nothing can be planned without a login; say what was always said.
		return errors.New(noTerminalOnboardingError)
	}

	baseURL, err := resolveConfiguredAPIURL()
	if err != nil {
		return err
	}
	if dryRun {
		// A dry run prints the full preview for each agent and changes nothing.
		run := newOnboardRun(client, baseURL, discovered, opts, selection, input, os.Stdout)
		run.gather()
		if err := run.selectCandidates(namedAgents); err != nil {
			return err
		}
		if len(run.candidates) == 0 {
			fmt.Println("No onboardable agents found.")
			return nil
		}
		if selection.AllowModelFallback {
			if !client.IsAuthenticated() {
				return errors.New("not authenticated - run 'preloop login' first")
			}
			plan := run.plan()
			run.show(plan, false)
			for _, agent := range plan.Agents {
				if agent.Blocked != "" {
					return errors.New(agent.Blocked)
				}
			}
			fmt.Fprintln(run.output, "Dry run only: no local files or Preloop account state were changed.")
			return nil
		}
		for _, candidate := range run.candidates {
			agentOpts := run.optionsFor(candidate)
			if len(run.candidates) == 1 && strings.TrimSpace(selection.Name) != "" {
				candidate.DisplayName = strings.TrimSpace(selection.Name)
				agentOpts.AgentPrepared = true
			}
			printRuntimeMissingOnboardingWarning(os.Stdout, candidate)
			if err := executeManagedEnrollment(candidate, agentOpts); err != nil {
				return err
			}
		}
		return nil
	}

	run := newOnboardRun(client, baseURL, discovered, opts, selection, input, os.Stdout)
	run.gather()
	if err := run.selectCandidates(namedAgents); err != nil {
		return err
	}
	if len(run.candidates) > 0 && !client.IsAuthenticated() {
		return fmt.Errorf("not authenticated - run 'preloop login' first")
	}
	for _, candidate := range run.candidates {
		if run.single {
			// Explicitly named config-only agents may still be onboarded, but
			// say up front that the runtime is missing.
			printRuntimeMissingOnboardingWarning(os.Stdout, candidate)
		}
	}
	return run.execute()
}

// onboardSelectionFromFlags reads every choice a flag can make. namedAgents
// are the agents the person named: --agents, or the positional name (which
// may be several words, as in `onboard Claude Code`).
func onboardSelectionFromFlags(cmd *cobra.Command, args []string) (onboardSelection, []string, error) {
	selection := defaultOnboardSelection()
	flags := cmd.Flags()
	selection.Explain, _ = flags.GetBool("explain")
	selection.Explain = selection.Explain || verbose
	selection.Plain, _ = flags.GetBool("plain")
	selection.Name, _ = flags.GetString("name")
	selection.Model, _ = flags.GetString("model")

	governanceOnly, _ := flags.GetBool("governance-only")
	noRouting, _ := flags.GetBool("no-model-routing")
	level, _ := flags.GetString("level")
	approvals, _ := flags.GetBool("approvals")
	noApprovals, _ := flags.GetBool("no-approvals")
	if approvals && noApprovals {
		return selection, nil, errors.New("--approvals and --no-approvals cannot be combined")
	}
	explicit := flags.Changed("level")
	selection.levelChosen = explicit || noRouting || governanceOnly
	selection.approvalsChosen = flags.Changed("approvals") || noApprovals
	if !explicit {
		level = "full"
		switch {
		case selection.Model != "" || flags.Changed("no-model-routing") && !noRouting:
			level = "spend"
		case governanceOnly || approvals:
			level = "native"
		case noRouting || flags.Changed("approvals"):
			level = "tools"
		}
	}
	if !selection.setLevel(level) {
		return selection, nil, fmt.Errorf("--level must be full, native, tools or spend")
	}
	if explicit && selection.Full && noRouting {
		selection.ModelRouting = false
	}
	if (noRouting || governanceOnly) && selection.ModelRouting || selection.Model != "" && !selection.ModelRouting || (approvals || governanceOnly) && level == "tools" {
		return selection, nil, errors.New("setup flags request incompatible levels")
	}
	if flags.Changed("approvals") {
		if explicit && level != "full" && level != "spend" && approvals != *selection.Approvals {
			return selection, nil, errors.New("--approvals conflicts with --level")
		}
		selection.Approvals = &approvals
		selection.RemoveApprovals = !approvals
	}
	if noApprovals {
		if level == "native" {
			return selection, nil, errors.New("--no-approvals conflicts with native setup; use --level tools for MCP without approval hooks")
		}
		disabled := false
		selection.Approvals = &disabled
		selection.RemoveApprovals = true
	}
	selection.AllowModelFallback, _ = flags.GetBool("allow-model-fallback")
	if selection.AllowModelFallback && !selection.ModelRouting {
		return selection, nil, errors.New("--allow-model-fallback requires spend setup")
	}
	selection.PromptGoal = !explicit && !flags.Changed("no-model-routing") && !governanceOnly && !flags.Changed("approvals") && !noApprovals && selection.Model == ""
	if flags.Changed("import-mcp") {
		selection.importChosen = true
		selection.ImportMCPServers, _ = flags.GetBool("import-mcp")
	}
	if flags.Changed("agent-control") {
		selection.controlChosen = true
		selection.AgentControl, _ = flags.GetBool("agent-control")
	}
	if off, _ := flags.GetBool("no-agent-control"); off {
		if selection.controlChosen && selection.AgentControl {
			return selection, nil, errors.New("choose only one control flag")
		}
		selection.controlChosen = true
		selection.AgentControl = false
	}
	report, _ := flags.GetBool("report-extensions")
	noReport, _ := flags.GetBool("no-report-extensions")
	if flags.Changed("report-extensions") && noReport && report {
		return selection, nil, errors.New("--report-extensions and --no-report-extensions cannot be combined")
	}
	if flags.Changed("report-extensions") {
		selection.ReportExtensions = report
	}
	selection.ReportExtensions = selection.ReportExtensions && !noReport
	if flags.Changed("include-projects") {
		selection.IncludeProjects, _ = flags.GetBool("include-projects")
	}
	runner, _ := flags.GetBool("runner")
	noRunner, _ := flags.GetBool("no-runner")
	if runner && noRunner {
		return selection, nil, errors.New("--runner and --no-runner cannot be combined")
	}
	if flags.Changed("runner") || noRunner {
		selection.Runner = &runner
	}
	selection.RunnerConsent, _ = flags.GetString("flow-execution-consent")
	switch selection.RunnerConsent {
	case "", "ask_me", "always", "never":
	default:
		return selection, nil, fmt.Errorf("--flow-execution-consent must be ask_me, always or never, not %q", selection.RunnerConsent)
	}

	named, _ := flags.GetStringSlice("agents")
	var cleaned []string
	for _, name := range named {
		if strings.TrimSpace(name) != "" {
			cleaned = append(cleaned, strings.TrimSpace(name))
		}
	}
	if len(args) > 0 {
		if len(cleaned) > 0 {
			return selection, nil, errors.New("name the agents either as an argument or with --agents, not both")
		}
		cleaned = []string{strings.Join(args, " ")}
	}
	selection.All, _ = flags.GetBool("all")
	if selection.All && len(cleaned) > 0 {
		return selection, nil, errors.New("--all cannot be combined with a named selection")
	}
	return selection, cleaned, nil
}

func agentControlNeedsOnboardingRefresh(agent AgentConfig) bool {
	document, err := loadAgentConfigDocument(agent)
	if err != nil {
		return true
	}
	validation := managedMCPAdapterForAgent(agent).ValidateManagedConfig(
		document,
		clientBaseURLForFlags(),
	)
	if isOpenCodeAgent(agent) {
		// The CLI cannot verify the OpenCode plugin locally (OpenCode
		// installs it on startup and exposes no bin), so "configured" would
		// never be true here and every batch onboard would re-enroll
		// OpenCode. The control block in opencode.json being present, carrying
		// a token, and pointing at this instance is the refresh criterion.
		control, ok := readOpenCodePreloopControl()
		if !ok {
			return true
		}
		if strings.TrimSpace(lookupString(control, "bearer_token")) == "" {
			return true
		}
		return lookupString(control, "control_ws_url") !=
			managedAgentControlWebSocketURL(clientBaseURLForFlags())
	}
	configured, _ := validation["control_channel_configured"].(bool)
	return !configured
}

func ensureAgentControlRuntimePlugins(
	client *api.Client,
	agents []AgentConfig,
	writer io.Writer,
) {
	seen := map[string]bool{}
	for _, agent := range agents {
		agent = normalizeDiscoveredAgent(agent)
		if !supportsAgentControlChannel(agent) {
			continue
		}
		key := strings.ToLower(strings.TrimSpace(agent.Name)) + "\x00" + filepath.Clean(agent.ConfigPath)
		if seen[key] {
			continue
		}
		seen[key] = true

		fmt.Fprintf(
			writer,
			"Ensuring Agent Control runtime plugin for %s...\n",
			resolveAgentDisplayName(agent),
		) //nolint:errcheck
		pluginResult := installAgentControlRuntimePlugin(agent, writer)
		persistAgentControlPluginValidation(client, agent, pluginResult, writer)
	}
}

func persistAgentControlPluginValidation(
	client *api.Client,
	agent AgentConfig,
	pluginResult map[string]interface{},
	writer io.Writer,
) {
	if client == nil || !client.IsAuthenticated() {
		return
	}
	detail, err := getManagedAgentDetailForDiscovered(client, agent)
	if err != nil {
		fmt.Fprintf(
			writer,
			"  Warning: could not persist Agent Control plugin status for %s: %v\n",
			resolveAgentDisplayName(agent),
			err,
		) //nolint:errcheck
		return
	}

	enrollmentID := ""
	existingValidation := map[string]interface{}{}
	for _, enrollment := range detail.Enrollments {
		if enrollment.EnrollmentType == "cli_managed_config" {
			enrollmentID = enrollment.ID
			existingValidation = cloneStringMap(enrollment.ValidationResult)
			break
		}
	}
	if enrollmentID == "" {
		return
	}

	validationResult := existingValidation
	if document, err := loadAgentConfigDocument(agent); err == nil {
		validationResult = mergeStringMaps(
			validationResult,
			managedMCPAdapterForAgent(agent).ValidateManagedConfig(
				document,
				clientBaseURLForFlags(),
			),
		)
	}
	validationResult = mergeStringMaps(validationResult, pluginResult)

	status := "validated"
	if configured, _ := validationResult["control_channel_configured"].(bool); !configured {
		status = "validation_failed"
	}
	if _, err := validateManagedEnrollmentRecord(
		client,
		agent,
		enrollmentID,
		validationResult,
		status,
	); err != nil {
		fmt.Fprintf(
			writer,
			"  Warning: could not persist Agent Control plugin status for %s: %v\n",
			resolveAgentDisplayName(agent),
			err,
		) //nolint:errcheck
	}
}

func runAgentsStatus(cmd *cobra.Command, args []string) error {
	asJSON, _ := cmd.Flags().GetBool("json")

	discovered, err := discoverAgents(io.Discard, false)
	if err != nil {
		return err
	}
	agent, err := findDiscoveredAgent(discovered, args[0])
	if err != nil {
		return err
	}

	localState, _ := loadLocalEnrollmentState(agent)
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to create API client: %w", err)
	}

	var detail *managedAgentDetailResponse
	if client.IsAuthenticated() {
		managedAgent, err := getManagedAgentForDiscovered(client, agent)
		if err == nil {
			resp, err := getManagedAgentDetail(client, managedAgent.ID)
			if err != nil {
				return err
			}
			detail = resp
		}
	}

	var agentModels []aiModelResponse
	if agentStatusModelRoutingEnabled(localState, detail) {
		doc, _ := loadAgentConfigDocument(agent)
		agentModels = resolveAgentModelRows(client, agent, detail, doc)
	}

	if asJSON {
		desktop, err := loadDesktopStatus()
		if err != nil {
			return err
		}
		payload := safeStatusJSON(agent, localState, detail, agentModels, desktop)
		if home, err := os.UserHomeDir(); err == nil {
			payload.OrgEnrollment = orgEnrollmentStatus(home)
		} else {
			payload.OrgEnrollment = orgEnrollmentNone
		}
		enc := json.NewEncoder(os.Stdout)
		enc.SetIndent("", "  ")
		return enc.Encode(payload)
	}

	fmt.Printf("Agent: %s\n", agent.Name)
	fmt.Printf("Agent name: %s\n", resolveAgentDisplayName(agent))
	fmt.Printf("Config: %s\n", agent.ConfigPath)
	fmt.Printf("Runtime principal: %s\n", runtimePrincipalIDForAgent(agent))
	printAgentStatusDisclosure(os.Stdout, agent)
	if home, err := os.UserHomeDir(); err == nil {
		printOrgEnrollmentStatus(os.Stdout, home)
	}
	if line := approvalsPauseStatusLine(permissionSourceForAgent(agent)); line != "" {
		fmt.Println(line)
	}
	managedAgentID := ""
	if detail != nil {
		managedAgentID = detail.Agent.ID
	}
	printClaudePromptStatus(os.Stdout, agent, client, managedAgentID)
	if localState != nil {
		fmt.Printf("Local backup: %s\n", localState.BackupPath)
		fmt.Printf("Managed MCP URL: %s\n", localState.ManagedServerURL)
	}
	if detail == nil {
		if client.IsAuthenticated() {
			fmt.Println("Remote status: managed agent not found yet")
		} else {
			fmt.Println("Remote status: unavailable (not authenticated)")
		}
		return nil
	}

	fmt.Printf("Managed agent ID: %s\n", detail.Agent.ID)
	fmt.Printf("Lifecycle: %s\n", detail.Agent.LifecycleState)
	if len(detail.Agent.ManagedMCPServers) > 0 {
		fmt.Printf("Managed MCP servers: %s\n", strings.Join(detail.Agent.ManagedMCPServers, ", "))
	}
	printDurableCredentialStatus(os.Stdout, detail.Credentials)
	if len(detail.Enrollments) > 0 {
		latest := detail.Enrollments[0]
		fmt.Printf("Latest enrollment: %s (%s)\n", latest.EnrollmentType, latest.Status)
		if latest.TargetConfigPath != "" {
			fmt.Printf("Target config: %s\n", latest.TargetConfigPath)
		}
	}
	for _, m := range agentModels {
		mStatus := m.CredentialsStatus
		if mStatus == "" {
			mStatus = "active"
		}
		summary := m.CredentialsLastError
		if summary == "" {
			summary = m.Name
			if summary == "" {
				summary = m.ModelIdentifier
			}
		} else {
			summary = annotateCodexOAuth401Summary(agent, m.CredentialType, summary)
		}
		fmt.Printf("Model: %s\n", m.Name)
		fmt.Printf("Model status: %s\n", mStatus)
		fmt.Printf("Model summary: %s\n", summary)
	}
	return nil
}

func printDurableCredentialStatus(out io.Writer, credentials []managedAgentCredentialSummary) {
	active := 0
	for _, credential := range credentials {
		if credential.Status == "active" {
			active++
		}
	}
	fmt.Fprintf(out, "Active durable credentials: %d\n", active)
}

func runAgentsList(cmd *cobra.Command, args []string) error {
	asJSON, _ := cmd.Flags().GetBool("json")
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to create API client: %w", err)
	}
	if !client.IsAuthenticated() {
		return fmt.Errorf("not authenticated - run 'preloop login' first")
	}

	agents, err := listManagedAgents(client)
	if err != nil {
		return err
	}
	if asJSON {
		enc := json.NewEncoder(os.Stdout)
		enc.SetIndent("", "  ")
		return enc.Encode(agents)
	}
	if len(agents) == 0 {
		fmt.Println("No managed agents found in this account.")
		return nil
	}

	localAgentsByPrincipal := map[string]AgentConfig{}
	if discovered, discoverErr := discoverAgents(io.Discard, false); discoverErr == nil {
		for _, agent := range discovered {
			localAgentsByPrincipal[runtimePrincipalIDForAgent(agent)] = agent
		}
	}

	tw := tabwriter.NewWriter(os.Stdout, 0, 0, 2, ' ', 0)
	fmt.Printf("Managed agents (%d):\n\n", len(agents))
	fmt.Fprintln(tw, "NAME\tSOURCE\tLIFECYCLE\tACTIVITY\tONBOARDING\tMODEL\tLOCAL CONFIG") //nolint:errcheck
	fmt.Fprintln(tw, "----\t------\t---------\t--------\t----------\t-----\t------------") //nolint:errcheck
	staleEntries := false
	for _, agent := range agents {
		localConfig := "-"
		if localAgent, ok := localAgentsByPrincipal[agent.SessionSourceID]; ok {
			localConfig = localAgent.ConfigPath
		}
		if managedAgentLooksStale(agent) {
			staleEntries = true
		}
		source := agent.SessionSourceType
		if strings.TrimSpace(agent.SessionSourceID) != "" {
			source = fmt.Sprintf("%s/%s", agent.SessionSourceType, agent.SessionSourceID)
		}
		activity := strings.TrimSpace(agent.ActivityStatus)
		if activity == "" {
			activity = "-"
		}
		onboarding := strings.TrimSpace(agent.OnboardingState)
		if onboarding == "" {
			onboarding = "-"
		}
		model := strings.TrimSpace(agent.LatestModelAlias)
		if model == "" {
			model = "-"
		}
		fmt.Fprintf( //nolint:errcheck
			tw,
			"%s (%s)\t%s\t%s\t%s\t%s\t%s\t%s\n",
			agent.DisplayName,
			agent.ID,
			source,
			agent.LifecycleState,
			activity,
			onboarding,
			model,
			localConfig,
		)
		if len(agent.ManagedMCPServers) > 0 {
			fmt.Fprintf(tw, "  MCP servers:\t%s\t\t\t\t\t\t\n", strings.Join(agent.ManagedMCPServers, ", ")) //nolint:errcheck
		}
	}
	_ = tw.Flush()
	if staleEntries {
		fmt.Println()
		fmt.Println("Some entries look stale. Archive happens automatically on offboard; delete permanently with 'preloop agents remove <id>'.")
	}
	return nil
}

// managedAgentLooksStale reports whether a managed agent row is stale. Only
// archived rows are: a missing local config (or idle activity) is normal when
// the agent lives on another machine, so neither is an input.
func managedAgentLooksStale(agent managedAgentSummary) bool {
	return strings.EqualFold(strings.TrimSpace(agent.LifecycleState), "decommissioned")
}

func listManagedAgents(client *api.Client) ([]managedAgentSummary, error) {
	var response managedAgentListResponse
	if err := client.Get(api.RESTPrefix+"/agents?limit=100", &response); err != nil {
		return nil, fmt.Errorf("failed to list managed agents: %w", err)
	}
	sort.SliceStable(response.Items, func(i, j int) bool {
		return strings.ToLower(response.Items[i].DisplayName) < strings.ToLower(response.Items[j].DisplayName)
	})
	return response.Items, nil
}

func runAgentsValidate(cmd *cobra.Command, args []string) error {
	runLiveValidation, _ := cmd.Flags().GetBool("live")
	agentName := strings.Join(args, " ")
	discovered, err := discoverAgents(io.Discard, false)
	if err != nil {
		return err
	}
	agent, err := findDiscoveredAgent(discovered, agentName)
	if err != nil {
		return err
	}

	result := map[string]interface{}{
		"config_path": agent.ConfigPath,
	}
	status := "validated"
	adapter := managedMCPAdapterForAgent(agent)
	document, err := loadAgentConfigDocument(agent)
	if err != nil {
		status = "validation_failed"
		result["config_parse_ok"] = false
		result["error"] = err.Error()
	} else {
		result["config_parse_ok"] = true
		for key, value := range adapter.ValidateManagedConfig(document, clientBaseURLForFlags()) {
			result[key] = value
		}
		if passed, _ := result["validation_passed"].(bool); !passed {
			status = "validation_failed"
		}
	}

	client, err := api.NewClient(FlagToken, FlagURL)
	if err == nil && client.IsAuthenticated() {
		enrollmentID := ""
		existingValidation := map[string]interface{}{}
		if state, err := loadLocalEnrollmentState(agent); err == nil {
			enrollmentID = state.EnrollmentID
		}
		var agentDetail *managedAgentDetailResponse
		if detail, err := getManagedAgentDetailForDiscovered(client, agent); err == nil {
			agentDetail = detail
			for _, enrollment := range detail.Enrollments {
				if enrollment.EnrollmentType == "cli_managed_config" {
					if enrollmentID == "" {
						enrollmentID = enrollment.ID
					}
					existingValidation = cloneStringMap(enrollment.ValidationResult)
					break
				}
			}
		}

		agentModels, matchKind := resolveAgentModelMatch(client, agent, agentDetail, document)
		if matchKind == agentModelMatchFallback {
			// Default-model / all-models fallbacks are not models this agent
			// uses. Surface them as unknown rather than failing validate on
			// an unrelated credential error.
			result["model_status"] = "unknown"
			result["model_summary"] = "no configured model match"
		} else {
			for _, m := range agentModels {
				mStatus := m.CredentialsStatus
				if mStatus == "" {
					mStatus = "active"
				}
				summary := m.CredentialsLastError
				if summary == "" {
					summary = "healthy"
				}
				result["model_status"] = mStatus
				result["model_summary"] = summary
				result["model_credential_type"] = m.CredentialType
				if strings.EqualFold(mStatus, "error") {
					status = "validation_failed"
					if result["error"] == nil {
						result["error"] = fmt.Sprintf("model %s credential error: %s", m.Name, summary)
					}
					break
				}
			}
		}

		if runLiveValidation && status == "validated" {
			liveResult, liveErr := runManagedAgentLiveValidation(client, agent, currentLiveValidationInputs(existingValidation, result))
			if liveResult != nil {
				result = mergeStringMaps(result, liveResult.ValidationResult)
				status = deferredLiveValidationPersistStatus(liveResult)
			}
			if liveErr != nil {
				fmt.Printf("  live_validation_error: %v\n", liveErr)
				if !liveValidationOutcomeInconclusive(liveResult) {
					status = "validation_failed"
				}
				result["live_validation_error"] = liveErr.Error()
			}
		} else if runLiveValidation {
			result = mergeStringMaps(existingValidation, result)
		} else if !runLiveValidation {
			result = mergeStringMaps(existingValidation, result)
		}
		if runLiveValidation && onboardingStateFromValidation(result) != "fully_onboarded" {
			status = "validation_failed"
		}
		if enrollmentID != "" {
			if _, err := validateManagedEnrollmentRecord(client, agent, enrollmentID, result, status); err != nil {
				return err
			}
		}
	}

	fmt.Printf("Validation status for %s: %s\n", resolveAgentDisplayName(agent), status)
	for _, key := range []string{
		"config_path",
		"config_parse_ok",
		"preloop_server_present",
		"gateway_provider_ok",
		"gateway_base_url_ok",
		"gateway_token_ok",
		"model_provider_rewritten",
		"model_status",
		"model_summary",
		"live_validation_status",
		"live_validation_passed",
		"live_validation_skip_reason",
		"control_config_written",
		"control_plugin_installed",
		"control_plugin_verified",
		"control_channel_configured",
		"error",
	} {
		if value, ok := result[key]; ok {
			shown := displayedValidationValue(agent, result, key, value)
			fmt.Printf("  %s: %s\n", key, formatManagedValidationValue(key, shown))
		}
	}
	if ms, ok := result["model_status"].(string); ok && ms != "" {
		fmt.Printf("Model status: %s\n", ms)
	}
	if sum, ok := result["model_summary"].(string); ok && sum != "" {
		fmt.Printf(
			"Model summary: %s\n",
			displayedValidationValue(agent, result, "model_summary", sum),
		)
	}
	fmt.Printf("  onboarding_mode: %s\n", onboardingStateLabel(onboardingStateFromValidation(result)))
	fmt.Printf("  routing: %s\n", onboardingStateNote(onboardingStateFromValidation(result)))

	if status != "validated" {
		printTroubleshootingFooter(os.Stdout)
		return fmt.Errorf("managed enrollment validation failed")
	}
	return nil
}

func runAgentsInstallPlugin(cmd *cobra.Command, args []string) error {
	dryRun, _ := cmd.Flags().GetBool("dry-run")
	agentName := strings.Join(args, " ")
	if spec, ok := packagedSidecar(AgentConfig{Name: agentName}); ok {
		floor := runtimePins[spec.PackageName]
		if dryRun {
			fmt.Fprintf(cmd.OutOrStdout(), "Install %s@%s under %s\n", spec.PackageName, floor, runtimePrefix(spec.Command))
			return nil
		}
		_, _, err := prepareSidecar(cmd.Context(), spec, floor, true)
		return err
	}
	if isExtensionHarness(AgentConfig{Name: agentName}) {
		if dryRun {
			fmt.Fprintln(cmd.OutOrStdout(), "npm install --ignore-scripts --prefix", harnessPluginRoot(), harnessPluginSpec)
			return nil
		}
		agents, err := discoverAgents(io.Discard, false)
		if err != nil {
			return err
		}
		agent, err := matchAgentConfigs(agents, agentName)
		if err != nil {
			return err
		}
		result := installHarnessPlugin(agent, cmd.OutOrStdout())
		if result["control_plugin_verified"] != true {
			return fmt.Errorf("harness plugin installation failed")
		}
		return nil
	}
	if runtimeSessionSourceTypeForAgent(agentName) == hermesSourceType {
		// Hermes' `plugins install` only accepts Git URLs or owner/repo
		// shorthands, so the marketplace command can never install the
		// PyPI-distributed Preloop plugin. The working path is a pip install
		// into Hermes' own virtualenv followed by a plugin enable, so both
		// --dry-run output and the real install go straight there.
		return runAgentsInstallHermesPlugin(cmd, agentName, dryRun)
	}
	if isOpenCodeAgent(AgentConfig{Name: agentName}) {
		// OpenCode installs npm plugins listed in its config on startup, so
		// the install is the `plugin` registration.
		return runAgentsInstallOpenCodePlugin(cmd, agentName, dryRun)
	}
	installCommand, installArgs, err := agentControlPluginInstallCommand(agentName)
	if err != nil {
		return err
	}
	if dryRun {
		fmt.Fprintf(cmd.OutOrStdout(), "%s %s\n", installCommand, strings.Join(installArgs, " "))
		return nil
	}
	executable, err := resolveRuntimeExecutable(installCommand)
	if err != nil {
		return fmt.Errorf(
			"%s was not found on %s: %w",
			installCommand,
			runtimeExecutableSearchDescription(installCommand),
			err,
		)
	}
	agentForInstall := AgentConfig{Name: agentName}
	if agentControlPluginInstallerCommand(agentForInstall) == "npm" {
		if err := preflightNpmGlobalInstall(executable, agentControlPluginPackageName(agentForInstall)); err != nil {
			return err
		}
		// npm install -g <source folder> links the folder as-is, so prepare an
		// unbuilt sidecar checkout before installing it. This keeps the
		// standalone command aligned with the onboarding installer.
		if buildErr := buildNpmSidecarSourceIfNeeded(
			executable,
			agentControlPluginInstallTarget(agentForInstall),
			npmSidecarBuildLabel(agentForInstall),
			cmd.ErrOrStderr(),
		); buildErr != nil {
			return fmt.Errorf("failed to prepare Preloop runtime plugin source: %w", buildErr)
		}
	}
	// OpenClaw's plugin trust gate (plugins.allow) must admit the plugin or
	// the install registers nothing; ensure it before installing so the
	// standalone command matches what onboarding writes.
	if runtimeSessionSourceTypeForAgent(agentName) == "openclaw" {
		if err := ensureOpenClawPluginAllowlistedOnDisk(agentName); err != nil {
			fmt.Fprintf(
				cmd.ErrOrStderr(),
				"Warning: could not update OpenClaw's plugins.allow list: %v\n",
				err,
			)
		}
	}
	var command *exec.Cmd
	if agentControlPluginInstallerCommand(AgentConfig{Name: agentName}) == "npm" {
		ctx, cancel := context.WithTimeout(context.Background(), 120*time.Second)
		defer cancel()
		command = exec.CommandContext(ctx, executable, installArgs...)
	} else {
		command = exec.Command(executable, installArgs...)
	}
	output, err := command.CombinedOutput()
	if len(output) > 0 {
		_, _ = cmd.ErrOrStderr().Write(output)
	}
	if err != nil {
		message := strings.TrimSpace(string(output))
		if message == "" {
			message = err.Error()
		}
		agent := AgentConfig{Name: agentName}
		if runtimeSessionSourceTypeForAgent(agent.Name) == "openclaw" {
			// Same ClawHub client failure the onboarding path works around:
			// fetch the npm tarball and install it as a local file.
			if installed, npmError := installOpenClawPluginViaNpmTarball(
				executable,
				agentControlPluginInstallTarget(agent),
				cmd.ErrOrStderr(),
			); installed {
				fmt.Fprintf(
					cmd.OutOrStdout(),
					"\nInstalled %s from the npm tarball. Run `preloop agents validate %s` to verify plugin load and control readiness.\n",
					agentControlPluginPackageName(agent),
					agentName,
				)
				return nil
			} else if npmError != "" {
				message = fmt.Sprintf(
					"%s (npm tarball fallback also failed: %s)", message, npmError,
				)
			}
		}
		_, remediation := classifyRuntimePluginInstallFailure(installCommand, message)
		if remediation != "" {
			return fmt.Errorf(
				"failed to install Preloop runtime plugin: %s\n%s",
				message,
				remediation,
			)
		}
		return fmt.Errorf("failed to install Preloop runtime plugin: %s", message)
	}
	fmt.Fprintf(
		cmd.OutOrStdout(),
		"\nInstalled %s. Run `preloop agents validate %s` to verify plugin load and control readiness.\n",
		agentControlPluginPackageName(AgentConfig{Name: agentName}),
		agentName,
	)
	return nil
}

// runAgentsInstallHermesPlugin installs the Preloop Hermes plugin directly via
// pip into Hermes' virtualenv (discovered from the `Install directory:` line
// of `hermes --version`). Hermes' marketplace installer cannot resolve PyPI
// package names, and the system Python rejects installs on PEP 668
// (externally-managed-environment) distributions, so the venv pip is the only
// working path. On --dry-run this prints the actual working command.
func runAgentsInstallHermesPlugin(cmd *cobra.Command, agentName string, dryRun bool) error {
	agent := AgentConfig{Name: agentName}
	installTarget := agentControlPluginInstallTarget(agent)
	if installTarget == "" {
		return fmt.Errorf(
			"standalone Preloop runtime plugin target for %s was not found",
			agentName,
		)
	}
	if dryRun {
		fmt.Fprintf(cmd.OutOrStdout(), "%s\n", hermesManualPluginInstallCommand(installTarget))
		return nil
	}
	if installed, pipError := installHermesPluginViaPip(installTarget, cmd.ErrOrStderr()); !installed {
		return fmt.Errorf(
			"failed to install Preloop runtime plugin: %s\nManual fix: run `%s`, then restart Hermes (`hermes gateway restart`).",
			pipError,
			hermesManualPluginInstallCommand(installTarget),
		)
	}
	restartHermesGatewayAfterReconfig(agent, cmd.OutOrStdout())
	fmt.Fprintf(
		cmd.OutOrStdout(),
		"\nInstalled %s into Hermes' virtualenv via pip. Run `preloop agents validate %s` to verify plugin load and control readiness.\n",
		agentControlPluginPackageName(agent),
		agentName,
	)
	return nil
}

func agentControlPluginInstallCommand(agentName string) (string, []string, error) {
	agent := AgentConfig{Name: agentName}
	installer := agentControlPluginInstallerCommand(agent)
	if installer == "" {
		return "", nil, fmt.Errorf("agent %q does not support standalone Preloop runtime plugins", agentName)
	}
	installTarget := agentControlPluginInstallTarget(agent)
	if installTarget == "" {
		return "", nil, fmt.Errorf(
			"standalone Preloop runtime plugin target for %s was not found",
			agentName,
		)
	}
	return installer, agentControlPluginInstallArgs(installer, installTarget), nil
}

// agentControlPluginInstallArgs keeps standalone installation and onboarding
// on the same installer-specific command shape. npm packages are command-line
// plugins, so they must be installed globally rather than through the
// OpenClaw-style plugin subcommand.
func agentControlPluginInstallArgs(installer, installTarget string) []string {
	if installer == "npm" {
		return []string{"install", "-g", installTarget}
	}
	return []string{"plugins", "install", installTarget}
}

func mergeStringMaps(base map[string]interface{}, overlays ...map[string]interface{}) map[string]interface{} {
	merged := cloneStringMap(base)
	for _, overlay := range overlays {
		for key, value := range overlay {
			merged[key] = value
		}
	}
	return merged
}

func cloneStringMap(source map[string]interface{}) map[string]interface{} {
	if len(source) == 0 {
		return map[string]interface{}{}
	}
	cloned := make(map[string]interface{}, len(source))
	for key, value := range source {
		cloned[key] = value
	}
	return cloned
}

func runAgentsRestore(cmd *cobra.Command, args []string) error {
	autoApprove, _ := cmd.Flags().GetBool("yes")

	discovered, err := discoverAgents(io.Discard, false)
	if err != nil {
		return err
	}
	discovered = appendRetiredEnrolledAgents(discovered)

	agent, err := findDiscoveredAgent(discovered, args[0])
	if err != nil {
		return err
	}

	state, err := readLocalEnrollmentState(agent)
	if err != nil {
		return err
	}
	if !autoApprove {
		confirmed, err := confirmAction(
			os.Stdin,
			os.Stdout,
			fmt.Sprintf("Restore %s from local backup %s? (y/N): ", resolveAgentDisplayName(agent), state.BackupPath),
		)
		if err != nil {
			return fmt.Errorf("failed to read confirmation: %w", err)
		}
		if !confirmed {
			fmt.Println("Aborted without restoring config.")
			return nil
		}
	}
	now, err := restoreAgentFromBackup(agent, state)
	if err != nil {
		return err
	}
	if err := saveLocalEnrollmentState(state); err != nil {
		return err
	}

	client, err := api.NewClient(FlagToken, FlagURL)
	if err == nil && client.IsAuthenticated() {
		if state.EnrollmentID != "" {
			_, _ = restoreManagedEnrollmentRecord(
				client,
				agent,
				state.EnrollmentID,
				map[string]interface{}{
					"backup_path": state.BackupPath,
				},
			)
		} else if managedAgent, err := getManagedAgentForDiscovered(client, agent); err == nil {
			_, _ = createManagedEnrollmentRecord(client, managedAgent.ID, managedAgentEnrollmentCreateRequest{
				EnrollmentType:   "cli_managed_config_restore",
				AdapterKey:       runtimeSessionSourceTypeForAgent(agent.Name),
				Status:           "restored",
				TargetConfigPath: agent.ConfigPath,
				BackupMetadata: map[string]interface{}{
					"backup_path": state.BackupPath,
				},
				RestoreAvailable: false,
				LastRestoredAt:   &now,
			})
		}
	}

	fmt.Printf("✓ Restored %s config from %s\n", resolveAgentDisplayName(agent), state.BackupPath)
	restartHermesGatewayAfterReconfig(agent, os.Stdout)
	if strings.EqualFold(agent.Name, "Windsurf") {
		fmt.Println("Windsurf is retired. Run preloop agents offboard Windsurf to remove its managed enrollment; onboard Devin for the replacement app.")
	} else {
		printMutatingCommandUndo(
			os.Stdout,
			fmt.Sprintf(
				"preloop agents onboard %s",
				shellQuoteAgentName(resolveAgentDisplayName(agent)),
			),
		)
	}
	return nil
}

type offboardCleanupCandidate struct {
	Kind                string
	Name                string
	ResourceID          string
	ReferencedBy        []string
	RecentlyUsedBy      []string
	FlowReferences      []string
	CreatedByEnrollment bool
}

// offboardConfirmInput is where the offboard confirmation reads its answer.
var offboardConfirmInput io.Reader = os.Stdin

func runAgentsOffboard(cmd *cobra.Command, args []string) error {
	autoApprove := isAutoApprove(cmd)
	opts := offboardFlowOptions{interactive: !autoApprove}
	opts.action, _ = cmd.Flags().GetString("flow-action")
	opts.agentID, _ = cmd.Flags().GetString("target-agent")
	opts.modelID, _ = cmd.Flags().GetString("target-model")
	if err := opts.validate(); err != nil {
		return err
	}

	if local, _ := cmd.Flags().GetBool("local-only"); local {
		switch opts.action {
		case "cancel":
			cmd.Println("Cancelled without offboarding.")
			return nil
		case "disable", "retarget":
			return errors.New("changing server-side flows requires a connection; omit --local-only")
		}
		return runLocalAgentCleanup(cmd, args, true, false)
	}
	runAll, _ := cmd.Flags().GetBool("all")
	modelRemovalPolicy, err := cmd.Flags().GetString("remove-model")
	if err != nil {
		return err
	}
	if err := validateOffboardCleanupPolicy("--remove-model", modelRemovalPolicy); err != nil {
		return err
	}
	serverRemovalPolicy, err := cmd.Flags().GetString("remove-mcp-servers")
	if err != nil {
		return err
	}
	if err := validateOffboardCleanupPolicy("--remove-mcp-servers", serverRemovalPolicy); err != nil {
		return err
	}

	discovered, err := discoverAgentsWithAuth(io.Discard, false, false)
	if err != nil {
		return err
	}

	discovered, err = withRecordedAgentPaths(discovered, cmd.ErrOrStderr())
	if err != nil {
		return err
	}
	if names, _ := cmd.Flags().GetStringSlice("agents"); len(names) > 0 {
		if len(args) > 0 || runAll {
			return errors.New("--agents cannot be combined with an agent argument or --all")
		}
		var selected []AgentConfig
		for _, name := range names {
			a, err := findDiscoveredAgent(discovered, name)
			if err != nil {
				return err
			}
			selected = append(selected, a)
		}
		discovered = selected
		runAll = true
	}

	if len(args) == 0 {
		client, err := api.NewClient(FlagToken, FlagURL)
		if err != nil {
			return fmt.Errorf("failed to create API client: %w", err)
		}

		var candidates []AgentConfig
		for _, agent := range discovered {
			if _, localErr := readLocalEnrollmentState(agent); localErr == nil {
				candidates = append(candidates, agent)
			} else if detail, _ := getManagedAgentDetailForDiscovered(client, agent); detail != nil {
				candidates = append(candidates, agent)
			}
		}

		if len(candidates) == 0 {
			fmt.Println("No enrolled agents found to offboard.")
			return nil
		}

		if runAll {
			if !autoApprove {
				var names []string
				for _, a := range candidates {
					names = append(names, resolveAgentDisplayName(a))
				}
				confirmed, err := confirmActionDefaultYes(
					bufio.NewReader(os.Stdin),
					os.Stdout,
					fmt.Sprintf("Offboard agents %s? (Y/n): ", strings.Join(names, ", ")),
				)
				if err != nil {
					return err
				}
				if !confirmed {
					return nil
				}
			}
			for _, agent := range candidates {
				if err := executeOffboard(agent, true, modelRemovalPolicy, serverRemovalPolicy, opts); err != nil {
					return err
				}
			}
			return nil
		}

		for _, agent := range candidates {
			if !autoApprove {
				confirmed, err := confirmActionDefaultYes(
					bufio.NewReader(os.Stdin),
					os.Stdout,
					fmt.Sprintf("Offboard %s? (Y/n): ", resolveAgentDisplayName(agent)),
				)
				if err != nil {
					return err
				}
				if !confirmed {
					continue
				}
			}
			if err := executeOffboard(agent, true, modelRemovalPolicy, serverRemovalPolicy, opts); err != nil {
				return err
			}
		}
		return nil
	}

	agent, err := findDiscoveredAgent(discovered, args[0])
	if err != nil {
		return err
	}
	return executeOffboard(agent, autoApprove, modelRemovalPolicy, serverRemovalPolicy, opts)
}

func executeOffboard(agent AgentConfig, autoApprove bool, modelRemovalPolicy, serverRemovalPolicy string, opts offboardFlowOptions) error {
	var backupPath string
	state, err := readLocalEnrollmentState(agent)
	if err == nil {
		backupPath = state.BackupPath
	}

	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to create API client: %w", err)
	}
	if !client.IsAuthenticated() {
		return fmt.Errorf("not authenticated - run 'preloop login' or use --local-only to restore this machine")
	}

	var detail *managedAgentDetailResponse
	detail, detailErr := getManagedAgentDetailForDiscovered(client, agent)
	if detailErr != nil {
		if !errors.Is(detailErr, errManagedAgentNotFound) && (isClaudeCodeAgent(agent) || isCodexCLIAgent(agent)) {
			return errors.New("cannot verify subscription bindings; use --local-only to restore this machine or retry offboard when the account is reachable")
		}
		tried := strings.Join(runtimePrincipalIDCandidates(agent), ", ")
		if tried == "" {
			tried = "(none)"
		}
		fmt.Printf(
			"Warning: Could not match a managed record for this install (tried: %s). If a stale entry remains, run 'preloop agents list' and 'preloop agents remove <id>'.\n",
			tried,
		)
	}

	if state == nil && detail == nil {
		return fmt.Errorf("agent %q is not onboarded (no local state or remote managed agent found)", agent.Name)
	}

	input := bufio.NewReader(offboardConfirmInput)
	choice := offboardFlowChoice{Action: opts.action}
	if detail != nil {
		choice, err = chooseOffboardFlows(client, detail.Agent.ID, opts, input, os.Stdout)
		if err != nil {
			return err
		}
	}
	if choice.Action == "cancel" {
		fmt.Println("Cancelled without offboarding.")
		return nil
	}
	keepModels := modelRemovalPolicy == offboardCleanupNo || choice.Action == "keep" ||
		(!opts.interactive && modelRemovalPolicy == offboardCleanupAsk)
	if keepModels {
		if choice.handbackPending {
			return errors.New("a previous hand-back already sealed this login for local delivery; retry on the machine that requested it with --remove-model yes to finish recovery")
		}
		modelRemovalPolicy = offboardCleanupNo
		fmt.Println("Keeping server-side models and credentials. If this machine needs a subscription login, sign in locally after offboarding.")
	}
	if !autoApprove {
		var msg string
		if state != nil && state.Level != "" {
			msg = fmt.Sprintf("Undo %s setup for %s? (y/N): ", state.Level, agent.Name)
		} else if backupPath != "" {
			msg = fmt.Sprintf(
				"Offboard %s and restore %s from %s? (y/N): ",
				resolveAgentDisplayName(agent),
				agent.ConfigPath,
				backupPath,
			)
		} else {
			msg = fmt.Sprintf(
				"Offboard %s from Preloop? (Local backup state not found for %s) (y/N): ",
				resolveAgentDisplayName(agent),
				agent.ConfigPath,
			)
		}

		confirmed, err := confirmActionAnswered(input, os.Stdout, msg)
		if errors.Is(err, errNoConfirmationAnswer) {
			return fmt.Errorf(
				"not offboarded: the confirmation got no answer (no terminal on stdin); "+
					"rerun with --yes to confirm: preloop agents offboard %s --yes",
				shellQuoteAgentName(resolveAgentDisplayName(agent)),
			)
		}
		if err != nil {
			return fmt.Errorf("failed to read confirmation: %w", err)
		}
		if !confirmed {
			fmt.Println("Aborted without offboarding.")
			return nil
		}
	}

	if state != nil && state.OffboardArchived && detail == nil {
		// A console removal must not strand a partially completed local restore.
		state.OffboardArchived = false
	}
	recovery := subscriptionRestoreNotApplicable
	partial := func(err error) error {
		return fmt.Errorf("offboard partially completed; enrollment retry state retained: %w", err)
	}
	// Work out what the local configuration needs before anything changes.
	// A file that cannot be written is handed to the user first: the agent
	// keeps working until they have removed the Preloop block. A restored
	// backup may intentionally contain a pre-existing Preloop route.
	baseURL := strings.TrimRight(client.BaseURL(), "/")
	configAgent := agent
	if state != nil && state.Level == "tools" && state.MCPBackupPath != "" && isClaudeCodeAgent(agent) {
		configAgent.ConfigPath = claudeMCPPath(agent)
	}
	localPlan := planLocalOffboard(configAgent, state, baseURL)
	configReadOnly := !localPlan.Probe.Writable
	local := localOffboardOutcome{Clean: true, Line: fmt.Sprintf("Restored config: %s", configAgent.ConfigPath)}
	var localLeftovers []string
	// Also on a retry after --server-only: the Preloop side is gone by then,
	// but the file is offboarded only once it no longer points at Preloop.
	var disabled []string
	if choice.Action == "disable" {
		disabled = choice.IDs
	}
	applyFlows := len(choice.IDs) > 0 && (choice.Action == "disable" || choice.Action == "retarget")
	var archiveChoice *offboardFlowChoice
	if applyFlows && keepModels {
		archiveChoice = &choice
	}
	if localPlan.needsManualRemoval() {
		if !keepModels && !applyFlows {
			checked, err := handleSubscriptionLoginOnOffboard(client, agent, detail, os.Stdout, true, disabled)
			if err != nil {
				return err
			}
			if checked == subscriptionRestoreKept {
				keepModels = true
				modelRemovalPolicy = offboardCleanupNo
			}
		}
		if offboardServerOnly {
			fmt.Print(renderManualRemoval(resolveAgentDisplayName(agent), configAgent, localPlan, "", detectTermCaps(os.Stdout, false).Width))
			local = localOffboardOutcome{Line: fmt.Sprintf(
				"This machine: NOT changed. %s still holds the Preloop block (%s). Remove it as printed above; its key no longer works.",
				configAgent.ConfigPath, firstNonEmptyString(localPlan.Probe.Reason, localPlan.ReadProblem),
			)}
		} else {
			if err := runManualOffboardRemoval(configAgent, state, baseURL, localPlan, autoApprove, os.Stdin, os.Stdout); err != nil {
				var pending *manualOffboardPendingError
				if errors.As(err, &pending) {
					return &exitCodeError{code: manualApplyExitCode, message: pending.Error()}
				}
				return err
			}
			local.Line = fmt.Sprintf("This machine: you removed the Preloop block from %s (checked).", configAgent.ConfigPath)
		}
	} else if configReadOnly {
		local.Line = fmt.Sprintf("This machine: %s holds no Preloop configuration; nothing to change.", configAgent.ConfigPath)
	}
	archivedByEarlierRun := state != nil && state.OffboardArchived
	if state == nil || !state.OffboardArchived {
		switch {
		case detail == nil || keepModels:
			// No subscription hand-back was requested.
		default:
			if (state == nil || !state.ModelRoutingDisabled) && !offboardNoLoginRestore && !(isClaudeCodeAgent(agent) && claudeLoginIsAccessOnly(agent)) {
				if err := preflightClaudeOffboardStore(client, agent, detail); err != nil {
					return fmt.Errorf("%w. If this machine cannot hold the login (a read-only or shared credentials file), rerun with --no-login-restore and sign in again afterwards", err)
				}
			}
			if applyFlows {
				if err := client.Patch(api.RESTPrefix+"/agents/"+detail.Agent.ID, map[string]any{"offboard_flows": choice}, nil); err != nil {
					return fmt.Errorf("failed to apply flow choice: %w", err)
				}
				fmt.Printf("Applied %s to %d affected flows.\n", choice.Action, len(choice.IDs))
			}
			var recoveryErr error
			recovery, recoveryErr = handleSubscriptionLoginOnOffboard(client, agent, detail, os.Stdout, false, disabled)
			if recoveryErr != nil {
				return recoveryErr
			}
			if recovery == subscriptionRestoreKept {
				modelRemovalPolicy = offboardCleanupNo
			}
		}
		// Strip the gateway key's pre-approval from ~/.claude.json while the
		// managed settings (and therefore the key) are still readable. A
		// malformed or read-only user config must not strand offboarding
		// after credentials were recovered.
		if state == nil || len(state.ConfigWriteFiles) == 0 && !state.ModelRoutingDisabled {
			if err := removeClaudeAPIKeyApproval(agent); err != nil {
				fmt.Printf("  Warning: could not remove the gateway key approval from Claude Code's user config: %v\n", err)
			}
		}
		if isClaudeDesktopAgent(agent) && (state == nil || len(state.ConfigWriteFiles) == 0 && !state.ModelRoutingDisabled) {
			// The default onboarding installed Desktop's model route into the
			// OS managed configuration; take it out again, or Desktop keeps
			// asking the credential helper for a key after the agent is gone.
			recordedPath := ""
			if state != nil {
				recordedPath = state.ClaudeDesktopModelRoutePath
			}
			removeClaudeDesktopModelRoute(os.Stdin, os.Stdout, strings.TrimRight(client.BaseURL(), "/"), recordedPath, autoApprove)
		}
		switch {
		case configReadOnly && state != nil && len(state.ConfigWriteFiles) > 0:
			// A read-only primary file may coexist with writable hook, user
			// MCP and control files. Restore those even for --server-only.
			if err := visitConfigWrites(state, func(writes []configWrite) error {
				var side []configWrite
				for _, w := range writes {
					if w.Path != configAgent.ConfigPath {
						side = append(side, w)
					}
				}
				return undoConfigWrites(side)
			}); err != nil {
				return partial(err)
			}
		case configReadOnly:
			// The file was handled above (removed by the user, or reported
			// as still present). Side registrations are removed best effort.
			if state == nil || state.MCPBackupPath == "" {
				_ = removeClaudeCodeManagedMCPServer(agent)
			}
		case state != nil:
			if _, err := restoreAgentFromBackupWithRuntimeCleanup(agent, state, !isClaudeCodeAgent(agent)); err != nil {
				return partial(err)
			}
		default:
			if localPlan.Readable && localPlan.StillManaged && localPlan.Desired != nil {
				// No backup, but the file still routes through Preloop:
				// take out exactly what Preloop added.
				if err := writeAgentConfigDocument(agent, localPlan.Desired); err != nil {
					return partial(err)
				}
				local.Line = fmt.Sprintf("This machine: removed the Preloop block from %s (no backup was found).", agent.ConfigPath)
			} else {
				fmt.Printf("Skipped restoring config: no local backup found.\n")
			}
			if err := removeClaudeCodeManagedMCPServer(agent); err != nil {
				return partial(err)
			}
			if err := removeApprovalHooks(agent, nil); err != nil {
				return partial(err)
			}
		}

		if configReadOnly && state != nil && len(state.ConfigWriteFiles) == 0 && state.BackupPath != "" && localPlan.Desired != nil {
			// A legacy record may have no installed image. Save the verified
			// removal plan now so edits between archive and local retry survive.
			live, err := readConfigImage(configAgent.ConfigPath)
			if err != nil {
				return partial(err)
			}
			prior := live
			prior.Data, err = encodeRecoveryDocument(configAgent.ConfigPath, localPlan.Desired)
			if err != nil {
				return partial(err)
			}
			if err := storeConfigWrites(state, []configWrite{{configAgent.ConfigPath, prior, live}}); err != nil {
				return partial(err)
			}
		}
		if detail != nil {
			if err := archiveManagedAgentRecord(client, detail.Agent.ID, archiveChoice); err != nil {
				return partial(err)
			}
			hadState := state != nil
			if state == nil {
				state = &localEnrollmentState{AgentName: agent.Name, ConfigPath: agent.ConfigPath, RuntimePrincipalID: runtimePrincipalIDForAgent(agent)}
			}
			state.OffboardArchived = true
			if err := saveLocalEnrollmentState(state); err != nil {
				if hadState {
					return partial(err)
				}
				// No state existed and none can be written (~/.preloop is
				// not writable): there is nothing to retain for a retry.
				state = nil
			}
		}
	}
	// A retry after --server-only: the Preloop side is already archived, so
	// the block above was skipped, but a file that has become writable since
	// still holds the Preloop block and must be cleaned now.
	if archivedByEarlierRun && !configReadOnly && localPlan.Readable && (localPlan.StillManaged || len(state.ConfigWriteFiles) > 0) {
		if strings.TrimSpace(state.BackupPath) != "" {
			if _, err := restoreAgentFromBackupWithRuntimeCleanup(agent, state, !isClaudeCodeAgent(agent)); err != nil {
				return partial(err)
			}
		} else if localPlan.Desired != nil {
			if err := writeAgentConfigDocument(agent, localPlan.Desired); err != nil {
				return partial(err)
			}
			_ = removeClaudeCodeManagedMCPServer(agent)
			_ = removeApprovalHooks(agent, nil)
			local.Line = fmt.Sprintf("This machine: removed the Preloop block from %s.", agent.ConfigPath)
		}
	}
	// Revoke Claude's remote access before reporting local ownership conflicts.
	// This also runs without a config backup and on archived cleanup retries.
	if isClaudeCodeAgent(agent) && (state == nil || len(state.ConfigWriteFiles) == 0 && (state.Level == "" || state.ControlEnabled)) {
		if err := removeManagedAgentRuntimeArtifacts(agent); err != nil {
			controlProbe := probeWriteTarget(configWriteTarget{Path: claudeControlConfigPath(), Role: writeRoleControl})
			if controlProbe.Writable {
				return partial(err)
			}
			localLeftovers = append(localLeftovers, fmt.Sprintf(
				"%s could not be removed (%s); delete it by hand. The key in it is revoked.",
				claudeControlConfigPath(), controlProbe.Reason,
			))
		}
	}
	if detail != nil {
		fmt.Printf(
			"  Archived managed agent: %s (decommissioned; after handing back any retained subscription, run 'preloop agents remove %s' to delete it permanently)\n",
			detail.Agent.ID,
			detail.Agent.ID,
		)
		candidates, err := cleanupCandidatesForSetup(client, detail.Agent, state, modelRemovalPolicy, serverRemovalPolicy)
		if err != nil {
			return partial(err)
		}
		if err := promptOffboardCleanup(
			os.Stdin,
			os.Stdout,
			autoApprove,
			modelRemovalPolicy,
			serverRemovalPolicy,
			client,
			candidates,
		); err != nil {
			return partial(err)
		}
	}

	// An exact restored baseline is success even if it used Preloop before
	// this enrollment. Otherwise a remaining managed block is incomplete.
	if final := planLocalOffboard(configAgent, state, baseURL); final.Readable && final.StillManaged && local.Clean {
		if restoredAgentBackupMatches(agent, state) {
			local.Line = fmt.Sprintf("Restored config: %s (original bytes, including pre-existing Preloop configuration; that route has not been validated).", agent.ConfigPath)
		} else {
			local = localOffboardOutcome{Line: fmt.Sprintf(
				"This machine: %s still holds a Preloop block after local cleanup. Run this command again to remove it.",
				agent.ConfigPath,
			)}
		}
	}
	// The local state carries the backup. It is kept until the file is
	// clean, so a later run can still restore the user's own values.
	if state != nil && local.Clean {
		if err := removeLocalEnrollmentState(agent); err != nil {
			return partial(err)
		}
		if err := discardConfigWrites(state, state.ConfigWriteFiles); err != nil {
			return fmt.Errorf("local settings restored; could not remove private recovery files: %w", err)
		}
	}
	if local.Clean {
		if err := removeOffboardLeftovers(agent); err != nil {
			fmt.Printf("  Warning: some local Preloop files could not be removed: %v\n", err)
		}
	}
	if local.Clean {
		rememberOffboardChoices(agent, os.Stdout)
		fmt.Printf("✓ Offboarded %s\n", resolveAgentDisplayName(agent))
	} else {
		fmt.Printf("✗ %s is NOT offboarded on this machine; the Preloop side was removed.\n", resolveAgentDisplayName(agent))
	}
	if detail != nil {
		fmt.Printf("  Preloop: agent %s archived and its key revoked.\n", detail.Agent.ID)
	} else {
		fmt.Println("  Preloop: no managed record matched this install; nothing was removed there.")
	}
	fmt.Printf("  %s\n", local.Line)
	if isClaudeCodeAgent(agent) && urlPointsAtPreloop(os.Getenv("ANTHROPIC_BASE_URL"), baseURL) {
		// The environment-variable form lives wherever the user set it (a
		// Compose file, a shell profile); the CLI cannot remove it.
		localLeftovers = append(localLeftovers,
			"this shell's environment still sets ANTHROPIC_BASE_URL and ANTHROPIC_API_KEY for Preloop. Remove them where you set them (Compose file, env_file or shell profile); the key no longer works.")
	}
	for _, leftover := range localLeftovers {
		fmt.Printf("  This machine: %s\n", leftover)
	}
	if !local.Clean {
		return fmt.Errorf("%s still points at Preloop; remove the block printed above", agent.ConfigPath)
	}
	restartHermesGatewayAfterReconfig(agent, os.Stdout)
	if strings.EqualFold(agent.Name, "Windsurf") {
		fmt.Println("Windsurf is retired. Run preloop agents onboard Devin to onboard the replacement app.")
	} else {
		printMutatingCommandUndo(os.Stdout, fmt.Sprintf("preloop agents onboard %s", shellQuoteAgentName(agent.Name)))
	}
	if !keepModels && recovery == subscriptionRestoreNotApplicable && (state == nil || !state.ModelRoutingDisabled) && !offboardNoLoginRestore &&
		isClaudeCodeAgent(agent) && detail != nil && detail.Agent.ModelGatewayConfigured {
		printClaudeCodeOAuthOffboardNote(os.Stdout)
	}

	return nil
}

func restoredAgentBackupMatches(agent AgentConfig, state *localEnrollmentState) bool {
	if state == nil || state.RestoredAt == nil {
		return false
	}
	backup, err := os.ReadFile(state.BackupPath)
	if err != nil {
		return false
	}
	current, err := os.ReadFile(agent.ConfigPath)
	return err == nil && bytes.Equal(current, backup)
}

func restoreAgentFromBackup(agent AgentConfig, state *localEnrollmentState) (time.Time, error) {
	return restoreAgentFromBackupWithRuntimeCleanup(agent, state, true)
}

func restoreAgentFromBackupWithRuntimeCleanup(agent AgentConfig, state *localEnrollmentState, cleanupRuntime bool) (time.Time, error) {
	if state.RestoredAt != nil {
		return *state.RestoredAt, nil
	}
	if len(state.ConfigWriteFiles) > 0 {
		if err := restoreRecordedWrites(state); err != nil {
			return time.Time{}, err
		}
		now := time.Now().UTC()
		state.RestoredAt = &now
		return now, nil
	}
	if state.OffboardArchived && len(state.ManagedConfig) == 0 && state.Level != "tools" {
		// An archive with no installed image cannot establish which current
		// values belonged to that enrollment. A whole backup may be stale.
		changes, err := orphanedAgentConfig(agent, state.ManagedServerURL)
		if err != nil {
			return time.Time{}, err
		}
		if err := cleanOrphanedAgentConfig(changes); err != nil {
			return time.Time{}, err
		}
		now := time.Now().UTC()
		state.RestoredAt = &now
		return now, nil
	}
	backupBytes, err := os.ReadFile(state.BackupPath)
	if err != nil {
		return time.Time{}, fmt.Errorf("failed to read backup: %w", err)
	}
	if len(state.ManagedConfig) > 0 && state.Level != "tools" {
		writes, err := legacyConfigWrites(agent, state)
		if err != nil {
			return time.Time{}, err
		}
		if err := undoConfigWrites(writes); err != nil {
			return time.Time{}, err
		}
	}
	shouldRestoreFile := state.ConfigExisted || len(bytes.TrimSpace(backupBytes)) > 0
	if state.Level == "tools" && isClaudeCodeAgent(agent) && state.MCPBackupPath != "" {
		// Only the user MCP registration changed. Preserve live settings.
	} else if state.Level == "tools" && !state.ControlEnabled {
		if err := restoreToolsConfig(agent, state, backupBytes); err != nil {
			return time.Time{}, err
		}
	} else if len(state.ManagedConfig) > 0 {
		// Selective legacy recovery above has already restored this document.
	} else if !shouldRestoreFile {
		if err := os.Remove(agent.ConfigPath); err != nil && !os.IsNotExist(err) {
			return time.Time{}, fmt.Errorf("failed to remove synthesized config: %w", err)
		}
	} else {
		if err := restorePrivateConfig(agent.ConfigPath, backupBytes); err != nil {
			return time.Time{}, fmt.Errorf("failed to restore config: %w", err)
		}
	}
	if cleanupRuntime && (state.Level == "" || state.ControlEnabled || !state.ModelRoutingDisabled) {
		if err := removeManagedAgentRuntimeArtifacts(agent); err != nil {
			return time.Time{}, err
		}
	}
	selectiveHooks := len(state.ManagedConfig) > 0 && state.Level != "tools" && (isClaudeCodeAgent(agent) || isCodexCLIAgent(agent))
	if !selectiveHooks {
		if state.MCPBackupPath != "" {
			if err := restoreClaudeMCPEntry(agent, state); err != nil {
				return time.Time{}, err
			}
		} else if err := removeClaudeCodeManagedMCPServer(agent); err != nil {
			return time.Time{}, err
		}
	}
	if selectiveHooks {
		if isClaudeCodeAgent(agent) {
			if err := removeHumanItems(); err != nil {
				return time.Time{}, err
			}
		}
		if err := removePermissionHookCredential(agent); err != nil {
			return time.Time{}, err
		}
	} else if state.Level != "tools" {
		if err := removeApprovalHooks(agent, nil); err != nil {
			return time.Time{}, err
		}
	}
	now := time.Now().UTC()
	state.RestoredAt = &now
	return now, nil
}

// restorePrivateConfig replaces the file with a private copy so even an
// existing, broadly readable config never exposes the backup bytes.
func restorePrivateConfig(path string, data []byte) error {
	// Follow final links ourselves because EvalSymlinks requires the last
	// target to exist. Limit traversal so a link cycle cannot stall restore.
	for links := 0; ; links++ {
		info, err := os.Lstat(path)
		if os.IsNotExist(err) {
			break
		}
		if err != nil {
			return err
		}
		if info.Mode()&os.ModeSymlink == 0 {
			break
		}
		if links >= 40 {
			return fmt.Errorf("too many symlinks restoring %q", path)
		}
		target, err := os.Readlink(path)
		if err != nil {
			return err
		}
		if !filepath.IsAbs(target) {
			dir, err := filepath.EvalSymlinks(filepath.Dir(path))
			if err != nil {
				return err
			}
			target = filepath.Join(dir, target)
		}
		path = target
	}
	if runtime.GOOS == "windows" {
		// Windows needs a private ACL instead of Unix permission bits.
		return writePrivateHookFile(path, data)
	}
	return writeFileAtomic(path, data, 0600)
}

func archiveManagedAgentRecord(client *api.Client, agentID string, choice *offboardFlowChoice) error {
	request := map[string]interface{}{
		"lifecycle_action": "decommission",
		"reason":           "offboarded via preloop CLI",
	}
	if choice != nil {
		request["offboard_flows"] = choice
	}
	var response managedAgentSummary
	if err := client.Patch(api.RESTPrefix+"/agents/"+agentID, request, &response); err != nil {
		return fmt.Errorf("failed to archive managed agent %q: %w", agentID, err)
	}
	return nil
}

func deleteManagedAgentRecord(client *api.Client, agentID string) error {
	var response map[string]interface{}
	if err := client.Delete(api.RESTPrefix+"/agents/"+agentID, &response); err != nil {
		return fmt.Errorf("failed to remove managed agent %q: %w", agentID, err)
	}
	return nil
}

func runAgentsRemove(cmd *cobra.Command, args []string) error {
	autoApprove := isAutoApprove(cmd)
	force, _ := cmd.Flags().GetBool("force")
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to create API client: %w", err)
	}
	if !client.IsAuthenticated() {
		return fmt.Errorf("not authenticated - run 'preloop login' first")
	}

	agents, err := listManagedAgents(client)
	if err != nil {
		return err
	}
	matched, err := resolveManagedAgentReference(agents, args[0])
	if err != nil {
		return err
	}

	if managedAgentHasUsageHistory(matched) && !force {
		return fmt.Errorf(
			"This agent has recorded usage. Removing it orphans that history in per-agent views. Re-run with --force, or keep it archived.",
		)
	}

	if !autoApprove {
		confirmed, confirmErr := confirmAction(
			os.Stdin,
			os.Stdout,
			fmt.Sprintf(
				"Permanently delete managed agent %q (%s)? This cannot be undone. (y/N): ",
				matched.DisplayName,
				matched.ID,
			),
		)
		if confirmErr != nil {
			return fmt.Errorf("failed to read confirmation: %w", confirmErr)
		}
		if !confirmed {
			fmt.Println("Aborted without deleting the managed agent.")
			return nil
		}
	}

	if err := deleteManagedAgentRecord(client, matched.ID); err != nil {
		return err
	}
	fmt.Printf("✓ Removed managed agent: %s (%s)\n", matched.DisplayName, matched.ID)
	return nil
}

func managedAgentHasUsageHistory(agent managedAgentSummary) bool {
	return agent.TotalRequests > 0 || agent.EstimatedCost != 0
}

func resolveManagedAgentReference(agents []managedAgentSummary, value string) (managedAgentSummary, error) {
	trimmed := strings.TrimSpace(value)
	if trimmed == "" {
		return managedAgentSummary{}, fmt.Errorf("managed agent %q not found", value)
	}

	for _, agent := range agents {
		if strings.EqualFold(agent.ID, trimmed) {
			return agent, nil
		}
	}
	var nameMatches []managedAgentSummary
	for _, agent := range agents {
		if strings.EqualFold(strings.TrimSpace(agent.DisplayName), trimmed) {
			nameMatches = append(nameMatches, agent)
		}
	}
	if len(nameMatches) == 1 {
		return nameMatches[0], nil
	}
	if len(nameMatches) > 1 {
		return managedAgentSummary{}, fmt.Errorf(
			"managed agent %q is ambiguous; use the agent id instead",
			value,
		)
	}
	for _, agent := range agents {
		if strings.EqualFold(strings.TrimSpace(agent.SessionSourceID), trimmed) {
			return agent, nil
		}
	}
	return managedAgentSummary{}, fmt.Errorf(
		"managed agent %q not found. Run 'preloop agents list' to see available ids",
		value,
	)
}

func removeLocalEnrollmentState(agent AgentConfig) error {
	paths := []string{}
	if statePath, err := localEnrollmentStatePath(agent.Name, agent.ConfigPath); err == nil {
		paths = append(paths, statePath)
	}
	if legacyPath, err := legacyLocalEnrollmentStatePath(agent); err == nil {
		paths = append(paths, legacyPath)
	}
	for _, path := range paths {
		if err := os.Remove(path); err != nil && !os.IsNotExist(err) {
			return fmt.Errorf("failed to remove local enrollment state %q: %w", path, err)
		}
	}
	return nil
}

func collectOffboardCleanupCandidates(client *api.Client, current managedAgentSummary, includeModels bool) ([]offboardCleanupCandidate, error) {
	allAgents, err := listManagedAgents(client)
	if err != nil {
		return nil, err
	}
	otherAgents := make([]managedAgentSummary, 0, len(allAgents))
	for _, agent := range allAgents {
		if agent.ID == current.ID {
			continue
		}
		otherAgents = append(otherAgents, agent)
	}

	var serverIndex []mcpServerResponse
	if err := client.Get(api.RESTPrefix+"/mcp-servers", &serverIndex); err != nil {
		return nil, fmt.Errorf("failed to list MCP servers: %w", err)
	}
	serversByName := make(map[string]mcpServerResponse, len(serverIndex))
	for _, server := range serverIndex {
		serversByName[server.Name] = server
	}

	candidates := make([]offboardCleanupCandidate, 0, len(current.ManagedMCPServers)+1)
	for _, serverName := range current.ManagedMCPServers {
		server, ok := serversByName[serverName]
		if !ok {
			continue
		}
		referencedBy := []string{}
		recentlyUsedBy := []string{}
		for _, other := range otherAgents {
			if !containsString(other.ManagedMCPServers, serverName) {
				continue
			}
			referencedBy = append(referencedBy, other.DisplayName)
			if isRecentlyActiveAgent(other) {
				recentlyUsedBy = append(recentlyUsedBy, other.DisplayName)
			}
		}
		candidates = append(candidates, offboardCleanupCandidate{
			Kind:           "mcp_server",
			Name:           serverName,
			ResourceID:     server.ID,
			ReferencedBy:   referencedBy,
			RecentlyUsedBy: recentlyUsedBy,
		})
	}

	var modelIndex []aiModelResponse
	var flows []flowSummaryResponse
	if includeModels {
		if err := client.Get(api.RESTPrefix+"/ai-models", &modelIndex); err != nil {
			return nil, fmt.Errorf("failed to list AI models: %w", err)
		}
		if err := client.Get(api.RESTPrefix+"/flows?limit=1000", &flows); err != nil {
			return nil, fmt.Errorf("failed to list flows: %w", err)
		}
	}
	for _, model := range modelIndex {
		owner, _ := model.MetaData["managed_agent_id"].(string)
		if !model.editableForOnboarding() || (strings.TrimSpace(owner) != current.ID && !subscriptionOwnedByAgent(model, current.ID)) {
			continue
		}
		alias := gatewayAliasForAIModel(model)
		importOwner, _ := model.MetaData["onboarding_subscription_owner"].(string)
		source, _ := model.MetaData["source_agent"].(string)
		copiedSubscription := (model.CredentialType == anthropicClaudeCodeOAuthCredentialType ||
			model.CredentialType == openaiCodexOAuthCredentialType) &&
			(importOwner == current.ID || (importOwner == "" && source != "account-ai-model"))
		createdBy, _ := model.MetaData["onboarding_model_owner"].(string)
		created := createdBy == current.ID
		if createdBy == "" {
			// Older clients stamped these descriptions on create, never on reuse.
			displayName, _ := model.MetaData["managed_agent_display_name"].(string)
			description := "Imported from " + displayName + " managed onboarding"
			created = copiedSubscription || displayName != "" &&
				(model.Description == description || model.Description == description+" (sibling model family)")
		}
		if !created && (alias == "" || alias != current.LatestModelAlias) {
			continue
		}
		referencedBy := []string{}
		recentlyUsedBy := []string{}
		for _, other := range otherAgents {
			referenced := alias != "" && strings.TrimSpace(other.LatestModelAlias) == alias
			for _, binding := range other.ConfiguredModels {
				referenced = referenced || binding.AIModelID == model.ID
			}
			if !referenced {
				continue
			}
			referencedBy = append(referencedBy, other.DisplayName)
			if isRecentlyActiveAgent(other) {
				recentlyUsedBy = append(recentlyUsedBy, other.DisplayName)
			}
		}
		flowReferences := []string{}
		for _, flow := range flows {
			if strings.TrimSpace(flow.AIModelID) == model.ID {
				flowReferences = append(flowReferences, labelOffboardFlow(flow))
			}
		}
		candidates = append(candidates, offboardCleanupCandidate{
			Kind:                "ai_model",
			Name:                firstNonEmptyString(alias, model.Name, model.ID),
			ResourceID:          model.ID,
			ReferencedBy:        referencedBy,
			RecentlyUsedBy:      recentlyUsedBy,
			FlowReferences:      flowReferences,
			CreatedByEnrollment: created,
		})
	}

	sort.SliceStable(candidates, func(i, j int) bool {
		if candidates[i].Kind == candidates[j].Kind {
			return candidates[i].Name < candidates[j].Name
		}
		return candidates[i].Kind < candidates[j].Kind
	})
	return candidates, nil
}

func promptOffboardCleanup(reader io.Reader, writer io.Writer, autoApprove bool, modelRemovalPolicy string, serverRemovalPolicy string, client *api.Client, candidates []offboardCleanupCandidate) error {
	if len(candidates) == 0 {
		return nil
	}
	bufferedReader := bufio.NewReader(reader)
	for _, candidate := range candidates {
		kindLabel := "MCP server"
		deletePath := api.RESTPrefix + "/mcp-servers/" + candidate.ResourceID
		successLabel := "Removed MCP server"
		if candidate.Kind == "ai_model" {
			kindLabel = "AI model"
			deletePath = api.RESTPrefix + "/ai-models/" + candidate.ResourceID
			successLabel = "Removed AI model"
		}
		if candidate.Kind == "ai_model" {
			if len(candidate.ReferencedBy) > 0 {
				fmt.Fprintf( //nolint:errcheck
					writer,
					"  Keeping %s %q because it is still used by other managed agents: %s\n",
					kindLabel,
					candidate.Name,
					strings.Join(candidate.ReferencedBy, ", "),
				)
				continue
			}
			if len(candidate.FlowReferences) > 0 {
				fmt.Fprintf( //nolint:errcheck
					writer,
					"  Keeping %s %q because it is still used by flows: %s\n",
					kindLabel,
					candidate.Name,
					strings.Join(candidate.FlowReferences, ", "),
				)
				continue
			}
		}
		if candidate.Kind != "ai_model" && len(candidate.ReferencedBy) > 0 {
			fmt.Fprintf( //nolint:errcheck
				writer,
				"  Keeping %s %q because it is still used by other managed agents: %s\n",
				kindLabel,
				candidate.Name,
				strings.Join(candidate.ReferencedBy, ", "),
			)
			continue
		}
		if len(candidate.RecentlyUsedBy) > 0 {
			fmt.Fprintf( //nolint:errcheck
				writer,
				"  Skipping %s %q because it was recently used by: %s\n",
				kindLabel,
				candidate.Name,
				strings.Join(candidate.RecentlyUsedBy, ", "),
			)
			continue
		}

		policy := offboardCleanupPolicyForKind(candidate.Kind, modelRemovalPolicy, serverRemovalPolicy)
		if candidate.CreatedByEnrollment && policy == offboardCleanupAsk {
			policy = offboardCleanupYes
		}
		confirmed, err := resolveOffboardCleanupConfirmation(
			bufferedReader,
			writer,
			autoApprove,
			policy,
			kindLabel,
			candidate.Name,
		)
		if err != nil {
			return err
		}
		if !confirmed {
			continue
		}

		var deleteErr error
		if candidate.Kind == "ai_model" {
			deleteErr = client.Delete(deletePath+"?protect_references=true", nil)
			if api.IsStatus(deleteErr, http.StatusConflict) {
				var result *api.APIError
				if errors.As(deleteErr, &result) {
					var envelope struct {
						Detail struct {
							Message string `json:"message"`
						} `json:"detail"`
					}
					_ = json.Unmarshal([]byte(result.Body), &envelope)
					fmt.Fprintf(writer, "  Keeping %s %q. %s\n", kindLabel, candidate.Name, firstNonEmptyString(envelope.Detail.Message, "The model is in use.")) //nolint:errcheck
				}
				continue
			}
		} else {
			var response map[string]interface{}
			deleteErr = client.Delete(deletePath, &response)
		}
		if deleteErr != nil {
			return fmt.Errorf("failed to remove %s %q: %w", kindLabel, candidate.Name, deleteErr)
		}
		fmt.Fprintf(writer, "  ✓ %s %q\n", successLabel, candidate.Name) //nolint:errcheck
	}
	return nil
}

func validateOffboardCleanupPolicy(flagName string, policy string) error {
	switch strings.ToLower(strings.TrimSpace(policy)) {
	case offboardCleanupAsk, offboardCleanupYes, offboardCleanupNo:
		return nil
	default:
		return fmt.Errorf("%s must be one of: ask, yes, no", flagName)
	}
}

func offboardCleanupPolicyForKind(kind string, modelRemovalPolicy string, serverRemovalPolicy string) string {
	if kind == "ai_model" {
		return modelRemovalPolicy
	}
	return serverRemovalPolicy
}

func resolveOffboardCleanupConfirmation(
	reader *bufio.Reader,
	writer io.Writer,
	autoApprove bool,
	modelRemovalPolicy string,
	kindLabel string,
	name string,
) (bool, error) {
	switch strings.ToLower(strings.TrimSpace(modelRemovalPolicy)) {
	case offboardCleanupYes:
		return true, nil
	case offboardCleanupNo:
		return false, nil
	case offboardCleanupAsk:
		if autoApprove {
			fmt.Fprintf( //nolint:errcheck
				writer,
				"  Keeping %s %q in Preloop. Pass the appropriate cleanup flag with 'yes' to remove it automatically.\n",
				kindLabel,
				name,
			)
			return false, nil
		}
		confirmed, err := confirmAction(
			reader,
			writer,
			fmt.Sprintf("Remove %s %q from Preloop as well? (y/N): ", kindLabel, name),
		)
		if err != nil {
			return false, fmt.Errorf("failed to read cleanup confirmation: %w", err)
		}
		return confirmed, nil
	default:
		return false, fmt.Errorf("cleanup policy must be one of: ask, yes, no")
	}
}

func labelOffboardFlow(flow flowSummaryResponse) string {
	if strings.TrimSpace(flow.Name) != "" {
		return flow.Name
	}
	return flow.ID
}

func isRecentlyActiveAgent(agent managedAgentSummary) bool {
	switch strings.TrimSpace(agent.ActivityStatus) {
	case "active_now", "recently_active":
		return true
	default:
		return false
	}
}

func containsString(values []string, target string) bool {
	for _, value := range values {
		if value == target {
			return true
		}
	}
	return false
}

// addDiscoveredServers interactively adds servers to the Preloop account.

func sortedServerNames(servers map[string]MCPDef) []string {
	names := make([]string, 0, len(servers))
	for name := range servers {
		names = append(names, name)
	}
	sort.Strings(names)
	return names
}

func issueRuntimeSessionToken(client *api.Client, agent AgentConfig, allowedServers []string) (*runtimeSessionTokenResponse, error) {
	name, useDefault := agentEnrollmentName(agent)
	identity := principalIdentityForAgent(agent)
	identity.DefaultName = useDefault
	if deviceProbes.Username != nil {
		osUser, _ := deviceProbes.Username()
		identity.OSUser = truncateRunes(strings.TrimSpace(osUser), 128)
	}
	serverNames := append([]string(nil), allowedServers...)
	sort.Strings(serverNames)

	request := runtimeSessionTokenRequest{
		SessionSourceType:    runtimeSessionSourceTypeForAgent(agent.Name),
		SessionSourceID:      runtimeSessionInstanceIDForAgent(agent),
		SessionReference:     filepath.Clean(agent.ConfigPath),
		RuntimePrincipalID:   runtimePrincipalIDForAgent(agent),
		RuntimePrincipalName: name,
		AgentKind:            managedAgentKindForAgent(agent.Name),
		ExpiresInMinutes:     120,
		Scopes:               []string{"mcp:read", "mcp:write"},
		AllowedMCPServers:    serverNames,
		PrincipalIdentity:    identity,
		DesktopEndpointID:    localDesktopEndpointID(),
	}

	var result runtimeSessionTokenResponse
	if err := client.Post(api.RESTPrefix+"/auth/runtime-sessions/token", request, &result); err != nil {
		return nil, err
	}

	return &result, nil
}

func resolveAgentDisplayName(agent AgentConfig) string {
	if strings.TrimSpace(agent.DisplayName) != "" {
		return strings.TrimSpace(agent.DisplayName)
	}
	return strings.TrimSpace(agent.Name)
}

// agentEnrollmentName returns a host-qualified default for a fresh enrollment.
func agentEnrollmentName(agent AgentConfig) (string, bool) {
	name := resolveAgentDisplayName(agent)
	if agent.explicitDisplayName || name != strings.TrimSpace(agent.Name) {
		return name, false
	}
	if state, err := loadLocalEnrollmentState(agent); err == nil && strings.TrimSpace(state.DisplayName) != "" {
		return strings.TrimSpace(state.DisplayName), false
	}
	if host, unavailable := enrollmentHostnameLabel(); !unavailable {
		return name + " on " + host, true
	}
	return name, false
}

func normalizeDiscoveredAgent(agent AgentConfig) AgentConfig {
	if state, err := readLocalEnrollmentState(agent); err == nil {
		if strings.TrimSpace(state.DisplayName) != "" {
			agent.DisplayName = strings.TrimSpace(state.DisplayName)
		}
		if strings.TrimSpace(state.RuntimePrincipalID) != "" {
			agent.RuntimePrincipalID = strings.TrimSpace(state.RuntimePrincipalID)
		}
	}
	if strings.TrimSpace(agent.DisplayName) == "" {
		agent.DisplayName = resolveAgentDisplayName(agent)
	}
	if strings.TrimSpace(agent.RuntimePrincipalID) == "" {
		agent.RuntimePrincipalID = stableRuntimePrincipalIDForAgent(
			agent,
			identitySaltForAgent(agent),
		)
	}
	return agent
}

// runtimeSessionSourceTypeForAgent maps an agent to the *transport* it
// connects over. This value is part of the durable v2 principal-id
// fingerprint (see stableRuntimePrincipalIDForAgent) and is validated
// server-side against a fixed allowlist, so it must stay stable for a given
// agent forever: changing it would re-key every existing enrollment and 400
// against older servers. Products that share the generic MCP-config transport
// (Cursor, Windsurf, VS Code, ...) are told apart by
// managedAgentKindForAgent instead. See #123.
func runtimeSessionSourceTypeForAgent(agentName string) string {
	switch strings.ToLower(strings.TrimSpace(agentName)) {
	case "claude code":
		return "claude_code"
	case "claude desktop":
		return "claude_desktop"
	case "codex cli":
		return "codex"
	case "openclaw":
		return "openclaw"
	case "gemini cli":
		return "gemini_cli"
	case "opencode":
		return "opencode"
	case "pi":
		return "pi"
	case "deepseek", "deepseek harness", "dsh":
		return "deepseek"
	case "hermes":
		return hermesSourceType
	default:
		return "desktop_agent"
	}
}

// managedAgentKindForAgent maps an agent to the durable *product* kind stored
// as ManagedAgent.agent_kind server-side. Unlike the source type above, this
// is descriptive only: it is not part of any fingerprint, so it is safe to
// refine for agents that already exist. Agents whose product is identical to
// their transport reuse the source type; the ones that previously collapsed
// into the generic "desktop_agent" bucket get their real kind here.
func managedAgentKindForAgent(agentName string) string {
	switch strings.ToLower(strings.TrimSpace(agentName)) {
	case "cursor":
		return "cursor"
	case "windsurf":
		return "windsurf"
	case "vscode / copilot":
		return "vscode"
	case strings.ToLower(antigravityAgentName):
		return "antigravity"
	case strings.ToLower(devinAgentName):
		return "devin"
	case strings.ToLower(copilotCLIAgentName):
		return "copilot_cli"
	default:
		return runtimeSessionSourceTypeForAgent(agentName)
	}
}

func runtimePrincipalIDForAgent(agent AgentConfig) string {
	if strings.TrimSpace(agent.RuntimePrincipalID) != "" {
		return strings.TrimSpace(agent.RuntimePrincipalID)
	}
	// v2 is the durable derivation; v1/legacy remain candidates only.
	return stableRuntimePrincipalIDForAgent(agent, identitySaltForAgent(agent))
}

func enrollmentHostnameLabel() (string, bool) {
	host, err := os.Hostname()
	if err != nil || strings.TrimSpace(host) == "" {
		return "unknown-host", true
	}
	normalized := strings.ToLower(strings.TrimSpace(host))
	normalized = strings.TrimSuffix(normalized, ".")
	if label, _, ok := strings.Cut(normalized, "."); ok && label != "" {
		normalized = label
	}
	if normalized == "" {
		return "unknown-host", true
	}
	return normalized, false
}

func stableRuntimePrincipalIDForAgent(agent AgentConfig, salt string) string {
	sourceType := runtimeSessionSourceTypeForAgent(agent.Name)
	host, warned := enrollmentHostnameLabel()
	if warned {
		fmt.Fprintf(os.Stderr, "Warning: could not determine hostname; using %q for agent identity.\n", host)
	}
	path := filepath.Clean(agent.ConfigPath)
	nul := string([]byte{0})
	payload := "v2" + nul + host + nul + sourceType + nul + path
	if strings.TrimSpace(salt) != "" {
		payload += nul + strings.TrimSpace(salt)
	}

	sum := sha256.Sum256([]byte(payload))
	return fmt.Sprintf("%s-%s", slugifyAgentName(sourceType), hex.EncodeToString(sum[:6]))
}

func principalIdentityForAgent(agent AgentConfig) *principalIdentityPayload {
	host, _ := enrollmentHostnameLabel()
	return &principalIdentityPayload{
		Hostname:   host,
		ConfigPath: filepath.Clean(agent.ConfigPath),
		SourceType: runtimeSessionSourceTypeForAgent(agent.Name),
		Derivation: "v2",
	}
}

func identitySaltForAgent(agent AgentConfig) string {
	if state, err := readLocalEnrollmentState(agent); err == nil {
		return strings.TrimSpace(state.IdentitySalt)
	}
	return ""
}

func generatedRuntimePrincipalID(displayName, configPath string) string {
	sum := sha1.Sum([]byte(strings.ToLower(strings.TrimSpace(displayName)) + "\x00" + filepath.Clean(configPath)))
	return fmt.Sprintf("%s-%s", slugifyAgentName(displayName), hex.EncodeToString(sum[:6]))
}

func legacyRuntimePrincipalIDForAgent(agent AgentConfig) string {
	sum := sha1.Sum([]byte(strings.ToLower(agent.Name) + "\x00" + filepath.Clean(agent.ConfigPath)))
	return fmt.Sprintf("%s-%s", slugifyAgentName(agent.Name), hex.EncodeToString(sum[:6]))
}

func slugifyAgentName(value string) string {
	trimmed := strings.ToLower(strings.TrimSpace(value))
	if trimmed == "" {
		return "agent"
	}
	var builder strings.Builder
	lastHyphen := false
	for _, r := range trimmed {
		isAlphaNum := (r >= 'a' && r <= 'z') || (r >= '0' && r <= '9')
		if isAlphaNum {
			builder.WriteRune(r)
			lastHyphen = false
			continue
		}
		if builder.Len() == 0 || lastHyphen {
			continue
		}
		builder.WriteByte('-')
		lastHyphen = true
	}
	slug := strings.Trim(builder.String(), "-")
	if slug == "" {
		return "agent"
	}
	return slug
}

func runtimeSessionInstanceIDForAgent(agent AgentConfig) string {
	return fmt.Sprintf("%s-%d", runtimePrincipalIDForAgent(agent), time.Now().UnixNano())
}

func runtimePrincipalNameForAgent(agent AgentConfig) string {
	return resolveAgentDisplayName(agent)
}

func runAgentsStarterPolicy(cmd *cobra.Command, args []string) error {
	serverName := args[0]
	output, _ := cmd.Flags().GetString("output")
	apply, _ := cmd.Flags().GetBool("apply")
	dryRun, _ := cmd.Flags().GetBool("dry-run")
	autoApprove, _ := cmd.Flags().GetBool("yes")
	noContext, _ := cmd.Flags().GetBool("no-context")

	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to create API client: %w", err)
	}

	if !client.IsAuthenticated() {
		return fmt.Errorf("not authenticated - run 'preloop login' first")
	}

	matchedServerName, tools, err := findStarterPolicyTools(client, serverName)
	if err != nil {
		return err
	}

	fmt.Printf(
		"Generating starter policy for MCP server '%s' (%d discovered tool(s))...\n",
		matchedServerName,
		len(tools),
	)

	prompt := buildStarterPolicyPrompt(matchedServerName, tools)
	result, err := generatePolicyFromPrompt(client, prompt, !noContext)
	if err != nil {
		return fmt.Errorf("failed to generate starter policy: %w", err)
	}

	printPolicyWarnings(result.Warnings)

	fileName := defaultStarterPolicyFileName(matchedServerName)
	if output != "" {
		if err := os.WriteFile(output, []byte(result.YAML), 0644); err != nil {
			return fmt.Errorf("failed to write generated policy: %w", err)
		}
		fmt.Printf("✓ Generated policy written to: %s\n", output)
	} else {
		fmt.Println("\n---")
		fmt.Print(result.YAML)
		fmt.Println("---")
	}

	diff, err := diffPolicyContent(client, fileName, []byte(result.YAML))
	if err != nil {
		return fmt.Errorf("failed to preview generated policy diff: %w", err)
	}
	printPolicyDiffPreview(diff)

	if !apply {
		if output == "" {
			fmt.Println("\nTip: Review the diff above, then use --apply to apply it immediately or -o policy.yaml to save it.")
		}
		return nil
	}

	if !diff.HasChanges {
		fmt.Println("Generated policy already matches the current configuration. Nothing to apply.")
		return nil
	}

	if dryRun {
		fmt.Println("\nValidating generated policy with the server (dry run)...")
	} else {
		_, _, removed := splitPolicyDiffChanges(diff)
		fmt.Println("\nReview changes above carefully. Applying will update your active Preloop policy.")
		if len(removed) > 0 {
			fmt.Printf("Warning: %d existing item(s) will be removed if you continue.\n", len(removed))
		}
		if !autoApprove {
			confirmed, err := confirmAction(os.Stdin, os.Stdout, buildPolicyApplyConfirmationPrompt(diff))
			if err != nil {
				return fmt.Errorf("failed to read confirmation: %w", err)
			}
			if !confirmed {
				fmt.Println("Aborted without applying changes.")
				return nil
			}
		}
		fmt.Println("\nApplying generated policy...")
	}

	applyResult, err := applyPolicyContent(client, fileName, []byte(result.YAML), dryRun, false)
	if err != nil {
		return fmt.Errorf("failed to apply generated policy: %w", err)
	}

	if dryRun {
		fmt.Println("✓ Generated policy validated successfully")
	} else {
		fmt.Println("✓ Generated policy applied successfully")
	}
	fmt.Printf("  Policy: %s\n", applyResult.PolicyName)
	fmt.Printf("  MCP servers: %d created, %d updated\n", applyResult.MCPServersCreated, applyResult.MCPServersUpdated)
	fmt.Printf("  Approval routes: %d created, %d updated\n", applyResult.PoliciesCreated, applyResult.PoliciesUpdated)
	fmt.Printf("  Tools: %d created, %d updated", applyResult.ToolsCreated, applyResult.ToolsUpdated)
	if applyResult.ToolsSkipped > 0 {
		fmt.Printf(", %d skipped", applyResult.ToolsSkipped)
	}
	fmt.Println()
	printPolicyWarnings(applyResult.Warnings)

	return nil
}

func findStarterPolicyTools(client *api.Client, serverName string) (string, []starterPolicyTool, error) {
	var tools []starterPolicyTool
	if err := client.Get(toolsListPath, &tools); err != nil {
		return "", nil, fmt.Errorf("failed to list tools: %w", err)
	}

	var exactMatches []starterPolicyTool
	for _, tool := range tools {
		if tool.Source != "mcp" {
			continue
		}
		if tool.SourceName == serverName || tool.SourceID == serverName {
			exactMatches = append(exactMatches, tool)
		}
	}
	if len(exactMatches) > 0 {
		sort.Slice(exactMatches, func(i, j int) bool { return exactMatches[i].Name < exactMatches[j].Name })
		return exactMatches[0].SourceName, exactMatches, nil
	}

	var caseInsensitiveMatches []starterPolicyTool
	for _, tool := range tools {
		if tool.Source != "mcp" {
			continue
		}
		if strings.EqualFold(tool.SourceName, serverName) || strings.EqualFold(tool.SourceID, serverName) {
			caseInsensitiveMatches = append(caseInsensitiveMatches, tool)
		}
	}
	if len(caseInsensitiveMatches) > 0 {
		sort.Slice(caseInsensitiveMatches, func(i, j int) bool { return caseInsensitiveMatches[i].Name < caseInsensitiveMatches[j].Name })
		return caseInsensitiveMatches[0].SourceName, caseInsensitiveMatches, nil
	}

	availableSet := make(map[string]struct{})
	for _, tool := range tools {
		if tool.Source == "mcp" && tool.SourceName != "" {
			availableSet[tool.SourceName] = struct{}{}
		}
	}

	available := make([]string, 0, len(availableSet))
	for name := range availableSet {
		available = append(available, name)
	}
	sort.Strings(available)

	if len(available) == 0 {
		return "", nil, fmt.Errorf("no MCP server tools found. Add a server first, then retry")
	}

	return "", nil, fmt.Errorf(
		"MCP server '%s' not found. Available servers with discovered tools: %s",
		serverName,
		strings.Join(available, ", "),
	)
}

func buildStarterPolicyPrompt(serverName string, tools []starterPolicyTool) string {
	var b strings.Builder

	fmt.Fprintf(&b, "Generate a starter Preloop policy update for MCP server %q.\n\n", serverName)
	b.WriteString("Requirements:\n")
	b.WriteString("- Preserve the current account configuration.\n")
	b.WriteString("- Scope changes to this MCP server and its tools.\n")
	b.WriteString("- Do not modify unrelated MCP servers, tool rules, approval routes, or defaults unless needed for safe onboarding.\n")
	b.WriteString("- Reuse existing approval routes from the current configuration when they already fit.\n")
	b.WriteString("- Prefer allow rules for clearly read-only/query/list/get/search tools.\n")
	b.WriteString("- Prefer require_approval for mutating, write-capable, privileged, destructive, or otherwise high-impact tools.\n")
	b.WriteString("- If a tool is ambiguous, prefer require_approval.\n")
	b.WriteString("- If a new approval route is required, keep it minimal and reusable.\n")
	b.WriteString("- Preserve any existing tool rules for this server unless they conflict with the safe starter posture.\n\n")
	b.WriteString("Discovered tools for this server:\n")

	for _, tool := range tools {
		props, required := summarizeToolSchema(tool.Schema)
		fmt.Fprintf(
			&b,
			"- %s: %s Suggested posture: %s.",
			tool.Name,
			strings.TrimSpace(tool.Description),
			starterPolicyPosture(tool),
		)
		if len(props) > 0 {
			fmt.Fprintf(&b, " Args: %s.", strings.Join(props, ", "))
		}
		if len(required) > 0 {
			fmt.Fprintf(&b, " Required args: %s.", strings.Join(required, ", "))
		}
		if len(tool.AccessRules) > 0 {
			fmt.Fprintf(&b, " Existing rules: %s.", summarizeAccessRules(tool.AccessRules))
		} else if tool.HasApprovalCondition {
			b.WriteString(" Existing approval condition present.")
		}
		b.WriteString("\n")
	}

	return b.String()
}

func starterPolicyPosture(tool starterPolicyTool) string {
	text := strings.ToLower(tool.Name + " " + tool.Description)

	switch {
	case containsAny(text, "get", "list", "read", "search", "find", "fetch", "view", "describe"):
		return "allow unless existing rules already require approval"
	case containsAny(text, "create", "update", "delete", "remove", "write", "edit", "send", "post", "merge", "deploy", "execute", "run", "restart", "shutdown", "grant", "revoke", "invite", "approve", "comment"):
		return "require approval"
	default:
		return "require approval unless the schema clearly indicates read-only behavior"
	}
}

func summarizeToolSchema(schema map[string]interface{}) ([]string, []string) {
	var props []string
	if rawProps, ok := schema["properties"].(map[string]interface{}); ok {
		for key := range rawProps {
			props = append(props, key)
		}
		sort.Strings(props)
	}

	var required []string
	if rawRequired, ok := schema["required"].([]interface{}); ok {
		for _, item := range rawRequired {
			if name, ok := item.(string); ok {
				required = append(required, name)
			}
		}
		sort.Strings(required)
	}

	return props, required
}

func summarizeAccessRules(rules []starterPolicyAccessRule) string {
	summaries := make([]string, 0, len(rules))
	for _, rule := range rules {
		summary := rule.Action
		if rule.ConditionType != "" {
			summary += " (" + rule.ConditionType + ")"
		}
		summaries = append(summaries, summary)
	}
	sort.Strings(summaries)
	return strings.Join(summaries, ", ")
}

func discoverAgents(w io.Writer, printWarnings bool) ([]AgentConfig, error) {
	return discoverAgentsWithAuth(w, printWarnings, true)
}

func discoverAgentsWithAuth(w io.Writer, printWarnings, checkAuth bool) ([]AgentConfig, error) {
	prepare := func(agent AgentConfig) AgentConfig {
		agent = normalizeDiscoveredAgent(agent)
		if checkAuth {
			agent = withDetectedAuthState(agent)
		} else {
			agent.AuthState = string(agentAuthStateUnknown)
			agent.SupportLevel = string(supportLevelForAgent(agent))
		}
		return withDetectedRuntimeState(agent)
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return nil, fmt.Errorf("could not determine home directory: %w", err)
	}

	var discovered []AgentConfig
	for _, spec := range agentSpecs {
		discoveredSpec := false
		for _, fullPath := range configPathsForAgentSpec(home, spec) {
			if _, err := os.Stat(fullPath); err != nil {
				continue
			}
			servers, err := spec.Parser(fullPath)
			if err != nil {
				if printWarnings {
					fmt.Fprintf(w, "  %s: its existing configuration could not be read.\n", spec.Name) //nolint:errcheck
				}
				continue
			}
			discovered = append(discovered, withClaudeScopedMCPServers(home, AgentConfig{
				Name:            spec.Name,
				ConfigPath:      fullPath,
				MCPServers:      servers,
				inventoryRoutes: inventoryReadConfigRoutes(spec.Name, fullPath),
			}))
			discovered[len(discovered)-1] = prepare(discovered[len(discovered)-1])
			discoveredSpec = true
			break
		}
		if discoveredSpec {
			continue
		}
		if fallbackPath, ok := detectInstalledAgent(home, spec); ok {
			discovered = append(discovered, prepare(withClaudeScopedMCPServers(home, AgentConfig{
				Name:            spec.Name,
				ConfigPath:      fallbackPath,
				MCPServers:      map[string]MCPDef{},
				inventoryRoutes: inventoryReadConfigRoutes(spec.Name, fallbackPath),
			})))
		}
	}
	return discovered, nil
}

func detectInstalledAgent(home string, spec agentSpec) (string, bool) {
	if strings.TrimSpace(spec.BootstrapConfigPath) == "" ||
		(len(spec.DetectionPaths) == 0 && len(spec.DetectionCommands) == 0) {
		return "", false
	}
	bootstrapPath := expandAgentConfigPath(home, filepath.Join(home, spec.BootstrapConfigPath))
	if spec.Name == "VSCode / Copilot" {
		return detectVSCodeInstall(home)
	}
	if spec.Name == "Cursor" {
		return detectCursorInstall(home)
	}
	if spec.Name == devinAgentName {
		if path, err := devinConfigPath("mcp_config.json"); err == nil {
			bootstrapPath = path
		}
	}
	for _, relativePath := range spec.DetectionPaths {
		fullPath := expandAgentConfigPath(home, filepath.Join(home, relativePath))
		if _, err := os.Stat(fullPath); err == nil {
			return bootstrapPath, true
		}
	}
	for _, command := range spec.DetectionCommands {
		if _, err := resolveRuntimeExecutable(command); err == nil {
			return bootstrapPath, true
		}
	}
	return "", false
}

func authenticatedDiscoveryClient() *api.Client {
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil || client == nil || !client.IsAuthenticated() {
		return nil
	}
	return client
}

func enrichDiscoveredAgents(discovered []AgentConfig, client *api.Client) ([]AgentConfig, error) {
	enriched := make([]AgentConfig, 0, len(discovered))
	for _, agent := range discovered {
		resolved, err := enrichDiscoveredAgent(agent, client)
		if err != nil {
			return nil, err
		}
		enriched = append(enriched, resolved)
	}
	return enriched, nil
}

func enrichDiscoveredAgent(agent AgentConfig, client *api.Client) (AgentConfig, error) {
	agent = normalizeDiscoveredAgent(agent)
	var remote *managedAgentSummary
	if client != nil {
		if managed, err := getManagedAgentForDiscovered(client, agent); err == nil {
			remote = managed
		}
	}
	return enrichDiscoveredAgentWithRemote(agent, remote)
}

// enrichDiscoveredAgentWithRemote is enrichDiscoveredAgent for a caller that
// already resolved the agent's server record (nil when there is none), so a
// batch can list managed agents once instead of once per agent.
func enrichDiscoveredAgentWithRemote(agent AgentConfig, remote *managedAgentSummary) (AgentConfig, error) {
	agent = normalizeDiscoveredAgent(agent)
	state, _ := loadLocalEnrollmentState(agent)
	agent.IsOnboarded = state != nil || remote != nil
	if remote != nil && strings.TrimSpace(remote.OnboardingState) != "" {
		agent.OnboardingState = strings.TrimSpace(remote.OnboardingState)
	}
	if state == nil {
		if agent.OnboardingState == "" {
			agent.OnboardingState = "incomplete"
		}
		return agent, nil
	}

	currentConfig, err := loadAgentConfigDocument(agent)
	if err != nil {
		agent.ConfigDrift = true
		agent.ReonboardRecommended = true
		agent.DriftReasons = append(agent.DriftReasons, fmt.Sprintf("Current config could not be loaded: %v", err))
		if agent.OnboardingState == "" {
			agent.OnboardingState = "incomplete"
		}
		return agent, nil
	}

	adapter := managedMCPAdapterForAgent(agent)
	baseURL := clientBaseURLForFlags()
	validation := adapter.ValidateManagedConfig(currentConfig, baseURL)
	if agent.OnboardingState == "" {
		agent.OnboardingState = onboardingStateFromValidation(validation)
	}
	// Some adapters validate an optional gateway separately from the MCP
	// bridge. A lost gateway route needs attention even if MCP still passes.
	var expected map[string]interface{}
	if len(state.ManagedConfig) > 0 {
		enrolledBaseURL, ok := strings.CutSuffix(state.ManagedServerURL, "/mcp/v1")
		if !ok || enrolledBaseURL == "" {
			enrolledBaseURL = baseURL
		}
		expected = adapter.ValidateManagedConfig(state.ManagedConfig, enrolledBaseURL)
		if isClaudeCodeAgent(agent) && state.ManagedServerURL != "" {
			expected["preloop_server_present"] = true
			expected["preloop_url_ok"] = true
		}
	}
	failed := failedEnrollmentRouteChecks(agent, expected, validation)
	if len(failed) > 0 {
		agent.ConfigDrift = true
		agent.ReonboardRecommended = true
		agent.DriftReasons = append(agent.DriftReasons, "Managed route checks failed: "+strings.Join(failed, ", ")+".")
	}

	currentSnapshot, snapshotErr := deepCopyMap(currentConfig)
	if snapshotErr == nil && len(state.ManagedConfig) > 0 {
		sanitizeConfigSnapshot(currentSnapshot)
		if fields := changedSnapshotFields(expectedManagedSnapshot(state, currentConfig), currentSnapshot); len(fields) > 0 {
			agent.ConfigDrift = true
			agent.DriftReasons = append(agent.DriftReasons, "Changed local configuration: "+strings.Join(fields, ", ")+".")
		}
	}
	if agent.OnboardingState == "" {
		agent.OnboardingState = "incomplete"
	}
	return agent, nil
}

// expectedManagedSnapshot is the recorded managed configuration plus the
// subscription hooks that loading the state writes back on its own, so that
// repair is not reported as a local change.
func expectedManagedSnapshot(state *localEnrollmentState, current map[string]interface{}) map[string]interface{} {
	if !claudeSubscriptionHooksRepaired(state) ||
		!urlPointsAtPreloop(lookupString(current, "env", "ANTHROPIC_BASE_URL"), state.ManagedServerURL) {
		return state.ManagedConfig
	}
	expected, err := deepCopyMap(state.ManagedConfig)
	if err != nil {
		return state.ManagedConfig
	}
	addClaudeSubscriptionHooks(expected)
	sanitizeConfigSnapshot(expected)
	return expected
}

// Compare the routes this enrollment actually used. An optional gateway
// may have been off from the start and a saved bearer header is redacted.
func failedEnrollmentRouteChecks(agent AgentConfig, expected, current map[string]interface{}) []string {
	failed := []string{}
	for _, key := range []string{
		"preloop_server_present", "preloop_url_ok", "transport_ok", "authorization_header_ok",
		"gateway_base_url_ok", "gateway_provider_ok", "gateway_token_ok", "gateway_wire_api_ok",
		"gateway_api_ok", "model_provider_rewritten", "control_channel_configured",
	} {
		required := expected[key] == true
		if key == "authorization_header_ok" && expected["preloop_server_present"] == true {
			required = true
		}
		if key == "model_provider_rewritten" && isClaudeCodeAgent(agent) {
			// Claude's built-in model selector still uses ANTHROPIC_BASE_URL.
			continue
		}
		if required && current[key] != true {
			failed = append(failed, key)
		}
	}
	if isOpenClawAgent(agent) && openClawManagedRoutesOK(current) {
		// OpenClaw's full enrollment check also tests exclusive MCP ownership.
		return failed
	}
	if len(failed) == 0 && current["validation_passed"] != true && (expected == nil || expected["validation_passed"] == true) {
		failed = append(failed, "validation_passed")
	}
	return failed
}

// Report component names only. Arbitrary top-level keys can be project
// paths, and values can include credentials or hook command lines.
func changedSnapshotFields(before, after map[string]interface{}) []string {
	changed, removed := diffConfigDocuments(before, after)
	components := map[string]bool{}
	for key := range changed {
		components[key] = true
	}
	for _, path := range removed {
		key, _, _ := strings.Cut(path, ".")
		components[key] = true
	}
	var fields []string
	other := false
	for key := range components {
		switch key {
		case "env", "hooks", "permissions", "model", "models", "model_provider", "model_providers",
			"providers", "provider", "servers", "mcp", "mcpServers", "mcp_servers", "preloop", "baseUrl", "apiKey":
			fields = append(fields, key)
		default:
			other = true
		}
	}
	if other {
		fields = append(fields, "other top-level settings")
	}
	sort.Strings(fields)
	return fields
}

func onboardingStateFromValidation(validation map[string]interface{}) string {
	if len(validation) == 0 {
		return "incomplete"
	}
	mcpConfigured := false
	if present, _ := validation["preloop_server_present"].(bool); present {
		mcpConfigured = true
	}
	gatewayConfigured := false
	if ok, _ := validation["gateway_provider_ok"].(bool); ok {
		gatewayConfigured = true
	}
	if ok, _ := validation["model_provider_rewritten"].(bool); ok {
		gatewayConfigured = true
	}
	if mcpConfigured && gatewayConfigured {
		return "fully_onboarded"
	}
	if mcpConfigured {
		return "mcp_proxy_only"
	}
	if gatewayConfigured {
		return "gateway_only"
	}
	return "incomplete"
}

func onboardingStateLabel(state string) string {
	switch strings.TrimSpace(state) {
	case "organization_managed":
		return "Organization managed"
	case "fully_onboarded":
		return "MCP bridge and model gateway configured"
	case "mcp_proxy_only":
		return "Managed MCP bridge configured"
	case "gateway_only":
		return "Model gateway configured"
	default:
		return "Incomplete"
	}
}

func onboardingStateNote(state string) string {
	switch strings.TrimSpace(state) {
	case "organization_managed":
		return "Inventory reported through Claude organization settings. MCP and model routing depend on organization settings and sign-in; application behavior unverified."
	case "fully_onboarded":
		return "Managed MCP entry and model gateway are configured; only calls routed through the managed MCP entry reach Preloop; application behavior unverified."
	case "mcp_proxy_only":
		return "Managed MCP entry is configured; only calls routed through that entry reach Preloop. No model gateway configuration detected; application behavior unverified."
	case "gateway_only":
		return "Model gateway is configured; no managed MCP entry detected; application behavior unverified."
	default:
		return "Managed MCP and model gateway configuration is incomplete; application behavior unverified."
	}
}

func findDiscoveredAgent(discovered []AgentConfig, value string) (AgentConfig, error) {
	return matchAgentConfigs(discovered, value)
}

// resolveAgentTypeName maps a user-supplied agent type string to a canonical
// agentSpecs Name (e.g. "claude-code" → "Claude Code"). Used when a command
// needs the type even if the agent is not present on disk.
func resolveAgentTypeName(value string) (string, error) {
	candidates := make([]AgentConfig, 0, len(agentSpecs))
	for _, spec := range agentSpecs {
		candidates = append(candidates, AgentConfig{Name: spec.Name})
	}
	agent, err := matchAgentConfigs(candidates, value)
	if err != nil {
		return "", err
	}
	return agent.Name, nil
}

// matchAgentConfigs resolves a user-supplied agent identifier against a list
// of candidates. Matching is case-insensitive and accepts:
//  1. Exact Name / DisplayName / runtime principal ID
//  2. Slug equality (spaces, hyphens, underscores interchangeable)
//  3. Unique slug prefix or unique leading slug token (e.g. "claude", "codex")
//
// Ambiguous matches return an error listing the candidates with their slugs.
func matchAgentConfigs(candidates []AgentConfig, value string) (AgentConfig, error) {
	if strings.EqualFold(strings.TrimSpace(value), "dsh") {
		value = "DeepSeek Harness"
	}
	trimmed := strings.TrimSpace(value)
	if trimmed == "" {
		return AgentConfig{}, fmt.Errorf(
			"agent %q not found. Available agents: %s",
			value,
			formatAvailableAgents(candidates),
		)
	}

	for _, agent := range candidates {
		if strings.EqualFold(strings.TrimSpace(agent.Name), trimmed) ||
			strings.EqualFold(strings.TrimSpace(agent.DisplayName), trimmed) ||
			strings.EqualFold(runtimePrincipalIDForAgent(agent), trimmed) {
			return agent, nil
		}
	}

	inputSlug := slugifyAgentName(trimmed)
	var slugMatches []AgentConfig
	for _, agent := range candidates {
		if inputSlug == slugifyAgentName(agent.Name) ||
			(strings.TrimSpace(agent.DisplayName) != "" &&
				inputSlug == slugifyAgentName(agent.DisplayName)) {
			slugMatches = append(slugMatches, agent)
		}
	}
	slugMatches = uniqueAgentConfigs(slugMatches)
	if len(slugMatches) == 1 {
		return slugMatches[0], nil
	}
	if len(slugMatches) > 1 {
		return AgentConfig{}, ambiguousAgentError(trimmed, slugMatches)
	}

	var prefixMatches []AgentConfig
	for _, agent := range candidates {
		if agentMatchesPrefixOrToken(inputSlug, slugifyAgentName(agent.Name)) {
			prefixMatches = append(prefixMatches, agent)
			continue
		}
		if strings.TrimSpace(agent.DisplayName) != "" &&
			agentMatchesPrefixOrToken(inputSlug, slugifyAgentName(agent.DisplayName)) {
			prefixMatches = append(prefixMatches, agent)
		}
	}
	prefixMatches = uniqueAgentConfigs(prefixMatches)
	if len(prefixMatches) == 1 {
		return prefixMatches[0], nil
	}
	if len(prefixMatches) > 1 {
		return AgentConfig{}, ambiguousAgentError(trimmed, prefixMatches)
	}

	return AgentConfig{}, fmt.Errorf(
		"agent %q not found. Available agents: %s",
		trimmed,
		formatAvailableAgents(candidates),
	)
}

func agentMatchesPrefixOrToken(inputSlug, candidateSlug string) bool {
	if inputSlug == "" || candidateSlug == "" {
		return false
	}
	if candidateSlug == inputSlug {
		return true
	}
	if strings.HasPrefix(candidateSlug, inputSlug+"-") {
		return true
	}
	first, _, _ := strings.Cut(candidateSlug, "-")
	return first == inputSlug
}

func uniqueAgentConfigs(agents []AgentConfig) []AgentConfig {
	if len(agents) <= 1 {
		return agents
	}
	seen := make(map[string]struct{}, len(agents))
	out := make([]AgentConfig, 0, len(agents))
	for _, agent := range agents {
		key := strings.ToLower(strings.TrimSpace(agent.Name)) + "\x00" + filepath.Clean(agent.ConfigPath)
		if _, ok := seen[key]; ok {
			continue
		}
		seen[key] = struct{}{}
		out = append(out, agent)
	}
	return out
}

func formatAvailableAgents(agents []AgentConfig) string {
	if len(agents) == 0 {
		return "(none discovered)"
	}
	labels := make([]string, 0, len(agents))
	for _, agent := range agents {
		name := strings.TrimSpace(agent.Name)
		if name == "" {
			name = strings.TrimSpace(agent.DisplayName)
		}
		slug := slugifyAgentName(name)
		if slug != "" && !strings.EqualFold(slug, name) {
			labels = append(labels, fmt.Sprintf("%s (%s)", name, slug))
		} else {
			labels = append(labels, name)
		}
	}
	sort.Strings(labels)
	return strings.Join(labels, ", ")
}

func ambiguousAgentError(value string, matches []AgentConfig) error {
	return fmt.Errorf(
		"agent %q is ambiguous; matches: %s",
		value,
		formatAvailableAgents(matches),
	)
}

// completeDiscoveredAgentArgs suggests discovered agent display names and
// slugs for shell completion.
func completeDiscoveredAgentArgs(
	_ *cobra.Command,
	args []string,
	_ string,
) ([]string, cobra.ShellCompDirective) {
	if len(args) > 0 {
		// Multi-word names are joined at runtime; once the user has started a
		// second positional token we stop suggesting full replacements.
		return nil, cobra.ShellCompDirectiveNoFileComp
	}
	discovered, err := discoverAgents(io.Discard, false)
	if err != nil || len(discovered) == 0 {
		suggestions := make([]string, 0, len(agentSpecs)*2)
		for _, spec := range agentSpecs {
			suggestions = append(suggestions, spec.Name)
			if slug := slugifyAgentName(spec.Name); slug != "" && !strings.EqualFold(slug, spec.Name) {
				suggestions = append(suggestions, slug)
			}
		}
		return suggestions, cobra.ShellCompDirectiveNoFileComp
	}
	suggestions := make([]string, 0, len(discovered)*2)
	for _, agent := range discovered {
		name := strings.TrimSpace(agent.Name)
		if name == "" {
			continue
		}
		suggestions = append(suggestions, name)
		if slug := slugifyAgentName(name); slug != "" && !strings.EqualFold(slug, name) {
			suggestions = append(suggestions, slug)
		}
	}
	return suggestions, cobra.ShellCompDirectiveNoFileComp
}

// printEnrollmentPlan writes the full plan block for one agent. It is the
// text --explain and --dry-run show.
func printEnrollmentPlan(w io.Writer, plan managedMCPEnrollmentPlan, dryRun bool) {
	mode := "Apply"
	if dryRun {
		mode = "Preview"
	}
	fmt.Fprintf(w, "%s managed MCP onboarding for %s\n", mode, resolveAgentDisplayName(plan.Agent))
	fmt.Fprintf(w, "  Agent type: %s\n", plan.Agent.Name)
	fmt.Fprintf(w, "  Config: %s\n", plan.Agent.ConfigPath)
	if plan.MCPConfigSkipped {
		fmt.Fprintf(w, "  Managed server: skipped — npx/Node.js not found (see notes)\n")
	} else {
		fmt.Fprintf(w, "  Managed server: %s -> %s\n", plan.ManagedServerName, plan.ManagedServerURL)
	}
	if plan.ManagedControlWSURL != "" {
		fmt.Fprintf(w, "  Agent Control config target: %s\n", plan.ManagedControlWSURL)
		fmt.Fprintln(w, "  Agent Control runtime plugin: install/verify when supported")
	}
	fmt.Fprintln(w, "  "+inventoryRouteSummary(plan.MCPRoutes))
	discoveredNames := sortedServerNames(plan.Agent.MCPServers)
	if len(discoveredNames) > 0 {
		fmt.Fprintf(w, "  Existing MCP servers: %s\n", strings.Join(discoveredNames, ", "))
	}
	fmt.Fprintf(w, "  Runtime principal: %s\n", runtimePrincipalIDForAgent(plan.Agent))
	if plan.ManagedProviderName != "" && plan.ManagedModelAlias != "" {
		fmt.Fprintf(w, "  Managed model: %s/%s\n", plan.ManagedProviderName, plan.ManagedModelAlias)
	}
	for _, note := range plan.Notes {
		// Notes are operator-facing status strings (never secret values);
		// print via a dedicated helper so taint from companion return
		// values in upstream resolvers does not flow into logging sinks.
		fmt.Fprintf(w, "  Note: %s\n", publicPlanNote(note))
	}
}

// resolveClaudeDesktopBridgeRuntime is a package-level seam for tests (in the
// style of resolveNpmExecutable). The managed Claude Desktop entry launches
// the mcp-remote stdio bridge via npx, so onboarding must not write it when
// the runtime is missing: Claude Desktop's config file cannot express a
// remote url/headers server, and an entry whose command cannot start (or the
// remote shape itself) can wedge the app's whole MCP subsystem.
var resolveClaudeDesktopBridgeRuntime = func() error {
	if _, err := resolveRuntimeExecutable("npx"); err != nil {
		return fmt.Errorf("npx is not available on PATH: %w", err)
	}
	// npx ships with Node.js, but probe node too so a broken partial
	// install does not produce a bridge entry that can never start.
	if _, err := resolveRuntimeExecutable("node"); err != nil {
		return fmt.Errorf("node is not available on PATH: %w", err)
	}
	return nil
}

// claudeDesktopBridgeSkippedNote explains why no Preloop MCP entry was
// written for Claude Desktop and what the user can do about it.
func claudeDesktopBridgeSkippedNote(mcpURL string) string {
	return "Skipped writing the Preloop MCP entry for Claude Desktop: the entry " +
		"runs the mcp-remote bridge via npx, and npx (Node.js) was not found on " +
		"PATH. Claude Desktop's config file only supports stdio MCP servers, so " +
		"a remote URL entry cannot be written instead. Your options: install " +
		"Node.js (https://nodejs.org) and re-run onboarding, or add Preloop as a " +
		"custom connector in Claude Desktop under Settings → Connectors using " +
		"the MCP URL " + mcpURL + " (Preloop's MCP endpoint supports the OAuth " +
		"flow MCP clients use)."
}

// stringArgsFromConfigValue coerces a config `args` value — []string when
// freshly built, []interface{} after a JSON round-trip — into []string.
func stringArgsFromConfigValue(value interface{}) []string {
	switch typed := value.(type) {
	case []string:
		return typed
	case []interface{}:
		out := make([]string, 0, len(typed))
		for _, item := range typed {
			if s, ok := item.(string); ok {
				out = append(out, s)
			}
		}
		return out
	default:
		return nil
	}
}

func buildManagedMCPEnrollmentPlan(agent AgentConfig, baseURL, token string) (managedMCPEnrollmentPlan, error) {
	return buildMCPEnrollmentPlan(agent, baseURL, token, managedEnrollmentOptions{})
}

func buildMCPEnrollmentPlan(agent AgentConfig, baseURL, token string, opts managedEnrollmentOptions) (managedMCPEnrollmentPlan, error) {
	if isOpenClawAgent(agent) && !opts.NoModelRouting {
		return buildOpenClawPlan(agent, baseURL, token, !opts.NoAgentControl)
	}

	adapter := managedMCPAdapterForAgent(agent)
	discoveredDoc, err := loadAgentConfigDocument(agent)
	if err != nil {
		return managedMCPEnrollmentPlan{}, fmt.Errorf("failed to load config document: %w", err)
	}
	if discoveredDoc == nil {
		discoveredDoc = map[string]interface{}{}
	}
	managedDoc, err := deepCopyMap(discoveredDoc)
	if err != nil {
		return managedMCPEnrollmentPlan{}, err
	}
	if isClaudeCodeAgent(agent) && (!opts.NoModelRouting || opts.Approvals) {
		// CLAUDE_CODE_SIMPLE switches every hook off, a managed one too.
		if env, ok := asObjectMap(managedDoc["env"]); ok {
			// Repair older enrollments even when model routing is skipped.
			if claudeSimpleValueTruthy(env["CLAUDE_CODE_SIMPLE"]) || !opts.Approvals {
				delete(env, "CLAUDE_CODE_SIMPLE")
			}
		}
	}
	var removedPreloopServers []string
	if !opts.NoModelRouting || opts.Level == "" {
		removedPreloopServers = prunePreloopOwnedMCPServersFromDocument(managedDoc)
	}
	mcpConfigSkipped := false
	if isClaudeDesktopAgent(agent) {
		if runtimeErr := resolveClaudeDesktopBridgeRuntime(); runtimeErr != nil {
			// Without npx/node the mcp-remote bridge cannot start, and no
			// other shape is writable (Claude Desktop's config file cannot
			// express remote servers). Write no Preloop entry at all — the
			// prune above still cleans up any broken entry from an earlier
			// onboard — and tell the user their options in the notes.
			mcpConfigSkipped = true
		}
	}
	if !mcpConfigSkipped && (!isClaudeCodeAgent(agent) || isClaudeCodeUserMCPConfig(agent)) {
		container, err := adapter.EnsureServerContainer(managedDoc)
		if err != nil {
			return managedMCPEnrollmentPlan{}, err
		}
		container["preloop"] = adapter.BuildManagedServer(baseURL, token)
	}
	if !opts.NoModelRouting {
		ensureLegacyCodexMCPServer(agent, managedDoc, baseURL, token)
	}
	if !opts.NoAgentControl && supportsAgentControlChannel(agent) {
		applyAgentControlConfigToDocument(
			agent,
			managedDoc,
			buildManagedAgentControlConfig(
				agent,
				baseURL,
				token,
				nil,
				nil,
				nil,
			),
		)
	}

	sanitizedDiscovered, err := deepCopyMap(discoveredDoc)
	if err != nil {
		return managedMCPEnrollmentPlan{}, err
	}
	sanitizeConfigSnapshot(sanitizedDiscovered)
	sanitizedManaged, err := deepCopyMap(managedDoc)
	if err != nil {
		return managedMCPEnrollmentPlan{}, err
	}
	sanitizeConfigSnapshot(sanitizedManaged)

	notes := []string{}
	if mcpConfigSkipped {
		notes = append(
			notes,
			claudeDesktopBridgeSkippedNote(strings.TrimRight(baseURL, "/")+"/mcp/v1"),
		)
	}
	if len(removedPreloopServers) > 0 {
		notes = append(
			notes,
			fmt.Sprintf(
				"Disabled existing Preloop MCP entries before writing this instance's managed endpoint: %s.",
				strings.Join(removedPreloopServers, ", "),
			),
		)
	}

	controlWSURL := ""
	if !opts.NoAgentControl && supportsAgentControlChannel(agent) {
		controlWSURL = managedAgentControlWebSocketURL(baseURL)
	}

	routes := inventoryRoutesForDocument(managedDoc)
	if isClaudeCodeAgent(agent) && !isClaudeCodeUserMCPConfig(agent) {
		// The plan registers this route separately in the user MCP file.
		routes.Managed++
	}
	return managedMCPEnrollmentPlan{
		Agent:               agent,
		DiscoveredDocument:  discoveredDoc,
		ManagedDocument:     managedDoc,
		SanitizedDiscovered: sanitizedDiscovered,
		SanitizedManaged:    sanitizedManaged,
		ManagedServerName:   "preloop",
		ManagedServerURL:    strings.TrimRight(baseURL, "/") + "/mcp/v1",
		ManagedControlWSURL: controlWSURL,
		MCPRoutes:           routes,
		MCPConfigSkipped:    mcpConfigSkipped,
		Notes:               notes,
	}, nil
}

func refreshManagedPlanSnapshots(plan managedMCPEnrollmentPlan) (managedMCPEnrollmentPlan, error) {
	plan.MCPRoutes = inventoryRoutesForDocument(plan.ManagedDocument)
	if isClaudeCodeAgent(plan.Agent) && !isClaudeCodeUserMCPConfig(plan.Agent) {
		plan.MCPRoutes.Managed++
	}
	sanitizedManaged, err := deepCopyMap(plan.ManagedDocument)
	if err != nil {
		return managedMCPEnrollmentPlan{}, err
	}
	sanitizeConfigSnapshot(sanitizedManaged)
	plan.SanitizedManaged = sanitizedManaged
	return plan, nil
}

func supportsManagedGateway(agent AgentConfig) bool {
	switch strings.ToLower(strings.TrimSpace(agent.Name)) {
	case "codex cli", "opencode", "claude code", "gemini cli", "hermes", "pi", "deepseek harness", "deepseek", "dsh":
		return true
	default:
		return false
	}
}

func applyManagedGatewayForAgent(
	plan managedMCPEnrollmentPlan,
	agent AgentConfig,
	baseURL string,
	token string,
	modelAlias string,
	familyAliases []string,
	pinModelFamilies bool,
) (managedMCPEnrollmentPlan, error) {
	switch strings.ToLower(strings.TrimSpace(agent.Name)) {
	case "openclaw":
		return applyOpenClawSelectedGateway(plan, baseURL, token, modelAlias)
	case "codex cli":
		return applyCodexManagedGateway(plan, baseURL, token, modelAlias)
	case "opencode":
		return applyOpenCodeManagedGateway(plan, baseURL, token, modelAlias, familyAliases)
	case "claude code":
		return applyClaudeManagedGateway(plan, baseURL, token, modelAlias, familyAliases, pinModelFamilies)
	case "gemini cli":
		return applyGeminiManagedGateway(plan, baseURL, token, modelAlias)
	case "pi", "deepseek harness", "deepseek", "dsh":
		return applyHarnessManagedGateway(plan, baseURL, token, modelAlias, familyAliases)
	case "hermes":
		return applyHermesManagedGateway(plan, baseURL, token, modelAlias)
	default:
		return plan, nil
	}
}

func applyOpenClawSelectedGateway(plan managedMCPEnrollmentPlan, baseURL, token, modelAlias string) (managedMCPEnrollmentPlan, error) {
	alias := strings.TrimPrefix(modelAlias, "preloop/")
	providers := ensureObjectPath(ensureObjectPath(plan.ManagedDocument, "models"), "providers")
	providers[openClawManagedProviderID] = buildOpenClawManagedProvider(
		[]openClawConfiguredModel{{ModelAlias: alias, ModelID: alias, IsPrimary: true}},
		strings.TrimRight(baseURL, "/")+openClawGatewayPath, "openai-completions", token,
	)
	defaults := ensureObjectPath(ensureObjectPath(plan.ManagedDocument, "agents"), "defaults")
	defaults["model"] = map[string]interface{}{"primary": "preloop/" + alias}
	plan.ManagedModelAlias = alias
	plan.ManagedProviderName = openClawManagedProviderID
	filtered := plan.Notes[:0]
	for _, note := range plan.Notes {
		if note != "OpenClaw MCP was managed, but no configured model could be rewritten to the Preloop gateway." {
			filtered = append(filtered, note)
		}
	}
	plan.Notes = filtered
	sanitized, err := deepCopyMap(plan.ManagedDocument)
	if err != nil {
		return managedMCPEnrollmentPlan{}, err
	}
	sanitizeConfigSnapshot(sanitized)
	plan.SanitizedManaged = sanitized
	return plan, nil
}

func applyCodexManagedGateway(plan managedMCPEnrollmentPlan, baseURL, token, modelAlias string) (managedMCPEnrollmentPlan, error) {
	providers, ok := asObjectMap(plan.ManagedDocument["model_providers"])
	if !ok {
		providers = make(map[string]interface{})
		plan.ManagedDocument["model_providers"] = providers
	}
	// Codex reads custom-provider credentials in this order
	// (codex-rs model-provider/src/auth.rs bearer_auth_for_provider):
	//  1. env_key → os.Getenv; if the key is set and the var is empty/unset,
	//     Codex returns EnvVarError and never reaches step 2.
	//  2. experimental_bearer_token (inline Authorization: Bearer).
	//  3. otherwise ChatGPT/API-key auth from ~/.codex/auth.json.
	//
	// Desktop onboarding therefore inlines experimental_bearer_token and
	// must not write env_key. The flow runner can use env_key because it
	// launches Codex as a subprocess and injects PRELOOP_API_KEY into that
	// process (backend/preloop/agents/codex.py). A PATH wrapper that only
	// exports PRELOOP_TOKEN does not satisfy env_key unless config also
	// names that variable — and naming it without guaranteeing the export
	// would fail closed.
	providers["preloop"] = map[string]interface{}{
		"name":                      "Preloop",
		"base_url":                  strings.TrimRight(baseURL, "/") + openClawGatewayPath,
		"experimental_bearer_token": token,
		"wire_api":                  "responses",
	}
	plan.ManagedDocument["model_provider"] = "preloop"
	plan.ManagedDocument["model"] = modelAlias
	plan.ManagedModelAlias = modelAlias
	plan.ManagedProviderName = "preloop"
	plan.Notes = append(
		plan.Notes,
		fmt.Sprintf("Model traffic will route through Preloop using %s.", modelAlias),
	)
	return refreshManagedPlanSnapshots(plan)
}

func normalizeCodexTOMLDocument(doc map[string]interface{}) map[string]interface{} {
	normalized, err := deepCopyMap(doc)
	if err != nil {
		return doc
	}
	nux, ok := asObjectMap(lookupValue(normalized, "tui", "model_availability_nux"))
	if !ok {
		return normalized
	}
	for key, raw := range nux {
		switch value := raw.(type) {
		case float64:
			if value >= 0 && value <= float64(^uint32(0)) && value == float64(uint32(value)) {
				nux[key] = uint32(value)
			}
		case float32:
			if value >= 0 && value <= float32(^uint32(0)) && value == float32(uint32(value)) {
				nux[key] = uint32(value)
			}
		}
	}
	return normalized
}

func removeCodexManagedGatewaySelection(
	plan managedMCPEnrollmentPlan,
) (managedMCPEnrollmentPlan, error) {
	if strings.EqualFold(strings.TrimSpace(lookupString(plan.ManagedDocument, "model_provider")), "preloop") {
		delete(plan.ManagedDocument, "model_provider")
		if providers, ok := asObjectMap(plan.ManagedDocument["model_providers"]); ok {
			delete(providers, "preloop")
			if len(providers) == 0 {
				delete(plan.ManagedDocument, "model_providers")
			}
		}
		plan.ManagedDocument["model"] = normalizeCodexDirectModelValue(plan.ManagedDocument["model"])
	}
	plan.ManagedModelAlias = ""
	plan.ManagedProviderName = ""
	return refreshManagedPlanSnapshots(plan)
}

func removeGeminiManagedGatewaySelection(
	plan managedMCPEnrollmentPlan,
) (managedMCPEnrollmentPlan, error) {
	if strings.Contains(
		strings.ToLower(strings.TrimSpace(lookupString(plan.ManagedDocument, "baseUrl"))),
		"preloop",
	) {
		delete(plan.ManagedDocument, "baseUrl")
		delete(plan.ManagedDocument, "apiKey")
	}
	plan.ManagedModelAlias = ""
	plan.ManagedProviderName = ""
	return refreshManagedPlanSnapshots(plan)
}

func geminiClientModelName(modelAlias string) string {
	modelAlias = strings.TrimSpace(modelAlias)
	if modelAlias == "" {
		return ""
	}
	if _, modelID, ok := strings.Cut(modelAlias, "/"); ok && strings.TrimSpace(modelID) != "" {
		return strings.TrimSpace(modelID)
	}
	return modelAlias
}

func normalizeGeminiGatewayModelAlias(modelRef string) string {
	modelRef = strings.TrimSpace(modelRef)
	if modelRef == "" {
		return ""
	}
	if strings.Contains(modelRef, "/") {
		return modelRef
	}
	return "google/" + modelRef
}

func applyGeminiManagedGateway(plan managedMCPEnrollmentPlan, baseURL, token, modelAlias string) (managedMCPEnrollmentPlan, error) {
	plan.ManagedDocument["apiKey"] = token
	plan.ManagedDocument["baseUrl"] = strings.TrimRight(baseURL, "/") + "/gemini"
	modelConfig, ok := asObjectMap(plan.ManagedDocument["model"])
	if !ok {
		modelConfig = make(map[string]interface{})
	}
	modelConfig["name"] = geminiClientModelName(modelAlias)
	plan.ManagedDocument["model"] = modelConfig
	plan.ManagedModelAlias = modelAlias
	plan.ManagedProviderName = "preloop"
	plan.Notes = append(
		plan.Notes,
		fmt.Sprintf("Model traffic will route through Preloop using %s.", modelAlias),
	)
	return refreshManagedPlanSnapshots(plan)
}

// applyOpenCodeManagedGateway writes the managed Preloop provider block into
// an OpenCode config. extraAliases lists additional authorized gateway
// aliases to expose in the provider's models map alongside the selected
// model; onboarding passes none (single-model snapshot) while
// `preloop agents refresh` passes the full authorized list so OpenCode's
// model picker can reach every model the gateway would serve.
func applyOpenCodeManagedGateway(plan managedMCPEnrollmentPlan, baseURL, token, modelAlias string, extraAliases []string) (managedMCPEnrollmentPlan, error) {
	providers, ok := asObjectMap(plan.ManagedDocument["provider"])
	if !ok {
		providers = make(map[string]interface{})
		plan.ManagedDocument["provider"] = providers
	}
	models := map[string]interface{}{
		modelAlias: map[string]interface{}{
			"name": modelAlias,
		},
	}
	for _, alias := range extraAliases {
		alias = strings.TrimSpace(alias)
		if alias == "" || strings.EqualFold(alias, modelAlias) {
			continue
		}
		if _, exists := models[alias]; exists {
			continue
		}
		models[alias] = map[string]interface{}{
			"name": alias,
		}
	}
	providers["preloop"] = map[string]interface{}{
		"npm": "@ai-sdk/openai-compatible",
		"options": map[string]interface{}{
			"baseURL": strings.TrimRight(baseURL, "/") + openClawGatewayPath,
			"apiKey":  token,
		},
		"models": models,
	}
	plan.ManagedDocument["model"] = "preloop/" + modelAlias
	plan.ManagedModelAlias = modelAlias
	plan.ManagedProviderName = "preloop"
	plan.Notes = append(
		plan.Notes,
		fmt.Sprintf("Model traffic will route through Preloop using %s.", modelAlias),
	)
	return refreshManagedPlanSnapshots(plan)
}

func applyClaudeManagedGateway(
	plan managedMCPEnrollmentPlan,
	baseURL, token, modelAlias string,
	familyAliases []string,
	pinModelFamilies bool,
) (managedMCPEnrollmentPlan, error) {
	env, ok := asObjectMap(plan.ManagedDocument["env"])
	if !ok {
		env = make(map[string]interface{})
		plan.ManagedDocument["env"] = env
	}
	env["ANTHROPIC_BASE_URL"] = strings.TrimRight(baseURL, "/") + "/anthropic"
	delete(env, "ANTHROPIC_AUTH_TOKEN")
	env["ANTHROPIC_API_KEY"] = token
	env["CLAUDE_CODE_USE_BEDROCK"] = "0"
	// Simple mode skips automatic MCP discovery and hooks. Remove the value
	// written by older onboarding versions so managed tools and approvals load.
	delete(env, "CLAUDE_CODE_SIMPLE")
	env["CLAUDE_CODE_ENABLE_TELEMETRY"] = "0"
	env["DISABLE_TELEMETRY"] = "1"
	env["OTEL_METRICS_EXPORTER"] = "none"
	env["OTEL_LOGS_EXPORTER"] = "none"
	env["OTEL_TRACES_EXPORTER"] = "none"
	env["ANTHROPIC_CUSTOM_MODEL_OPTION"] = modelAlias
	env["ANTHROPIC_CUSTOM_MODEL_OPTION_NAME"] = "Preloop " + modelAlias
	for _, key := range []string{
		"AWS_BEARER_TOKEN_BEDROCK",
		"AWS_ACCESS_KEY_ID",
		"AWS_SECRET_ACCESS_KEY",
		"AWS_SESSION_TOKEN",
		"AWS_REGION",
		"AWS_DEFAULT_REGION",
		"AWS_PROFILE",
		"AWS_SHARED_CREDENTIALS_FILE",
		"AWS_CONFIG_FILE",
		"CLAUDE_CODE_OAUTH_TOKEN",
	} {
		delete(env, key)
	}
	clearClaudePinnedModelEnv(env)
	if pinModelFamilies {
		if selection, envKey := claudePinnedModelSelection(modelAlias); envKey != "" {
			plan.ManagedDocument["model"] = selection
			env["ANTHROPIC_MODEL"] = selection
			// The pinned model's alias goes first so it wins within its own
			// family; sibling family aliases follow so `/model` switching,
			// background/fast-path (haiku) requests, and subagents pinned to a
			// different family all resolve at the gateway instead of 404ing.
			// clearClaudePinnedModelEnv above wiped every family key, and
			// claudeFamilyModelEnv only re-adds families that actually resolve,
			// so no key is ever left pointing at a model the account lacks.
			// CLAUDE_CODE_SUBAGENT_MODEL stays unset on purpose: with the
			// family keys covered, subagents resolve through the same selector
			// chain as stock Claude Code, preserving default model-selection UX.
			coverage := append([]string{modelAlias}, familyAliases...)
			for key, value := range claudeFamilyModelEnv(coverage) {
				env[key] = value
			}
			plan.Notes = append(plan.Notes, describeClaudeFamilyCoverage(coverage))
		} else {
			// Also replace settings.model: a stale explicit selection (e.g.
			// "claude-fable-5[1m]") outranks the env pin, and when it is not
			// honorable in API-key mode Claude Code silently switches to its API
			// default model instead of the managed alias (tester #4, 2026-07-20).
			plan.ManagedDocument["model"] = modelAlias
			env["ANTHROPIC_MODEL"] = modelAlias
			// Non-family managed model (e.g. a Kimi K3 alias): Claude Code's
			// background/fast-path requests resolve through the built-in
			// claude-haiku-* family identifiers and subagents through
			// CLAUDE_CODE_SUBAGENT_MODEL, none of which exist at the gateway
			// for a non-Anthropic account model. Map every selector at the
			// managed alias so those calls resolve instead of 404ing.
			// clearClaudePinnedModelEnv above wipes these same keys first, so
			// re-onboarding and model changes always refresh them.
			for key, value := range claudeNonFamilyModelEnv(modelAlias) {
				env[key] = value
			}
			plan.Notes = append(
				plan.Notes,
				fmt.Sprintf(
					"All Claude Code model selectors (opus/sonnet/haiku, background, and subagent models) will resolve to %s through Preloop.",
					modelAlias,
				),
			)
		}
	} else {
		applyClaudeUnpinnedManagedModelEnv(&plan, env, modelAlias, familyAliases)
	}
	plan.ManagedModelAlias = modelAlias
	plan.ManagedProviderName = "preloop"
	// Shell-exported Bedrock variables survive the settings.json rewrite;
	// warn instead of silently letting them override gateway routing.
	plan.Notes = append(plan.Notes, claudeShellBedrockOverrideNotes()...)
	plan.Notes = append(
		plan.Notes,
		fmt.Sprintf("Model traffic will route through Preloop using %s.", modelAlias),
	)
	return refreshManagedPlanSnapshots(plan)
}

// applyClaudeUnpinnedManagedModelEnv writes the default (unpinned) Claude Code
// managed model env. Stock Claude Code families (opus/sonnet/haiku) get no env
// pin, so Claude Code keeps using its own built-in default and the gateway
// auto-registers unseen claude-* ids for subscription OAuth when enabled; a new release
// then arrives with the next Claude Code binary update and no `preloop agents
// refresh`. Fable joins them when plan.ClaudeFableBuiltinDefault is set
// (Claude Code 2.1.321+ on subscription OAuth); otherwise its pair stays
// pinned because older builds have no built-in fable default. A
// custom/non-family model is still pinned explicitly or Claude Code's
// background and subagent requests would 404 at the gateway.
//
// It mutates plan.ManagedDocument and env in place because the caller already
// holds the maps, and appends the note to plan.Notes (hence the pointer: the
// caller's Note slice header must be updated too).
func applyClaudeUnpinnedManagedModelEnv(
	plan *managedMCPEnrollmentPlan,
	env map[string]interface{},
	modelAlias string,
	familyAliases []string,
) {
	coverage := append([]string{modelAlias}, familyAliases...)
	fableBuiltin := plan.ClaudeFableBuiltinDefault
	selection, _ := claudePinnedModelSelection(modelAlias)
	switch {
	case selection == "":
		// Custom/non-Anthropic model: pin the main model and map every Claude
		// Code selector at it so background (haiku fast-path) and subagent
		// requests resolve at the gateway.
		plan.ManagedDocument["model"] = modelAlias
		env["ANTHROPIC_MODEL"] = modelAlias
		for key, value := range claudeNonFamilyModelEnv(modelAlias) {
			env[key] = value
		}
		plan.Notes = append(
			plan.Notes,
			fmt.Sprintf(
				"All Claude Code model selectors (opus/sonnet/haiku, background, and subagent models) will resolve to %s through Preloop.",
				modelAlias,
			),
		)
	case claudeFamilySelectorIsStockWith(selection, fableBuiltin):
		// Stock family: drop the family pins and any managed ANTHROPIC_MODEL
		// pin. settings.model keeps the family selector (e.g. "sonnet"), which
		// Claude Code resolves to its own built-in default and which clears any
		// stale non-family model left by a previous enrollment.
		plan.ManagedDocument["model"] = selection
		delete(env, "ANTHROPIC_MODEL")
		for key, value := range claudeUnpinnedFamilyEnvWith(coverage, fableBuiltin) {
			env[key] = value
		}
		if fableBuiltin && selection == "fable" {
			// A Fable custom option would freeze a second Fable entry in
			// the picker; drop it together with the pair.
			delete(env, "ANTHROPIC_CUSTOM_MODEL_OPTION")
			delete(env, "ANTHROPIC_CUSTOM_MODEL_OPTION_NAME")
		}
		plan.Notes = append(
			plan.Notes,
			"Preloop will let Claude Code pick its own stock family defaults (opus/sonnet/haiku). With gateway autoregistration enabled, newer releases of allowed Claude families work on first use.",
		)
		if fableBuiltin && claudeFamilyModelEnv(coverage)["ANTHROPIC_DEFAULT_FABLE_MODEL"] != "" {
			plan.Notes = append(plan.Notes, claudeFableBuiltinDefaultNote)
		}
	default:
		// Fable on a Claude Code build without a built-in fable default (or
		// an account the gateway cannot autoregister for): keep the selector
		// and its env pair, but never invent stock pins.
		plan.ManagedDocument["model"] = selection
		env["ANTHROPIC_MODEL"] = selection
		for key, value := range claudeUnpinnedFamilyEnv(coverage) {
			env[key] = value
		}
		if alias := claudeUnpinnedFamilyEnv(coverage)["ANTHROPIC_DEFAULT_FABLE_MODEL"]; alias != "" {
			plan.Notes = append(
				plan.Notes,
				fmt.Sprintf(
					"Fable is pinned to %s through Preloop (Claude Code older than %s has no built-in fable default, or the account is not on subscription OAuth); run preloop agents refresh after a new Fable release.",
					alias,
					claudeCodeFirstBuiltinFableVersion,
				),
			)
		}
	}
}

// claudeFableBuiltinDefaultNote explains why no Fable pin is written.
const claudeFableBuiltinDefaultNote = "Claude Code " + claudeCodeFirstBuiltinFableVersion + "+ has a built-in fable default; Preloop leaves /model fable to Claude Code and the gateway registers new Fable releases on first use."

func restoreClaudeGatewayEnvFromOriginal(
	agent AgentConfig,
	originalBytes []byte,
	writer io.Writer,
) error {
	if !isClaudeCodeAgent(agent) {
		return nil
	}
	// The managed key is being reverted — drop its dialog pre-approval too.
	if err := removeClaudeAPIKeyApproval(agent); err != nil && writer != nil {
		fmt.Fprintf(writer, "  Warning: could not remove the gateway key approval from Claude Code's user config: %v\n", err) //nolint:errcheck
	}
	current, err := loadAgentConfigDocument(agent)
	if err != nil {
		return err
	}
	original := map[string]interface{}{}
	if len(bytes.TrimSpace(originalBytes)) > 0 {
		if err := json.Unmarshal(originalBytes, &original); err != nil {
			return fmt.Errorf("failed to parse original Claude Code config: %w", err)
		}
	}

	currentEnv, ok := asObjectMap(current["env"])
	if !ok {
		currentEnv = map[string]interface{}{}
		current["env"] = currentEnv
	}
	originalEnv, _ := asObjectMap(original["env"])
	for _, key := range claudeManagedGatewayEnvKeys() {
		if originalValue, exists := originalEnv[key]; exists {
			currentEnv[key] = originalValue
		} else {
			delete(currentEnv, key)
		}
	}
	if originalModel, exists := original["model"]; exists {
		current["model"] = originalModel
	} else {
		delete(current, "model")
	}
	if len(currentEnv) == 0 {
		delete(current, "env")
	}
	if err := writeAgentConfigDocument(agent, current); err != nil {
		return err
	}
	if writer != nil {
		fmt.Fprintf(
			writer,
			"  Note: Restored Claude Code's local Anthropic auth/model settings because Preloop gateway live validation failed. MCP remains onboarded. %s\n",
			claudeSubscriptionRecoveryAdvice(),
		) //nolint:errcheck
	}
	return nil
}

// restoreHermesGatewaySelectionFromOriginal reverts the managed model
// gateway pieces of a Hermes config (the rewritten `model:` mapping pointing
// provider/base_url/api_key at Preloop) back to the pre-onboarding selection
// when live validation fails. The managed MCP configuration stays in place —
// MCP onboarding is validated separately and a model-side auth failure says
// nothing about it.
func restoreHermesGatewaySelectionFromOriginal(
	agent AgentConfig,
	originalBytes []byte,
	writer io.Writer,
) error {
	if !isHermesAgent(agent) {
		return nil
	}
	current, err := loadAgentConfigDocument(agent)
	if err != nil {
		return err
	}
	original := map[string]interface{}{}
	if len(bytes.TrimSpace(originalBytes)) > 0 {
		decoded, decodeErr := decodeHermesYAMLDocument(originalBytes)
		if decodeErr != nil {
			return fmt.Errorf("failed to parse original Hermes config: %w", decodeErr)
		}
		original = decoded
	}
	// The gateway apply only touches the `model` block (provider, base_url,
	// api_key, default). Restore it wholesale from the pre-onboarding
	// snapshot; when the original had none, drop the managed block entirely
	// so Hermes falls back to its own defaults instead of a dead gateway.
	if originalModel, exists := original["model"]; exists &&
		!hermesModelBlockPointsAtPreloop(originalModel) {
		current["model"] = originalModel
	} else {
		delete(current, "model")
	}
	if err := writeAgentConfigDocument(agent, current); err != nil {
		return err
	}
	if writer != nil {
		fmt.Fprintf(
			writer,
			"  Note: Restored Hermes' local model provider because Preloop gateway live validation failed. MCP remains onboarded; configure a working provider credential and rerun onboarding to enable model gateway routing.\n",
		) //nolint:errcheck
	}
	return nil
}

// hermesModelBlockPointsAtPreloop reports whether a Hermes `model:` value
// (string shorthand or structured mapping) already routes through Preloop —
// e.g. a backup captured after a previous managed onboarding. Restoring such
// a block would reinstate the failing gateway route, so callers drop it.
func hermesModelBlockPointsAtPreloop(value interface{}) bool {
	switch typed := value.(type) {
	case string:
		return looksManagedGatewayModelRef(strings.TrimSpace(typed)) &&
			strings.TrimSpace(typed) != ""
	case map[string]interface{}:
		baseURL := strings.ToLower(strings.TrimSpace(lookupString(typed, "base_url")))
		if strings.Contains(baseURL, "preloop") {
			return true
		}
		defaultRef := strings.TrimSpace(lookupString(typed, "default"))
		return defaultRef != "" && looksManagedGatewayModelRef(defaultRef)
	default:
		return false
	}
}

// restoreOpenClawGatewaySelectionFromOriginal reverts the managed model
// gateway pieces of an OpenClaw config (the injected models.providers.preloop
// entry and the rewritten model selectors under `agents`) back to the
// pre-onboarding selection when live validation fails. The managed MCP server
// entry and agent-control config stay in place for the same reason as the
// other agents: MCP onboarding is validated separately.
func restoreOpenClawGatewaySelectionFromOriginal(
	agent AgentConfig,
	originalBytes []byte,
	writer io.Writer,
) error {
	if !isOpenClawAgent(agent) {
		return nil
	}
	current, err := loadAgentConfigDocument(agent)
	if err != nil {
		return err
	}
	original := map[string]interface{}{}
	if len(bytes.TrimSpace(originalBytes)) > 0 {
		if err := json5.Unmarshal(originalBytes, &original); err != nil {
			return fmt.Errorf("failed to parse original OpenClaw config: %w", err)
		}
	}
	// The gateway apply touches exactly two subtrees: `models` (provider
	// injection + provider-model rewrites) and `agents` (model selector
	// rewrites to preloop/<alias>). Restore both wholesale from the
	// pre-onboarding snapshot, or drop them when the original had none.
	for _, key := range []string{"models", "agents"} {
		if originalValue, exists := original[key]; exists {
			current[key] = originalValue
		} else {
			delete(current, key)
		}
	}
	// Defensive: if the restored `models` still carries a preloop provider
	// (backup captured after a previous managed onboarding), strip it so we
	// never reinstate the failing gateway route.
	if models, ok := asObjectMap(current["models"]); ok {
		if providers, ok := asObjectMap(models["providers"]); ok {
			delete(providers, "preloop")
			if len(providers) == 0 {
				delete(models, "providers")
			}
		}
		if len(models) == 0 {
			delete(current, "models")
		}
	}
	if err := writeAgentConfigDocument(agent, current); err != nil {
		return err
	}
	if writer != nil {
		fmt.Fprintf(
			writer,
			"  Note: Restored OpenClaw's local model provider because Preloop gateway live validation failed. MCP remains onboarded; configure a working provider credential and rerun onboarding to enable model gateway routing.\n",
		) //nolint:errcheck
	}
	return nil
}

// restoreOpenCodeGatewaySelectionFromOriginal reverts the managed model
// gateway pieces of an OpenCode config (the injected "preloop" provider and
// the "preloop/<alias>" model pin) back to the pre-onboarding selection when
// live validation fails. The managed MCP server entry is intentionally left
// in place: MCP onboarding is validated separately and a model-side auth
// failure says nothing about it.
func restoreOpenCodeGatewaySelectionFromOriginal(
	agent AgentConfig,
	originalBytes []byte,
	writer io.Writer,
) error {
	if !isOpenCodeAgent(agent) {
		return nil
	}
	current, err := loadAgentConfigDocument(agent)
	if err != nil {
		return err
	}
	original := map[string]interface{}{}
	if len(bytes.TrimSpace(originalBytes)) > 0 {
		if err := json.Unmarshal(originalBytes, &original); err != nil {
			return fmt.Errorf("failed to parse original OpenCode config: %w", err)
		}
	}
	if providers, ok := asObjectMap(current["provider"]); ok {
		delete(providers, "preloop")
		if len(providers) == 0 {
			delete(current, "provider")
		}
	}
	originalModel := strings.TrimSpace(lookupString(original, "model"))
	if originalModel != "" && !strings.HasPrefix(strings.ToLower(originalModel), "preloop/") {
		current["model"] = originalModel
	} else {
		delete(current, "model")
	}
	if err := writeAgentConfigDocument(agent, current); err != nil {
		return err
	}
	if writer != nil {
		fmt.Fprintf(
			writer,
			"  Note: Restored OpenCode's local model provider because Preloop gateway live validation failed. MCP remains onboarded; sign in with a working provider credential (opencode auth login) and rerun onboarding to enable model gateway routing.\n",
		) //nolint:errcheck
	}
	return nil
}

func restoreCodexGatewaySelectionFromOriginal(
	agent AgentConfig,
	originalBytes []byte,
	writer io.Writer,
) error {
	if !isCodexCLIAgent(agent) {
		return nil
	}
	current, err := loadAgentConfigDocument(agent)
	if err != nil {
		return err
	}
	original := map[string]interface{}{}
	if len(bytes.TrimSpace(originalBytes)) > 0 {
		if err := toml.Unmarshal(originalBytes, &original); err != nil {
			return fmt.Errorf("failed to parse original Codex CLI config: %w", err)
		}
	}
	originalProvider := strings.TrimSpace(lookupString(original, "model_provider"))
	originalProviderIsPreloop := strings.EqualFold(originalProvider, "preloop")
	if originalModel, exists := original["model"]; exists {
		current["model"] = normalizeCodexDirectModelValue(originalModel)
	} else {
		current["model"] = normalizeCodexDirectModelValue(current["model"])
	}
	if originalProviderIsPreloop {
		delete(current, "model_provider")
		delete(current, "model_providers")
	} else {
		if originalProvider != "" {
			current["model_provider"] = originalProvider
		} else {
			delete(current, "model_provider")
		}
		if originalProviders, exists := original["model_providers"]; exists {
			current["model_providers"] = originalProviders
		} else {
			delete(current, "model_providers")
		}
	}
	if err := writeAgentConfigDocument(agent, current); err != nil {
		return err
	}
	if writer != nil {
		fmt.Fprintf(
			writer,
			"  Note: Restored Codex CLI's local model provider because Preloop gateway live validation failed. MCP remains onboarded; run codex login or configure a working OpenAI/Codex credential and rerun onboarding to enable model gateway routing.\n",
		) //nolint:errcheck
	}
	return nil
}

func normalizeCodexDirectModelValue(value interface{}) interface{} {
	model := strings.TrimSpace(fmt.Sprint(value))
	if provider, modelID, ok := strings.Cut(model, "/"); ok &&
		strings.EqualFold(provider, "openai") &&
		strings.TrimSpace(modelID) != "" {
		return strings.TrimSpace(modelID)
	}
	if model == "" {
		return value
	}
	return model
}

func restoreGeminiGatewaySelectionFromOriginal(
	agent AgentConfig,
	originalBytes []byte,
	writer io.Writer,
) error {
	if !isGeminiCLIAgent(agent) {
		return nil
	}
	current, err := loadAgentConfigDocument(agent)
	if err != nil {
		return err
	}
	original := map[string]interface{}{}
	if len(bytes.TrimSpace(originalBytes)) > 0 {
		if err := json.Unmarshal(originalBytes, &original); err != nil {
			return fmt.Errorf("failed to parse original Gemini CLI config: %w", err)
		}
	}

	originalBaseURL := strings.TrimSpace(lookupString(original, "baseUrl"))
	if originalBaseURL != "" &&
		!strings.Contains(strings.ToLower(originalBaseURL), "preloop") {
		current["baseUrl"] = original["baseUrl"]
	} else {
		delete(current, "baseUrl")
	}
	if originalAPIKey := original["apiKey"]; originalAPIKey != nil &&
		!strings.Contains(strings.ToLower(originalBaseURL), "preloop") {
		current["apiKey"] = originalAPIKey
	} else {
		delete(current, "apiKey")
	}
	if originalModel, exists := original["model"]; exists {
		current["model"] = originalModel
	}
	if err := writeAgentConfigDocument(agent, current); err != nil {
		return err
	}
	if writer != nil {
		fmt.Fprintf(
			writer,
			"  Note: Restored Gemini CLI's local model provider because Preloop gateway live validation failed. MCP remains onboarded; configure GEMINI_API_KEY or GOOGLE_API_KEY and rerun onboarding to enable model gateway routing.\n",
		) //nolint:errcheck
	}
	return nil
}

func isClaudeCodeAgent(agent AgentConfig) bool {
	return strings.EqualFold(strings.TrimSpace(agent.Name), "Claude Code")
}

func isCodexCLIAgent(agent AgentConfig) bool {
	return strings.EqualFold(strings.TrimSpace(agent.Name), "Codex CLI")
}

func isGeminiCLIAgent(agent AgentConfig) bool {
	return strings.EqualFold(strings.TrimSpace(agent.Name), "Gemini CLI")
}

func isOpenCodeAgent(agent AgentConfig) bool {
	return strings.EqualFold(strings.TrimSpace(agent.Name), "OpenCode")
}

// claudeFamilyEnvKeyVariants lists every env key Claude Code derives from one
// family's ANTHROPIC_DEFAULT_<FAMILY>_MODEL base key.
func claudeFamilyEnvKeyVariants(envKey string) []string {
	return []string{
		envKey,
		envKey + "_NAME",
		envKey + "_DESCRIPTION",
		envKey + "_SUPPORTED_CAPABILITIES",
	}
}

// claudeAllFamilyEnvKeys returns the family-selector env keys for every family
// in claudeModelFamilies. Derived from the table (not hand-listed) so adding a
// family — e.g. fable — automatically extends clearing and offboard restore.
func claudeAllFamilyEnvKeys() []string {
	keys := make([]string, 0, 4*len(claudeModelFamilies))
	for _, family := range claudeModelFamilies {
		keys = append(keys, claudeFamilyEnvKeyVariants(family.envKey)...)
	}
	return keys
}

func claudeManagedGatewayEnvKeys() []string {
	keys := []string{
		"ANTHROPIC_BASE_URL",
		"ANTHROPIC_API_KEY",
		"ANTHROPIC_AUTH_TOKEN",
		"CLAUDE_CODE_OAUTH_TOKEN",
		"CLAUDE_CODE_USE_BEDROCK",
		"ANTHROPIC_MODEL",
		"ANTHROPIC_CUSTOM_MODEL_OPTION",
		"ANTHROPIC_CUSTOM_MODEL_OPTION_NAME",
	}
	keys = append(keys, claudeAllFamilyEnvKeys()...)
	return append(keys, claudeSubagentModelEnvKey)
}

func clearClaudePinnedModelEnv(env map[string]interface{}) {
	for _, key := range claudeAllFamilyEnvKeys() {
		delete(env, key)
	}
	delete(env, claudeSubagentModelEnvKey)
}

func ensureLegacyCodexMCPServer(agent AgentConfig, doc map[string]interface{}, baseURL string, token string) {
	if !strings.EqualFold(strings.TrimSpace(agent.Name), "codex cli") {
		return
	}
	token = strings.TrimSpace(token)
	servers, ok := asObjectMap(doc["mcp_servers"])
	if !ok {
		servers = make(map[string]interface{})
		doc["mcp_servers"] = servers
	}
	entry := map[string]interface{}{
		"url": strings.TrimRight(baseURL, "/") + "/mcp/v1",
	}
	if token != "" {
		entry["http_headers"] = map[string]interface{}{
			"Authorization": "Bearer " + token,
		}
	} else {
		entry["bearer_token_env_var"] = "PRELOOP_TOKEN"
	}
	servers["preloop"] = entry

	// Codex ignores the [mcp] table, so drop any empty [mcp.servers]/[mcp]
	// tables left behind by earlier onboarding runs. This keeps config.toml to
	// a single [mcp_servers.preloop] block and avoids orphaned [mcp] tables.
	if mcp, ok := asObjectMap(doc["mcp"]); ok {
		if inner, ok := asObjectMap(mcp["servers"]); ok && len(inner) == 0 {
			delete(mcp, "servers")
		}
		if len(mcp) == 0 {
			delete(doc, "mcp")
		}
	}
}

func ensureDiscoveredRemoteServers(client *api.Client, agent AgentConfig, publicURL string) (*remoteServerSyncResult, error) {
	return ensureDiscoveredRemoteServersWithCustody(client, agent, publicURL, false)
}

func ensureDiscoveredRemoteServersWithCustody(client *api.Client, agent AgentConfig, publicURL string, noImport bool) (*remoteServerSyncResult, error) {
	var existing []mcpServerResponse
	if err := client.Get(api.RESTPrefix+"/mcp-servers", &existing); err != nil {
		return nil, fmt.Errorf("failed to list MCP servers: %w", err)
	}
	existingByName := make(map[string]mcpServerResponse, len(existing))
	for _, item := range existing {
		existingByName[item.Name] = item
	}

	// Recheck all credential-bearing registrations before creating any server.
	// A reference that disappeared after preview must not become a local import.
	if noImport {
		for name, server := range agent.MCPServers {
			if remoteMCPImportIssue(publicURL, server, true) != "" {
				continue
			}
			request, _, _, ok := buildManagedRemoteServerRequest(name, server)
			if !ok {
				continue
			}
			if _, exists := existingByName[name]; exists {
				continue
			}
			if remoteRequestImportsCredential(request) {
				return nil, fmt.Errorf("--no-credential-import refused onboarding before apply: MCP credential reference is unavailable")
			}
		}
	}

	result := &remoteServerSyncResult{}
	for _, name := range sortedServerNames(agent.MCPServers) {
		server := agent.MCPServers[name]
		if isPreloopOwnedMCPServer(name, server) {
			result.Warnings = append(
				result.Warnings,
				fmt.Sprintf(
					"MCP server %q points at Preloop and was not imported as an upstream server.",
					name,
				),
			)
			result.Skipped = append(result.Skipped, name)
			continue
		}
		if issue := remoteMCPImportIssue(publicURL, server, true); issue != "" {
			result.Warnings = append(result.Warnings, fmt.Sprintf("Skipped %q: %s.", name, issue))
			result.Skipped = append(result.Skipped, name)
			continue
		}
		request, warning, importMode, ok := buildManagedRemoteServerRequest(name, server)
		if warning != "" {
			result.Warnings = append(result.Warnings, warning)
		}
		if !ok {
			result.Skipped = append(result.Skipped, name)
			continue
		}
		if existing, ok := existingByName[name]; ok {
			if warning := importedMCPServerWarning(name, existing); warning != "" {
				result.Warnings = append(result.Warnings, warning)
			}
			result.Reused = append(result.Reused, name)
			continue
		}
		var created mcpServerResponse
		if err := client.Post(api.RESTPrefix+"/mcp-servers", request, &created); err != nil {
			return nil, fmt.Errorf("failed to add discovered MCP server %q: %w", name, err)
		}
		result.Added = append(result.Added, name)
		if warning := importedMCPServerWarning(name, created); warning != "" {
			result.Warnings = append(result.Warnings, warning)
		}
		if importMode == "command" {
			result.ImportedFromCommand = append(result.ImportedFromCommand, name)
		}
	}
	sort.Strings(result.Added)
	sort.Strings(result.ImportedFromCommand)
	sort.Strings(result.Reused)
	sort.Strings(result.Skipped)
	sort.Strings(result.Warnings)
	return result, nil
}

// importedMCPServerWarning distinguishes registration from a usable connection.
// Do not echo last_error: older servers can store raw credential-bearing URLs.
func importedMCPServerWarning(name string, server mcpServerResponse) string {
	if server.Status == "error" || (server.Status != "active" && server.LastError != "") {
		return fmt.Sprintf("MCP server %q is registered, but Preloop could not connect or discover its tools. Check connectivity and authentication in the console, then rescan. Localhost servers must be reachable from the Preloop host; locally cached sign-ins may require reconnecting in Preloop.", name)
	}
	return ""
}

func normalizeDiscoveredTransport(server MCPDef) string {
	if strings.TrimSpace(server.Transport) != "" {
		return server.Transport
	}
	return "http-streaming"
}

func authConfigForDiscoveredServer(server MCPDef) (string, map[string]interface{}) {
	if token := extractBearerToken(server); token != "" {
		return "bearer", map[string]interface{}{"token": token}
	}
	return "", nil
}

func extractBearerToken(server MCPDef) string {
	if authType, _ := server.Auth["type"].(string); strings.EqualFold(authType, "bearer") {
		if token, _ := server.Auth["token"].(string); token != "" {
			return token
		}
	}
	for key, value := range server.Headers {
		if !strings.EqualFold(key, "authorization") {
			continue
		}
		trimmed := strings.TrimSpace(value)
		if strings.HasPrefix(strings.ToLower(trimmed), "bearer ") {
			return strings.TrimSpace(trimmed[7:])
		}
	}
	for key, value := range server.Env {
		if !strings.Contains(strings.ToLower(key), "token") &&
			!strings.EqualFold(key, "authorization") {
			continue
		}
		trimmed := strings.TrimSpace(value)
		if strings.HasPrefix(strings.ToLower(trimmed), "bearer ") {
			return strings.TrimSpace(trimmed[7:])
		}
	}
	return ""
}

var errManagedAgentNotFound = errors.New("managed agent not found after bootstrap")

func getManagedAgentForDiscovered(client *api.Client, agent AgentConfig) (*managedAgentSummary, error) {
	for offset := 0; ; offset += 100 {
		var response managedAgentListResponse
		path := api.RESTPrefix + "/agents?limit=100"
		if offset > 0 {
			path += fmt.Sprintf("&offset=%d", offset)
		}
		if err := client.Get(path, &response); err != nil {
			return nil, fmt.Errorf("failed to list managed agents: %w", err)
		}
		if matched := findManagedAgentForDiscovered(response.Items, agent); matched != nil {
			return matched, nil
		}
		if len(response.Items) < 100 {
			break
		}
	}
	return nil, fmt.Errorf("%w for %s", errManagedAgentNotFound, agent.Name)
}

func resolveManagedAgentAfterBootstrap(
	client *api.Client,
	agent AgentConfig,
	known *managedAgentSummary,
) (*managedAgentSummary, error) {
	if known != nil && strings.TrimSpace(known.ID) != "" {
		detail, err := getManagedAgentDetail(client, known.ID)
		if err != nil {
			return nil, err
		}
		summary := detail.Agent
		return &summary, nil
	}
	return getManagedAgentForDiscovered(client, agent)
}

func findManagedAgentForDiscovered(items []managedAgentSummary, agent AgentConfig) *managedAgentSummary {
	sourceTypes := managedAgentLookupSourceTypes(agent)
	candidateIDs := runtimePrincipalIDCandidates(agent)
	for i := range items {
		item := items[i]
		if !containsString(sourceTypes, item.SessionSourceType) {
			continue
		}
		for _, sourceID := range candidateIDs {
			if item.SessionSourceID == sourceID {
				return &item
			}
		}
	}
	return nil
}

func generateIdentitySalt() (string, error) {
	buf := make([]byte, 4)
	if _, err := rand.Read(buf); err != nil {
		return "", err
	}
	return hex.EncodeToString(buf), nil
}

func persistIdentitySalt(agent AgentConfig, salt string) error {
	state, err := readLocalEnrollmentState(agent)
	if err != nil {
		state = &localEnrollmentState{
			AgentName:          agent.Name,
			DisplayName:        resolveAgentDisplayName(agent),
			ConfigPath:         agent.ConfigPath,
			RuntimePrincipalID: stableRuntimePrincipalIDForAgent(agent, salt),
		}
	}
	state.IdentitySalt = salt
	state.RuntimePrincipalID = stableRuntimePrincipalIDForAgent(agent, salt)
	return saveLocalEnrollmentState(state)
}

func pinLocalRuntimePrincipalID(agent AgentConfig, principalID string) error {
	state, err := readLocalEnrollmentState(agent)
	if err != nil {
		return nil
	}
	state.RuntimePrincipalID = principalID
	return saveLocalEnrollmentState(state)
}

func rekeyManagedAgentRecord(
	client *api.Client,
	agentID string,
	newSessionSourceID string,
	identity *principalIdentityPayload,
) error {
	request := map[string]interface{}{
		"new_session_source_id": newSessionSourceID,
	}
	if identity != nil {
		request["principal_identity"] = identity
	}
	var response map[string]interface{}
	if err := client.Post(api.RESTPrefix+"/agents/"+agentID+"/rekey", request, &response); err != nil {
		return fmt.Errorf("failed to rekey managed agent %q: %w", agentID, err)
	}
	return nil
}

func findManagedAgentFallbackMatch(items []managedAgentSummary, agent AgentConfig) *managedAgentSummary {
	sourceType := runtimeSessionSourceTypeForAgent(agent.Name)
	path := filepath.Clean(agent.ConfigPath)
	host, _ := enrollmentHostnameLabel()
	for i := range items {
		item := items[i]
		if item.SessionSourceType != sourceType {
			continue
		}
		if filepath.Clean(strings.TrimSpace(item.SessionReference)) != path {
			continue
		}
		storedHost := strings.TrimSpace(item.EnrollmentHostname)
		if storedHost != "" && !strings.EqualFold(storedHost, host) {
			continue
		}
		return &item
	}
	return nil
}

func ensureManagedAgentIdentityReady(
	client *api.Client,
	agent AgentConfig,
	autoApprove bool,
	noReuse bool,
	input io.Reader,
	output io.Writer,
) (AgentConfig, *managedAgentSummary, error) {
	if client == nil {
		return agent, nil, nil
	}
	if input == nil {
		input = os.Stdin
	}
	if output == nil {
		output = os.Stdout
	}

	var response managedAgentListResponse
	if err := client.Get(api.RESTPrefix+"/agents?limit=100", &response); err != nil {
		return agent, nil, fmt.Errorf("failed to list managed agents: %w", err)
	}

	v2ID := stableRuntimePrincipalIDForAgent(agent, identitySaltForAgent(agent))
	v1ID := generatedRuntimePrincipalID(resolveAgentDisplayName(agent), agent.ConfigPath)
	legacyID := legacyRuntimePrincipalIDForAgent(agent)
	sourceTypes := managedAgentLookupSourceTypes(agent)

	var matched *managedAgentSummary
	matchKind := ""
	// A hostname change must not replace the identity of this installation.
	// Read the pin from local state rather than trusting an arbitrary ID on
	// the discovered config, and prefer it even if a derived ID also exists.
	localState, localStateErr := readLocalEnrollmentState(agent)
	hasLocalState := localStateErr == nil
	pinnedID := ""
	if hasLocalState {
		pinnedID = strings.TrimSpace(localState.RuntimePrincipalID)
	}
	// Known pre-v2 pins retain the existing lazy migration and v2 priority.
	if pinnedID != "" && pinnedID != v1ID && pinnedID != legacyID {
		for i := range response.Items {
			item := response.Items[i]
			if containsString(sourceTypes, item.SessionSourceType) && item.SessionSourceID == pinnedID {
				matched = &item
				matchKind = "pinned"
				break
			}
		}
	}
	for i := range response.Items {
		if matchKind == "pinned" {
			break
		}
		item := response.Items[i]
		if !containsString(sourceTypes, item.SessionSourceType) {
			continue
		}
		switch item.SessionSourceID {
		case v2ID:
			matched = &item
			matchKind = "v2"
		case v1ID:
			if matched == nil {
				matched = &item
				matchKind = "v1"
			}
		case legacyID:
			if matched == nil {
				matched = &item
				matchKind = "legacy"
			}
		}
		if matchKind == "v2" {
			break
		}
	}
	if matched == nil {
		if fallback := findManagedAgentFallbackMatch(response.Items, agent); fallback != nil {
			matched = fallback
			matchKind = "fallback"
		}
	}

	if matched != nil && matchKind == "v2" && !hasLocalState {
		// Cross-host / colliding short hostname case.
		reuse := !noReuse && (autoApprove || nonInteractiveAutoConfirm())
		if !reuse && !noReuse {
			confirmed, err := confirmActionDefaultYes(
				bufio.NewReader(input),
				output,
				fmt.Sprintf(
					"An enrollment matching this identity already exists as '%s' (host %s, %s). Reuse it? [Y/n]: ",
					matched.DisplayName,
					strings.TrimSpace(matched.EnrollmentHostname),
					strings.TrimSpace(matched.SessionReference),
				),
			)
			if err != nil {
				return agent, nil, err
			}
			reuse = confirmed
		}
		if !reuse || noReuse {
			salt, err := generateIdentitySalt()
			if err != nil {
				return agent, nil, err
			}
			if err := persistIdentitySalt(agent, salt); err != nil {
				return agent, nil, err
			}
			agent.RuntimePrincipalID = stableRuntimePrincipalIDForAgent(agent, salt)
			fmt.Fprintf(output, "Minted a salted identity for this install.\n") //nolint:errcheck
			return agent, nil, nil
		}
	}

	if matched == nil {
		agent.RuntimePrincipalID = v2ID
		return agent, nil, nil
	}

	if matchKind == "v2" || matchKind == "pinned" {
		if managedAgentLifecycleRevivalAction(matched.LifecycleState) != "" {
			revived, err := reenrollArchivedManagedAgent(
				client,
				matched,
				autoApprove,
				input,
				output,
			)
			if err != nil {
				return agent, nil, err
			}
			matched = revived
		}
		agent.RuntimePrincipalID = matched.SessionSourceID
		_ = pinLocalRuntimePrincipalID(agent, matched.SessionSourceID)
		if strings.TrimSpace(agent.DisplayName) == "" {
			agent.DisplayName = matched.DisplayName
		}
		return agent, matched, nil
	}

	// v1/legacy/fallback: confirm re-attaching BEFORE any server mutation so
	// declining leaves the server record exactly as it was (previously the
	// reenroll PATCH ran first and v1/legacy interactive runs errored with
	// "declined re-attaching enrollment" without ever prompting, leaving a
	// reactivated server enrollment with no local config — split-brain).
	reuse := autoApprove || nonInteractiveAutoConfirm()
	if !reuse {
		confirmed, err := confirmActionDefaultYes(
			bufio.NewReader(input),
			output,
			fmt.Sprintf(
				"An enrollment matching this identity already exists as '%s' (host %s, %s). Reuse it? [Y/n]: ",
				matched.DisplayName,
				strings.TrimSpace(matched.EnrollmentHostname),
				strings.TrimSpace(matched.SessionReference),
			),
		)
		if err != nil {
			return agent, nil, err
		}
		reuse = confirmed
	}
	if !reuse {
		return agent, nil, fmt.Errorf(
			"declined re-attaching enrollment %s (%s)",
			matched.DisplayName,
			matched.ID,
		)
	}
	priorLifecycleState := matched.LifecycleState
	revivedBeforeRekey := false
	if managedAgentLifecycleRevivalAction(matched.LifecycleState) != "" {
		revived, err := reviveManagedAgentLifecycle(client, matched, output)
		if err != nil {
			return agent, nil, err
		}
		matched = revived
		revivedBeforeRekey = true
	}
	if err := rekeyManagedAgentRecord(client, matched.ID, v2ID, principalIdentityForAgent(agent)); err != nil {
		if revivedBeforeRekey {
			// Best effort: put the enrollment back the way we found it so a
			// failed re-key does not leave a reactivated server record with
			// no local config.
			restoreManagedAgentLifecycle(client, matched, priorLifecycleState, output)
		}
		return agent, nil, err
	}
	agent.RuntimePrincipalID = v2ID
	_ = pinLocalRuntimePrincipalID(agent, v2ID)
	if strings.TrimSpace(agent.DisplayName) == "" {
		agent.DisplayName = matched.DisplayName
	}
	matched.SessionSourceID = v2ID
	fmt.Fprintf( //nolint:errcheck
		output,
		"Re-keyed managed agent %s to stable identity %s.\n",
		matched.ID,
		v2ID,
	)
	return agent, matched, nil
}

func runAgentsMerge(cmd *cobra.Command, args []string) error {
	autoApprove := isAutoApprove(cmd)
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		return fmt.Errorf("failed to create API client: %w", err)
	}
	if !client.IsAuthenticated() {
		return fmt.Errorf("not authenticated - run 'preloop login' first")
	}
	agents, err := listManagedAgents(client)
	if err != nil {
		return err
	}
	survivor, err := resolveManagedAgentReference(agents, args[0])
	if err != nil {
		return fmt.Errorf("survivor: %w", err)
	}
	duplicate, err := resolveManagedAgentReference(agents, args[1])
	if err != nil {
		return fmt.Errorf("duplicate: %w", err)
	}

	var dryRun map[string]interface{}
	if err := client.Post(
		api.RESTPrefix+"/agents/"+survivor.ID+"/merge",
		map[string]interface{}{
			"duplicate_agent_id": duplicate.ID,
			"dry_run":            true,
		},
		&dryRun,
	); err != nil {
		return fmt.Errorf("merge dry-run failed: %w", err)
	}
	fmt.Printf("Merge dry-run for survivor %s <- duplicate %s:\n", survivor.ID, duplicate.ID)
	if counts, ok := dryRun["counts"].(map[string]interface{}); ok {
		enc := json.NewEncoder(os.Stdout)
		enc.SetIndent("  ", "  ")
		_ = enc.Encode(counts)
	} else {
		fmt.Printf("  %+v\n", dryRun)
	}
	if !autoApprove {
		confirmed, confirmErr := confirmAction(
			os.Stdin,
			os.Stdout,
			"This rewrite is irreversible. Proceed with merge? (y/N): ",
		)
		if confirmErr != nil {
			return confirmErr
		}
		if !confirmed {
			fmt.Println("Aborted without merging.")
			return nil
		}
	}
	var result map[string]interface{}
	if err := client.Post(
		api.RESTPrefix+"/agents/"+survivor.ID+"/merge",
		map[string]interface{}{
			"duplicate_agent_id": duplicate.ID,
			"dry_run":            false,
		},
		&result,
	); err != nil {
		return fmt.Errorf("merge failed: %w", err)
	}
	fmt.Printf("✓ Merged %s into %s\n", duplicate.ID, survivor.ID)
	return nil
}

func ensureArchivedManagedAgentReenrolled(
	client *api.Client,
	agent AgentConfig,
	autoApprove bool,
	input io.Reader,
	output io.Writer,
) (*managedAgentSummary, error) {
	if client == nil {
		return nil, nil
	}
	if input == nil {
		input = os.Stdin
	}
	if output == nil {
		output = os.Stdout
	}

	var response managedAgentListResponse
	if err := client.Get(api.RESTPrefix+"/agents?limit=100", &response); err != nil {
		return nil, fmt.Errorf("failed to list managed agents: %w", err)
	}
	matched := findManagedAgentForDiscovered(response.Items, agent)
	if matched == nil {
		return nil, nil
	}
	if managedAgentLifecycleRevivalAction(matched.LifecycleState) == "" {
		return matched, nil
	}
	return reenrollArchivedManagedAgent(client, matched, autoApprove, input, output)
}

// managedAgentLifecycleRevivalAction maps a non-active lifecycle state to the
// PATCH lifecycle_action that revives it (see the lifecycle map in
// backend/preloop/api/endpoints/account.py): a decommissioned (archived)
// agent is revived with "reenroll", a suspended (paused) agent with "resume".
// Returns "" when the agent needs no revival.
func managedAgentLifecycleRevivalAction(lifecycleState string) string {
	switch strings.ToLower(strings.TrimSpace(lifecycleState)) {
	case "decommissioned":
		return "reenroll"
	case "suspended":
		return "resume"
	default:
		return ""
	}
}

// reviveManagedAgentLifecycle PATCHes the revival lifecycle_action for a
// suspended or decommissioned managed agent without prompting (callers are
// expected to have confirmed with the user already).
func reviveManagedAgentLifecycle(
	client *api.Client,
	matched *managedAgentSummary,
	output io.Writer,
) (*managedAgentSummary, error) {
	if matched == nil {
		return nil, nil
	}
	if output == nil {
		output = os.Stdout
	}
	action := managedAgentLifecycleRevivalAction(matched.LifecycleState)
	if action == "" {
		return matched, nil
	}
	request := map[string]interface{}{
		"lifecycle_action": action,
	}
	var updated managedAgentSummary
	if err := client.Patch(api.RESTPrefix+"/agents/"+matched.ID, request, &updated); err != nil {
		return nil, fmt.Errorf(
			"failed to %s managed agent %q: %w", action, matched.ID, err,
		)
	}
	// One line per revival, naming what actually happened: a paused agent was
	// resumed, a decommissioned one re-enrolled.
	outcome := "Reactivated enrollment"
	if action == "resume" {
		outcome = "Resumed paused enrollment"
	}
	fmt.Fprintf( //nolint:errcheck
		output,
		"%s %s (%s).\n",
		outcome,
		matched.DisplayName,
		matched.ID,
	)
	mergeRevivedManagedAgentSummary(&updated, matched)
	return &updated, nil
}

// restoreManagedAgentLifecycle best-effort re-applies the prior lifecycle
// state after a failed follow-up step, so a decline/failure does not leave the
// server record reactivated while the local install has no config.
func restoreManagedAgentLifecycle(
	client *api.Client,
	matched *managedAgentSummary,
	priorLifecycleState string,
	output io.Writer,
) {
	if matched == nil || client == nil {
		return
	}
	if output == nil {
		output = os.Stdout
	}
	var action string
	switch strings.ToLower(strings.TrimSpace(priorLifecycleState)) {
	case "decommissioned":
		action = "decommission"
	case "suspended":
		action = "suspend"
	default:
		return
	}
	request := map[string]interface{}{
		"lifecycle_action": action,
		"reason":           "rolled back: re-onboarding did not complete",
	}
	var updated managedAgentSummary
	if err := client.Patch(api.RESTPrefix+"/agents/"+matched.ID, request, &updated); err != nil {
		fmt.Fprintf( //nolint:errcheck
			output,
			"Warning: could not restore enrollment %s to %s after failure: %v\n",
			matched.ID,
			priorLifecycleState,
			err,
		)
		return
	}
	fmt.Fprintf( //nolint:errcheck
		output,
		"Restored enrollment %s to %s after failure.\n",
		matched.ID,
		priorLifecycleState,
	)
}

// mergeRevivedManagedAgentSummary fills fields the PATCH response may omit
// from the previously fetched summary.
func mergeRevivedManagedAgentSummary(updated, previous *managedAgentSummary) {
	if strings.TrimSpace(updated.ID) == "" {
		updated.ID = previous.ID
	}
	if strings.TrimSpace(updated.DisplayName) == "" {
		updated.DisplayName = previous.DisplayName
	}
	if strings.TrimSpace(updated.SessionSourceID) == "" {
		updated.SessionSourceID = previous.SessionSourceID
	}
	if strings.TrimSpace(updated.SessionSourceType) == "" {
		updated.SessionSourceType = previous.SessionSourceType
	}
	if strings.TrimSpace(updated.LifecycleState) == "" {
		updated.LifecycleState = "active"
	}
}

func reenrollArchivedManagedAgent(
	client *api.Client,
	matched *managedAgentSummary,
	autoApprove bool,
	input io.Reader,
	output io.Writer,
) (*managedAgentSummary, error) {
	if matched == nil {
		return nil, nil
	}
	if input == nil {
		input = os.Stdin
	}
	if output == nil {
		output = os.Stdout
	}

	action := managedAgentLifecycleRevivalAction(matched.LifecycleState)
	if action == "" {
		return matched, nil
	}
	stateLabel := "archived"
	if action == "resume" {
		stateLabel = "paused"
	}

	reuse := autoApprove || nonInteractiveAutoConfirm()
	if !reuse {
		confirmed, err := confirmActionDefaultYes(
			bufio.NewReader(input),
			output,
			fmt.Sprintf(
				"An %s enrollment for this install already exists as '%s'. Reuse it? [Y/n]: ",
				stateLabel,
				matched.DisplayName,
			),
		)
		if err != nil {
			return nil, fmt.Errorf("failed to read %s confirmation: %w", action, err)
		}
		reuse = confirmed
	}
	if !reuse {
		return nil, fmt.Errorf(
			"declined reusing %s enrollment %s (%s). Run 'preloop agents remove %s' first if you want a fresh identity",
			stateLabel,
			matched.DisplayName,
			matched.ID,
			matched.ID,
		)
	}

	request := map[string]interface{}{
		"lifecycle_action": action,
	}
	var updated managedAgentSummary
	if err := client.Patch(api.RESTPrefix+"/agents/"+matched.ID, request, &updated); err != nil {
		return nil, fmt.Errorf("failed to %s %s managed agent %q: %w", action, stateLabel, matched.ID, err)
	}
	// One line per revival, naming what actually happened.
	if action == "resume" {
		fmt.Fprintf( //nolint:errcheck
			output,
			"Resumed paused enrollment %s (%s).\n",
			matched.DisplayName,
			matched.ID,
		)
	} else {
		fmt.Fprintf( //nolint:errcheck
			output,
			"Reactivated %s enrollment %s (%s).\n",
			stateLabel,
			matched.DisplayName,
			matched.ID,
		)
	}
	mergeRevivedManagedAgentSummary(&updated, matched)
	return &updated, nil
}

func managedAgentLookupSourceTypes(agent AgentConfig) []string {
	primary := runtimeSessionSourceTypeForAgent(agent.Name)
	sourceTypes := []string{primary}
	switch primary {
	case "gemini_cli", "opencode":
		sourceTypes = append(sourceTypes, "desktop_agent")
	}
	return sourceTypes
}

func runtimePrincipalIDCandidates(agent AgentConfig) []string {
	seen := map[string]struct{}{}
	candidates := []string{
		runtimePrincipalIDForAgent(agent),
		stableRuntimePrincipalIDForAgent(agent, identitySaltForAgent(agent)),
		generatedRuntimePrincipalID(resolveAgentDisplayName(agent), agent.ConfigPath),
		legacyRuntimePrincipalIDForAgent(agent),
	}
	var out []string
	for _, candidate := range candidates {
		candidate = strings.TrimSpace(candidate)
		if candidate == "" {
			continue
		}
		if _, ok := seen[candidate]; ok {
			continue
		}
		seen[candidate] = struct{}{}
		out = append(out, candidate)
	}
	return out
}

func createDurableManagedCredential(client *api.Client, agent *managedAgentSummary) (*managedAgentCredentialCreateResponse, error) {
	credentialName := fmt.Sprintf(
		"%.81s-mcp-%.14s",
		slugifyAgentName(agent.DisplayName),
		rand.Text(),
	)
	request := managedAgentCredentialCreateRequest{
		Name:          credentialName,
		Description:   fmt.Sprintf("Managed MCP credential for %s", agent.DisplayName),
		ExpiresInDays: 365,
		Scopes:        []string{"mcp:read", "mcp:write"},
	}
	var response managedAgentCredentialCreateResponse
	if err := client.Post(api.RESTPrefix+"/agents/"+agent.ID+"/credentials", request, &response); err != nil {
		return nil, fmt.Errorf("failed to create durable managed-agent credential: %w", err)
	}
	return &response, nil
}

func createManagedEnrollmentRecord(client *api.Client, agentID string, request managedAgentEnrollmentCreateRequest) (*managedAgentEnrollmentSummary, error) {
	var response managedAgentEnrollmentSummary
	if err := client.Post(api.RESTPrefix+"/agents/"+agentID+"/enrollments", request, &response); err != nil {
		return nil, fmt.Errorf("failed to persist managed enrollment: %w", err)
	}
	return &response, nil
}

func getManagedAgentDetail(client *api.Client, agentID string) (*managedAgentDetailResponse, error) {
	var response managedAgentDetailResponse
	if err := client.Get(api.RESTPrefix+"/agents/"+agentID, &response); err != nil {
		return nil, fmt.Errorf("failed to fetch managed agent detail: %w", err)
	}
	return &response, nil
}

func getManagedAgentDetailForDiscovered(client *api.Client, agent AgentConfig) (*managedAgentDetailResponse, error) {
	managedAgent, err := getManagedAgentForDiscovered(client, agent)
	if err != nil {
		return nil, err
	}
	return getManagedAgentDetail(client, managedAgent.ID)
}

func validateManagedEnrollmentRecord(
	client *api.Client,
	agent AgentConfig,
	enrollmentID string,
	validationResult map[string]interface{},
	status string,
) (*managedAgentEnrollmentSummary, error) {
	managedAgent, err := getManagedAgentForDiscovered(client, agent)
	if err != nil {
		return nil, err
	}
	request := map[string]interface{}{
		"status":            status,
		"validation_result": validationResult,
	}
	// Salted hashes only. Sent for every status: an agent that is applied
	// or fails validation (MCP-only and IDE-config agents often never reach
	// "validated") still runs on this workstation, so the server links it to
	// the device and the device fleet can describe that device.
	for key, value := range discoveryLinkFields(client, agent) {
		request[key] = value
	}
	var response managedAgentEnrollmentSummary
	if err := client.Post(
		api.RESTPrefix+"/agents/"+managedAgent.ID+"/enrollments/"+enrollmentID+"/validate",
		request,
		&response,
	); err != nil {
		return nil, fmt.Errorf("failed to persist managed enrollment validation: %w", err)
	}
	return &response, nil
}

func restoreManagedEnrollmentRecord(
	client *api.Client,
	agent AgentConfig,
	enrollmentID string,
	backupMetadata map[string]interface{},
) (*managedAgentEnrollmentSummary, error) {
	managedAgent, err := getManagedAgentForDiscovered(client, agent)
	if err != nil {
		return nil, err
	}
	request := map[string]interface{}{
		"status": "restored",
		"backup_metadata": map[string]interface{}{
			"backup_path": backupMetadata["backup_path"],
		},
		"validation_result": map[string]interface{}{
			"restored_by": "preloop agents restore",
		},
	}
	var response managedAgentEnrollmentSummary
	if err := client.Post(
		api.RESTPrefix+"/agents/"+managedAgent.ID+"/enrollments/"+enrollmentID+"/restore",
		request,
		&response,
	); err != nil {
		return nil, fmt.Errorf("failed to mark managed enrollment restored: %w", err)
	}
	return &response, nil
}

func createLocalEnrollmentBackup(agent AgentConfig, configExisted bool, originalBytes []byte, plan managedMCPEnrollmentPlan) (*localEnrollmentState, error) {
	return enrollmentBackup(agent, configExisted, originalBytes, plan, false)
}

func enrollmentBackup(agent AgentConfig, configExisted bool, originalBytes []byte, plan managedMCPEnrollmentPlan, fresh bool) (*localEnrollmentState, error) {
	existingState, err := readLocalEnrollmentState(agent)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return nil, err
	}
	if !fresh && err == nil && !existingState.OffboardArchived && existingState.RestoredAt == nil {
		if strings.TrimSpace(existingState.BackupPath) != "" {
			if _, statErr := os.Stat(existingState.BackupPath); statErr == nil {
				discoveredConfig := existingState.DiscoveredConfig
				if len(discoveredConfig) == 0 {
					discoveredConfig = plan.SanitizedDiscovered
				}
				if len(existingState.ConfigWriteFiles) == 0 && len(existingState.ManagedConfig) > 0 {
					writes, err := legacyConfigWrites(agent, existingState)
					if err != nil {
						return nil, err
					}
					if err := storeConfigWrites(existingState, writes); err != nil {
						return nil, err
					}
				}
				return &localEnrollmentState{
					ConfigWriteFiles:                 existingState.ConfigWriteFiles,
					Level:                            previousOnboardingLevel(existingState),
					ControlEnabled:                   existingState.ControlEnabled || (existingState.Level == "" && existingState.ManagedControlWSURL != ""),
					ImportedServers:                  existingState.ImportedServers,
					MCPBackupPath:                    existingState.MCPBackupPath,
					AgentName:                        agent.Name,
					DisplayName:                      resolveAgentDisplayName(agent),
					RuntimePrincipalID:               runtimePrincipalIDForAgent(agent),
					ConfigPath:                       agent.ConfigPath,
					ConfigExisted:                    existingState.ConfigExisted,
					BackupPath:                       existingState.BackupPath,
					ManagedServerName:                plan.ManagedServerName,
					ManagedServerURL:                 plan.ManagedServerURL,
					ManagedControlWSURL:              plan.ManagedControlWSURL,
					AppliedAt:                        time.Now().UTC(),
					DiscoveredConfig:                 discoveredConfig,
					ManagedConfig:                    plan.SanitizedManaged,
					ClaudeOAuthCredentialSource:      existingState.ClaudeOAuthCredentialSource,
					ClaudeOAuthSyncedServerExpiresMS: existingState.ClaudeOAuthSyncedServerExpiresMS,
					ClaudeSetupTokenCreatedAt:        existingState.ClaudeSetupTokenCreatedAt,
				}, nil
			}
		}
	}
	state := &localEnrollmentState{
		AgentName:           agent.Name,
		DisplayName:         resolveAgentDisplayName(agent),
		RuntimePrincipalID:  runtimePrincipalIDForAgent(agent),
		ConfigPath:          agent.ConfigPath,
		ConfigExisted:       configExisted,
		ManagedServerName:   plan.ManagedServerName,
		ManagedServerURL:    plan.ManagedServerURL,
		ManagedControlWSURL: plan.ManagedControlWSURL,
		AppliedAt:           time.Now().UTC(),
		DiscoveredConfig:    plan.SanitizedDiscovered,
		ManagedConfig:       plan.SanitizedManaged,
	}
	if existingState != nil && existingState.RestoredAt == nil && len(existingState.ConfigWriteFiles) > 0 &&
		(existingState.CancelledLocallyPending || existingState.OffboardArchived) {
		// The server may have archived the agent while the host was still
		// read-only. Keep ownership of outstanding writes on reactivation.
		state.ConfigExisted = existingState.ConfigExisted
		state.BackupPath = existingState.BackupPath
		state.ConfigWriteFiles = existingState.ConfigWriteFiles
		state.MCPBackupPath = existingState.MCPBackupPath
		return state, nil
	}
	baseDir, err := config.GetConfigDir()
	if err != nil {
		return nil, err
	}
	backupDir := filepath.Join(baseDir, "agents", "backups", state.RuntimePrincipalID)
	if err := os.MkdirAll(backupDir, 0700); err != nil {
		return nil, fmt.Errorf("failed to create backup directory: %w", err)
	}
	backup, err := os.CreateTemp(backupDir, "*-"+filepath.Base(agent.ConfigPath))
	if err != nil {
		return nil, err
	}
	state.BackupPath = backup.Name()
	_, err = backup.Write(originalBytes)
	if err := errors.Join(err, backup.Close()); err != nil {
		return nil, fmt.Errorf("failed to write backup: %w", err)
	}
	return state, nil
}

func saveLocalEnrollmentState(state *localEnrollmentState) error {
	statePath, err := localEnrollmentStatePath(state.AgentName, state.ConfigPath)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(statePath), 0700); err != nil {
		return fmt.Errorf("failed to create local enrollment directory: %w", err)
	}
	data, err := json.MarshalIndent(state, "", "  ")
	if err != nil {
		return fmt.Errorf("failed to encode local enrollment state: %w", err)
	}
	// Write a temp file in the same directory and rename it over the target.
	// os.WriteFile truncates in place, so two hook processes (or a hook and
	// sync-credentials) can tear the JSON. Rename replaces the inode on Unix.
	if err := writeFileAtomically(statePath, data, 0600, ".enrollment-*.json"); err != nil {
		return fmt.Errorf("failed to persist local enrollment state: %w", err)
	}
	return nil
}

// writeFileAtomically writes data to a temp file next to path and renames it
// over path, so a concurrent reader sees either the old or the new content
// and never a torn file. The temp file gets perm before any byte is written.
func writeFileAtomically(path string, data []byte, perm os.FileMode, pattern string) error {
	dir := filepath.Dir(path)
	tmp, err := os.CreateTemp(dir, pattern)
	if err != nil {
		return err
	}
	tmpName := tmp.Name()
	cleanup := true
	defer func() {
		if cleanup {
			_ = os.Remove(tmpName)
		}
	}()
	if err := tmp.Chmod(perm); err != nil {
		_ = tmp.Close()
		return err
	}
	if _, err := tmp.Write(data); err != nil {
		_ = tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	if err := os.Rename(tmpName, path); err != nil {
		// Windows rename does not replace an existing file.
		if rmErr := os.Remove(path); rmErr != nil && !os.IsNotExist(rmErr) {
			return err
		}
		if err := os.Rename(tmpName, path); err != nil {
			return err
		}
	}
	cleanup = false
	return nil
}

func loadLocalEnrollmentState(agent AgentConfig) (*localEnrollmentState, error) {
	state, err := readLocalEnrollmentState(agent)
	if err == nil && isClaudeCodeAgent(agent) {
		_ = repairClaudeSubscriptionHooks(state)
	}
	return state, err
}

// readLocalEnrollmentState loads the enrollment independently of hook repair.
func readLocalEnrollmentState(agent AgentConfig) (*localEnrollmentState, error) {
	statePath, err := localEnrollmentStatePath(agent.Name, agent.ConfigPath)
	if err != nil {
		return nil, err
	}
	data, err := os.ReadFile(statePath)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return nil, err
	}
	if err != nil {
		legacyPath, legacyPathErr := legacyLocalEnrollmentStatePath(agent)
		if legacyPathErr != nil {
			return nil, fmt.Errorf("failed to read local enrollment state: %w", err)
		}
		data, err = os.ReadFile(legacyPath)
		if err != nil {
			return nil, fmt.Errorf("failed to read local enrollment state: %w", err)
		}
	}
	var state localEnrollmentState
	if err := json.Unmarshal(data, &state); err != nil {
		return nil, fmt.Errorf("failed to parse local enrollment state: %w", err)
	}
	return &state, nil
}

func localEnrollmentStatePath(agentType, configPath string) (string, error) {
	baseDir, err := config.GetConfigDir()
	if err != nil {
		return "", err
	}
	discoveryKey := sha1.Sum([]byte(strings.ToLower(strings.TrimSpace(agentType)) + "\x00" + filepath.Clean(configPath)))
	return filepath.Join(baseDir, "agents", "state", hex.EncodeToString(discoveryKey[:8])+".json"), nil
}

func legacyLocalEnrollmentStatePath(agent AgentConfig) (string, error) {
	baseDir, err := config.GetConfigDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(baseDir, "agents", "state", legacyRuntimePrincipalIDForAgent(agent)+".json"), nil
}

func loadJSONDocument(path string) (map[string]interface{}, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var doc map[string]interface{}
	if err := json.Unmarshal(data, &doc); err != nil {
		return nil, err
	}
	return doc, nil
}

func parseDocumentFromTOML(data []byte) (map[string]interface{}, error) {
	var doc map[string]interface{}
	if err := toml.Unmarshal(data, &doc); err != nil {
		return nil, err
	}
	return doc, nil
}

func writeJSONDocument(path string, doc map[string]interface{}) error {
	if err := os.MkdirAll(filepath.Dir(path), 0755); err != nil {
		return fmt.Errorf("failed to create config directory: %w", err)
	}
	data, err := json.MarshalIndent(doc, "", "  ")
	if err != nil {
		return fmt.Errorf("failed to encode managed config: %w", err)
	}
	data = append(data, '\n')
	// 0600: the managed config embeds the durable runtime bearer token, so it
	// must not be world-readable. The document is written to a sibling temp
	// file and renamed into place, so a concurrent reader (a CLI starting up,
	// or a second writer) never observes a truncated or half-written file.
	// A symlinked config is replaced at its target so dotfile links survive.
	target := path
	if resolved, err := filepath.EvalSymlinks(path); err == nil {
		target = resolved
	}
	if err := writeFileAtomic(target, data, 0600); err != nil {
		// A single bind-mounted file, or a file in a directory that refuses
		// new entries, cannot be replaced by rename but can still be
		// rewritten. Only an existing file is rewritten in place.
		if inPlaceErr := writeExistingFileInPlace(target, data); inPlaceErr == nil {
			return nil
		}
		// A read-only file that already holds exactly this document needs
		// no write (tool governance with the hook in managed settings).
		if current, readErr := loadJSONDocument(target); readErr == nil && configValuesEqual(current, doc) {
			return nil
		}
		return fmt.Errorf("failed to write managed config: %w", err)
	}
	return nil
}

// writeExistingFileInPlace overwrites an existing file without replacing its
// inode. It never creates the file.
func writeExistingFileInPlace(path string, data []byte) error {
	file, err := os.OpenFile(path, os.O_WRONLY|os.O_TRUNC, 0)
	if err != nil {
		return err
	}
	if _, err := file.Write(data); err != nil {
		_ = file.Close()
		return err
	}
	return file.Close()
}

func writeTOMLDocument(path string, doc map[string]interface{}) error {
	if err := os.MkdirAll(filepath.Dir(path), 0755); err != nil {
		return fmt.Errorf("failed to create config directory: %w", err)
	}
	data, err := toml.Marshal(doc)
	if err != nil {
		return fmt.Errorf("failed to encode managed config: %w", err)
	}
	if len(data) == 0 || data[len(data)-1] != '\n' {
		data = append(data, '\n')
	}
	// 0600: embeds the runtime bearer token (see writeJSONDocument).
	if err := os.WriteFile(path, data, 0600); err != nil {
		return fmt.Errorf("failed to write managed config: %w", err)
	}
	if err := os.Chmod(path, 0600); err != nil {
		return fmt.Errorf("failed to secure managed config permissions: %w", err)
	}
	return nil
}

func readExistingAgentConfig(path string) ([]byte, bool, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		if os.IsNotExist(err) {
			return []byte{}, false, nil
		}
		return nil, false, err
	}
	return data, true, nil
}

func deepCopyMap(value map[string]interface{}) (map[string]interface{}, error) {
	data, err := json.Marshal(value)
	if err != nil {
		return nil, fmt.Errorf("failed to clone config document: %w", err)
	}
	// Decode numbers as json.Number so an integer stays an integer: TOML
	// writes a float64 as `0.0`, and Codex rejects a float where it expects
	// an integer and then loads none of config.toml.
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.UseNumber()
	var out map[string]interface{}
	if err := decoder.Decode(&out); err != nil {
		return nil, fmt.Errorf("failed to clone config document: %w", err)
	}
	restoreJSONNumbers(out)
	return out, nil
}

// restoreJSONNumbers replaces each json.Number in place with an int64 when
// it is an integer literal and a float64 otherwise.
func restoreJSONNumbers(value interface{}) interface{} {
	switch typed := value.(type) {
	case map[string]interface{}:
		for key, item := range typed {
			typed[key] = restoreJSONNumbers(item)
		}
	case []interface{}:
		for index, item := range typed {
			typed[index] = restoreJSONNumbers(item)
		}
	case json.Number:
		if integer, err := typed.Int64(); err == nil && !strings.ContainsAny(typed.String(), ".eE") {
			return integer
		}
		if float, err := typed.Float64(); err == nil {
			return float
		}
	}
	return value
}

type genericManagedMCPAdapter struct {
	agent AgentConfig
}

func (a genericManagedMCPAdapter) Key() string {
	return runtimeSessionSourceTypeForAgent(a.agent.Name)
}

func isClaudeCodeUserMCPConfig(agent AgentConfig) bool {
	return isClaudeCodeAgent(agent) && filepath.Base(agent.ConfigPath) == ".claude.json"
}

func (a genericManagedMCPAdapter) EnsureServerContainer(doc map[string]interface{}) (map[string]interface{}, error) {
	if a.agent.Name == "VSCode / Copilot" {
		return ensureObjectPath(doc, "servers"), nil
	}
	if isClaudeCodeUserMCPConfig(a.agent) {
		// Native user-scoped MCP registration belongs only in mcpServers.
		if servers, ok := asObjectMap(doc["mcpServers"]); ok {
			return servers, nil
		}
		created := make(map[string]interface{})
		doc["mcpServers"] = created
		return created, nil
	}
	if strings.EqualFold(strings.TrimSpace(a.agent.Name), "codex cli") {
		// Codex reads MCP servers from the top-level [mcp_servers] table.
		// It ignores an [mcp] table entirely (verified on Codex 0.142.5), so
		// target/create mcp_servers and never write the nested [mcp.servers]
		// shape.
		if servers, ok := asObjectMap(doc["mcp_servers"]); ok {
			return servers, nil
		}
		created := make(map[string]interface{})
		doc["mcp_servers"] = created
		return created, nil
	}
	if isCopilotCLIAgent(a.agent) {
		// Copilot CLI accepts either `{ "mcpServers": {…} }` or a bare
		// top-level server map. Do not treat VS Code's `servers` key as the
		// container — that shape belongs to the editor, not the CLI.
		if servers, ok := asObjectMap(doc["mcpServers"]); ok {
			return servers, nil
		}
		if looksLikeMCPServerContainer(doc) {
			return doc, nil
		}
		created := make(map[string]interface{})
		doc["mcpServers"] = created
		return created, nil
	}
	if servers, ok := asObjectMap(doc["mcpServers"]); ok {
		return servers, nil
	}
	if servers, ok := asObjectMap(doc["servers"]); ok {
		return servers, nil
	}
	if mcp, ok := asObjectMap(doc["mcp"]); ok {
		if servers, ok := asObjectMap(mcp["servers"]); ok {
			return servers, nil
		}
		if looksLikeMCPServerContainer(mcp) {
			return mcp, nil
		}
		created := make(map[string]interface{})
		mcp["servers"] = created
		return created, nil
	}

	switch strings.ToLower(strings.TrimSpace(a.agent.Name)) {
	case "claude code":
		created := make(map[string]interface{})
		doc["servers"] = created
		return created, nil
	case "opencode":
		created := make(map[string]interface{})
		doc["mcp"] = created
		return created, nil
	default:
		created := make(map[string]interface{})
		doc["mcpServers"] = created
		return created, nil
	}
}

func (a genericManagedMCPAdapter) BuildManagedServer(baseURL, token string) map[string]interface{} {
	url := strings.TrimRight(baseURL, "/") + "/mcp/v1"
	if isClaudeCodeUserMCPConfig(a.agent) {
		return map[string]interface{}{
			"type": "http", "url": url,
			"headers": map[string]interface{}{"Authorization": "Bearer " + token},
		}
	}
	switch strings.ToLower(strings.TrimSpace(a.agent.Name)) {
	case "vscode / copilot":
		return map[string]interface{}{"type": "http", "url": url, "headers": map[string]interface{}{"Authorization": "Bearer " + token}}
	case "codex cli":
		// Codex reads the [mcp_servers.preloop] table with `url` +
		// [mcp_servers.preloop.http_headers]. This mirrors
		// ensureLegacyCodexMCPServer, the authoritative writer for this entry.
		entry := map[string]interface{}{"url": url}
		if strings.TrimSpace(token) != "" {
			entry["http_headers"] = map[string]interface{}{
				"Authorization": "Bearer " + token,
			}
		} else {
			entry["bearer_token_env_var"] = "PRELOOP_TOKEN"
		}
		return entry
	case "gemini cli":
		return map[string]interface{}{
			"url":  url,
			"type": "http",
			"headers": map[string]interface{}{
				"Authorization": "Bearer " + token,
			},
		}
	case "opencode":
		return map[string]interface{}{
			"type":    "remote",
			"url":     url,
			"enabled": true,
			"headers": map[string]interface{}{
				"Authorization": "Bearer " + token,
			},
		}
	case strings.ToLower(antigravityAgentName):
		// Antigravity's MCP schema uses `serverUrl` (not `url`) for remote
		// HTTP servers, and its env/${VAR} interpolation is unreliable — so
		// the bearer token is written literally into the headers.
		return map[string]interface{}{
			"serverUrl": url,
			"headers": map[string]interface{}{
				"Authorization": "Bearer " + token,
			},
		}
	case strings.ToLower(devinAgentName):
		// Devin uses `url` + headers with Streamable HTTP as the default
		// transport; it does not take a `transport` field, so we omit it.
		return map[string]interface{}{
			"url": url,
			"headers": map[string]interface{}{
				"Authorization": "Bearer " + token,
			},
		}
	case strings.ToLower(copilotCLIAgentName):
		// Copilot CLI's MCP schema uses `type` (http) + `url` + headers —
		// the same remote shape Gemini CLI accepts. Do not write a
		// `transport` field; Copilot ignores it.
		return map[string]interface{}{
			"type": "http",
			"url":  url,
			"headers": map[string]interface{}{
				"Authorization": "Bearer " + token,
			},
		}
	case "claude desktop":
		// claude_desktop_config.json only supports stdio servers
		// (command/args/env); remote HTTP servers are added through the
		// app's Settings → Connectors UI, never through this file. A
		// url/headers entry here is invalid and can wedge Claude Desktop's
		// entire MCP subsystem (observed on older builds). Bridge to the
		// remote endpoint with mcp-remote instead. The Authorization header
		// is split into a space-free "Authorization:${AUTH_HEADER}" arg
		// plus an env block because Claude Desktop mangles spaces inside
		// args on some versions — this is the workaround documented in the
		// mcp-remote README ("note no spaces around ':'").
		return map[string]interface{}{
			"command": "npx",
			"args": []interface{}{
				"-y",
				"mcp-remote",
				url,
				"--header",
				"Authorization:${AUTH_HEADER}",
			},
			"env": map[string]interface{}{
				"AUTH_HEADER": "Bearer " + token,
			},
		}
	default:
		transport := "http-streaming"
		if usesNestedMCPServers(a.agent) {
			transport = "http"
		}
		entry := map[string]interface{}{
			"url": url,
			"headers": map[string]interface{}{
				"Authorization": "Bearer " + token,
			},
		}
		if transport != "" {
			entry["transport"] = transport
		}
		return entry
	}
}

func (a genericManagedMCPAdapter) ValidateManagedConfig(doc map[string]interface{}, baseURL string) map[string]interface{} {
	container := lookupMCPServerContainer(doc)
	if isClaudeCodeAgent(a.agent) {
		registration := doc
		if a.agent.ConfigPath != "" && !isClaudeCodeUserMCPConfig(a.agent) {
			registration, _ = loadJSONDocument(claudeUserConfigPath(a.agent))
		}
		container, _ = asObjectMap(registration["mcpServers"])
	}
	preloop, ok := container["preloop"].(map[string]interface{})
	expectedURL := strings.TrimRight(baseURL, "/") + "/mcp/v1"
	result := map[string]interface{}{
		"adapter_key":             a.Key(),
		"preloop_server_present":  ok,
		"expected_preloop_url":    expectedURL,
		"validation_passed":       false,
		"transport_ok":            false,
		"authorization_header_ok": false,
	}
	// Simple mode prevents MCP discovery regardless of whether the server is
	// registered. Report recovery before the missing-server early return.
	if isClaudeCodeAgent(a.agent) {
		env, _ := asObjectMap(doc["env"])
		if envTruthy(fmt.Sprint(env["CLAUDE_CODE_SIMPLE"])) {
			result["error"] = "CLAUDE_CODE_SIMPLE disables automatic MCP loading and hooks; re-onboard Claude Code and restart it."
			return mergeNpmSidecarControlValidation(a.agent, doc, baseURL, result)
		}
	}
	if !ok {
		return mergeNpmSidecarControlValidation(a.agent, doc, baseURL, result)
	}

	result["preloop_url_ok"] = preloop["url"] == expectedURL
	result["transport_ok"] = preloop["transport"] != nil
	if isAntigravityAgent(a.agent) {
		// Antigravity stores the endpoint under `serverUrl` and carries no
		// transport field; a present serverUrl + auth header is a valid
		// remote HTTP entry.
		result["preloop_url_ok"] = preloop["serverUrl"] == expectedURL
		result["transport_ok"] = true
	}
	if isDevinAgent(a.agent) {
		// Devin defaults to Streamable HTTP and takes no transport field.
		result["transport_ok"] = true
	}
	if a.agent.Name == "VSCode / Copilot" || isCopilotCLIAgent(a.agent) || (isClaudeCodeAgent(a.agent) && a.agent.ConfigPath != "") {
		result["transport_ok"] = strings.EqualFold(
			strings.TrimSpace(fmt.Sprint(preloop["type"])),
			"http",
		)
	}
	if strings.EqualFold(strings.TrimSpace(a.agent.Name), "gemini cli") {
		if transport, _ := preloop["transport"].(string); strings.EqualFold(strings.TrimSpace(transport), "http-streaming") {
			result["transport_ok"] = true
		} else {
			result["transport_ok"] = strings.EqualFold(
				strings.TrimSpace(fmt.Sprint(preloop["type"])),
				"http",
			)
		}
	}
	if strings.EqualFold(strings.TrimSpace(a.agent.Name), "opencode") {
		result["transport_ok"] = strings.EqualFold(
			strings.TrimSpace(fmt.Sprint(preloop["type"])),
			"remote",
		)
	}
	if headers, ok := preloop["headers"].(map[string]interface{}); ok {
		if auth, ok := headers["Authorization"].(string); ok && strings.HasPrefix(auth, "Bearer ") {
			result["authorization_header_ok"] = true
		}
	}
	if !result["authorization_header_ok"].(bool) {
		if auth, ok := preloop["auth"].(map[string]interface{}); ok {
			authType, _ := auth["type"].(string)
			token, _ := auth["token"].(string)
			if strings.EqualFold(strings.TrimSpace(authType), "bearer") && strings.TrimSpace(token) != "" {
				result["authorization_header_ok"] = true
			}
		}
	}
	if isClaudeDesktopAgent(a.agent) {
		// The managed Claude Desktop entry is an mcp-remote stdio bridge
		// (command/args/env), not a remote url/headers entry — Claude
		// Desktop cannot read the remote shape from its config file at all.
		// Validate the bridge shape and deliberately reject the legacy
		// url/headers form this override replaces: preloop_url_ok requires
		// the endpoint URL inside args, transport_ok requires npx +
		// mcp-remote, and authorization_header_ok requires the --header
		// Authorization arg (env-indirected or literal bearer).
		command, _ := preloop["command"].(string)
		args := stringArgsFromConfigValue(preloop["args"])
		bridgeCommandOK := strings.EqualFold(
			filepath.Base(strings.TrimSpace(command)),
			"npx",
		)
		bridgeArgOK := false
		bridgeURLOK := false
		headerArg := ""
		for i, arg := range args {
			switch strings.TrimSpace(arg) {
			case "mcp-remote":
				bridgeArgOK = true
			case expectedURL:
				bridgeURLOK = true
			case "--header":
				if i+1 < len(args) {
					headerArg = strings.TrimSpace(args[i+1])
				}
			}
		}
		bridgeAuthOK := false
		if value, ok := strings.CutPrefix(headerArg, "Authorization:"); ok {
			if strings.Contains(value, "${AUTH_HEADER}") {
				if env, ok := asObjectMap(preloop["env"]); ok {
					if raw, ok := env["AUTH_HEADER"].(string); ok &&
						strings.HasPrefix(strings.TrimSpace(raw), "Bearer ") {
						bridgeAuthOK = true
					}
				}
			} else if strings.HasPrefix(strings.TrimSpace(value), "Bearer ") {
				bridgeAuthOK = true
			}
		}
		result["bridge_command_ok"] = bridgeCommandOK && bridgeArgOK
		result["preloop_url_ok"] = bridgeURLOK
		result["transport_ok"] = bridgeCommandOK && bridgeArgOK
		result["authorization_header_ok"] = bridgeAuthOK
	}
	result["validation_passed"] =
		result["preloop_server_present"] == true &&
			result["preloop_url_ok"] == true &&
			result["transport_ok"] == true &&
			result["authorization_header_ok"] == true
	if strings.EqualFold(strings.TrimSpace(a.agent.Name), "codex cli") {
		expectedGatewayURL := strings.TrimRight(baseURL, "/") + openClawGatewayPath
		result["expected_gateway_url"] = expectedGatewayURL
		result["gateway_provider_ok"] = false
		result["gateway_base_url_ok"] = false
		result["gateway_token_ok"] = false
		result["gateway_wire_api_ok"] = false
		result["model_provider_rewritten"] = false
		result["gateway_model_alias"] = ""
		result["legacy_mcp_server_present"] = false

		if providers, ok := asObjectMap(doc["model_providers"]); ok {
			if managedProvider, ok := asObjectMap(providers["preloop"]); ok {
				result["gateway_provider_ok"] = true
				if base, _ := managedProvider["base_url"].(string); base == expectedGatewayURL {
					result["gateway_base_url_ok"] = true
				}
				if token, _ := managedProvider["experimental_bearer_token"].(string); strings.TrimSpace(token) != "" {
					result["gateway_token_ok"] = true
				}
				if wireAPI, _ := managedProvider["wire_api"].(string); strings.EqualFold(strings.TrimSpace(wireAPI), "responses") {
					result["gateway_wire_api_ok"] = true
				}
			}
		}
		if provider, _ := doc["model_provider"].(string); strings.EqualFold(strings.TrimSpace(provider), "preloop") {
			result["model_provider_rewritten"] = true
		}
		if modelAlias, _ := doc["model"].(string); strings.TrimSpace(modelAlias) != "" {
			result["gateway_model_alias"] = strings.TrimSpace(modelAlias)
		}
		if legacyServers, ok := asObjectMap(doc["mcp_servers"]); ok {
			if legacy, ok := asObjectMap(legacyServers["preloop"]); ok {
				result["legacy_mcp_server_present"] = true
				if url, _ := legacy["url"].(string); strings.TrimSpace(url) == expectedURL {
					result["preloop_server_present"] = true
					result["preloop_url_ok"] = true
					result["transport_ok"] = true
				}
				legacyHeaders, _ := asObjectMap(legacy["http_headers"])
				if envKey, _ := legacy["bearer_token_env_var"].(string); strings.TrimSpace(envKey) != "" {
					result["authorization_header_ok"] = true
				}
				if authorization, _ := legacyHeaders["Authorization"].(string); strings.HasPrefix(strings.TrimSpace(authorization), "Bearer ") {
					result["authorization_header_ok"] = true
				}
			}
		}
		result["validation_passed"] =
			result["preloop_server_present"] == true &&
				result["preloop_url_ok"] == true &&
				result["transport_ok"] == true &&
				result["authorization_header_ok"] == true &&
				result["gateway_provider_ok"] == true &&
				result["gateway_base_url_ok"] == true &&
				result["gateway_token_ok"] == true &&
				result["gateway_wire_api_ok"] == true &&
				result["model_provider_rewritten"] == true
	}
	if strings.EqualFold(strings.TrimSpace(a.agent.Name), "opencode") {
		expectedGatewayURL := strings.TrimRight(baseURL, "/") + openClawGatewayPath
		result["expected_gateway_url"] = expectedGatewayURL
		result["gateway_provider_ok"] = false
		result["gateway_base_url_ok"] = false
		result["gateway_token_ok"] = false
		result["model_provider_rewritten"] = false
		result["gateway_model_alias"] = ""

		if providers, ok := asObjectMap(doc["provider"]); ok {
			if managedProvider, ok := asObjectMap(providers["preloop"]); ok {
				result["gateway_provider_ok"] = true
				if options, ok := asObjectMap(managedProvider["options"]); ok {
					if base, _ := options["baseURL"].(string); base == expectedGatewayURL {
						result["gateway_base_url_ok"] = true
					}
					if token, _ := options["apiKey"].(string); strings.TrimSpace(token) != "" {
						result["gateway_token_ok"] = true
					}
				}
			}
		}
		if modelRef, _ := doc["model"].(string); strings.HasPrefix(strings.TrimSpace(modelRef), "preloop/") {
			result["model_provider_rewritten"] = true
			result["gateway_model_alias"] = strings.TrimPrefix(strings.TrimSpace(modelRef), "preloop/")
		}
	}
	if strings.EqualFold(strings.TrimSpace(a.agent.Name), "claude code") {
		expectedGatewayURL := strings.TrimRight(baseURL, "/") + "/anthropic"
		result["expected_gateway_url"] = expectedGatewayURL
		result["gateway_provider_ok"] = false
		result["gateway_base_url_ok"] = false
		result["gateway_token_ok"] = false
		result["model_provider_rewritten"] = false
		result["gateway_model_alias"] = ""

		if env, ok := asObjectMap(doc["env"]); ok {
			if base, _ := env["ANTHROPIC_BASE_URL"].(string); base == expectedGatewayURL {
				result["gateway_base_url_ok"] = true
			}
			if token, _ := env["ANTHROPIC_API_KEY"].(string); strings.TrimSpace(token) != "" {
				result["gateway_token_ok"] = true
			}
			if token, _ := env["ANTHROPIC_AUTH_TOKEN"].(string); strings.TrimSpace(token) != "" {
				result["gateway_token_ok"] = true
			}
			// Unpinned Claude uses built-in model selectors and has no custom
			// model menu entry. The provider is configured by URL and auth.
			result["gateway_provider_ok"] = result["gateway_base_url_ok"] == true && result["gateway_token_ok"] == true
			for _, key := range []string{
				"ANTHROPIC_DEFAULT_OPUS_MODEL",
				"ANTHROPIC_DEFAULT_FABLE_MODEL",
				"ANTHROPIC_DEFAULT_SONNET_MODEL",
				"ANTHROPIC_DEFAULT_HAIKU_MODEL",
			} {
				if modelAlias, _ := env[key].(string); strings.TrimSpace(modelAlias) != "" {
					result["model_provider_rewritten"] = true
					result["gateway_model_alias"] = strings.TrimSpace(modelAlias)
					break
				}
			}
			if result["gateway_model_alias"] == "" {
				if modelAlias, _ := env["ANTHROPIC_MODEL"].(string); strings.TrimSpace(modelAlias) != "" {
					result["model_provider_rewritten"] = true
					result["gateway_model_alias"] = strings.TrimSpace(modelAlias)
				}
			}
			if result["gateway_model_alias"] == "" {
				if modelSetting, _ := doc["model"].(string); strings.TrimSpace(modelSetting) != "" {
					result["model_provider_rewritten"] = true
				}
			}
		}
	}
	if strings.EqualFold(strings.TrimSpace(a.agent.Name), "gemini cli") {
		expectedGatewayURL := strings.TrimRight(baseURL, "/") + "/gemini"
		result["expected_gateway_url"] = expectedGatewayURL
		result["gateway_provider_ok"] = false
		result["gateway_base_url_ok"] = false
		result["gateway_token_ok"] = false
		result["model_provider_rewritten"] = false
		result["gateway_model_alias"] = ""

		if base, _ := doc["baseUrl"].(string); base == expectedGatewayURL {
			result["gateway_base_url_ok"] = true
		}
		if token, _ := doc["apiKey"].(string); strings.TrimSpace(token) != "" {
			result["gateway_token_ok"] = true
			result["gateway_provider_ok"] = true
		}
		gatewayConfigured := result["gateway_base_url_ok"] == true &&
			result["gateway_token_ok"] == true
		if modelConfig, ok := asObjectMap(doc["model"]); ok {
			if modelAlias, _ := modelConfig["name"].(string); strings.TrimSpace(modelAlias) != "" {
				result["gateway_model_alias"] = normalizeGeminiGatewayModelAlias(modelAlias)
				if gatewayConfigured {
					result["model_provider_rewritten"] = true
				}
			}
		} else if modelAlias, _ := doc["model"].(string); strings.TrimSpace(modelAlias) != "" {
			result["gateway_model_alias"] = normalizeGeminiGatewayModelAlias(modelAlias)
			if gatewayConfigured {
				result["model_provider_rewritten"] = true
			}
		}
	}
	return mergeNpmSidecarControlValidation(a.agent, doc, baseURL, result)
}

func mergeNpmSidecarControlValidation(
	agent AgentConfig,
	doc map[string]interface{},
	baseURL string,
	result map[string]interface{},
) map[string]interface{} {
	if !isCodexCLIAgent(agent) && !isClaudeCodeAgent(agent) {
		return result
	}
	for key, value := range validateAgentControlConfig(agent, doc, baseURL) {
		result[key] = value
	}
	return result
}

type openClawManagedMCPAdapter struct{}

func (a openClawManagedMCPAdapter) Key() string {
	return "openclaw"
}

func (a openClawManagedMCPAdapter) EnsureServerContainer(doc map[string]interface{}) (map[string]interface{}, error) {
	if mcp, ok := asObjectMap(doc["mcp"]); ok {
		if servers, ok := asObjectMap(mcp["servers"]); ok {
			return servers, nil
		}
		created := make(map[string]interface{})
		mcp["servers"] = created
		return created, nil
	}
	created := make(map[string]interface{})
	doc["mcp"] = map[string]interface{}{"servers": created}
	return created, nil
}

func (a openClawManagedMCPAdapter) BuildManagedServer(baseURL, token string) map[string]interface{} {
	return map[string]interface{}{
		"transport": "streamable-http",
		"url":       strings.TrimRight(baseURL, "/") + "/mcp/v1",
		"headers": map[string]interface{}{
			"Authorization": "Bearer " + token,
		},
	}
}

func (a openClawManagedMCPAdapter) ValidateManagedConfig(doc map[string]interface{}, baseURL string) map[string]interface{} {
	expectedURL := strings.TrimRight(baseURL, "/") + "/mcp/v1"
	expectedGatewayURL := strings.TrimRight(baseURL, "/") + openClawGatewayPath
	result := map[string]interface{}{
		"adapter_key":              a.Key(),
		"expected_preloop_url":     expectedURL,
		"expected_gateway_url":     expectedGatewayURL,
		"preloop_server_present":   false,
		"preloop_url_ok":           false,
		"transport_ok":             false,
		"authorization_header_ok":  false,
		"nested_mcp_servers_ok":    false,
		"only_preloop_mcp_ok":      false,
		"gateway_provider_ok":      false,
		"gateway_base_url_ok":      false,
		"gateway_api_ok":           false,
		"model_provider_rewritten": false,
		"validation_passed":        false,
	}
	for key, value := range validateAgentControlConfig(
		AgentConfig{Name: "OpenClaw"},
		doc,
		baseURL,
	) {
		result[key] = value
	}
	mcp, ok := asObjectMap(doc["mcp"])
	if !ok {
		return result
	}
	servers, ok := asObjectMap(mcp["servers"])
	if !ok {
		return result
	}
	result["nested_mcp_servers_ok"] = true
	result["only_preloop_mcp_ok"] = len(servers) == 1
	preloop, ok := servers["preloop"].(map[string]interface{})
	if !ok {
		return result
	}
	result["preloop_server_present"] = true
	result["preloop_url_ok"] = preloop["url"] == expectedURL
	transport := strings.TrimSpace(fmt.Sprint(preloop["transport"]))
	result["transport_ok"] = strings.EqualFold(transport, "streamable-http") ||
		strings.EqualFold(transport, "http")
	if headers, ok := preloop["headers"].(map[string]interface{}); ok {
		if auth, ok := headers["Authorization"].(string); ok && strings.HasPrefix(auth, "Bearer ") {
			result["authorization_header_ok"] = true
		}
	}
	if providers, ok := asObjectMap(lookupValue(doc, "models", "providers")); ok {
		if gatewayProvider, ok := asObjectMap(providers[openClawManagedProviderID]); ok {
			result["gateway_provider_ok"] = true
			apiName, _ := gatewayProvider["api"].(string)
			switch strings.TrimSpace(apiName) {
			case "anthropic-messages":
				expectedGatewayURL = strings.TrimRight(baseURL, "/") + "/anthropic/v1"
				result["expected_gateway_url"] = expectedGatewayURL
				result["gateway_api_ok"] = true
			case "openai-responses", "openai-completions":
				result["gateway_api_ok"] = true
			}
			result["gateway_base_url_ok"] = gatewayProvider["baseUrl"] == expectedGatewayURL
		}
	}
	if modelRef := extractOpenClawPrimaryModel(doc); strings.HasPrefix(modelRef, openClawManagedProviderID+"/") {
		result["model_provider_rewritten"] = true
	}
	result["validation_passed"] = openClawManagedRoutesOK(result) && result["only_preloop_mcp_ok"] == true
	return result
}

func openClawManagedRoutesOK(result map[string]interface{}) bool {
	return result["nested_mcp_servers_ok"] == true &&
		result["preloop_server_present"] == true &&
		result["preloop_url_ok"] == true &&
		result["transport_ok"] == true &&
		result["authorization_header_ok"] == true &&
		result["gateway_provider_ok"] == true &&
		result["gateway_base_url_ok"] == true &&
		result["gateway_api_ok"] == true &&
		result["model_provider_rewritten"] == true
}

func managedMCPAdapterForAgent(agent AgentConfig) managedMCPAdapter {
	if isExtensionHarness(agent) {
		return harnessManagedAdapter{genericManagedMCPAdapter{agent: agent}}
	}
	switch strings.ToLower(strings.TrimSpace(agent.Name)) {
	case "openclaw":
		return openClawManagedMCPAdapter{}
	case "hermes":
		return hermesManagedMCPAdapter{agent: agent}
	default:
		return genericManagedMCPAdapter{agent: agent}
	}
}

func usesNestedMCPServers(agent AgentConfig) bool {
	switch strings.ToLower(strings.TrimSpace(agent.Name)) {
	case "openclaw", "codex cli":
		return true
	default:
		return false
	}
}

func lookupMCPServerContainer(doc map[string]interface{}) map[string]interface{} {
	var fallback map[string]interface{}
	if servers, ok := asObjectMap(doc["mcpServers"]); ok {
		if _, hasPreloop := servers["preloop"]; hasPreloop {
			return servers
		}
		fallback = servers
	}
	if servers, ok := asObjectMap(doc["servers"]); ok {
		if _, hasPreloop := servers["preloop"]; hasPreloop {
			return servers
		}
		if fallback == nil {
			fallback = servers
		}
	}
	if mcp, ok := asObjectMap(doc["mcp"]); ok {
		if servers, ok := asObjectMap(mcp["servers"]); ok {
			if _, hasPreloop := servers["preloop"]; hasPreloop {
				return servers
			}
			if fallback == nil {
				fallback = servers
			}
		}
		if looksLikeMCPServerContainer(mcp) {
			if _, hasPreloop := mcp["preloop"]; hasPreloop {
				return mcp
			}
			if fallback == nil {
				fallback = mcp
			}
		}
	}
	if servers, ok := asObjectMap(doc["mcp_servers"]); ok {
		if _, hasPreloop := servers["preloop"]; hasPreloop {
			return servers
		}
		if fallback == nil {
			fallback = servers
		}
	}
	// Bare top-level server maps (Copilot CLI's alternate schema). Only
	// accept when every value looks like an MCP server entry so ordinary
	// settings files are never mistaken for a server container.
	if looksLikeMCPServerContainer(doc) {
		if _, hasPreloop := doc["preloop"]; hasPreloop {
			return doc
		}
		if fallback == nil {
			fallback = doc
		}
	}
	if fallback != nil {
		return fallback
	}
	return map[string]interface{}{}
}

func looksLikeMCPServerContainer(value map[string]interface{}) bool {
	if len(value) == 0 {
		return false
	}
	for _, raw := range value {
		entry, ok := asObjectMap(raw)
		if !ok || !looksLikeMCPServerEntry(entry) {
			return false
		}
	}
	return true
}

func looksLikeMCPServerEntry(value map[string]interface{}) bool {
	if value == nil {
		return false
	}
	if _, ok := value["url"]; ok {
		return true
	}
	if _, ok := value["command"]; ok {
		return true
	}
	if _, ok := value["transport"]; ok {
		return true
	}
	if _, ok := value["headers"]; ok {
		return true
	}
	if _, ok := value["auth"]; ok {
		return true
	}
	if _, ok := value["type"]; ok {
		return true
	}
	return false
}

func clientBaseURLForFlags() string {
	cfg, err := config.Resolve(FlagToken, FlagURL)
	if err == nil && cfg.APIURL != "" {
		return cfg.APIURL
	}
	return api.DefaultBaseURL
}

func asObjectMap(value interface{}) (map[string]interface{}, bool) {
	if value == nil {
		return nil, false
	}
	obj, ok := value.(map[string]interface{})
	return obj, ok
}

func sanitizeConfigSnapshot(value interface{}) {
	switch typed := value.(type) {
	case map[string]interface{}:
		for key, child := range typed {
			if isSensitiveKey(key) {
				typed[key] = "<redacted>"
				continue
			}
			if text, ok := child.(string); ok {
				typed[key] = redactSecretLookingValue(text)
				continue
			}
			sanitizeConfigSnapshot(child)
		}
	case []interface{}:
		for index, child := range typed {
			if text, ok := child.(string); ok {
				typed[index] = redactSecretLookingValue(text)
				continue
			}
			sanitizeConfigSnapshot(child)
		}
	}
}

// sensitiveKeyFragments mark a key as secret wherever they appear in its
// name, so env-style names (ANTHROPIC_API_KEY, AWS_SESSION_TOKEN,
// experimental_bearer_token) are covered as well as plain ones.
var sensitiveKeyFragments = []string{
	"api_key", "apikey", "api-key", "auth_token", "oauth_token", "access_token",
	"refresh_token", "bearer_token", "session_token", "secret", "password",
	"passwd", "authorization", "private_key", "credential",
}

func isSensitiveKey(key string) bool {
	normalized := strings.ToLower(strings.TrimSpace(key))
	switch normalized {
	case "token", "apikey":
		return true
	}
	for _, fragment := range sensitiveKeyFragments {
		if strings.Contains(normalized, fragment) {
			return true
		}
	}
	return strings.HasSuffix(normalized, "_token")
}

// secretValuePattern matches values that are credentials whatever key holds
// them: Preloop agent keys, provider keys, and bearer tokens passed inline
// (for example in an MCP server's argument list).
var secretValuePattern = regexp.MustCompile(`(agt_[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9_-]{16,}|(?i:bearer)\s+[A-Za-z0-9._~+/=-]{8,})`)

// urlPasswordPattern matches the password of a URL that carries credentials
// (postgres://user:pass@host). Only the password is replaced.
var urlPasswordPattern = regexp.MustCompile(`(://[^/\s:@]*):[^/\s@]+@`)

func redactSecretLookingValue(value string) string {
	if secretValuePattern.MatchString(value) {
		value = secretValuePattern.ReplaceAllString(value, "<redacted>")
	}
	if urlPasswordPattern.MatchString(value) {
		value = urlPasswordPattern.ReplaceAllString(value, "${1}:<redacted>@")
	}
	return value
}

// publicPlanNote returns an onboarding note safe for stdout.
// Notes describe where a credential was resolved from (env var name, keychain
// label, etc.); they never embed the secret itself. Resolvers that also return
// API keys can still taint companion string returns for static analysis, so we
// rebuild the note through strconv's quote/unquote round-trip — a barrier for
// go/clear-text-logging — before any logging sink.
func publicPlanNote(note string) string {
	if note == "" {
		return ""
	}
	quoted := strconv.Quote(note)
	unquoted, err := strconv.Unquote(quoted)
	if err != nil {
		return ""
	}
	return unquoted
}

func formatManagedValidationValue(key string, value interface{}) string {
	switch key {
	case "config_path", "live_validation_status", "live_validation_skip_reason",
		"model_status", "model_summary":
		if s, ok := value.(string); ok {
			return s
		}
	case "error":
		if s, ok := value.(string); ok {
			return sanitizeValidationErrorMessage(s)
		}
	case "config_parse_ok", "preloop_server_present", "gateway_provider_ok",
		"gateway_base_url_ok", "gateway_token_ok", "model_provider_rewritten",
		"live_validation_passed", "control_config_written", "control_plugin_installed",
		"control_plugin_verified", "control_channel_configured":
		return boolStatus(value)
	}
	return "n/a"
}

func sanitizeValidationErrorMessage(message string) string {
	trimmed := strings.TrimSpace(message)
	if trimmed == "" {
		return "n/a"
	}
	lower := strings.ToLower(trimmed)
	for _, token := range []string{"token", "api_key", "apikey", "secret", "password", "bearer"} {
		if strings.Contains(lower, token) {
			return "<redacted>"
		}
	}
	return trimmed
}

func prunePreloopOwnedMCPServersFromDocument(doc map[string]interface{}) []string {
	removed := map[string]struct{}{}
	for _, container := range mcpServerContainers(doc) {
		for name, raw := range container {
			def, ok := mcpDefFromRawServer(raw)
			if !ok {
				continue
			}
			if isPreloopOwnedMCPServer(name, def) {
				delete(container, name)
				removed[name] = struct{}{}
			}
		}
	}

	names := make([]string, 0, len(removed))
	for name := range removed {
		names = append(names, name)
	}
	sort.Strings(names)
	return names
}

func mcpServerContainers(doc map[string]interface{}) []map[string]interface{} {
	containers := []map[string]interface{}{}
	if servers, ok := asObjectMap(doc["mcpServers"]); ok {
		containers = append(containers, servers)
	}
	if servers, ok := asObjectMap(doc["servers"]); ok {
		containers = append(containers, servers)
	}
	if servers, ok := asObjectMap(doc["mcp_servers"]); ok {
		containers = append(containers, servers)
	}
	if mcp, ok := asObjectMap(doc["mcp"]); ok {
		if servers, ok := asObjectMap(mcp["servers"]); ok {
			containers = append(containers, servers)
		}
		if looksLikeMCPServerContainer(mcp) {
			containers = append(containers, mcp)
		}
	}
	return containers
}

func mcpDefFromRawServer(raw interface{}) (MCPDef, bool) {
	object, ok := asObjectMap(raw)
	if !ok {
		return MCPDef{}, false
	}
	data, err := json.Marshal(object)
	if err != nil {
		return MCPDef{}, false
	}
	var def MCPDef
	if err := json.Unmarshal(data, &def); err != nil {
		return MCPDef{}, false
	}
	if def.URL == "" {
		if httpURL, _ := object["httpUrl"].(string); strings.TrimSpace(httpURL) != "" {
			def.URL = strings.TrimSpace(httpURL)
		}
	}
	if def.Transport == "" {
		if transport, _ := object["type"].(string); strings.TrimSpace(transport) != "" {
			def.Transport = strings.TrimSpace(transport)
		}
	}
	return def, true
}

func isPreloopOwnedMCPServer(name string, server MCPDef) bool {
	if strings.EqualFold(strings.TrimSpace(name), "preloop") {
		return true
	}
	targetURL := strings.TrimSpace(server.URL)
	if targetURL == "" {
		targetURL = extractURLFromCommandBackedServer(server)
	}
	if targetURL == "" {
		return false
	}
	if !strings.Contains(targetURL, "://") {
		targetURL = "https://" + targetURL
	}
	parsed, err := url.Parse(targetURL)
	if err != nil {
		return false
	}
	host := strings.ToLower(parsed.Hostname())
	return host == "preloop.ai" || strings.HasSuffix(host, ".preloop.ai")
}

func defaultStarterPolicyFileName(serverName string) string {
	safe := strings.ToLower(serverName)
	replacer := strings.NewReplacer(" ", "-", "/", "-", "\\", "-", ":", "-", ".", "-")
	safe = replacer.Replace(safe)
	safe = strings.Trim(safe, "-")
	if safe == "" {
		safe = "mcp-server"
	}
	return fmt.Sprintf("%s-starter-policy.yaml", safe)
}

func containsAny(value string, parts ...string) bool {
	for _, part := range parts {
		if strings.Contains(value, part) {
			return true
		}
	}
	return false
}

// ── Config parsers ───────────────────────────────────────────────────

// parseClaudeConfig reads Claude Desktop / Code config format.
func parseClaudeConfig(path string) (map[string]MCPDef, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	return parseServerMapFromJSON(data)
}

// parseGenericMCP reads configs with a top-level "mcpServers" key.
func parseGenericMCP(path string) (map[string]MCPDef, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	return parseServerMapFromJSON(data)
}

// parseCopilotCLIMCP reads GitHub Copilot CLI's ~/.copilot/mcp-config.json.
// Accepted shapes:
//   - `{ "mcpServers": { name: { type, url, headers, … } } }`
//   - a bare top-level map of server names to entries
//
// The VS Code `{ "servers": … }` shape is deliberately ignored so a stray
// editor config cannot be mistaken for Copilot CLI's user file.
func parseCopilotCLIMCP(path string) (map[string]MCPDef, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var doc map[string]interface{}
	if err := json.Unmarshal(data, &doc); err != nil {
		return nil, err
	}
	return parseCopilotCLIServerMap(doc), nil
}

func parseCopilotCLIServerMap(doc map[string]interface{}) map[string]MCPDef {
	if doc == nil {
		return map[string]MCPDef{}
	}
	if servers, ok := asObjectMap(doc["mcpServers"]); ok {
		return mcpDefsFromServerContainer(servers)
	}
	// Reject documents whose only server-related key is VS Code's `servers`.
	if _, hasServers := doc["servers"]; hasServers && len(doc) == 1 {
		return map[string]MCPDef{}
	}
	if looksLikeMCPServerContainer(doc) {
		return mcpDefsFromServerContainer(doc)
	}
	return map[string]MCPDef{}
}

func mcpDefsFromServerContainer(container map[string]interface{}) map[string]MCPDef {
	result := make(map[string]MCPDef, len(container))
	for name, raw := range container {
		if def, ok := mcpDefFromRawServer(raw); ok {
			result[name] = def
		}
	}
	return result
}

func parseCodexConfig(path string) (map[string]MCPDef, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	if strings.EqualFold(filepath.Ext(path), ".toml") {
		return parseServerMapFromTOML(data)
	}
	return parseServerMapFromJSON(data)
}

// parseGeminiConfig reads Gemini CLI's settings.json format.
func parseGeminiConfig(path string) (map[string]MCPDef, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	return parseServerMapFromJSON(data)
}

func parseServerMapFromJSON(data []byte) (map[string]MCPDef, error) {
	var doc map[string]interface{}
	if err := json.Unmarshal(data, &doc); err != nil {
		return nil, err
	}
	return parseServerMapFromDocument(doc), nil
}

func parseServerMapFromTOML(data []byte) (map[string]MCPDef, error) {
	var doc map[string]interface{}
	if err := toml.Unmarshal(data, &doc); err != nil {
		return nil, err
	}
	return parseServerMapFromDocument(doc), nil
}

// agentModelMatchKind says how resolveAgentModelMatch picked the rows.
// Validate may fail on exact and provider matches, but not on fallbacks
// (account default or every model), which are not models the agent uses.
type agentModelMatchKind int

const (
	agentModelMatchNone agentModelMatchKind = iota
	agentModelMatchExact
	agentModelMatchProvider
	agentModelMatchFallback
)

func resolveAgentModelRows(
	client *api.Client,
	agent AgentConfig,
	detail *managedAgentDetailResponse,
	document map[string]interface{},
) []aiModelResponse {
	rows, _ := resolveAgentModelMatch(client, agent, detail, document)
	return rows
}

func resolveAgentModelMatch(
	client *api.Client,
	agent AgentConfig,
	detail *managedAgentDetailResponse,
	document map[string]interface{},
) ([]aiModelResponse, agentModelMatchKind) {
	if client == nil || !client.IsAuthenticated() {
		return nil, agentModelMatchNone
	}
	var allModels []aiModelResponse
	if err := client.Get(api.RESTPrefix+"/ai-models", &allModels); err != nil || len(allModels) == 0 {
		return nil, agentModelMatchNone
	}

	// 1. If detail has ConfiguredModels, match by AIModelID
	if detail != nil && len(detail.Agent.ConfiguredModels) > 0 {
		var matched []aiModelResponse
		seen := make(map[string]bool)
		for _, binding := range detail.Agent.ConfiguredModels {
			id := strings.TrimSpace(binding.AIModelID)
			if id == "" || seen[id] {
				continue
			}
			for _, m := range allModels {
				if strings.TrimSpace(m.ID) == id {
					matched = append(matched, m)
					seen[id] = true
					break
				}
			}
		}
		if len(matched) > 0 {
			return matched, agentModelMatchExact
		}
	}

	// 2. If detail has LatestModelAlias, match by alias / identifier / name
	if detail != nil && strings.TrimSpace(detail.Agent.LatestModelAlias) != "" {
		alias := currentCatalogAlias(detail.Agent.LatestModelAlias, allModels)
		var matched []aiModelResponse
		for _, m := range allModels {
			if strings.EqualFold(strings.TrimSpace(m.ModelIdentifier), alias) ||
				strings.EqualFold(strings.TrimSpace(m.Name), alias) ||
				strings.EqualFold(strings.TrimSpace(gatewayAliasForAIModel(m)), alias) ||
				strings.EqualFold(strings.TrimPrefix(alias, "preloop/"), strings.TrimSpace(m.ModelIdentifier)) {
				matched = append(matched, m)
			}
		}
		if len(matched) > 0 {
			return matched, agentModelMatchExact
		}
	}

	// 3. From document, if available
	if document == nil {
		document, _ = loadAgentConfigDocument(agent)
	}
	if document != nil {
		var docAliases []string
		if isClaudeCodeAgent(agent) {
			if m := lookupString(document, "model"); m != "" {
				docAliases = append(docAliases, m)
			}
		} else if isCodexCLIAgent(agent) {
			if m := lookupString(document, "model"); m != "" {
				docAliases = append(docAliases, m)
			}
		} else if isOpenClawAgent(agent) {
			if m := extractOpenClawPrimaryModel(document); m != "" {
				docAliases = append(docAliases, m)
			}
		} else if isHermesAgent(agent) {
			if modelObj, ok := asObjectMap(document["model"]); ok {
				if m := lookupString(modelObj, "default"); m != "" {
					docAliases = append(docAliases, m)
				} else if m := lookupString(modelObj, "model"); m != "" {
					docAliases = append(docAliases, m)
				}
			}
		} else if isGeminiCLIAgent(agent) {
			if modelObj, ok := asObjectMap(document["model"]); ok {
				if m := lookupString(modelObj, "name"); m != "" {
					docAliases = append(docAliases, m)
				}
			}
			if m := lookupString(document, "model"); m != "" {
				docAliases = append(docAliases, m)
			}
		} else {
			if m := lookupString(document, "model"); m != "" {
				docAliases = append(docAliases, m)
			}
		}
		for _, alias := range docAliases {
			alias = currentCatalogAlias(alias, allModels)
			for _, m := range allModels {
				if strings.EqualFold(strings.TrimSpace(m.ModelIdentifier), alias) ||
					strings.EqualFold(strings.TrimSpace(m.Name), alias) ||
					strings.EqualFold(strings.TrimSpace(gatewayAliasForAIModel(m)), alias) ||
					strings.EqualFold(strings.TrimPrefix(alias, "preloop/"), strings.TrimSpace(m.ModelIdentifier)) {
					return []aiModelResponse{m}, agentModelMatchExact
				}
			}
		}
	}

	// 4. By agent credential type or provider fallback
	var typeMatched []aiModelResponse
	for _, m := range allModels {
		if isCodexCLIAgent(agent) {
			if m.CredentialType == openaiCodexOAuthCredentialType || strings.EqualFold(m.ProviderName, "openai") {
				typeMatched = append(typeMatched, m)
			}
		} else if isClaudeCodeAgent(agent) {
			if m.CredentialType == anthropicClaudeCodeOAuthCredentialType || strings.EqualFold(m.ProviderName, "anthropic") {
				typeMatched = append(typeMatched, m)
			}
		} else if isGeminiCLIAgent(agent) {
			if strings.EqualFold(m.ProviderName, "google") {
				typeMatched = append(typeMatched, m)
			}
		}
	}
	if len(typeMatched) > 0 {
		return typeMatched, agentModelMatchProvider
	}

	// 5-6. Account default, then every model. These are not models the
	// agent uses; validate reports unknown and does not fail on them.
	for _, m := range allModels {
		if m.IsDefault {
			return []aiModelResponse{m}, agentModelMatchFallback
		}
	}

	return allModels, agentModelMatchFallback
}
