# Classifier detector with a local model (Phase A)

Editions: OSS, Cloud, Enterprise. The classifier detector is being built in
phases ([#2760](https://github.com/preloop/preloop/issues/2760)). **Phase A**,
documented here, ships the configuration, the check that the model is local,
the injection-hardened prompt, and the evaluation harness. **It does not
enforce yet:** a rule that uses a classifier treats it as unavailable and
follows its `on_detector_timeout` fail mode (deny by default). Use Phase A to
measure a classifier on your own data before you rely on it.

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
inside your network (self-hosted OSS or Enterprise). On Preloop Cloud a
runner-local classifier still keeps the text away from the model provider,
but the prompt has already reached the Cloud gateway.

The classifier call goes through the runner tunnel or the private endpoint
directly. It does not pass through the gateway endpoint, so it is never
evaluated against model I/O rules and its request and response bodies are
never captured. It uses temperature 0, a small reply budget, no tools, and a
JSON-schema response format where the model server supports it.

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
        approver_view: redacted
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
| `approver_view` | redacted | Approvals show metadata only in this release. |
| `keep_warm` | false | Reserved for the scheduler ping. |
| `max_concurrency` | 2 | Concurrent calls to the model for this classifier (1 to 8). |

Limits: at most 10 classifiers per account and one classifier per rule.
Classifier rules apply to `model.request`, `tool.args` and `tool.result`;
`model.response` is out of scope. `action: redact` is rejected on a rule with a
classifier: the classifier returns no spans to redact.

A `sensitive_data` rule with `classifiers` and no `types` runs only the
classifier. With `types`, the deterministic scan runs first and its matches
apply as usual.

Condition attributes: `classifier.flagged`, `classifier.categories`,
`classifier.confidence`, `classifier.new_segments`, and `model.local`. They are
evaluated once enforcement ships; until then the rule is decided by
`on_detector_timeout`.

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
calls and tokens for a 40-turn session with and without a verdict cache.
`--policy draft.yaml` evaluates a draft definition before you apply it, and
`--first-timeout-ms` (default 120000) gives the first call time to load the
model.

The starter set (`backend/tests/fixtures/classifier_eval/starter.jsonl`, 300
items, with `starter-policy.yaml` next to it) is written for a fictional
company. Its tags are `plain`, `paraphrase`, `no_name`, `split`, `injection`,
`hard_negative` and `long`. Add your own JSONL files in the same format, one
`{"id", "text", "label", "category", "tags"}` object per line; they stay on
your machine.

Known limit: each text is judged on its own. A secret spread over several
messages, each harmless alone, can pass; the `split` tag measures this.

## Hardware

The reference model for the benchmark is Qwen 4 35B A3B on one RTX 4090 and on
a 24 GB M4 Mac mini. The table of measured latency and the default
`timeout_ms` are filled in from the evaluation reports attached to the Phase A
pull request.
