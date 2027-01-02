import { css, html, LitElement, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import type SlCheckbox from '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import { readInboxPage, type InboxRow } from '../console-inbox-item';
import { pressConsoleLink } from '../console-transition';
import {
  getRiskOverview,
  RISK_SETTINGS_HREF,
  RiskRequestError,
  startRiskChecks,
  type RiskOverview,
} from '../extension-risk-api';
import { checkOf, costWords } from '../utils/extension-risk';
import { stepOf } from '../utils/extension-step';
import { extensionDetailHref } from './inbox-discovery';

const POLL_MS = 3000;
/** Rows one page of the Inbox returns at most. */
const PAGE = 50;
/** More than one confirmation can name. The rest is offered again after it. */
const MOST = 500;

const count = (n: number, one: string, many = `${one}s`): string =>
  `${n.toLocaleString()} ${n === 1 ? one : many}`;

/**
 * The suggestion above new and changed extensions: let a model read them, then
 * approve together what it read in full and found no risk in.
 *
 * It never decides. Approve all hands the exact rows to the Inbox, which asks,
 * offers Undo and compares every version again before it saves.
 */
@customElement('inbox-risk-checks')
export class InboxRiskChecks extends LitElement {
  @state() private overview?: RiskOverview;
  @state() private rows?: InboxRow[];
  @state() private open = false;
  @state() private busy = false;
  @state() private auto = false;
  @state() private problem = '';
  private timer = 0;
  private token = 0;
  private wasChecking = false;

  static styles = css`
    :host {
      display: block;
      font-size: var(--console-text-body);
    }
    section {
      display: grid;
      gap: var(--sl-spacing-small);
      padding: var(--sl-spacing-small) var(--sl-spacing-medium);
      margin: 0 0 var(--sl-spacing-small);
      border: 1px solid var(--console-hairline);
      border-radius: var(--sl-border-radius-large);
      background: var(--console-surface);
    }
    .line {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
    }
    .line > div {
      flex: 1 1 18rem;
      min-width: 0;
      overflow-wrap: anywhere;
    }
    .line + .line {
      border-top: 1px solid var(--console-hairline);
      padding-top: var(--sl-spacing-small);
    }
    p {
      margin: 0;
    }
    .meta {
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
    }
    .acts {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: var(--sl-spacing-x-small);
    }
    a {
      color: var(--console-link-color);
    }
    ul {
      list-style: none;
      margin: 0;
      padding: 0;
      max-height: 20rem;
      overflow: auto;
    }
    li {
      padding-block: var(--sl-spacing-2x-small);
      border-top: 1px solid var(--console-hairline);
      overflow-wrap: anywhere;
    }
    li small {
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
    }
    sl-checkbox::part(label) {
      font-size: var(--console-text-meta);
    }
    sl-button[variant='success']::part(base) {
      background: color-mix(
        in srgb,
        var(--sl-color-success-500) 16%,
        transparent
      );
      border-color: transparent;
      color: var(--sl-color-success-800);
    }
    @media (max-width: 767px), (pointer: coarse) {
      sl-button {
        --sl-input-height-small: 44px;
      }
      .meta a,
      sl-checkbox {
        display: inline-flex;
        align-items: center;
        min-height: 44px;
      }
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    document.addEventListener('visibilitychange', this.refresh);
    this.refresh();
  }

  disconnectedCallback(): void {
    document.removeEventListener('visibilitychange', this.refresh);
    clearTimeout(this.timer);
    ++this.token;
    super.disconnectedCallback();
  }

  /** Read again what is checked and what is left. The Inbox calls it too. */
  refresh = (): void => {
    clearTimeout(this.timer);
    if (document.visibilityState !== 'hidden') void this.load();
  };

  private async load(): Promise<void> {
    const token = ++this.token;
    try {
      const overview = await getRiskOverview();
      if (token === this.token) this.show(overview);
    } catch (error) {
      if (token !== this.token) return;
      // A server without checks, or a person who may not read them.
      if (
        error instanceof RiskRequestError &&
        [403, 404].includes(error.status)
      )
        this.overview = undefined;
      else if (this.wasChecking) this.again();
    }
  }

  private again(): void {
    clearTimeout(this.timer);
    this.timer = window.setTimeout(this.refresh, POLL_MS);
  }

  private show(overview: RiskOverview): void {
    const before = this.overview?.counts.clear;
    this.overview = overview;
    if (before !== overview.counts.clear) {
      this.rows = undefined;
      if (this.open && overview.counts.clear) void this.list();
    }
    if (overview.counts.checking) {
      this.wasChecking = true;
      this.again();
    } else if (this.wasChecking) {
      this.wasChecking = false;
      // Rows get their result and their order once, not under a reader's eyes.
      this.dispatchEvent(
        new CustomEvent('inbox-risk-checked', { bubbles: true, composed: true })
      );
    }
  }

  private async start(): Promise<void> {
    const model = this.overview?.model_id;
    if (!model || this.busy) return;
    this.busy = true;
    this.problem = '';
    const token = ++this.token;
    try {
      const overview = await startRiskChecks(model, this.auto);
      this.wasChecking = true;
      if (token === this.token) this.show(overview);
    } catch (error) {
      const moved = error instanceof RiskRequestError && error.status === 409;
      this.problem = moved
        ? 'The model changed meanwhile. Read the estimate again.'
        : error instanceof Error
          ? error.message
          : 'Could not start the check.';
      if (moved) void this.load();
    } finally {
      this.busy = false;
    }
  }

  /** Every item without a risk, at the version that waits now. */
  private async read(): Promise<InboxRow[]> {
    const rows: InboxRow[] = [];
    let cursor: string | null = null;
    do {
      const page = await readInboxPage(
        { state: 'waiting', kind: 'discoveries', clear: true },
        cursor,
        PAGE
      );
      rows.push(...page.items);
      cursor = page.next_cursor;
    } while (cursor && rows.length < MOST);
    return rows.filter(
      (row) => checkOf(row)?.clear === true && stepOf(row) === 'decide'
    );
  }

  private async list(): Promise<InboxRow[]> {
    this.problem = '';
    try {
      const rows = await this.read();
      this.rows = rows;
      return rows;
    } catch {
      this.problem = 'Could not load the list. Try again.';
      return [];
    }
  }

  private toggle(): void {
    this.open = !this.open;
    if (this.open && !this.rows) void this.list();
  }

  private async approveAll(event: Event): Promise<void> {
    if (this.busy) return;
    const opener = event.currentTarget as HTMLElement;
    this.busy = true;
    let rows: InboxRow[];
    try {
      // The list may be minutes old. What is approved is what waits now.
      rows = await this.list();
    } finally {
      this.busy = false;
    }
    if (!rows.length || !this.isConnected) return;
    this.dispatchEvent(
      new CustomEvent('inbox-risk-approve', {
        detail: { rows, opener },
        bubbles: true,
        composed: true,
      })
    );
  }

  private renderClear(overview: RiskOverview): unknown {
    const { clear, look, high, partial, unreadable, no_version, own } =
      overview.counts;
    if (!clear) return nothing;
    const apart = [
      high && `${high.toLocaleString()} high risk`,
      look && `${look.toLocaleString()} to look at closer`,
      partial + unreadable &&
        `${(partial + unreadable).toLocaleString()} not read in full`,
      no_version &&
        `${no_version.toLocaleString()} without a single version to check`,
      own && `${own.toLocaleString()} of Preloop’s own hooks`,
    ].filter(Boolean);
    return html`<div class="line" data-clear>
        <div>
          <p>
            <strong>${count(clear, 'change')}, no risk found.</strong>
          </p>
          <p class="meta">
            ${apart.length ? `Not included: ${apart.join(', ')}. ` : ''}A model
            can miss a risk.
          </p>
        </div>
        <div class="acts" style="flex: none">
          <sl-button
            size="small"
            variant="text"
            data-list
            aria-expanded=${this.open ? 'true' : 'false'}
            aria-controls="clear"
            @click=${() => this.toggle()}
            >${this.open ? 'Hide list' : 'Show list'}</sl-button
          >
          <sl-button
            size="small"
            variant="success"
            data-approve-all
            ?disabled=${this.busy}
            @click=${(event: Event) => void this.approveAll(event)}
            >${clear > 1 ? `Approve all ${clear.toLocaleString()}` : 'Approve'}</sl-button
          >
        </div>
      </div>
      ${
        this.open
          ? html`<ul id="clear" aria-label="Changes without a risk found">
              ${(this.rows ?? []).map(
                (row) =>
                  html`<li>
                    <a
                      @pointerdown=${pressConsoleLink}
                      href=${extensionDetailHref(row)}
                      >${row.title}</a
                    >
                    <small>${row.detail}</small>
                  </li>`
              )}
              ${this.rows ? nothing : html`<li role="status">Loading…</li>`}
            </ul>`
          : nothing
      }`;
  }

  private renderOpen(overview: RiskOverview): unknown {
    const { checking, failed, unreadable, no_version } = overview.counts;
    const others = unreadable + no_version;
    if (checking)
      return html`<div class="line" role="status" data-checking>
        <div>
          ${overview.model_name ?? 'A model'} is checking.
          ${count(checking, 'change')} left. You can decide meanwhile.
        </div>
      </div>`;
    const left = overview.to_check;
    if (!left) return nothing;
    const settings = html`<a
      @pointerdown=${pressConsoleLink}
      href=${RISK_SETTINGS_HREF}
      >${overview.model_id ? 'Change model' : 'Choose a model'}</a
    >`;
    if (overview.problem || !overview.model_id)
      return html`<div class="line" data-problem>
        <div>
          <p>
            ${count(left, 'change is', 'changes are')} not checked:
            ${overview.problem ?? 'the account has no model for this'}.
          </p>
          <p class="meta">
            You can still read and decide each one below. ${settings}
          </p>
        </div>
      </div>`;
    return html`<div class="line" data-check>
      <div>
        <p>
          ${
            failed
              ? `${count(failed, 'change')} could not be checked by ${overview.model_name}${overview.last_failure ? `: ${overview.last_failure}` : ''}.`
              : `Let ${overview.model_name} read ${left === 1 ? 'the change' : `all ${left.toLocaleString()} changes`} for risks first.`
          }
        </p>
        <p class="meta">
          Their stored text goes to this model. ${costWords(overview)}. It only
          advises, you decide.
          ${others ? `${count(others, 'other')} cannot be checked. ` : ''}${settings}
        </p>
        ${
          overview.can_change_auto && !overview.auto_check
            ? html`<sl-checkbox
                size="small"
                ?checked=${this.auto}
                @sl-change=${(event: Event) =>
                  (this.auto = (event.currentTarget as SlCheckbox).checked)}
                >Also check new changes from now on</sl-checkbox
              >`
            : nothing
        }
      </div>
      <div class="acts" style="flex: none">
        <sl-button
          size="small"
          data-start
          ?loading=${this.busy}
          ?disabled=${this.busy}
          @click=${() => void this.start()}
          >${failed === left ? 'Check again' : `Check ${left.toLocaleString()}`}</sl-button
        >
      </div>
    </div>`;
  }

  render(): unknown {
    const { overview } = this;
    if (!overview) return nothing;
    const { clear, checking } = overview.counts;
    if (!clear && !checking && !overview.to_check && !this.problem)
      return nothing;
    return html`<section aria-label="Risk check">
      ${this.renderClear(overview)} ${this.renderOpen(overview)}
      ${this.problem ? html`<p role="alert">${this.problem}</p>` : nothing}
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-risk-checks': InboxRiskChecks;
  }
}
