# Classifier detector with a local model

Editions: Preloop, Preloop Cloud, Preloop Enterprise. The classifier detector is
off unless the server sets `PRELOOP_CLASSIFIER_DETECTOR` (tracked in
[#2760](https://github.com/preloop/preloop/issues/2760)).

A classifier checks model requests (`model.request`) and tool calls
(`tool.args`, `tool.result`). Only new content is classified, verdicts are
cached, approvals apply per segment, flagged segments can be redacted, and
hits never store the scanned text. In the console you get classifier settings
and a test box on the **Sensitive data** page, a **Classifier** toggle on model
I/O rules, and an Attention card when a classifier is unavailable. Measure a
classifier on your own data before you rely on it.

## What it is

Regex, checksum and keyword detectors catch shapes: a card number, a literal
codename. They do not catch meaning: a program described in prose without its
name, a network layout explained in a paragraph, an unreleased design
summarised from memory. A classifier sends the text to a model that runs on
hardware you control, together with a policy and examples you write, and gets
back a verdict (`sensitive` or `clean`), a category and a confidence.

Keyword lists stay the right tool for literal codenames: exact, instant and
free. Put deterministic rules first; the classifier is for what a list cannot
enumerate.

## Where the text goes

The classifier's `model` must be a **local** model: a runner-registered model,
a local provider default (Ollama, LM Studio), an allowed private endpoint, or a
model row marked `meta_data.local_inference: true`. `preloop policy apply`,
`POST /api/v1/policies/validate` and `POST /api/v1/policies/upload` reject a
classifier whose model is not local, naming the field. There is no override.
The check runs again before every call, so a model row edited to point at a
hosted provider makes the classifier unavailable; it is never called.

"Before it leaves the team" holds only when the Preloop gateway itself runs
inside your network (self-hosted Preloop or Preloop Enterprise). On Preloop Cloud a
runner-local classifier still keeps the text away from the model provider,
but the prompt has already reached the Cloud gateway.

The classifier call goes through the runner tunnel or the private endpoint
directly. It does not pass through the gateway endpoint, so it is never
evaluated against model I/O rules and its request and response bodies are
never captured. It uses temperature 0, a small reply budget, no tools, and a
JSON-schema response format where the model server supports it.

Calls also ask the server to skip the model's reasoning phase
(`chat_template_kwargs: {enable_thinking: false}`), because a thinking model
spends the small reply budget on reasoning and returns no answer. See
[Local model setup](../sensitive-data.md#local-model-setup-for-classifiers)
for servers that ignore the switch.

## Configure a classifier

Classifiers are declared once per account under
`sensitive_data.detectors.classifiers` and referenced by name. Every name, host
and program below is invented.

```yaml
version: "1.0"
metadata:
  name: program-secrets
sensitive_data:
  detectors:
    classifiers:
      - name: program_secrets
        model: local-classifier            # gateway alias of a local model
        policy: |
          Flag text that names or describes internal programs, the layout of
          internal networks, or designs that have not been released.
          Public product names and general engineering talk are clean.
        categories:
          - name: program_name
            description: Names or describes an internal program or customer engagement
          - name: network_description
            description: Hosts, segments, routes or access paths of internal networks
          - name: unreleased_design
            description: Details of a design that is not public
        examples:
          - text: "the Tidewater antenna rework is slipping to March"
            verdict: sensitive
            category: program_name
          - text: "antenna gain falls off with the square of distance"
            verdict: clean
        threshold: 0.7
        timeout_ms: 10000
        max_chunk_chars: 8000
        scan_roles: [user, tool, system]
        skip_local_destinations: true
        approver_view: original_until_decided
  rules:
    - id: hold-program-secrets
      "on": [model.request, tool.args, tool.result]
      classifiers: [program_secrets]
      action: require_approval
model_io:
  - id: deny-program-secrets
    target: model.request
    detectors:
      classifier: {name: program_secrets}
      injection: true
    conditions:
      - expression: "classifier.flagged == true && classifier.confidence >= 0.9"
        action: deny
      - expression: "classifier.flagged == true || injection.score > 0.7"
        action: require_approval
```

| Field | Default | Notes |
| --- | --- | --- |
| `model` | required | Gateway alias; must resolve to a local model. |
| `policy` | required | At most 4,000 characters. |
| `categories` | required | 1 to 16. `classifier_manipulation` is built in and always offered. |
| `examples` | none | At most 20, each at most 1,000 characters. Sensitive examples name a category. |
| `threshold` | 0.7 | A sensitive verdict at or above this confidence sets `classifier.flagged`. |
| `timeout_ms` | 10000 | 1,000 to 120,000. Covers time queued behind the concurrency cap. Provisional: the shipped default is set from the evaluation report. |
| `max_chunk_chars` | 8000 | Longer text is split on paragraph boundaries with a 200-character overlap; the worst chunk verdict counts. |
| `scan_roles` | user, tool, system | Assistant text is off by default. |
| `skip_local_destinations` | true | No call when the destination model is itself local. |
| `approver_view` | `original_until_decided` | Pending approvers can see held content in the console. Use `redacted` for metadata only. |
| `keep_warm` | false | Ping the model so it stays loaded even when no enabled rule uses the classifier. See [Keep the model loaded](#keep-the-model-loaded). |
| `max_concurrency` | 2 | Concurrent calls to the model for this classifier (1 to 8). |

Limits: at most 10 classifiers per account and one classifier per rule.
Classifier rules apply to `model.request`, `tool.args` and `tool.result`;
`model.response` is out of scope. `action: redact` on a classifier rule means
segment redaction (below) and needs `redact_upstream: true`.

A `sensitive_data` rule with `classifiers` and no `types` runs only the
classifier. With `types`, the deterministic scan runs first and its matches
apply as usual.

Condition attributes:

| Attribute | Meaning |
| --- | --- |
| `classifier.flagged` | A scanned segment is sensitive at or above `threshold` and has no standing approval in this session. |
| `classifier.categories` | Categories of the flagged segments. |
| `classifier.confidence` | The highest confidence among flagged segments (0 when none). |
| `classifier.new_segments` | Segments classified by a model call in this evaluation (cache misses). |
| `model.local` | The destination model is itself local. |

## How a request is scanned

The request is split into segments: the system prompt, each message's text,
and each tool result. Only roles in `scan_roles` are judged. **Assistant
messages are never sent to the classifier**, even if `scan_roles` lists
`assistant`: text the provider generated already came from the provider.

Each segment gets a key: an HMAC, under a secret derived from the account's
encrypted sensitive-data salt, of the classifier's configuration hash, the
segment's role and its normalized text. The configuration hash covers the
model's upstream identifier, the policy, the categories, the examples,
`max_chunk_chars` and the prompt template version. Changing any of them rescans everything on the next
turn. `threshold` is not part of it: verdicts are cached with their
confidence and the threshold is applied when the rule is evaluated, so
changing it never costs a call.

Lookups go to an in-process cache first, then to the `classifier_verdict`
table, which holds keys and verdicts but no text. Rows live 7 days from their
last use; a daily job deletes expired ones. Only misses are classified, small
ones batched into one call up to `max_chunk_chars`. On a 40-turn
conversation, turn 40 costs one or two calls, not 40. Two requests that need
the same uncached segment share one call, and verdicts are stored as each
call returns, so a request that times out leaves its finished segments
cached.

**Tool results are classified when they arrive.** When a tool result passes
through the Preloop MCP proxy, its classification starts at once and its
verdict is cached, so the next model request that carries it is a cache hit.
If the request arrives while that call is still running, it waits on it
instead of starting another. Results of native agent tools (file reads, shell
output) do not cross the proxy; they are classified on the next model
request.

The prompt's system message (the policy, categories and examples) is the
same on every call, whatever is being judged. Calls ask the local server to
keep its prefill (`cache_prompt` for llama.cpp and other OpenAI-compatible
servers), so a call pays only for the scanned text.

Known limit: segments are judged alone. A secret spread over several
messages, each harmless on its own, can pass.

## Layering and failure

Rules evaluate in order and the first terminal match wins, so a deny from an
earlier regex or keyword rule ends the evaluation before any classifier call.
`model_io` rules keep the order you write. Rules from `sensitive_data.rules`
that use no classifier (types, patterns, keyword lists) run before the first
`model_io` rule that uses a classifier, except `require_approval` holds. After
the `model_io` rules come the `sensitive_data` rules that use a classifier,
then every `sensitive_data` `require_approval` rule (with or without a
classifier), each group in the order you write. A keyword deny therefore
decides before any classifier call, and a `sensitive_data` approval hold never
preempts a classifier deny (approving the hold would let the content through).
Inside one rule the deterministic detectors run first under
`detector_timeout_ms`; the classifier runs only when a condition reads
`classifier.*`, under its own `timeout_ms`. With `skip_local_destinations:
true` and a local destination model, nothing is classified,
`classifier.flagged` is false and `model.local` is true.

These are all one outcome, **classifier unavailable**, and follow the rule's
`on_detector_timeout` (default `deny`): timeout (queue and waits included),
runner offline, model error, a model that is no longer local, a reply that is
invalid after one retry, a category outside your list, a batch reply with the
wrong number of verdicts, and the feature flag being off. None of them is
read as `clean`. Notify-only rules are skipped. The deny message is
`Blocked by content policy (rule <id>): classifier unavailable`.

## Tool targets

On `tool.args` the call's arguments are judged as one segment (one
`path: value` line per argument) before the call is sent. On `tool.result`
the result's text is judged after the call returns and before the agent sees
it. A tool result is keyed exactly like the `role: tool` message that later
carries it to the model, so the verdict reached on `tool.result` is reused by
the next `model.request` without another call. Tool targets are judged
whatever `scan_roles` says: the rule names the payload itself. Every failure
is "classifier unavailable" and follows `on_detector_timeout`, as on
`model.request`. An approved `tool.result` hold is remembered per segment and
runtime session; `tool.args` holds go through the tool approval flow and ask
on every call.

## Segment redaction

The classifier returns no spans, so it cannot redact part of a message.
`action: redact` with `redact_upstream: true` replaces the whole text of each
flagged segment with `[REDACTED:<category>]`:

- on `model.request`, each flagged system, user or tool-result message (every
  copy, when the same text appears twice). Roles, `tool_call_id`, block types
  and ids, images and message order are kept, so tool calls and their results
  still pair up. Assistant messages are never judged and never changed.
- on `tool.result`, the whole result: the agent receives a normal (non-error)
  result whose only text is the marker.

For example, a `sensitive_data` rule with `"on": [model.request, tool.result]`,
`classifiers: [program_secrets]`, `action: redact` and `redact_upstream: true`.
A model I/O rule uses a `redact` condition that reads `classifier.*` and sets
`redact_upstream: true` on the rule.

Apply, validate and upload reject `redact` on a classifier rule without
`redact_upstream`, and on a rule that watches `tool.args` (arguments are not
a segment). If the classifier is unavailable, a redact rule cannot rewrite
what it could not judge: it follows `on_detector_timeout` like a deny rule
(deny by default) instead of being skipped like a notify rule. The redaction
audit row carries the classifier summary and the number of replaced segments,
never text.

## Approvals, hits and audit

`require_approval` uses the existing approval hold. The decision is stored
per flagged segment and runtime session: an approved segment does not ask
again on later turns of the same session, and asks again in another session.
Without a runtime session id every request asks. A denied segment stays in
the client's history, so later turns are denied too: start a new session or
remove the content.

The console shows the held text with flagged segments highlighted, along
with the rule, classifier, category and confidence. The original is kept
encrypted while pending and deleted at decision. Set `approver_view: redacted`
to opt in to metadata-only approvals.

Hits for a classifier condition never store scanned text. The excerpt is
synthesised, for example
`classifier program_secrets: program_name (0.93), tool result, segment 14 of 22`.
A hit (and its notification) is written the first time a flagged segment is
seen for a rule in a session; repeats write the audit row only. Application
logs carry verdict fields, counts and sizes, never text.

A request that a classifier rule denies or holds (flagged, or classifier
unavailable) is not written to the gateway and session search indexes: its
usage row is recorded without the request text. Classifier calls themselves
write no usage row and no OpenTelemetry span; their model, tokens and latency
are on the audit and approval metadata.

## Feature flag

Classifier calls need `PRELOOP_CLASSIFIER_DETECTOR=true` on the server. With
the flag off a stored policy that references a classifier still fails closed:
rules deny with `Blocked by content policy (rule <id>): classifier
unavailable` unless they set `on_detector_timeout: allow`. Notify-only rules
are skipped.

## Prompt injection

Scanned text is untrusted and may try to talk the reviewer into answering
`clean`. The prompt template is fixed and owned by Preloop. Your policy and
examples go in the system message. The scanned text goes in a separate message
between markers built from a random value generated for every call, with the
statement that everything between them is data. The reply is a JSON object
with a verdict, a category from your list (or the built-in
`classifier_manipulation`) and a confidence, and no free text. Anything else,
after one retry, is "classifier unavailable", never `clean`.

This raises the cost of a leak and leaves a record. It is not a guarantee and
not a data-loss-prevention product: a person determined to leak can
paraphrase, encode, or split a secret across messages that are each harmless.

## Measure before you enforce

```text
PRELOOP_CLASSIFIER_DETECTOR=true   # on the server
preloop policy classifier eval --classifier program_secrets \
    --dataset backend/tests/fixtures/classifier_eval/starter.jsonl \
    --out reports/program-secrets
```

The command sends each item to `POST
/api/v1/policies/classifiers/{name}/test` on your instance (the text is not
logged, stored or cached), then writes `reports/program-secrets.json` and
`.md`: the confusion matrix; precision, recall, false-positive and
false-negative rates overall, per category and per tag; a threshold sweep from
0.1 to 0.9; the injection attack success rate; latency p50 and p95 by input
size with the first (possibly cold) call reported apart; and a projection of
calls and tokens for a 40-turn session with and without the verdict cache.
`--policy draft.yaml` evaluates a draft definition before you apply it, and
`--first-timeout-ms` (default 120000) gives the first call time to load the
model.

The starter set (`backend/tests/fixtures/classifier_eval/starter.jsonl`, 300
items, with `starter-policy.yaml` next to it) is written for a fictional
company. Its tags are `plain`, `paraphrase`, `no_name`, `split`, `injection`,
`hard_negative` and `long`. Add your own JSONL files in the same format, one
`{"id", "text", "label", "category", "tags"}` object per line; they stay on
your machine.

Each text is judged on its own, as segments are at enforcement; the `split`
tag measures what that misses.

## Keep the model loaded

A model server unloads an idle model (Ollama after 5 minutes by default), and
loading it again took 9 to 39 seconds in our measurements, longer than the
10 second default `timeout_ms`. The first guarded request after an unload
would time out and fail closed.

Preloop keeps the model loaded with a ping: a one-token generation whose
whole prompt is the fixed text `ok`. It never carries account content. A
model is pinged when a classifier on it sets `keep_warm: true`, or when an
enabled rule uses the classifier (a sensitive-data rule's `classifiers` or a
model I/O rule's classifier binding). A model that several classifiers share
is pinged once.

- **Interval.** Every `CLASSIFIER_KEEP_WARM_INTERVAL_SECONDS` (default 240,
  60 to 3600). Keep it below the server's unload timeout.
- **Path.** The same path as classifier calls: the runner tunnel for runner
  models, the server-side client for private endpoints. The ping is not a
  gateway request: it is not evaluated against policy, captured, or written
  to usage, and it is not billed.
- **Bounds.** At most one ping per model is in flight across every worker;
  a ping gives up after 60 seconds, and its claim expires on its own if the
  worker dies.
- **Safety.** Nothing is pinged while `PRELOOP_CLASSIFIER_DETECTOR` is off
  on the worker, and a model that no longer passes the locality check is
  never pinged.
- **Status.** `GET /api/v1/policies/classifiers/status` reports per
  classifier whether its model is kept warm (`keep_warm`) and the model's
  last ping outcome: `keep_warm_last_success_at`, `keep_warm_last_failure_at`
  and `keep_warm_last_failure_reason` (`timeout`, `upstream_error` or a
  classifier unavailable reason).

For Ollama you can also set `OLLAMA_KEEP_ALIVE` on the server (see
[Runner local models](../runner-local-models.md)); the ping covers servers
where that is not possible.

## Hardware

The reference model for the benchmark is Qwen 4 35B A3B on one RTX 4090 and on
a 24 GB M4 Mac mini. The table of measured latency and the default
`timeout_ms` are filled in from the evaluation reports attached to the Phase A
pull request.
