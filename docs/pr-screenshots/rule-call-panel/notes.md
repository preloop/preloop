# Concept C · Start a tool rule from calls

## Watch the same six tasks

Both recordings use the same local account, dark theme and 1440 × 900 viewport. The fixture has seven connected servers, 450 discovered tools and 400 initial access rules, in addition to the built-in tools. Refund, document and code execution examples come from stored calls. The approval, workflow and Save responses come from the local API.

| Task | What to look for |
| --- | --- |
| A · Start from the tool | Select the two larger refunds. Compare the suggested amount boundary with its broader alternatives. Switch between Allow, Ask and Deny, then see who receives the request and how long they have. |
| B · Start from an approval | The original document call is already checked. Its nested arguments and 3,000-character value expand within the panel while the approval stays visible. |
| C · Choose the position | With the draft last, the existing currency rule denies the EUR refund. Move the draft first. The same call is now held. |
| D · Inspect code | Select “Reads run, writes need approval” on the execute tool. The checks use its stored read and write calls. |
| E · Write in words | From the server menu, enter “refunds over 50 dollars need approval”. The draft names both the amount boundary and USD. |
| F · Check and save | With the draft last, the four calls show one held, one denied and two allowed. Save writes the rule into third position. |

The phone frame shows the first step at 390 × 844 after checking two calls with the keyboard. A keyboard-only pass also reached Save, persisted an every-call deny, and verified that Escape restores focus to the opener. On desktop, scrolling and filtering the tool list kept the open draft in place.

## What changes from the current flow

The current modal covers the rules the operator needs to consult. Decision, conditions, workflow and advanced controls compete for attention. Starting from the document approval exposes an exact expression early, and the long argument crowds the form. To inspect the two existing rules together, the operator closes the editor. The existing simulator can test one recorded call at a time. Comparing several outcomes means remembering earlier results. The server-level words flow also needs a configured model, which the local account lacks.

With C, the selected and unselected calls give a condition a concrete meaning. For example, “amount is over 35” catches both selected refunds. “Amount is over 8” catches one extra call. Replaying all four against the proposed order shows the difference between selecting a call and winning the decision for it. Opening the panel from the approval preserves the original context and scroll position.

The narrow column works well for recognizing examples. It has less room for comparing long payloads or reviewing a policy across many tools. Revisiting the condition also collapses the outcomes. A few recent calls can suggest plausible but unintended boundaries. An operator still has to decide whether 35, 50, or another threshold expresses the intended policy.

## Scope and cost to finish

The main panel is about 1,000 lines of Lit, with about 430 lines of styles. The shell, approval entry and proposal helper add about 790 lines. The prototype reuses the access-rule, workflow, preset and simulation APIs. The simulator accepts an insertion point and an ordered preset and can preview the preset’s inspection setting. Multi-tool authoring keeps the existing bulk editor inside the panel.

Estimated follow-up is **4–7 engineering days**, plus usability sessions. The ranges below are estimates for additional or revised code including tests.

| Area | Work | Estimate |
| --- | --- | --- |
| Call identity and replay | Carry a durable origin and eligible runtime context from audit records through the recent-calls endpoint and simulator. Today, duplicate tool names suppress name-only history, and checks replay arguments against current policy. | 1–2 days, 3–5 files, roughly 200–400 lines |
| Proposals and schemas | Extend the proposal helper and fixtures for array paths, schema composition, units and contradictory examples. Common comparisons work locally. Broader descriptions use the scoped policy generator. | 1–2 days, 2–4 files, roughly 200–400 lines |
| Integration and accessibility | Exercise assistive technology and additional browsers. Cover permission and recovery paths, transitions between server and approval entries, and long inventories. Profile the full-catalog schema fetch and per-call evaluation requests. | 2–3 days, 4–7 files, roughly 250–500 lines |

## What to borrow

- **A’s dedicated editor page** keeps the outcomes visible while editing the condition on a wide screen. That would make a boundary change immediately comparable with the previous one.
- **B’s inline rule ladder** suggests adding a final row naming the fallback and where it is configured. The order would then explain what happens even when none of the sampled calls reaches the default.
