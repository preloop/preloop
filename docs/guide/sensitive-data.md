# Sensitive-data handling

Editions: Preloop, Preloop Cloud, Preloop Enterprise. Detection and the policy configuration ship
in open-source Preloop. Audit views, chain exports and other extension-backed stores are
available when those services are installed.

Use **Policies → Sensitive data** to select detectors, configure actions and
reference-only tool scopes, and test synthetic text before applying the policy.
The same configuration can be managed as policy YAML. This guide explains what
is detected, what leaves the process, and what each store retains.

## Detection and its limits

Detection is best effort, not a compliance guarantee. A match is evidence that
a configured pattern was found, not proof of a person's identity or that the
value is real. A missing match does not prove that a payload is safe.

| Type | Detects | Known limits |
| --- | --- | --- |
| `email` | Mailbox-shaped addresses | Unusual spellings and obfuscation can evade it. |
| `phone` | E.164 and supported US/European national formats | Country context and number-like identifiers can cause false positives. |
| `credit_card` | 13–19 digits passing Luhn | A checksum is not proof of a real account; unsupported or obfuscated forms can be missed. |
| `iban` | IBANs passing mod-97 | Does not identify the account owner or validate that the account exists. |
| `ip_address` | Parseable IPv4/IPv6 addresses | A detected address is not necessarily personal data. |
| `date_of_birth` | A date near a birth keyword, such as DOB or Geburtsdatum | Unlabelled dates and unfamiliar languages may be missed. |
| `national_id` | US SSN shape, DE tax-ID check, UK NINO, FR NIR check, keyword-anchored NL BSN check | Only supported locales/formats; US shape matching has no checksum. Narrow `locales` when appropriate. |
| `medical_record_number` | Identifier following MRN, patient-ID or supported record keywords | Unlabelled identifiers are missed; configure `medical_record_number_pattern` for your format. |
| `person_name` | Honorific- or label-anchored names | Low recall by design: arbitrary names in prose are not reliably detected. |

Percent-encoded text, as in links and form bodies, is also checked decoded:
`anna.test%40example.com` is an email address and
`card=4111%201111%201111%201111` a card number. The match is replaced where it
stands and the rest of the link is kept. Up to three layers of encoding are
read, and a `+` counts as a space in the values of a query string. Other
encodings, such as Base64, HTML entities or a `+` for a space outside a query
string, are not decoded. A literal `%` followed by two hex digits is read as an
escape, so a value right after it can be missed: `5%2125551234` reads as
`5!25551234`, which is not a phone number.

Custom patterns and whole-word keyword lists belong in
`sensitive_data.detectors`. Pattern and timeout limits are documented in
[Model content policies](model-content-policies.md#sensitive-data-types).
Tool scans examine string and numeric leaves, and result text/structured
content. Value-level structured redaction rewrites **string values only**;
object keys and non-string values remain. Keep identifiers as strings and test
the exact representation your tools use. Redaction is not an OCR or binary-file
scrubber.

### Classifier detector

The detectors above match shapes. A **classifier** asks a model that runs on
hardware you control whether text is sensitive under a policy and examples
you write, and returns a verdict, a category and a confidence. Classifiers are
declared under `sensitive_data.detectors.classifiers` and referenced from a
rule with `classifiers: [<name>]`.

On `model.request` verdicts are enforced: each request is split into segments
(system prompt, each user message, each tool result; never assistant text),
only segments no cache knows are classified, and verdicts are cached by a
keyed digest that holds no text. Hits store a synthesised excerpt such as
`classifier program_secrets: program_name (0.93), tool result, segment 3 of 5`,
never scanned text, and approvals apply per segment and runtime session. Any
failure (timeout, runner offline, invalid reply, flag off) is "classifier
unavailable" and follows `on_detector_timeout` (deny by default). On
`tool.args` the arguments are judged before the call, on `tool.result` the
result before the agent sees it. `action: redact` with `redact_upstream: true`
replaces each flagged segment (a message on `model.request`, the whole result
on `tool.result`) with `[REDACTED:<category>]`, keeping message structure and
tool-call pairing. Limits: 10 classifiers per account, policy text up to 4,000
characters, 20 examples of up to 1,000 characters, 16 categories, one
classifier per rule, `redact` only with `redact_upstream` and not on
`tool.args`, no `model.response`. The Sensitive data page lists classifiers
with their status and can test one against sample text.

The classifier's model must be local (runner-registered, local provider,
allowed private endpoint, or `meta_data.local_inference: true`); apply,
validate and upload reject anything else. "Before it leaves the team" holds
only when the Preloop gateway itself runs inside your network: on Preloop
Cloud a runner-local classifier keeps text away from the model provider, but
the prompt has already reached the Cloud gateway. Configuration, the
evaluation route and the hardware table are in
[Classifier detector with a local model](policies/local-classifier.md).

#### Local model setup for classifiers

Use an instruction model and serve it with an OpenAI-compatible server
(llama.cpp `llama-server`, vLLM, LM Studio, Ollama). Thinking models (Qwen 3
and later, DeepSeek R1 distills, gpt-oss) need their reasoning phase off for
classification:

- Every classifier call sends `chat_template_kwargs: {"enable_thinking":
  false}`, on runner models and on private endpoints routed as
  OpenAI-compatible (`openai/`, `hosted_vllm/`, `lm_studio/`, `llamafile/`).
  llama.cpp, vLLM and SGLang pass it to the chat template; Qwen-style
  templates honour it. Your other `chat_template_kwargs` on the model row are
  kept; `enable_thinking` is always false for the classifier.
- If the server or template ignores the switch, turn thinking off on the
  server, for example `llama-server --reasoning-budget 0`, or pick a model
  without a thinking mode.
- A reply that starts with a `<think>...</think>` block is accepted; the block
  is dropped before the verdict is read.

With thinking on, llama.cpp puts the whole reply in `reasoning_content` and
leaves `content` empty. The classifier then reports the distinct reason
`empty_reply` (in `preloop policy classifier eval`, the classifier test on the
Sensitive data page, and the server log) instead of a generic invalid reply,
and the rule follows `on_detector_timeout` as for any other unavailable
classifier.

#### Rule order with classifiers

Rules evaluate in order and the first terminal match wins. `model_io` rules
keep the order you write. Rules from `sensitive_data.rules` that use no
classifier (types, patterns, keyword lists) run before the first `model_io`
rule that uses a classifier, except `require_approval` holds. After the
`model_io` rules come the `sensitive_data` rules that use a classifier, then
every `sensitive_data` `require_approval` rule (with or without a classifier),
each group in the order you write. A keyword deny therefore decides before any
classifier call, and a `sensitive_data` approval hold never preempts a
classifier deny (approving the hold would let the content through).

## Actions and upstream behavior

| Configuration | Effect |
| --- | --- |
| `action: notify` (detect only) | Records a notice when the notice/audit services are available and continues. It does not redact or block. |
| `action: redact` | Replaces detected spans in stored string values with `[REDACTED:<type>]`. Default: original upstream, redacted at rest. |
| `action: deny` (block) | Refuses tool arguments before forwarding; a result rule replaces the result after the tool has already run. Model-request rules block before the provider call. |
| `action: require_approval` | Pauses arguments/results or model content for a configured human workflow/account default; fails closed without a usable route. |

A tool that fails is covered too: `tool.result` rules and tool result rules
read the error it returned or raised before the agent sees it. Preloop's own
refusals, such as a policy denial, are not tool output and pass unchanged.

`redact_upstream: true` additionally rewrites arguments sent to a tool, a tool
result returned to the agent, or a model request sent to the provider. It can
break a tool that needs the original identifier: an email tool cannot send a
message without the address. It is not supported for model responses; those can
be redacted at rest. Blocking a result cannot undo effects of the tool that
already ran.

In the console, choose **Redact** for a data type and then where values are
hidden: **In records only**, or **In records and live calls**. The second choice
writes `redact_upstream: true`. The rule form in the new console offers the same
choice for the action **Hide values**. The choice covers every direction the rule
checks. To hide values from the agent but not from the tool, use two rules with
different directions.

**Example of sending mail with a hidden address.** On **Sensitive data**,
select email addresses, live redaction and tool results. Select **Use
reversible placeholders** and enter the server, tool and argument paths.
The same option in a policy file or the policy API is `restore_to`. Omit it
for ordinary, irreversible redaction.

For an account with the `records` server and the `send-email` tool, this rule hides
email addresses across tools and allows delivery only in the `to` and `cc` lists.
[Download the example](examples/sensitive-data/private-delivery.yaml).

```yaml
version: "1.0"
metadata:
  name: Private delivery
sensitive_data:
  placeholder_ttl_seconds: 7200
  rules:
    - id: private-delivery
      "on": [tool.result, tool.args, model.request, model.response]
      types: [email]
      action: redact
      redact_upstream: true
      restore_to:
        - server: records
          tool: send-email
          arguments: ["to[]", "cc[]"]
```

A lookup returns `{"email":"[email_…]"}` to the agent. The suffix is random.
The agent copies the whole placeholder into `{"to":["[email_…]"]}`. After
policy checks and any required approval, the tool gets the address. The same
placeholder in `body` or a note stays visible as text. A literal address
supplied by the agent still gets redacted. Model response redaction applies
to stored copies only.

- Use the exact server and exposed tool names and comma-separated paths in
  the form. Grant `to` for one string, `to[]` for an array of strings and
  `recipients[].email` for addresses inside an array of objects. Each
  placeholder must occupy a whole string. The grant applies only to that path.
- A declared `email`, `phone` or `tel` format identifies the value.
  `cc`, `bcc`, `replyTo` and `reply_to` accept email only. `to`, `recipient`
  and `recipients` accept email unless the schema specifies a phone format.
  Range endpoints such as `dateRange.to` cannot receive a placeholder.
  Whole words also work, as in `contactEmail`, `participant_emails[]`,
  `email_ccs[]` or `primaryPhone`. Conflicting formats are refused.
- Nullable strings and lists work. If the tool declares a recipient property
  but omits its type, the exact grant supplies the shape. Only whole string
  values can be restored. An undeclared key in a free-form object cannot
  receive an original. Free text such as `emailBody` and `subject` stays masked.
- Validate the policy or review it before saving to see unusable paths and
  suggested alternatives. If the tool list is unavailable, scan the server
  and validate again. The gateway checks the schema again on the call.
  REST services support only request body paths such as `body.email` or
  `body[]` for formatted strings. Builtins, URL parameters and headers
  cannot receive originals.
- Only `email` and `phone` have supported destination types. Other detectors
  keep irreversible redaction. Classifiers describe segments and cannot
  issue handles. Use an explicit type list. An error result or a
  reference-only lookup cannot issue a handle.
- The default lifetime is one hour from first issue. Set
  `sensitive_data.placeholder_ttl_seconds` to an integer from 1 to 86400.
  The example allows two hours. Repeated lookups reuse the handle across
  gateway processes and restarts without resetting the clock. Each scope
  can hold 8,192 mappings and each account 32,768. New values get ordinary
  redaction at either limit or if the store is unavailable.
- The account and authenticated caller must match. A known runtime session
  or flow execution further narrows access. Otherwise a plain API key or
  managed agent credential has its own scope. OAuth binds the member and
  client to one sign-in across token refreshes. Two conversations using
  the same sign-in share a scope because the gateway has no trustworthy
  conversation identifier. Each handle contains 128 random bits, so another
  conversation cannot feasibly guess it. A copied handle can be reused
  within that scope, subject to all the same checks. Use separate sign-ins
  or credentials for isolation. A client-supplied header proves nothing.
  Unidentified callers get ordinary redaction.
- All live rules covering a result must agree on delivery. Independent
  lookups can grant more destinations for that value. The gateway checks
  the issuing rules and destination again before sending. Editing a
  description or a rule for another tool leaves delivery intact. A change
  affecting the lookup, detector settings or an in-flight destination can
  require another lookup. A removed destination, unknown handle or expired
  mapping is refused.
- A pending approval reserves the mapping for that call until the approval
  deadline. Other calls still lose access at the original expiry. Revoking
  the credential or sign-in invalidates delivery, even with approval.
- The gateway checks the real value against sensitive data and access rules.
  Review shows the type and destination. The placeholder stays in the
  approval and the original cannot be revealed from it. An injected prompt
  can still request delivery to an allowed tool. Restrict its permissions
  and require approval for sensitive sends. The receiving service can
  retain what it receives.

Preloop encrypts these temporary values with the credential encryption
key. They never enter search or exports. The approval cleanup job deletes
expired mappings. Backups can contain short-lived ciphertext until those
backups age out. Record retention and legal holds cover the redacted
records and do not extend the mappings.

The rule key `on` works with and without quotes in policy YAML.

Tool rules use `scope.tools` (client-visible names), `scope.servers` (MCP server
names; builtins use `preloop-mcp`) and `scope.agents` (managed agent IDs). Model
targets honor agent scope, not tool/server scopes. An empty scope covers every
call for its targets. Detectors run only when a rule is in scope.

Choose **All tools except** to hide addresses by default and let one tool
receive the original address. Search for the tool or its server, check the
server name, then select the tool. Remove a selection with its × button.

[Download the example](examples/sensitive-data/tool-exceptions.yaml).

```yaml
version: "1.0"
metadata:
  name: Tool exceptions
sensitive_data:
  rules:
    - id: hide-addresses
      "on": [tool.args, tool.result]
      action: redact
      redact_upstream: true
      types: [email]
      scope:
        exclude_tools:
          - server: mail
            tool: send-email
```

This skips the rule for both live and stored content on that exact route.
A new tool or a tool called `send-email` on another server stays covered.
To exempt an entire server, add `exclude_servers: [archive]` under `scope`.
This includes future tools on that server. Use exact, case-sensitive names.
Check validation warnings for unavailable routes before applying.

The same exceptions work in `reference_only` entries. Nonempty inclusion
lists must all match. An exception wins over any inclusion in the same rule.
Other rules still apply. Tool exceptions never exempt model prompts or replies.
Older clients can keep sending the original scope fields. Use an updated
server to enforce exceptions.

`preloop policy apply` rejects a tool rule or `reference_only` entry whose
`scope.servers` names a server that is neither under `mcp_servers` in the file
nor configured in or shared with the account. Such a rule would match no call.

Each rule has `detector_timeout_ms` (default 500) and
`on_detector_timeout` (default `deny`). A timeout normally fails closed;
notify-only rules are skipped. Setting the timeout mode to `allow` permits that
rule to be skipped, so review it deliberately.

Application logs at INFO and above contain operational metadata such as
identifiers, argument key names, sizes, status codes, and exception classes;
they do not contain tool argument or result values, model content, approval
comments, header values, or tokens. Rule evaluation details are logged at DEBUG
using rule metadata and sorted argument keys. This is independent of sensitive-data
redaction and reference-only settings; audit storage follows the policies below.

## What is stored

The following applies to **new records** covered by the configured scope.
Installing a rule does not rewrite historical rows on its own; an account
admin applies it to stored rows explicitly (see
[Apply rules to stored rows](#apply-rules-to-stored-rows)). Nothing here
erases external copies. Ordinary capture settings and retention still
determine whether a store has a record at all.

| Store/surface | Redaction mode | Reference-only tool mode |
| --- | --- | --- |
| Tool-call audit and policy-decision rows | Scoped matches are redacted before storage/sealing; decision, types and counts remain. | Arguments/results become reference records. Tool/server/principal, rule, decision, kept values, fingerprints, sizes and timing remain. |
| Approval requests | Stored string matches are redacted. | Approver sees the reference by default; the explicit temporary-original mode below is the exception. |
| Runtime activity summaries and tool-call search index | Scoped stored tool content is redacted before summaries/indexing. | Indexed tool content is the reference, not the omitted arguments/result. Kept values can still be searchable. |
| Model usage/request/response capture | Model-target redact rules apply to captured content. Tokens, duration, status and cost remain. | Tool reference scopes do not remove independent model text. Configure model-target rules separately. |
| Notification delivery | Notices describe matching rules/types, without raw detected previews. | Original approval arguments do not enter emails, webhooks or push payloads. |
| OpenTelemetry | Raw prompts, completions and tool arguments are never span attributes. IDs, model/provider, status, token counts, duration and cost remain. | The same metadata-only span contract applies. |
| Agent files, evidence archives, native checkpoints and upstream/provider logs | Tool/model record redaction is not a general file or external-log scrubber. | A tool reference rule does not erase copies an agent or upstream stored independently. Apply separate artifact/retention controls. |

Original values still exist in memory for execution and, by default, go to the
upstream tool/provider. Reference-only means the scoped **tool record** omits its
payload, not that no system can ever retain it. Timing, byte sizes, key names,
identity, token counts and cost can still reveal activity. Retention/legal hold
keeps or expires the remaining records; it cannot recover omitted payloads.

## Reference-only records and verification

Each `sensitive_data.reference_only` entry must select a tool, server or agent
or specify at least one exception. An empty scope is refused. Use
`keep_fields` to choose the minimum metadata to retain.

- `$.consent_id` reads an argument; `$result.consent_id` reads a structured
  result or its first JSON text block.
- Dotted fields, `[n]` and `[*]` are supported; arbitrary JSONPath filters are
  not. A missing path keeps nothing.
- Kept values go through scoped redact rules too. Keeping a whole object can
  keep more data than intended; prefer individual IDs.

Records include `args_hmac`, `result_hmac` and `salt_id`. Despite the legacy
field names, **new fingerprints use scrypt** with an encrypted per-account
secret salt over canonical payload data. Older HMAC-SHA256 fingerprints remain
verifiable. Salt rotation retains older salts so existing records still verify;
exports include salt IDs, never the secret salts.

`POST /api/v1/policies/sensitive-data/hash-check` accepts `payload`, `args_hmac`
and optional `salt_id`; it requires `manage_policies`, checks only the caller's
account salts, and does not store/log the candidate. When checking a result,
pass the record's **`result_hmac` value in the `args_hmac` request field**.
The request has no `result_hmac` field. Equality verification does not
reconstruct the omitted payload.

For example, replace the synthetic fingerprint below with the stored
`result_hmac` value (and add the record's `salt_id` if available):

```json
{
  "payload": {"consent_id": "consent-example"},
  "args_hmac": "0000000000000000000000000000000000000000000000000000000000000000"
}
```

Sensitive-data holds default to `approver_view: original_until_decided`.
Approvers can review the held content in the authenticated console while the
request is pending. The original stays encrypted on the approval and is
deleted in the decision transaction. Notification channels receive redacted
metadata. Set `approver_view: redacted` to show metadata only. A classifier-bound
hold inherits the classifier setting unless the rule overrides it.

Protected tool calls and results wait on the original call, including with
a route configured for asynchronous replay. Keeping the caller waiting
lets it continue with the exact payload once approved. If the caller
disconnects, another call is needed and the policy is evaluated again.

Reference-only rules continue to show only the reference by default. Set
`approver_view: original_until_decided` on a reference-only rule to show the
original while pending. Reference-only asynchronous replay cannot reconstruct
omitted arguments after the original is removed. An in-process wait retains
the original in memory.

Redaction/reference conversion happens **before** an audit row is sealed into
its hash chain. Do not edit sealed records by hand; use
[Apply rules to stored rows](#apply-rules-to-stored-rows), which keeps the
chain verifiable. The audit/evidence services expose
signed chain checkpoints and period exports. Verify independently:

```bash
preloop audit verify --start-seq 1000 --end-seq 2000 --json
preloop evidence verify export.tar.gz --public-key ./account-key.pub
```

The first command recomputes the chain locally from the server's segment; the
second verifies a downloaded archive offline. Neither recovers omitted payloads
or proves detector completeness. See
[Evidence storage and signed records](flows/evidence-storage.md#tamper-evident-audit-trail)
for checkpoint retention, key trust and offline verification.

## Example 1: a synthetic patient-data app

The server `records-example` exposes `read_patient_record`. It reads only after
your application verifies consent. The policy keeps argument/result
`consent_id`, omits other record payloads from tool stores, redacts labelled
birth dates/MRNs in other scoped logs, and blocks national IDs in model prompts.
Record results containing those identifiers require `record-review` approval.
This policy is not a replacement for application-level consent checks.

Use synthetic text such as `DOB: 1990-02-03; MRN: EX-1042` in **Test it**.
Use a synthetic consent such as `consent-example-001` as a kept field. This
example contains no real patient record or national identifier.

[Download the complete policy](examples/sensitive-data/patient-records.yaml).

```yaml
version: "1.0"
metadata:
  name: Synthetic patient-record handling
  description: Reference-only record tools and redacted storage copies
approval_routes:
  - name: record-review
    timeout_seconds: 300
sensitive_data:
  detectors:
    types: [date_of_birth, medical_record_number, national_id]
    locales: [us, de, uk, fr, nl]
  rules:
    - id: redact-record-identifiers
      "on": [tool.args, tool.result, model.request, model.response]
      types: [date_of_birth, medical_record_number]
      action: redact
      redact_upstream: false
    - id: block-national-ids-in-prompts
      "on": [model.request]
      types: [national_id]
      action: deny
    - id: review-record-release
      "on": [tool.result]
      scope:
        tools: [read_patient_record]
        servers: [records-example]
      types: [date_of_birth, medical_record_number]
      action: require_approval
      approval_route: record-review
  reference_only:
    - id: record-tool-references
      scope:
        tools: [read_patient_record]
        servers: [records-example]
      keep_fields: ["$.consent_id", "$result.consent_id"]
      approver_view: redacted
```

![Sensitive data console with the synthetic patient policy](../assets/screenshots/sensitive-data/patient-records.png)

The redaction rule keeps the original upstream (`redact_upstream: false`). If
sending even a birth date or MRN upstream is unacceptable, either block it
before forwarding or enable upstream redaction and test the tool's behavior.
Reference-only result/argument retention still omits everything except the
explicit kept fields, regardless of redaction's string-value limitations.

## Example 2: synthetic payment data

The server `payments-example` exposes `submit_payment`. Card-number matches in
tool inputs and model prompts block before forwarding; IBAN matches are redacted
in stored content. Only `payment_id` survives in the scoped payment tool's
reference record. Unrelated model text remains governed by the separate model
rules.

Use the public test card `4111 1111 1111 1111` and the synthetic/example IBAN
`DE89 3704 0044 0532 0130 00` only in a local test. Checksums are format tests,
not evidence of a usable account. Use `payment-example-001` as the kept ID.

[Download the complete policy](examples/sensitive-data/payments.yaml).

```yaml
version: "1.0"
metadata:
  name: Synthetic payment-data handling
  description: Block card numbers, redact IBANs and retain payment references
sensitive_data:
  detectors:
    types: [credit_card, iban]
  rules:
    - id: block-card-inputs
      "on": [tool.args, model.request]
      types: [credit_card]
      action: deny
    - id: redact-bank-accounts
      "on": [tool.args, tool.result, model.request, model.response]
      types: [iban]
      action: redact
      redact_upstream: false
  reference_only:
    - id: payment-tool-references
      scope:
        tools: [submit_payment]
        servers: [payments-example]
      keep_fields: ["$.payment_id", "$result.payment_id"]
      approver_view: redacted
```

![Sensitive data console with the synthetic payment policy](../assets/screenshots/sensitive-data/payments.png)

## Apply rules to stored rows

Rules run when a row is written. When you install or tighten a redact rule or
a `reference_only` rule, rows written earlier still hold what was stored
then. To apply the current rules to them, an account admin runs:

```bash
preloop policy apply-stored                       # dry run: counts only
preloop policy apply-stored --since 2026-10-01T00:00:00Z --store audit_log
preloop policy apply-stored --apply               # rewrite; cannot be undone
```

or `POST /api/v1/policies/sensitive-data/apply-to-stored` with
`{"dry_run": false}`. On a server host,
`python -m preloop.services.sensitive_data.stored_rows --account-id <id>
[--apply]` does the same and prints a JSON report.

What it covers:

| Store | Fields | Rules applied |
| --- | --- | --- |
| Audit rows (`tool_call`, `policy_*`, approval execution and other rows with tool content) | `details.tool_args` (as `tool.args`), `details.result_preview` (as `tool.result`) | Redact and reference-only rules for the row's tool and agent |
| Approval requests (decided, expired or cancelled) | `tool_args`, `tool_result` | Redact and reference-only rules for the tool and agent |
| Session timeline (`runtime_session_activity`) | `summary` (tool rules), `metadata` and the content of its model calls in `gateway_call_body` and `gateway_request_context` (account-wide rules) | As the timeline writer applies them |
| Session search index | chunk text | Account-wide redact rules, as the indexer applies them. A changed chunk loses its embedding and is queued to be embedded again from the redacted text. |

When a stored row records the resolved server, the same exceptions apply.
A row without a known server cannot qualify for a tool or server exception.
On those older rows a rule that names both tools and servers applies by tool name; a
rule that names only servers does not apply. Agent-scoped rules apply where
the row records the agent: an approval's managed agent, or an audit row whose
`managed_agent_id` is set or whose runtime principal is a managed agent. A
stored reference record is kept, with its fingerprints, and cut down to the
`keep_fields` the current rule still keeps. If no reference rule matches any
more (removed or narrowed), its kept values stay, but current redact rules
still run over them.

How it behaves:

- **Dry run by default.** The dry run walks the same rows and reports what
  would change: rows scanned, rows to change, reference records, counts per
  detected type and the rule ids. It writes nothing.
- **Batched and resumable.** Each batch (default 200 rows) is its own
  transaction. The API runs at most `max_batches` per request and returns a
  cursor and a `done` flag per store. A store that has not started yet has
  no cursor and `done: false`; send it again without a cursor. The CLI
  repeats the request for the stores that are not done until all are, and
  exits non-zero if it stops first.
  A failed batch rolls back on its own and the response names the store and
  the error type. Run it again to finish.
- **Idempotent.** It applies the current rules to the current content.
  Content that is already redacted or already a reference does not change,
  so a second run changes nothing and records nothing.
- **Recorded.** Each batch that changes rows appends one `redaction_applied`
  audit row with the store, rule ids, counts per type, the actor and the
  window. It never holds the removed values.
- **Legal holds and pending approvals are skipped.** Rows of a held runtime
  session, execution or approval are counted as `skipped_legal_hold` and not
  touched. A system prompt or tool list that a held call shares with other
  calls is copied: the held call keeps the original, the others get the
  redacted copy. Pending approvals are counted as `skipped_pending`, because an
  approver is still deciding on what they show.

### The audit chain after a rewrite

A sealed audit row's hash covers its `details`, and the next row's
`prev_hash` commits to that hash, so the rewrite does not touch `row_hash` or
`prev_hash`. Instead the row records `redacted_row_hash` (the same hash
computed over its new content) and `redaction_event_id`, and the
`redaction_applied` row lists the row id, sequence, original hash and
redacted hash. `preloop audit verify` and the server verifier accept a row
whose content no longer matches `row_hash` only when it matches
`redacted_row_hash` and that event lists it with that hash. Any other edit
is still reported as a break, and so is a row whose event is not sealed or
no longer hashes to its own `row_hash`, or lists a different original hash.
Signed checkpoints keep verifying, because they anchor `row_hash`. The pass
seals its event as soon as the batch commits, so a rewritten row is
anchored at once; if that seal fails, the row reads as unanchored until the
next sealer pass.

The rewrite removes the values from these stores. It cannot reach exports
already downloaded, provider logs or other copies outside Preloop.

## Apply and inspect

1. Open **Policies → Sensitive data**, select your types/actions/scopes and
   review **Generated YAML**. The screenshots use local synthetic fixtures.
2. Use **Test it** with synthetic data and verify found types and stored preview.
3. Validate/diff before applying the complete policy. Tool/server names must
   match your configured account; bind real approval routes where used.
4. Inspect new tool/model/approval records and the kept metadata. Re-test field
   formats, locale choices and downstream compatibility when a tool changes.

For model-only conditions and detector bindings, continue with
[Model content policies](model-content-policies.md). For approval execution
modes, see [Async approvals](approvals/async-approvals.md). For exported
metadata, see [OTLP privacy](observability-otlp.md#privacy).
