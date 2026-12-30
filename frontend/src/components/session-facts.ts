import { html, nothing, type TemplateResult } from 'lit';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import type {
  AccountRuntimeSessionListResponse,
  SessionSearchResponse,
  SessionSearchSnippet,
} from '../types';
import type { SessionRow } from '../session-reader-api';
import { sessionOwner } from '../utils/session-labels';
import { sessionTitle } from '../utils/session-title';
import {
  sessionCaseHref,
  sessionEntryMode,
  sessionHref,
} from '../utils/session-window';
import { formatAbsoluteTime } from '../utils/date';
import { offlineReasonText } from '../utils/talk-control';
import { talkRoutePath } from '../utils/talk-window';
import { stateLabels } from '../views/authed/session-criteria';
import { agent, cost, duration, sessionPrice } from './session-table';

export function sessionFacts(
  row: SessionRow,
  extra: AccountRuntimeSessionListResponse | undefined,
  costs: boolean
): TemplateResult {
  const c = row.control;
  const more = extra?.items.find((s) => s.id === row.runtime_session_id);
  const related = extra?.related_sessions ?? [];
  const tokens = more?.token_usage;
  const permitted =
    costs &&
    row.cost_withheld === false &&
    (!row.runtime_session_id ||
      (extra?.cost_withheld === false && more?.cost_withheld === false));
  const fields = [
    ['State', stateLabels[row.state]],
    ['Agent', agent(row)],
    ['Model', row.model || 'Unreported'],
    ['Turns', row.turn_count],
    ['Duration', duration(row.duration_seconds)],
    ['Started', formatAbsoluteTime(row.started_at)],
    ['Last activity', formatAbsoluteTime(row.last_activity_at)],
    ['Last exchange', formatAbsoluteTime(row.last_exchange_at) || 'Unreported'],
    ['Requests', row.request_count],
    ['Cost', permitted ? sessionPrice(row) : null],
    ['Owner', row.same_owner_as_parent ? null : sessionOwner(row)],
    [
      'In control',
      row.same_controller_as_parent || row.controller_name === sessionOwner(row)
        ? null
        : row.controller_name,
    ],
    [
      row.conversation_id || row.source === 'flow_execution'
        ? 'Runner'
        : 'Machine',
      row.same_machine_as_parent ? null : row.machine || 'Not reported',
    ],
    ['Queued prompts', c?.queued_prompts],
    [
      'Delivery',
      c?.delivery === 'queue'
        ? 'Can queue'
        : c?.delivery === 'send'
          ? 'Can continue'
          : 'Read only',
    ],
    ['Offline', offlineReasonText(c?.offline_reason)],
    ['Turns remaining', c?.remaining_turns],
    ['Source', row.source.replace(/_/g, ' ')],
    ['Workspace', more?.terminal_location?.workspace_label],
    ['Directory', more?.cwd],
    ['First prompt', more?.first_prompt],
    [
      'Tokens',
      tokens?.total_tokens
        ? `${tokens.total_tokens.toLocaleString()} · ${tokens.prompt_tokens.toLocaleString()} in · ${tokens.completion_tokens.toLocaleString()} out`
        : null,
    ],
    [
      'Notes',
      more?.note_count
        ? `${more.note_count}${more.latest_note_author_display ? ' · Last from ' + more.latest_note_author_display : ''}`
        : null,
    ],
    ['Waste score', more?.optimization_waste_score],
    [
      'Potential savings',
      permitted &&
      more?.optimization_potential_savings_usd != null &&
      Number.isFinite(more.optimization_potential_savings_usd)
        ? cost(more.optimization_potential_savings_usd)
        : null,
    ],
  ];
  return html`<strong>${sessionTitle(row)}</strong>
    <dl>
      ${fields.map(([name, value]) =>
        value == null
          ? nothing
          : html`<dt>${name}</dt>
              <dd>${value}</dd>`
      )}
    </dl>
    ${row.agent_id ? html`<a href=${'/console/agents/' + encodeURIComponent(row.agent_id)}>Open agent</a>` : nothing}
    ${row.can_continue && (row.agent_id || row.conversation_id) ? html`<a href=${talkRoutePath(row.agent_id ?? '', row.runtime_session_id, { conversationId: row.conversation_id ?? undefined, sourceContext: 'sessions-home' })}>Open conversation</a>` : nothing}
    ${Object.entries(more?.artifact_counts ?? {}).map(([kind, n]) => (n ? html`<a href=${sessionHref(row.id) + '&has_artifacts=' + encodeURIComponent(kind)}>${n} · ${kind.replace(/_/g, ' ')}</a>` : nothing))}
    ${related.map((s) => html`<a href=${sessionCaseHref(s.id, { mode: sessionEntryMode(s) })}>${s.id === more?.parent_session_id ? 'Parent' : 'Subsession'} · ${sessionTitle(s)}</a>`)}
    <sl-copy-button
      .value=${new URL(sessionCaseHref(row.id, { mode: sessionEntryMode(row) }), location.origin).href}
      copy-label="Copy link"
      ><span slot="copy-icon">Copy link</span></sl-copy-button
    >`;
}

function excerpt(snippet: SessionSearchSnippet): TemplateResult {
  const turn =
    snippet.artifact?.activity_id ??
    ([
      'gateway_interaction',
      'tool_call',
      'transcript_message',
      'operator_note',
    ].includes(snippet.source_kind)
      ? snippet.source_id
      : null);
  const cue = snippet.artifact?.cue_start;
  return html`<a href=${sessionHref(snippet.runtime_session_id, turn)}>
    <span class="meta"
      >${snippet.artifact?.name || snippet.source_kind.replace(/_/g, ' ')} ·
      ${formatAbsoluteTime(snippet.occurred_at)}
      ${cue == null ? nothing : ' · ' + Math.floor(cue / 60) + ':' + String(Math.floor(cue % 60)).padStart(2, '0')}</span
    >
    <span
      >${snippet.text?.split(/<\/?mark>/g).map((text, index) => (index % 2 ? html`<mark>${text}</mark>` : text)) || 'Text unavailable'}</span
    >
  </a>`;
}

export function rankedMatches(
  results: SessionSearchResponse,
  rows: SessionRow[],
  matches?: AccountRuntimeSessionListResponse
): TemplateResult {
  return html`
    ${matches?.search_warning ? html`<span class="meta">${matches.search_warning}</span>` : nothing}
    ${results.degraded?.semantic ? html`<span class="meta">Related matches are unavailable. Showing keyword matches.</span>` : nothing}
    ${!results.backfill_complete ? html`<span class="meta">Some older turns have not been indexed yet.</span>` : nothing}
    ${results.indexed_from ? html`<span class="meta">Indexed from ${formatAbsoluteTime(results.indexed_from)} through ${formatAbsoluteTime(results.indexed_through)}.</span>` : nothing}
    ${
      results.results.length
        ? results.results.map((match) => {
            const id = match.runtime_session_id;
            const row =
              rows.find((r) => r.runtime_session_id === id) ??
              matches?.items.find((r) => r.id === id);
            return html`<div class="match">
              <a
                href=${sessionCaseHref(row?.id ?? id, { mode: row && sessionEntryMode(row) })}
                ><strong> ${sessionTitle(row ?? match)}</strong></a
              >
              ${match.snippets.map(excerpt)}
            </div>`;
          })
        : 'No matching turns.'
    }
  `;
}
