import { pressConsoleLink } from '../console-transition';
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { INBOX_CHANGED_EVENT, type InboxRow } from '../console-inbox-item';
import './short-hash';
import { isHash } from './short-hash';
import consoleStyles from '../styles/console-styles.css?inline';
import { agentKindLabel } from '../utils/agent-kinds';
import { formatLocalDateTime, formatRelativeTime } from '../utils/date';
import {
  evidenceOf,
  extensionSelection,
  happened,
  mayDecideExtensions,
  nounOf,
  reviewReason,
  stepOf,
  type DiscoveryEvidence,
} from '../utils/extension-step';
import { visibleText } from '../utils/visible-text';
import './extension-change';
import './extension-risk-result';

function plural(count: number, word: string): string {
  return `${count} ${word}${count === 1 ? '' : 's'}`;
}

function extensionPath(e: DiscoveryEvidence): string {
  return (
    '/console/agents/extensions/' +
    [e.agent_kind, e.extension_kind, e.extension_id || '']
      .map(encodeURIComponent)
      .join('/')
  );
}

function reviewQuery(e: DiscoveryEvidence): URLSearchParams {
  const query = new URLSearchParams();
  if (e.review_id) query.set('reviewId', e.review_id);
  if (e.content_hash) query.set('hash', e.content_hash);
  return query;
}

/** The page that decides a discovery which needs more than one press. */
export function extensionReviewHref(row: InboxRow): string {
  const e = evidenceOf(row);
  const query = reviewQuery(e);
  if (e.extension_kind === 'agent')
    return (
      '/console/agents?reviewType=' +
      encodeURIComponent(e.agent_kind) +
      (query.size ? '&' + query : '')
    );
  return extensionPath(e) + '?review=1' + (query.size ? '&' + query : '');
}

export function extensionDetailHref(row: InboxRow): string {
  const e = evidenceOf(row);
  return extensionPath(e) + (e.review_id ? '?' + reviewQuery(e) : '');
}

interface InventoryItem {
  name: string;
  extension_kind: string;
  extension_id: string;
  review_id: string;
  content_hash?: string;
  devices: number;
  versions: string[];
  sources: string[];
  ready: boolean;
  blocked: boolean;
  check: { risk?: string | null; own?: boolean };
  text: { state: string };
}

interface Preview {
  token: string;
  items: InventoryItem[];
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
      .inventory {
        max-height: 45vh;
        overflow: auto;
        padding-inline-start: var(--sl-spacing-large);
      }
      .inventory li {
        padding: var(--sl-spacing-x-small) 0;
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
    return this.row && evidenceOf(this.row);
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
    const noun = nounOf(evidence.extension_kind) || 'extension';
    const kind = noun[0].toUpperCase() + noun.slice(1);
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
      parts.push(plural(evidence.pin_count, 'approved version'));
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

  /** What happened and when, said once in people's words. */
  private stateWords(evidence: DiscoveryEvidence): unknown {
    if (this.row?.state === 'decided') return 'Reviewed';
    if (evidence.extension_kind === 'agent') return 'Check reported version';
    const { at, text, title } = happened(this.row!);
    const when = at
      ? html` <time datetime=${at} title=${title}>${text}</time>`
      : nothing;
    if (evidence.change === 'unreadable' || evidence.missing_hash)
      return 'Its content could not be read';
    if (evidence.effective_state === 'content_changed')
      return html`Changed${when} since
      ${evidence.approval_state === 'unapproved' ? 'it was denied' : 'the approved version'}`;
    return html`New, first seen${when}`;
  }

  @state() private preview?: Preview;
  @state() private busy = false;
  @state() private feedback = '';
  @state() private saved = false;

  protected willUpdate(changed: Map<PropertyKey, unknown>): void {
    if (changed.has('row')) {
      this.preview = undefined;
      this.feedback = '';
      this.saved = false;
      this.busy = false;
    }
  }

  private async inventoryRequest(row: InboxRow, token?: string): Promise<void> {
    if (this.busy || !row.eligible || !row.evidence.review_id) return;
    this.busy = true;
    this.feedback = '';
    try {
      const url =
        REST_API_PREFIX +
        '/console/inbox/inventory/' +
        encodeURIComponent(String(row.evidence.review_id));
      const response = await fetchWithAuth(
        url,
        token
          ? {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ token }),
            }
          : {}
      );
      if (!response.ok) throw new Error();
      const result = await response.json();
      if (this.row !== row || !this.isConnected) return;
      if (!token) this.preview = result;
      else {
        this.saved = true;
        this.feedback = 'Approved ' + result.approved + ' items.';
        this.preview = undefined;
        window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
      }
    } catch {
      if (this.row === row) {
        this.preview = undefined;
        this.feedback =
          'Could not confirm the inventory. Review the current list again.';
      }
    } finally {
      if (this.row === row) this.busy = false;
    }
  }

  private inventory(row: InboxRow): unknown {
    if (this.compact)
      return html`<a href="/console/inbox?kind=discoveries"
        >Review inventory</a
      >`;
    const preview = this.preview;
    const ready = preview?.items.filter((item) => item.ready).length ?? 0;
    const held = preview?.items.filter((item) => item.blocked).length ?? 0;
    return html`
      <p class="meta">${row.detail}</p>
      ${this.feedback ? html`<p role="status">${this.feedback}</p>` : nothing}
      ${
        !this.saved && row.eligible
          ? html`<sl-button
              size="small"
              ?disabled=${this.busy}
              @click=${() => (preview ? (this.preview = undefined) : void this.inventoryRequest(row))}
              >${preview ? 'Close list' : 'Review inventory'}</sl-button
            >`
          : nothing
      }
      ${
        preview
          ? html`
              <p>
                ${held ? `Your rule blocks calls to ${held} of these items until approved.` : 'Nothing is blocked by this review.'}
                Approval covers only the versions listed here, across the
                account.
              </p>
              <ol class="inventory" tabindex="0" aria-label="Reported versions">
                ${preview.items.map((item) => {
                  const target = extensionReviewHref({
                    ...row,
                    evidence: { ...item, agent_kind: row.evidence.agent_kind },
                  });
                  return html`<li>
                    <a href=${target}>${visibleText(item.name)}</a> ·
                    ${nounOf(item.extension_kind)} ·
                    ${item.versions.join(', ') || 'Version not reported'}
                    ${item.content_hash ? html`<short-hash label="content" .value=${item.content_hash}></short-hash>` : nothing}
                    ${item.blocked ? ' · Blocked' : ''}
                    ${item.check.own ? ' · Preloop’s own hook' : item.check.risk ? ' · Risk ' + item.check.risk : ''}
                    ${item.extension_kind !== 'agent' && item.text.state !== 'full' ? ' · Full text unavailable' : ''}
                    ${item.ready ? '' : ' · Review separately'}
                  </li>`;
                })}
              </ol>
              ${ready < preview.items.length ? html`<p>Items without a single verifiable version stay open for individual review.</p>` : nothing}
              ${
                ready
                  ? html`<sl-button
                      variant="primary"
                      ?loading=${this.busy}
                      @click=${() => void this.inventoryRequest(row, preview.token)}
                      >${ready === preview.items.length ? 'Approve all ' : 'Approve '}${ready}</sl-button
                    >`
                  : nothing
              }
            `
          : nothing
      }
    `;
  }

  render(): unknown {
    const e = this.evidence,
      row = this.row;
    if (!row || !e) return nothing;
    if (e.extension_kind === 'inventory') return this.inventory(row);
    const canReview =
      mayDecideExtensions() && row.eligible && row.state === 'waiting';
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
    const target = extensionReviewHref(row);
    const detail = agent
      ? '/console/agents?kinds=' + encodeURIComponent(e.agent_kind)
      : extensionDetailHref(row);
    const changed = e.effective_state === 'content_changed';
    return html`${this.metaLine(e)}
      ${
        !this.compact && !agent
          ? html`<div class="what">
              ${e.description ? html`<p class="meta">${visibleText(e.description)}</p>` : nothing}
              ${reviewReason(row)}
              <extension-risk-result .row=${row}></extension-risk-result>
              ${
                e.content_hash
                  ? html`<extension-change .row=${row}></extension-change>`
                  : nothing
              }
            </div>`
          : nothing
      }
      <div class="actions">
        ${valid && !e.evidence_only ? html`<span class="links"><a @pointerdown=${pressConsoleLink} href=${detail}>Open in Agents</a></span>` : nothing}
        ${canReview && valid && (agent || selection) && (this.compact || stepOf(row) === 'review') ? html`<span class="decide"><a @pointerdown=${pressConsoleLink} href=${target}>${agent ? 'Review agent type' : changed ? 'Review the change' : 'Review'}</a></span>` : nothing}
      </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-discovery': InboxDiscovery;
  }
}
