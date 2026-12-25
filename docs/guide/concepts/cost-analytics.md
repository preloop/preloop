# Cost Analytics & Budgets

Editions: Preloop, Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

Preloop turns model gateway telemetry into explainable spend. The console **Cost** view helps operators answer how much was spent, who or what spent it, and whether budgets are healthy.

---

## Subscription prices

In **Settings > Subscriptions**, choose **Add subscription** or **Set price**.
Select a plan to see its dated list price. Enter a different amount for a
negotiated rate, or choose **Use list price** to clear that override.
**Add seat** records a named seat on a team plan. **Assign person** assigns
the fee to an account member. The summary shows active plans and a separate
monthly total for each currency. Use **Edit > End subscription** to set the
last day on which a fee accrues.

Use `GET /api/v1/account/subscriptions/plans` to see the dated list prices.
With `manage_budgets`, add a plan through `POST /api/v1/account/subscriptions`
or update a detected subscription with `PATCH /api/v1/account/subscriptions/{id}`.
Enter the full annual or monthly amount in the subscription currency. An entered
price survives catalog updates. Clear it with `price_amount: null` to use the
USD list price when one applies. If several prices fit, choose one explicitly.

For per-seat plans, add members under `/{id}/seats` and set their tier or an
individual price. Purchased seats without an assignment still count. The monthly
equivalent divides annual prices by twelve. Set `ended_on` to keep the record
after cancellation.

## Canonical Ledger

`ApiUsage` is the source of truth for model calls. Each record can include:

- token counts and estimated cost, including cache-read, cache-creation, and reasoning token breakdowns
- provider and model alias
- runtime principal, managed agent, runtime session, flow, and API key attribution
- `currency`, `cost_source` (how the cost was derived), `usage_source`, and a retry flag
- timestamps for trend charts and drill-down

The gateway normalizes cache and reasoning counts from three provider usage shapes: OpenAI Chat Completions (`prompt_tokens_details.cached_tokens`, `completion_tokens_details.reasoning_tokens`), OpenAI Responses (`input_tokens_details.cached_tokens`, `output_tokens_details.reasoning_tokens`) and Anthropic Messages (top-level `cache_read_input_tokens` / `cache_creation_input_tokens`). An explicit `0` is recorded as zero; a missing, negative, boolean or malformed count is recorded as unknown (`NULL`), so an empty cache column never means "no caching" by itself. The raw provider payload is kept in `meta_data.usage_details`. Responses rows recorded before this was supported can be repaired from that payload with `python scripts/repair_usage_token_details.py` (dry run by default, `--apply` writes, `--reprice` re-prices the repaired rows).

Spend summaries and breakdowns in open source are derived from this ledger plus gateway budget state.

---

## How model spend is priced

Estimated cost on each `ApiUsage` row is computed from the row's token counts and a price for that provider/model, resolved in this order:

1. **Account price override**: if the account has an active override for the model (see below), its per-token prices and fixed request fee apply.
2. **Vendored price catalog**: otherwise Preloop uses a snapshot of public model prices vendored with the release (`services/data/model_prices.json`). Pinning the snapshot per release keeps default pricing deterministic instead of depending on whichever pricing library version is installed. Maintainers regenerate it with `scripts/update_model_prices.py`.

### Per-account price overrides and currency

An account can override input/output/cache-token prices, a fixed request fee, and an effective-date range for a specific model. Overrides carry a `currency` and, when the currency is not USD, an `fx_rate_to_usd` conversion rate: Preloop stores all costs in USD but preserves the original currency and unconverted prices for display and audit. Configuring overrides is an Enterprise billing feature; see [Enterprise Billing & FinOps](../integrations/enterprise-billing.md).

### Repricing historical usage

Because prices change and overrides can be added after the fact, Preloop can recompute `estimated_cost` for past `ApiUsage` rows from their stored token counts using the current catalog and overrides. Repricing fills rows that were recorded unpriced (e.g. a model not yet in the catalog) and applies a new or edited override retroactively. It is **analytics-only**: budget-spend buckets charged at request time are not rewritten, and rows priced under a flat `subscription` (whose $0 cost is correct) are skipped.

---

## Reading agent costs in an API client

`GET /api/v1/agents` and `GET /api/v1/agents/control` return agent summaries in
`items`. An agent detail response places the same summary in `agent`. Handle
shared resources (`is_shared: true`) separately. They have no usage summary.

**Update numeric-only readers before upgrading the server.** Regenerate the
client from the target server's `/api/v1/openapi.json` or change
`ManagedAgentSummary.estimated_cost` to accept a number or JSON `null`.
For example, use `estimated_cost: float | None = None` in Pydantic. An older
`float = 0.0` field rejects explicit `null` and silently assigns zero if the
key is missing. Treat either form of missing spend as unavailable.

Check these conditions in order for each summary.

| Condition | How to display spend |
|---|---|
| The reader lacks `view_cost` or `cost_withheld` is true | Hide amounts, price coverage and subscription estimates. Discard cached amounts. List rows can still show requests and tokens. |
| `usage_computed` is false | Usage was skipped. Leave totals unavailable. |
| `estimated_cost` is null or absent | Show **Unpriced** if `cost_unpriced_requests` is positive. Otherwise the amount is unknown. |
| `estimated_cost` is numeric and `cost_unpriced_requests` is positive | Show the priced subtotal as a lower bound. For example, `0.25` and `1` mean at least $0.25 with one unpriced request. |
| `cost_unpriced_requests` is null or missing | Coverage is unknown. Qualify any amount and avoid claiming that a zero proves free usage. Older servers can omit the count. |
| `cost_unpriced_requests` is zero | Show the amount, including an explicit zero. |

The optional detail `aggregate` covers the requested time window. Its numeric
`estimated_cost` sums priced requests. Check `aggregate.unpriced_requests`
before interpreting a zero. A missing aggregate provides no fallback amount.

A request also counts as unpriced when its stored cost is marked as unpriced or
is not in US dollars. That cost is left out of `estimated_cost`.

## Preloop compared with Preloop Cloud and Preloop Enterprise

| Question | Preloop | Preloop Cloud and Preloop Enterprise (billing and RBAC plugins) |
|----------|-----|-------------------------------------------------|
| How much was spent? | Cost overview, trends, grouped breakdowns | Same, plus provider billing reconciliation |
| Who spent it? | Attribution by model, agent, session, API key | Same, plus per-user and per-team budgets |
| Which budget applies? | Account, flow, API-key and managed-agent budgets with hard limits | Same, plus limit notifications and negotiated price overrides |
| Why was it spent? | Session timeline and gateway event drill-down | Same |
| How to optimize? | [Full session-optimization loop](../cost/session-optimization.md): deterministic and BYOK analysis, one-click apply, replay verification | Same, plus metered hosted-model analysis |

The shared frontend gates Cloud and Enterprise panels behind feature flags such as `billing`. Session optimization itself ships in the open-source core.

---

## Console Surfaces

- **Cost overview**: spend, tokens, and request volume over selectable ranges.
  Each card renders as soon as its own data arrives, so a slow breakdown never
  holds up the rest of the page. Closed periods such as last month take no new
  traffic, so their numbers are cached for up to six hours on the server and
  in the browser tab; a reprice, ledger backfill or usage import invalidates
  them, and the tab asks again after any change you make and whenever you
  return to it. The current period is cached for a minute and read again on
  the next load.
- **Breakdowns**: by model, provider, managed agent, runtime session, or API key
- **Work items and issues**: tabs in the main column show spend per issue and
  pull request (issues grouped with the pull requests that close them) and
  spend per tracker issue. A run or session that worked on several items
  splits its spend evenly between them, so nothing is counted twice. The old
  `/console/cost/work-items` and `/console/cost/by-issue` addresses open the
  tabs. A full-screen toggle
  widens the main column for long tables.
- **Budget health**: soft warnings and hard-limit state from gateway budgets,
  with a cumulative spend chart drawn like the Overview spend chart
- **Imported sessions**: usage pushed by agent hooks (`POST
  /api/v1/usage/ingest`, for example Cursor or Codex) is listed per session
  with a readable title: the title the hook sent, else the first user message
  of an opt-in transcript, else one built from source, model and start time.
  Each row links to the agent it is attributed to and to the session on the
  Sessions page. Anthropic and Copilot imports are daily totals per person,
  so they appear on the Copilot and Claude Code tab, not as sessions
- **Session drill-down**: jump from a cost row into the runtime session timeline

![Cost > Spend with daily spend and budget health](../../assets/screenshots/guide/cost.png)

Enterprise accounts can additionally configure budget policies and model price overrides from the same area when the billing plugin is enabled. See [Enterprise Billing & FinOps](../integrations/enterprise-billing.md).

---

## Budget Enforcement

Core enforcement happens **before upstream dispatch**:

- account-level and flow-level gateway budgets
- subject-scoped allowed-model checks

Denied calls never reach the provider.

!!! cloud "Cloud and Enterprise"
    Per-user and per-team budgets and soft and hard limit notifications need the RBAC plugin.

### Alert on estimated usage

Subscription seats and Cursor have no metered spend, so a metered budget never
reaches its warning for them. A budget on a person or a team can count
**Estimated usage** instead: all usage at API prices.

| Counted | Amount |
|---------|--------|
| Metered gateway calls | Their recorded cost |
| Calls on a subscription | What the same call costs at API prices |
| Cursor usage, from the hooks or an import | Cursor's own charge, or the tokens at API prices when there is no charge |

The amount is an estimate, not a bill. The console, the email and the API
(`basis: "api_equivalent_estimate"`, `current_estimate_usd`) all say so, and it
is never added to metered spend.

- **It only alerts.** It has no hard limit and never refuses a request. To stop
  spend, set a metered budget as well: both can exist for the same person.
- **One alert per period.** Each recipient gets one message when the estimate
  passes the soft limit, usually within seconds, through the same notification
  route as other budgets.
- **A team counts its current members.** When somebody joins or leaves, their
  usage in the running period moves with them.
- **Cursor usage is counted once.** On a day (UTC) when the Cursor hooks reported
  usage, an import adds nothing for that agent. It adds the other days.
- **Usage without a known price is not counted**, so the real figure can be
  higher. Usage from before the upgrade that added this budget is not counted
  either: the first period can be too low.
- **Other pushed usage is not counted**, for example Codex sessions sent by a
  hook. Route that agent through the gateway to count it.

It needs the same plan as other per-user and per-team budgets.

---

## Related

- [Session Optimization](../cost/session-optimization.md)
- [AI Model Gateway](model-gateway.md)
- [Runtime Sessions](runtime-sessions.md)
- [Enterprise Billing & FinOps](../integrations/enterprise-billing.md)
- [What Preloop includes](../functionality.md)

## Subscription fees

**Total cost** adds metered spend and subscription fees in USD. Imported usage
stays separate. Budgets still apply to metered spend.

| Figure | What it measures |
| --- | --- |
| Metered spend | Priced gateway usage in the selected range |
| Subscription fees | Entered or dated list prices accrued over those days |
| API-equivalent estimate | What covered subscription requests might cost at API rates |

Each UTC day gets the monthly amount divided by the days in its month.
Rolling ranges charge only the portion of the first and last day in the range.
An annual price contributes one twelfth each month. The start and cancellation
dates both count. A $200 subscription active for the last seven days of
November contributes $46.67. Preloop keeps other currencies separate and
flags missing prices. Tax, discounts and credits are unknown, so use the
provider invoice to reconcile actual charges.

Choose **Include subscription fees** to see a separate series in the chart.
The seat assignee carries the full fee. Vacant seats appear as **Unassigned
seats**. Fees are outside the per-agent and pull request breakdowns.
