# Durable callback receipts

A callback receipt records that Preloop already processed a signed callback from a provider (for example, a webhook). It lets a provider adapter accept retries safely without storing the request content.

The code lives in `preloop.models.crud.callback_receipt`. The main entry point is `complete_once`.

## How receipts work

- Integrations reuse account-owned `SecretReference` rows for their signing secrets.
- Adapters authenticate the raw request bytes and bind the account before they look up a receipt. This applies to retries too.
- A receipt stores only keyed digests of the body and delivery, a bounded verdict with no content, and evidence. It never stores the request body.

## Concurrency and failure handling

- A PostgreSQL unique index and a row lock serialize identical deliveries across workers.
- The reservation, the verdict and the audit writes commit in one transaction.
- There is no committed pending lease. If the process dies or evaluation fails, the reservation rolls back, so a retry can evaluate again.
- A completed identical retry returns the stored verdict. A changed replay raises `CallbackReplayConflictError`.
- Evaluators must enforce a hard execution deadline, avoid remote I/O, and append audit rows through CRUD with `commit=False`.
- The receipt CRUD applies bounded lock and SQL statement timeouts.
- A database outage or lock exhaustion is a protocol failure. It is never treated as a policy verdict.

## Prune expired receipts

Receipt retention defaults to 24 hours. `retention_seconds` must be between 600 and 86400. Call `prune` with at most 1000 rows per batch. Expired metadata stays until maintenance runs, so adapters must register periodic pruning. Retention covers the signing window and the provider's documented retry lifetime, not arbitrary later retries.

## Register a private callback path

The core code adds an optional adapter seam. It registers no production routes by itself.

- An installed adapter must register its own private URL namespace with `register_private_callback_prefix` (in `backend/preloop/utils/sentry_filters.py`) before exclusions take effect.
- The prefix needs at least three path segments. Root and broad API prefixes are rejected.
- The shared Sentry filters then drop both error events and transaction traces for those paths.
- The separate, experimental Preloop Enterprise adapter registers its callback and administrator secret-write namespace only when it is enabled.
- You must also disable proxy body capture and independent tracing in your deployment configuration.

## Signing key fingerprints and rotation

A signing binding reserves only a domain-separated keyed fingerprint of each usable key, never the key itself.

- Adapters derive the fingerprint with `callback_fingerprint(domain, material)` and pass `callback_digest_epoch()`. Both use HMAC-SHA256 under the server encryption key, so an unkeyed hash of a webhook secret is not a valid binding.
- The epoch stays the same until the server encryption key changes.
- A previous key may stay usable for at most 24 hours (`MAX_KEY_OVERLAP`). That window cannot be extended.
- A transaction advisory lock serializes registration across tenants and epochs.
- Reusing any fingerprint is rejected, including the fingerprint of an expired previous key. Expiry never silently reassigns authority.
- Rotation registers the new fingerprint and retires the old one in the same transaction as the encrypted config. Secret material stays in `SecretReference`.
- Changing the server digest key fails closed. Recovery needs explicit offline maintenance that disables integrations and rebuilds all fingerprints at once. The normal adapter has no automatic remint or epoch-reset operation.
- Never log fingerprints or keys.

Related: [Security architecture](security.md).
