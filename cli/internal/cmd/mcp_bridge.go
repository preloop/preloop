package cmd

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/spf13/cobra"

	"github.com/preloop/preloop/cli/internal/askbridge"
	"github.com/preloop/preloop/cli/internal/version"
)

// askBridgeServerName is the MCP server name the bridge is registered under.
// Claude Code shows it in the dialog header.
const askBridgeServerName = askbridge.ServerName

const (
	askBridgeDebugLogEnv = "PRELOOP_ASK_BRIDGE_DEBUG_LOG"
	askBridgeHoldEnv     = "PRELOOP_ASK_BRIDGE_HOLD"
)

var mcpBridgeCmd = &cobra.Command{
	Use:   "mcp-bridge",
	Short: "Local stdio MCP server that serves ask_user (launched by the agent)",
	Long: `Serves one tool, ask_user, over stdio. A question is filed in Preloop and,
when the terminal can show it, asked in a dialog at the same time; the first
answer wins. Agents launch this command; it is not meant to be run by hand.

Protocol events (never request bodies or tokens) are logged only when
--debug-log or ` + askBridgeDebugLogEnv + ` names a file.`,
	Args: cobra.NoArgs,
	RunE: runMCPBridge,
}

func init() {
	mcpBridgeCmd.Flags().String("debug-log", "", "append protocol events to this file")
	mcpBridgeCmd.Flags().Duration("hold", 0, "how long a call waits for an answer before it returns pending (default 5m, env "+askBridgeHoldEnv+")")
	rootCmd.AddCommand(mcpBridgeCmd)
}

// isQuietStdioCommand names commands whose stdout belongs to a protocol or a
// status line: the root pre-run must not print update notices on it.
func isQuietStdioCommand(cmd *cobra.Command) bool {
	if cmd == mcpBridgeCmd {
		return true
	}
	if cmd == needsCmd {
		count, _ := cmd.Flags().GetBool("count")
		return count
	}
	return false
}

// unconfiguredBackend answers every call with the reason the bridge cannot
// reach Preloop, so tools/list still works before onboarding.
type unconfiguredBackend struct{ reason string }

func (b unconfiguredBackend) File(context.Context, map[string]any, bool) (askbridge.Filed, error) {
	return askbridge.Filed{}, errors.New(b.reason)
}

func (b unconfiguredBackend) Get(context.Context, string, string) (askbridge.ItemState, error) {
	return askbridge.ItemState{}, errors.New(b.reason)
}

func (b unconfiguredBackend) TerminalAnswer(context.Context, string, string, string) (askbridge.ItemState, *askbridge.Conflict, error) {
	return askbridge.ItemState{}, nil, errors.New(b.reason)
}

func (b unconfiguredBackend) Ack(context.Context, string) error { return errors.New(b.reason) }

func askBridgeBackend() askbridge.Backend {
	cred, err := resolvePermissionHookCredential(permissionSourceClaudeCode)
	if err != nil || strings.TrimSpace(cred.Token) == "" || strings.TrimSpace(cred.BaseURL) == "" {
		return unconfiguredBackend{reason: "This machine is not onboarded to Preloop for Claude Code; " +
			"run `preloop agents onboard --approvals --human-items`."}
	}
	backend := &askbridge.HTTPBackend{BaseURL: cred.BaseURL, Token: cred.Token}
	if cwd, err := os.Getwd(); err == nil {
		if repo := resolveRepositoryIdentity(cwd); repo != nil {
			backend.Repository = repo
		}
	}
	return backend
}

func runMCPBridge(cmd *cobra.Command, _ []string) error {
	opts := askbridge.Options{Version: version.Version}
	opts.Hold, _ = cmd.Flags().GetDuration("hold")
	if opts.Hold == 0 {
		if d, err := time.ParseDuration(strings.TrimSpace(os.Getenv(askBridgeHoldEnv))); err == nil {
			opts.Hold = d
		}
	}
	logPath, _ := cmd.Flags().GetString("debug-log")
	if logPath == "" {
		logPath = strings.TrimSpace(os.Getenv(askBridgeDebugLogEnv))
	}
	if logPath != "" {
		f, err := os.OpenFile(logPath, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600)
		if err != nil {
			return fmt.Errorf("open debug log: %w", err)
		}
		defer f.Close() //nolint:errcheck
		opts.Debug = f
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	return serveAskBridge(ctx, askBridgeBackend(), cmd.InOrStdin(), cmd.OutOrStdout(), opts)
}

func serveAskBridge(ctx context.Context, backend askbridge.Backend, in io.Reader, out io.Writer, opts askbridge.Options) error {
	return askbridge.NewServer(backend, out, opts).Serve(ctx, in)
}
