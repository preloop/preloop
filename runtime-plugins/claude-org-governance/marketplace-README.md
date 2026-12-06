# Preloop plugins for Claude Code

The Claude Code plugin marketplace for [Preloop](https://github.com/preloop/preloop),
the open-source AI agent control plane.

This repository is generated. The source, tests and history live in
[`runtime-plugins/claude-org-governance`](https://github.com/preloop/preloop/tree/main/runtime-plugins/claude-org-governance)
in the product repository; read the README there before approving the plugin
for your organization. Please open issues and pull requests there.

| Plugin | What it does |
|---|---|
| `preloop` | Lists this device's Claude Code skills, commands, subagents and plugins for your organization's Preloop instance and applies its extension decisions. Fails open. |
| `preloop-strict` | The same scripts. Fails closed: an extension call is blocked when the check cannot run. |

Both are enabled for a whole organization from claude.ai (organization
managed settings) with the block your Preloop console generates. They do
nothing until that block gives them an instance URL and an enrollment key.

```json
{
  "extraKnownMarketplaces": {
    "preloop": {"source": {"source": "github", "repo": "preloop/claude-plugins"}}
  }
}
```

License: Apache-2.0.
