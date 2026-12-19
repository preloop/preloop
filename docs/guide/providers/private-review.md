# Private review through Codex Responses

Use this route for a reviewer that submits text without tools. It supports a
single account-owned, gateway-enabled `openai-codex` model with subscription
OAuth and the direct ChatGPT Codex endpoint. It does not configure a hosted
flow or certify zero data retention.

## Check the route before sending content

Preflight reads configuration without running inference. The pin binds
the acting user or managed agent and the credential. Flow execution
credentials are excluded.

### Preflight for a user or managed agent

With the **same Preloop credential** the reviewer will use, run
`preloop models private-review-preflight openai/your-alias`. Alternatively,
send an authenticated `GET /openai/v1/private-review?model=openai%2Fyour-alias`.
The user or durable managed agent must have access to the model.

Check the exact alias, upstream model, provider, endpoint and non-secret
credential reference against your approved configuration. Check that
`store`, `tools`, `fallback`, `operator_notes`, `gateway_content_previews` and
`automatic_summaries` are all explicitly false. The response includes
`zdr_verified: false`. Provider training, abuse monitoring, prompt caching,
legal exceptions and retention terms require separate verification.

## Run one text review with the CLI

Use this command when you have already prepared the text to review. It reads
only the supplied text from stdin, up to 1 MiB of UTF-8. It does not open a
repository, launch Codex, execute tools or change the Codex profile. Existing
native sessions and their hooks are unaffected.

You need a managed Codex credential with an active binding to the model,
permission to use it and a Preloop workflow that records a named approval.
A personal login alone can check a route but cannot authorize this command.
Use a CLI and server that both support one-shot private review. An older
server can return a pin without confirming `operator_notes: false`. In that
case the command stops before submission. Upgrade the server and repeat
preflight to get a new pin.

For example, point both commands at the same existing, private
`permission_hook.json` using an absolute path. Start with synthetic input.

```sh
preloop models private-review-preflight openai/your-alias \
  --credential-file /absolute/path/to/permission_hook.json
```

Check the returned facts, then replace `PIN` with the exact pin you approved.

```sh
preloop models private-review openai/your-alias \
  --credential-file /absolute/path/to/permission_hook.json \
  --pin PIN < review.txt
```

The CLI rechecks the route, then sends a `PrivateReview` permission request
with the route, byte count and SHA-256 digests of the pin and exact input.
Those details can appear in the approval record. The request excludes the
input text. Only a matching, explicitly approved record permits submission.
An automatic allow, released hook, missing decision or timeout stops the
command. This approval check runs in the CLI. Other API clients must enforce
their own approval requirements.

The CLI sends one text request, with no redirects or automatic resubmission.
Review text goes to stdout and request IDs go to stderr. Protect any saved
output because it can quote the input. The default 15-minute deadline covers
preflight, input, approval and inference. Set `--timeout 5m` to shorten it or
press Ctrl-C to stop waiting. If the approval wait is interrupted, the CLI spends up to five extra seconds
asking Preloop to expire the pending approval. Check its ID in the console
if expiry is unconfirmed. A late approval cannot start a cancelled review.
Stopping after submission cannot recall data already sent. Check the gateway
request ID before deciding whether to repeat an interrupted call.

## Pin a custom Responses client

For this invocation only, use the Responses base URL
`https://preloop.ai/openai/v1/private-review`. The client must send the
approved `pin` as `X-Preloop-Review-Pin` on every authenticated
`POST /openai/v1/private-review/responses`, including retries. Use the same
exact alias. Omit tools and set `store` to false. Both streaming and
non-streaming requests use the same upstream HTTPS route.

A missing pin, changed binding or rotated credential requires a fresh check.
Never automatically accept a replacement pin or retry on the ordinary
Responses endpoint. The pin identifies a configuration and grants no access.
Normal gateway authorization, budgets and policy checks still apply. A
required remote classifier blocks the request. The gateway can retry the same
route after a transient error.

## Check the evidence

Use synthetic text for your first check. A standalone private request has
no Flow execution receipt. Use the account usage export to check it.

### Find a request in the Gateway traffic CSV

1. In the account that made the request, open **Spend** (**Cost** in the
   classic console) → **Gateway traffic**. Choose the date range and select
   **Export usage**. You need `view_cost` permission. The CSV covers the
   account's available history in that range, regardless of table filters.
   Choose a shorter range if the export exceeds 10,000 requests.
2. Match the response header `X-Preloop-Gateway-Request-Id` exactly to
   `gateway_request_id` in the CSV. Each client resend has its own gateway
   ID. The usage row `id` and the provider's `upstream_request_id` are
   separate identifiers. Without the header or a matching row, the evidence
   is incomplete.
3. Look for `private_review` set to `True`. Compare `credential_reference`,
   `model_alias` and `provider_name` with the preflight when available.
   A blank field or a column missing from an older export means unknown.

### 403 refusals and zero attempts

An authenticated private request with an invalid pin, unsupported tools or
a changed binding can return a gateway request ID with HTTP 403. On the
matching row, `status_code` 403 with `transport_attempts` of `0` means the
gateway refused the request before dispatch. A blank count means unknown.
A 403 alone does not establish zero attempts.
The refusal record omits the rejected input, pin and any unverified route.
Preflight, authentication failures and malformed HTTP requests are outside
this export.

Each upstream HTTP dispatch counts as an attempt, including a retry after
an OAuth refresh. Token exchanges and calls outside this endpoint are
excluded. An attempt can fail before reaching the provider.

### Response storage

The optional `store` field in the `upstream_parameters` JSON describes the
request the gateway prepared. Private review requires `false` (storage off).
A value of `true` requests storage. If the field is missing or isn't a
boolean, the setting is unknown. Neither value proves the provider received
the request or confirms its retention, training or logging practices.

### What Preloop records

Preloop suppresses gateway content previews, interaction indexing and
automatic session summaries for these requests. Usage metadata, audit records
and required policy events can still be retained. This setting does not
remove existing records or alter other calls. Local session hooks, legacy
notifications, filesystem and network isolation, approval enforcement and
process cleanup remain responsibilities of the launcher. Keep required
approvals in place and verify those boundaries independently before sending
private content.
