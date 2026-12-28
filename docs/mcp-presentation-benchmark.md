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
billed savings or vendor client performance. Once read-only execution is
available, reuse the fixture and expected results, include search and source
in history, and count only the returned execution envelope as the tool result.
Reconcile child receipts against the fixture calls and apply the gates above.
