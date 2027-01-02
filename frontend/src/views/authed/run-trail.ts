import { html, nothing, type TemplateResult } from 'lit';
import { fetchWithAuth } from '../../api';
import { REST_API_PREFIX } from '../../api-path';
import { consoleHref } from '../../console-route-aliases';
import { executionStatusLabel } from '../../utils/execution-presentation';
import type { RunApprovalEvidence, RunCase } from '../../work-case-api';

const reasons = {
  success: 'On success',
  failure: 'On failure',
  agent: 'Agent called',
  retry: 'Retry',
  resume: 'Resume',
  linked: 'Linked run',
};

interface Link {
  id: string;
  direction: 'parent' | 'child';
  name: string;
  status: string;
  at: string;
  reason: keyof typeof reasons;
}

type Decision = RunApprovalEvidence & {
  requested_at: string;
  resolved_at: string | null;
  approvers: string[];
};

export interface RunTrail {
  id: string;
  links: Link[];
  next_offset: number | null;
  approvals: Decision[];
  receipts: (RunCase['publications'][number] & { id: string })[];
  receipts_shortened: boolean;
}

export async function readTrail(
  id: string,
  offset: number,
  signal: AbortSignal
): Promise<RunTrail> {
  const path = '/cases/run/' + encodeURIComponent(id) + '/trail';
  const response = await fetchWithAuth(
    REST_API_PREFIX + path + (offset ? '?offset=' + offset : ''),
    { signal, cache: 'no-store' }
  );
  if (!response.ok) throw new Error('Run trail unavailable');
  const data: RunTrail = await response.json();
  if (
    data.id !== id ||
    !Array.isArray(data.links) ||
    !Array.isArray(data.approvals) ||
    !Array.isArray(data.receipts)
  )
    throw new Error('Unexpected run trail');
  return data;
}

function relationship(link: Link): TemplateResult {
  const parent = link.direction === 'parent';
  const refused = link.status === 'REFUSED';
  const destination =
    consoleHref('/console/flows/executions/' + encodeURIComponent(link.id)) +
    '?tab=timeline';
  const action = parent
    ? 'Started by'
    : refused
      ? 'Start refused'
      : 'Started next';
  return html`<div class="trail-link run-check">
    <span
      >${action}
      <a
        href=${destination}
        aria-label=${action + ' ' + link.name + ' · Open run'}
        ><bdi>${link.name}</bdi></a
      ></span
    >
    <span class="trail-reason"
      >${reasons[link.reason]} ·
      <strong
        >${refused ? 'Refused' : executionStatusLabel(link.status)}</strong
      ></span
    >
  </div>`;
}

export function startedBy(trail?: RunTrail): TemplateResult | typeof nothing {
  const parents = trail?.links.filter((link) => link.direction === 'parent');
  return parents?.length ? html`${parents.map(relationship)}` : nothing;
}

function decision(item: Decision, label: string): TemplateResult {
  const result = {
    succeeded: 'Call succeeded',
    failed: 'Call failed',
    refused: 'Call refused',
    cancelled: 'Call cancelled',
  };
  const labels = {
    declined: item.automatic === 'ai' ? 'Denied by AI review' : 'Denied',
    expired: 'Not answered',
    cancelled: 'Cancelled',
    pending: item.deadline_passed ? 'Deadline passed' : 'Pending decision',
    approved: item.automatic
      ? {
          ai: 'Approved by AI review',
          timeout: 'Approved on timeout',
          unreviewed: 'Approved without review',
        }[item.automatic]
      : 'Approved',
  };
  const outcome = item.outcome
    ? result[item.outcome]
    : {
        allowed: 'Allowed · outcome unknown',
        denied: 'Permission denied',
        held: 'Held for approval',
        timed_out: 'Permission timed out',
      }[item.enforcement!] ||
      (item.status === 'approved' ? 'Outcome unknown' : '');
  const failed = item.status === 'approved' && item.outcome === 'failed';
  const names =
    item.automatic || item.status !== 'approved' ? [] : item.approvers;
  return html`<span
    >${names.length ? html`<bdi>${names.join(', ')}</bdi> · ` : nothing}
    <strong>${labels[item.status]}${failed ? ' · call failed' : ''}</strong>
    ${!failed && outcome ? ' · ' + outcome : ''} ·
    <bdi>${label}</bdi></span
  >`;
}

export interface TrailEvent {
  kind: 'trail';
  timestamp: string;
  key: string;
  body: TemplateResult;
}

/** Keep proof at run level, even when only one tool name looks plausible. */
export function trailEvents(
  trail: RunTrail,
  showApprovals: boolean
): TrailEvent[] {
  const events: TrailEvent[] = [];
  function add(timestamp: string, key: string, body: TemplateResult): void {
    events.push({ kind: 'trail', timestamp, key: 'trail-' + key, body });
  }
  for (const link of trail.links) {
    if (link.direction === 'child')
      add(link.at, 'child-' + link.id, relationship(link));
  }
  const approvals = showApprovals ? trail.approvals : [];
  for (const item of approvals) {
    // When tool names repeat, give the request and its decision the same
    // short label. Only the server-verified request id pairs those rows.
    const similar = approvals.filter(
      (other) => other.tool_name === item.tool_name
    );
    const label =
      similar.length === 1
        ? item.tool_name
        : item.tool_name +
          ' (' +
          (similar.length - similar.indexOf(item)) +
          ')';
    const href = consoleHref(
      '/console/approval/' + encodeURIComponent(item.approval_id)
    );
    add(
      item.requested_at,
      'request-' + item.approval_id,
      html`<div class="trail-link">
        <span><bdi>${label}</bdi> requested</span>
        <a href=${href} aria-label=${'Open approval for ' + label}
          >Open approval</a
        >
      </div>`
    );
    add(
      item.resolved_at || item.called_at,
      'decision-' + item.approval_id,
      decision(item, label)
    );
  }
  for (const receipt of trail.receipts) {
    const provider =
      new Map([
        ['github', 'GitHub'],
        ['gitlab', 'GitLab'],
        ['bitbucket', 'Bitbucket'],
      ]).get(receipt.provider) || receipt.provider;
    const action =
      new Map([
        ['comment', 'a comment'],
        ['approve', 'an approval'],
        ['request_changes', 'a request for changes'],
      ]).get(receipt.review_action) || 'a review';
    add(
      receipt.at || '',
      'receipt-' + receipt.id,
      html`<div class="trail-receipt">
        <strong
          >${provider} confirmed ${action} on #${receipt.pull_request}</strong
        >
        <details>
          <summary>Run receipt</summary>
          <bdi>${receipt.repository}</bdi> · #${receipt.pull_request} ·
          ${receipt.review_action}
          <div class="timeline-meta">
            Confirmed for this run. No individual call was identified.
          </div>
        </details>
      </div>`
    );
  }
  return events;
}
