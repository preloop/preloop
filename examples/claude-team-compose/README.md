# Claude Team in Docker Compose

Claude Code agents for a team on a Claude Team plan, run in Docker Compose and
governed by Preloop:

- `Dockerfile`: Claude Code from npm, the `preloop` CLI at
  `/usr/local/bin/preloop`, the Preloop hook bundle in
  `/etc/claude-code/managed-settings.json`, and the account's extension
  overlay from `managed/` in `/etc/claude-code/managed-settings.d/`. It runs as
  uid 10001, and `preloop agents status --check` is its healthcheck.
- `docker-compose.yml`: two roles, `orchestrator` and `reviewer`, each with a
  read-only `settings/settings.json`, a writable `~/.preloop` volume and a home
  volume.
- `managed/`: where the image owner exports the extension overlay before the
  build.

```bash
docker compose build
docker compose up -d
docker compose exec orchestrator claude                 # /login with the Team seat
docker compose exec orchestrator preloop login --headless
docker compose exec orchestrator preloop agents onboard "Claude Code" --level native
docker compose exec orchestrator preloop agents status --check
```

Tool governance (`--level native`) changes nothing in the read-only settings
file and keeps the Team subscription as the model credential. The full guide is
[docs/guide/clients/claude-team-compose.md](../../docs/guide/clients/claude-team-compose.md).
The sandbox rig (`../sandboxed-agent-rig`, variant `team-compose`) runs this
image against a local Preloop and a mocked model provider.
