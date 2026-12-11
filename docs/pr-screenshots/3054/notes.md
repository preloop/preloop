# Concept B · Inline decision ladder

The strongest case for this design is a tool with overlapping rules. In scene C, an always-allow rule starts below a payment approval rule. Moving it up one place changes the same recorded payment from held to allowed. The ladder marks the winning rung. The fallback stays visible and names the policy it inherits.

## What the current editor costs

The dialog covers the saved order while the operator is deciding where a new rule belongs. Action cards, workflow selection, argument controls, and advanced options compete for attention. Starting from an approval exposes condition syntax immediately. A 3,000-character memo fills the argument list and appears again in the expression. The current simulator can check a recorded call, but the operator has to run it separately for each example and relate the result back to the saved list.

## Watch the same six tasks

| Scene | Task | What to look for in the ladder |
| --- | --- | --- |
| A | Hold refunds above 10,000 cents for Finance for five minutes. | The sentence and four sample outcomes are visible before Enter saves. |
| B | Start from a held payment with a long memo and a nested invoice. | The proposed exception appears immediately before the rule that held the payment. Its chips abbreviate the arguments. The full values remain in the condition. |
| C | Add an always-allow rule to a tool with two rules. | Alt+Up moves the new rule above the amount check. Drag moves it to the top. The selected call follows the winner. |
| D | Inspect and add “Reads run, writes need approval” to the code tool. | The preset shows its example decisions. Saving adds the inspection rules to the order. |
| E | Type “refunds over 50 dollars need approval”. | The tool schema uses cents. The proposed condition uses 5,000, and a recorded 7,500-cent refund is held by the proposal. Discard removes the draft. |
| F | Draft a denial for EUR refunds. | Recent calls show all three outcomes at once. Selecting a call highlights its winner. A pasted call can be checked against the same unsaved rule. |

The local account began with 7 MCP servers, 452 MCP tools, and 402 access rules. Refund, payment release, and code execution supplied four, two, and two distinct recorded argument sets respectively. The samples came from calls through the MCP proxy. The proposal in E came from a locally hosted model through the policy-generation API. Both recordings are silent, captioned, and 1440 × 900. The phone frame is 390 × 844.

## Tradeoffs

- **Better for exceptions and ordering.** An operator can compare a proposed exception with its neighbors, see the inherited fallback, and check its effect on several calls before saving. The approval flow keeps the original call selected.
- **Harder for long rule lists.** The calls and prose field sit below the ladder. Moving between an early rung and its examples takes more scrolling as the list grows. Compound expressions and inspection presets also take more room than simple comparisons.
- **Batch editing has a narrower preview.** The server menu can save one rule to several tools in a transaction. The tool selector limits argument slots to compatible fields. The preview shows the selected tool's order. An earlier rule on another selected tool can still win.
- **Historical context is limited.** The recent-calls API groups distinct argument sets by account and exposed tool name. Some records lack server and caller identity. Results show how the open tool's current policy handles those arguments. Native calls that fall through are labeled with the native account default. The native prose field supports simple numeric comparisons. MCP prose uses the configured model.

## Cost to finish

Estimate **five to eight engineering days** for a production pass, roughly **600–1,000 additional or revised lines plus tests**. Most of the work would be in the following areas.

- Carry server and caller identity from the audit writer through the recent-calls read. Add a scoped batch-evaluation path and tests for same-name tools, missing identity, and permissions.
- Extend the server picker in `tool-rule-ladder.ts` and `ladder-call-preview.ts` to show where a proposed rule would be shadowed on each target. Keep the selected example within reach on long ladders and narrow screens.
- Consolidate expression formatting in `ladder-rule.ts` with the existing rule-word helpers, expand coverage of imported expressions and language-generated rules, and verify focus and live announcements with screen-reader users.

## What to borrow

- Borrow Concept A’s pinned example. Keep the selected example and its predicted decision visible while the operator edits a rule higher in a long list.
- Borrow Concept C’s example selection. Let the operator pick one call that should match and one that should pass through, then use that pair to propose the condition.
