import { LitElement, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import type { ConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import type { FleetFinding } from '../device-fleet-api';
import { Directory, filter } from './tool-directory';
import {
  inventory,
  path,
  keyOf,
  label,
  route,
  evidenceStyles,
  type Key,
} from './extension-evidence';
import { when } from '../views/authed/agent-collection';
import { CAPABILITY_FILTER_LABELS, SOURCE_LABELS } from './extension-decision';

interface ContextRow extends Key {
  id: string;
  name: string;
  effective_state: string;
  decidable: boolean;
  direct?: string;
  attribution: string;
  sessions?: number;
  last_load?: string;
  last_seen_at?: string;
  device_count: number;
}

/** Embedded views only narrow evidence. The review always opens the full identity. */
@customElement('extension-context')
export class ExtensionContext extends LitElement {
  static styles = evidenceStyles;
  @property({ attribute: false }) session!: ConsoleSession;
  @property() agentId = '';
  @property() fingerprint = '';
  @property() initialFilter = '';
  @property({ attribute: false }) finding?: FleetFinding;
  @state() private data?: Directory<ContextRow>;
  @state() private denied = false;
  @state() private fields: Record<string, string> = {};
  private off?: () => void;
  private timer?: number;
  private lastCount?: number;
  private clear(): void {
    this.data?.pager.disconnect();
    this.data = undefined;
    this.denied = true;
    clearTimeout(this.timer);
  }
  disconnectedCallback(): void {
    this.off?.();
    this.off = undefined;
    this.clear();
    super.disconnectedCallback();
  }
  protected willUpdate(changes: Map<PropertyKey, unknown>): void {
    if (
      !this.off ||
      ['session', 'agentId', 'fingerprint', 'finding', 'initialFilter'].some(
        (k) => changes.has(k)
      )
    ) {
      this.off?.();
      this.denied = false;
      this.off = this.session.cache.onDispose(() => this.clear());
      this.fields = {
        sort: 'name',
        state:
          (
            {
              needs_decision: 'waiting',
              not_allowed: 'unapproved',
              content_changed: 'content_changed',
            } as Record<string, string>
          )[this.initialFilter] || '',
      };
      const evidence = this.finding?.evidence;
      if (evidence?.extension_id)
        Object.assign(this.fields, {
          agent_kind: evidence.agent_kind,
          extension_kind: evidence.kind,
          extension_id: evidence.extension_id,
          state: '',
        });
      this.read();
    }
  }
  private read(): void {
    this.data?.pager.disconnect();
    this.data = undefined;
    if (
      !hasPermission(this.session.permissions, 'view_agents') ||
      this.denied ||
      !this.isConnected
    )
      return;
    const d = new Directory<ContextRow>(
      this,
      this.session,
      path,
      { ...this.fields, agent_id: this.agentId, fingerprint: this.fingerprint },
      () => {
        if (d === this.data) this.clear();
      }
    );
    this.data = d;
  }
  private change(k: string, v: string): void {
    this.fields = { ...this.fields, [k]: v };
    this.read();
  }
  protected updated(): void {
    const count = this.data?.totals?.matched;
    if (count !== undefined && count !== this.lastCount) {
      this.lastCount = count;
      this.dispatchEvent(
        new CustomEvent('extensions-loaded', { detail: { count, more: false } })
      );
    }
  }
  render(): unknown {
    const data = this.data;
    if (!data || this.denied)
      return html`<p>
        You cannot review discoveries here. <a href="/console">Home</a>
      </p>`;
    return html`<div class="stack">
      ${this.agentId ? html`<small>Only authenticated loads identify this agent. Device and type reports do not prove use.</small>` : nothing}
      <div class="bar">
        <sl-input
          clearable
          size="small"
          placeholder="Search extensions"
          aria-label="Search extensions"
          @sl-input=${(e: Event) => {
            const text = (e.target as HTMLInputElement).value;
            clearTimeout(this.timer);
            this.timer = window.setTimeout(
              () => this.change('query', text),
              180
            );
          }}
        ></sl-input>
        ${
          this.agentId
            ? filter(
                'All evidence',
                this.fields.attribution || '',
                [
                  ['direct', 'Direct loads'],
                  ['device', 'On this device'],
                  ['type', 'Type only'],
                ],
                (v) => this.change('attribution', v)
              )
            : nothing
        }
        ${filter(
          'All states',
          this.fields.state,
          [
            ['waiting', 'Needs review'],
            ['approved', 'Approved'],
            ['unapproved', 'Denied'],
            ['content_changed', 'Content changed'],
            ['content_unverified', 'Unverified'],
            ['unknown', 'Undecided'],
          ],
          (v) => this.change('state', v)
        )}
        ${filter('All sources', this.fields.source_kind || '', Object.entries(SOURCE_LABELS), (v) => this.change('source_kind', v))}
        ${filter('All capabilities', this.fields.capability || '', Object.entries(CAPABILITY_FILTER_LABELS), (v) => this.change('capability', v))}
        <a href=${inventory}>Account inventory</a>
        ${
          this.fields.extension_id
            ? html`<sl-button
                size="small"
                @click=${() => {
                  this.fields = { sort: 'name', state: '' };
                  this.read();
                }}
                >Show full inventory</sl-button
              >`
            : nothing
        }
        <span class="count" aria-live="polite"
          >${data.totals ? data.pager.rows.length + ' of ' + data.totals.matched : nothing}</span
        >
      </div>
      ${data.render(
        'Extensions',
        [
          { label: 'Extension', sort: 'name' },
          { label: 'Decision', sort: 'decision' },
          { label: 'Evidence' },
          { label: 'Last report', sort: 'seen' },
        ],
        (r) => {
          const params = new URLSearchParams(
            this.fingerprint ? { device: this.fingerprint, tab: 'devices' } : {}
          );
          const href = inventory + route(r);
          return {
            id: r.id,
            name: r.name,
            href: href + (params.size ? '?' + params : ''),
            facts: [
              r.effective_state === 'unapproved'
                ? 'Denied'
                : r.effective_state.replace(/_/g, ' '),
              html`${label(r)} ·
              ${r.direct ? 'Direct load' : this.fingerprint ? 'Installed' : r.attribution === 'device' ? 'On this device' : 'Type only'}`,
              when(r.last_seen_at),
            ],
            actions: html`<section>
              ${r.sessions ? html`Seat report · ${r.sessions} sessions in 90 days · ${when(r.last_load)} · Machine unknown` : 'Load unknown'}
              ${r.decidable ? html`<a href=${href + '?review=1'}>Review across all machines</a>` : nothing}
              <extension-reports
                class="full"
                .session=${this.session}
                .filters=${{ ...keyOf(r), view: 'installations', fingerprint: this.fingerprint, agent_id: this.agentId }}
              ></extension-reports>
            </section>`,
          };
        },
        (s) => this.change('sort', s),
        this.fields.extension_id
          ? 'This installation is no longer reported.'
          : 'No matching reports.',
        true
      )}
    </div>`;
  }
}
