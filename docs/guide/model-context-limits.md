# Context window and output ceiling

Editions: Preloop, Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

A coding harness that does not know how much context its model accepts uses
its own conservative default. On a model with a large window that shows up as
early compaction: the harness drops what it just read and then reads it again,
which costs tokens and loses detail.

Preloop supplies known limits using each harness's supported configuration.
Codex receives `model_context_window`. For gateway-enabled runs, its upstream
output allowance is enforced by the model gateway; direct custom-provider runs
rely on Codex/provider defaults. Codex 0.153.4 does not support a
`model_max_output_tokens` configuration key. OpenCode receives `limit.context`
and `limit.output` in its provider model entry. An unknown provider limit is
not inferred from a similar model name.

## Where each number comes from

Per field, in order:

1. **The model row.** `model_parameters` on the model, which an operator owns
   and can edit.
2. **The vendored price catalog.** The snapshot Preloop ships, looked up by
   the model identifier, then by the identifier without its provider prefix,
   then by the `provider/identifier` spelling.

The two fields resolve independently, so a model row that sets only the
window still gets its output ceiling from the catalog.

## Keys read from `model_parameters`

Context window, first one present wins:

- `context_window`
- `max_input_tokens`
- `model_context_window`

Output ceiling, first one present wins:

- `max_output_tokens`
- `model_max_output_tokens`
- `max_tokens`

Several spellings are accepted because operators wrote them before this
feature existed.

## What is ignored

- A context window below 1024 tokens and an output ceiling below 256 tokens.
  A number that small is a typo, or a per-request cap stored in the wrong
  field, and a harness told its window is 500 tokens cannot work.
- Anything that is not a whole number: text, booleans, infinities, nulls.
- A model the catalog does not list, when the model row says nothing either.
  One INFO line records that neither source knew, naming the model.

Ignoring is silent by design in the sense that the run continues normally;
the harness simply keeps its own default for that field.

## Hosted Codex custom-model metadata

The pinned hosted Codex CLI (0.153.4) also receives a local `model_catalog_json`
entry for an unknown custom model. Scalar configuration alone does not register
a model: without metadata, this CLI warns and applies its generic profile,
including a 272,000-token context ceiling that can clamp larger explicit windows.
The generated entry uses the exact selected model identifier and sets both
context fields when a model-row or catalog window is known.

When the provider window is unknown, Preloop preserves this version's generic
272,000-token **CLI fallback**, not a claim about the provider's capacity. Set an
accurate registered `context_window` for a model not in the vendored catalog.
The `PRELOOP_CODEX_MODEL_METADATA` startup line records the CLI version, resolved
CLI window, source, and whether the provider context is known. Output allowance
remains separate; gateway-enabled runs expose its effective settings in gateway
request diagnostics. Direct provider runs have no gateway-enforced ceiling.

The local entry preserves the pinned CLI's generic instructions and tool schemas.
Hosted runs explicitly retain the default disabled `update_plan` tool; the prompt
omits its checklist guidance exactly as the pinned CLI does without a catalog.
The custom catalog contains only the selected model, so the subagent tool no
longer advertises bundled OpenAI model overrides for that custom provider. The catalog accepts the pinned CLI's standard reasoning-effort values
(including role overrides such as `none` and `xhigh`) so Codex can validate subagent/role settings. These are
pass-through inputs, not inferred upstream capabilities, and no default effort
is imposed. Arbitrary provider-specific effort strings are not registered by this
generic catalog. Provider support is still required. It does not borrow another model's instructions or assert new provider
capabilities. Built-in model profiles, including the CLI's supported single
namespace aliases, remain untouched. Removing the metadata warning does not
prove a review will finish within its flow timeout or that a provider supports
every tool or modality in the generic CLI profile.

The profile and schema are version-pinned. A `codex_cli_version` override to an
unvalidated release keeps that CLI's existing metadata behavior and reports the
unsupported profile version in the service log. When upgrading the hosted pin,
validate the catalog with the new CLI and refresh the upstream fallback
instructions and known-model list together. The copied fallback instructions
are from `openai/codex` tag `rust-v0.153.4`, under Apache-2.0.

See the official [Codex model catalog specification](https://learn.chatgpt.com/docs/model-catalogs)
and [configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference).

## Local and self-hosted model servers

The context window is a **server-side setting** on many local servers. A
model's advertised maximum is not necessarily the window its server actually
accepts. Configure the serving process (for example its context-length or
`num_ctx` setting), then register that limit in the model's
`model_parameters.context_window`. Changing the Preloop setting alone does not
resize the server's window. For unknown custom models, the execution's model
metadata warning names the missing limit and where to set it.

Preloop refuses a flow request before calling the model when its estimated
outbound input exceeds the registered window, after context optimization and tool
stripping. It also records
`context_truncated_suspected` when provider-reported input is far smaller than
the request estimate, or stays exactly constant while the conversation grows.
The usage row and execution retain both counts; the run fails with a message
to raise the server's context window or select a model with a larger one.
This is evidence of suspected input loss, not proof of the server's settings.

The text estimate includes instructions, history and tool schemas, at about
four characters per token, excluding embedded media and opaque encrypted
reasoning. A single request needs
an estimate of at least 8,192 tokens, a deficit of at least 8,192 tokens, and
a reported count below 40% of the estimate. The repeated-count signal needs
at least 128 estimated tokens of growth and a reported count below 75% of the
estimate. Cached input counts toward reported input; missing usage and
estimated usage never trigger these signals.

A terminal Responses event finishes accounting even if the server leaves its
HTTP stream open. Received usage remains visible in the execution's model
list. Streams that stop without a terminal event retain partial usage and
their error. The existing 600-second gateway read timeout and the configurable
Codex stream idle timeout remain unchanged.

## A response reaches its output limit

For streaming Chat Completions providers routed through the Responses gateway,
`finish_reason=length` with partial text or tool arguments becomes
`response.incomplete` with reason `max_output_tokens`. Partial evidence and usage
remain available, but truncated tool calls are not dispatched and the response
is not reported as a completed review. Empty-output budget exhaustion retains
its explicit error handling.

Codex can retry incomplete streams according to its configured stream retry
limit. This can repeat provider work; the gateway does not add another retry.
A larger output allowance does not guarantee that a review finishes within the
flow's wall-clock timeout.

A completion reminder only collects the outcome of work already attempted. It
does not restart a review or guarantee a finalizer call. An explicit failure
reported in that round is retained in terminal diagnostics. Read-only Codex
runs retain their sandbox and disabled shell tool when resumed for reminders,
stream recovery, or restored sessions.
