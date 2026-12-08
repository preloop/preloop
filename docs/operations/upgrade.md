# Upgrade Preloop

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

Preloop upgrades in place: the installer and the Helm chart both take care of
database backups and schema migrations for you. This page covers the
Docker Compose stack from the install script, Kubernetes/Helm deployments, and the CLI, plus how
to roll back if something goes wrong.

!!! tip "What's new?"
    See the [release notes on GitHub](https://github.com/preloop/preloop/releases)
    before upgrading for the changes in each version.

## Upgrade a Docker Compose install

Re-run the same command you installed with. It upgrades in place:

```bash
curl -fsSL https://preloop.ai/install/oss | sh
```

The installer detects the existing install in `~/.preloop-oss` and:

- **keeps your configuration**: public URL, TLS setup, SMTP credentials,
  `SECRET_KEY`, and the database password are preserved. Setting an
  environment variable when re-running overrides that one setting; everything
  else stays as it was.
- **backs up the database first**: a dump is written to
  `~/.preloop-oss/backups/` before anything changes.
- **pulls the new images** and restarts the stack.
- **applies schema migrations automatically**: the `migrate` service runs
  `scripts/init_db.py`, which runs `alembic upgrade head` before the API
  starts. It stops with an error if the database was already migrated by a
  newer Preloop version than the image (see [Roll back](#roll-back-an-upgrade)).
- **removes containers for services a new version dropped.**

### Pin a version

To upgrade (or stay) on a specific release, set `PRELOOP_VERSION`:

```bash
curl -fsSL https://preloop.ai/install/oss | PRELOOP_VERSION=0.16.0 sh
```

You can also edit `PRELOOP_VERSION` in `~/.preloop-oss/.env` and run
`docker compose up -d` again from `~/.preloop-oss` (set `COMPOSE_FILE` first if
the installer set up TLS; see [Manage the stack](installation.md#manage-the-stack)).
This path skips the installer's automatic database backup.

## Upgrade a Kubernetes (Helm) install

Preloop's chart lives at
[`helm/preloop`](https://github.com/preloop/preloop/tree/main/helm/preloop) in
the main repository. Upgrade with `helm upgrade`, pointing at the image tag
you want:

```bash
helm upgrade preloop ./helm/preloop \
  --namespace preloop \
  --reuse-values \
  --set image.tag=<new-version>
```

Database migrations run automatically: the chart ships a `pre-upgrade` Job
(`migration-job`) that executes `python -m preloop.models.migrate` against the
configured database before each `helm upgrade` (it is a `pre-upgrade` hook
only, so it does not run on the first `helm install`). It commits each revision and
retries transient lock contention; explicit concurrent-index statements have
separate finite waits while blocking DDL retains its short lock timeout. No
manual migration step is needed. See [schema migration diagnostics](schema-migrations.md).

## Upgrade the CLI

Run `preloop update` to download the release your instance supplies and
replace the binary in place. `preloop update --check` prints the latest
version without installing. Use `--version <version>` for an exact release
and `--yes` for non-interactive runs.

You can also re-run the installer with your console URL. It picks the newest
final release or release candidate on GitHub with a CLI build for your operating
system and architecture. Set `PRELOOP_VERSION=<version>` to install a specific
release.

```bash
curl -fsSL https://preloop.ai/install/cli | PRELOOP_URL='http://localhost:3000' sh
```

The CLI checks for updates at most once per day and prints a notice when a
newer version is available. Check your installed version with
`preloop version`.

## Roll back an upgrade

Images alone cannot be rolled back. If an upgrade applied new migrations, the
older image's `migrate` service refuses to start ("The database was migrated
by a newer Preloop version than this image"). Restore the database dump taken
before the upgrade, then start the older version:

1. **Stop the application services** and keep PostgreSQL running:

    ```bash
    cd ~/.preloop-oss
    docker compose stop api gateway scheduler chat-worker worker flow-worker console
    ```

2. **Replace the database with the dump.** Dumps are named
   `preloop-<previous-version>-<timestamp>.sql`:

    ```bash
    docker compose exec -T postgres psql -U postgres -d postgres \
      -c 'DROP DATABASE preloop WITH (FORCE)' -c 'CREATE DATABASE preloop'
    docker compose exec -T postgres psql -U postgres -d preloop \
      < backups/preloop-<previous-version>-<timestamp>.sql
    ```

3. **Pin the previous version** and re-run the installer. Put the variable
   before `sh`, not before `curl`:

    ```bash
    curl -fsSL https://preloop.ai/install/oss | PRELOOP_VERSION=<previous-version> sh
    ```

For Helm deployments, `helm rollback` returns the workloads to the previous
release; restore a database backup if you need to undo migrations.

## Turn off the version check-in (test and internal installs) {#disabling-telemetry-internaltest-installs}

Self-hosted instances send an anonymous daily version check to preloop.ai
(instance id, version, edition). The same check-in powers the update notice above. Set
`PRELOOP_DISABLE_TELEMETRY=true` on the server (add it to
`~/.preloop-oss/.env`, then `docker compose up -d`), and in the shell where you
run the CLI, to disable it entirely: opted-out installs never phone home and
never appear in instance tracking or adoption metrics. Update notices are
suppressed too, since they ride on the check-in response. This is the standing
rule for internal, CI, or throwaway test installs.

## Rehearse an upgrade first

Use the [local upgrade acceptance harness](upgrade-acceptance.md) to test the
published 1.0.2 release (`--baseline v1.0.2`) or the latest published 0.17.x
release (the default) against a candidate commit or published RC. It
creates disposable Compose and kind/Helm stacks with synthetic data, preserves
keys and database volumes across migration, and verifies logins and credentials.

## See also

- [Install the open-source stack](installation.md)
- [Schema migration diagnostics](schema-migrations.md)
- [Upgrade acceptance harness](upgrade-acceptance.md)
- [Release notes / changelog](https://github.com/preloop/preloop/releases)
