# Contact form UX trial

Test two synthetic success states at 390 and 1280 CSS pixels. Playwright intercepts
requests to a reserved invalid domain. An in-memory inbox accepts messages and
can reject a request before delivery or lose the response after acceptance. There is no email transport. A run checks
empty input, first-attempt success, preserved input on failure and explicit retry.
It counts matching deliveries separately from the visible status. Axe runs at
every captured step. The silent version deliberately leaves a stale action after
retry. Use that as a positive control for the visual reviewers.

## Run locally

From this directory use Node 22 or newer and a new output directory name.
The runner needs Playwright, Chromium and axe-core. For example, in a disposable
environment run

```sh
export PRELOOP_DISABLE_TELEMETRY=true
npm install --prefix . --no-save --package-lock=false playwright@1.65.1 axe-core@4.11.1
./node_modules/.bin/playwright install chromium
node trial.cjs evidence
```

Open `evidence/report.json`, the PNGs and the Playwright traces in the same
directory. Each run records the HTML digest, browser, viewport, screenshots,
attempts and accepted messages. A broken test exits nonzero. An axe violation
is a finding in the report. Automated results cannot establish what someone
heard or understood. Keep the synthetic fixture separate from real forms.

## Reproduce the lost confirmation

All 16 journeys use keyboard events from page load. Tab through the empty
form and press Enter. Browser validation should return focus to the message.
Type the message, Tab to the button and press Enter. After an unsuccessful
attempt, check that the text survives and focus stays on Retry.

Both widths exercise these scenarios. The last four use the clear form.
The inbox accepts the first message and then drops its response. The form
cannot tell whether the message arrived.

| Scenario | Next action | Expected requests | Expected inbox |
| --- | --- | --- | --- |
| `direct` | None | 1 | 1 message |
| `retry` | Retry after a 503 before acceptance | 2, same ID | 1 message |
| `lost-unprotected` | Retry unchanged, inbox ignores ID | 2, same ID | 2 identical messages |
| `lost-protected` | Retry unchanged, inbox deduplicates by ID | 2, same ID | 1 message |
| `lost-edit` | Shift+Tab, edit, Tab, choose **Send as new message** | 2, different IDs | Original and edited messages |
| `lost-edit-retry` | Edit, send, then retry the edit after a 503 | 3, last two share ID | Original and edited messages |

Compare `requests` with `inbox` in each run. The duplicate is deliberate.
The two unchanged retries end with the same thank-you. Only the inbox proves
which delivered twice. The edited path warns that the original may have
arrived and waits for explicit submission. The fixture keeps IDs only during
a single page visit. The simulation covers neither reloads nor concurrent
requests to a production mail service.

The panel below uses the original twelve comparison images. Review the
uncertain and edited states separately in the local evidence directory.
With a screen reader, record what you actually hear on validation, lost
confirmation, editing and success, and whether focus is easy to follow.

## Install a panel

1. Use a regular manual flow in a test account. Restricted CI principals cannot
   delegate. Prepare the coordinator runner with the dependencies above and
   the Preloop Python environment (including FastMCP). Mount this repository
   at a reviewed revision or supply the coordinator's top-level
   `git_clone_config` in the input file. Start with a fresh writable checkout.
   The runtime must provide its own session-bound `PRELOOP_API_TOKEN` and
   `PRELOOP_MCP_URL`. Never insert a personal token into the prompt.
2. Copy `panel.json` outside the checkout. Replace model UUIDs, runner pools and
   host profile aliases with your own. Choose image-capable evaluators with
   MCP image support. Add or remove named entries to adjust the panel. Claude
   Code requires a configured private runner here. You can replace that entire
   entry with another supported route. Confirm each model's data policy before
   uploading anything. Only synthetic screenshots belong in this exercise.
3. Run `python panel.py /path/to/config.json > /tmp/flows.json`. Review the
   generated requests. POST each array element in order to `/api/v1/flows` in
   the same account, stopping on error. Use unique names. Run only the
   coordinator manually. Each child has its own saved route and can be
   started once by this coordinator execution. No model override from a
   trigger is required. Set cost and time limits for your account.
4. The coordinator uploads twelve screenshots with neutral variant labels via
   `deposit_artifact`. It shares the same IDs with each evaluator via
   `run_flow`. The evaluators read the inline images with `get_artifact`.
   Traces and the original JSON stay in the local workspace. Export them
   before teardown if required. Normal session storage policies apply to
   the uploaded screenshots. Do not give workers account-wide reads.
5. Check every child result and image reference. Keep missing evidence,
   disagreements and human checks visible. For a device runner keep the
   same report sections and record device, build and actual spoken feedback.
   This example only exercises Chromium.

Run the example tests with `PYTHONPATH=.:../../backend pytest test_panel.py`.
