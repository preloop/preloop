/** Only authenticated server receipts can create links or availability claims. */
import {
  LitElement,
  css,
  html,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { currentConsoleSession } from '../console-session';
import { readStatus, SectionRefused } from '../console-read-cache';
import consoleStyles from '../styles/console-styles.css?inline';
import { sessionCaseHref } from '../utils/session-window';
import { statusBadge } from '../utils/status-badge';
import { recordRead } from '../views/authed/record-list';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';

export interface Proposal {
  id: string;
  conversation_id: string;
  title: string;
  description: string;
  body: string;
  credit_line?: string | null;
  credit: string | null;
  kind: 'pull' | 'issue';
  repository: string;
  /** Null when the person posts it themselves. */
  bot: string | null;
  revision: string;
  status: string;
  funding: {
    mode: 'cloud' | 'self-hosted';
    /** `browser`: the person posts it on GitHub's own form. */
    path?: 'browser';
    blocked?: 'cap' | 'unknown_cap' | 'publisher' | 'runner' | 'budget';
    used?: number;
    reserved?: number;
    remaining?: number;
    cap?: number;
    reset?: string;
    model?: string;
    runner?: string;
    estimate?: string;
  };
  number?: number;
  previous?: string;
  private_run?: string;
  url?: string;
  change_url?: string;
  started?: boolean;
  fork?: string;
  branch?: string;
  release?: string;
  installed?: string;
  disabled?: boolean;
  rolled_back?: boolean;
  /** Who wrote the first text of a draft the person posts themselves. */
  prepared_by?: 'agent' | 'person';
  blocked?: Finding[];
  /** Names from this account. Each stays only if the person keeps it. */
  flagged?: Finding[];
  keep?: string[];
  handover?: { url: string; paste: boolean } | null;
  reported_url?: string | null;
}

/** A passage the server found, and what kind of thing it is. */
export interface Finding {
  kind: string;
  text: string;
}

const NEW_ISSUE = 'https://github.com/preloop/preloop/issues/new';

/**
 * GitHub's new-issue page with exactly the approved text, or null.
 * The address is the server's; the console checks it before it opens it.
 */
export function handoverAddress(row: Proposal): string | null {
  const { handover } = row;
  if (!handover || !URL.canParse(handover.url)) return null;
  const url = new URL(handover.url);
  const body = url.searchParams.get('body');
  return url.origin + url.pathname === NEW_ISSUE &&
    [...url.searchParams.keys()].every((key) =>
      ['title', 'body'].includes(key)
    ) &&
    url.searchParams.get('title') === row.title &&
    (handover.paste ? body === null : body === row.body)
    ? handover.url
    : null;
}

/** Neutral sentences for a refused receipt; neither confirms that it exists. */
export const RECEIPT_UNAVAILABLE =
  'The Preloop agent is unavailable, so this contribution cannot be shown.';
export const RECEIPT_PRIVATE =
  'Only the requester can read the private submission.';

/**
 * A 403 or 404 on this optional read refuses the receipt, not the session that
 * hosts it. Carry the status under another key so the shared cache keeps the
 * session (it disposes on any 401 or 403). A 401 passes through unchanged.
 * As a SectionRefused the cache also forgets its saved receipt, even when the
 * refusal lands after this element has unmounted.
 */
class ReceiptRefused extends SectionRefused {
  constructor(readonly refused: 403 | 404) {
    super('Contribution receipt refused');
  }
}

export const proposalPath = (id: string): string =>
  '/contribution/' + encodeURIComponent(id);

function outcome(row: Proposal): [string, string] {
  const local = row.funding.mode === 'self-hosted';
  switch (row.status) {
    case 'handed_over':
      return row.reported_url
        ? [
            'Posted by you',
            'You pasted this link. Preloop does not follow what happens to the issue.',
          ]
        : [
            'Ready to post',
            'You post it on GitHub’s own form, as yourself. Preloop sent nothing.',
          ];
    case 'confirmed':
    case 'reserved':
      return ['Confirmed', 'Waiting for the bot to confirm the start.'];
    case 'running':
      return ['Running', 'The public change is being prepared.'];
    case 'publication_pending':
      return [
        'Unconfirmed',
        'Publication unconfirmed. Check the existing request.',
      ];
    case 'private_code':
      return [
        'Needs private code',
        'The run used compute. The bot cannot read private code. Review a separate public issue to ask for this feature.',
      ];
    case 'failed':
      return [
        'Failed',
        row.started
          ? 'The run started but did not produce a verified public change.'
          : 'The run did not start. No slot was used.',
      ];
    case 'declined':
      return ['Declined', 'Preloop declined this request.'];
    case 'closed':
      return [
        'Closed',
        'Closed without a merge. There is no release planned for this request.',
      ];
    case 'merged':
      return ['Merged', 'Merged. Waiting for release.'];
    case 'released':
      if (row.rolled_back)
        return [
          'Rolled back',
          'This change was rolled back. It is unavailable here.',
        ];
      if (row.disabled)
        return ['Disabled', 'The change shipped but is disabled here.'];
      if (!local) return ['Released', 'Waiting for rollout to your account.'];
      return [
        'Released',
        row.installed
          ? 'The running version has not been verified to include this change.'
          : 'Released. Installation unconfirmed.',
      ];
    case 'available':
      return [
        'Available',
        local
          ? 'Installed and enabled on this installation.'
          : 'Live for your account.',
      ];
    case 'opened':
      if (row.kind === 'issue' && !row.change_url)
        return [
          'Issue open',
          'Preloop will review the feature request. There is no promised change or ship date.',
        ];
      return [
        'In review',
        local && row.branch
          ? 'You can test the bot’s branch before release. An unmerged branch is unsupported.'
          : local
            ? 'The linked change is in review. There is no confirmed release yet.'
            : 'In review by Preloop. You can use this only after it ships to your account.',
      ];
    default:
      return ['Unconfirmed', 'No public request has been created.'];
  }
}

@customElement('contribution-result')
export class ContributionResult extends LitElement {
  @property() request = '';
  @property() revision = '';
  @property() selected = '';
  @state() private earlier = '';
  @property() conversation = '';
  @state() private receipt?: Proposal;
  @state() private error = '';
  @state() private busy = false;
  @state() private denied = false;
  @state() private copied = false;
  @state() private linkError = '';
  private generation = 0;
  private release?: () => void;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        font-size: var(--console-text-body);
        line-height: 1.5;
        overflow-wrap: anywhere;
        color: var(--console-body-color);
      }
      section {
        padding-block: var(--sl-spacing-medium);
        border-bottom: 1px solid var(--console-hairline);
      }
      h3 {
        font-size: var(--console-text-card-title);
        margin: var(--sl-spacing-small) 0;
      }
      p {
        margin: var(--sl-spacing-small) 0;
      }
      .words {
        white-space: pre-wrap;
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .row {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small) var(--sl-spacing-medium);
      }
      a {
        color: var(--console-link-color);
        text-decoration: none;
      }
      a:hover {
        text-decoration: underline;
      }
      summary {
        cursor: pointer;
        min-height: 44px;
        line-height: 44px;
      }
      .request {
        font-weight: 600;
      }
      .link {
        margin-block: var(--sl-spacing-small);
      }
      .link label {
        display: block;
        margin-bottom: var(--sl-spacing-2x-small);
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .link input {
        flex: 1 1 14rem;
        min-width: 0;
        box-sizing: border-box;
        min-height: 32px;
        padding: 0 var(--sl-spacing-x-small);
        font: inherit;
        color: inherit;
        background: var(--console-page);
        border: 1px solid var(--sl-input-border-color);
        border-radius: var(--sl-border-radius-medium);
      }
      .link input:focus-visible {
        outline: var(--sl-focus-ring);
      }
      sl-skeleton {
        margin-block: var(--sl-spacing-medium);
      }
      @media (max-width: 767px), (pointer: coarse) {
        a {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
        }
        sl-button {
          --sl-input-height-small: 44px;
        }
        .link input {
          min-height: 44px;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.release = currentConsoleSession()?.cache.onDispose(() =>
      this.revoke()
    );
  }
  disconnectedCallback(): void {
    this.release?.();
    this.generation++;
    super.disconnectedCallback();
  }
  protected willUpdate(changed: PropertyValues<this>): void {
    if (
      changed.has('request') ||
      changed.has('conversation') ||
      changed.has('selected')
    ) {
      this.earlier = /^[0-9a-f-]{36}$/i.test(this.selected)
        ? this.selected
        : '';
      this.receipt = undefined;
      this.error = '';
      this.denied = false;
    }
    if (
      changed.has('request') ||
      changed.has('revision') ||
      changed.has('selected') ||
      changed.has('conversation')
    )
      void this.load();
  }

  private revoke(reason = RECEIPT_PRIVATE): void {
    this.generation++;
    this.receipt = undefined;
    this.denied = true;
    this.error = reason;
  }

  private async load(check = false): Promise<void> {
    const cache = currentConsoleSession()?.cache;
    if (!cache || this.denied || !this.request) return;
    const generation = ++this.generation;
    const id = this.earlier || this.request;
    const path = proposalPath(id);
    const resource = 'contribution.' + id;
    this.busy = true;
    try {
      if (check) {
        cache.invalidate(resource);
        await recordRead(path + '/check', undefined, {});
        if (generation !== this.generation) return;
      }
      const { hit, refresh } = cache.read<Proposal>(
        { resource },
        async (signal) => {
          try {
            return await recordRead<Proposal>(path, signal);
          } catch (error) {
            const status = readStatus(error);
            if (status === 403 || status === 404)
              throw new ReceiptRefused(status);
            throw error;
          }
        }
      );
      if (
        hit &&
        !this.receipt &&
        hit.value.status !== 'draft' &&
        hit.value.id === id &&
        hit.value.conversation_id === this.conversation
      )
        this.receipt = hit.value;
      const row = await refresh;
      if (generation !== this.generation) return;
      if (
        row.id !== id ||
        row.conversation_id !== this.conversation ||
        row.status === 'draft'
      ) {
        cache.invalidate(resource);
        this.revoke();
        return;
      }
      this.receipt = row;
      this.error = '';
    } catch (error) {
      if (generation !== this.generation) return;
      const status =
        error instanceof ReceiptRefused ? error.refused : readStatus(error);
      if ([401, 403, 404].includes(status ?? 0)) {
        cache.invalidate(resource);
        this.revoke(status === 403 ? RECEIPT_UNAVAILABLE : RECEIPT_PRIVATE);
      } else this.error = 'Could not verify yet. Check again.';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  /** Keep the link the person pasted. The server reads nothing from it. */
  private async report(event: Event): Promise<void> {
    event.preventDefault();
    const row = this.receipt;
    const field = this.renderRoot.querySelector<HTMLInputElement>('#link');
    const url = field?.value.trim();
    if (!row || !url || this.busy) return;
    const generation = this.generation;
    this.linkError = '';
    this.busy = true;
    try {
      const saved = await recordRead<Proposal>(
        proposalPath(row.id) + '/link',
        undefined,
        { url }
      );
      if (generation !== this.generation || saved.id !== row.id) return;
      currentConsoleSession()?.cache.invalidate('contribution.' + row.id);
      this.receipt = saved;
    } catch (error) {
      if (generation !== this.generation) return;
      this.linkError =
        readStatus(error) === 422
          ? 'Paste a link that starts with github.com/preloop/preloop/issues/.'
          : 'Could not keep the link. Try again.';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private handedOver(row: Proposal): unknown {
    const address = handoverAddress(row);
    const reported =
      row.reported_url &&
      /^https:\/\/github\.com\/preloop\/preloop\/issues\/\d+$/.test(
        row.reported_url
      )
        ? row.reported_url
        : '';
    if (reported)
      return html`<p>
        <a href=${reported} target="_blank" rel="noopener noreferrer"
          >Issue #${reported.split('/').pop()} · preloop/preloop</a
        >
      </p>`;
    return html`${
        row.handover?.paste
          ? html`<p>
              The text is too long for a link. Copy it, then paste it into the
              description on GitHub.
            </p>`
          : nothing
      }
      <div class="row">
        ${
          row.handover?.paste
            ? html`<sl-button
                size="small"
                @click=${async () => {
                  try {
                    await navigator.clipboard.writeText(row.body);
                    this.copied = true;
                  } catch {
                    this.linkError = 'Select the text above and copy it.';
                  }
                }}
                >${this.copied ? 'Copied' : 'Copy the text'}</sl-button
              >`
            : nothing
        }
        ${
          address
            ? html`<a
                href=${address}
                target="_blank"
                rel="noopener noreferrer"
                data-testid="contribution-open-github"
                >Open GitHub’s form</a
              >`
            : nothing
        }
      </div>
      <form class="link" @submit=${this.report}>
        <label for="link"
          >Posted it? Paste the issue link to keep it here.</label
        >
        <div class="row">
          <input
            id="link"
            type="url"
            maxlength="200"
            placeholder="https://github.com/preloop/preloop/issues/…"
          />
          <sl-button size="small" type="submit" ?disabled=${this.busy}
            >Keep link</sl-button
          >
        </div>
      </form>
      ${this.linkError ? html`<p role="alert">${this.linkError}</p>` : nothing}`;
  }

  private async navigate(id: string): Promise<void> {
    this.earlier = id;
    this.receipt = undefined;
    this.error = '';
    await this.load();
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('section')?.focus();
  }

  render(): unknown {
    const row = this.receipt;
    if (this.denied)
      return html`<section tabindex="-1" aria-label="Preloop contribution">
        <p role="alert">${this.error}</p>
      </section>`;
    if (!row && !this.error)
      return html`<section aria-busy="true">
        Preloop contribution<sl-skeleton></sl-skeleton
        ><sl-skeleton></sl-skeleton>
      </section>`;
    const [label, next] = row ? outcome(row) : ['', ''];
    const local = row?.funding.mode === 'self-hosted';
    const pull = row?.kind === 'pull';
    const href =
      row?.number &&
      'https://github.com/preloop/preloop/' +
        (pull ? 'pull/' : 'issues/') +
        row.number;
    return html`<section tabindex="-1" aria-label="Preloop contribution">
      ${
        row
          ? html`
              <div class="row request">
                ${statusBadge(label, row.status === 'available' ? 'success' : row.status === 'failed' ? 'danger' : 'neutral')}
                ${href && row.url === href ? html`<a href=${href} target="_blank" rel="noreferrer">${pull ? 'PR' : 'Issue'} #${row.number} · preloop/preloop</a>` : 'Preloop contribution'}
              </div>
              <h3>${row.title}</h3>
              <p class="words">${row.body}</p>
              <p role="status">${next}</p>
              ${row.status === 'handed_over' ? this.handedOver(row) : nothing}
              ${row.change_url && /^https:\/\/github\.com\/preloop\/preloop\/pull\/\d+$/.test(row.change_url) ? html`<a href=${row.change_url} rel="noreferrer">Open linked pull request</a>` : nothing}
              ${pull ? html`<p class="meta">Preloop contribution · ${local ? [row.funding.model, row.funding.runner].join(' · ') : 'Cloud · funded by Preloop'}</p>` : nothing}
              ${
                row.fork && row.branch
                  ? html`<details class="meta" ?open=${local}>
                      <summary>Preloop bot · fork and branch</summary>
                      ${
                        local &&
                        row.fork === 'preloop-bot/preloop' &&
                        /^contribution-[a-f0-9]{16}$/.test(row.branch)
                          ? html`<a
                              href=${'https://github.com/' + row.fork + '/tree/' + row.branch}
                              rel="noreferrer"
                              target="_blank"
                              >${row.fork} · ${row.branch}</a
                            >`
                          : html`${row.fork} · ${row.branch}`
                      }
                    </details>`
                  : nothing
              }
              ${row.status === 'opened' && pull ? html`<p class="meta">Inbox will tell you when it merges and ${local ? 'a release includes it.' : 'it goes live.'}</p>` : nothing}
              ${row.release ? html`<p><a href=${'https://github.com/preloop/preloop/releases/tag/' + encodeURIComponent(row.release)} rel="noreferrer">${local && !row.installed && !row.rolled_back ? 'Upgrade to ' : 'Release '}${row.release}</a>${row.installed ? ' · Running ' + row.installed : nothing}</p>` : nothing}
              ${row.status === 'private_code' ? html`<sl-button size="small" @click=${() => this.dispatchEvent(new CustomEvent('review-issue', { detail: row, bubbles: true, composed: true }))}>Review public issue</sl-button>` : nothing}
            `
          : nothing
      }
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      <div class="row">
        ${row?.previous ? html`<sl-button size="small" @click=${() => this.navigate(row.previous!)}>Earlier request</sl-button>` : nothing}
        ${this.earlier && this.earlier !== this.request ? html`<sl-button size="small" @click=${() => this.navigate('')}>Latest request</sl-button>` : nothing}
        <a
          href=${sessionCaseHref('thread-' + this.conversation) + (row ? '&contribution=' + encodeURIComponent(row.id) : '')}
          >Open conversation</a
        >
        <a href="/console/inbox">Inbox</a>
        ${
          row?.status === 'handed_over' && !this.error
            ? nothing
            : html`<sl-button
                size="small"
                ?disabled=${this.busy}
                @click=${() => this.load(!!row && ['reserved', 'confirmed', 'running', 'publication_pending'].includes(row.status))}
                >${this.busy ? 'Checking…' : this.error ? 'Retry' : 'Check submission'}</sl-button
              >`
        }
      </div>
    </section>`;
  }
}
