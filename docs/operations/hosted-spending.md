# Roll out hosted spending

Editions: Preloop Cloud.

!!! note "Part of this feature is not in this repository"
    The data model, migrations, gateway metering and the recovery script are
    open source. The billing plugin that provides the `hosted_spend` and
    `analysis_model_authorizer` services is proprietary and ships only with
    Preloop Cloud. Without it, hosted spending does not run.

*Hosted spending* covers built-in models that the operator pays for and resells
as credit. *BYOK* (bring your own key) traffic, where the customer supplies the
provider key, keeps its usual gateway, approval, firewall and budget behavior.

Key rules:

- Included balances are kept apart from usage analytics. Deleting analytics
  never gives credit back.
- Extra spending beyond the included balance is off. There is no implementation
  yet for a consented spending cap or for recovering provider charges, so it
  cannot be turned on.
- The Free grant is a single lifetime allowance. Paid allowances reset each UTC
  calendar month, including for subscriptions billed yearly.

## How reservations work

A *reservation* holds credit before each physical provider attempt.

- The reservation lowers the available balance before the request is sent.
- If an attempt fails and the outcome is unclear, its reservation stays held,
  even when the gateway retries.
- If a stream is cancelled before the final usage arrives, the reservation also
  stays held.
- Verified *settlement* (recording the real cost) releases the unused part.
  Amounts still held are shown in the account status.
- Never expire a hold only because a request is old or because no usage row
  survived.

## Configure a hosted model

A system model (one with `account_id = NULL`) can opt into the text gateway
adapter through the operator-controlled `meta_data.hosted_metering` field. It
needs all of these fields:

| Field | Required evidence |
| --- | --- |
| `text_context_bound_verified: true` | The deployed adapter enforces the stated total input and output bounds, including framing and tool tokens, at a fixed USD tariff. |
| `fixed_model_identifier` | The exact deployed model identifier. Automatic model routers are not supported. |
| `fixed_provider` | The exact provider name, matching the system model. |
| `fixed_api_base` | The exact reviewed upstream base URL, matching the deployed model and final route. |
| `max_input_tokens` | Positive integer upper bound on all chargeable input tokens. |
| `max_output_tokens` | Positive integer that the adapter enforces for output, including reasoning tokens. |
| `input_usd_per_million` | Verified USD rate (finite, zero or more) for all supported input tokens. |
| `output_usd_per_million` | Verified USD rate (finite, zero or more) for all supported output tokens. |
| `request_usd` | Verified fixed USD charge per physical attempt (finite, zero or more). Set it to zero explicitly if there is none. |

Take these values from the real operator or provider contract. No default or
example rate is a recommendation. Before you turn the flag on, check the
model's context limit, output limit and rates against the deployed version,
and prove with an isolated, controlled upstream that the adapter honors them.

What the adapter accepts and refuses:

- Unknown request options and unknown prices refuse hosted dispatch.
- Only allowlisted text options, function and custom tools, and the default
  service tier are supported.
- These are refused: any `extra_body` extension, provider-billed built-in
  tools (including search), audio and media, cache-write markers (including in
  tools), custom routing headers, and provider or fallback routing overrides.
- LiteLLM retries are set to zero and parameter dropping is off, so the output
  limit cannot be lost. Each gateway retry makes a new reservation.
- The final request arguments are checked before dispatch.

Do not declare this contract for an adapter with hidden cache-write charges,
dynamic routing, extra paid operations or retries you cannot turn off.

The reservation uses the full verified input bound, so for a short prompt the
amount held can be much larger than the likely cost.

### Supported protocols

- Chat Completions and Messages requests through LiteLLM are metered.
- Responses requests already set up for chat transcoding are metered through
  that adapter.
- Native Responses requests reserve inside each physical HTTP attempt and read
  the JSON response or the final SSE frames. Instructions, reasoning, tool
  state and stream frames are kept as is. Only the output limit is enforced in
  the native body.
- Native OAuth or Codex passthrough and Anthropic OAuth passthrough stay
  refused until those adapters support durable settlement.
- Preloop never switches protocol just to reach the meter.

### Settlement rules

Settlement needs verified input and output counts in the final phase of the
response.

- Usage seen mid-stream followed by an end of stream is not enough.
- A final snapshot that is missing output cannot borrow output from earlier
  frames.
- Separate input and output counts may be combined within the final phase.
- If the final counts are missing or invalid, the reservation stays held for
  recovery.

None of this restricts customer-owned keys.

## Database sessions and workers

HTTP entry points for replay, optimization and interaction summaries own their
database sessions. The optimization job executor and the continuous
optimization worker own a session only when they opened it themselves.
Internal callers that share a session do not own it by default, cannot commit
unrelated writes, and are refused for hosted calls.

An owning request finishes its preparation, then uses the same session in
order for: a short reservation transaction, the provider call (without holding
a database connection), and settlement. It never checks out a second
connection while it holds one.

Workers must find the billing plugin's `hosted_spend` and
`analysis_model_authorizer` services even without ASGI startup. The API and any
dedicated gateway processes must install the same request policies. Before you
turn the feature on, check the real process configuration, including that the
proprietary plugin loads.

## Turn it on safely

1. Apply the additive migrations through `20260914_pricing_merge` before you
   roll the application images. This revision joins the existing pricing and
   hosted spending migration chains without rewriting either. Keep the
   requirements of the earlier history migration for replacing the old purger.
2. Deploy matching API, gateway and worker builds together, with the flags
   off. Confirm every process that serves models finds the services.
3. Configure and check each real hosted model's tariff and adapter contract.
   The implementation tests did not set up any production hosted model; their
   rates and providers are isolated test fixtures.
4. Reconcile existing accounts against reliable lifetime and current-month
   billing records. A missing wallet means unknown, never fresh credit. A
   proven monthly baseline can sit next to an unknown lifetime balance, but it
   cannot grant Free lifetime credit. New accounts created while metering is on
   get their wallet in the same transaction as the account. There is no public
   endpoint to reset a balance.
5. On the fully assembled deployment, test: admitted and denied requests,
   retries, stream cancel, a yearly subscription, workers, BYOK and a balance
   held for recovery. Keep pricing off until these checks and the subscriber
   reconciliation pass. Pay-as-you-go stays off.

After you turn it on, a rollback must keep metering and the durable tables.
Turning metering off allows hosted calls that are not recorded, so coverage can
no longer be trusted. Do not turn it back on against an old baseline without
reconciling that gap. Never replace the durable ledger with a sum over retained
analytics. Recovery records the verified real cost through the account-scoped
idempotent settlement CRUD. A missing response does not prove the cost was zero.

## Recover reservations from measured usage

`scripts/recover_hosted_reservations.py` settles reservations in the
`recovery_required` state when the gateway recorded the provider usage in
`api_usage` but settlement never saw it (for example, a stream whose final
usage chunk was missed). Run it from a backend pod. Do a dry run first:

```bash
python scripts/recover_hosted_reservations.py \
    --account-id <account-uuid> --hosted-model-id <system-hosted-model-uuid>
# after reviewing the table:
python scripts/recover_hosted_reservations.py \
    --account-id <account-uuid> --hosted-model-id <system-hosted-model-uuid> --apply
```

No stored key links a reservation to its usage row (`operation_key` is a
random ID created with the reservation). So the script matches by time, one to
one:

- the reservation must fall inside exactly one successful usage row's request
  window on the hosted model (`created_at - duration` to `created_at`, widened
  by `--slack-seconds`, default 5), and
- that window must contain no other reservation for the account, settled ones
  included.

The cost uses the hosted tariff and the same formula as live settlement.
`--apply` settles each match through the idempotent recovery CRUD and writes a
`hosted_recovery` audit record.

A row is listed as "needs manual review" and never released when:

- there is no usage row,
- several usage rows overlap,
- one usage row covers several reservations (retried attempts or concurrent
  calls),
- the usage row has no token counts,
- the measured cost is above the reservation bound, or
- the reservation is still `reserved` or `dispatched`.

## Retire a global model

Keep global model rows that historical executions or usage records refer to.
To retire one, set `meta_data.gateway.enabled` to `false` through the CRUD
layer. The explicit `meta_data.retired=true` marker also works.

Retired global models are hidden from account model discovery and automatic
default selection. Reads by ID, and historical pricing and spend queries, still
include them, so retiring a model does not erase past usage from caps.
Provider configurations that accounts own stay available whatever these
operator markers say.

## Understand reservation refusals and cost estimates

Each physical hosted request reserves its verified worst-case input and output
cost before dispatch. So a positive balance can still be too small for another
request, even when its likely final cost is lower. Verified settlement releases
the reservation. Unknown costs for dispatched requests stay held.

The gateway answers:

- **HTTP 429 with `Retry-After`** when outstanding calls hold enough credit to
  block a request that would otherwise fit. Clients should use their normal
  bounded retry policy.
- **HTTP 402** when the balance after settled spending cannot cover the
  reservation even with no holds. This is final until credit is added or the
  request changes.

Refusals report the required reservation, the available amount, settled
spending, outstanding holds and the limit.

Execution cost is an estimate from recorded usage and the selected pricing. The
hosted credit ledger charges the fixed hosted tariff, including physical
attempts that may end in a gateway error. Catalog cache discounts, and missing
usage on failed attempts, can make an execution estimate lower than the credit
spent. The account credit balance is the durable ledger balance, not that
estimate.

## Related

- [Cost analytics and budgets](../guide/concepts/cost-analytics.md)
- [Gateway activity storage](gateway-activity-storage.md)
