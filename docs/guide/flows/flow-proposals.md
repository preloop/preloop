# Review flow change proposals

A reviewer flow can study how your other flows ran and propose a change to
one of them, such as a new prompt, model or budget. The change is not applied
until a person accepts it on the **Flow proposals** page.

Flow proposals are part of every edition: Preloop, Preloop Cloud and Preloop
Enterprise.

## How a proposal is made

1. A reviewer flow is allowed to review other flows. You set this on the
   reviewer flow (see below).
2. The reviewer flow has the `propose_flow_change` tool in its allowed tools.
3. During a run it calls `propose_flow_change` with the change, a reason,
   the expected outcome and an evaluation window of 1 to 90 days.
4. Preloop checks the change and the cited runs, then stores the proposal.

A flow cannot propose changes to itself.

## Let a flow review other flows

You need permission to edit flows.

1. Open **Flows** and click the reviewer flow.
2. In the **Governance** section, find **May review flows**.
3. Pick a scope:
    - **One project**: the flows in one project. The project defaults to the
      reviewer flow's project.
    - **Selected flows**: only the flows you select.
    - **All flows in this account**.
4. For One project or All flows, you can pick flows under **Except these
   flows**, and turn on **Include disabled flows**.
5. Click **Save review scope**.

## Open the proposals

1. Open **Flows**.
2. Click **Review proposals**.

The page opens at `/console/flows/proposals`. Use **Status** to show
**Pending**, **Applied**, **Rejected**, **Stale** or **All** proposals. It
shows Pending first.

## Read a proposal

Each proposal shows:

- The flow name and the proposal status.
- The **Base revision** of the flow the proposal was made against.
- The reason the reviewer gave.
- A **Before** and **After** view for each changed setting, such as
  **Prompt**, **Model**, **Allowed tools**, **Maximum spend (USD)** or
  **Timeout (seconds)**.
- **Evidence**: how many runs, the date range in UTC and the measured value.
  Links open the cited executions.
- **Expected in N days**: what the reviewer expects to change, and how soon.

## Accept or reject a proposal

1. In the note box under the proposal, type the reason for your decision. A note is required.
2. Click **Accept and apply** or **Reject**.

When you accept, Preloop applies the change and the page says the flow was
updated to a new revision. When you reject, nothing changes on the flow. Both
decisions are recorded with your note.

You must be signed in to the console to decide. API keys and CLI tokens
cannot accept or reject proposals.

## Stale proposals

If someone changes the flow after the proposal was made, the proposal no
longer matches the flow. When you try to accept it, Preloop marks it
**Stale** and does not apply it. Ask the reviewer flow for a new proposal.

Preloop also checks the reviewer again when you accept. If its review scope or
allowed tools changed, or the change no longer passes validation, the accept
fails and the flow is not changed.

## Related pages

- [Creating flows](creating-flows.md)
- [Flow executions](flow-execution.md)
- [Model routing](model-routing.md)
