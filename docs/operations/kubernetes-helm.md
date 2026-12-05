# Deploy on Kubernetes with Helm

Editions: Preloop (open source), Preloop Enterprise. Helm installs only.

The Helm chart in `helm/preloop/` installs Preloop on a Kubernetes cluster.
This page covers the install path. For every value the chart accepts, read
the [chart README](https://github.com/preloop/preloop/blob/main/helm/preloop/README.md).

## Check the prerequisites

You need:

- Kubernetes 1.19 or later.
- Helm 3.2.0 or later.
- A storage provisioner for persistent volumes (the database and NATS use them).
- PostgreSQL with the pgvector extension. pgvector adds vector search to
  PostgreSQL.

By default (`database.enabled: true`, `database.external: false`) the chart
creates its own PostgreSQL cluster with CloudNativePG (CNPG). CNPG is a
Kubernetes operator that runs PostgreSQL. The chart does not install the
operator itself. Install it in the cluster first; see the
[CloudNativePG documentation](https://cloudnative-pg.io/documentation/).

NATS is a message broker. The chart ships it as a dependency and deploys it
by default (`nats.enabled: true`). To use a NATS server you already run, set
`nats.enabled: false` and `nats.url`. The chart does not deploy Redis.

## Install the chart

The JWT signing key is required. The chart refuses to install with an empty
or placeholder value.

```bash
helm install preloop ./helm/preloop \
  --set environment.jwtSecret="$(openssl rand -hex 32)"
```

To uninstall:

```bash
helm uninstall preloop
```

## Keep secrets out of values files

Put the JWT key in a Kubernetes Secret and point `existingSecret` at it:

```bash
kubectl create secret generic preloop-app \
  --from-literal=jwt-secret="$(openssl rand -hex 32)"
```

```yaml
existingSecret: preloop-app
environment:
  jwtSecret: ""
```

When `existingSecret` is set, the chart does not create its own Secret. The
Secret must have a `jwt-secret` key. Add other keys (such as
`encryption-key`) only for the features you turn on. AI model API keys are
not Helm values: add them in the console or the API after install.

For an existing PostgreSQL server, keep the connection string in a Secret
too and set `database.external: true` and `database.urlFromSecret`. See
[Database credentials](database-credentials.md).

## Add environment variables

`extraEnv` and `extraEnvFrom` add environment variables to the API,
gateway, worker, scheduler, monitor and jobs. Use them for any setting that
has no chart value:

```yaml
extraEnv:
  - name: RETENTION_PURGE_ENABLED
    value: "true"
extraEnvFrom:
  - secretRef:
      name: preloop-extra
```

Helm replaces lists. If you combine overlay files that each set `extraEnv`,
merge the entries into one list.

## Pick an overlay values file

The chart ships these overlay files next to `values.yaml`. Add one with
`-f`:

| File | Use it for |
| --- | --- |
| `values-private-cluster.yaml` | A cluster with no public load balancer. |
| `values-aks-small.yaml`, `values-aks-medium.yaml`, `values-aks-large.yaml` | Azure Kubernetes Service size tiers. |
| `values-backup-staging.yaml`, `values-backup-prod.yaml` | CNPG continuous backups to S3-compatible storage. |
| `values-native-checkpoints.yaml` | Example settings for conversation and workspace checkpoints. |
| `values-ci.yaml` | Small, short-lived test or review installs. |
| `values-test.yaml` | Project test environments. |

```bash
helm install preloop ./helm/preloop \
  -f ./helm/preloop/values-private-cluster.yaml
```

## Run schema migrations

`helm upgrade` runs a migration Job as a `pre-upgrade` hook, before new
pods roll out. The Job runs `python -m preloop.models.migrate`. Tune it with
the `migrationJob.*` values. Read [Schema migrations](schema-migrations.md)
before an upgrade that rewrites a large table.

## Next steps

- [Upgrade Preloop](upgrade.md)
- [Reference sizing for Helm on AKS](sizing-aks.md)
- [Deploy PgBouncer with the Helm chart](pgbouncer.md)
- [Expose Preloop with TLS](tls.md)
- [Configure data retention](data-retention.md)
- [Install the open-source stack](installation.md)
