import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import type { ConsoleRow } from './console-windowed-list';
import type { ConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import { DirectoryError, request } from './tool-directory';
import {
  evidenceStyles,
  definition,
  loads,
  effects,
  decisionLabel,
  inventory,
  route,
  sameIdentity,
  keyOf,
  pins,
  preflight,
  readScope,
  invalidate,
  type Review,
  type Key,
  type Approval,
  type Selection,
} from './extension-evidence';
import { invalidateVersionConstraints } from '../extension-inventory-api';
import './extension-summary';
import { ExtensionContentFacts } from '../utils/extension-content-facts';
import { when } from '../views/authed/agent-collection';

type Choice =
  'Approve' | 'Pin' | 'Any version' | 'Deny' | 'Unpin' | 'Reset decision';
type Outcome = Key & {
  status: 'saved' | 'conflicted' | 'skipped';
  result?: Approval;
  reason?: string;
};
const approvals = '/agents/extension-approvals';
function sameHashes(expected: string[], received?: string[]): boolean {
  const unique = new Set(expected);
  return (
    received?.length === unique.size && received.every((h) => unique.delete(h))
  );
}
function needsOwnReview(r: Review): boolean {
  return (
    r.hashes.length !== 1 ||
    !!r.missing_hashes ||
    r.files.some(
      (f) =>
        r.hashes.includes(f.content_hash) &&
        (f.verification !== 'verified' || f.withheld_count > 0)
    )
  );
}

@customElement('extension-bulk-review')
export class ExtensionBulkReview extends LitElement {
  static styles = [
    ...evidenceStyles,
    css`
      .choices {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        margin-top: var(--sl-spacing-small);
      }
      .choices sl-button {
        flex: 1;
      }
      sl-button[aria-pressed='true']::part(base) {
        border-color: var(--console-action);
        color: var(--console-link-color);
      }
      .missing {
        margin-inline-end: auto;
        padding: 0;
        border: 0;
        background: none;
        color: var(--console-link-color, var(--sl-color-primary-700));
        font: inherit;
        text-align: start;
        cursor: pointer;
      }
      .missing:hover {
        text-decoration: underline;
      }
      .missing:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }
      footer {
        flex-wrap: nowrap;
      }
      sl-dialog {
        --body-spacing: var(--sl-spacing-medium);
        --header-spacing: var(--sl-spacing-medium);
        --footer-spacing: var(--sl-spacing-medium);
      }
      sl-dialog::part(body) {
        scrollbar-gutter: stable;
      }
      .scope {
        padding-bottom: var(--sl-spacing-2x-small);
      }
      .scope .line {
        padding-block: var(--sl-spacing-2x-small);
      }
      .scope .line {
        font-size: var(--console-text-meta);
      }
      .scope .line small {
        display: inline;
      }
      .scope .line small::before {
        content: ' · ';
      }
      .scope .line {
        margin: 0;
      }
      .scope .line:last-child small::before {
        content: '';
      }
      .scope summary {
        min-height: var(--target);
        align-content: center;
      }
      .scope .line + strong {
        display: block;
        margin-top: var(--sl-spacing-x-small);
      }
      .scope .link {
        display: inline-flex;
        align-items: center;
      }
      .scope + .scope {
        border-top: 1px solid var(--console-hairline);
      }
      small {
        font-weight: 400;
      }
      .step {
        margin: 0;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .hash-choice {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
      }
      .hash-choice input {
        flex: none;
      }
      .hash-choice code {
        min-width: 0;
      }
      .hash-choice:has(:checked) {
        color: var(--console-link-color);
      }
      sl-textarea {
        margin-block: var(--sl-spacing-small);
      }
      a {
        display: inline-flex;
        align-items: center;
        min-height: var(--target);
      }
    `,
  ];
  @property({ attribute: false }) session!: ConsoleSession;
  @property({ attribute: false }) selection: Selection[] = [];
  @property({ type: Number }) excluded = 0;
  /**
   * Show every definition on one page with one decision, instead of a page
   * per definition. The same evidence rules and receipts apply.
   */
  @property({ type: Boolean }) together = false;
  @state() private reviews: Review[] = [];
  @state() private step = 1;
  @state() private choice?: Choice;
  @state() private pin = '';
  @state() private note = '';
  @state() private retain = false;
  @state() private acknowledge = false;
  @state() private profiles = false;
  @state() private busy = false;
  @state() private loading = false;
  @state() private error = '';
  @state() private denied = false;
  @state() private outcomes: Outcome[] = [];
  @state() private changed = false;
  @state() private index = 0;
  @state() private inspected = 0;
  private retry?: Selection[];
  private ids = new Map<string, string>();
  private controller?: AbortController;
  private stop?: () => void;
  private get live(): boolean {
    return this.isConnected && !this.session.cache.disposed && !this.denied;
  }
  private get manager(): boolean {
    return (
      this.live && hasPermission(this.session.permissions, 'manage_agents')
    );
  }
  private get bulk(): boolean {
    return this.selection.length > 1;
  }
  private get eligible(): Review[] {
    return this.reviews.filter(
      (r) => r.decidable && (!this.bulk || !needsOwnReview(r))
    );
  }
  private get partial(): boolean {
    return (
      this.eligible.some((r) =>
        this.hashes(r).some((hash) => {
          const f = r.files.find((file) => file.content_hash === hash);
          return !f || f.verification !== 'verified' || f.withheld_count > 0;
        })
      ) && this.choice !== 'Unpin'
    );
  }
  /** The one thing a chosen decision still needs, and where to give it. */
  private get missing(): { text: string; field: string } | undefined {
    if (!this.choice || this.step !== 1 || this.changed) return;
    if (['Pin', 'Unpin'].includes(this.choice) && !this.pin)
      return { text: 'Choose one hash first', field: '.hash-choice input' };
    if (this.partial && !this.acknowledge)
      return { text: 'Accept the listed hashes first', field: '.accept' };
    if (this.choice === 'Any version' && !this.note.trim())
      return { text: 'Give a reason first', field: 'sl-textarea' };
    return;
  }
  /** Bring the required field into view, with the keyboard on it. */
  private showMissing = async (): Promise<void> => {
    await this.updateComplete;
    const { missing } = this;
    const field =
      missing && this.renderRoot.querySelector<LitElement>(missing.field);
    if (!field) return;
    await field.updateComplete;
    field.focus({ preventScroll: true });
    field.scrollIntoView({ block: 'nearest' });
  };
  private get valid(): boolean {
    return (
      this.manager &&
      (!this.partial || this.acknowledge) &&
      !this.changed &&
      !this.loading &&
      !this.busy &&
      !!this.choice &&
      !!this.eligible.length &&
      this.index === this.reviews.length - 1 &&
      this.inspected >= this.reviews.length &&
      (!['Pin', 'Unpin'].includes(this.choice) || !!this.pin) &&
      (this.choice !== 'Any version' || !!this.note.trim()) &&
      (this.choice !== 'Approve' ||
        !this.eligible.some(
          (r) => this.available(r).length === 0 || this.available(r).length > 50
        ))
    );
  }
  /** Version and devices of each hash of the extension on screen. */
  private readonly facts = new ExtensionContentFacts(this);
  protected willUpdate(): void {
    const shown = this.reviews[this.index];
    this.facts.show(shown?.hashes.length ? shown : undefined);
  }
  connectedCallback(): void {
    super.connectedCallback();
    this.stop = this.session.cache.onDispose(() => this.revoke());
    if (!hasPermission(this.session.permissions, 'view_agents')) this.revoke();
    else void this.load();
  }
  disconnectedCallback(): void {
    this.stop?.();
    this.controller?.abort();
    this.reset();
    super.disconnectedCallback();
  }
  private reset(): void {
    this.choice = undefined;
    this.note = this.pin = '';
    this.retain = this.acknowledge = this.profiles = false;
    this.reviews = [];
    this.ids.clear();
    this.index = this.inspected = 0;
    this.outcomes = [];
  }
  private revoke(): void {
    this.denied = true;
    this.controller?.abort();
    this.reset();
    this.error = '';
    invalidate(this.session);
  }
  private async load(
    keys: Selection[] = this.retry ?? this.selection
  ): Promise<void> {
    if (!this.live || this.busy) return;
    this.controller?.abort();
    const controller = (this.controller = new AbortController());
    this.reset();
    this.step = 1;
    this.error = '';
    this.loading = true;
    this.changed = false;
    try {
      const reviews: Review[] = [];
      for (let i = 0; i < keys.length; i += 6) {
        reviews.push(
          ...(await Promise.all(
            keys
              .slice(i, i + 6)
              .map((k) =>
                this.bulk
                  ? preflight(k, controller.signal)
                  : readScope(this.session, k, controller.signal).refresh
              )
          ))
        );
        if (controller.signal.aborted || !this.live) return;
      }
      if (
        keys.some(
          (k, i) =>
            k.review_id &&
            ((k.content_hash && !reviews[i].hashes.includes(k.content_hash)) ||
              (k.revision != null && k.revision !== reviews[i].revision))
        )
      ) {
        this.changed = true;
        this.error =
          'This discovery changed. Return to Inbox for current evidence.';
        this.dispatchEvent(new CustomEvent('decision-uncertain'));
        return;
      }
      for (const r of reviews) this.ids.set(route(r), crypto.randomUUID());
      this.reviews = reviews;
      this.inspected = 1;
      if (this.together && this.bulk) {
        this.index = Math.max(0, reviews.length - 1);
        this.inspected = reviews.length;
      }
      if (
        keys.some(
          (k, i) => k.revision != null && k.revision !== reviews[i].revision
        )
      ) {
        this.error =
          'A decision changed since selection. Check the latest evidence below.';
      }
    } catch (e) {
      if (controller.signal.aborted) return;
      if (e instanceof DirectoryError && [401, 403].includes(e.status)) {
        this.session.cache.dispose();
        this.revoke();
      } else if (e instanceof DirectoryError && e.status === 409) {
        this.changed = true;
        this.error =
          'This discovery changed. Return to Inbox for current evidence.';
        this.dispatchEvent(new CustomEvent('decision-uncertain'));
      } else this.error = 'Could not load the selected definitions.';
    } finally {
      if (!controller.signal.aborted) this.loading = false;
    }
  }
  private choose(c: Choice): void {
    this.choice = c;
    this.pin = '';
    this.retain = false;
    this.acknowledge = false;
    this.error = '';
    void this.showMissing();
  }
  private routed(r: Key): Selection | undefined {
    return this.selection.find(
      (item) => item.review_id && sameIdentity(item, r)
    );
  }
  private individualLink(r: Key): string {
    const target = this.routed(r);
    const query = new URLSearchParams({ review: '1' });
    if (target?.review_id) query.set('reviewId', target.review_id);
    if (target?.content_hash) query.set('hash', target.content_hash);
    return inventory + route(r) + '?' + query;
  }
  private available(r: Review): string[] {
    const scope = this.routed(r);
    return scope
      ? scope.content_hash && r.hashes.includes(scope.content_hash)
        ? [scope.content_hash]
        : []
      : r.hashes;
  }
  private hashes(r: Review): string[] {
    switch (this.choice) {
      case 'Approve':
        return this.available(r);
      case 'Pin':
        return this.available(r).includes(this.pin) ? [this.pin] : [];
      case 'Unpin':
        return pins(r).filter((h) => h !== this.pin);
      default:
        return [];
    }
  }
  private payload(r: Review) {
    const approved = this.choice !== 'Deny' && this.choice !== 'Reset decision';
    const source = this.selection.find((item) => sameIdentity(item, r));
    return {
      ...(source?.review_id ? { review_id: source.review_id } : {}),
      approval_state: approved
        ? 'approved'
        : this.choice === 'Deny'
          ? 'unapproved'
          : 'unknown',
      expected_revision: r.revision,
      evidence_revision: r.evidence_revision,
      idempotency_key: this.ids.get(route(r)),
      hashes: this.hashes(r),
      keep_existing_pins: this.retain,
      ...(this.choice === 'Unpin' ? { remove_pin: this.pin } : {}),
      ...(approved
        ? { content_scope: this.choice === 'Any version' ? 'any' : 'exact' }
        : {}),
      note: this.note.trim() || null,
      version_constraint:
        approved && this.choice !== 'Any version'
          ? (r.approval?.version_constraint ?? null)
          : null,
    };
  }
  private confirmed(r: Review, result?: Approval): boolean {
    const sent = this.payload(r);
    if (
      !result ||
      !sameIdentity(r, result) ||
      result.revision !== r.revision + 1 ||
      result.approval_state !== sent.approval_state ||
      result.content_scope !== (sent.content_scope ?? null) ||
      result.version_constraint !== sent.version_constraint ||
      result.note !== sent.note ||
      !sameHashes(pins(r), result.previous_hashes)
    )
      return false;
    // Deny and reset keep earlier pins dormant on the approval record.
    const expected =
      result.approval_state === 'approved'
        ? [...sent.hashes, ...(sent.keep_existing_pins ? pins(r) : [])]
        : pins(r);
    return sameHashes(
      expected,
      result.pins?.map((p) => p.content_hash)
    );
  }
  private async save(): Promise<void> {
    if (!this.valid || this.step !== 2 || this.error) return;
    this.busy = true;
    this.dispatchEvent(
      new CustomEvent('decisions-pending', { detail: this.eligible.map(keyOf) })
    );
    const eligible = this.eligible;
    const items = eligible.map((r) => ({
      ...keyOf(r),
      decision: this.payload(r),
    }));
    try {
      let results: Outcome[];
      if (this.bulk) {
        results = (
          await request<{ items: Outcome[] }>(approvals + '/bulk', {
            method: 'POST',
            body: JSON.stringify({ decisions: items }),
          })
        ).items;
      } else {
        const result = await request<Approval>(approvals + route(items[0]), {
          method: 'PUT',
          body: JSON.stringify(items[0].decision),
        });
        results = [{ ...keyOf(items[0]), status: 'saved', result }];
      }
      if (!this.live) return;
      if (
        results.length !== items.length ||
        results.some(
          (r, i) =>
            !sameIdentity(r, items[i]) ||
            (r.status === 'saved'
              ? !this.confirmed(eligible[i], r.result)
              : !['skipped', 'conflicted'].includes(r.status))
        )
      )
        throw new Error('Unconfirmed receipt');
      this.outcomes = results;
      if (results.some((r) => r.status === 'conflicted'))
        this.dispatchEvent(new CustomEvent('decision-uncertain'));
      if (results.some((r) => r.status === 'saved')) {
        invalidate(this.session);
        invalidateVersionConstraints();
        this.dispatchEvent(
          new CustomEvent('decisions-saved', {
            // The request key lets a host read the receipt bound to this save.
            detail: results
              .filter((r) => r.status === 'saved')
              .map((r) => ({ ...r, key: this.ids.get(route(r)) })),
          })
        );
      }
      this.go(3);
    } catch (e) {
      if (!this.live) return;
      if (e instanceof DirectoryError && [401, 403].includes(e.status)) {
        this.session.cache.dispose();
        this.revoke();
        return;
      }
      invalidate(this.session);
      this.changed = true;
      this.error =
        e instanceof DirectoryError && e.status === 409
          ? 'The evidence or decision changed. Nothing was saved.'
          : e instanceof DirectoryError && e.status === 422
            ? 'The selected scope was refused. Check the evidence.'
            : 'Save could not be confirmed. Check current decisions before trying again.';
      this.dispatchEvent(new CustomEvent('decision-uncertain'));
    } finally {
      this.busy = false;
      this.dispatchEvent(new CustomEvent('decisions-pending', { detail: [] }));
    }
  }
  private go(n: number): void {
    this.step = n;
    void this.updateComplete.then(() => {
      const title = this.renderRoot.querySelector<HTMLElement>('.step');
      title?.focus();
      this.renderRoot
        .querySelector('sl-dialog')
        ?.shadowRoot?.querySelector('[part="body"]')
        ?.scrollTo(0, 0);
    });
  }
  private changeItem(i: number): void {
    this.profiles = false;
    this.index = i;
    this.inspected = Math.max(i + 1, this.inspected);
    this.go(1);
  }
  private evidence(r: Review): unknown {
    const skipped = !r.decidable || (this.bulk && needsOwnReview(r));
    const devices = r.devices.filter((d) => !r.failures.includes(d));
    return html`<div class="scope">
      ${definition(r)}
      <small
        >${decisionLabel(r)} · Revision ${r.revision}
        ${r.approval?.version_constraint} ${r.approval?.note}</small
      >
      <extension-files
        .review=${r}
        .manage=${this.manager}
        .contents=${this.facts.contents}
      ></extension-files>
      <div class="line">
        <div>Reported loads <small>${loads(r)}</small></div>
      </div>
      <strong
        >${r.devices.length} ${r.devices.length === 1 ? 'machine' : 'machines'}
        · ${r.installations}
        ${r.installations === 1 ? 'installation' : 'installations'}</strong
      >
      ${devices.length ? html`<small>${r.runtime ? 'Runtime check configured' : 'Use unverified'} · ${devices.map((d) => '…' + d.slice(-8)).join(', ')}</small>` : nothing}
      ${r.failures.length ? html`<small>Write failed · ${r.failures.map((d) => '…' + d.slice(-8)).join(', ')}</small>` : nothing}
      <details
        @toggle=${(e: Event) => {
          this.profiles = (e.currentTarget as HTMLDetailsElement).open;
        }}
      >
        <summary>Profiles, sources and receipts</summary>
        ${this.profiles ? html`<extension-reports .session=${this.session} .filters=${{ view: 'installations', ...keyOf(r) }}></extension-reports>` : nothing}
      </details>
      ${effects(r)}
      ${skipped ? html`<p>Excluded · ${!r.decidable ? 'A named definition is required.' : html`Mixed or unreadable content. <a href=${this.individualLink(r)}>Review individually</a>`}</p>` : nothing}
    </div>`;
  }
  /** One definition on the shared page: what it is, where, and which bytes. */
  private overview(r: Review, outcome = ''): unknown {
    const excluded = this.eligible.includes(r)
      ? ''
      : !r.decidable
        ? 'A named definition is required.'
        : 'Mixed or unreadable content.';
    return html`<extension-summary
      .review=${r}
      .hashes=${this.available(r)}
      href=${this.individualLink(r)}
      excluded=${excluded}
      outcome=${outcome}
    ></extension-summary>`;
  }
  /** What a shared decision does, once, with how many it covers. */
  private total(): unknown {
    const n = this.eligible.length;
    const left = this.reviews.length - n;
    const deny = this.choice === 'Deny';
    return html`<h2 data-total>
        ${n} ${n === 1 ? 'extension' : 'extensions'} will be
        ${deny ? 'denied' : 'approved'}
      </h2>
      <p>
        ${deny ? 'Deny covers every version of each name, where supported.' : 'Only the listed content is accepted, where a hash check is supported.'}
        This covers the full account. No provider access is granted. Other rules
        still apply.
        ${left ? html`${left} ${left === 1 ? 'is' : 'are'} not included and ${left === 1 ? 'keeps its' : 'keep their'} current decision.` : nothing}
      </p>
      ${this.bounded(this.eligible, (r) => this.overview(r, this.pinned(r)))}`;
  }
  /** Say what happens to versions accepted earlier; empty without any. */
  private pinned(r: Review): string {
    const n = pins(r).length;
    if (!n || this.choice === 'Deny') return '';
    const words = `${n} earlier accepted ${n === 1 ? 'version' : 'versions'}`;
    return this.retain ? `Keeps ${words}` : `Replaces ${words}`;
  }
  private option(c: Choice): unknown {
    return html`<sl-button
      size="small"
      aria-pressed=${String(c === this.choice)}
      @click=${() => this.choose(c)}
      >${c}</sl-button
    >`;
  }
  private pickPin(h: string): void {
    this.pin = h;
    this.acknowledge = false;
    void this.showMissing();
  }
  private choices(): unknown {
    const r = this.eligible[0];
    if (!this.manager)
      return html`<p>
        You can inspect this evidence. An account admin can review your access
        to save decisions.
      </p>`;
    if (!r) return nothing;
    const remove = this.choice === 'Unpin';
    return html`${this.together && this.bulk && !this.choice ? html`<p data-undecided>No decision selected. Choose one for all ${this.eligible.length}.</p>` : nothing}
      <div class="choices">
        ${this.available(r).length && this.available(r).length <= 50 ? this.option('Approve') : nothing}
        ${!this.bulk && this.available(r).length ? this.option('Pin') : nothing}
        ${this.option('Deny')}
      </div>
      <small
        >${!this.bulk && this.routed(r)?.content_hash ? 'Approve or pin only this reported hash · ' + this.routed(r)?.content_hash : this.available(r).length ? (this.bulk ? 'Approve accepts reviewed hashes.' : 'Approve accepts reviewed hashes. Pin accepts one hash.') : 'No readable hash. Only an explicit name exception covers future versions.'}
        Deny covers every version.</small
      >
      ${
        !this.bulk
          ? html`<details ?open=${!r.hashes.length}>
              <summary>More options</summary>
              <div class="choices">
                ${this.option('Any version')}${!this.routed(r) && r.approval?.approval_state === 'approved' && pins(r).length ? this.option('Unpin') : nothing}
                ${r.approval && r.approval.approval_state !== 'unknown' ? this.option('Reset decision') : nothing}
              </div>
              <small
                >Any version accepts future definitions by name and clears all
                pins. Reset returns the decision to unknown.</small
              >
            </details>`
          : nothing
      }
      ${
        remove || this.choice === 'Pin'
          ? (remove ? pins(r) : this.available(r)).map(
              (h) =>
                html`<label class="hash-choice"
                  ><input
                    type="radio"
                    name="pin"
                    .checked=${this.pin === h}
                    @change=${() => this.pickPin(h)}
                  /><span>${this.facts.of(h)}<code>${h}</code></span></label
                >`
            )
          : nothing
      }
      ${(this.choice === 'Approve' || this.choice === 'Pin') && this.eligible.some((s) => pins(s).length) ? html`<sl-checkbox .checked=${this.retain} @sl-change=${(e: Event) => (this.retain = (e.target as HTMLInputElement).checked)}>Keep earlier pins too</sl-checkbox>` : nothing}
      ${this.partial ? html`<sl-checkbox class="accept" .checked=${this.acknowledge} @sl-change=${(e: Event) => (this.acknowledge = (e.target as HTMLInputElement).checked)}>I accept the listed hashes even where text is missing or unverified.</sl-checkbox>` : nothing}
      ${this.choice ? html`<sl-textarea rows="2" maxlength="512" label=${this.choice === 'Any version' ? 'Reason for trusting all future versions (required)' : 'Reason (optional)'} .value=${this.note} @sl-input=${(e: Event) => (this.note = (e.target as HTMLInputElement).value)}></sl-textarea>` : nothing}`;
  }
  private consequence(r: Review): unknown {
    const exact = ['Approve', 'Pin', 'Unpin'].includes(this.choice || '');
    const after = [
      ...new Set([...this.hashes(r), ...(this.retain ? pins(r) : [])]),
    ];
    const message =
      this.choice === 'Deny'
        ? 'Deny this name across all versions where supported.'
        : this.choice === 'Reset decision'
          ? 'Return to unknown. The rule may refuse later use.'
          : this.choice === 'Any version'
            ? 'Trust this name, including all future versions. All pins will be cleared.'
            : after.length
              ? 'Accept only the listed content where a hash check is supported.'
              : 'Removing the last pin leaves no accepted hash.';
    return html`<section class="hash">
      ${definition(r)}
      <p>
        ${message} This covers the full account, including ${r.devices.length}
        ${r.devices.length === 1 ? 'machine' : 'machines'}.
      </p>
      ${pins(r).length ? html`<small>Earlier pins</small>${pins(r).map((h) => html`<code>${h}</code>`)}` : nothing}
      ${exact ? html`<small>Accepted after save</small>${after.map((h) => html`<div>${r === this.reviews[this.index] ? this.facts.of(h) : nothing}<code>${h}</code></div>`)}` : nothing}
      <small
        >${r.runtime ? 'Supported calls are checked when the runtime rule applies.' : 'Cannot tell yet · Check use with the owner.'}
        No provider access is granted. Other rules still apply.</small
      >
    </section>`;
  }
  private bounded<T extends Key>(
    items: T[],
    render: (item: T) => unknown
  ): unknown {
    if (items.length <= 8) return items.map(render);
    const rows = items.map((item) => ({ id: route(item), item }));
    return html`<tool-directory-list
      embedded
      label="Selected definitions"
      .columns=${[]}
      .rows=${rows}
      .present=${(r: (typeof rows)[number]): ConsoleRow => ({ id: r.id, name: r.item.extension_id, href: '', facts: [], content: html`<div class="row">${render(r.item)}</div>` })}
    ></tool-directory-list>`;
  }
  private get saveLabel(): string {
    if (!this.together || !this.bulk) return 'Save decision';
    return `${this.choice} ${this.eligible.length}`;
  }
  private verify(): unknown {
    const conflicts = this.outcomes.filter((r) => r.status === 'conflicted');
    const saved = this.outcomes.filter((r) => r.status === 'saved').length;
    const rest = this.outcomes.length - saved;
    return html`${this.together && this.bulk ? html`<h2 data-total>${saved} ${this.choice === 'Deny' ? 'denied' : 'approved'}${rest ? ` · ${rest} not saved` : ''}</h2>` : nothing}${this.bounded(
      this.outcomes,
      (r) =>
        html`<div class="line">
          <div>
            <strong>${r.extension_id}</strong> · ${r.status}
            ${r.result ? html`<small>Revision ${r.result.revision} · ${when(r.result.decided_at)} · Waiting for a later device report. ${this.reviews.find((item) => route(item) === route(r))?.runtime ? 'Check the next supported call.' : 'Manual action needed. Ask owners to check local files.'}</small><a href=${inventory + route(r) + '?tab=devices'}>Check devices</a>` : r.reason}
          </div>
        </div>`
    )}
    ${!this.bulk && this.outcomes[0]?.result ? html`<extension-reports .session=${this.session} .filters=${{ view: 'installations', ...keyOf(this.outcomes[0]) }}></extension-reports>` : nothing}
    ${conflicts.length ? html`<sl-button size="small" @click=${() => this.load((this.retry = conflicts.map((r) => this.routed(r) ?? keyOf(r))))}>Review conflicts only</sl-button>` : nothing}`;
  }
  render(): unknown {
    const row = this.reviews[this.index];
    const excluded = this.excluded + this.reviews.length - this.eligible.length;
    return html`<sl-dialog
      open
      data-console-form
      @sl-request-close=${(e: Event) => {
        if (this.busy) e.preventDefault();
      }}
      @sl-after-hide=${(e: Event) => {
        if (e.target === e.currentTarget)
          this.dispatchEvent(new CustomEvent('review-close'));
      }}
    >
      <div slot="label">
        <div class="step" tabindex="-1">
          Step ${this.step} of 3 ·
          ${['Scope and decision', 'Review', 'Verify'][this.step - 1]}
        </div>
        Review extension${this.bulk ? 's' : ''}
      </div>
      ${
        this.denied
          ? html`<p role="alert">
              You cannot save this decision here. An account admin can review
              your access.
            </p>`
          : this.loading
            ? html`<div aria-busy="true" class="stack">
                ${Array.from({ length: 6 }, () => html`<sl-skeleton effect="none"></sl-skeleton>`)}
              </div>`
            : html` ${this.bulk || excluded ? html`<p>${this.eligible.length} selected · ${excluded} excluded</p>` : nothing}
              ${
                this.step === 1 && row && this.bulk && this.together
                  ? html`${this.bounded(this.reviews, (r) => this.overview(r))}${this.choices()}`
                  : nothing
              }
              ${
                this.step === 1 && row && !(this.bulk && this.together)
                  ? html`${
                      this.bulk
                        ? html`<div class="bar">
                            <sl-button
                              size="small"
                              ?disabled=${!this.index}
                              @click=${() => this.changeItem(this.index - 1)}
                              >Previous</sl-button
                            >${this.index + 1} of ${this.reviews.length}
                            <sl-button
                              size="small"
                              ?disabled=${this.index === this.reviews.length - 1}
                              @click=${() => this.changeItem(this.index + 1)}
                              >Next definition</sl-button
                            >
                          </div>`
                        : nothing
                    }
                    ${keyed(route(row), this.evidence(row))}${this.index === this.reviews.length - 1 && this.inspected === this.reviews.length ? this.choices() : nothing}`
                  : nothing
              }
              ${
                this.step === 2 && this.together && this.bulk
                  ? html`${this.total()}${this.note ? html`<p>Reason · ${this.note}</p>` : nothing}`
                  : nothing
              }
              ${
                this.step === 2 && !(this.together && this.bulk)
                  ? html`<h2>What this allows</h2>
                      ${this.bounded(this.eligible, (r) => this.consequence(r))}${this.note ? html`<p>Reason · ${this.note}</p>` : nothing}`
                  : nothing
              }
              ${this.step === 3 ? this.verify() : nothing}
              ${
                this.error
                  ? html`<p role="alert">${this.error}</p>
                      ${this.changed || !row ? html`<sl-button size="small" @click=${() => this.load()}>Check fields again</sl-button>` : nothing}`
                  : nothing
              }`
      }
      <footer slot="footer">
        ${this.missing && this.manager ? html`<button type="button" class="missing" @click=${this.showMissing}>${this.missing.text}</button>` : nothing}
        ${this.step === 2 && !this.changed ? html`<sl-button size="small" ?disabled=${this.busy} @click=${() => this.go(1)}>Back</sl-button>` : html`<sl-button size="small" @click=${() => this.renderRoot.querySelector('sl-dialog')?.hide()}>${this.step === 3 ? 'Done' : 'Cancel'}</sl-button>`}
        ${
          this.step !== 3 && this.manager
            ? html`<sl-button
                size="small"
                variant="primary"
                ?disabled=${!this.valid}
                @click=${() => {
                  if (this.step === 1) {
                    this.error = '';
                    this.go(2);
                  } else void this.save();
                }}
                >${this.busy ? 'Saving…' : this.step === 2 ? this.saveLabel : this.choice ? 'Review' : 'Select a decision'}</sl-button
              >`
            : nothing
        }
      </footer>
    </sl-dialog>`;
  }
}
