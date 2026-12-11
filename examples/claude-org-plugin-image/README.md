# Claude Code image with the Preloop organization plugin baked in

For containers and CI jobs where Claude Code cannot install the
organization's Preloop plugin itself: `~/.claude/plugins` is read-only, the
home directory disappears when the job ends, or the container has no route to
GitHub. Issue #2870.

Without this, a read-only plugins directory means **no plugin, no hook and no
error**. Claude still answers, and the device never appears in Preloop.

## What was tested

Claude Code 2.1.332 and 2.1.337, with options and plugin enablement in
`/etc/claude-code/managed-settings.json`:

| Recipe | `~/.claude/plugins` | Marketplace in settings | Result |
|---|---|---|---|
| Seed only | read-only | `github` `preloop/claude-plugins` | **Not loaded.** Claude Code registers a seed marketplace by writing `~/.claude/plugins/known_marketplaces.json` at startup; on a read-only directory that fails and the plugin is skipped ("marketplace not registered") |
| **A: seed + tmpfs** | empty tmpfs, writable | `github` `preloop/claude-plugins` | Loaded from `/opt/claude-seed/cache/...` without cloning. Plugin data is writable for the container's life |
| **B: directory marketplace** | read-only, holding an empty `data/preloop-preloop/` | `directory` `/opt/preloop-marketplace` | Loaded in place. Plugin data is not writable: the plugin runs **stateless** |

The vendor documentation describes the seed as working with a read-only
plugins directory. In our runs it did not, so recipe A adds the tmpfs that
the issue names as the fallback.

A seed marketplace's recorded source must match the `extraKnownMarketplaces`
entry exactly. The block Preloop composes names `preloop/claude-plugins` with
no ref, so the image registers it the same way (leave `PLUGINS_REF` empty).

## Build

Build context is the repository root:

```bash
docker build -f examples/claude-org-plugin-image/Dockerfile -t org-plugin .
# Pin the marketplace commit you reviewed (the build fails on any other):
docker build -f examples/claude-org-plugin-image/Dockerfile \
  --build-arg PLUGINS_COMMIT=<sha> -t org-plugin .
# Bake the plugin built from this checkout instead (CI, the sandboxed rig):
sh runtime-plugins/claude-org-governance/build/build-marketplace.sh /tmp/mkt
docker build -f examples/claude-org-plugin-image/Dockerfile \
  --build-context marketplace=/tmp/mkt -t org-plugin .
```

Use `--no-cache` when you switch between the two marketplace sources.

The image contains no key and no option. It sets
`PRELOOP_DEVICE_REF=claude-org-plugin-image`, so every container started from
it appears as **one** device in Preloop, not one per container. Set your own
value per image or pool. Without it, and without `/etc/machine-id`, a
stateless container is identified by its host name, so each container gets
its own row.

## Run: recipe A (organization login)

Seats signed in to the organization's claude.ai account receive the
organization block from claude.ai, which already declares the marketplace,
enables the plugin and carries its options. Give the plugins directory a
tmpfs:

```bash
docker run --tmpfs /home/agent/.claude/plugins:uid=10001,gid=10001,mode=700 \
  -v claude-login:/home/agent/.claude ... org-plugin claude
```

## Run: recipe B (endpoint-managed settings, read-only plugins)

For containers whose login does not fetch organization settings, put the same
keys in endpoint-managed settings with the marketplace as a directory, and
mount them read-only at run time:

```json
{
  "extraKnownMarketplaces": {
    "preloop": {"source": {"source": "directory", "path": "/opt/preloop-marketplace"}}
  },
  "enabledPlugins": {"preloop@preloop": true},
  "pluginConfigs": {
    "preloop@preloop": {
      "options": {
        "url": "https://preloop.example.com",
        "org": "<connection id>",
        "enroll": "<organization enrollment key>",
        "rev": "<block revision>"
      }
    }
  }
}
```

Copy `url`, `org` and `rev` from the block's `pluginConfigs` on **Settings >
Claude organization** into the plugin settings above, and `enroll` from the
block's `env.PRELOOP_ORG_ENROLL` (the block holds the key only there). Recipe B uses the hooks
registered by the directory plugin. The full organization block sets
`PRELOOP_ORG_HOOKS=1` to hand those events to its own hooks, which look for
scripts in the plugin cache or seed. Recipe B needs the marketplace inside
the image, so build with `--build-context marketplace=...`.

The read-only directory must already contain an empty data directory for
each enabled plugin. Claude Code creates `~/.claude/plugins/data/<plugin>`
before every plugin hook, and when it cannot, the hook does not run at all.
The plugin is still listed as loaded, but no report is sent and nothing is
blocked. That data directory stays read-only, which is what puts the plugin
in stateless mode:

```bash
mkdir -p plugins-ro/data/preloop-preloop plugins-ro/data/preloop-strict-preloop
docker run -v ./managed:/etc/claude-code:ro \
  -v ./plugins-ro:/home/agent/.claude/plugins:ro ... org-plugin claude
```

The plugin still needs the seat's claude.ai organization login to claim the
device: the claim carries the email and organization id that
`claude auth status` prints. A container that only uses an API key is not
reached by organization delivery.

## What the plugin does in a read-only environment

- **Stateless.** When its data directory cannot be written, SessionStart
  claims a device token for that session only and keeps it in memory. It
  posts the report with `"stateless": true` and fetches the decision set into
  `${TMPDIR:-/tmp}/preloop-<device>-<user>` (mode 700). The organization
  notice is not shown. The console marks the device **Read-only environment**.
- **No temp directory either.** Then there is no decision cache, and each
  extension call follows the fail mode: `preloop` allows, `preloop-strict`
  denies.
- **No bootstrap.** The CLI bootstrap is skipped and reported once. The
  reason is `container` for `/.dockerenv`, `/run/.containerenv`,
  `KUBERNETES_SERVICE_HOST`, `CI`, `CODESPACES` or
  `CLAUDE_CODE_REMOTE=true`, and `read_only` for an unwritable home or plugin
  data directory. The console shows **Skipped: container**. To have the CLI
  in a long-lived dev container, install it in the image as today.
- **Claim traffic.** Every stateless session claims again (one claim per
  session, within the per-key limit). Delivering the plugin to CI is only
  worth it if you want an inventory of the images.

## Check that it loaded

```bash
claude plugin list          # preloop@preloop, Status: enabled
claude -p hi --output-format stream-json --verbose | head -1   # init: plugins[].path
```

If `preloop@preloop` is missing, the plugins directory was read-only (recipe
A needs the tmpfs) or the marketplace source does not match the settings
entry. `claude --debug-file /tmp/d.log -p hi` then logs "marketplace not
registered" or "its source doesn't match its extraKnownMarketplaces entry".
