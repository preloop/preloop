# Trigger a flow from a webhook

Editions: Preloop, Preloop Cloud and Preloop Enterprise. Unless stated otherwise, everything on this page ships in Preloop (open source).

A flow can start when another system sends it an HTTP request (an inbound webhook). Send a JSON body to the flow's webhook URL:

```
POST /api/v1/webhooks/flows/{flow_id}/{webhook_secret}
Content-Type: application/json
```

The JSON body becomes the trigger payload. Prompt templates can reference it
with `{{trigger_event.payload.<path>}}` (or `{{trigger_event}}` for the whole
event), and the payload is snapshotted onto the execution record
(`trigger_event_details`) for audit. Reserved keys in the body
(`_matrix`, `_model_routing`, `ai_model_id`, `assessment`) are not treated as
authorized model or harness overrides, including when nested under the
webhook `payload`. Presence of `_resume` in the body is also not a trust
signal.

Flow reads and lists never return the credential. They return
`webhook_secret_set`, `webhook_secret_hint` (last four characters) and
`webhook_secret_rotated_at` (null when no explicit rotation was recorded).
The same redaction applies to create, update and preset responses.

## Rotate the webhook secret

![The Flows list. Open a flow to find the Rotate webhook secret button](images/reference/console-flows.png)

To get a new secret, use the **Rotate webhook secret** button on the
flow page, or:

```bash
preloop flow webhook-secret rotate <flow-id-or-name>
# Machine-readable one-time response:
preloop flow webhook-secret rotate <flow-id-or-name> --json
```

The API action is `POST /api/v1/flows/{flow_id}/webhook-secret/rotate` and
requires `edit_flows` permission. It returns the flow with a top-level
`webhook_secret` once, following the approval route rotation convention.
Save it and update the sender URL. The old secret is rejected immediately;
other flow settings stay unchanged. Each rotation records the actor, time
and flow in the audit trail without the secret.

The console keeps the URL template visible to editors and shows the full
new URL once after rotation. Returning to the page cannot recover it.
Existing integrations can keep their saved URLs; no migration changes their
secrets. Integrations that previously extracted
`webhook_config.webhook_secret` from flow responses must keep that value
securely or rotate and capture the one-time response.

`webhook_secret` lives in the flow's `webhook_config` and is generated when
the flow is created or switched to a webhook trigger. A tracker-triggered
flow can carry `webhook_config` without a secret, for example only
`supersede_on_update` (see
[Pull Request Reviewer](guide/flows/pull-request-review.md#stale-reviews-stop-on-their-own)).
An update that sends `webhook_config` without the secret keeps the stored
one. Supplying a replacement secret through the existing flow-update API
remains supported and records rotation metadata and an audit event without
returning the value.

## Signed deliveries

The URL token proves that the sender knows the URL. A sender that can sign
its requests (an error tracker, an uptime probe, a CI job, another Preloop
instance's [event webhooks](guide/webhooks.md)) can also prove that the body
came from it and was not changed on the way. Signature checking is per flow
and off by default. It is on exactly when `webhook_config.signing_secret` is
set:

```json
{
  "webhook_config": {
    "signing_secret": "GENERATE_AT_LEAST_32_RANDOM_CHARACTERS",
    "signature_header": "X-Preloop-Signature",
    "signature_algorithm": "sha256",
    "signature_scheme": "timestamp",
    "replay_window_seconds": 300
  }
}
```

| Key | Default | Meaning |
|---|---|---|
| `signing_secret` | none | HMAC key, 32 to 512 characters. Write-only |
| `signature_header` | `X-Preloop-Signature` | Request header carrying the signature |
| `signature_algorithm` | `sha256` | `sha256` or `sha512` |
| `signature_scheme` | `timestamp` | What is signed, see below |
| `replay_window_seconds` | `300` | 30 to 86400. Timestamp tolerance (`timestamp`) or how long a body is remembered (`body`) |
| `delivery_id_path` | none | Dotted path in the body to a unique delivery or event id, see [Replay protection](#replay-protection) |

Both schemes compute `HMAC(signing_secret, signed bytes, signature_algorithm)`
as lowercase hex. The signed bytes are the request body exactly as sent,
before any JSON parsing, so sign the bytes you send and do not re-serialize.

| Scheme | Header value | Signed bytes |
|---|---|---|
| `timestamp` | `t=<unix seconds>,v1=<hex>`. Unknown parts are ignored; several `v1` parts are allowed and any one may match | `"<t>." + body` |
| `body` | `<hex>`, optionally prefixed with the algorithm, for example `sha256=<hex>`. Hex is compared case-insensitively | `body` |

The `timestamp` scheme is the format Preloop signs its own outbound event
webhooks with, so an event webhook endpoint pointed at a flow URL verifies
with `signature_header: "X-Preloop-Signature"`, `signature_scheme:
"timestamp"` and `delivery_id_path: "id"`.

A `timestamp` sender in Python:

```python
import hashlib, hmac, json, time, urllib.request

secret = b"GENERATE_AT_LEAST_32_RANDOM_CHARACTERS"
body = json.dumps({"id": "evt_100", "status": "down"}).encode()
t = str(int(time.time()))
sig = hmac.new(secret, t.encode() + b"." + body, hashlib.sha256).hexdigest()
req = urllib.request.Request(FLOW_WEBHOOK_URL, data=body, method="POST")
req.add_header("Content-Type", "application/json")
req.add_header("X-Preloop-Signature", f"t={t},v1={sig}")
urllib.request.urlopen(req)
```

A `body` sender with `curl` and `openssl`:

```bash
SECRET='GENERATE_AT_LEAST_32_RANDOM_CHARACTERS'
BODY='{"monitor":{"id":"mon_7","name":"checkout"},"status":"down"}'
SIG=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac "$SECRET" -r | cut -d' ' -f1)
curl -sS -X POST "$FLOW_WEBHOOK_URL" \
  -H 'Content-Type: application/json' \
  -H "X-Signature: sha256=$SIG" \
  --data-binary "$BODY"
```

The URL token stays required: a signing secret is a second check on the same
URL, not a replacement. Setting a secret rejects unsigned deliveries from the
next request on, so configure the sender first or in the same change.

A delivery whose signature is missing, malformed, wrong, or whose `t` is more
than `replay_window_seconds` away from the server clock (past or future)
gets `401 {"detail": "Invalid webhook signature"}`, the same message for
every reason, and creates no execution. Each rejection writes one
`flow_webhook_rejected` audit row with status `denied`, the request IP and
user agent, and `details` holding only `reason` (`missing_signature`,
`malformed_signature`, `stale_timestamp`, `bad_signature` or `replayed`),
`scheme` and `header`. The body, the signature and the secret are never
recorded. A wrong URL token is still `403` and is checked first; a disabled
flow is still `400` before the signature is read.
The body is parsed only after its signature is accepted: a signed body that is
not valid JSON gets `400` and creates no execution.

Flow reads never return `signing_secret`. They return `signing_secret_set`
and `signing_secret_hint` (last four characters), and the console's webhook
panel shows "Signed deliveries required (header, scheme, algorithm)" or
"Deliveries are not signature-checked". An update that omits
`signing_secret` keeps the stored one, `"signing_secret": null` clears it and
turns checking off, and a new value replaces it. Each set, change and clear
writes one `webhook_signing_secret_changed` audit row without the secret. The
secret is sealed at rest like the URL token (see
[Credentials at rest](security/credentials-at-rest.md)).
[Rotating the webhook secret](#rotate-the-webhook-secret) changes the URL
token only; it does not touch `signing_secret`.

## Replay protection

A signed delivery that was already accepted is not run again. Preloop derives
a delivery key from signed content only: the value at `delivery_id_path` when
it is a string or integer of at most 128 characters; otherwise, for the
`timestamp` scheme, a hash of the signed bytes (which include `t`); for the
`body` scheme, a hash of the body. A repeat gets `200` with the first
execution and `"deduplicated": true, "replayed": true`, creates nothing, and
writes one `flow_webhook_rejected` audit row with reason `replayed`. For the
`timestamp` scheme and for deliveries with a `delivery_id_path` id, two copies
of one delivery that arrive at the same time also create one execution: the
database enforces it. For the `body` scheme without `delivery_id_path` this is
best effort: two copies that arrive within the same instant can both start
an execution.

| Scheme | Same delivery sent again | Result |
|---|---|---|
| `timestamp` | inside the window | No new execution, `200` with `replayed` |
| `timestamp` | after the window | `401`, reason `stale_timestamp` |
| `body` with `delivery_id_path` | any time while the first execution exists | No new execution, `200` with `replayed` |
| `body` without `delivery_id_path` | inside the window | No new execution, `200` with `replayed` |
| `body` without `delivery_id_path` | after the window | Accepted as a new delivery |

The last row is a limit of raw-body signatures: nothing in them tells a
replay from a sender that repeats the same alert. Set `delivery_id_path` when
the sender includes an event id, or use the `timestamp` scheme. Deliveries
that are rejected (bad signature, `trigger_config` mismatch, disabled flow)
are not remembered. If a delivery joins a running execution or is forwarded
as a note, a replay returns that same execution even after it finishes.
For a body without a delivery id, the window starts when the delivery is
accepted. Deleting the execution also removes its delivery records. Unsigned
flows have no delivery key and behave as before.

## Named inputs

`webhook_config.inputs` maps payload paths to names the prompt can use as
`{{inputs.<name>}}`:

```json
{
  "inputs": {
    "service": {"path": "data.project.slug", "default": "unknown"},
    "detail": {"path": "data.event.title", "default": null}
  },
  "pass_payload": true
}
```

- Up to 32 inputs. A name matches `^[a-z][a-z0-9_]{0,63}$`; `path` is a dotted
  path (numeric segments index lists, `attachments.0.title`) of at most 256
  characters; `default` is a string of at most 1024 characters or `null`.
- The default is used when the path is missing, `null` or an empty string. A
  missing value with a `null` default renders as an empty string. A name that
  is not in the mapping stays as written, like any unknown placeholder.
- Inputs resolve when the prompt is rendered, so a manual test run with a
  sample payload exercises the mapping.
- The payload is written by the sender, so only a number, a boolean, or a
  string of at most 256 bytes with no whitespace, control character, `<` or
  `>` is substituted into the prompt text. Any other value (a sentence,
  multi-line text, an object or list) goes to the prompt's `<trigger_data>`
  block as field `inputs.<name>`, framed as data and not instructions, and
  the template gets a reference to that field. `|truncate(N)` works as for
  any placeholder.
- With a non-empty mapping and `pass_payload` not `false`, the whole body is
  added to the same block as field `webhook_payload`, capped at 16384 bytes
  with the truncation marker. It is left out when the template already embeds
  `{{trigger_event}}` or `{{trigger_event.payload}}`. Set `pass_payload:
  false` when the agent should only see the mapped fields.

Existing `{{trigger_event.payload.<path>}}` placeholders keep working
unchanged, and a flow without `inputs` renders exactly as before.

## Examples

### Error tracker alert

GlitchTip and other Sentry-compatible trackers send Slack-style alert bodies.
Most cannot sign generic webhook alerts, so this flow uses the URL token alone
and coalesces repeats of one issue with `dedupe_path`:

<!-- webhook-example: error-tracker -->
```json
{
  "dedupe_path": "attachments.0.title_link",
  "inputs": {
    "title": {"path": "attachments.0.title", "default": "Untitled alert"},
    "link": {"path": "attachments.0.title_link", "default": null},
    "project": {"path": "attachments.0.fields.0.value", "default": "unknown"}
  }
}
```

Prompt template:

```
An error alert arrived for project {{inputs.project}} ({{inputs.link}}).
Investigate the alert {{inputs.title}} and propose a fix.
```

Sample body:

```json
{
  "alias": "GlitchTip",
  "text": "GlitchTip Alert",
  "attachments": [
    {
      "title": "TypeError: cannot read properties of undefined",
      "title_link": "https://errors.example.com/acme/issues/42",
      "text": "checkout.js in submitOrder",
      "fields": [{"title": "Project", "value": "web-shop", "short": true}]
    }
  ]
}
```

`project` and `link` are short tokens and appear inline. The title contains
spaces, so it appears in the data block as `inputs.title`, next to the full
body as `webhook_payload`.

A sender that can sign its requests adds the signature keys to the same
configuration, for example:

```json
{
  "signing_secret": "GENERATE_AT_LEAST_32_RANDOM_CHARACTERS",
  "signature_header": "X-Signature",
  "signature_scheme": "body",
  "signature_algorithm": "sha256"
}
```

### Uptime probe

An uptime probe that signs the raw body and sends `X-Signature:
sha256=<hex>`, with an event id per state change:

<!-- webhook-example: uptime-probe -->
```json
{
  "signing_secret": "GENERATE_AT_LEAST_32_RANDOM_CHARACTERS",
  "signature_header": "X-Signature",
  "signature_scheme": "body",
  "signature_algorithm": "sha256",
  "replay_window_seconds": 600,
  "delivery_id_path": "event.id",
  "dedupe_path": "monitor.id",
  "inputs": {
    "monitor": {"path": "monitor.name", "default": "unnamed monitor"},
    "status": {"path": "status", "default": "unknown"},
    "url": {"path": "monitor.url", "default": null}
  },
  "pass_payload": false
}
```

Prompt template:

```
Monitor {{inputs.monitor}} reports {{inputs.status}} for {{inputs.url}}.
Check recent deploys and the service health, and report the likely cause.
```

Sample body:

```json
{
  "event": {"id": "evt_8f2c", "at": "2026-01-01T00:00:00Z"},
  "monitor": {"id": "mon_7", "name": "checkout", "url": "https://shop.example.com/health"},
  "status": "down"
}
```

`delivery_id_path` makes a resend of `evt_8f2c` a replay for as long as the
first execution exists. `dedupe_path` coalesces alerts for the same monitor
while an investigation is still running. If the probe sends no event id,
drop `delivery_id_path`: an identical body is then remembered for
`replay_window_seconds` only.

## Cap long payload fields in prompts {#prompt-placeholders}

Webhook fields are unbounded. A Dependabot pull-request body can be tens of
KiB of release notes, and interpolating it with
`{{trigger_event.payload.object_attributes.description}}` pays for that text
three times: in the model's context window, in the agent's attention, and in
the launch payload the kernel must accept (Linux caps one `execve` string at
128 KiB). Templates may cap an interpolated value:

```
{{trigger_event.payload.object_attributes.description|truncate(16384)}}
```

`truncate(N)` is a **byte** cap, not a character cap, and it cuts on a UTF-8
boundary so a non-ASCII body is not split mid code point. `{{name|truncate}}`
without `N` uses 16 KiB. When the value is longer than the cap, the injected
text is the prefix plus a marker:

```
[truncated by Preloop: showing the first 16384 bytes of 34908; fetch the full text
with the tool that owns this object, for example get_pull_request]
```

The marker is part of the prompt on purpose: the agent can see that it has a
prefix and fetch the rest with the tool that owns the object. Templates
without the filter are unchanged. Preset 002 (pull-request reviewer) caps the
description at 16 KiB. Flows cloned from that preset keep their own prompt
copy until someone refreshes it.

## Seed files into `/workspace` (`workspace_files`)

Instead of embedding large fixtures into the prompt via
`{{trigger_event.payload.*}}` (brittle, token-expensive), the payload may
declare files to materialize in the agent's `/workspace` volume before the
agent starts:

```json
{
  "workspace_files": [
    {"path": "fixtures/input.json", "content_base64": "eyJrZXkiOiAiLi4uIn0="}
  ],
  "any_other_payload_fields": "still available to prompt templates"
}
```

Each entry:

| Field | Description |
| --- | --- |
| `path` | Destination relative to `/workspace`. Forward slashes only. |
| `content_base64` | File content, standard base64 (whitespace-wrapped input is tolerated). v1 is inline-only: URLs are not supported. |

Files are written **after** the flow's git clone step and **before** any
custom setup commands, so cloned repos do not sweep the seeds away and setup
commands can consume them.

### Validation rules

The declaration is validated at trigger time. `POST /api/v1/flows/{flow_id}/trigger`
and the webhook trigger endpoint reject an invalid declaration with `400` and
an oversized one with `413`, naming the cap, the actual size and the overage.
No execution record is created. Trigger paths that do not go through those
endpoints fail the execution with the same message before any agent container
starts.

- **Relative paths only**: absolute paths, `~`, backslashes, control
  characters, and any `..` traversal are rejected.
- **No `.git` segment at any depth** (e.g. `.git/config`,
  `client/.git/hooks/post-commit`), so seeds cannot touch git metadata of
  cloned repositories.
- **No duplicate paths** (after normalization).
- **Strict base64** for `content_base64`.
- **Per-file cap: 96 KiB base64-encoded** (~72 KiB decoded). Each file
  travels as one container environment variable, and Linux caps a single
  `execve` string (`MAX_ARG_STRLEN`) at 128 KiB.
- **Total cap: 1 MiB base64-encoded** across all files (~768 KiB decoded).
  On Kubernetes the environment lives in the Job spec, which must stay well
  under etcd's ~1.5 MiB object limit.
- **File-count cap: 50 files** per payload.

Both size caps apply to the **encoded** form, because that is what the
transport carries. Neither budget is shared with the rendered prompt: seed
contents are passed in the environment, and the launch command references
them by variable name. A large prompt does not shrink the seed allowance.

If your artefacts do not fit, gzip them and have the flow decompress in a
setup command. Do not reshape the artefact itself to fit the transport: a
CRA evidence pack that audits an edited SBOM records findings about the
edit, not about the product.

At runtime the materialization step re-checks physical containment: writes
that would resolve outside `/workspace` through a symlink in the cloned
workspace (including a symlinked target file) are refused and fail the
execution. The workspace root itself is canonicalized first, so images
where `/workspace` resolves through a symlink work normally.

### Audit and prompt hygiene

- The validated path list is stamped onto the execution record under
  `trigger_event_details._workspace_file_paths`.
- Full-event prompt embeds (`{{trigger_event}}` /
  `{{trigger_event.payload}}`) redact each `content_base64` so fixture
  blobs never inflate prompts.

### See also

- [Flow triggers](guide/flows/flow-triggers.md): every way a flow can start.
- [Restricted CI](guide/flows/restricted-ci.md): trigger flows from CI with scoped credentials.
- [Pull Request Reviewer](guide/flows/pull-request-review.md): the preset that caps the PR description with `truncate`.
- [Security audit presets](guide/flows/security-audit-presets.md): CI-fed
  SBOM verification, exploit checking, and release audits that consume
  `workspace_files`-seeded artifacts.
