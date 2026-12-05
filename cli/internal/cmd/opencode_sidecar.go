package cmd

import (
	"github.com/spf13/cobra"
)

// openCodeAgentControlSidecarSpec runs the OpenCode plugin headless: it
// starts `opencode serve` and holds the Agent Control connection, so the
// agent can be driven from the console without an open OpenCode window.
// The config is the OpenCode user config, whose preloop.control block the
// in-window plugin reads too.
func openCodeAgentControlSidecarSpec() agentControlSidecarSpec {
	return agentControlSidecarSpec{
		Command:      "opencode",
		ServiceSlug:  "opencode-sidecar",
		SocketFile:   "opencode-control.sock",
		LogFile:      "opencode-sidecar.log",
		Description:  "Preloop OpenCode Agent Control sidecar",
		DisplayName:  "OpenCode",
		BinName:      "preloop-opencode-plugin",
		PackageName:  openCodePluginPackageName,
		LaunchPhrase: "starting OpenCode sidecar",
		OnboardHint:  `preloop agents onboard "OpenCode"`,
		ConfigPath:   openCodeUserConfigPath,
	}
}

var openCodeCmd = &cobra.Command{
	Use:   "opencode",
	Short: "OpenCode Agent Control sidecar",
	Long: `Manage the OpenCode Agent Control sidecar.

The sidecar runs "opencode serve" in the background so prompts from the
console and mobile reach OpenCode without an open OpenCode window.

  preloop opencode sidecar enable
  preloop opencode sidecar status
  preloop opencode sidecar disable
`,
}

var openCodeSidecarCmd = &cobra.Command{
	Use:   "sidecar",
	Short: "Manage the durable OpenCode Agent Control sidecar",
}

func init() {
	spec := openCodeAgentControlSidecarSpec
	openCodeSidecarCmd.AddCommand(
		&cobra.Command{
			Use: "enable", Short: "Install launchd/systemd so the sidecar stays up",
			RunE: func(cmd *cobra.Command, args []string) error { return runAgentControlSidecarEnable(spec(), cmd, args) },
		},
		&cobra.Command{
			Use: "disable", Short: "Remove the durable sidecar service",
			RunE: func(cmd *cobra.Command, args []string) error { return runAgentControlSidecarDisable(spec(), cmd, args) },
		},
		&cobra.Command{
			Use: "status", Short: "Show whether the sidecar service is installed",
			RunE: func(cmd *cobra.Command, args []string) error { return runAgentControlSidecarStatus(spec(), cmd, args) },
		},
		&cobra.Command{
			Use: "run", Short: "Run the sidecar in the foreground (used by launchd/systemd)", Hidden: true,
			RunE: func(cmd *cobra.Command, args []string) error {
				return runAgentControlSidecarForeground(spec(), cmd, args)
			},
		},
	)
	openCodeCmd.AddCommand(openCodeSidecarCmd)
	rootCmd.AddCommand(openCodeCmd)
}

// registerOpenCodeControlPlugin adds the Preloop plugin to the OpenCode user
// config so an open OpenCode window connects too. The headless sidecar does
// not need it, but a window without the plugin would not report its
// sessions. It reports whether the config changed.
func registerOpenCodeControlPlugin() (bool, error) {
	doc, exists, err := loadOpenCodeUserConfig()
	if err != nil || !exists || !registerOpenCodeForControl(doc) {
		return false, err
	}
	return true, writeOpenCodeUserConfig(doc)
}
