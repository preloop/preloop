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
`store`, `tools`, `fallback`, `gateway_content_previews` and
`automatic_summaries` are all explicitly false. The response includes
`zdr_verified: false`. Provider training, abuse monitoring, prompt caching,
legal exceptions and retention terms require separate verification.

## Pin the reviewer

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
