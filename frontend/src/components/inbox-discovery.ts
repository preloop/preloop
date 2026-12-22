import { pressConsoleLink } from '../console-transition';
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import type { InboxRow } from '../console-inbox-item';
import './short-hash';
import { isHash } from './short-hash';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import { extensionSelection } from '../console-inbox-bulk';
import consoleStyles from '../styles/console-styles.css?inline';
import { agentKindLabel } from '../utils/agent-kinds';
import { formatLocalDateTime, formatRelativeTime } from '../utils/date';

/** A discovery grouped by decision identity, as the routed read projects it. */
export interface DiscoveryEvidence {
  agent_kind: string;
  extension_kind: string;
  extension_id?: string;
  name?: string;
  versions?: string[];
  sources?: string[];
  devices: number;
  fingerprint?: string;
  reason?: string;
  content_hash?: string;
  missing_hash?: boolean;
  evidence_only?: boolean;
  review_id?: string;
  device_refs?: string[];
  people?: number;
  approval_state?: string;
  effective_state?: string;
  pin_count?: number;
  content_hashes?: Array<{ content_hash?: string | null; count?: number }>;
  capabilities?: string[];
  last_seen_at?: string | null;
}

const KIND_WORDS: Record<string, string> = {
  skill: 'Skill',
  command: 'Command',
  subagent: 'Subagent',
  plugin: 'Plugin',
  mcp_server: 'MCP server',
  hook: 'Hook',
  agent: 'Agent type',
};

function plural(count: number, word: string): string {
  return `${count} ${word}${count === 1 ? '' : 's'}`;
}

@customElement('inbox-discovery')
export class InboxDiscovery extends LitElement {
  @property({ attribute: false }) row?: InboxRow;
  /** Home: the same facts as one meta line, actions at the right. */
  @property({ type: Boolean, reflect: true }) compact = false;
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        min-width: 0;
        overflow-wrap: anywhere;
      }
      .meta {
        margin: 0;
        line-height: 1.5;
      }
      .what {
        margin: var(--sl-spacing-x-small) 0;
        color: var(--console-meta-color);
      }
      .actions {
        margin-top: var(--sl-spacing-small);
      }
      .actions a {
        display: inline-flex;
        align-items: center;
        min-height: var(--sl-input-height-small);
      }
      @media (max-width: 767px), (pointer: coarse) {
        .actions a {
          min-height: 44px;
        }
      }
      .actions {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
      }
      a {
        color: var(--console-link-color);
      }
      a.pending,
      a:active {
        background: var(--sl-color-primary-100);
        color: var(--sl-color-primary-800);
      }
      [role='alert'] {
        font-size: var(--console-text-meta);
        color: var(--sl-color-warning-800);
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button {
          --sl-input-height-small: 44px;
        }
        :host(:not([compact])) a {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
          min-width: 44px;
        }
      }
      /* Home (compact): who and where on one meta line, the state or the
         chosen consequence under it, the actions at the right on wide and
         under the text on narrow. Inbox never sets compact. */
      :host([compact]) {
        display: grid;
        grid-template-columns: minmax(0, 1fr);
        column-gap: var(--sl-spacing-large);
        container-type: inline-size;
      }
      :host([compact]) > * {
        grid-column: 1;
      }
      :host([compact]) .meta,
      :host([compact]) .what {
        margin: 0;
        font-size: var(--console-text-meta);
        line-height: 1.45;
        color: var(--console-meta-color);
      }
      :host([compact]) .what {
        margin-top: 2px;
        color: var(--sl-color-neutral-800);
      }
      :host([compact]) .what b {
        font-weight: 600;
      }
      :host([compact]) .actions {
        margin-top: var(--sl-spacing-x-small);
      }
      :host([compact]) .links,
      :host([compact]) .decide {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
      }
      :host([compact]) .actions {
        justify-content: space-between;
        column-gap: var(--sl-spacing-medium);
      }
      :host([compact]) .decide {
        gap: var(--sl-spacing-small);
        margin-inline-start: auto;
      }
      /* The review is the one decision path; it reads as the primary link. */
      :host([compact]) .decide a {
        font-weight: 600;
      }

      @media (max-width: 767px), (pointer: coarse) {
        :host([compact]) .links a {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
          min-width: 44px;
        }
        /* The 44 px link line carries its own space above and below. */
        :host([compact]) .actions {
          margin-top: 0;
        }
      }
      /* Tablet and wider: the links sit beside the facts, never below. */
      @container (min-width: 40rem) {
        :host([compact]) .actions {
          grid-column: 2;
          grid-row: 1 / span 2;
          align-self: center;
          justify-content: flex-end;
          margin-top: 0;
          max-width: 16rem;
        }
      }
    `,
  ];

  private get evidence(): DiscoveryEvidence | undefined {
    return this.row?.evidence as unknown as DiscoveryEvidence | undefined;
  }

  focusDecision(options?: FocusOptions): boolean {
    const target =
      this.renderRoot.querySelector<HTMLElement>('.decide a') ??
      this.renderRoot.querySelector<HTMLElement>('a');
    target?.focus(options);
    return Boolean(target);
  }

  /** Who reported it, from where, in which version and source. */
  private metaLine(evidence: DiscoveryEvidence): unknown {
    const kind = KIND_WORDS[evidence.extension_kind] ?? evidence.extension_kind;
    const agentWords = agentKindLabel(evidence.agent_kind);
    const people = evidence.people
      ? `${evidence.people} ${evidence.people === 1 ? 'person' : 'people'}`
      : '';
    // A device without a name reports its 64-character fingerprint.
    const named = (evidence.device_refs ?? []).filter((r) => !isHash(r));
    const hashes = (evidence.device_refs ?? []).filter(isHash);
    const refs = named.join(', ');
    const parts: unknown[] = [
      evidence.extension_kind === 'agent'
        ? `${kind} · ${evidence.name && evidence.name !== evidence.agent_kind ? evidence.name : agentWords}`
        : `${kind} for ${agentWords}`,
    ];
    if (this.compact)
      // Home: the reporters said once, with the devices they name.
      parts.push(
        `${plural(evidence.devices, 'device')}${people ? ', ' + people : ''}${refs ? ': ' + refs : ''}`
      );
    else {
      parts.push(
        `Reported by ${plural(evidence.devices, 'device')}${people ? ' and ' + people : ''}`
      );
      if (refs) parts.push(refs);
    }
    if (hashes.length)
      parts.push(
        html`${this.compact ? '' : 'Unnamed '}${hashes.map((hash, i) => html`${i ? ', ' : ''}<short-hash label="device" .value=${hash}></short-hash>`)}`
      );
    parts.push(
      evidence.versions?.length
        ? `Version ${evidence.versions.join(', ')}`
        : 'Version not reported'
    );
    if (evidence.sources?.length) parts.push(evidence.sources.join(', '));
    if (evidence.pin_count)
      parts.push(plural(evidence.pin_count, 'pinned version'));
    parts.push(this.stateWords(evidence));
    const seen = evidence.last_seen_at;
    if (seen)
      parts.push(
        html`last seen
          <time datetime=${seen} title=${formatLocalDateTime(seen)}
            >${formatRelativeTime(seen)}</time
          >`
      );
    return html`<p class="meta">
      ${parts.map((part, i) => html`${i ? ' · ' : ''}${part}`)}
    </p>`;
  }

  /** The state, said once in people's words, on the meta line. */
  private stateWords(evidence: DiscoveryEvidence): string {
    if (this.row?.state === 'decided') return 'Reviewed';
    if (evidence.extension_kind === 'agent') return 'Check reported version';
    if (evidence.effective_state === 'content_changed')
      return evidence.approval_state === 'unapproved'
        ? 'Content changed since denial'
        : 'Content changed outside its pin';
    return evidence.approval_state === 'unknown'
      ? 'Not yet decided'
      : 'Content not verified';
  }

  render(): unknown {
    const e = this.evidence,
      row = this.row;
    if (!row || !e) return nothing;
    const session = currentConsoleSession();
    const canReview =
      session?.enabled &&
      hasPermission(session.permissions, 'manage_agents') &&
      hasPermission(session.permissions, 'view_agents') &&
      row.eligible &&
      row.state === 'waiting';
    if (e.extension_kind === 'device') {
      const device = e.fingerprint;
      return html`<p class="meta">
          ${e.reason === 'missing' ? 'Send a complete inventory report.' : e.reason === 'version' ? 'Check the reported agent version.' : 'Check managed settings and report again.'}
        </p>
        <div class="actions">
          ${device && /^[0-9a-f]{64}$/.test(device) ? html`<a @pointerdown=${pressConsoleLink} href=${'/console/devices/' + device + '?tab=evidence'}>Check evidence</a>` : nothing}
        </div>`;
    }
    const agent = e.extension_kind === 'agent';
    const selection = extensionSelection(row);
    const valid =
      e.agent_kind && (agent || (e.extension_kind && e.extension_id));
    const path = agent
      ? '/console/agents?reviewType=' + encodeURIComponent(e.agent_kind)
      : '/console/agents/extensions/' +
        [e.agent_kind, e.extension_kind, e.extension_id || '']
          .map(encodeURIComponent)
          .join('/');
    const query = new URLSearchParams();
    if (!agent) query.set('review', '1');
    if (e.review_id) query.set('reviewId', e.review_id);
    if (e.content_hash) query.set('hash', e.content_hash);
    const target = path + (query.size ? (agent ? '&' : '?') + query : '');
    query.delete('review');
    const detail = agent
      ? '/console/agents?kinds=' + encodeURIComponent(e.agent_kind)
      : path + (selection?.review_id ? '?' + query : '');
    const changed = e.effective_state === 'content_changed';
    return html`${this.metaLine(e)}
      ${
        !this.compact && !agent
          ? html`<div class="what">
              ${e.evidence_only ? 'Request a named report before deciding.' : nothing}
              ${
                e.content_hash
                  ? html`<p class="meta">
                      Reported hash ·
                      <short-hash
                        label="content hash"
                        .value=${e.content_hash}
                      ></short-hash>
                    </p>`
                  : nothing
              }
              ${e.missing_hash ? 'Content could not be verified. Ask for a fresh report.' : changed && e.pin_count ? 'Compare the changed content with the previous pins.' : ''}
            </div>`
          : nothing
      }
      <div class="actions">
        ${valid && !e.evidence_only ? html`<span class="links"><a @pointerdown=${pressConsoleLink} href=${detail}>Open in Agents</a></span>` : nothing}
        ${canReview && valid && (agent || selection) ? html`<span class="decide"><a @pointerdown=${pressConsoleLink} href=${target}>${agent ? 'Review agent type' : changed ? 'Review changed content' : 'Review extension'}</a></span>` : nothing}
      </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-discovery': InboxDiscovery;
  }
}
