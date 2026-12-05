# Back up and restore Preloop

Editions: Preloop (open source), Preloop Enterprise. Preloop Cloud backs up its own database, so this page does not apply there.

This page shows how to back up a self-hosted Preloop and how to restore it.
It covers the Docker Compose install made by the installer and the Helm chart
with CloudNativePG (CNPG, a Kubernetes operator that runs PostgreSQL).

A full backup has two parts:

1. **The database.** PostgreSQL holds accounts, flows, sessions, settings and
   stored credentials.
2. **The secrets outside the database.** These are the keys that sign tokens
   and encrypt stored credentials. A database backup is not usable without them.

## Know which keys to keep

Preloop reads two keys at startup (see `backend/preloop/config.py`):

| Setting | Compose `.env` | Helm value | What it does |
| --- | --- | --- | --- |
| `SECRET_KEY` | `SECRET_KEY` | `environment.jwtSecret` | Signs login tokens (JWTs). |
| `SECURITY__ENCRYPTION_KEY` | `SECURITY__ENCRYPTION_KEY` | `security.encryptionKey` | Fernet key that encrypts stored credentials, such as provider API keys and OAuth tokens. |

If `SECURITY__ENCRYPTION_KEY` is empty, Preloop derives the encryption key from
`SECRET_KEY`. In that case `SECRET_KEY` also protects your stored credentials.

> **Warning:** A restored database needs the same `SECRET_KEY` and
> `SECURITY__ENCRYPTION_KEY` it was written with. With a different key, stored
> credentials cannot be decrypted, and every user must sign in again. Store
> these keys in a password manager or secret store, separate from the database
> backups.

See [Credential storage upgrade](credential-storage-upgrade.md) for how the
encryption key is used during that migration.

## Back up a Docker Compose install

The installer puts the stack in `~/.preloop-oss` by default (set
`INSTALL_DIR` to change it). Run the commands below from that directory.

### Automatic backup before upgrades

When you rerun the installer to move to a new version,
`scripts/install-oss.sh` dumps the database before the new version runs its
migrations. The dump lands in:

```text
~/.preloop-oss/backups/preloop-<old-version>-<YYYYMMDDHHMMSS>.sql
```

If the dump fails (for example, the old stack is not running), the installer
prints a warning and keeps going. Press Ctrl-C at that point if you want to
take a manual backup first. The installer does not take backups on a schedule
and does not delete old dumps. See [Upgrade Preloop](upgrade.md).

### Take a manual database backup

The database runs in the `postgres` service. The database is `preloop` and the
user is `postgres`.

```bash
cd ~/.preloop-oss
mkdir -p backups
docker compose exec -T postgres pg_dump -U postgres preloop \
  > backups/preloop-$(date +%Y%m%d%H%M%S).sql
```

If you installed with TLS, add the same `-f` flags the installer uses, for
example `docker compose -f docker-compose.yaml -f docker-compose.tls.yaml`.
The `exec` command works either way, since it only needs the `postgres`
service.

Run this on a schedule (for example, with cron) and copy the files off the
host.

### Back up the files outside the database

Copy these from the install directory as well:

- `.env`: holds `SECRET_KEY`, `POSTGRES_PASSWORD`, `PRELOOP_URL`, SMTP
  settings and, if you set it, `SECURITY__ENCRYPTION_KEY`. Treat this file
  as a secret.
- `certbot/conf/`: TLS certificates, if the installer set up TLS. You can
  also issue new ones instead of restoring them.

The `postgres-data` Docker volume holds the live database files. Do not copy
this volume while PostgreSQL is running. Use `pg_dump` instead.

### Restore a Compose database

1. Put the saved `.env` back in the install directory, so the keys match.
2. Stop the services that write to the database, but keep `postgres` running:

   ```bash
   docker compose stop api gateway scheduler worker flow-worker chat-worker
   ```

3. Drop and recreate the database, then load the dump:

   ```bash
   docker compose exec -T postgres psql -U postgres -c "DROP DATABASE preloop WITH (FORCE);"
   docker compose exec -T postgres psql -U postgres -c "CREATE DATABASE preloop;"
   docker compose exec -T postgres psql -U postgres -d preloop \
     -v ON_ERROR_STOP=1 < backups/preloop-<timestamp>.sql
   ```

4. Start the stack again:

   ```bash
   docker compose up -d
   ```

   The `migrate` service runs on start. If the dump is from an older version,
   it brings the schema up to date.

Restore a dump into the same Preloop version that made it, or an older dump
into a newer version. Do not load a dump from a newer version into an older
release.

## Back up a Helm install with CloudNativePG

The Helm chart can turn on CNPG continuous backups to any S3-compatible object
store. This gives you two things:

- **WAL archiving.** WAL (write-ahead log) files are shipped to the bucket as
  they are written, so you can restore to a point in time.
- **A `ScheduledBackup` resource.** CNPG takes a full base backup on a
  schedule.

Enable it with `database.cnpg.backup.enabled`. Two ready profiles ship with the
chart:

- `helm/preloop/values-backup-prod.yaml`: 30 day retention, daily at 02:00.
- `helm/preloop/values-backup-staging.yaml`: 7 day retention, daily at 03:00.

Copy one, set `destinationPath` to your own bucket, and pass it to Helm:

```bash
kubectl create secret generic preloop-db-backup-s3 -n <namespace> \
  --from-literal=ACCESS_KEY_ID=<access-key> \
  --from-literal=SECRET_ACCESS_KEY=<secret-key>

helm upgrade --install preloop ./helm/preloop -n <namespace> \
  -f my-values.yaml -f my-values-backup.yaml
```

The CNPG `schedule` has six fields, with seconds first (`"0 0 2 * * *"`).
The full setup, verify commands and on-demand backups are in the
"Continuous Backups" section of the
[Helm chart README](https://github.com/preloop/preloop/blob/main/helm/preloop/README.md#continuous-backups-cnpg-wal-archiving--scheduled-base-backups).

Also keep a copy of the Kubernetes Secrets that hold `environment.jwtSecret`
and `security.encryptionKey`. CNPG backs up only the database.

### Restore with CloudNativePG

CNPG restores into a **new** cluster. It does not restore in place. The steps
are:

1. Create a `Cluster` manifest that bootstraps from the bucket
   (`bootstrap.recovery`). Add `recoveryTarget.targetTime` to restore to a point
   in time.
2. Apply it and wait for the cluster to be healthy.
3. Check the data with `psql`.
4. Point Preloop at the new cluster, and give it a fresh backup
   `destinationPath` or `serverName` so it does not overwrite the old archive.

The full manifest is in the "Restore procedure" part of the
[Helm chart README](https://github.com/preloop/preloop/blob/main/helm/preloop/README.md#restore-procedure). For every
recovery option, see the CNPG docs on
[recovery](https://cloudnative-pg.io/documentation/current/recovery/).

## Verify a restore

Test restores on a spare host or namespace before you need them. After a
restore:

1. Check that the schema is current. Compose:

   ```bash
   docker compose logs migrate
   docker compose exec -T postgres psql -U postgres -d preloop \
     -c "SELECT version_num FROM alembic_version;"
   ```

2. Sign in to the web console with an existing account.
3. Open a few recent sessions and flows and check they look as expected.
4. Use a stored credential, for example by running a flow that calls a model
   provider. If it fails to decrypt, the encryption key does not match the one
   the backup was made with.

## Related pages

- [Install Preloop](installation.md)
- [Upgrade Preloop](upgrade.md)
- [Database credentials](database-credentials.md)
- [Credential storage upgrade](credential-storage-upgrade.md)
