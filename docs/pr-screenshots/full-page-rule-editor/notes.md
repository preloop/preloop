# Concept A · A page for one tool rule

## What the walkthrough shows

Both recordings use the same local account, refund workflow, tool schemas, rules and gateway call history. The seed contains seven MCP servers, 450 discovered tools and 400 rules on those tools. The stack also exposes 37 built-in tools and 14 native tools. Three tools have recorded calls. The refund approval contains a 3,000-character memo and a nested region. The blue outline marks the part of each scene to watch.

| Scene | Task |
| --- | --- |
| A | Open the refund tool, choose approval, set the amount threshold and inspect the five-minute workflow. |
| B | Start from the approval. Use the nested region and the beginning of the memo. |
| C | Check the draft against the two saved rules and move it to first place. |
| D | Inspect the read and write examples on `execute`, then save “Reads run, writes need approval.” |
| E | Enter “Refunds over 50 dollars need approval” and inspect the draft and its boundary checks. |
| F | Try the 85-dollar call, inspect the decision and save the rule. |

## Where the page helps

The old dialog covers the tool and the two rules that decide its calls. The decision, workflow, condition and secondary controls compete for attention. Starting from an approval opens a different dialog on Policies, where the 3,000-character comparison fills the scroll area before the nested argument comes into view. The existing simulator can check one recorded argument set at a time. To see the order clearly, the operator has to close the dialog.

The page keeps the decision next to its consequences. With the new “over 50” rule last, the 24- and 50-dollar calls run. Only the 85-dollar call changes from allowed to held. The earlier large-refund rule already holds the 1,200-dollar call, and the earlier region rule denies the 55-dollar call. Moving an unconditional allow to first place allows all five. Each row opens to its arguments, winning rule and audit link. The pinned call lets the operator reuse a nested value or shorten its memo into an editable prefix or substring.

## Tradeoffs

A quick change takes a separate navigation. At 390 px the recent calls sit below the form, so comparing a field and its outcomes takes scrolling. The fixed sentence remains visible. The keyboard walkthrough created the threshold rule, moved it in both directions, saved it, reopened it and returned to the original filtered list.

The baseline account had no configured model. Scene E shows its actual setup prompt. Concept A interprets a limited family of currency thresholds when the schema identifies the tool, field and USD units. The API evaluates the boundary examples. Broader wording uses the existing scoped generator and needs a configured model. Code presets retain their existing immediate bulk-save action. Advanced opens the account’s redaction settings. Redaction policy has a separate scope and save lifecycle.

## Cost to finish

Estimate **3–5 engineering days** for the single-tool flow shown here, including validation. The prototype adds about 2,350 lines across the Lit page and styles, argument builder and replay component. It also changes the entry links, existing simulation service and ordered rule writes. Budget roughly **400–700 additional lines** across implementation and regression tests for the work below.

- **Load and replay, 1–2 days.** Opening the page currently loads the tool catalogue with schemas. Each settled draft evaluates up to eight retained calls. Add a scoped tool read and batched replay in `tools.py`, `policy_simulation.py`, `api.ts` and `rule-call-preview.ts`. Preserve the audit permission and correlation grouping. The preview currently withholds ambiguous same-name history.
- **Authoring and save, 1–2 days.** Extend supported expression round trips and prose examples in `rule-page-draft.ts` and `tool-rule-page.ts`. Exercise mixed-currency tools, missing workflows, permission combinations and concurrent saves. Decide whether multi-rule presets should participate in the page’s save bar.
- **Interaction checks, about 1 day.** Test focus restoration across browsers, screen-reader announcements and the phone layout with a longer rule list. Add durable end-to-end coverage for the approval and recorded-call paths. A per-rule redaction feature would require a separate policy design and estimate.

## What to borrow

- I would borrow **Concept B’s** direct sentence editing in the ordered list. A small correction could keep its place among the neighboring rules.
- I would borrow **Concept C’s** choice of one call that should match and one that should pass. Those two examples would make a better starting point for a condition when the operator knows the desired behavior but does not know the argument names.
