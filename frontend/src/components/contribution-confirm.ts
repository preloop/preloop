/**
 * A private review. Neither a transcript nor a model supplies public words.
 *
 * Three screens, each the last one before something happens: the public text,
 * the prepared change of a pull request, and the code a person enters on
 * GitHub. The server names what is blocked and why; this console only shows it.
 */
import {
  LitElement,
  css,
  html,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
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
  DEVICE_PAGE,
  githubName,
  handoverAddress,
  proposalPath,
  refusalText,
  repositoryOf,
  sendWithKey,
  stepsOf,
  tabKey,
  type Finding,
  type Proposal,
} from './contribution-result';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import type SlDialog from '@shoelace-style/shoelace/dist/components/dialog/dialog.js';

const drafts = '/contribution/drafts';

/** GitHub refuses longer addresses, so longer text goes by clipboard. */
const LINK_TEXT_LIMIT = 5500;

const BLOCKED: Record<string, string> = {
  publishing_off:
    'Publishing from here is turned off. You can post an issue on GitHub yourself.',
  weekly_issues:
    'You published three issues this week. You can post this one on GitHub yourself.',
  runner:
    'This installation cannot prepare a change yet. You can publish an issue instead.',
  open_pull:
    'You already have a pull request in progress. Finish or close it first.',
  daily_runs: 'You started two runs today. Try again tomorrow.',
  ceiling: 'The budget does not cover the most this run may cost.',
};

const PAYS: Record<string, string> = {
  account: 'Charged to this account.',
  installation: 'Paid by this installation.',
  own_model: 'Uses your own model key.',
};

type Via = 'browser' | 'person';

/** Text without any white space, to compare what was typed with what is signed. */
const squash = (text: string): string =>
  text.replace(/[\s\x1c-\x1f\x85\ufeff]+/g, '');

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
  @state() private kind: Proposal['kind'] = 'issue';
  /** How an issue gets there. The server decides what is allowed. */
  @state() private via: Via = 'person';
  /** Names from this account the person chose to leave in the text. */
  @state() private keep: string[] = [];
  /** The GitHub name the person says they publish under. */
  @state() private login = '';
  /** The person confirmed it is another account than the last time. */
  @state() private otherAccount = false;
  /** The changed files the person has opened, by path. */
  @state() private opened: string[] = [];
  @state() private busy = '';
  @state() private error = '';
  @state() private denied = false;
  @state() private dirty = true;
  @state() private uncertain = false;
  @state() private copied = false;
  private controller = new AbortController();
  private release?: () => void;
  private timer?: ReturnType<typeof setTimeout>;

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
      sl-dialog[data-wide] {
        --width: 46rem;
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
      p {
        margin: 0;
      }
      a {
        color: var(--console-link-color);
        text-decoration: none;
      }
      a:hover {
        text-decoration: underline;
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
      textarea:focus-visible,
      summary:focus-visible {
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
      .findings ul,
      .steps {
        margin: var(--sl-spacing-2x-small) 0 var(--sl-spacing-x-small);
        padding: 0;
        list-style: none;
        text-align: start;
      }
      .findings .check {
        margin-top: var(--sl-spacing-x-small);
      }
      .consequence {
        border-top: 1px solid var(--console-hairline);
        padding-top: var(--sl-spacing-small);
      }
      .file {
        border-top: 1px solid var(--console-hairline);
      }
      .file .note {
        padding-bottom: var(--sl-spacing-x-small);
      }
      .file summary {
        cursor: pointer;
        padding-block: var(--sl-spacing-x-small);
        font-family: var(--sl-font-mono);
        font-size: var(--console-text-meta);
      }
      .diff {
        margin: 0 0 var(--sl-spacing-small);
        padding-block: var(--sl-spacing-2x-small);
        max-height: 22rem;
        overflow: auto;
        font-family: var(--sl-font-mono);
        font-size: var(--console-text-meta);
        line-height: 1.5;
        background: var(--console-page);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        overflow-wrap: normal;
      }
      .diff span {
        display: block;
        min-width: max-content;
        padding-inline: var(--sl-spacing-x-small);
        white-space: pre;
      }
      /* States are 16% tints with -800 ink, not solid paint. */
      .diff .add {
        background: color-mix(
          in srgb,
          var(--sl-color-success-500) 16%,
          transparent
        );
        color: var(--sl-color-success-800);
      }
      .diff .del {
        background: color-mix(
          in srgb,
          var(--sl-color-danger-500) 16%,
          transparent
        );
        color: var(--sl-color-danger-800);
      }
      .diff .hunk {
        color: var(--console-meta-color);
      }
      .code {
        font-family: var(--sl-font-mono);
        font-size: var(--console-text-page-title, 1.5rem);
        font-weight: 600;
        letter-spacing: 0.12em;
        user-select: all;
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
        .file summary,
        .steps a,
        input:not([type='checkbox']),
        sl-dialog::part(close-button) {
          min-height: 44px;
        }
        .steps a,
        .file summary {
          display: flex;
          align-items: center;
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

  /** A file drawn open counts as opened. One that left the change does not. */
  protected willUpdate(changed: PropertyValues): void {
    if (!changed.has('review')) return;
    const row = this.review;
    const paths =
      row?.status === 'change_ready'
        ? (row.change?.files ?? []).map((file) => file.path)
        : [];
    const next = paths.filter(
      (path, index) =>
        index === 0 || paths.length <= 3 || this.opened.includes(path)
    );
    if (next.join('\n') !== this.opened.join('\n')) this.opened = next;
  }

  disconnectedCallback(): void {
    this.release?.();
    this.controller.abort();
    clearTimeout(this.timer);
    super.disconnectedCallback();
  }

  /** Which of the three screens the server's state asks for. */
  private get mode(): 'text' | 'change' | 'code' {
    if (this.review?.status === 'change_ready') return 'change';
    if (this.review?.status === 'authorizing') return 'code';
    return 'text';
  }

  private close(result?: Proposal): void {
    clearTimeout(this.timer);
    this.dispatchEvent(
      new CustomEvent('contribution-close', {
        detail: result,
        bubbles: true,
        composed: true,
      })
    );
  }

  /** Closing never publishes. It discards a draft and stops a wait. */
  private cancel(): void {
    const row = this.review;
    if (row && this.mode === 'change') {
      // The prepared change stays for its day. Only "Discard" removes it.
      this.close(row);
      return;
    }
    if (
      row &&
      !this.uncertain &&
      !this.denied &&
      !this.controller.signal.aborted
    ) {
      clearTimeout(this.timer);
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

  private edit(): void {
    this.error = '';
    this.dirty = true;
  }

  private failed(error: unknown): void {
    const status = readStatus(error);
    if ([401, 403, 404].includes(status ?? 0)) {
      this.denied = true;
      this.review = undefined;
      this.heading = this.description = '';
      this.error =
        'This draft belongs to another person or an account you left.';
    } else if (status === 429) {
      this.error = 'Too many drafts today. Try again tomorrow.';
    } else if (status === 409) {
      this.error = 'Review the change again.';
    } else if (status === 422) {
      this.error = 'Something in it cannot be public. Review it again.';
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
        !['draft', 'change_ready', 'authorizing'].includes(row.status)
      ) {
        this.failed({ status: 404 });
        return;
      }
      this.review = row;
      this.heading = row.title;
      this.privateRun = row.private_run;
      this.description = row.description;
      this.kind = row.kind;
      this.keep = (row.status === 'draft' ? row.keep : row.change?.keep) ?? [];
      this.identity(row);
      this.busy = '';
      if (row.status === 'draft') {
        // Publishing from here is the first choice wherever it is on.
        this.via = row.funding.publish ? 'person' : 'browser';
        await this.preview();
      } else {
        this.dirty = false;
        if (row.status === 'authorizing') this.wait(row);
      }
    } catch (error) {
      this.failed(error);
    } finally {
      this.busy = '';
    }
  }

  /** Show the account the server signed, and keep what is still being typed. */
  private identity(row: Proposal): void {
    this.login = githubName(row.publish_as) || this.login;
    this.otherAccount = !!row.account?.accepted;
  }

  /** Whether this review ends with Preloop publishing as the person. */
  private get asPerson(): boolean {
    const row = this.review;
    return (
      !!row &&
      row.funding.path === 'person' &&
      (this.mode === 'change' || !row.funding.blocked)
    );
  }

  /** What the person still has to say about who publishes, in words. */
  private get unnamed(): string {
    const row = this.review;
    if (!row || !this.asPerson) return '';
    if (!githubName(row.publish_as))
      return this.login.trim()
        ? 'That is not a GitHub name.'
        : 'Enter the GitHub name you publish under.';
    return row.account?.changed && !row.account.accepted
      ? 'Confirm that you publish under another GitHub account than before.'
      : '';
  }

  /** The changed files the person has not opened yet. */
  private get unopened(): string[] {
    if (this.mode !== 'change') return [];
    return (this.review?.change?.files ?? [])
      .map((file) => file.path)
      .filter((path) => !this.opened.includes(path));
  }

  private primaryLabel(blocked: boolean): string {
    if (this.busy) return this.busy;
    if (this.uncertain) return 'Check submission';
    if (this.mode === 'change')
      return this.dirty ? 'Review again' : 'Approve and authorise on GitHub';
    if (this.error || blocked) return 'Retry';
    if (this.dirty) return 'Review public text';
    if (this.ownPost) return 'Confirm and open GitHub';
    return this.kind === 'pull'
      ? 'Approve and start the run'
      : 'Approve and authorise on GitHub';
  }

  /** The person posts this one on GitHub's own form. */
  private get ownPost(): boolean {
    return this.kind === 'issue' && this.review?.funding.path === 'browser';
  }

  /** Names still waiting for a decision, in the text or in the files. */
  private get undecided(): Finding[] {
    const kept = this.keep.map((name) => name.toLowerCase());
    const names =
      this.mode === 'change'
        ? (this.review?.change?.flagged ?? [])
        : (this.review?.flagged ?? []);
    return names.filter((item) => !kept.includes(item.text.toLowerCase()));
  }

  private async preview(): Promise<void> {
    if (this.busy || this.denied) return;
    this.busy = 'Reviewing…';
    this.error = '';
    const change = this.mode === 'change';
    const words = {
      title: this.heading,
      description: this.description,
      kind: this.kind,
      via: this.kind === 'pull' ? 'person' : this.via,
      ...(this.keep.length ? { keep: this.keep } : {}),
      ...(this.login.trim()
        ? { login: this.login.trim().replace(/^@/, '') }
        : {}),
      ...(this.otherAccount ? { other_account: true } : {}),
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
      const path = row.funding?.path;
      if (
        row.status !== (change ? 'change_ready' : 'draft') ||
        !row.id ||
        !row.revision ||
        !row.funding ||
        (this.review && this.review.id !== row.id) ||
        row.revision === this.review?.revision ||
        row.conversation_id !== this.conversation ||
        // The server brings the title to one line and trims the description
        // before it signs them. Nothing but white space may differ.
        squash(row.title) !== squash(this.heading) ||
        squash(row.description) !== squash(this.description) ||
        row.kind !== this.kind ||
        !repositoryOf(row) ||
        !row.blocked ||
        !row.flagged ||
        // What Preloop publishes ends with one fixed line. What the person
        // posts themselves is their text alone.
        (path === 'browser'
          ? row.kind !== 'issue' || row.body !== row.description
          : path !== 'person' ||
            !row.body.startsWith(row.description + '\n\n')) ||
        (change && !row.change)
      ) {
        throw Error();
      }
      this.review = row;
      // The fields show the words that were signed, not the ones typed.
      this.heading = row.title;
      this.description = row.description;
      this.keep = (change ? row.change?.keep : row.keep) ?? [];
      this.identity(row);
      this.dirty = false;
    } catch (error) {
      if (!signal.aborted) {
        if (change) {
          // The prepared change is not edited here. Show it as it was saved.
          this.keep = this.review?.change?.keep ?? [];
          if (this.review) {
            this.login = '';
            this.identity(this.review);
          }
          this.dirty = false;
        } else {
          if (readStatus(error) === 409) this.review = undefined;
          this.edit();
        }
        this.failed(error);
      }
    } finally {
      this.busy = '';
    }
  }

  /** Take what the server says happened and show the screen it asks for. */
  private settle(
    row: Proposal,
    review: Proposal,
    tab: Window | null = null
  ): boolean {
    if (
      row.id !== review.id ||
      row.conversation_id !== this.conversation ||
      !row.status ||
      row.kind !== review.kind ||
      row.title !== review.title ||
      row.body !== review.body ||
      // A finished run signs the change, which makes a new revision.
      (row.revision !== review.revision &&
        !(review.status === 'draft' && row.status === 'change_ready'))
    )
      throw Error();
    this.uncertain = false;
    if (row.status === 'draft') {
      this.review = row;
      this.edit();
      this.error = refusalText(row) || 'Review the change again.';
      return false;
    }
    if (row.status === 'change_ready' || row.status === 'authorizing') {
      this.review = row;
      this.keep = row.change?.keep ?? this.keep;
      this.identity(row);
      this.dirty = false;
      this.copied = false;
      this.error = row.status === 'change_ready' ? refusalText(row) : '';
      if (row.status === 'authorizing') this.wait(row);
      return false;
    }
    const address = handoverAddress(row);
    if (tab && address) tab.location.href = address;
    this.close(row);
    return !!(tab && address);
  }

  private async confirm(): Promise<void> {
    const review = this.review;
    if (
      this.busy ||
      !review ||
      this.dirty ||
      this.denied ||
      (this.mode === 'text' && review.funding.blocked)
    )
      return;
    if (review.blocked?.length || this.undecided.length) return;
    if (this.unnamed || this.unopened.length) return;
    // Only a step that ends on GitHub's code page needs this tab's key.
    const authorises = this.mode === 'change' || this.kind === 'issue';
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
        : await sendWithKey<Proposal>(
            drafts + '/' + review.id + '/confirm',
            review.id,
            { revision: review.revision },
            this.controller.signal,
            authorises && !this.ownPost
          );
      if (this.controller.signal.aborted) return;
      sent = this.settle(row, review, tab);
    } catch (error) {
      if (this.controller.signal.aborted) return;
      const status = readStatus(error);
      if ((status === 409 || status === 422) && this.mode === 'text')
        this.edit();
      this.failed(error);
      this.uncertain =
        !this.denied && !this.dirty && status !== 409 && status !== 422;
    } finally {
      if (!sent) tab?.close();
      this.busy = '';
    }
  }

  /** Ask the server whether the code was entered, once per interval. */
  private wait(row: Proposal): void {
    clearTimeout(this.timer);
    const seconds = Math.min(60, Math.max(5, row.authorization?.interval ?? 5));
    this.timer = setTimeout(() => void this.poll(row.id), seconds * 1000 + 500);
  }

  private async poll(id: string): Promise<void> {
    const review = this.review;
    if (!review || review.id !== id || this.mode !== 'code') return;
    if (this.busy) {
      this.wait(review);
      return;
    }
    try {
      const row = await sendWithKey<Proposal>(
        proposalPath(id) + '/check',
        id,
        {},
        this.controller.signal
      );
      if (this.controller.signal.aborted || this.review !== review) return;
      this.settle(row, review);
    } catch (error) {
      if (this.controller.signal.aborted || this.review !== review) return;
      if ([401, 403, 404].includes(readStatus(error) ?? 0)) this.failed(error);
      else this.wait(review);
    }
  }

  /** Remove the prepared files. Nothing was published. */
  private async discard(): Promise<void> {
    const row = this.review;
    if (!row || this.busy) return;
    this.busy = 'Discarding…';
    try {
      await recordRead(
        drafts + '/' + row.id + '/cancel',
        this.controller.signal,
        { revision: row.revision }
      );
      this.close({ ...row, status: 'discarded', change: null });
    } catch (error) {
      if (!this.controller.signal.aborted) this.failed(error);
    } finally {
      this.busy = '';
    }
  }

  /** One name ticked or unticked. A tick is part of the signed review. */
  private tick(item: Finding, on: boolean): void {
    this.keep = [
      ...this.keep.filter(
        (name) => name.toLowerCase() !== item.text.toLowerCase()
      ),
      ...(on ? [item.text] : []),
    ];
    this.edit();
    void this.preview();
  }

  private names(items: (Finding & { path?: string })[], legend: string) {
    if (!items.length) return nothing;
    return html`<fieldset class="findings">
      <legend>${legend}</legend>
      ${items.map(
        (item) =>
          html`<label class="row check"
            ><input
              type="checkbox"
              data-keep
              .checked=${live(this.keep.some((name) => name.toLowerCase() === item.text.toLowerCase()))}
              ?disabled=${!!this.busy || this.uncertain}
              @change=${(event: Event) =>
                this.tick(item, (event.target as HTMLInputElement).checked)}
            /><span
              >Keep <mark>${item.text}</mark> ·
              ${item.kind}${item.path ? ' · ' + item.path : ''}</span
            ></label
          >`
      )}
    </fieldset>`;
  }

  /** Who it is published as. GitHub has to name the same account. */
  private who(locked: boolean): unknown {
    const row = this.review;
    if (!row || !this.asPerson) return nothing;
    const before = githubName(row.account?.was);
    const asks =
      row.account?.changed || row.refusal?.reason === 'account_changed';
    return html`<label
        >Your GitHub name<input
          data-testid="contribution-login"
          maxlength="40"
          autocomplete="off"
          autocapitalize="none"
          spellcheck="false"
          ?disabled=${locked}
          .value=${live(this.login)}
          @input=${(e: Event) => {
            this.login = (e.target as HTMLInputElement).value;
            this.otherAccount = false;
            this.edit();
          }}
      /></label>
      ${
        asks
          ? html`<label class="row check"
              ><input
                type="checkbox"
                data-other-account
                .checked=${live(this.otherAccount)}
                ?disabled=${locked}
                @change=${(event: Event) => {
                  this.otherAccount = (
                    event.target as HTMLInputElement
                  ).checked;
                  this.edit();
                  void this.preview();
                }}
              /><span
                >This is another GitHub account than the one I published under
                before${before ? ' (' + before + ')' : ''}.</span
              ></label
            >`
          : nothing
      }
      <div class="meta">
        Nothing is published unless GitHub confirms this name when you enter the
        code. The name is recorded in this account’s audit log, which its
        administrators can read.
      </div>
      ${
        !this.dirty && this.unnamed
          ? html`<div role="status" data-testid="contribution-unnamed">
              ${this.unnamed}
            </div>`
          : nothing
      }`;
  }

  /** What happens next and what it costs, before the first approval. */
  private cost(): unknown {
    const row = this.review;
    const f = row?.funding;
    if (this.kind === 'issue' && (this.ownPost || !row))
      return html`You post this on GitHub yourself. Anyone can read it, and it
      appears under your GitHub name. It cannot be undone from here.`;
    if (this.kind === 'issue')
      return html`Preloop publishes this issue on GitHub as you, once you
      authorise it there. Anyone can read it, and it appears under your GitHub
      name. It cannot be undone from here.`;
    if (!f || row?.kind !== this.kind)
      return 'Review where it runs and what it costs before you approve.';
    const repository = repositoryOf(row);
    const app = /^[a-z0-9-]{1,60}$/.test(row.app ?? '') ? row.app : '';
    return html`A run prepares the change from public source only. You review
      every changed file before anything is public. The pull request and its
      commit appear under your GitHub name.
      <div class="meta" data-testid="contribution-run">
        ${[f.where, f.model].filter(Boolean).join(' · ') || 'No runner'}
      </div>
      <div class="meta" data-testid="contribution-cost">
        Costs at most $${f.ceiling}.
        ${f.estimate ? 'Usually about ' + f.estimate + '. ' : ''}${PAYS[f.pays ?? ''] ?? ''}
        The attempt is charged even if it produces no change.
      </div>
      ${
        repository && app
          ? html`<div class="meta">
              The last step needs
              <a
                href=${'https://github.com/' + repository + '/fork'}
                target="_blank"
                rel="noopener noreferrer"
                >your fork of ${repository}</a
              >
              with
              <a
                href=${'https://github.com/apps/' + app + '/installations/new'}
                target="_blank"
                rel="noopener noreferrer"
                >Preloop Contributions installed on it</a
              >.
            </div>`
          : nothing
      }`;
  }

  /** What the server found in the reviewed text, and what to do about each. */
  private findings(): unknown {
    const row = this.review;
    if (!row) return nothing;
    const blocked = row.blocked ?? [];
    return html`${
      blocked.length
        ? html`<div role="alert" class="findings">
            <strong>Take this out before it can be public</strong>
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
    ${this.names(
      row.flagged ?? [],
      'These names come from your account. Tick each one that may be public, or take it out of the text.'
    )}`;
  }

  /** What is missing on GitHub after a refused try, each with its page. */
  private steps(): unknown {
    const row = this.review;
    const steps = row ? stepsOf(row) : [];
    if (!steps.length) return nothing;
    return html`<ul class="steps" data-testid="contribution-steps">
      ${steps.map(
        (step) =>
          html`<li>
            <a href=${step.href} target="_blank" rel="noopener noreferrer"
              >${step.label}</a
            >
          </li>`
      )}
    </ul>`;
  }

  private text(locked: boolean, blocked: string | false | null | undefined) {
    const row = this.review;
    const valid = !!this.heading.trim() && !!this.description.trim();
    const choice = !!row?.funding.publish && !this.dirty && !blocked;
    return html`
      ${!row && this.busy ? html`<div aria-busy="true"><sl-skeleton></sl-skeleton><sl-skeleton></sl-skeleton></div>` : html`<div>${this.cost()}</div>`}
      ${blocked ? html`<div role="status">${BLOCKED[blocked] ?? 'This cannot be started here.'}</div>` : nothing}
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
      ${this.who(locked)} ${this.dirty ? nothing : this.findings()}
      <div class="meta" role="status">
        ${row?.prepared_by === 'agent' ? 'The agent drafted this. Nothing else from your account is attached.' : 'No account data is attached.'}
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
        row?.funding.publish &&
        row.suggested === 'pull' &&
        this.kind === 'issue' &&
        !this.privateRun
          ? html`<div class="meta">
              The agent thinks this is small enough to propose as a change.
            </div>`
          : nothing
      }
      ${
        (choice || (blocked && row?.funding.publish)) && row
          ? html`<div class="row">
              ${
                this.kind === 'issue'
                  ? html`<sl-button
                      size="small"
                      data-testid="contribution-via"
                      ?disabled=${locked || !valid}
                      @click=${() => {
                        this.via =
                          row.funding.path === 'browser' ? 'person' : 'browser';
                        this.edit();
                        void this.preview();
                      }}
                      >${row.funding.path === 'browser' ? 'Publish it from here as me' : 'Post it on GitHub myself instead'}</sl-button
                    >`
                  : nothing
              }
              ${
                this.privateRun
                  ? nothing
                  : html`<sl-button
                      size="small"
                      data-testid="contribution-kind"
                      ?disabled=${locked || !valid}
                      @click=${() => {
                        this.kind = this.kind === 'pull' ? 'issue' : 'pull';
                        this.via = 'person';
                        this.edit();
                        void this.preview();
                      }}
                      >${this.kind === 'pull' ? 'Publish an issue instead' : 'Propose the change as a pull request'}</sl-button
                    >`
              }
            </div>`
          : nothing
      }
    `;
  }

  private change(row: Proposal, locked: boolean) {
    const files = row.change?.files ?? [];
    const closed = this.unopened;
    const until = row.expires_at ? new Date(row.expires_at) : null;
    return html`
      <div>
        This is the whole change. Nothing is public until you approve it here
        and authorise it on GitHub. It appears under your GitHub name and cannot
        be undone from here.
      </div>
      <div class="consequence">
        <strong>Title and description</strong>
        <div class="preview" .textContent=${row.title + '\n' + row.body}></div>
      </div>
      <div class="consequence" data-testid="contribution-files">
        <strong
          >${files.length === 1 ? '1 changed file' : files.length + ' changed files'}</strong
        >
        ${files.map(
          (file, index) =>
            html`<details
              class="file"
              ?open=${index === 0 || files.length <= 3}
              @toggle=${(event: Event) => {
                if (
                  (event.target as HTMLDetailsElement).open &&
                  !this.opened.includes(file.path)
                )
                  this.opened = [...this.opened, file.path];
              }}
            >
              <summary>
                ${file.path}${file.new ? html` ${statusBadge('New file')}` : nothing}
              </summary>
              ${(file.notes ?? []).map(
                (note) =>
                  html`<div class="meta note" data-testid="contribution-note">
                    ${note}
                  </div>`
              )}
              <pre
                class="diff"
                tabindex="0"
                aria-label=${'Changes to ' + file.path}
              >
${file.diff
                  .replace(/\n$/, '')
                  .split('\n')
                  .map(
                    (line) =>
                      html`<span
                        class=${/^\+(?!\+\+ )/.test(line) ? 'add' : /^-(?!-- )/.test(line) ? 'del' : line.startsWith('@@') ? 'hunk' : ''}
                        >${line || ' '}</span
                      >`
                  )}</pre>
            </details>`
        )}
        ${
          closed.length
            ? html`<div
                class="meta"
                role="status"
                data-testid="contribution-unopened"
              >
                Open every file before you approve.
                ${closed.length === 1 ? '1 file is' : closed.length + ' files are'}
                still closed.
              </div>`
            : nothing
        }
      </div>
      ${this.names(
        row.change?.flagged ?? [],
        'The change adds these names from your account. Tick each one that may be public. To take one out, discard the change.'
      )}
      <div class="consequence stack" data-testid="contribution-identity">
        <strong>Who it is published as</strong>
        ${this.who(locked)}
        <div class="meta">
          The commit names you as its author, with your GitHub name and the
          email address GitHub puts on commits it makes for you. Which address
          that is depends on your
          <a
            href="https://github.com/settings/emails"
            target="_blank"
            rel="noopener noreferrer"
            >GitHub email settings</a
          >. Like the rest, it is public and cannot be undone from here.
        </div>
      </div>
      ${
        until && !Number.isNaN(until.getTime())
          ? html`<div class="meta">
              Discarded if not approved by
              ${until.toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })}.
            </div>`
          : nothing
      }
    `;
  }

  private code(row: Proposal) {
    const asked = row.authorization;
    const page = asked?.verification_uri === DEVICE_PAGE;
    const until = asked ? new Date(asked.expires_at) : null;
    const what = row.kind === 'pull' ? 'pull request' : 'issue';
    const name = githubName(row.publish_as);
    // The code is shown in the tab that approved, and nowhere else.
    if (!tabKey(row.id) || row.held === false)
      return html`<div role="status" data-testid="contribution-elsewhere">
        This authorisation was started in another tab or window, and only that
        one can finish it. Go on there, or cancel here and approve again.
      </div>`;
    if (!asked || !page || !/^[A-Z0-9]{4}-[A-Z0-9]{4}$/.test(asked.user_code))
      return html`<div role="status" aria-busy="true">
        Asking GitHub for a code…
      </div>`;
    return html`
      <div>
        Enter this code on GitHub to publish this ${what} as ${name || 'you'}.
        Nothing is public until you do.
      </div>
      <div class="row">
        <span class="code" data-testid="contribution-code"
          >${asked.user_code}</span
        >
        <sl-button
          size="small"
          @click=${async () => {
            try {
              await navigator.clipboard.writeText(asked.user_code);
              this.copied = true;
            } catch {
              this.copied = false;
            }
          }}
          >${this.copied ? 'Copied' : 'Copy code'}</sl-button
        >
        <sl-button
          size="small"
          variant="primary"
          href=${DEVICE_PAGE}
          target="_blank"
          rel="noopener noreferrer"
          data-testid="contribution-device"
          >Open GitHub</sl-button
        >
      </div>
      <div class="meta">
        GitHub asks whether Preloop Contributions may act for you. Preloop uses
        that once, for this ${what}, and does not keep it.
        ${name ? html`If GitHub shows another account than ${name}, nothing is published.` : nothing}
      </div>
      <div class="meta" data-testid="contribution-code-rule">
        A code is only ever shown here, in this dialog. Do not enter a code that
        reached you in a message, an email or a chat, whoever sent it.
      </div>
      <div class="meta" role="status">
        Waiting for you on
        GitHub${until && !Number.isNaN(until.getTime()) ? '. The code works until ' + until.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' }) : ''}.
      </div>
    `;
  }

  render(): unknown {
    const row = this.review;
    const mode = this.mode;
    const valid = !!this.heading.trim() && !!this.description.trim();
    const blocked = mode === 'text' && !this.dirty && row?.funding.blocked;
    const restoreFailed = !!this.resume && !row && !!this.error;
    const locked = !!this.busy || this.uncertain;
    const open =
      !!row?.blocked?.length ||
      !!this.undecided.length ||
      !!this.unnamed ||
      !!this.unopened.length;
    const repository = row ? repositoryOf(row) : '';
    const footnote =
      mode === 'change'
        ? 'Next, GitHub asks you to enter a code. These exact files are published once you do.'
        : this.ownPost
          ? 'GitHub opens in a new tab with this exact text. Nothing is posted until you submit it there.'
          : this.kind === 'pull'
            ? 'Nothing is public yet. You review the change before it is published.'
            : 'Next, GitHub asks you to enter a code. This exact text is published once you do.';
    return html`<sl-dialog
      label=${mode === 'change' ? 'Review the change' : mode === 'code' ? 'Authorise on GitHub' : 'Confirm public text'}
      ?data-wide=${mode === 'change'}
      data-console-form
      data-console-panel
      @sl-request-close=${(event: Event) => {
        if (this.busy) event.preventDefault();
        // Closing stops the wait at once, before the panel is gone.
        else clearTimeout(this.timer);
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
                ${statusBadge('Public')}
                <strong>${repository || 'GitHub'}</strong> ·
                ${this.kind === 'pull' ? 'Pull request' : 'Feature issue'}
              </div>
              ${mode === 'change' && row ? this.change(row, locked) : mode === 'code' && row ? this.code(row) : this.text(locked, blocked)}
            </div>`
      }
      <div slot="footer">
        ${this.error ? html`<div role="alert">${this.error}</div>` : nothing}
        ${this.denied || mode === 'code' ? nothing : this.steps()}
        ${!this.denied && mode !== 'code' && !blocked && !this.dirty && !this.uncertain ? html`<div class="meta footnote">${footnote}</div>` : nothing}
        <div class="actions">
          <sl-button
            size="small"
            ?disabled=${!!this.busy}
            @click=${() => {
              clearTimeout(this.timer);
              void this.dialog.hide();
            }}
            >${this.denied || this.uncertain || mode === 'change' ? 'Close' : 'Cancel'}</sl-button
          >
          ${blocked ? html`<sl-button size="small" ?disabled=${!!this.busy} @click=${() => this.close()}>Keep draft</sl-button>` : nothing}
          ${mode === 'change' && !this.denied ? html`<sl-button size="small" ?disabled=${!!this.busy} data-testid="contribution-discard" @click=${() => this.discard()}>Discard change</sl-button>` : nothing}
          ${
            !this.denied && mode !== 'code'
              ? html`<sl-button
                  size="small"
                  variant="primary"
                  ?disabled=${(!valid && !restoreFailed) || !!this.busy || (!this.dirty && !this.uncertain && open)}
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
