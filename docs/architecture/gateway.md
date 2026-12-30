# OpenAI-Compatible Model Gateway

Editions: Preloop (open source). Contributor documentation for this repository.

Managed runtimes send model traffic through Preloop's OpenAI- and Anthropic-compatible gateway. This chapter covers gateway ingress, accounting, budgets, and the runtime session identity layer used for browsing and audit.

Dedicated `gateway` processes install plugin request dependencies and run `on_gateway_startup` / `on_gateway_shutdown` hooks. A required gateway startup hook failure prevents serving traffic. API routes and API-only background workers remain in the `api` / `all` process. Plugins without gateway-specific resources inherit no-op lifecycle hooks.

## OpenAI-Compatible Model Gateway

For strict hosted reviews, the runtime key and recorded route identify calls
whose gateway events must omit message bodies and previews. This filtering
precedes storage and realtime delivery. Tool evidence is collected separately
for publication checks and can contain source code. Strict reviews skip
gateway search indexing and automatic session summaries.

*   **Purpose:** Centralize model traffic from managed runtimes behind Preloop control.
*   **Ingress:** `GET /openai/v1/models`, `POST /openai/v1/chat/completions`, `POST /openai/v1/responses`, `POST /openai/v1/embeddings`
*   **Additional Client Compatibility:** `POST /anthropic/v1/messages` for Anthropic-format clients such as `Claude Code`
*   **Subscription-OAuth Passthrough:** Anthropic-protocol requests backed by a Claude Code subscription-OAuth credential bypass the LiteLLM transcode and are forwarded to Anthropic verbatim (system block array, `cache_control` markers, and client `anthropic-beta` flags preserved; merged with the OAuth beta flag). The upstream validates the structural shape of subscription-OAuth requests, and the transcode would destroy it. Budget preflight, governance tool-stripping, attribution, and usage accounting still run on this branch; API-key and OpenAI-protocol traffic keep the LiteLLM path.
*   **OpenRouter request controls:** The chat-completions translation forwards Responses `reasoning.effort` as OpenRouter's native `reasoning.effort` (without the Responses-only `summary` field). A chat-style `reasoning_effort` takes precedence when both are present. If the client omits an output cap, registered model parameters supply it. Both request and model defaults use `max_completion_tokens`, then `max_output_tokens`, then `max_tokens`; any explicit client cap wins over model defaults.
*   **Responses failure diagnostics:** Transcoded streams retain the upstream generation ID, finish reason and received usage even when the response fails. The client-facing Responses ID remains separate. Usage metadata records only effective `max_tokens` and `reasoning_effort` after alias/default resolution, never credentials or the full upstream request. An output-budget error includes the gateway request ID and these effective controls so a missing client limit can be traced to its registered default. Reasoning tokens are part of the output allowance, not an additional allowance. Adapter-reported counters are preserved; a reasoning count greater than the output total is marked `reasoning_tokens_exceed_output_tokens` in `usage_warnings`, rather than silently clamped or added to the total. This flag does not establish whether inconsistent data originated upstream or in adapter normalization. The gateway does not automatically raise the configured allowance or flow timeout.
*   **Native Responses Passthrough:** `POST /openai/v1/responses` forwards to the upstream's own `/responses` endpoint whenever the upstream is OpenAI-shaped (LiteLLM `openai/<id>`: BYOK OpenAI, `openai-compatible`, custom endpoints) and authenticates with an API key, instead of transcoding the request into a chat-completions call. The transcode dropped `instructions`, `reasoning`, `include`, `store` and `prompt_cache_key`, forced Codex tool shapes through `codex_tool_compat` flattening, and could not work at all against upstreams that implement Responses but not chat completions (measured: OpenCode Zen). Non-streaming responses and SSE frames are relayed verbatim, with a side parser collecting response id, usage and assistant text for accounting. Upstreams with no Responses endpoint are detected from a 404/405/501 and remembered per base URL (15 min TTL), so chat-completions-only deployments fall back to the transcode with no configuration; `meta_data.gateway.responses_api` (`auto` default, `native`, `transcode`) pins the choice. OpenRouter stays on its LiteLLM adapter because that adapter carries usage accounting and app attribution. Budget preflight, governance tool-stripping, attribution, response policy and usage accounting all run on this branch; message-level context optimization does not, for the same payload-fidelity reason as the Anthropic passthrough.
*   **Embeddings:** `POST /openai/v1/embeddings` takes the standard OpenAI embeddings body (`model`, `input`, optional `dimensions` / `encoding_format` / `user`), resolves and authorizes the model through the same account-scoped alias resolution as the completions routes, and returns the upstream vectors unchanged. Kill switch, budget preflight, retry ownership and usage accounting all run on this branch, so one embeddings call lands one `ApiUsage` row with its account, key, model, prompt tokens and catalog-priced cost; an embedding model missing from the price catalog records `cost_source='unpriced'` with a NULL cost, never a silent $0. There is no streaming variant and no tool handling. API-key and ambient (Bedrock) credentials are supported; subscription OAuth is not, because no subscription upstream exposes an embeddings endpoint. The stored ledger/event copy of the response keeps the model, usage and the count and width of the returned vectors, not the float arrays themselves.
*   **Runner-served Responses:** Runner-bound local models use the same Responses-to-chat translation, including Codex tool restoration and usage accounting, over the bounded runner transport. They never probe native Responses or fall back to backend HTTP access; see [runner-proxied local models](runner-local-models.md).
*   **OpenCode Client Identity:** Native Responses forwarding to the verified OpenCode Zen endpoint preserves a bounded allowlist of the caller's actual `User-Agent` and `x-opencode-*` identity headers. It never invents missing OpenCode identity or forwards the caller's credentials, cookies or hop-by-hop headers. Upstream authentication remains model-specific. Other destinations retain Preloop attribution. This preserves the original client identity for provider eligibility checks; it does not override the provider's free-tier policy.
*   **Hosted OpenCode Protocol Selection:** Gateway models retain their API protocol in OpenCode's per-model provider registry, including primary work and title generation. `meta_data.gateway.responses_api=native` selects the Responses adapter for upstreams eligible for native gateway forwarding; `transcode` retains chat completions. Auto mode includes an endpoint-scoped snapshot of OpenCode Zen Responses models from [models.dev](https://models.dev/api.json). The canonical endpoint, source, snapshot date and 90-day review interval are named constants in `model_api_protocol.py`. A process logs one maintenance warning when auto-selection consults an overdue snapshot; age never changes routing, and CI uses deterministic dates without fetching the live catalog. Refresh by reviewing the `opencode` provider, selecting models whose effective SDK is `@ai-sdk/openai`, and updating the model set and snapshot date together. Unknown models keep the chat adapter, so one authorized inventory can contain both protocols. Explicit protocol overrides bypass the snapshot and support new models or separately verified endpoints; endpoint mirrors are not assumed to share capabilities. CLI onboarding and direct-provider OpenCode configuration retain their existing behavior.
*   **Retry Ownership and Error Reporting:** The gateway owns a bounded retry budget for transient provider failures; nested LiteLLM and SDK retries are disabled per gateway call. Connection failures, timeouts, overload and opaque upstream 5xx remain eligible for recovery. Explicit protocol incompatibility is a terminal `upstream_protocol` HTTP 400, and native Responses retains raw failure status and `Retry-After` until final normalization. A hosted model the deployment never gave an operator tariff is a terminal `hosted_tariff_unconfigured` HTTP 503: it is 5xx-shaped but nothing upstream was contacted, so the gateway attempts it once, the usage row records the configuration class rather than `upstream_error`, and agent harnesses read it as a configuration failure instead of a provider outage worth resuming. A request the gateway cannot translate is a terminal `gateway_translation_error` HTTP 500: it is deterministic and nothing upstream was contacted, so the gateway attempts it once, raises no provider alert, and the usage row records the translation class rather than `upstream_error`. Once streaming output has been emitted, the gateway never replays the request; existing flow reconnect/resume behavior is unchanged. Automatic Sentry OpenAI SDK captures are filtered only for recognized upstream status/connection exceptions inside a gateway-owned attempt. Final classified failures remain in gateway usage/events and admin alerts; unowned SDK calls and local application errors remain reportable.
*   **DeepSeek Responses Reasoning Continuity:** For resolved `deepseek` provider rows using chat transcode, provider `reasoning_content` is carried as an opaque Responses `reasoning` item with an empty summary and Fernet-encrypted `encrypted_content`. Both complete responses and SSE output-item events preserve it. Replayed items are bound to the authenticated account, resolved model/configuration, and stable tool-call IDs, so Codex namespace/freeform translations do not break continuity. The gateway reconstructs the assistant tool turn and restores the original provider field. Encryption uses the existing shared deployment key and works across gateway replicas without an in-process history cache. Encrypted items have a 4 MiB ASCII envelope limit, checked before decryption, and no short expiry that would break delayed continuation. Original assistant text is checked when reconstructing a tool turn. Malformed or cross-scope items fail with `invalid_reasoning_content`; they never downgrade to a fallback. Only legacy DeepSeek assistant turns without preserved reasoning receive the provider-compatible empty field, which cannot recover reasoning already lost by an older gateway. Existing supplied content is retained. Native Responses passthrough and other providers keep their existing behavior. Clients must replay the opaque output items alongside tool results, following the [Responses reasoning contract](https://developers.openai.com/api/docs/guides/reasoning).
*   **Model releases** — `preloop.services.model_release` parses Anthropic, OpenAI and Google identifiers into provider group, family, version and preview flag; any other identifier matches exactly. `preloop.services.model_allowlist` evaluates one governance scope at a time from its `allowed_models`, `denied_models` and `follow_new_releases`: a versioned entry is a minimum release for scopes that follow, a block also holds back later releases, and previews never follow. A request must pass every scope. The stored lists are never rewritten. The CLI has a copy of the parser, and both read `backend/tests/fixtures/model_release_vectors.json`. [Subject-scoped governance](../guide/concepts/subject-scoped-governance.md#new-model-releases-and-blocked-models) describes the settings, and [Claude Code enrollment](../guide/clients/claude-code.md#how-claude-releases-are-selected) the native selectors and managed pins.
*   **First use order** — A model the catalog does not know is checked against the model rules and the account's invoke rule before anything is stored, for Claude, Codex and API-key credentials alike. A refused request leaves no catalog row. An agent that does not follow new releases gets no first-use registration unless its own list names the model. The first admission of a followed release writes one `ai_model_release_admitted` audit row.
*   **Claude first use** — With `model_gateway_claude_family_autoregister_enabled` (default on), a new subscription model shares the authorized credential secret and gets a managed-agent binding. The gateway forwards a context marker such as `[1m]` and meters the base release. With `model_gateway_claude_family_autoregister_verify_upstream` enabled, Anthropic's `GET /v1/models/{identifier}` returning 404 blocks registration. A 200 marks the model verified. Inconclusive OAuth responses allow registration marked unverified. Positive answers are cached for 24 hours and rejections for ten minutes. Native API-key registration requires a bound older family member, an unambiguous credential and a positive verification.
*   **Codex ChatGPT-OAuth Cache Affinity:** Requests to `chatgpt.com/backend-api/codex/responses` relay the client's Codex routing headers verbatim when present and printable: `session-id`, `thread-id`, `x-client-request-id`, `x-codex-turn-state`, `x-codex-window-id`, `x-codex-turn-metadata`, `x-codex-parent-thread-id` and `x-openai-subagent`. ChatGPT keys prompt-cache affinity on `session-id`, so when a client sends none, Preloop sets it to the body's `prompt_cache_key` (as the Codex CLI does). The upstream `x-codex-turn-state` response header is returned to the client on `/openai/v1/responses` (streaming and non-streaming), so Codex can replay it within a turn. Preloop still identifies itself (`originator: preloop`, `User-Agent: Preloop/1.0`), never relays the ingress credential, and does not add `prompt_cache_retention`.
*   **Codex Upstream WebSocket (opt-in, #1454):** With `CODEX_UPSTREAM_WEBSOCKET=true`, Codex ChatGPT-OAuth calls go to `wss://chatgpt.com/backend-api/codex/responses` over one warm socket per (account, `session-id`) in each pod. Clients still talk HTTP, and every hook (policy, redaction, audit, budget, tool activity, cross-chat, operator notes) runs on the full body first. After the hooks, the body is diffed with the Codex CLI's rule. When the thread only grew, Preloop sends `previous_response_id` plus the new items; otherwise it sends the full input. On `previous_response_not_found`, a closed socket, the 55-minute age cap or an auth change, Preloop opens a new socket and resends the full input. A refused handshake falls back to HTTP for that session for `CODEX_UPSTREAM_WEBSOCKET_HTTP_ONLY_SECONDS` (default 600). Each pod keeps at most `CODEX_UPSTREAM_WEBSOCKET_MAX_SOCKETS` warm sockets (default 256, least recently used evicted first, never one in use) and closes a socket after `CODEX_UPSTREAM_WEBSOCKET_IDLE_SECONDS` idle (default 600). Usage rows record `transport` (`ws`/`http`) and `ws_mode` (`incremental`/`full`). The boolean `codex_upstream_websocket` key in an account's `meta_data` overrides the global setting either way, for example `UPDATE account SET meta_data = jsonb_set(coalesce(meta_data::jsonb,'{}'), '{codex_upstream_websocket}', 'true')::json WHERE id = '<account id>';`. Sockets live in pod memory, so with several API pods, route the `/openai` path with session affinity on the `session-id` header; otherwise most calls start a full resend on a new socket.
*   **Codex Upstream WebSocket, per-model override (#1524):** An `openai-codex` model can override the transport on its own with the boolean `codex_upstream_websocket` key in its `meta_data`. The model setting comes first, then the account setting, then the global `CODEX_UPSTREAM_WEBSOCKET`; the key is ignored on other providers. To set it without database access, call `PUT /api/v1/ai-models/{model_id}` with `{"codex_upstream_websocket": true}` (or `false`, or `null` to remove the override). The server merges the key into the stored `meta_data`, so the gateway block and other keys stay as they are. The CLI equivalent is `preloop models codex-ws <model-id> on|off|inherit`. Each Codex usage row records `ws_override_source` (`model`, `account` or `global`), and `GET /api/v1/account/gateway-usage/search` items return `transport`, `ws_mode` and `ws_override_source` as top-level fields.
*   **Codex ChatGPT-OAuth Model Fidelity:** Codex CLI onboarding imports the models present at onboard time onto `openai-codex` rows sharing a single ChatGPT OAuth secret. Codex's `/model` picker is built into the CLI, so a newly shipped identifier (e.g. `gpt-6-astra`) can be selected before the Preloop catalog knows it. `preloop models sync` cannot list against those credentials. Unknown `gpt-*` / o-series / `chatgpt-*` identifiers requested over a Codex subscription-OAuth credential are lazily auto-registered against the same secret and bound to the requesting managed agent (`model_gateway_codex_family_autoregister_enabled`, default on); OpenAI remains the authorization boundary, and subject-scoped `allowed_models` checks still apply.
*   **Unpriced Hosted Models Are Not Offered:** When the hosted metering plugin is loaded (billing enforcement on), `GET /api/v1/ai-models`, which feeds every model picker, omits deployment-provided hosted models the plugin's `selectable(model)` hook rejects, typically rows whose `meta_data.hosted_metering.text_context_bound_verified` is not `true`. A model that would be refused with `hosted_tariff_unconfigured` is therefore not offered at selection time. Platform admins still receive these rows with `unpriced: true`, shown with an "unpriced" badge on the models page, and the hook failing open (the row stays listed) if it raises, so an operator can find and fix the gap (`scripts/initialize_hosted_launch.py --check-models` reports the same condition). Without the plugin, or with a plugin that has no `selectable` hook, every model stays listed. The models overview page is unchanged.
*   **Streaming:** Supports SSE streaming for chat completions and responses.
*   **Authentication:** Reuses short-lived runtime bearer tokens while preserving `ApiKey` context and runtime-principal metadata.
*   **Stored subscription identities.** Each account has provider subscriptions, seats and credential references. A new subscription login gets a placeholder seat in its upload transaction. The API process claims pending or rotated logins in the background, releases the database lock before a Claude profile call, and checks the credential version before saving the result. Codex identities come from the stored account id and token labels. The subscriptions endpoint reads quota, agents and models in batches and exposes the grouping under `view_cost`.
*   **Claude organization seats:** On `/anthropic/v1`, a Claude subscription OAuth bearer with a valid signed `X-Preloop-Claude-Org` header is resolved with Anthropic's OAuth profile endpoint and cached by token digest. The profile must match the connection's organization. The binding key supplies the account and governance scopes, and the seat becomes a gateway subject by email. Native Claude model IDs can run without an inventory row. Preloop sends only the verified seat token to Anthropic, applies the applicable allowlists and budgets, and meters usage by seat and model alias. Refusals tied to a known connection appear in the model gateway audit timeline. See `preloop.services.gateway_claude_seat_auth`.
*   **Claude organization devices:** With discovery on, the connection holds an org enrollment key (`enro_`, scope `enrollment:org_device`) that the pasted block hands to the Preloop plugin on every seat. The plugin trades it at `POST /api/v1/claude-org/devices/claim` for a device token (`cod_`, scope `claude_org:device`) bound to one `claude_org_device` row per (connection, device, OS user). Each credential reaches only its own routes (`key_scopes.claude_org_route_allowed`). A claim starts `claimed`; a routed seat request carrying the same `X-Claude-Code-Session-Id` for the same email sets `verified`, a different email sets `rejected` and retires the token. Rotation keeps the previous key for seven days; disabling or deleting the connection retires both credential kinds. See `preloop.services.claude_org_devices`. The device token posts the plugin's extension listing to `/claude-org/devices/report`; `preloop.services.claude_org_plugin_report` rebuilds it as a discovery report for one Claude Code application (fingerprint = the device's CLI fingerprint once linked, else its `plugin_device_ref`; profile = its `user_ref`), so Compliance rows, removals by `kind_completeness` and fleet findings are the CLI's. The response carries the connection policy (`bootstrap_mode`, `hook_fail_mode`, opt-out, cache age) and the `bootstrap.action`. `/claude-org/devices/decisions` serves `preloop.services.extension_decision_set`: empty unless the account denies unapproved extensions at runtime, else one allow or deny line per Claude Code approval, as tab-separated text for the shell layer or JSON with pins for the CLI, with the revision as its ETag. Once a device has a runner, plugin reports store no rows. When the plugin cannot run, the enrollment key can submit a host-level install failure to `POST /api/v1/claude-org/devices/plugin-missing`. The console shows these separately from claimed devices.
*   **Database connection lifetime:** HTTP bearer authentication runs in one database worker and releases its owned session after preserving scalar auth state. Credentials and revocation are still checked on every request. Request and response policy reads also release their lookup transactions before provider or approval waits. The streaming buffering gate reloads current rules at the first stream pull, including rules added during request approval or provider setup. Required final checks on buffered output reload current policy again. An unavailable initial stream check closes its upstream resource, sends a protocol-specific error without model output and records a failed request. Internal callers retain ownership of their sessions.
*   **Accounting:** Persists token usage and estimated cost in `ApiUsage`, including first-class cache-read/cache-creation/reasoning token columns, `currency`, and provenance markers (`cost_source`: override | model_config | provider | catalog | subscription | reconciled | unpriced; `usage_source`: provider | estimated | partial). When the upstream reports the request's actual cost in its usage payload (OpenRouter usage accounting: `usage.cost` / `usage.cost_details.upstream_inference_cost`; the gateway requests it via `usage: {"include": true}` on OpenRouter-bound requests), that figure is authoritative over catalog estimates and the row is tagged `cost_source='provider'`. Historical rows that predate usage accounting can be repriced from the provider's daily activity ledger via `scripts/backfill_openrouter_ledger.py` (`OPENROUTER_ACTIVITY_KEY` env var, dry-run by default): each day's ledger total is allocated across that day's unpriced rows proportionally by tokens and tagged `cost_source='reconciled'` with an audit marker in `meta_data`: labeled approximations, deliberately distinct from per-request `provider` figures. Streaming requests always request the provider's final usage chunk (`stream_options.include_usage` is injected upstream; the synthetic chunk is stripped from clients that did not opt in); usage payloads split across chunks are merged, client disconnects record partial usage at status 499, and a local tokenizer fallback (`litellm.token_counter`) estimates tokens when a provider reports none.
*   **Budget rollup transaction:** Priced usage and every account, subject, model, and period spend bucket commit together. The CRUD layer performs one ordered PostgreSQL batch upsert and leaves the commit to usage recording, so a failure cannot publish a partial set of counters. This reduces transaction overhead without changing preflight budget checks: concurrent requests can still pass a check before their eventual spend is recorded. Atomic reservation and retry deduplication are separate guarantees.
*   **Budget Enforcement:** Applies account-level, flow-level, and subject-scoped allowed-model checks before upstream dispatch. Preflight input estimation uses a real tokenizer with a chars/4 fallback; OAuth-subscription-credentialed models preflight at $0.
*   **Pricing:** Default prices come from a vendored, provenance-stamped snapshot of litellm's price map (`services/data/model_prices.json`, registered via `litellm.register_model` at startup) so estimates are deterministic per release. The snapshot is kept small on purpose: Preloop-routed providers only, modes the gateway serves only (chat, responses and embeddings; no image/audio/video models, and embedding rows without a per-token input price are left out so a per-query multimodal model records as unpriced rather than $0), past-deprecation entries dropped, entries priced only through `tiered_pricing` vendored at their lowest published tier so a tier-only row is not stored priceless, fields stripped to pricing essentials; `scripts/update_model_prices.py` is the standardized refresh path (fetch → review diff → commit, with a `--check` CI staleness gate). Alibaba Cloud Model Studio USD sites use a Singapore International seed plus a live native `GET /api/v1/models` overlay (`alibaba_pricing` / `alibaba_price_catalog`) instead of the LiteLLM `dashscope/` map. The snapshot only changes on deploy, so every process also refreshes the upstream map at runtime (`model_price_catalog.PriceMapRefresher`, started with the app and the NATS worker): on startup and every `MODEL_PRICE_MAP_TTL_SECONDS` (~6h) it downloads the map and registers new and changed prices over the snapshot, skipping operator-reviewed prices (`preloop_price_provenance` from the reviewed feed) and the snapshot's first-party Moonshot/z.ai overlay rows. Models still missing self-heal on a miss: an `unpriced` usage row, or a preflight denial for a model without a price, triggers a one-shot background lookup against the same cached map (`model_price_catalog.schedule_price_lookup`) that registers the price and re-prices the triggering row; failed downloads back off (`MODEL_PRICE_MAP_FAILURE_BACKOFF_SECONDS`, ~15m), and unknown model names are negative-cached (~24h) so the same model never triggers repeated lookups. `model_price_live_lookup_enabled` gates both paths. Each fetch logs one line (`Model price map fetch: source=... outcome=...`, with entry count and sha256 on success) and each negative-cache insertion logs one WARNING naming the alias by namespace and hashed token (raw model names are never logged; compare against `_model_log_token(<alias>)`); `/health` reports the last fetch time, outcome and entry count under `model_price_map`. Model-name resolution normalizes Bedrock region prefixes (`us.`/`eu.`/…) and trailing date stamps. Account-scoped price overrides win over the catalog (resolved once, via `services/pricing_overrides.py`, for the record path, budget preflight, execution metrics, and tool stats) and support per-token-type prices, fixed request fees, discounts, prepaid balances, effective-date ranges, and non-USD currencies via an explicit `fx_rate_to_usd` (all stored costs remain USD). Requests routed over subscription OAuth credentials (Claude Code Max, ChatGPT/Codex) record $0 spend with the API-equivalent value kept in metadata. Unknown models record `NULL` cost tagged `unpriced` and are surfaced in the Cost overview; the Enterprise reprice endpoint (`POST /api/v1/billing/cost/reprice`) re-derives historical costs from stored tokens against current prices (analytics-only; budget spend is never rewritten).
*   **Rate-Limit Telemetry:** Provider rate-limit headers observed on gateway upstream responses (`Retry-After`, `anthropic-ratelimit-*`, `x-ratelimit-*`) are parsed by `services/rate_limit_telemetry.py` and persisted on `ApiUsage` (`rate_limit_retry_after_ms` column plus a verbatim header snapshot in `meta_data["rate_limit"]`). 429s are subtyped transient vs quota-exhausted (delegating to the shared upstream-error taxonomy when available, with a labeled heuristic fallback). `GET /account/gateway-usage/rate-limits` aggregates 429 counts, provider-advised blocked time, and the latest per-model headroom snapshots for the Console's Rate Limits & Headroom panel; every reported number echoes an observed provider response, nothing is estimated.
*   **Admin Alert Throttle:** Individual upstream disconnects are logged and returned as gateway/SSE errors without emailing admins. Other final 5xx failures reserve one notification per quiet window in NATS JetStream KV. General availability failures from the same public provider and canonical endpoint share a budget across accounts, models, failure classes and upstream 5xx statuses. The alert describes a representative failure; detailed usage/error attribution remains unchanged. Credential, quota and rate-limit failures retain granular incident keys; private/local endpoints and endpoint-less generic adapters keep account/model isolation. Keys are hashed and omit exception messages and credential-bearing URL parts. `GATEWAY_ERROR_ALERT_INTERVAL_SECONDS` sets the window (default 300; finite positive seconds, otherwise the default). Each process applies the same budget locally before queueing, bounding broker work during broad outages. Suppression counts cover only that process's previous local window, not fleet totals. The bounded notification worker (32 queued/running notifications) performs reservation and delivery, so requests never wait on NATS or notifications. A dedicated running event loop owns a reusable NATS connection and current KV handle, keeps heartbeats active while idle, and closes stale clients before reconnecting on a later eligible alert. Reservations have a one-second deadline and separately bounded connection cleanup; shutdown rejects late work and closes the client before stopping the loop. NATS atomically creates the key; broker TTL expires it without relying on gateway clocks. Buckets are separated by interval configuration, retain one revision, and cap storage at 4 MiB per bucket. A broker outage or full bucket falls back to the reserved local budget, temporarily permitting one alert per process per notification budget/window. Local state caps active budgets at 4096; saturation drops new ones until slots expire. Failed delivery or a full queue consumes its reservation to avoid notification retry storms.
*   **Context Optimization:** Subject-scoped request-context optimization on the hot path (`services/context_optimization.py`): repeated-prefix dedupe, noise stripping, and tool-result caps applied before upstream dispatch, with evidence-grounded savings attribution.
*   **Observability:** Emits normalized model-call events with redaction-aware request/response payload capture, provider-neutral conversation previews (up to `MODEL_GATEWAY_MAX_PREVIEW_CHARS`, default 32768), content stored once per call in `gateway_call_body` with tool definitions and system prompts shared in `gateway_request_context` (see `docs/operations/gateway-activity-storage.md`), prompt-cache token breakdowns, and optional indexing into a gateway search corpus (`MODEL_GATEWAY_AUTO_INDEX_INTERACTIONS`). Session content is also chunked into a session-scoped search corpus as each source row is written (gateway interaction, transcript message, tool call, operator note, session summary; flow logs have a writer but no call site yet). Stored chunk text is gated by `MODEL_GATEWAY_CAPTURE_CONTENT`; `SESSION_SEARCH_INDEX_ENABLED` disables the session corpus writes. Optional OTLP export (disabled by default) emits OpenTelemetry GenAI spans whose `gen_ai.conversation.id` matches runtime session identity; see `docs/guide/observability-otlp.md`. Export errors are logged and never fail the user-facing request.
*   **Session Summaries:** The gateway is the only writer of `runtime_session.summary`. After successful agent calls 1, 10, 20, ... in a session it asks the account's summary model for a one-sentence summary (see [Automatic session summaries](#automatic-session-summaries)). That call passes the same budget and plan checks as client traffic and writes its own usage row on the session, tagged `meta_data.purpose = "session_summary"`. Those rows count toward spend and budgets and appear in the session's request list. They are left out of agent-traffic counts, including the summary cadence, and are not indexed or emitted as session activity. A refused, failed or empty attempt keeps the last summary and stores the reason in `summary_failure_reason` (`budget_denied`, `plan_refused:<status>`, `provider_error:<status or class>`, `provider_unreachable`, `timeout`, `output_budget_exhausted`, `empty_output`, `no_default_model`). It is not retried until the next cadence point. Imported usage may set a client-supplied summary only while the field is empty.
*   **Debug Surface:** Flow execution-scoped gateway events can already be queried via the flows API, runtime-session explorers can query recent session activity directly, and the operator dashboard can aggregate active sessions, recent tool calls, and daily model spend.
*   **Managed Agent Onboarding:** External agents such as OpenClaw can be enrolled so local model traffic is rewritten onto this gateway while local MCP configuration is narrowed to Preloop-managed proxy access.

### Automatic session summaries

`session_summary_setting` holds one row per account that changed the setting or
had a failed attempt. No row means on, with the account's default model.

*   **Off the request path.** While recording an agent call the gateway only
    decides whether a summary is due: the private-review and per-key opt-outs,
    the call count, then the account switch. It then submits a job to
    `services/session_summary_queue.py`, a bounded in-process queue with its own
    threads and database sessions. A full queue drops the attempt. Jobs waiting
    when a process stops are lost; the next cadence point tries again.
*   **Model.** `crud_session_summary_setting.resolve_model` returns the chosen
    model while it is one of the models usable for server-side generation, and
    otherwise the account's default model with the reason.
*   **Time limit.** One attempt, retries included, ends after
    `SESSION_SUMMARY_TIMEOUT_SECONDS` (20 by default).
*   **Automatic switch-off.** Every ended attempt updates
    `consecutive_failures` under a row lock, so replicas count together and
    exactly one of them switches summaries off at
    `SESSION_SUMMARY_FAILURE_THRESHOLD` (5 by default). A success resets the
    count. Attempts that began before a person turned summaries back on do not
    count.
*   **Notice.** The Inbox row is derived from the setting, so there is one
    however many attempts failed, and turning summaries on removes it.

### Flow session summaries

Select **Disable automatic gateway session summaries** in the flow editor or
set `agent_config.disable_session_summaries` to `true`. This applies to
requests made with the flow runtime key and host-profile requests carrying
a verified `X-Preloop-Execution` marker. Unmarked host requests still use
the host key's own settings. The gateway skips the summary step before
reading prior messages or selecting a model. No substitute summary model is called. Strict
review routing always disables the same step.

The controller saves the decision at admission. Retries, continuations and
native review recovery retain an opt-out even if a later edit turns summaries
back on. An explicit `false` restores the default for new admissions. Wait
until all API, gateway, worker and console instances have upgraded before
using this setting. Already-issued tokens and stored summaries are unchanged.

This setting is specific to automatic gateway session summaries. It does
not change primary model routing, content capture, retention, approval
descriptions, tool evidence or calls made using other credentials.

## Runtime Session Identity

Claude subagent lifecycle hooks use the same parent-plus-child source identity
as gateway requests. They retain explicit roles and close or resume turns
without ending the conversation. `SubagentStop` finishes the child's current
turn without setting `ended_at`; `SubagentStart` opens its next turn. The console
list and detail header link parent and child sessions and show a finished child
turn as `Turn finished`. Missing historical roles and turn ends remain unknown.

*   **Purpose:** Provide a shared identity layer for browsing, auditing, and searching managed runtime sessions across both flows and onboarded external agents.
*   **Current Implementation:** A new additive `RuntimeSession` layer now uses flows as the first session source, bridged through `runtime_session_id`, `flow_execution_id`, runtime-principal metadata, and optional `agent_session_reference`.
*   **Runtime session auto-summary:** After successful gateway calls 1, 10, 20, ... of a session (not for Claude seat traffic), the account's summary model writes a one-sentence `runtime_session.summary`. Input is capped at 12,000 characters (oldest recent interactions dropped first) and output at 1,024 tokens, so reasoning models have room for their hidden pass. An attempt that yields no text keeps the last good summary and stores a reason in `summary_failure_reason`, returned on runtime session responses. Logic lives in `services/runtime_session_summary.py`.
*   **Session search corpus:** Writes land next to each source row. A session title or summary persisted by the plugin title hook, usage-import metadata, or a gateway auto-summary writes one `session_summary` chunk. Content capture gates stored text; `SESSION_SEARCH_INDEX_ENABLED` stops new writes without a restart. Clearing a title still drops its stale chunk so the corpus cannot keep answering with text the session no longer carries.
*   **Current Explorer Surface:** Account-scoped runtime session list/detail endpoints now expose recent managed sessions plus their captured gateway interactions so the console can drill from aggregate usage into one session timeline. `GET /account/runtime-sessions/{id}/requests` reads per-request `ApiUsage` rows (tokens, cost, status, tool-schema attribution) to power a unified session replay with turn/delta deduplication, sortable chat view (newest-first by default, message order following the turn sort), cache-token visibility with the re-sent prompt-cached prefix collapsed inside full request context, and inline operator activity turns (`session-replay-panel`, `preloop-session-observer` in the Console). Operator ergonomics on top: keyboard navigation over turns (`j`/`k`/arrows, `Home`/`End`, `Enter`/`o` to expand), clickable summary-bar stats that jump to the most-expensive or first-failed turn, relative turn timestamps with absolute time on hover, a session list that collapses into a compact picker bar (animated, reduced-motion aware) once a session is chosen, and a deep-linkable replay mode via `?replay=` where the host view opts in (`syncModeToUrl`).
*   **Reporting Query Bounds:** Session lists combine account-scoped direct and legacy flow attribution with disjoint `UNION ALL` branches and equality joins; a request matching both identities counts once per session. Aggregation still precedes pagination to preserve usage-based ordering. Latest model/provider lookup returns one database row per displayed session. Tool-cost breakdowns project only pricing/principal fields and the `tools_meta` JSON subtree, retaining the existing newest-5,000-row reporting limit without loading unrelated request or response metadata. These reporting reads stay in the CRUD layer.
*   **Automatic Gateway Session Summaries:** The gateway optionally summarizes successful model activity using the account's chosen or default model. Failed primary requests skip this work. Summary attempts occur after the first successful call and each tenth successful call, even when an earlier summary attempt failed, so a missing summary does not cause generation on every request. The count comes from the shared CRUD layer; this cadence is not an atomic lock across concurrent requests. Optional generation uses a separate service instance to isolate retry, rate-limit and caller-identity state. Its failures remain diagnostic summary logs without main-gateway admin alerts or changes to the primary result. A successful persist also reconciles that session's `session_summary` search chunk, and a failure there never rolls back the summary row. An identical regeneration leaves `summary_updated_at` and the search chunk unchanged, matching the plugin title hook and usage-import metadata writers.
*   **Summaries & Titles:** Opt-in LLM-generated session summaries (`POST /account/runtime-sessions/{id}/summaries`) and background session titles use the plugin service registry. Session-list response callbacks reserve one initial title attempt through CRUD, close that short DB session, and submit scalar IDs to `session_title_scheduler`. Only untitled sessions with a captured opening request qualify. Request volume and quiet list refreshes never trigger retitling; a supplied harness title is preserved. The plugin owns provider work, worker DB lifetimes, and shutdown, and should generate from the opening request. A failed admitted attempt keeps the opening-prompt fallback instead of retrying on every read. Enterprise billing retains per-account daily spend caps (`billing_session_optimization_daily_cap_usd`, `billing_session_title_daily_cap_usd`).
*   **Auxiliary Model Credentials & Fallback:** Non-interactive auxiliary generations (approval summaries, session titles, policy generation, issue compliance/duplicates/dependencies) resolve model credentials through the secret service via `services/model_credentials.resolve_model_call_credentials`, so vault-backed (`credentials_secret_id`), legacy plaintext, OAuth, and ambient credentials all work; routing (`api_base`) is preserved even when credential resolution fails. Approval summaries and session titles additionally retry once against the system-wide default model when the account's model fails, bounded by a per-account, per-UTC-day cap (`PRELOOP_AUX_FALLBACK_DAILY_CAP`, default 50, enforced per process). The main gateway/completion path never falls back.
*   **Session Identity On The Wire (public semantics):** A gateway request is bound to a conversation by the FIRST of these that is present, highest precedence first:
    1.  `X-Preloop-Session-Id`: Preloop's own explicit override. Always wins, works on every gateway ingress (OpenAI, Anthropic, Gemini), and is the documented answer for any client that wants deterministic control. On a **plain API key** (one whose `context_data` carries no `runtime_principal` and no pinned `runtime_session_id`) it is also the per-request opt-in that binds otherwise sessionless traffic to a runtime session keyed `session_source_type="api_key"` / `session_source_id="{api_key_id}:{client_session_id}"`. The account and key id are part of that key, so a caller-supplied id can never adopt another key's or account's session. No header, or an invalid/oversized value, records usage with `runtime_session_id` NULL exactly as before; at most one session is created per `(account, key, id)`.
    2.  A **vendor-native session signal** the agent already sends, read only when the credential's `runtime_principal.type` identifies that agent: Claude Code's `X-Claude-Code-Session-Id` / `metadata.user_id`, Codex's `Session-Id` / `Thread-Id`, OpenCode's `X-Session-Id`. These are deliberately gated on the principal type because `Session-Id` and `X-Session-Id` are *generic* names that any intermediate proxy, load balancer, or CDN may stamp; a wrong session boundary is unrecoverable after the fact, since boundaries can never be re-derived from stored rows. A plain API key has no `runtime_principal.type`, so none of these are trusted for it and a vendor header never opts a plain key in.
    3.  `prompt_cache_key` on the OpenAI-shaped ingress. OpenAI splits the old `user` field into `safety_identifier` (stable principal) and `prompt_cache_key` (per-conversation, and explicitly "replaces the `user` field"). Agents populate it for their own cache hit rate, which makes it a de-facto convergence point. It ranks below the two above because it is a *cache* key, not an identity key: a client may legitimately share it across conversations with identical prefixes or rotate it on compaction. On a plain key it is likewise ignored for session identity, because the plain-key opt-in is explicit and header-only.
    4.  Nothing. Signal-less sources (Gemini CLI, Hermes, OpenClaw's Anthropic transport) fall through to the inactivity closer below.
    Anything read here is normalized, and a hostile or unusable value degrades to source-keying rather than being trusted. Session drill-down, Optimize and replay read the per-request `ApiUsage` rows attached to the session, so a plain-key session becomes usable for them only once it has attributed requests; a session with no captured requests stays normally replay-ineligible rather than reporting fabricated savings.
*   **Parent session lineage:** Runtime sessions carry a nullable `parent_session_id` when a harness states who spawned the turn on the wire. Two harnesses do that today: OpenCode sends `X-Parent-Session-Id` next to `X-Session-Id`; Claude Code keeps sending the parent's `X-Claude-Code-Session-Id` and adds `X-Claude-Code-Agent-Id`, so the child is keyed `<session>:<agent>` and the parent is the session the header already names. Hook ingest maps `parent_conversation_id` the same way. Chat, responses, and embeddings all pass the derived parent; an operator `X-Preloop-Session-Id` wins the session key and records no parent. Lineage is write-once: stored on create, a NULL on an already-open row is filled on a later parented turn, and a later different parent is ignored. Null means unknown (incapable harness, hostile or oversized value, or a conversation that names itself), never an error. List and detail session API responses expose `parent_session_id` with the same default. A well-formed parent id that has not been seen yet opens an empty parent row keyed the way the parent's own turns key (`{principal}:{parent}`), so a subagent that reaches the gateway before its parent's next turn still has a row to point at; that empty row is indistinguishable from a legitimately early parent until the parent itself arrives.
*   **Published Vocabulary:** For telemetry we align with OpenTelemetry GenAI's `gen_ai.conversation.id`, the only real cross-vendor standard for this concept. It is a telemetry attribute rather than a request field, so it is what we *emit and document*, while the wire-level intake is the precedence chain above.
*   **Inactivity Closer (signal-less fallback):** Without a native id, session identity would derive solely from the runtime principal, which for a durable managed-agent credential is machine-scoped and never changes, so every conversation on that machine appends forever to one row that is never `ended_at`. `runtime_session_idle_timeout_minutes` (default 720) bounds this: when the newest generation's last activity is older than the window, that row is closed **at its own last activity** (never at "now", so history is not rewritten) and the next request opens a new generation keyed `<principal>:idle-<epoch>`. It is strictly a safety net (a native session id always wins, so agents from levels 1-3 above are unaffected) and setting it to `0` disables it entirely. This is deliberately preferred over prompt-prefix inference, which was measured and rejected: two unrelated Codex sessions were 99.6% byte-identical (false merge) while one OpenCode session's consecutive requests shared zero messages (false split), i.e. it fails in both directions at once.
*   **Operator Actions:** Operators can end a session explicitly, which updates runtime state, emits audit and runtime-session events, and refreshes managed-agent summaries derived from the same principal.
*   **Target Direction:** Introduce a runtime-wide session abstraction that can represent flow executions, independent CLI/desktop agent sessions, and later enrolled workforce entities without making `flow_execution` the universal long-term session model.
*   **Session search:** Keyword chunks (`session_search_document`) are written on the same path as the source row. Optional embeddings are off until the account opts in; a bounded worker then fills vectors without sitting on the gateway request path. See `docs/operations/session-embedding.md`.

### Gateway database ownership

HTTP gateway dependencies use the request Session only as an engine binding.
Authentication creates, uses and closes its own Session in a database worker,
returning frozen user/key/OAuth identity values. The bearer, password/key hashes
and OAuth MCP credentials are not retained. Each subsequent database phase
creates a fresh worker-owned Session; request dependency cleanup cannot close it.

| Boundary | Database work and values retained |
| --- | --- |
| Authentication and model listing | Recheck bearer validity, runtime revocation, tenant scope and model bindings; close the worker Session before returning scalar results. |
| Preparation | Resolve model permissions, runtime identity and existing budget estimates. Copy the selected model's configuration and budget decision into immutable values. |
| Policy evaluation | Load current rules in a fresh short unit, then close it before detectors or approval waits. Reload rules at the initial stream pull and required final buffered-output checks. |
| Credential preparation | Re-read the selected model through CRUD, resolve its current credentials, persist refresh/rotation, and close before inference. Provider callbacks receive only the required access credentials; Codex refresh tokens stay inside this phase. |
| Provider and stream | OpenAI Chat Completions, Responses (including native passthrough and its transcode fallback), Codex, Anthropic and Gemini retain scalar model/auth/budget values. No database Session spans inference, stream pulls or retry backoff. |
| Completion and cancellation | Record usage and budget rollups through CRUD in a fresh accounting Session. Close on success or failure. Unpriced-model live price lookup is scheduled with the model id only; the lookup worker re-reads the row through CRUD on its own Session so Alibaba overlay refresh can resolve stored credentials without the HTTP snapshot carrying secrets. Repeated cancellation drains a running worker before teardown; deferred recording retains the existing local once-only behavior. |

OAuth credential rotation deliberately retains its serialized database lock
across the bounded refresh HTTP call, because concurrent single-use refreshes
would invalidate credentials. That lock ends before inference. Optional runtime
summaries release the primary accounting unit before provider I/O, use their own
credential Session and close it even on preparation failure. Already-loaded
usage/runtime rows remain local to the same synchronous accounting worker;
credential-bearing model rows are replaced with snapshots before summary I/O.

The API process also renews stored Codex logins without traffic
(`services/codex_login_renewal.py`), once half the access token's lifetime is
left. It uses the same row lock and at most one attempt per hour while the token
works. A renewal without an answer leaves the login `active`. A terminal refusal
is recorded and not repeated, and the secret turns to `error` only when the
access token no longer works. `services/codex_device_sign_in.py` replaces a login
through OpenAI's device code. Its state is an encrypted handle held by the
caller, so any replica can finish the sign-in.

Credential replacement takes the same account-scoped secret row lock and reloads
committed state before writing. Successful Claude/Codex rotations retain a bounded
history of 64 consumed refresh-token HMAC-SHA-256 fingerprints in secret metadata,
keyed with the instance secret and a purpose-specific prefix. Imports of
those tokens are rejected, including unexpired local access bundles. Terminal
provider failures are reused without resubmitting the rejected grant; transient
failures remain retryable. `preloop agents reconnect` replaces credentials in
place, clears terminal failure state, and consolidates that enrollment's legacy
split subscription model rows onto one secret. It preserves enrollment identity
and local configuration. This coordinates one Preloop instance; separate provider
grants are required for independent refresh owners on other hosts or instances.

Internal replay, optimization and other caller-owned gateways keep their original
Session and transaction boundaries. This ownership refactor adds neither atomic
spend reservations nor provider-effect/retry deduplication.

### Budget enforcement across editions

Flow requests are also checked against registered model context windows before
inference. Accounting compares cache-inclusive provider input with a text
estimate of the outbound prompt and tool schemas. A substantial deficit or an
unchanged token count on a growing conversation records
`context_truncated_suspected` on the usage row and execution. The gateway's
failure survives later agent completion messages. Native Responses accounting
ends at the terminal event, without waiting for the upstream HTTP body to close.
See [model context limits](../guide/model-context-limits.md) for thresholds and
self-hosted server configuration.

Basic BYOK spending policies run in the core gateway, including dedicated gateway
processes. Enterprise extends the same enforcer for commercial controls and
notifications; generic policies are evaluated once. A budget that cannot be
evaluated is not a budget that was exceeded: when the price catalog has no entry
for the requested model, no dollar comparison is possible, so a configured hard
limit warns instead of rejecting. The request is served, its spend counts as
zero, the usage row keeps `pricing_available=false` with real token counts, the
caller gets `X-Preloop-Warning: budget_pricing_unavailable: ...` on both
non-streaming and `stream: true` responses (the gateway resolves the model and
runs budget preflight before the SSE headers go out), and an admin is paged on
the existing unpriced-model alert path (24h per-model cooldown) so the catalog
hole gets closed. A priced model over its
hard limit is still refused. Subscription OAuth models with known zero marginal
cost remain distinct from unpriced API usage. Requests with no applicable hard
limit remain usable when pricing is unknown.

`X-Preloop-Warning` carries the non-fatal warnings a request produced, budget
first, then alias collisions, joined with ` | ` and truncated to 256 characters.
Streaming responses send their headers before the body generator resolves the
model, so that branch does not carry the header.

`X-Preloop-Usage-Id` is the id of the `ApiUsage` row a non-streaming
`/openai/v1` request wrote, so a client can find the exact row the Cost page
counts. It is absent when no row was written and on streaming responses,
whose usage is recorded after the headers are sent. `preloop models smoke`
prints it.

`X-Preloop-Runtime-Session-Id` is the runtime session a request was
attributed to. It is set on `/openai/v1`, `/anthropic/v1` and `/gemini/v1beta`
model responses, streaming included (the session is resolved before the
stream opens), and absent when the request was not attributed to a session
(for example `count_tokens`, model listing, or a plain key without
`X-Preloop-Session-Id`). CORS exposes it to browser callers. The companion
`GET /api/v1/runtime-sessions/resolve?client_session_id=<key>[&create=true]`
returns `{runtime_session_id, created}` for the key a client sends as
`X-Preloop-Session-Id`, using the gateway's own keying (pinned session, then
`<principal>:<key>`, then `<api_key_id>:<key>`), never an idle generation, and
only within the caller's account (404 otherwise). With `create=true` it creates
the row exactly as the gateway's first request would. It authenticates with
the gateway bearer. Adapters use it so browser steps and model turns land on
one session without `PRELOOP_RUNTIME_SESSION_ID` (#1358).

Checks estimate cost before dispatch; they do not reserve spend atomically.
Concurrent calls can pass against the same remaining balance and exceed a limit
when usage is recorded. These controls do not promise an exact concurrent ceiling.

Policy evaluation fetches account-scoped candidates once and resolves a managed
agent or its owner only when a matching policy type requires that attribution.
Legacy model-ID and model-alias policy rows remain enforced against the model's
canonical spend bucket. User-scoped policies apply to spending attributed to
agents owned by that user; they do not cover every directly authenticated call.
An alias rename preserves legacy model-ID policy applicability to the current
model bucket; it does not migrate historical spend from the former alias.
New explicit alias-scoped policies must name an enabled gateway model available
to the account. Existing account/agent/API-key alias policies remain readable
if that alias is later renamed or disabled, but do not follow the model to its
new alias. Review and explicitly replace those policies when changing model
routing. Listing policies never rewrites aliases or historical spend.

### Budget checks and Inbox notices

Before admitting a priced request, the gateway checks projected spend for each
applicable UTC period. Reaching the warning threshold triggers a warning.
Only a projection above the hard limit blocks the request.

Existing policies keep their extension sender until an administrator confirms
a reviewed budget change. Under reviewed delivery, Preloop records each
threshold crossing once per policy, period, threshold kind and destination.
The Inbox shows these durable notices alongside recorded spend. API workers
lease email and mobile deliveries and retry failed channels independently.

A reviewed historical correction binds a UTC window to its rate revision and
usage rows. Applying it leaves provider charges and gateway spend counters
unchanged.

### Per-execution ceilings

`BudgetPolicy` bounds an account, flow, API key or agent over a period; it does
not bound one run. A flow can additionally set
`agent_config.limits.{max_total_tokens,max_usd,max_turns}`. The runtime API key
minted for a flow run carries its `flow_execution_id`, and every gateway
request is attributed to that execution, so before forwarding a request the
gateway sums the run's own usage (`api_usage.action_type='model_gateway'`,
`flow_execution_id` match) and refuses with `execution_budget_exceeded` once a
ceiling has been reached. A run that parks for an approval or waits for
children keeps the same USD, token and turn limits. Each continuation counts
its own usage and that of its parked predecessors once, including after a
denial or a fresh checkout. Manual retries start a new run. Delegated child
usage stays separate from these limits.

Only *already spent* usage is compared, never a
forecast: the request that crosses a ceiling completes once so the agent can
emit its verdict, and the next one is refused. A run whose usage is entirely
unpriced passes the USD check, for the same reason an unpriced model passes a
hard limit. Refusal marks the execution `FAILED` with the `budget_exceeded`
failure category and a message naming the ceiling key, its value and the
measured usage, for example `execution token ceiling reached: 2100000 tokens
used of 2000000 allowed (limit agent_config.limits.max_total_tokens=2000000)`.
Cached input tokens count toward `max_total_tokens` (the ceiling bounds the
context a run pushes through the model, and a cache read is still context);
when a run had cache reads the token stop message adds the cached and
uncached split.
`max_turns` is counted at
the gateway as one turn per model request, since no bundled runtime exposes a
usable max-turns flag.

There is no built-in default ceiling: a ceiling the flow does not set is
unbounded unless the operator sets `PRELOOP_DEFAULT_MAX_TOTAL_TOKENS`,
`PRELOOP_DEFAULT_MAX_TURNS` or `PRELOOP_DEFAULT_MAX_USD`, which then apply to
every flow that does not set that ceiling (`0` or unset means none). The
flow's own value wins per key. A run stopped by such a default ceiling fails with the `default_limit_reached` category instead of
`budget_exceeded`, and its message names the key, the value and the setting
that changes it. A subscription (OAuth login) request records $0 spend and
keeps the catalog price of its tokens as `meta_data.api_equivalent_cost`;
`max_usd` compares recorded spend plus that API-equivalent estimate, the stop
message says when the estimate is included, and the execution metrics report
it as `limit_status.api_equivalent_cost_usd`. A subscription request on a model
with no catalog price adds nothing, so a flow with `max_usd` on an unpriced
model gets a `max_usd_unpriced_model` entry in `config_warnings`, and one on a
subscription model gets `max_usd_subscription_estimate`. Tokens and turns
bound every run regardless of cost. Flow reads return the
effective ceilings as `effective_limits` (`{kind: {value, source}}`, where
`source` is `flow` or `environment`), and the console shows them on the
flow page as **Run limits** ("None" with a hint when nothing is set).

The flow API also accepts `max_budget` (USD), `max_iterations` and
`max_total_tokens` as top-level fields, which is what the console's flow form
edits under its limits. They are stored as `limits.max_usd`,
`limits.max_turns` and `limits.max_total_tokens`, merged onto the stored `agent_config` when an update
carries no `agent_config`, and returned on every flow read from those same
keys. `null` clears a limit; an omitted field leaves it unchanged. OpenHands
also uses `max_turns` as its own `-i` iteration cap when
`agent_config.max_iterations` is unset, so it stops cleanly before the gateway
would refuse it.

#### Repeated identical upstream failures

The same preflight also stops a run whose model calls keep failing the same
way (#1336). It reads the execution's newest gateway attempts from the usage
ledger; when the last N are failures with the same request fingerprint
(`meta_data.request_fingerprint`), `error_class` and status, the next request is
refused before any upstream call with HTTP 424 and code
`repeated_upstream_failure` (terminal, so SDKs do not retry it), the execution
is marked `FAILED` with the `repeated_upstream_failure` category, and one
`milestone` row is appended to its timeline. N is
`agent_config.limits.max_consecutive_identical_upstream_failures` (default 3;
anything that is not an integer of at least 2 uses the default, so a typo never
disables the breaker). A terminal error class (`upstream_auth`,
`gateway_translation_error`, `upstream_quota_exhausted` and the rest of
`upstream_errors._NON_RETRYABLE_ERROR_CLASSES`) trips on its first repeat. A
success, or a failure that differs in fingerprint, class or status, ends the
streak. Rate limiting, overload, client cancellations and Preloop's own
refusals (kill switch, budget) are never counted. The refusal is not recorded
as usage, so it neither extends the streak nor counts as a turn.
The stop summary (the 424 message, the execution's `error_message` and the
milestone's `first_cause` metadata) also names the run's first failure since
its last success, read from the same ledger, so a run whose first call failed
with a routing 404 and later ones with 401 reports the 404 as the cause
(#2288). The 424 body nests it as `error.cause`.

### Historical repricing jobs

The billing repricing endpoint runs windows up to seven days in a worker
thread. Larger windows create an account-scoped `RepricingJob` and publish its
ID to the durable NATS JetStream queue. Acceptance requires a publish
acknowledgement. The response includes `job_id` and `status_url`; clients poll
`GET /api/v1/billing/cost/reprice/{job_id}` for `queued`, `running`, `succeeded`,
or `failed`, instead of inferring completion from aggregate cost counts.
The status endpoint requires `manage_budgets` and returns 404 across accounts.

The worker runs off the NATS event loop and renews message progress every
minute. A database claim renews during scanning and execution rollup repair;
after five minutes without progress, another delivery can recover the claim.
Attempt numbers fence stale workers. A live duplicate remains unacknowledged,
and terminal deliveries are idempotent. Three abandoned attempts terminate
with an error. Caught failures are terminal and require a new submission.
Some batches may already have committed when a job fails or is recovered;
reported counters belong to the latest attempt, and `stalled` flags queued or
running jobs whose progress is overdue. Job records currently have no automatic
retention pruning.

Repricing uses currently active account overrides retroactively, preserves
provider, reconciled, imported, and subscription costs, and never rewrites
budget spending. Explicitly unavailable pricing metadata is eligible even when
a legacy row already contains zero cost. Both bulk and single-row repair
update override provenance and pricing availability when cost and source are
unchanged. Existing request-time budget decisions and limits are preserved.

Unresolved rows backed by a trusted OpenRouter model also attempt a bounded
read of `https://openrouter.ai/api/v1/generation` using the stored
`upstream_request_id` and account-scoped API credentials. The pass makes at
most 50 calls with a three-second request timeout and a 30-second cumulative
lookup budget. It memoizes generation results, suppresses failed credentials,
and stops requests after a rate limit. Recovered per-request costs are tagged
`provider` with retrieval provenance; explicit zero is valid. Missing IDs,
unavailable records, ambiguous costs, and exhausted lookup budgets remain
unpriced. Dry runs can preview these provider reads without changing usage.
The `provider_lookup` response counters explain recovery and unresolved work.

### Hosted reasoning output allowance

For hosted Alibaba DeepSeek models on the `qwen` or `dashscope` provider routes,
which always use Responses-to-chat translation, requests
without an output limit receive an explicit allowance of 8,192 tokens, bounded by
the model's configured output ceiling. Set
`GATEWAY_HOSTED_REASONING_MAX_OUTPUT_TOKENS` (256–32,768) to change this default.
The effective allowance enters budget preflight before any upstream request;
account and flow denials still stop the request. Explicit client limits are
preserved and `max_output_tokens` translates to chat `max_tokens`.

This avoids relying on an upstream default that can run out while producing only
reasoning. A reasoning-only stream ending with `finish_reason=length` fails with
`output_budget_exhausted`, without confirming task completion. It does not retry
with a larger allowance or submit a review on the agent's behalf.

## Gateway database units and subscription recovery

HTTP model gateways use immutable execution values and fresh worker-owned database
units for authentication, preparation and accounting. Provider waits and stream
pulls retain no Session. See [Gateway database ownership](#gateway-database-ownership)
for protocol boundaries, cancellation and the serialized OAuth rotation exception.

Claude/Codex subscription recovery preserves agent enrollment through
`preloop agents reconnect`. Credential imports serialize with rotation and reject
recently consumed refresh tokens; provider-declared invalid grants require fresh
authorization. A Codex login that ended is answered with 403 and a Claude one with
401: Codex reacts to every 401 by spending the refresh token of its own login.
See [OAuth credential recovery](#gateway-database-ownership).

### Provider policy refusals

The shared upstream classifier recognizes provider safety and content-policy
refusals before connection, authentication, and overload classification. It uses
the supported SDK policy exception, structured provider codes, and specific
provider messages; a generic mention of safety or policy is insufficient.
These failures return a 4xx response, preserve the provider's error class and
code when supplied, and carry `x-should-retry: false`. The gateway attempts a
refused request once. Failures arising after response headers are sent use the
existing terminal stream error envelope.

Usage records carry `upstream_policy_refusal`, distinct from gateway policy
denials and transient upstream failures. The usage search results and session
request timeline display “Provider policy refusal”.

## Effective upstream requests and OpenRouter routing

Model routing preferences live in `model_parameters.provider`, validated on model
save. The saved object replaces client routing preferences on OpenRouter requests.
Other upstreams never receive it. Usage rows store a content-free effective request
summary in `meta_data.upstream_parameters`, the reported OpenRouter serving host in
`meta_data.upstream_provider`, and the generation ID in `upstream_request_id`. The
gateway observes adapter transformations before sending, including structured output
downgrades. Session and execution details, restricted timing projections, and the
account usage CSV expose these controls. See the [OpenRouter guide](../guide/providers/openrouter.md).

### Approved routes for hosted Codex reviews

An opt-in flow stores a server-computed fingerprint of the account, model,
gateway configuration, endpoint, credential record and version, and OpenRouter
provider preferences. Admission copies it into the controller-owned routing
record. The worker checks it again before launch and binds the runtime key to
the execution. The gateway compares both the authorized model and the credential
lookup with that binding. A request-local HTTP client verifies the serialized
OpenRouter destination and policy on each attempt and refuses redirects.

These reviews skip the account-default session summarizer and search indexing
on the gateway write path. Approval requests use local summaries. An incompatible
classifier or remote moderation policy blocks the request. Existing evidence
capture and publication checks still apply.

The execution receipt reads a bounded projection of usage rows. Configured
hostnames, credential references and enforcement state come from the stored
route snapshot. Reported providers and generation IDs come from responses.
Missing observations remain unknown. The gateway cannot verify a provider's
internal retention or inspect an OpenRouter account's guardrail settings.

### Finding and selecting sessions

`POST /runtime-sessions/find` combines identity matches with the existing audited
keyword relevance service. It returns full list rows, matching snippets and
bounded parent, sibling and child context. An empty query never reads the
content index. Session scope and the effective history window apply before
content ranking, so unrelated matches cannot consume a scoped page. Family
identity remains available as context while usage uses the page's reporting
window and plan cutoff. The console session list, embedded session search and Talk picker
use this contract; raw list identity queries also match the opening request,
directory and both session id prefixes. Query text stays in POST bodies.

Opening requests come from the earliest captured user transcript activity, with
indexed user content as a fallback for gateway sessions. Reads use batched lookups
and honor the history entitlement. Related rows are context, not extra filter
matches, and a bounded family explicitly reports truncation. The existing parent
index supports family lookup; the partial opening-prompt index avoids scanning a
long transcript to identify a session.

Talk selection does not determine delivery. The composer renders the selected
session and the server's optional `delivery_preview` description. Its typed states
are `delivered_now`, `next_step`, `resumes_session`, and `unavailable`; routing owns
the wording and behavior. Older responses show their existing reason. New session
is a separate action from continuing a selected session.
