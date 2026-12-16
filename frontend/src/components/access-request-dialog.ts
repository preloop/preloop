import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { ApiError } from '../api';
import { personalAccessRequest } from '../access-request-route';
import { currentConsoleSession } from '../console-session';
import { consoleDialogStyles } from '../styles/console-dialog';
import consoleStyles from '../styles/console-styles.css?inline';
import {
  accessChanged,
  accessRead,
  type Assignment,
  type AccessPage,
  type Principal,
} from '../services/people-access';
import type { ToolSet } from '../services/tool-sets';
import {
  outcomeLabel,
  type AccessPreview,
  type AllowsState,
} from './what-this-allows';
import './what-this-allows';
import './console-windowed-list';

export interface AccessLaunch {
  ask?: string;
  agent?: boolean;
  status?: string;
  request?: string;
  decline?: boolean;
  subject?: string;
  kind?: Principal;
  set?: string;
  revoke?: boolean;
}

export function accessLaunch(search: string): AccessLaunch | null {
  const params = new URLSearchParams(search);
  const personal = personalAccessRequest(params);
  if (personal) return personal;
  const request = params.get('request');
  if (request) return { request, decline: params.has('decline') };
  if (params.has('give') || params.get('dialog') === 'give') {
    const kind = params.get('kind');
    return {
      subject: params.get('give') || '',
      kind: kind === 'teams' || kind === 'agents' ? kind : 'users',
      set: params.get('set') || '',
      revoke: params.has('revoke'),
    };
  }
  return null;
}

interface Receipt {
  agent_access?: boolean;
  id: string;
  state: string;
  case_id: string | null;
  decision_reason?: string;
}
interface Own {
  revision?: string;
  tool?: string;
  server?: string;
  case_id?: string;
  limited?: boolean;
  after?: AccessPreview['outcome'];
  if_signed_in?: AccessPreview['outcome'];
  request?: Receipt;
}
interface Review {
  agent_access?: boolean;
  revision: string;
  name: string;
  current: string;
  proposed: string;
  affected: {
    id: string;
    name: string;
    before: number;
    after: number | null;
    remaining: string[];
  }[];
  case_id?: string;
  reason?: string;
  message?: string;
  can_grant?: boolean;
  tool?: string;
  server?: string;
  before?: AccessPreview;
  after?: AccessPreview;
}

export const accessStyles = [
  unsafeCSS(consoleStyles),
  consoleDialogStyles,
  css`
    :host {
      display: block;
      min-width: 0;
      overflow-wrap: anywhere;
    }
    p {
      line-height: 1.55;
      margin: var(--sl-spacing-small) 0;
    }
    h2,
    h3 {
      font-size: var(--console-text-body);
      margin: var(--sl-spacing-medium) 0 var(--sl-spacing-small);
    }
    a {
      color: var(--console-link-color);
    }
    .meta,
    small {
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
    }
    .line {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-small);
      flex-wrap: wrap;
    }
    .item {
      padding: var(--sl-spacing-small) 0;
      border-bottom: 1px solid var(--console-hairline);
    }
    label {
      display: grid;
      gap: var(--sl-spacing-x-small);
      margin-block: var(--sl-spacing-small);
    }
    select,
    input,
    textarea {
      box-sizing: border-box;
      min-width: 0;
      max-width: 100%;
      border: 1px solid var(--sl-input-border-color);
      border-radius: var(--sl-border-radius-medium);
      padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
      color: var(--sl-input-color);
      background: var(--sl-input-background-color);
      font: inherit;
      min-height: var(--sl-input-height-small);
    }
    textarea {
      resize: vertical;
      width: 100%;
    }
    sl-dialog {
      --width: 36rem;
    }
    sl-dialog::part(title) {
      font-size: var(--sl-font-size-large);
      font-weight: 600;
    }
    sl-dialog::part(body) {
      padding-top: 0;
      overscroll-behavior: contain;
    }
    sl-dialog::part(footer) {
      border-top: 1px solid var(--console-hairline);
    }
    [role='alert'] {
      color: var(--sl-color-danger-700);
    }
    .title .meta {
      font-weight: 400;
      margin-bottom: var(--sl-spacing-2x-small);
    }
    .title:focus {
      outline: none;
    }
    .stroke {
      height: 1em;
      background: var(--console-hairline);
      margin-block: var(--sl-spacing-medium);
      border-radius: var(--sl-border-radius-small);
    }
    .stroke:nth-child(even) {
      width: 65%;
    }
    @media (max-width: 767px), (pointer: coarse) {
      sl-button {
        --sl-input-height-small: 44px;
      }
      a,
      summary,
      select,
      input,
      textarea {
        min-height: 44px;
      }
      a,
      summary {
        display: inline-flex;
        align-items: center;
        min-width: 44px;
      }
    }
    @media (max-width: 767px) {
      sl-dialog::part(base) {
        left: 0;
      }
      sl-dialog::part(panel) {
        width: 100%;
        max-width: 100%;
        height: 100dvh;
        max-height: 100dvh;
        border-radius: 0;
      }
      sl-dialog::part(footer) {
        padding: var(--sl-spacing-small) var(--sl-spacing-medium)
          max(var(--sl-spacing-medium), env(safe-area-inset-bottom));
      }
    }
    @media (prefers-reduced-motion: reduce) {
      sl-dialog::part(panel) {
        transition: none;
        animation: none;
      }
    }
  `,
];

const statusText: Record<string, string> = {
  pending: 'Waiting for an admin',
  granted: 'Access given',
  withdrawn: 'Request withdrawn',
  declined: 'Request declined',
  sign_in_required: 'Sign-in still needed',
};

@customElement('access-request-dialog')
export class AccessRequestDialog extends LitElement {
  static styles = accessStyles;
  @property({ attribute: false }) launch: AccessLaunch = {};
  @state() private step: 'subject' | 'tools' | 'ask' | 'review' | 'verify' =
    'subject';
  @state() private choices: Assignment[] = [];
  private cursors: string[] = [];
  private nextCursor: string | null = null;
  @state() private sets: ToolSet[] = [];
  @state() private selected = '';
  @state() private kind: Principal = 'users';
  @state() private binding = '';
  @state() private own?: Own;
  @state() private review?: Review;
  @state() private receipt?: Receipt;
  @state() private reason = '';
  @state() private decline = false;
  @state() private error = '';
  @state() private busy = false;
  @state() private sending = false;
  @state() private fresh = false;
  @state() private denied = false;
  @state() private search = '';
  private controller = new AbortController();
  private release?: () => void;
  private timer?: number;
  private retry?: () => Promise<void>;

  private get asking(): boolean {
    return !!(this.launch.agent || this.launch.ask);
  }

  connectedCallback(): void {
    super.connectedCallback();
    this.release = currentConsoleSession()?.cache.onDispose(() => {
      this.controller.abort();
      this.reason = '';
      this.own = this.review = this.receipt = undefined;
      this.choices = [];
      this.sets = [];
      this.denied = true;
      this.close();
    });
    this.selected = this.launch.subject || '';
    this.kind = this.launch.kind || 'users';
    this.binding = this.launch.revoke ? 'revoke' : this.launch.set || '';
    this.decline = !!this.launch.decline;
    this.step = this.launch.status
      ? 'verify'
      : this.asking
        ? 'ask'
        : this.launch.request
          ? 'review'
          : this.selected
            ? 'tools'
            : 'subject';
    void this.run(this.load);
  }
  protected async firstUpdated(): Promise<void> {
    // An initially open Shoelace dialog skips its initial focus event.
    if (!this.launch.agent) return;
    const dialog = this.renderRoot.querySelector('sl-dialog')!;
    await dialog.updateComplete;
    if (this.isConnected) await dialog.show();
  }

  disconnectedCallback(): void {
    this.release?.();
    clearTimeout(this.timer);
    this.controller.abort();
    super.disconnectedCallback();
  }
  private close(): void {
    this.dispatchEvent(
      new CustomEvent('access-close', { bubbles: true, composed: true })
    );
  }
  private async run(task: () => Promise<void>, write = false): Promise<void> {
    if (this.sending) return;
    clearTimeout(this.timer);
    this.controller.abort();
    const controller = (this.controller = new AbortController());
    this.busy = true;
    this.sending = write;
    this.error = '';
    this.retry = undefined;
    try {
      await task.call(this);
    } catch (error) {
      if (controller.signal.aborted) return;
      this.denied =
        error instanceof ApiError &&
        ([401, 403].includes(error.status) ||
          (this.launch.agent === true && error.status === 404));
      if (this.denied) {
        this.review = undefined;
        this.own = this.receipt = undefined;
        this.reason = '';
      }
      const conflict = error instanceof ApiError && error.status === 409;
      this.error = this.denied
        ? 'You cannot change access here. An account admin can review your access.'
        : conflict
          ? 'Access changed. Check the current limits again.'
          : error instanceof ApiError
            ? error.message
            : 'Could not check access. Try again.';
      if (write || conflict) {
        this.review = undefined;
        this.fresh = false;
      }
      this.retry =
        this.asking || this.launch.request || this.step !== 'review'
          ? this.load
          : this.compare;
    } finally {
      if (!controller.signal.aborted) {
        this.busy = this.sending = false;
      }
    }
  }
  private async load(): Promise<void> {
    const signal = this.controller.signal;
    if (this.launch.status) {
      const result = await accessRead<Receipt>(
        '/access-requests/' + encodeURIComponent(this.launch.status),
        signal
      );
      if (!signal.aborted) {
        this.receipt = result;
        this.step = 'verify';
      }
    } else if (this.asking) {
      const result = await accessRead<Own>(
        this.launch.agent
          ? '/agent/access-request'
          : '/me/effective-access?case_id=' +
              encodeURIComponent(this.launch.ask!),
        signal
      );
      if (signal.aborted) return;
      if (this.launch.agent) {
        this.step = 'ask';
        this.receipt = undefined;
        if (
          !result.revision ||
          !result.tool ||
          (result.request &&
            (!result.request.agent_access ||
              !result.request.id ||
              result.request.case_id ||
              result.request.state !== 'pending'))
        )
          throw new Error();
      }
      this.own = result;
      if (result.request && result.request.state !== 'withdrawn') {
        this.receipt = result.request;
        this.step = 'verify';
      }
    } else if (this.launch.request || this.launch.revoke) {
      await this.compare();
    } else if (this.step === 'subject') {
      const query = new URLSearchParams({ q: this.search, source: this.kind });
      const cursor = this.cursors[this.cursors.length - 1];
      if (cursor) query.set('cursor', cursor);
      const page = await accessRead<AccessPage<Assignment>>(
        '/access-directory?' + query,
        signal
      );
      if (!signal.aborted) {
        if (page.can_manage === false)
          throw new ApiError('Access unavailable', 403);
        this.nextCursor = page.next_cursor;
        this.choices = page.items.filter((item) => item.id.startsWith('m:'));
      }
    } else {
      const sets = await accessRead<ToolSet[]>('/tool-sets', signal);
      if (!signal.aborted) {
        this.sets = sets.filter((set) => set.enabled);
        if (
          this.binding &&
          !['revoke', 'clear'].includes(this.binding) &&
          !this.sets.some((set) => set.id === this.binding)
        ) {
          this.binding = '';
          this.error =
            'That selection is no longer available. Choose another tool set.';
        }
      }
    }
  }
  private subjects(delay = false): void {
    this.controller.abort();
    this.choices = [];
    this.selected = '';
    this.nextCursor = null;
    clearTimeout(this.timer);
    if (delay) {
      this.busy = true;
      this.timer = window.setTimeout(() => this.run(this.load), 200);
    } else void this.run(this.load);
  }

  private get draft(): unknown {
    const action = ['clear', 'revoke'].includes(this.binding)
      ? this.binding
      : 'assign';
    return {
      kind: this.kind,
      subject_id: this.selected,
      action,
      tool_set_id: action === 'assign' ? this.binding : null,
    };
  }
  private async compare(): Promise<void> {
    this.review = undefined;
    this.fresh = false;
    const signal = this.controller.signal;
    const review = this.launch.request
      ? await accessRead<Review>(
          '/access-requests/' +
            encodeURIComponent(this.launch.request) +
            '/preview',
          signal
        )
      : await accessRead<Review>(
          '/access-bindings/preview',
          signal,
          'POST',
          this.draft
        );
    if (signal.aborted) return;
    this.review = review;
    this.step = 'review';
    this.fresh =
      !!this.launch.request ||
      this.kind === 'teams' ||
      ['clear', 'revoke'].includes(this.binding);
  }
  private async save(): Promise<void> {
    const signal = this.controller.signal;
    let receipt: Receipt | undefined;
    if (this.launch.agent) {
      const sent = await accessRead<Receipt>(
        '/agent/access-request',
        signal,
        'POST',
        {
          revision: this.own!.revision,
          reason: this.reason.trim(),
        }
      );
      if (signal.aborted) return;
      const verified = await accessRead<Own>('/agent/access-request', signal);
      if (
        !sent.id ||
        !sent.agent_access ||
        sent.case_id !== null ||
        verified.request?.case_id !== null ||
        sent.state !== 'pending' ||
        verified.request?.id !== sent.id ||
        !verified.request.agent_access ||
        verified.request.state !== sent.state
      )
        throw new ApiError('Could not verify yet. Check again.', 502);
      receipt = verified.request;
    } else if (this.launch.ask) {
      receipt = await accessRead('/access-requests', signal, 'POST', {
        target: this.launch.ask,
        reason: this.reason.trim(),
      });
    } else if (this.launch.request) {
      receipt = await accessRead(
        '/access-requests/' +
          encodeURIComponent(this.launch.request) +
          '/decision',
        signal,
        'POST',
        {
          approved: !this.decline,
          revision: this.review!.revision,
          ...(this.decline ? { reason: this.reason.trim() } : {}),
        }
      );
      if (
        this.review?.agent_access &&
        (!receipt ||
          receipt.id !== this.launch.request ||
          !receipt.agent_access ||
          receipt.state !== (this.decline ? 'declined' : 'granted') ||
          receipt.case_id !== null)
      )
        throw new ApiError('Could not verify yet. Check again.', 502);
    } else {
      const saved = await accessRead<Review>(
        '/access-bindings',
        signal,
        'PUT',
        { ...(this.draft as object), revision: this.review!.revision }
      );
      if (!signal.aborted) this.review = saved;
    }
    if (signal.aborted) return;
    this.receipt = receipt;
    this.step = 'verify';
    this.reason = '';
    accessChanged();
  }
  private async withdraw(): Promise<void> {
    const signal = this.controller.signal;
    const result = await accessRead<Receipt>(
      '/access-requests/' + this.receipt!.id + '/withdraw',
      signal,
      'POST'
    );
    if (!signal.aborted) {
      if (
        this.receipt?.agent_access &&
        (!result.agent_access ||
          result.id !== this.receipt.id ||
          result.state !== 'withdrawn' ||
          result.case_id !== null)
      )
        throw new ApiError('Could not verify yet. Check again.', 502);
      this.receipt = result;
      accessChanged();
    }
  }
  private next(): void {
    if (this.step === 'subject') {
      this.step = 'tools';
      void this.run(this.load);
    } else if (this.step === 'tools') void this.run(this.compare);
    else if (this.step === 'ask') {
      this.step = 'review';
      void this.updateComplete.then(() =>
        this.renderRoot.querySelector<HTMLElement>('.title')?.focus()
      );
    } else if (this.step === 'review') void this.run(this.save, true);
    else void this.renderRoot.querySelector('sl-dialog')?.hide();
  }
  private back(): void {
    this.error = '';
    this.review = undefined;
    this.fresh = false;
    this.step = this.asking
      ? 'ask'
      : this.step === 'tools'
        ? 'subject'
        : 'tools';
    if (this.step !== 'ask') void this.run(this.load);
    else
      void this.updateComplete.then(() =>
        this.renderRoot.querySelector('textarea')?.focus()
      );
  }
  private get canContinue(): boolean {
    if (this.busy || this.denied || this.error) return false;
    if (this.step === 'subject') return !!this.selected;
    if (this.step === 'tools') return !!this.binding;
    if (this.step === 'verify') return true;
    if (this.asking)
      return (
        !!this.reason.trim() &&
        !!this.own?.tool &&
        (!this.launch.agent || !!this.own.revision)
      );
    return (
      !!this.review &&
      (this.decline
        ? !!this.reason.trim()
        : this.fresh &&
          (this.review.agent_access
            ? this.review.can_grant === true
            : this.review.can_grant !== false))
    );
  }
  private reasonField(): unknown {
    return html`<label
      >${this.decline ? 'Reason for declining' : this.launch.agent ? 'Why do you need the Preloop agent?' : 'Why do you need this tool?'}<textarea
        maxlength="500"
        rows="3"
        required
        .value=${this.reason}
        @input=${(e: Event) => (this.reason = (e.target as HTMLTextAreaElement).value)}
      ></textarea>
    </label>`;
  }
  private affected(review: Review): unknown {
    const line = (item: Review['affected'][number]) =>
      html`<p class="meta">
        ${item.name} ·
        ${item.after != null ? item.before + ' → ' + item.after + ' server tools before rules and sign-in · ' : ''}${item.remaining.length ? 'Also limited by ' + item.remaining.join(', ') : 'No other member or team limit'}
      </p>`;
    if (review.affected.length <= 10) return review.affected.map(line);
    return html`<console-windowed-list
      embedded
      label="Affected members"
      .rows=${review.affected}
      .present=${(item: Review['affected'][number]) => ({ id: item.id, name: item.name, href: '/console/people/' + item.id, facts: [], content: line(item) })}
    ></console-windowed-list>`;
  }
  private body(): unknown {
    const r = this.review;
    if (this.step === 'verify') {
      if (!this.receipt && !r) return nothing;
      return html`<p role="status">
          ${this.receipt ? statusText[this.receipt.state] : r?.name + ' · ' + r?.current}
        </p>
        ${this.receipt?.decision_reason ? html`<p>${this.receipt.decision_reason}</p>` : nothing}
        <p>
          ${this.receipt?.agent_access ? 'No conversation was started.' : this.receipt ? 'The original call has not been run again.' : 'The saved selection was checked. Other limits and rules still apply.'}
        </p>
        ${this.receipt?.state === 'pending' ? html`<sl-button size="small" ?disabled=${this.busy} @click=${() => this.run(this.withdraw, true)}>Withdraw</sl-button>` : nothing}
        ${this.receipt?.case_id ? html`<a href=${'/console/approvals/' + this.receipt.case_id}>Open refused case</a>` : nothing}`;
    }
    if (this.launch.agent)
      return html`<p>
          Ask an account admin to review your access to the
          <strong>Preloop agent</strong>.
        </p>
        ${
          this.step === 'ask'
            ? this.reasonField()
            : html`<h3>Your reason</h3>
                <p>${this.reason.trim()}</p>`
        }
        <p class="meta">
          Only your request and reason go to Inbox. Your conversation and draft
          stay private. Sending this request leaves your access unchanged.
        </p>`;
    if (this.launch.ask && !this.own?.tool)
      return html`<p>Open one of your refused calls to request access.</p>
        <a href="/console/inbox">Open Inbox</a>`;
    if (this.launch.ask)
      return html`<p>
          <strong>${this.own?.tool}</strong>
          ${this.own?.server ? 'on ' + this.own.server : ''} was refused.
        </p>
        <p class="meta">
          Ask an account admin to review this call. Sending a request leaves
          your access unchanged.
        </p>
        ${
          this.step === 'ask'
            ? this.reasonField()
            : html`<p>${this.reason}</p>
                <p>
                  Account admins will see your reason and the refused call. No
                  arguments are included in the notice.
                </p>
                <h3>What this allows</h3>
                <p>
                  ${
                    this.own?.after
                      ? html`Refused → ${outcomeLabel(this.own.after)} with a
                        private exception for this tool.
                        ${this.own.if_signed_in ? html`After sign-in · ${outcomeLabel(this.own.if_signed_in)}.` : nothing}
                        Other limits still apply.`
                      : 'This request asks for a review. A tool set cannot override a rule or provider decision.'
                  }
                </p>`
        }
        <a href=${'/console/approvals/' + encodeURIComponent(this.launch.ask)}
          >Open refused case</a
        >`;
    if (this.step === 'subject')
      return html`<label
          >Give access to<select
            @change=${(e: Event) => {
              this.kind = (e.target as HTMLSelectElement).value as Principal;
              this.cursors = [];
              this.subjects();
            }}
          >
            ${(['users', 'teams', 'agents'] as const).map((value, i) => html`<option value=${value} ?selected=${this.kind === value}>${['Person', 'Team', 'Agent'][i]}</option>`)}
          </select></label
        >
        <label
          >Search<input
            type="search"
            .value=${this.search}
            @input=${(e: Event) => {
              this.search = (e.target as HTMLInputElement).value;
              this.cursors = [];
              this.subjects(true);
            }}
        /></label>
        <label
          >Subject<select
            @change=${(e: Event) => (this.selected = (e.target as HTMLSelectElement).value)}
          >
            <option value="">
              ${this.busy ? 'Checking…' : this.choices.length ? 'Choose a subject' : 'No matches on this page'}
            </option>
            ${this.choices.map((row) => html`<option value=${row.subject_id} ?selected=${this.selected === row.subject_id}>${row.name} · ${row.selection || 'No assigned set'}</option>`)}
          </select></label
        >
        <div class="line">
          ${
            this.cursors.length
              ? html`<sl-button
                  size="small"
                  ?disabled=${this.busy}
                  @click=${() => {
                    this.cursors.pop();
                    this.subjects();
                  }}
                  >Previous subjects</sl-button
                >`
              : nothing
          }
          ${
            this.nextCursor
              ? html`<sl-button
                  size="small"
                  ?disabled=${this.busy}
                  @click=${() => {
                    this.cursors.push(this.nextCursor!);
                    this.subjects();
                  }}
                  >More subjects</sl-button
                >`
              : nothing
          }
        </div>`;
    if (this.step === 'tools')
      return html`<label
          >Tool set<select
            @change=${(e: Event) => {
              this.error = '';
              this.binding = (e.target as HTMLSelectElement).value;
            }}
          >
            <option value="">Choose a selection</option>
            ${this.sets.map((set) => html`<option value=${set.id} ?selected=${this.binding === set.id}>${set.name} · ${set.read_only ? 'Read only' : set.members.length + ' selections'}</option>`)}
            <option value="clear" ?selected=${this.binding === 'clear'}>
              Remove the direct limit
            </option>
            <option value="revoke" ?selected=${this.binding === 'revoke'}>
              No tools
            </option>
          </select></label
        >
        <p>
          Removing a limit can allow more tools. No tools refuses new calls and
          keeps past cases.
        </p>
        <a href="/console/tools/tool-sets">Manage tool sets</a>`;
    if (!r) return nothing;
    return html`${
      this.launch.request
        ? html`<p>
              <strong>${r.name}</strong> asks for
              ${r.tool}${r.server ? ' on ' + r.server : ''}.
            </p>
            <p>${r.reason}</p>
            ${r.agent_access ? html`<p>${r.message}</p>` : html`<a href=${'/console/approvals/' + r.case_id}>Open refused case</a>`}`
        : nothing
    }
    ${
      this.decline
        ? html`<p>
              ${r.name} will see this reason in Inbox. Their access stays the
              same.
            </p>
            ${this.reasonField()}`
        : html`
            ${
              r.agent_access
                ? nothing
                : html`<p>
                    ${r.message || r.name + ' · ' + r.current + ' → ' + r.proposed}
                  </p>`
            }
            ${r.agent_access ? nothing : this.affected(r)}
            ${
              this.launch.request
                ? html`${
                      r.agent_access
                        ? nothing
                        : r.after && r.before
                          ? html`<p>
                                ${outcomeLabel(r.before.outcome)} →
                                ${r.can_grant ? outcomeLabel(r.after.outcome) : 'Refused'}
                              </p>
                              ${r.can_grant ? html`<what-this-allows .subjectName=${r.name} .assign=${true} .allowCustom=${false} .samples=${[{ tool_id: 'requested', tool_name: r.tool, server_name: r.server, reason: 'recent', read_only: false, preview: r.after }]}></what-this-allows>` : nothing}`
                          : html`<p>Cannot tell yet. No access will change.</p>`
                    }
                    <sl-button
                      size="small"
                      @click=${() => (this.decline = true)}
                      >Decline request</sl-button
                    >`
                : this.binding === 'clear' ||
                    this.binding === 'revoke' ||
                    this.kind === 'teams'
                  ? html`<h3>What this allows</h3>
                      <p>
                        ${this.binding === 'clear' ? 'Removing the direct limit can widen access. Remaining limits still apply.' : this.binding === 'revoke' ? 'New gateway calls will be refused. Past cases stay visible. Other services are unchanged.' : 'Every team member must also meet their individual limits. Provider access still depends on sign-in.'}
                      </p>`
                  : html`<what-this-allows
                      .subject=${{ kind: this.kind === 'agents' ? 'agent' : 'member', id: this.selected }}
                      .subjectName=${r.name}
                      .toolSetId=${this.binding}
                      .assign=${true}
                      @what-this-allows-state=${(event: CustomEvent<AllowsState>) => (this.fresh = event.detail.fresh)}
                    ></what-this-allows>`
            }
          `
    }`;
  }
  render(): unknown {
    const title = this.launch.status
      ? 'My access request'
      : this.asking
        ? 'Ask for access'
        : this.decline
          ? 'Decline request'
          : this.binding === 'revoke'
            ? 'Revoke tool access'
            : this.binding === 'clear'
              ? 'Remove direct limit'
              : this.review?.agent_access
                ? 'Confirm access'
                : 'Give access';
    const label =
      this.step === 'verify'
        ? 'Done'
        : this.step === 'review'
          ? this.asking
            ? 'Send request'
            : title
          : this.step === 'subject'
            ? 'Next'
            : 'Review';
    const back =
      (this.step === 'review' && !this.launch.request && !this.launch.revoke) ||
      (this.step === 'tools' && !this.launch.subject);
    const steps = this.asking
      ? ['ask', 'review', 'verify']
      : this.launch.status
        ? ['verify']
        : this.launch.request || this.launch.revoke
          ? ['review', 'verify']
          : this.launch.subject
            ? ['tools', 'review', 'verify']
            : ['subject', 'tools', 'review', 'verify'];
    // Verify reports the saved result; it is not a step to fill in, so the
    // last step a person acts on reads "3 of 3", not "3 of 4".
    const numbered = steps.filter((step) => step !== 'verify');
    // Removing tools is the destructive choice: say so on the button.
    const destructive =
      this.step === 'review' && this.binding === 'revoke' && !this.launch.ask;
    return html`<sl-dialog
      ?open=${!this.launch.agent}
      label=${title}
      @sl-initial-focus=${(e: Event) => {
        e.preventDefault();
        this.renderRoot.querySelector<HTMLElement>('.title')?.focus();
      }}
      @sl-request-close=${(e: Event) => {
        if (this.sending) e.preventDefault();
      }}
      @sl-after-hide=${(e: Event) => {
        if (e.target === e.currentTarget) this.close();
      }}
    >
      <div slot="label" tabindex="-1" class="title">
        <div class="meta">
          ${numbered.length > 1 && numbered.includes(this.step) ? `Step ${numbered.indexOf(this.step) + 1} of ${numbered.length} · ` : ''}${{ ask: 'Request', subject: 'Subject', tools: 'Tools', review: 'Review', verify: 'Verify' }[this.step]}
        </div>
        ${title}
      </div>
      ${
        this.error
          ? html`<p role="alert">${this.error}</p>
              ${this.retry && !this.denied ? html`<sl-button size="small" @click=${() => this.run(this.retry!)}>Check fields again</sl-button>` : nothing}`
          : nothing
      }
      ${this.denied ? nothing : this.busy && !this.sending && this.step !== 'subject' ? html`<div aria-busy="true">${[1, 2, 3].map(() => html`<div class="stroke"></div>`)}</div>` : this.body()}
      <div slot="footer" class="line">
        ${this.step !== 'verify' ? html`<sl-button size="small" ?disabled=${this.sending} @click=${() => this.renderRoot.querySelector('sl-dialog')?.hide()}>Cancel</sl-button>` : nothing}
        ${back ? html`<sl-button size="small" ?disabled=${this.busy} @click=${this.back}>Back</sl-button>` : nothing}
        ${!this.denied ? html`<sl-button style="margin-inline-start:auto" size="small" variant=${destructive ? 'danger' : 'primary'} ?disabled=${!this.canContinue} @click=${this.next}>${this.sending ? 'Saving…' : label}</sl-button>` : nothing}
      </div>
    </sl-dialog>`;
  }
}
