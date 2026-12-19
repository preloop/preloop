# Private review through Codex Responses

Use this route for a reviewer that submits text without tools. It supports a
single account-owned, gateway-enabled `openai-codex` model with subscription
OAuth and the direct ChatGPT Codex endpoint. It does not configure a hosted
flow or certify zero data retention.

## Check the route before sending content

With the **same Preloop credential** the reviewer will use, run
`preloop models private-review-preflight openai/your-alias`. Alternatively,
send an authenticated `GET /openai/v1/private-review?model=openai%2Fyour-alias`.
This reads configuration without running inference. User and durable
managed-agent credentials are supported when authorized for the model.
The pin binds the acting user or managed agent and the credential. Flow
execution credentials are excluded.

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

First submit synthetic text. Match the response header
`X-Preloop-Gateway-Request-Id` to `gateway_request_id` in the account usage
CSV. Check `private_review`, `credential_reference`, the model and provider,
and the `store` boolean in `upstream_parameters`. Missing values are unknown.
Each gateway request ID groups one client request. Its `transport_attempts`
counts upstream HTTP dispatch attempts, including retries after an OAuth
refresh. An attempt can fail before reaching the provider. The count excludes
OAuth token exchanges and calls made outside this endpoint.

Authenticated private Responses refusals for invalid pins, unsupported
tools and changed bindings return a gateway request ID. Look for HTTP 403
and zero attempts for a refusal before dispatch. The rejected input, pin and
unverified route are omitted. Preflight, authentication failures and malformed
HTTP requests are outside this usage export.

Preloop suppresses gateway content previews, interaction indexing and
automatic session summaries for these requests. Usage metadata, audit records
and required policy events can still be retained. This setting does not
remove existing records or alter other calls. Local session hooks, legacy
notifications, filesystem and network isolation, approval enforcement and
process cleanup remain responsibilities of the launcher. Keep required
approvals in place and verify those boundaries independently before sending
private content.
