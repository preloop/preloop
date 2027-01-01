import { html, nothing } from 'lit';
import type {
  PolicyProposal,
  RuleEffect,
  RuleBranch,
} from '../policy-proposals-api';
import { formatFutureRelativeTime } from '../utils/date';
import { showToast } from './confirm-dialog';

export const missingMember = 'Member unavailable · verify before applying';

export function proposalPrefix(query: string): string {
  const value = query.trim().replace(/^#/, '').replace(/-/g, '');
  return /^[a-f0-9]{1,32}$/i.test(value) ? value.toLowerCase() : '';
}

export function scope(effect: RuleEffect): string {
  const counts = new Map<string, number>();
  for (const { server, tools } of effect.groups)
    counts.set(server, (counts.get(server) ?? 0) + tools.length);
  return [...counts]
    .map(([server, n]) => `${n} ${server} tool${n === 1 ? '' : 's'}`)
    .join(', ');
}

type ReviewSummary = Pick<
  PolicyProposal,
  'summary' | 'id' | 'effect' | 'status' | 'reason' | 'resubmitted_as'
>;

export function ruleCount(row: ReviewSummary): string {
  const count = row.summary.added + row.summary.removed + row.summary.changed;
  return count + (count === 1 ? ' rule' : ' rules');
}

export function branchText(branch: RuleBranch): string {
  const who = branch.server + ' / ' + branch.tool;
  const action =
    branch.action === 'Allow'
      ? 'can run without approval'
      : branch.action === 'Deny'
        ? 'is blocked'
        : branch.action === 'Ask'
          ? 'requires approval'
          : 'needs further evaluation';
  const fallback = branch.otherwise;
  const other = fallback.startsWith('Ask ')
    ? 'Other calls ' +
      (branch.before.startsWith('Ask ') ? 'still ' : '') +
      'follow the approval rules' +
      (branch.other_route ? ' for ' + branch.other_route : '') +
      '.'
    : fallback.startsWith('Allowed') || fallback === 'Explicitly allowed'
      ? 'Other calls are allowed.'
      : fallback.startsWith('Blocked')
        ? 'Other calls are blocked.'
        : 'Other calls need further evaluation.';
  return (
    who +
    ' ' +
    action +
    ' ' +
    (branch.when || 'when the condition matches') +
    '. ' +
    other
  );
}

export function sentence(row: ReviewSummary): string {
  const e = row.effect;
  if (!e) return 'Review the proposed changes to the active rules.';
  if (!e.caller) return missingMember;
  if (
    e.branches?.length === 1 &&
    e.groups.flatMap((group) => group.tools).length === 1
  )
    return 'For ' + e.caller.toLowerCase() + ', ' + branchText(e.branches[0]);
  if (e.branches?.length)
    return 'Change approval conditions for ' + scope(e) + ' at account level.';
  if (e.caller === 'All callers' && e.risk === 'reroutes')
    return `Change who approves or how often for ${scope(e)} at account level.`;
  if (e.caller === 'All callers')
    return `Apply ${ruleCount(row)} to ${scope(e)} at account level.`;
  const target = scope(e);
  const when =
    e.condition && e.condition !== 'true'
      ? ' ' + (e.when || 'when the condition matches')
      : '';
  const uncertain = e.groups.some((g) => g.after === 'Impact unknown');
  if (
    uncertain ||
    (e.decision === 'Allow' &&
      e.groups.some((g) => g.after !== 'Explicitly allowed')) ||
    (e.decision === 'Ask' && e.groups.some((g) => !g.after.startsWith('Ask ')))
  ) {
    return `Set ${e.decision} for ${e.caller} on ${target}${when}. Check the effective outcomes below.`;
  }
  if (e.decision === 'Ask' && e.recipient) {
    if (e.caller_approves) {
      const frequency = e.cadence === 'every call' ? 'every time' : e.cadence;
      return `The caller approves their own calls to ${target}${when}. Ask ${e.recipient} ${frequency}.`;
    }
    if (e.cadence === 'every call')
      return `Ask ${e.recipient} to approve every call ${e.caller} makes to ${target}${when}.`;
    return `Ask ${e.recipient} to approve calls by ${e.caller} to ${target} ${e.cadence}${when}.`;
  }
  if (e.decision === 'Allow')
    return `Allow ${e.caller} to use ${target} without approval${when}.`;
  if (e.decision === 'Deny')
    return `Block calls by ${e.caller} to ${target}${when}.`;
  return `${['Remove', 'Disable'].includes(e.decision) ? e.decision : 'Change'} ${ruleCount(row)} for ${e.caller} on ${target}.`;
}

export function riskLabel(row: ReviewSummary): string {
  if (row.summary.loosens) return 'May loosen access';
  switch (row.effect?.risk) {
    case 'tightens':
      return 'Tightens access';
    case 'reroutes':
      return 'Still needs approval';
    case 'same':
      return 'Same effective access';
    case 'loosens':
      return 'May loosen access';
    default:
      return 'Impact unknown · check before applying';
  }
}

export function copyId(id: string): unknown {
  const prefix = id.slice(0, 8);
  return html`<button
    type="button"
    class="copy-id"
    title="Copy proposal ID"
    aria-label=${'Copy proposal ID ' + prefix}
    @click=${async (event: Event) => {
      event.preventDefault();
      event.stopPropagation();
      try {
        await navigator.clipboard.writeText(prefix);
        showToast('Proposal ID copied', 'success');
      } catch {
        showToast('Select the proposal ID to copy it.', 'warning');
      }
    }}
  >
    #${prefix} ⧉
  </button>`;
}

export type ProposalPreview = Pick<
  PolicyProposal,
  'id' | 'status' | 'effect' | 'proposer_name' | 'expires_at' | 'submitted_at'
> &
  Partial<Pick<PolicyProposal, 'simulation' | 'summary'>>;

export function people(row: ProposalPreview): string {
  const e = row.effect;
  const by =
    'Proposed by ' +
    (row.proposer_name || missingMember) +
    (row.submitted_at
      ? ' · ' + new Date(row.submitted_at).toLocaleString()
      : '');
  if (e?.branches?.length)
    return (
      by +
      ' · Account rule for all callers. Other restrictions may still apply.'
    );
  if (!e) return `Caller · Not recorded · ${by} · See technical details`;
  return `Caller · ${e.caller ?? missingMember} · ${by} · Approval route (who approves future calls) · ${e.recipient || (['Allow', 'Deny'].includes(e.decision) ? 'No approval needed' : 'Check rules')}`;
}

export function inboxRow(row: ProposalPreview, target: string): unknown {
  const title =
    row.effect?.branches?.length === 1 &&
    row.effect.groups.flatMap((g) => g.tools).length === 1
      ? branchText(row.effect.branches[0])
      : row.effect
        ? row.effect.decision + ' · ' + scope(row.effect)
        : 'Rule proposal';
  return html`<div class="proposal-link">
    <a href=${target + '?proposal=' + encodeURIComponent(row.id)}>
      <span
        ><strong>${title}</strong>
        · ${row.status === 'conflict' ? 'Conflict · ' : ''}Expires
        ${formatFutureRelativeTime(row.expires_at, new Date())}
        <br />${people(row)}
        ${row.summary?.loosens || row.effect?.risk === 'loosens' ? html`<br /><strong>May loosen access</strong>` : nothing}
        ${row.simulation ? html`<br />${replayText(row.simulation)}` : nothing}</span
      > </a
    >${copyId(row.id)}
  </div>`;
}

export function replayText(simulation: PolicyProposal['simulation']): string {
  if (!simulation.days) return 'No past calls checked';
  const skipped = simulation.sampled - simulation.compared;
  const result = !simulation.sampled
    ? 'No recent calls found'
    : !simulation.compared
      ? 'No past calls checked'
      : simulation.changed
        ? simulation.changed +
          ' of ' +
          simulation.compared +
          ' decisions would change'
        : 'No decisions would change in ' +
          simulation.compared +
          ' checked calls';
  return (
    'Last ' +
    simulation.days +
    ' days · ' +
    result +
    ' · ' +
    skipped +
    ' skipped'
  );
}

export function receipt(
  row: ReviewSummary,
  modern: boolean,
  next?: string | null
): unknown {
  const rules = modern ? '/console/rules' : '/console/policies';
  if (row.resubmitted_as)
    return html`<div role="status" tabindex="-1" class="receipt">
      Resubmitted for review.
      <a href=${rules + '?proposal=' + encodeURIComponent(row.resubmitted_as)}
        >View new proposal</a
      >
    </div>`;
  return html`<div role="status" tabindex="-1" class="receipt">
    <strong>Rule proposal #${row.id.slice(0, 8)} ${row.status}</strong>
    <p>${sentence(row)}</p>
    ${row.reason ? html`<p>Reason · ${row.reason}</p>` : nothing}
    <a href=${rules}>View rules</a> ·
    ${
      next === null
        ? 'All caught up'
        : html`<a
            href=${next ? rules + '?proposal=' + encodeURIComponent(next) : rules + '?review=next'}
            >Review next</a
          >`
    }
  </div>`;
}
