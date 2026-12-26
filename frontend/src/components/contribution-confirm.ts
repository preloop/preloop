/** A private review. Neither a transcript nor a model supplies public words. */
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';
import { live } from 'lit/directives/live.js';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { currentConsoleSession } from '../console-session';
import { readStatus } from '../console-read-cache';
import { consolePanelMotion } from '../console-transition';
import { consoleDialogStyles } from '../styles/console-dialog';
import consoleStyles from '../styles/console-styles.css?inline';
import { statusBadge } from '../utils/status-badge';
import { recordRead } from '../views/authed/record-list';
import {
  handoverAddress,
  proposalPath,
  type Finding,
  type Proposal,
} from './contribution-result';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import type SlDialog from '@shoelace-style/shoelace/dist/components/dialog/dialog.js';

const drafts = '/contribution/drafts';
const privateText =
  /(@|https?:|(?:sk-|gh[pousr]_|github_pat_)[\w-]+|\b(?:localhost|internal|intranet)\b|www\.|[\w-]{1,63}\.[a-z]{2,}\b|\b(?:\d{1,3}\.){3}\d{1,3}\b|[/\\]|\b(?:secret|password|token|canary|api[ _-]?key|bearer|trace[ _-]?id)\b|[\w-]{24,}|[\w-]{0,64}[-_]\d{2,}\b|\b\d{6,}\b|[<>\[\]`]|#\d+|&(?:#?\w+);|^\s*(?:credit\s+to\b|>|#|[-*+]\s|\d+\.\s)|\*\*|__|~~|[\p{Cf}\p{Cs}])/imu;
const likelyName = /\b[A-Z][a-z]+ [A-Z][a-z]+\b/g;

/** GitHub refuses longer addresses, so longer text goes by clipboard. */
const LINK_TEXT_LIMIT = 5500;

/**
 * Suspect passages for a run the bot would publish. An issue the person posts
 * themselves is scanned by the server, which names what is blocked and why.
 * Keep every byte visible. The server independently checks scope and identities. */
function flagged(text: string): string[] {
  return text.split(privateText).flatMap((piece, index) => {
    if (index % 2) return [piece];
    const parts: string[] = [];
    let start = 0;
    for (const match of piece.matchAll(likelyName)) {
      if (/\b(Microsoft|Teams|Slack|Preloop|GitHub)\b/.test(match[0])) continue;
      parts.push(piece.slice(start, match.index), match[0]);
      start = match.index + match[0].length;
    }
    return [...parts, piece.slice(start)];
  });
}

@customElement('contribution-confirm')
export class ContributionConfirm extends LitElement {
  @property() conversation = '';
  @property() resume = '';
  @property({ attribute: false }) issue?: Proposal;
  @query('sl-dialog') private dialog!: SlDialog;
  @state() private review?: Proposal;
  @state() private privateRun?: string;
  @state() private heading = '';
  @state() private description = '';
  @state() private credit: string | null = null;
  @state() private kind: Proposal['kind'] = 'issue';
  /** Names from this account the person chose to leave in the text. */
  @state() private keep: string[] = [];
  @state() private busy = '';
  @state() private error = '';
  @state() private denied = false;
  @state() private dirty = true;
  @state() private uncertain = false;
  private controller = new AbortController();
  private release?: () => void;

  static styles = [
    unsafeCSS(consoleStyles),
    consoleDialogStyles,
    consolePanelMotion,
    css`
      :host {
        font-size: var(--console-text-body);
        line-height: 1.45;
        color: var(--console-body-color);
      }
      sl-dialog {
        --width: 34rem;
        --header-spacing: var(--sl-spacing-medium);
        --body-spacing: var(--sl-spacing-medium);
        --footer-spacing: var(--sl-spacing-medium);
      }
      sl-dialog::part(title) {
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      sl-dialog::part(header) {
        align-items: center;
        border-bottom: 1px solid var(--console-hairline);
      }
      sl-dialog::part(footer) {
        border-top: 1px solid var(--console-hairline);
      }
      sl-dialog::part(body) {
        overflow-wrap: anywhere;
        overscroll-behavior: contain;
      }
      .stack {
        display: grid;
        grid-template-columns: minmax(0, 1fr);
        gap: var(--sl-spacing-small);
      }
      .row {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
      }
      .meta,
      label {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      input:not([type='checkbox']),
      textarea {
        display: block;
        width: 100%;
        box-sizing: border-box;
        margin-top: var(--sl-spacing-2x-small);
        font: inherit;
        line-height: 1.5;
        padding: var(--sl-spacing-small);
        border: 1px solid var(--sl-input-border-color);
        border-radius: var(--sl-border-radius-medium);
        color: var(--console-body-color);
        background: var(--console-surface);
      }
      textarea {
        resize: vertical;
      }
      input[type='checkbox'] {
        margin: 0;
        width: var(--sl-spacing-medium);
        height: var(--sl-spacing-medium);
        accent-color: var(--console-action);
      }
      input:focus-visible,
      textarea:focus-visible {
        outline: var(--sl-focus-ring);
      }
      .check {
        flex-wrap: nowrap;
        color: inherit;
        cursor: pointer;
      }
      .preview {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
      mark {
        color: inherit;
        background: var(--sl-color-warning-100);
        text-decoration: underline;
      }
      .findings {
        margin: 0;
        padding: var(--sl-spacing-small) 0 0;
        border: 0;
        border-top: 1px solid var(--console-hairline);
      }
      .findings legend {
        padding: 0;
      }
      .findings ul {
        margin: var(--sl-spacing-2x-small) 0 0;
        padding: 0;
        list-style: none;
      }
      .findings .check {
        margin-top: var(--sl-spacing-x-small);
      }
      .consequence {
        border-top: 1px solid var(--console-hairline);
        padding-top: var(--sl-spacing-small);
      }
      .footnote {
        margin-bottom: var(--sl-spacing-small);
        text-align: left;
      }
      .actions {
        display: flex;
        justify-content: flex-end;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
      }
      [role='alert'] {
        margin-bottom: var(--sl-spacing-small);
        text-align: left;
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button {
          --sl-input-height-small: 44px;
        }
        .check,
        input:not([type='checkbox']),
        sl-dialog::part(close-button) {
          min-height: 44px;
        }
        sl-dialog::part(close-button) {
          min-width: 44px;
        }
      }
      @media (prefers-reduced-motion: reduce) {
        sl-dialog::part(panel) {
          animation: none;
          transition: none;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.release = currentConsoleSession()?.cache.onDispose(() => {
      this.controller.abort();
      this.close();
    });
    this.heading = this.issue?.title ?? '';
    this.description = this.issue?.description ?? '';
    this.privateRun = this.issue?.id;
    if (this.resume) void this.restore();
    else if (this.heading) void this.preview();
  }

  protected async firstUpdated(): Promise<void> {
    // Opening before Shoelace's first update skips its focus handoff.
    await this.dialog.updateComplete;
    if (this.isConnected) await this.dialog.show();
  }

  disconnectedCallback(): void {
    this.release?.();
    this.controller.abort();
    super.disconnectedCallback();
  }

  private close(result?: Proposal): void {
    this.dispatchEvent(
      new CustomEvent('contribution-close', {
        detail: result,
        bubbles: true,
        composed: true,
      })
    );
  }

  private cancel(): void {
    const row = this.review;
    if (
      row &&
      !this.uncertain &&
      !this.denied &&
      !this.controller.signal.aborted
    ) {
      void recordRead(
        drafts + '/' + row.id + '/cancel',
        this.controller.signal,
        {
          revision: row.revision,
        }
      )
        .then(() => this.close())
        .catch((error: unknown) => {
          if (this.controller.signal.aborted) return;
          // A different tab may already have confirmed this revision. Do
          // not retry a stale cancellation or claim a publication outcome.
          this.review = undefined;
          this.edit();
          this.failed(error);
          if (!this.denied) {
            this.error =
              'Could not verify cancellation. Close and check the conversation.';
          }
          void this.dialog.show();
        });
      return;
    }
    this.close();
  }

  // Only an explicit check selects the displayed line for these public words.
  private edit(credit: string | null = null): void {
    this.credit = credit;
    this.error = '';
    this.dirty = true;
  }

  private failed(error: unknown): void {
    const status = readStatus(error);
    if ([401, 403, 404].includes(status ?? 0)) {
      this.denied = true;
      this.review = undefined;
      this.credit = null;
      this.heading = this.description = '';
      this.error =
        'This draft belongs to another person or an account you left.';
    } else if (status === 409) {
      this.error = 'Review the change again.';
    } else if (status === 422) {
      this.error = this.ownPost
        ? 'Something in the text cannot be public. Review it again.'
        : 'Remove private names, links, identifiers and formatting. Use plain text.';
    } else this.error = 'Could not verify yet. Check again.';
  }

  private async restore(): Promise<void> {
    this.busy = 'Checking…';
    try {
      const row = await recordRead<Proposal>(
        proposalPath(this.resume),
        this.controller.signal
      );
      if (this.controller.signal.aborted) return;
      if (
        row.conversation_id !== this.conversation ||
        row.id !== this.resume ||
        row.status !== 'draft'
      ) {
        this.failed({ status: 404 });
        return;
      }
      this.review = row;
      this.heading = row.title;
      this.privateRun = row.private_run;
      this.description = row.description;
      this.credit = null;
      this.kind = row.kind;
      this.keep = row.keep ?? [];
      this.busy = '';
      await this.preview();
    } catch (error) {
      this.failed(error);
    } finally {
      this.busy = '';
    }
  }

  private primaryLabel(blocked: boolean): string {
    if (this.busy) return this.busy;
    if (this.uncertain) return 'Check submission';
    if (this.error || blocked) return 'Retry';
    if (this.dirty) return 'Review public text';
    return this.ownPost ? 'Confirm and open GitHub' : 'Confirm public text';
  }

  /** The person posts this one on GitHub's own form. */
  private get ownPost(): boolean {
    return this.kind === 'issue' && this.review?.funding.path === 'browser';
  }

  /** Names still waiting for a decision. */
  private get undecided(): Finding[] {
    const kept = this.keep.map((name) => name.toLowerCase());
    return (this.review?.flagged ?? []).filter(
      (item) => !kept.includes(item.text.toLowerCase())
    );
  }

  private async preview(): Promise<void> {
    if (this.busy || this.denied) return;
    this.busy = 'Reviewing…';
    this.error = '';
    const words = {
      title: this.heading,
      description: this.description,
      kind: this.kind,
      credit: !!this.credit,
      ...(this.keep.length ? { keep: this.keep } : {}),
    };
    const signal = this.controller.signal;
    try {
      let row: Proposal;
      if (this.review) {
        const response = await fetchWithAuth(
          REST_API_PREFIX + drafts + '/' + this.review.id,
          {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            signal,
            body: JSON.stringify({ ...words, revision: this.review.revision }),
          }
        );
        if (!response.ok)
          throw Object.assign(Error(), { status: response.status });
        row = await response.json();
      } else {
        row = await recordRead<Proposal>(drafts, signal, {
          ...words,
          conversation_id: this.conversation,
          private_run: this.privateRun,
        });
      }
      if (signal.aborted) return;
      if (
        row.status !== 'draft' ||
        !row.id ||
        !row.revision ||
        !row.funding ||
        (this.review && this.review.id !== row.id) ||
        row.revision === this.review?.revision ||
        row.credit !== this.credit ||
        (this.credit && row.credit !== row.credit_line) ||
        row.conversation_id !== this.conversation ||
        row.title !== this.heading ||
        row.description !== this.description ||
        row.kind !== this.kind ||
        row.body !==
          this.description + (row.credit ? '\n\n' + row.credit : '') ||
        row.repository !== 'preloop/preloop' ||
        row.bot !== (row.funding.path === 'browser' ? null : 'Preloop bot') ||
        (row.funding.path === 'browser' &&
          (row.kind !== 'issue' ||
            !!row.credit ||
            !row.blocked ||
            !row.flagged))
      ) {
        throw Error();
      }
      this.review = row;
      this.keep = row.keep ?? [];
      this.dirty = false;
    } catch (error) {
      if (!signal.aborted) {
        if (readStatus(error) === 409) this.review = undefined;
        this.edit();
        this.failed(error);
      }
    } finally {
      this.busy = '';
    }
  }

  private async confirm(): Promise<void> {
    const review = this.review;
    if (
      this.busy ||
      !review ||
      this.dirty ||
      this.denied ||
      review.funding.blocked
    )
      return;
    if (this.ownPost && (review.blocked?.length || this.undecided.length))
      return;
    this.busy = 'Checking…';
    this.error = '';
    // A browser allows a new tab and the clipboard only within the press.
    const tab =
      this.ownPost && !this.uncertain ? window.open('', '_blank') : null;
    if (tab) tab.opener = null;
    if (
      this.ownPost &&
      encodeURIComponent(review.title + review.body).length > LINK_TEXT_LIMIT
    )
      void navigator.clipboard?.writeText(review.body).catch(() => undefined);
    let sent = false;
    try {
      const row = this.uncertain
        ? await recordRead<Proposal>(
            proposalPath(review.id),
            this.controller.signal
          )
        : await recordRead<Proposal>(
            drafts + '/' + review.id + '/confirm',
            this.controller.signal,
            { revision: review.revision }
          );
      if (this.controller.signal.aborted) return;
      if (
        row.id !== review.id ||
        row.revision !== review.revision ||
        row.conversation_id !== this.conversation
      )
        throw Error();
      if (
        !row.status ||
        row.kind !== review.kind ||
        row.title !== review.title ||
        row.credit !== review.credit ||
        row.body !== review.body
      )
        throw Error();
      if (row.status === 'draft') {
        this.uncertain = false;
        this.edit();
        this.error = 'Review the change again.';
      } else {
        const address = handoverAddress(row);
        if (tab && address) {
          sent = true;
          tab.location.href = address;
        }
        this.close(row);
      }
    } catch (error) {
      if (this.controller.signal.aborted) return;
      const status = readStatus(error);
      if (status === 409 || status === 422) this.edit();
      this.failed(error);
      this.uncertain = !this.denied && !this.dirty;
    } finally {
      if (!sent) tab?.close();
      this.busy = '';
    }
  }

  private cost(): unknown {
    if (this.kind === 'issue' && (this.ownPost || !this.review))
      return html`You post this on GitHub yourself. Anyone can read it, and it
      appears under your GitHub name. It cannot be undone from here.`;
    if (this.kind === 'issue')
      return html`The Preloop bot will open a public feature issue only. No run
      is charged. There is no ship date.`;
    const f = this.review?.funding;
    if (!f || this.review?.kind !== this.kind)
      return 'Review the cost and remaining runs before confirming.';
    if (f.mode === 'self-hosted')
      return html`Self-hosted · ${f.model} · ${f.runner || 'No runner'}
        <div class="meta">
          ${f.estimate ? 'Estimated cost ' + f.estimate : 'Estimate unavailable'}
        </div>`;
    return html`Preloop pays for this Cloud run.
      <div class="meta">
        ${f.cap == null ? 'Monthly limit unavailable' : `${f.remaining} of ${f.cap} runs left · ${f.used} used · ${f.reserved} reserved`}
        · Resets
        ${f.reset ? new Date(f.reset).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' }) : 'monthly'}
        UTC
      </div>`;
  }

  /** What the server found in the reviewed text, and what to do about each. */
  private findings(): unknown {
    const row = this.review;
    if (!this.ownPost || !row) return nothing;
    const blocked = row.blocked ?? [];
    const names = row.flagged ?? [];
    return html`${
      blocked.length
        ? html`<div role="alert" class="findings">
            <strong>Take this out before you can post</strong>
            <ul>
              ${blocked.map(
                (item) =>
                  html`<li>
                    ${item.kind}${item.text ? html`: <mark>${item.text}</mark>` : nothing}
                  </li>`
              )}
            </ul>
          </div>`
        : nothing
    }
    ${
      names.length
        ? html`<fieldset class="findings">
            <legend>
              These names come from your account. Tick each one that may be
              public, or take it out of the text.
            </legend>
            ${names.map(
              (item) =>
                html`<label class="row check"
                  ><input
                    type="checkbox"
                    data-keep
                    .checked=${live(this.keep.some((name) => name.toLowerCase() === item.text.toLowerCase()))}
                    ?disabled=${!!this.busy || this.uncertain}
                    @change=${(event: Event) => {
                      const on = (event.target as HTMLInputElement).checked;
                      this.keep = [
                        ...this.keep.filter(
                          (name) =>
                            name.toLowerCase() !== item.text.toLowerCase()
                        ),
                        ...(on ? [item.text] : []),
                      ];
                      // A tick is part of the signed review.
                      this.edit();
                      void this.preview();
                    }}
                  /><span
                    >Keep <mark>${item.text}</mark> · ${item.kind}</span
                  ></label
                >`
            )}
          </fieldset>`
        : nothing
    }`;
  }

  render(): unknown {
    const server = this.kind === 'issue' && (!this.review || this.ownPost);
    const heading = server ? [this.heading] : flagged(this.heading);
    const description = server ? [this.description] : flagged(this.description);
    const unsafe = heading.length > 1 || description.length > 1;
    const valid = !!this.heading.trim() && !!this.description.trim() && !unsafe;
    const mark = (parts: string[]) =>
      parts.map((part, i) => (i % 2 ? html`<mark>${part}</mark>` : part));
    const row = this.review;
    const blocked = !this.dirty && row?.funding.blocked;
    const restoreFailed = !!this.resume && !row && !!this.error;
    const locked = !!this.busy || this.uncertain;
    const loading = !row && !!this.busy;
    return html`<sl-dialog
      label="Confirm public text"
      data-console-form
      data-console-panel
      @sl-request-close=${(event: Event) => {
        if (this.busy) event.preventDefault();
      }}
      @sl-after-hide=${(event: Event) => {
        if (event.target === event.currentTarget) this.cancel();
      }}
    >
      ${
        this.denied
          ? nothing
          : html`<div class="stack">
              <div class="row">
                ${statusBadge('Public')} <strong>preloop/preloop</strong> ·
                ${this.kind === 'pull' ? 'Pull request' : 'Feature issue'}
              </div>
              ${loading ? html`<div aria-busy="true"><sl-skeleton></sl-skeleton><sl-skeleton></sl-skeleton></div>` : html`<div>${this.cost()}</div>`}
              ${
                blocked
                  ? html`<div role="status">
                      ${
                        {
                          cap: 'No runs left. Keep this draft or review an issue.',
                          unknown_cap: 'A Cloud run needs a confirmed limit.',
                          runner:
                            'No verified runner is available. You can keep a draft.',
                          budget: 'The local budget does not allow this run.',
                          publisher:
                            'The Preloop bot is unavailable. You can keep a draft.',
                        }[blocked]
                      }
                    </div>`
                  : nothing
              }
              <label
                >Public title<input
                  maxlength="180"
                  ?disabled=${locked}
                  .value=${this.heading}
                  @input=${(e: Event) => {
                    this.heading = (e.target as HTMLInputElement).value;
                    this.edit();
                  }}
              /></label>
              <label
                >Public description<textarea
                  maxlength="12000"
                  rows="3"
                  ?disabled=${locked}
                  placeholder="Describe the missing outcome without account details."
                  .value=${this.description}
                  @input=${(e: Event) => {
                    this.description = (e.target as HTMLTextAreaElement).value;
                    this.edit();
                  }}
                ></textarea>
              </label>
              ${
                row?.credit_line
                  ? html`<label class="row check"
                      ><input
                        type="checkbox"
                        .checked=${live(!!this.credit)}
                        ?disabled=${locked}
                        @change=${(e: Event) => {
                          this.edit(
                            (e.target as HTMLInputElement).checked
                              ? row.credit_line
                              : null
                          );
                        }}
                      />Add the public line “${row.credit_line}”</label
                    >`
                  : nothing
              }
              ${this.findings()}
              ${unsafe ? html`<div class="preview"><b>${mark(heading)}</b><br />${mark(description)}</div>` : nothing}
              <div class="meta" role="status">
                ${unsafe ? 'Remove the highlighted private text.' : this.ownPost && this.review?.prepared_by === 'agent' ? 'The agent drafted this. Nothing else from your account is attached.' : 'No account data is attached.'}
              </div>
              ${
                !this.dirty && row && !blocked
                  ? html`<div class="consequence">
                      <strong>Public preview</strong>
                      <div
                        class="preview"
                        .textContent=${row.title + '\n' + row.body}
                      ></div>
                    </div>`
                  : nothing
              }
              ${
                !this.privateRun && row && !this.ownPost
                  ? html`<div>
                      <sl-button
                        size="small"
                        ?disabled=${locked || !valid}
                        @click=${() => {
                          this.kind = this.kind === 'pull' ? 'issue' : 'pull';
                          this.edit();
                          void this.preview();
                        }}
                        >${this.kind === 'pull' ? 'Review a public issue instead' : 'Review a pull request'}</sl-button
                      >
                    </div>`
                  : nothing
              }
              ${this.kind === 'pull' ? html`<div class="meta">The code diff will be public. The bot uses only public source. Private code needs a separate issue.</div>` : nothing}
            </div>`
      }
      <div slot="footer">
        ${this.error ? html`<div role="alert">${this.error}</div>` : nothing}
        ${!this.denied && !blocked && !this.dirty && !this.uncertain ? html`<div class="meta footnote">${this.ownPost ? 'GitHub opens in a new tab with this exact text. Nothing is posted until you submit it there.' : 'The Preloop bot will publish this title and description on preloop/preloop. Anyone can read them.'}</div>` : nothing}
        <div class="actions">
          <sl-button
            size="small"
            ?disabled=${!!this.busy}
            @click=${() => this.dialog.hide()}
            >${this.denied || this.uncertain ? 'Close' : 'Cancel'}</sl-button
          >
          ${blocked ? html`<sl-button size="small" ?disabled=${!!this.busy} @click=${() => this.close()}>Keep draft</sl-button>` : nothing}
          ${
            !this.denied
              ? html`<sl-button
                  size="small"
                  variant="primary"
                  ?disabled=${(!valid && !restoreFailed) || !!this.busy || (!this.dirty && this.ownPost && (!!row?.blocked?.length || !!this.undecided.length))}
                  @click=${() => (restoreFailed ? this.restore() : this.dirty || blocked ? this.preview() : this.confirm())}
                  >${this.primaryLabel(!!blocked)}</sl-button
                >`
              : nothing
          }
        </div>
      </div>
    </sl-dialog>`;
  }
}
