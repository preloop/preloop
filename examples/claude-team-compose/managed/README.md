# Extension overlay (optional)

Put the account's Claude Code extension restrictions here before building the
image. Numbered drop-ins in this directory (`NN-name.json`) are installed,
root-owned and read-only, in `/etc/claude-code/managed-settings.d/`:

```bash
preloop agents managed-config claude-code-extensions --platform linux --output managed
```

That writes `50-preloop-extensions.json`, which is installed, and
`manifest.json` and `preview.txt`, which are for your review and are not. If
the overlay sets `allowManagedHooksOnly`, the image's managed hook bundle keeps
Preloop's hook working. Rebuild the
image when the account's restrictions change; `preloop agents status --check`
fails with `overlay ... is not the account's current revision` until you do.
