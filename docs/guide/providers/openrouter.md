# OpenRouter

Use OpenRouter to reach a model through a choice of hosting providers. A model's
publisher and the host serving a request can be different organizations.

## Configure provider routing

In **Models**, add or edit an OpenRouter model and open **Provider routing**:

- **Only these providers** limits eligible hosts to the provider slugs you enter.
- **Never these providers** excludes hosts.
- **Deny data collection** sends `data_collection: "deny"`.
- **Zero data retention only** sends `zdr: true`.
- **Allow fallbacks** lets OpenRouter try another eligible host when needed.
  Fallbacks stay within the allowlist, exclusions and retention restrictions.

Use slugs from the model's provider list on OpenRouter. A base provider slug can
match its endpoint variants; use the full endpoint slug to select a particular
variant. Restrictions can leave no eligible host, in which case the request fails.
`order` alone is a preference, not an allowlist: use `only` to restrict hosts.

**OpenRouter account privacy settings and guardrails also apply.** In particular,
OpenRouter currently allows Safety Retention endpoints with `zdr: true` unless
your OpenRouter privacy settings or guardrail select **ZDR only**. Configure that
setting if no prompt retention is acceptable. Data collection and zero retention
are separate controls. Provider selection does not itself guarantee a geographic
region; consult OpenRouter's in-region routing documentation for regional endpoints.

See [OpenRouter provider routing](https://openrouter.ai/docs/guides/routing/provider-selection),
[zero data retention](https://openrouter.ai/docs/guides/features/zdr), and
[in-region routing](https://openrouter.ai/docs/guides/privacy/in-region-routing).

## Structured results and upstream providers

One OpenRouter model id is often served by several upstream providers, and
OpenRouter can spread the requests of a single run across them. A flow that ends
with a result schema (for example a native-result review) depends on the
provider that serves the final answer: in our tests some providers returned tool
calls written as text, JSON fragments or fenced JSON instead of the result,
while the same model pinned to one provider finished reliably.

**See which provider answered.** The execution page shows **Served by**: the
upstream provider of the final answer, with every provider the run used and its
request count in the tooltip. The same facts are in the execution's timings
(`upstream_providers`, `final_answer_upstream_provider`) for CI readers. When a
native-result run fails with `no_confirmation`, `result_schema_invalid` or
`review_not_inspected` on a route that used more than one provider, or has no
provider preference, the failure names the provider that served the final answer.

**Pin a provider.** Set **Only these providers** on the model (or `order` with
`allow_fallbacks: false`):

```json
{ "model_parameters": { "provider": { "only": ["provider-slug"] } } }
```

Saving a flow with a result schema on an OpenRouter model without such a
preference returns a warning in `config_warnings`; the flow page and the model
page show it. The warning never blocks a save.

Trade-offs: with one provider and no fallbacks, requests fail while that
provider is down or rate limited instead of moving elsewhere. Price, context
length and data policy differ per provider, so check the provider's terms on the
model's OpenRouter page before pinning. `require_parameters: true` only filters
providers that accept the request's parameters; it does not select for
structured-output quality, and in our tests it made results worse.

## API and advanced preferences

Save the object at `model_parameters.provider` using the model create or update API:

```json
{
  "model_parameters": {
    "provider": {
      "only": ["azure"],
      "ignore": ["openai"],
      "allow_fallbacks": false,
      "data_collection": "deny",
      "zdr": true
    }
  }
}
```

Updates replace `model_parameters`; preserve any other parameters you want to keep.
The console and CLI preserve unrelated parameters when editing routing.

The supported routing fields are `order`, `only`, `ignore`, `allow_fallbacks`,
`require_parameters`, `data_collection`, `zdr`, `enforce_distillable_text`,
`quantizations`, `sort`, `preferred_min_throughput`, `preferred_max_latency`, and
`max_price`. Sorting accepts a strategy or an object with `by` and `partition`.
Performance preferences accept numbers or `p50`, `p75`, `p90`, and `p99` cutoffs;
they are preferences, not hard guarantees. Price limits support `prompt`,
`completion`, `request`, `image`, and `audio`, with nonnegative numeric or decimal
string values. Preloop rejects unknown fields, including nested misspellings, and
invalid types on save. Arbitrary provider-specific `options` and
`model_parameters.extra_body.provider` are not supported; use the routing object
above. This keeps routing policy separate from provider-specific request content.

The saved object wins as a whole over any client `provider` or
`extra_body.provider`. A client cannot remove or weaken saved restrictions.
Remove `model_parameters.provider` to return routing control to client requests
and OpenRouter defaults. An empty saved object still overrides client preferences.

Preloop sends the policy to OpenRouter on chat completions and Responses-to-chat
translation, including streaming and continued sessions. It also applies to embeddings and
OpenRouter auxiliary calls. OpenAI-compatible models whose endpoint is OpenRouter
receive the same treatment. These preferences are never forwarded to other
providers. Ordinary sampling parameters retain their existing precedence rules.

## CLI

```sh
preloop models routing MODEL_ID
preloop models routing MODEL_ID --only azure --ignore openai \
  --deny-data-collection --zdr --allow-fallbacks=false
preloop models routing MODEL_ID --clear
```

Flags you omit keep their saved values. Boolean flags accept `=false`; comma-separated
provider lists also accept endpoint slugs. Use `--only=''` or `--ignore=''` to clear
a list. `--clear` removes the whole saved routing object.

## Inspect what happened

Expand a model request in its session or execution to see **Effective upstream
request** beside the captured client request. For every inference provider, it
records the upstream model string, output format (`none`, `json_object`, or
`json_schema` with its strict flag), whether a schema moved into instructions,
reasoning controls, output token cap when set, tool count, and routing preferences
when applied. This summary contains no message text, schemas, tool definitions,
credentials, or headers. It remains available when content capture is disabled.
The same safe controls are available in restricted execution timing projections.

For OpenRouter, **Served by** records the host reported in the response's `provider`
field. The **Request ID** is the OpenRouter generation ID, including for translated
Responses requests whose client-facing ID is different. If OpenRouter omits the
host, it remains unknown; Preloop never guesses from `order` or `only`. Existing
rows are not backfilled. OpenRouter's generation metadata API exposes the equivalent
`provider_name` for manual investigation using a generation ID.

On **Gateway traffic**, **Export usage** downloads the selected date range as CSV.
It includes `upstream_provider`, `upstream_request_id`, and `upstream_parameters`
alongside usage totals. The authenticated API is
`GET /api/v1/account/gateway-usage/export?start_date=...&end_date=...`; account scope,
`view_cost` permission, and reporting history limits apply. Exports over 10,000
requests ask you to select a shorter range instead of silently truncating.

The export includes the gateway request ID, a non-secret credential reference
and a Private Review indicator when recorded. For requests that explicitly
set a response storage flag, look for the boolean `store` in
`upstream_parameters` or the execution routing receipt. It describes the
body prepared by the adapter. A missing value is unknown. A false value
does not establish that a provider received the request, or certify
retention, training or logging policies.

## Restrict a hosted PR review to one approved route

On the model detail page, **Configured route** shows the upstream hostname,
requested model, credential source and an opaque credential reference when
available. Compare that reference with the execution receipt. A reference
identifies a Preloop credential record. It does not identify a key in the
OpenRouter dashboard or prove what guardrail that key has.

1. In OpenRouter, verify the key's allowed model, hosts, training restrictions
   and **ZDR only** policy, including exclusion of Safety Retention endpoints.
   Preloop cannot inspect those account settings or certify provider retention.
2. In Models, configure an account-owned OpenRouter API key, the standard
   `https://openrouter.ai/api/v1` endpoint, a specific `vendor/model` and the
   default Preloop gateway. Set **Only these providers**, enable **Zero data
   retention only** and **Deny data collection**, and turn **Allow fallbacks**
   off. Review the endpoint variants covered by each provider slug.
3. In the hosted Codex reviewer, select the model and enable **Require zero
   data retention for review model requests**. Save the flow. This selects
   native results and the server pool. Alternate runners, model escalation
   and routing overrides are incompatible with this option.
4. Test with synthetic changes first. Open **Model routing receipt** on the
   execution. Check the host, credential reference, model sent, provider
   preferences, reported serving provider and upstream request ID. Compare
   the ID with OpenRouter. For a negative test on a disposable flow, change
   the model's allowlist and attempt another run without approving the change.
   Preloop should refuse the changed route before model dispatch.

Review and approve route changes in the flow editor, including credential
rotation. Reapproval applies to future admissions. A retry or continuation
cannot silently switch an execution's approved route. Strict requests may
retry the same approved route. Preloop skips automatic session summaries,
uses local approval summaries and blocks incompatible model classifiers.

Strict reviews omit conversation previews, request and response bodies and
tool activity from stored and live gateway events. Usage and audit records
keep the status and error class without the provider error text. This applies
to new calls only. Preloop still stores review output, execution logs and
separate tool evidence under the existing retention settings. Tool evidence
can include arguments, results and source code. Review those requirements
before using private code.

The policy covers gateway inference for this review. It does not control
general sandbox network access, third-party tools
or independent downstream processing. Do not enable this option during a
mixed-version rollout. Upgrade the API, gateway, flow workers and console
first. Keep strict flows paused before rolling back to a version without
enforcement.

For an account-authorized, paginated record, use
`GET /api/v1/flows/executions/{execution_id}/routing-receipt?skip=0&limit=20`
with `view_flows`. The receipt reads recorded gateway facts, including
session summaries and retry counts. It excludes prompts, code, replay
validation and governance analysis. Missing historical fields stay unknown.
An upstream retry count does not identify intermediate serving providers.

For strict reviews, **Model routing receipt** shows **Gateway attempt**,
**Upstream retries** and **Transport attempts** separately. A transport count
of **0** means the gateway recorded no dispatches for that request.
**Not recorded** means the count is unavailable. The **Gateway request ID**
is separate from the upstream request ID.

On older consoles that omit these fields, use the API above. To verify
dispatches, match each receipt’s `gateway_request_id` to gateway
log entries marked `strict_review_dispatch` for the execution. Check for
exactly one entry per attempt numbered 1 through `transport_attempts`,
including retries. Each entry contains only the execution ID, gateway
request ID and attempt number. The counter measures entry into the HTTP
transport after route validation, even if connection setup later fails.
It does not establish provider acceptance or stream completion.

A null count means measurement is unavailable. Missing or unmatched
records leave verification incomplete. Both measurements come from the
same gateway transport. To verify zero outbound traffic or rule out calls
outside that path, use independent egress observation as well.
