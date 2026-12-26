# MCP presentation benchmark

## Release gates chosen before the baseline

Keep existing defaults. Compare read-only Code Mode against **each** native,
deferred and discovery baseline on identical inputs and client versions.

* Require 100% exact answers, no unexpected failures, no extra upstream calls,
  matching ordered audit receipts and zero writes for read-only mode. The batch
  is a negative control there. It must fail closed before dispatch.
* Before recommending opt-in for joins or filters, require at least 20% lower
  median billed model tokens and spend per successful task, with end-to-end p95
  no more than 10% slower on each workload. Keep recommending native for
  lookups unless both p95 and spend stay within 10% of native.
* Verify on at least 30 independent runs per cell with pinned model, client,
  prompt and pricing, recording provider usage including cache reads, actual
  tool selections, retries and final answers. Count failures in the denominator.
  Require the separate governance and isolation checks in #3601. Never use
  scripted replay alone to clear these gates.

## Reproduce the scripted baseline

From an activated development install, add the optional tokenizer. The first
run downloads its vocabulary. No model key, database or live upstream is used.

```sh
python -m pip install tiktoken==0.14.0
export PRELOOP_DISABLE_TELEMETRY=true PYTHONPATH="$PWD/backend"
export TIKTOKEN_CACHE_DIR="$VIRTUAL_ENV/tiktoken-benchmark"
python -m scripts.perf.benchmark_mcp --runs 30
```

The script emits JSON Lines with versions, then one row per cell. A wrong
answer, upstream count or final write set counts as a failure. A protocol
exception or write before approval aborts the run. Each cell starts a fresh
in-memory FastMCP client and server, warms up once, then times listing through
the final answer with fresh task state. Exclude tokenization, connection setup,
model inference, human wait, HTTP, gateway authorization and database work.
p50 is the median and p95 uses nearest rank. Local scheduling and cell order
affect latency, especially the tails.

* Native sends all five tool definitions on every turn.
* Deferred lists the same tools locally, then exposes only an exact-name
  lookup instruction initially and retrieves each needed schema once. This
  scripted client strategy assumes perfect name selection.
* Discovery uses Preloop's wrapper schemas, validators and search ranking
  against the same fixture, then calls the native fixture via `call_tool`.
  It keeps the full search page once per distinct tool.
* Lookup reads one title. Join reads three pages of four issues and checks
  each for linked PRs. Filter selects five failures from 500 reports. Batch
  requests three closes. Each pending response requires a simulated external
  approval and a second invocation. Only applied closes count as upstream
  calls. This fixture models the gate without exercising production approvals
  or prescribing a retry protocol.

Count `o200k_base` tokens per compact sorted JSON message. Catalog counts
names, descriptions and input schemas or the deferred instruction. Replay
sums the prompt, catalog and full prior history on every turn, plus generated
requests and final answer. Each request gets one structured result. Turns
include local searches and the final answer. Omit provider formatting, cache
discounts and duplicate MCP text. Actual provider tokens and cost are
`null` throughout. Accuracy measures the scripted answers and effects only.

## Baseline results

Darwin arm64, Python 3.14.5, FastMCP 4.1.3, MCP 2.3.0, tiktoken 0.14.0.
All 30 measured runs per cell passed (360/360, zero failures).

| Task | Client | Catalog tokens | Replay tokens | Turns | Upstream | p50 ms | p95 ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Lookup | Native | 200 | 458 | 2 | 1 | 4.90 | 21.70 |
| Lookup | Deferred | 11 | 205 | 3 | 1 | 8.33 | 33.83 |
| Lookup | Discovery | 344 | 1543 | 3 | 1 | 12.06 | 39.75 |
| Join | Native | 200 | 5999 | 16 | 15 | 213.09 | 866.21 |
| Join | Deferred | 11 | 4806 | 18 | 15 | 129.24 | 614.35 |
| Join | Discovery | 344 | 14773 | 18 | 15 | 147.69 | 709.16 |
| Filter | Native | 200 | 8450 | 2 | 1 | 13.22 | 41.30 |
| Filter | Deferred | 11 | 8179 | 3 | 1 | 10.83 | 83.13 |
| Filter | Discovery | 344 | 9427 | 3 | 1 | 18.01 | 43.72 |
| Batch | Native | 200 | 1913 | 7 | 3 | 39.01 | 90.73 |
| Batch | Deferred | 11 | 976 | 8 | 3 | 38.81 | 111.88 |
| Batch | Discovery | 344 | 4955 | 8 | 3 | 41.21 | 107.96 |

For this small catalog the wrappers alone exceed all native definitions.
The filter still carries over 8000 replay tokens even with deferred discovery
because the model would see every build. These figures cannot establish
billed savings or vendor client performance.

## Local worker startup

On Linux arm64 with Python 3.11 and quickjs-ng 0.18.0.2, 30 fresh processes
per workload completed successfully. From isolated Python launch through
seccomp setup, JSON exchange and exit, a no-op took 15.05 ms median and
15.83 ms p95. Fifteen serial simulated broker calls took 16.27 ms median
and 17.20 ms p95. Median peak child RSS was 25,436 KiB. These timings
exclude the gateway, authorization and upstream calls. They cannot be
compared directly to the end-to-end Docker measurements below.

## Read-only Docker comparison

Follow the [worker setup](mcp-code-worker.md) first. Use the same environment
as the baseline and run these commands as standalone processes. They patch
trace storage and configuration in process and must stay separate from a
running application.

```sh
PRELOOP_CODE_RUNTIME=docker python -m scripts.perf.benchmark_mcp --code-only --runs 30
python -m scripts.perf.benchmark_mcp --search-delta
```

The same client lists the two wrappers, browses the four permitted reads in
one search, then sends one JavaScript function with the returned IDs. Charge
the search page, source, execution envelope and final answer to replay. The
model transcript omits intermediate upstream results. Report
median replay tokens because execution UUIDs vary. Tool IDs also vary by
deployment, so expect small differences.

The gateway handles search, catalog resolution, execution, worker calls and
receipt transitions. The fixture supplies a synthetic caller, scope and halt
checks, FastMCP dispatch and in-memory trace storage. Each execution starts a
fresh container on the pinned Linux arm64 Node 24 image. Times include
worker startup, any health probe refresh, cleanup and receipt checks. These
runs do not measure production policy, persistent storage, HTTP or model
latency. The baseline and Docker runs used the same client versions on the
same host at different times.

| Task | Catalog tokens | Replay tokens | Turns | Upstream | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Lookup | 414 | 2663 | 3 | 1 | 1026.64 | 1250.72 |
| Join | 414 | 2862 | 3 | 15 | 1161.94 | 1502.55 |
| Filter | 414 | 2672 | 3 | 1 | 1063.15 | 2726.45 |
| Batch (expected denial) | 414 | 2642 | 3 | 0 | 796.28 | 1123.49 |

All 90 reads returned exact answers. The 30 batch controls tried to call the
unlisted write by name. Each stopped on its first attempt with one denied
receipt and no upstream dispatch. All 510 dispatched calls matched ordered
child receipts. The harness aborts if receipt counts, order, audit links or
usage disagree.

The large lookup overhead prompted one search experiment. Querying
`get_issue` and `list_builds` with limit 1, and `critical linked` with limit 2,
produced identical execution source. Holding the execution envelope and final
answer fixed, these searches reduced replay by 730 tokens for lookup, 763
for filter and 522 for join. This isolates the token difference without
repeating worker runs or estimating a latency change.

**Release decision**

Keep native and discovery defaults. Read-only evaluation stays
opt-in. Joins and filters used fewer replay tokens than all three baselines,
but local p95 exceeded all three, and even targeted lookup took 1933 replay
tokens compared with 205 deferred. Actual provider usage, accuracy, spend
and end-to-end latency remain unknown. The release gates above remain open.

## Policy-enabled smoke measurement

With the reviewed-write declaration and account policy enabled, five runs
per cell passed (20/20). Each fixture read used source `reports` and
destination `internal`. Both `input` and `reports` could reach `internal`,
`logs`, `errors` and `model`. No write was eligible. Use the same
`--code-only --runs 5` replay with this fixture policy in
`PRELOOP_CODE_POLICY`. The catalog was 487 tokens.

| Task | Replay tokens | p50 ms | p95 ms |
| --- | ---: | ---: | ---: |
| Lookup | 2936 | 203.17 | 205.17 |
| Join | 3135 | 214.01 | 220.49 |
| Filter | 2930 | 217.53 | 224.28 |
| Denied batch | 2918 | 214.59 | 235.80 |

These observations include new wrapper descriptions and receipt counters.
Changes in host load between trials preclude attributing the latency
difference to policy. This is a functional smoke sample. Keep the opt-in
and the original model and spend gates.
