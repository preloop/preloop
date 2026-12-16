import { html, nothing, type TemplateResult } from 'lit';
import { agentKindLabel, AGENT_KIND_PRESENTATION } from '../utils/agent-kinds';
import type { SessionRow, SessionViewFilters } from '../session-reader-api';
import {
  artifactLabels,
  dayBoundary,
  localDay,
  ranges,
  sortLabels,
  stateLabels,
} from '../views/authed/session-criteria';
import './session-embedding-settings';

export function filterFields(
  f: SessionViewFilters,
  rows: SessionRow[],
  agents: Map<string, string>,
  workspaces: Map<string, string>,
  costs: boolean,
  change: (next: SessionViewFilters) => void,
  settings: boolean,
  toggle: () => void
): TemplateResult {
  const kinds = new Set([
    ...Object.keys(AGENT_KIND_PRESENTATION),
    ...rows.map((r) => r.agent_kind).filter((kind): kind is string => !!kind),
  ]);
  const sources = new Set([
    'cli',
    'desktop_agent',
    'flow_execution',
    'flow_conversation',
    ...rows.map((row) => row.source),
  ]);
  if (f.source) sources.add(f.source);
  if (f.agent_kind) kinds.add(f.agent_kind);
  const select = (
    key: keyof SessionViewFilters,
    label: string,
    options: Record<string, string>,
    empty?: string
  ): TemplateResult =>
    html`<label
      >${label}
      <select
        name=${key}
        @change=${(e: Event) => change({ ...f, [key]: (e.target as HTMLSelectElement).value || undefined })}
      >
        ${empty ? html`<option value="">${empty}</option>` : nothing}
        ${Object.entries(options).map(([id, text]) => html`<option value=${id} ?selected=${String(f[key] ?? '') === id}>${text}</option>`)}
      </select></label
    >`;
  const relative = f.relative_minutes;
  return html` <div class="states" role="group" aria-label="State">
      ${(Object.keys(stateLabels) as Array<keyof typeof stateLabels>).map(
        (state) => html`
          <label class="choice"
            ><input
              type="checkbox"
              name=${state}
              .checked=${f.state === state}
              @change=${() => change({ ...f, state: f.state === state ? undefined : state })}
            />${stateLabels[state]}</label
          >
        `
      )}
    </div>
    <label class="choice"
      ><input
        type="checkbox"
        name="can_continue"
        .checked=${!!f.can_continue}
        @change=${() => change({ ...f, can_continue: !f.can_continue })}
      />Can continue</label
    >
    <span class="meta"
      >Include sessions that can receive or queue your next message.</span
    >
    <div class="grid">
      ${select('sort', 'Sort by', costs ? sortLabels : { live: 'Live first', started: 'Start time', last_activity: 'Last activity', requests: 'Requests' })}
      ${select('agent_id', 'Agent', Object.fromEntries(agents), 'All agents')}
      ${select('agent_kind', 'Agent kind', Object.fromEntries([...kinds].map((k) => [k, agentKindLabel(k)])), 'All kinds')}
      ${select('source', 'Source', Object.fromEntries([...sources].map((k) => [k, k.replace(/_/g, ' ')])), 'All sources')}
      <label
        >Workspace<input
          name="workspace_id"
          list="workspaces"
          maxlength="256"
          placeholder="Workspace ID"
          .value=${f.workspace_id || ''}
          @input=${(e: Event) => change({ ...f, workspace_id: (e.target as HTMLInputElement).value || undefined })}
      /></label>
      <datalist id="workspaces">
        ${[...workspaces].map(([id, label]) => html`<option value=${id}>${label}</option>`)}
      </datalist>
      ${select('has_artifacts', 'Has artifacts', artifactLabels, 'Any session')}
      <label
        >Date range<select
          name="range"
          @change=${(e: Event) => {
            const value = (e.target as HTMLSelectElement).value;
            change({
              ...f,
              relative_minutes: Number(value) || undefined,
              start_date: value === 'custom' ? '' : undefined,
              end_date: undefined,
            });
          }}
        >
          <option value="">All time</option>
          ${Object.entries(ranges).map(([n, label]) => html`<option value=${n} ?selected=${Number(n) === relative}>${label}</option>`)}
          ${relative && !ranges[relative] ? html`<option selected value=${relative}>Last ${relative} minutes</option>` : nothing}
          <option
            value="custom"
            ?selected=${f.start_date != null || !!f.end_date}
          >
            Custom
          </option>
        </select></label
      >
      ${
        f.start_date != null || !!f.end_date
          ? html` <label
                >Start date<input
                  type="date"
                  .value=${localDay(f.start_date)}
                  @change=${(e: Event) => change({ ...f, start_date: dayBoundary((e.target as HTMLInputElement).value) ?? '' })}
              /></label>
              <label
                >End date<input
                  type="date"
                  .value=${localDay(f.end_date, true)}
                  @change=${(e: Event) => change({ ...f, end_date: dayBoundary((e.target as HTMLInputElement).value, true) })}
              /></label>`
          : nothing
      }
    </div>
    <button class="link" aria-expanded=${settings} @click=${toggle}>
      ${settings ? 'Hide semantic search settings' : 'Semantic search settings'}
    </button>
    ${settings ? html`<session-embedding-settings></session-embedding-settings>` : nothing}`;
}
