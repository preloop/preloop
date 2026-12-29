# Model routing on a flow

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

A flow can choose a model and harness (the agent runtime, such as Codex or OpenCode) per execution from the issue's current labels. The flow's selected model and harness remain the default. Label rules run at admission. You can also configure fallback models for provider failures during a run.

For Alibaba-hosted chat models, see [Alibaba Cloud Model Studio](../alibaba-model-studio.md)
for regional endpoints, live discovery, agent controls, and cost reporting.
For [Amazon Bedrock](../providers/bedrock.md) and
[Azure OpenAI](../providers/azure-openai.md), see the provider guides for
credentials, a first request, and how the Cost page prices them.

## Configure rules

On the create or edit flow form, under **Model routing rules**:

1. Add a rule and give it a stable **Rule id** (recorded on the execution when it matches).
2. Enter comma-separated labels using the project's existing names. `any` matches if at least one listed label is present. `all` matches only if every listed label is present. Both constraints apply together when both are set.
3. Pick a harness and an account model from the same dropdowns as the flow default.
4. Reorder with **Up** and **Down**. The first matching rule wins.

If no rule matches, the flow's selected model and harness are used. Removing every rule deletes `agent_config.model_routing` and leaves the rest of `agent_config` (sandbox, image, iteration limits, and so on) unchanged.

Example stored document:

```json
{
  "version": 1,
  "rules": [
    {
      "id": "docs-fast",
      "labels": { "any": ["documentation"] },
      "ai_model_id": "11111111-1111-1111-1111-111111111111",
      "agent_type": "codex"
    },
    {
      "id": "backend-all",
      "labels": { "all": ["bug", "backend"] },
      "ai_model_id": "22222222-2222-2222-2222-222222222222",
      "agent_type": "opencode"
    }
  ]
}
```

Use whatever labels the project already has. Preloop does not ship a default label set for routing.

## Model by label

**Model by label**, under the rules above, is the short form of the same idea: one label, one model, one reasoning effort. Add a rule, type the label, pick a model, pick an effort. Leaving the model empty keeps the flow's own model, so a rule can say "same model, think harder" without naming one.

The list lives at `agent_config.model_by_label` and is empty by default:

```json
[
  { "label": "complexity:high", "ai_model_id": "11111111-1111-1111-1111-111111111111", "reasoning_effort": "high" },
  { "label": "complexity:low", "reasoning_effort": "low" }
]
```

The short form carries a model and an effort and nothing else. Switching harness per label is what the routing rules above are for. First match wins, and the explicit `model_routing` rules are evaluated first, so a detailed rule always beats the short form. A label that appears twice is rejected on save, because the second copy could never apply. The reasoning effort is `low`, `medium` or `high`; Codex receives it as `model_reasoning_effort` in its `config.toml`, and a harness that does not accept the value ignores it rather than failing the run.

When a label rule decides the run, the execution records the matched label, the rule id and the effort alongside the model and harness, and the execution log carries a `model_by_label` milestone. Labels still come only from the trusted label snapshot, so a webhook body cannot introduce a rule or select one that is not on the issue.

## Reasoning effort for the whole flow

A flow can run its model at a lower or higher reasoning effort without any label rule. Set `agent_config.reasoning_effort` to `low`, `medium` or `high` when you create or update the flow:

```bash
curl -X PUT https://preloop.example.com/api/v1/flows/$FLOW_ID \
  -H "Authorization: Bearer $PRELOOP_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"agent_config": {"reasoning_effort": "low"}}'
```

`agent_config` is saved as one object, so send the flow's other `agent_config` keys along with it. Any other value is rejected on save (HTTP 422) with a message that names `agent_config.reasoning_effort`. The flow's effort applies whenever no label rule sets one: a label rule that sets its own effort still wins for runs it matches, and a label rule that only changes the model keeps the flow's effort. Removing the key, or never setting it, leaves the model's own default. Authorized eval-matrix cells are exempt: a matrix cell fixes its own model and harness, and the flow's effort is not applied to it, so a grid compares cells under the settings it names. In the console, set it with **Reasoning effort** under the flow's AI model on the flow form; **Model default** removes the key. The execution page shows **Effort sent** next to the model when an effort reached the provider, with each model and effort listed with its request count when they differed.

The effort reaches the harness the same way a label rule's does (Codex: `model_reasoning_effort`). Whether the provider receives it depends on the provider:

- **DeepSeek** (provider `deepseek`): sent as the top-level `reasoning_effort` field described in DeepSeek's [thinking mode guide](https://api-docs.deepseek.com/guides/thinking_mode). DeepSeek accepts `low`, `high` and `max` and runs `medium` as `high`, so `low` becomes `low`, and `medium` and `high` both become `high`. It is sent only for the models listed on DeepSeek's [models page](https://api-docs.deepseek.com/quick_start/pricing) (`deepseek-flash`, `deepseek-v4-pro` and the legacy flash names they serve), and only to the default DeepSeek endpoint (`api.deepseek.com`). For any other model or endpoint the effort is not sent, so the provider never rejects the request because of it.
- **Alibaba Model Studio** and **OpenRouter**: forwarded unchanged.
- Other providers: not sent.

### Check what reached the provider

`GET /api/v1/flows/executions/{execution_id}` includes `effective_requests`: the execution's model requests grouped by what was actually sent, with `model`, `reasoning_effort`, `max_output_tokens` and `request_count`. `reasoning_effort: null` means none was sent and the provider used its own default. The routing record (`trigger_event_details._model_routing.reasoning_effort`) shows what the flow asked for; `effective_requests` shows what the provider received.

## Fallback models

Under **AI model**, choose **Add fallback model** and select up to three
gateway-enabled models from your account. Use **Up** and **Down** to set the
order. A different provider can help when an entire service is offline.
Check its price and whether it may receive the conversation and tool history.
For a Codex subscription, the flow owner must first enable **Use from my
flows**. A Claude subscription requires Claude Code. Choose an Anthropic
API key model for a hosted flow.

The API stores this example inside the flow's settings. Include any other
`agent_config` keys you want to keep when updating the flow.

```json
{
  "agent_config": {
    "model_fallbacks": {
      "version": 1,
      "models": [
        "33333333-3333-3333-3333-333333333333",
        "44444444-4444-4444-4444-444444444444"
      ]
    }
  }
}
```

The flow default, a label rule or a retry selects the primary. Keep those
models out of the fallback list. Remove every entry to disable fallback.
The list applies to ephemeral gateway flows. Private host profiles,
persistent agents, pinned private review routes and evaluation cells keep
their own model selection.

The gateway advances on a provider billing refusal, exhausted quota or
rejected credentials. For transient rate limits, connection failures,
timeouts and provider errors (500, 502, 503, 504 or 529), it first applies
the provider's usual retry policy. A reported zero request or token
balance with a future reset skips that model before a call. A missing or
expired reset gives no such assurance. View the latest observations at
`GET /api/v1/account/gateway-usage/rate-limits`.

Each candidate must pass authorization, budget, model and content rules.
A removed or inaccessible registration is skipped. A policy denial,
invalid request, context limit, safety refusal or cancellation stops the
request. Once a stream starts delivering content it cannot move. The
harness keeps its API format when the gateway changes providers. Send
the conversation and tool results with each request because provider
response references and signed reasoning cannot be reused across models.

Later turns, including after approval, start with the model that answered.
A retry retains that position when it keeps the same primary and list.
A fresh execution starts at the primary. Exhausting the list returns a
terminal `model_fallbacks_exhausted` error listing the attempts.

## What is recorded

Each execution stores the chosen rule or default, the label snapshot, model id, and harness under reserved `_model_routing` on `trigger_event_details`. A retry re-evaluates the flow's current rules. Native continuation of the same conversation also keeps it; a different model or harness requires an explicit new execution. A mismatch blocks the repair turn before agent launch. New executions record their default identity even without routing rules. Legacy runs without a complete recorded model and harness cannot be retried or resumed automatically because their original identity cannot be proven; start a new execution explicitly. Durable feedback threads show `model_identity_unavailable` when their pinned selection cannot be used.

Webhook bodies, tracker payloads, and authenticated trigger JSON are not authorized overrides (`_matrix`, `_model_routing`, `ai_model_id`, `_resume`, assessment). The reserved `matrix` eval grid remains separate from production routing. New matrix cells persist their effective defaults, so a later edit cannot change a retry. Historical partial cells without a complete identity require an explicit new execution. Retry and continuation pin the recorded selection from the persisted source execution after account and lineage checks; they never copy privileged fields from the request body.

Invalid or foreign models are rejected on save (HTTP 422) and at dispatch. When the gateway moves, execution detail shows **Answered by** and each
skipped model with its reason. The execution stores the result under
`trigger_event_details._model_routing.fallback`. The usage row carries
`meta_data.model_fallbacks` with `answered` and `skipped`, and uses the
answering model's price. Account budgets still apply.

## Limitations

Routing does not read structured assessment fields from triage output or from the event payload. Same-execution stage handoffs (for example "plan on one model, implement on another") need explicit new sessions later. Public benchmark ranking is not used as scheduling authority.

Routing reads the issue's current labels. Preloop's normalized label list takes precedence, even when it is empty. The provider's own issue or PR label list is used only when no normalized list exists. A single label-added or label-removed event never counts as the current labels.

## Use Cursor on a private runner

Private Cursor defaults require a valid named `host_exec_profile` and an explicit
private runner pool. The console does not use the Preloop model catalog for
Cursor. Leave Cursor model blank for Cursor Auto, or set
`agent_config.cursor_model` to a Cursor model id that the runner profile
maps. A saved catalog model still supplies the requested identifier when
`cursor_model` is empty. This does not enable Cursor
rule targets, eval matrix entries, hosted execution, or native session resume.
The runner must independently support the native profile. Empty routing rule
sets behave like absent routing configuration.

## Check before triggering

`GET /api/v1/flows/{id}` returns `executor_eligibility` for the saved default
selection and includes any denial in `config_warnings`. It runs the same
principal compatibility check used by trigger preflight, using the flow's
creator rather than the person reading or triggering it. An owner can therefore
have an eligible flow while a different user's model read reports their own
hosted flows as ineligible. Saves remain non-blocking; the trigger still refuses
an incompatible selection before clone and launch.

```json
{
  "executor_eligibility": {
    "eligible": false,
    "reason": "subscription_flow_opt_in_required",
    "message": "The subscription owner must enable Use from my flows on this model."
  }
}
```

For subscription registrations, the owner enables **Use from my flows** in the
model page or runs `preloop models flow-use <id> on`. Only that owner's flows
become eligible. The model read/list and `preloop models show <id>` expose the
[executor matrix](../concepts/model-gateway.md#check-executor-eligibility-before-a-run)
for the calling user.

A restricted CI identity with `flow:trigger` can read this same flow URL, but
receives only `id` and `executor_eligibility`, plus the revision `ETag`. It cannot
read other flows or models, prompts, repository configuration, owner identity
or credentials. This uses its existing authority to trigger the bound flow;
revoked keys and grants are rechecked. Send the `ETag` as `If-Match` when triggering
to ensure that the reviewed configuration has not changed.

This is credential identity preflight, not a reservation or a provider probe.
Host profiles and persistent agents keep their own login admission at runtime;
a private pool alone does not confer that identity. Label routing and matrix
overrides are resolved and checked at trigger time, so inspect the selected
registration's matrix too. Provider health, runner readiness, capabilities,
budgets and other policies can still prevent a run.

## Subscription credentials and execution identity

A subscription model is a Codex (ChatGPT sign-in) or Claude subscription
registration created when an agent was onboarded. Its credential lives in
Preloop, and the model gateway is the only component that uses or refreshes
it. By default it serves only the agent it was onboarded with.

An ordinary ephemeral flow runs with its own runtime credential, which carries
the flow and execution identity and no enrolled agent's identity. Selecting a
subscription model (including through a matrix cell), changing `runner_pool`,
or setting `target_agent_id` on an ephemeral flow does not transfer the
agent's identity.

### Use from my flows (owner opt-in)

The owner of a subscription can let flows they own use it from hosted
executions. Turn on **Use from my flows** on the model's page in the console,
or run `preloop models flow-use <model-id> on`. Three conditions must all
hold, and admission and the gateway check them independently:

- **Subscription owner.** The model's onboarded agent (every active agent
  bound to its credential) belongs to one user. That user is the
  subscription's owner. Only that user sees the switch and can change it;
  account admins cannot turn it on for someone else.
- **Opt-in.** The owner turned the setting on. Preloop stores who turned it
  on, so the setting stops applying if the agent later belongs to someone
  else.
- **Flow owner.** The flow was created by the same user, in the same account.
  The flow's owner is `created_by_user_id`, recorded when the flow is created
  or cloned from a preset (console, API or CLI). Flows that existed before
  this setting are owned by the account's only user in single-user accounts,
  and have no owner in multi-user accounts; a flow with no owner is never
  eligible. To use the subscription from such a flow, create a new flow (or
  copy the preset again) as the subscription's owner.

In a team account this means another member's flow never runs on your
subscription, including flows an admin created. Whoever can edit your flow
can still change what it does, so keep edit access to the flows you run on
your subscription limited to people you trust.

When the conditions hold, every admission site accepts the selection:
triggers, matrix cells, defaults and label rules, retries and continuations,
no-progress escalation, restricted CI preparation and orchestrator startup.
The gateway then serves the subscription to that execution's runtime
credential. Nothing changes for the onboarded agent: no binding is added or
removed, and other agents stay refused. Refreshes of the subscription token
are serialized on the stored credential, so the agent on your machine and a
hosted run never refresh it at the same time and the agent's sign-in keeps
working.

Usage from these runs is attributed to the flow execution and recorded with
the subscription cost model ($0 marginal spend, with the API-equivalent price
as an estimate). The rows carry `meta_data.subscription_use: "owner_flow"`,
and the model page shows "Used by your flows" totals for the last 30 days.
Hosted runs use the subscription's quota just like the agent does.

Before turning this on, check your provider's terms. For Codex, OpenAI's
documentation recommends API keys for automation. It also publishes a
supported guide, "Maintain Codex account auth in CI/CD", limited to trusted
private automation, which says not to use it for public or open-source
repositories. OpenAI's Sign in with ChatGPT terms (for apps that integrate
that sign-in) say tokens must be stored locally under the user's control and
requests must come from a runtime the user controls; whether those terms
cover tools that wrap Codex's own sign-in is not settled. Preloop already
holds the subscription token in the gateway for onboarded agents, so this
setting adds no new place where the token is stored; it adds a new runtime
(Preloop's hosted container). The account-sharing clauses are respected by
design: only the subscription's owner can turn this on, and only that owner's
flows can use it. If you want to stay within OpenAI's recommendation, run the
flow on a private runner you control instead, which matches OpenAI's own CI
pattern more closely, or use an API-key model.

### Admission and errors

Without the opt-in, trigger admission rejects a subscription selection with
HTTP 422 before creating an execution or launching a worker. Matrix admission
validates every cell before creating any execution. The same check covers
defaults, label rules, retries and restricted CI. Legacy queued executions
are checked again at authoritative startup before context preparation or
runtime launch; an incompatible selection ends as `FAILED` with category
`model_config` rather than remaining pending. The gateway enforces the same
rule on every request, so turning the setting off stops later requests of a
running execution with `model_not_authorized`. Successful admission does not
guarantee future credential health.

`credentials_status` describes credential health: `error` with
`credentials_last_error_code: upstream_auth_rejected` means the provider rejected
the stored API key, while `upstream_billing_rejected` means it returned a billing
`402`. An accepted request or key replacement/rotation clears either mark.
Account owners receive one email per rejection episode, and subscribers receive
`ai_model.credential_rejected`. Before starting a flow on an auth-marked model,
Preloop probes that model's stored key: success clears the mark, another auth
rejection skips the primary when fallbacks are configured or returns `409 model_credentials_rejected` otherwise, and an inconclusive result
allows the run. Billing marks do not prevent runs. Unmarked models are never
probed. Approval and checkpoint continuations and restart recovery do not probe
again: they continue already-admitted work. A dead key fails at the next model
call with the ordinary upstream authentication error. Retrying a failed run
creates a new execution and performs the pre-run check.
See [credential health](../concepts/model-gateway.md#a-rejected-api-key-marks-its-model).
`supports_server_side_generation` describes Preloop's own generation
eligibility (for example summaries); it is not an executor compatibility API.
`GET /api/v1/ai-models/{id}/owner-flow-use` reports whether the opt-in applies
(`applicable`), is on (`enabled`) and whether you may change it
(`can_manage`).

Persistent execution with `agent_config.execution_path: persistent` and
`target_agent_id` uses the enrolled target's identity and existing permissions.
A private native `host_exec_profile` uses the host CLI's local configuration
and model map; an onboarded Codex or Claude Code CLI reaches the gateway with
its agent's own key, and the runner marks those requests with the execution.
Neither route borrows the model registration's credentials for an ephemeral
flow. They have distinct checkout, completion and permission
contracts. A private Codex host profile is also a supported executor for the
[native restricted CI read-only review mode](restricted-ci.md#read-only-review-on-a-private-runner):
that is the route for reviewing with the onboarded host Codex and its agent's
subscription, through the Preloop gateway, without the owner opt-in (**Use
from my flows**) that lets a hosted flow use a subscription. There the selected
model only names the alias the profile's `model_map` translates, and the
gateway serves it with the onboarded agent's key. Persistent execution remains unsupported for
read-only review.
