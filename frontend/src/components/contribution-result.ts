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
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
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
  kind: 'pull' | 'issue';
  repository: string;
  revision: string;
  status: string;
  expires_at?: string;
  funding: {
    mode: 'cloud' | 'self-hosted';
    /** Whether this account may publish from here as the person. */
    publish?: boolean;
    /**
     * `browser`: the person posts it on GitHub's own form.
     * `person`: Preloop publishes it with the person's own authorisation.
     */
    path?: 'browser' | 'person';
    blocked?:
      | 'publishing_off'
      | 'weekly_issues'
      | 'runner'
      | 'open_pull'
      | 'daily_runs'
      | 'ceiling'
      | null;
    where?: string | null;
    model?: string | null;
    ceiling?: string;
    pays?: 'account' | 'installation' | 'own_model';
    estimate?: string | null;
  };
  /** The GitHub App a person installs on their fork. */
  app?: string | null;
  /** What the agent suggested besides an issue. */
  suggested?: 'pull' | null;
  /** The prepared change, while it waits for the second approval. */
  change?: {
    files: {
      path: string;
      new: boolean;
      diff: string;
      /** What changes in the file without any line's text changing. */
      notes?: string[];
    }[];
    flagged: (Finding & { path: string })[];
    keep: string[];
  } | null;
  /** The code the person enters on GitHub. Never a token. */
  authorization?: {
    user_code: string;
    verification_uri: string;
    expires_at: string;
    interval: number;
  } | null;
  /** Whether this tab started the authorisation that is waiting. */
  held?: boolean | null;
  /** Why the last try opened nothing, and what is missing. */
  refusal?: { reason: string; steps?: string[]; login?: string } | null;
  /** The GitHub name the person said they publish under. */
  publish_as?: string | null;
  /** The account of the person's last publication, and whether this differs. */
  account?: { was: string | null; changed: boolean; accepted: boolean } | null;
  /** What GitHub opened, while it is not confirmed to be what was approved. */
  posted_url?: string | null;
  /** The GitHub name it was published under. */
  login?: string | null;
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

/** The only page a person enters a code on. */
export const DEVICE_PAGE = 'https://github.com/login/device';

/** A repository name that is safe to put in a GitHub address. */
export function repositoryOf(row: Pick<Proposal, 'repository'>): string {
  return /^[\w.-]{1,100}\/[\w.-]{1,100}$/.test(row.repository) &&
    !row.repository.includes('..')
    ? row.repository
    : '';
}

/** A GitHub account name that is safe to show and to put in an address. */
export const githubName = (name: string | null | undefined): string =>
  /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$/.test(name ?? '') &&
  !name!.includes('--')
    ? name!
    : '';

/** The header a tab proves itself with while GitHub waits for a code. */
export const TAB_KEY_HEADER = 'X-Contribution-Secret';
const tabKeys = new Map<string, string>();
const tabKeyName = (id: string): string => 'preloop.contribution.key.' + id;

/**
 * The random key of this tab for one contribution, or '' when it has none.
 * The server encrypts what it asks GitHub with under this key, so only the
 * tab that approved can go on with an authorisation. It is not a credential
 * for GitHub and is useless without the server.
 */
export function tabKey(id: string, create = false): string {
  let key = '';
  let storage = true;
  try {
    key = sessionStorage.getItem(tabKeyName(id)) ?? '';
  } catch {
    // Storage is off. The key then lasts as long as this page.
    storage = false;
    key = tabKeys.get(id) ?? '';
  }
  if (/^[A-Za-z0-9_-]{43,128}$/.test(key)) return key;
  if (!create) return '';
  key = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(32))))
    .replace(/\+/g, '-')
    .replace(/\//g, '_')
    .replace(/=+$/, '');
  try {
    if (storage) sessionStorage.setItem(tabKeyName(id), key);
    else tabKeys.set(id, key);
  } catch {
    tabKeys.set(id, key);
  }
  return key;
}

/** Send one step of a contribution with this tab's key, if it has one. */
export async function sendWithKey<T>(
  path: string,
  id: string,
  body: unknown,
  signal?: AbortSignal,
  create = false
): Promise<T> {
  const key = tabKey(id, create);
  const response = await fetchWithAuth(REST_API_PREFIX + path, {
    method: 'POST',
    signal,
    headers: {
      'Content-Type': 'application/json',
      ...(key ? { [TAB_KEY_HEADER]: key } : {}),
    },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw Object.assign(Error(), { status: response.status });
  return response.json();
}

/** The page GitHub shows what it opened on, if it is in the row's repository. */
export function postedAddress(row: Proposal): string {
  const repository = repositoryOf(row);
  const start =
    'https://github.com/' +
    repository +
    (row.kind === 'pull' ? '/pull/' : '/issues/');
  return repository &&
    row.posted_url?.startsWith(start) &&
    /^[1-9]\d{0,9}$/.test(row.posted_url.slice(start.length))
    ? row.posted_url
    : '';
}

/** What is still missing before a pull request can be opened, with its page. */
export function stepsOf(row: Proposal): { label: string; href: string }[] {
  const repository = repositoryOf(row);
  const app = /^[a-z0-9-]{1,60}$/.test(row.app ?? '') ? row.app : '';
  const login = /^[A-Za-z0-9-]{1,39}$/.test(row.login ?? '') ? row.login : '';
  const name = repository.split('/')[1];
  return (row.refusal?.steps ?? []).flatMap((step) => {
    if (step === 'fork' && repository)
      return [
        {
          label: 'Fork ' + repository,
          href: 'https://github.com/' + repository + '/fork',
        },
      ];
    if (step === 'install' && app)
      return [
        {
          label: 'Install Preloop Contributions on your fork',
          href: 'https://github.com/apps/' + app + '/installations/new',
        },
      ];
    if (step === 'sync' && repository)
      return [
        {
          label: 'Sync your fork with ' + repository,
          href: login
            ? 'https://github.com/' + login + '/' + name
            : 'https://github.com/' + repository + '/forks',
        },
      ];
    return [];
  });
}

/** Why the last try published nothing, in the console's words. */
export function refusalText(row: Proposal): string {
  const reason = row.refusal?.reason;
  if (!reason || reason === 'cancelled') return '';
  const nothing = ' Nothing was published.';
  const entered = githubName(row.refusal?.login);
  const said = githubName(row.publish_as);
  return (
    {
      other_account:
        (entered && said
          ? `You entered the code as ${entered}, and this was approved for ${said}.`
          : 'You entered the code under another GitHub account than the one you named.') +
        nothing +
        ' Change the name, or enter the next code under the account you named.',
      account_changed:
        (entered
          ? `${entered} is not the GitHub account you published under before.`
          : 'This is not the GitHub account you published under before.') +
        nothing +
        ' Review it again and confirm the other account.',
      declined: 'You declined on GitHub.' + nothing,
      expired: 'The code expired.' + nothing,
      access: 'Publishing from here is no longer allowed.' + nothing,
      wrong_app: 'GitHub did not accept the authorisation.' + nothing,
      authorization: 'GitHub did not accept the authorisation.' + nothing,
      not_allowed: 'GitHub refused this for your account.' + nothing,
      weekly_issues: 'You published three issues this week.' + nothing,
      github: 'GitHub did not answer.' + nothing + ' Try again.',
      steps: 'One more step on GitHub, then try again.' + nothing,
    }[reason] ?? 'This can no longer be published. Start again.' + nothing
  );
}

/**
 * GitHub's new-issue page with exactly the approved text, or null.
 * The address is the server's; the console checks it before it opens it.
 */
export function handoverAddress(row: Proposal): string | null {
  const { handover } = row;
  if (!handover || !URL.canParse(handover.url)) return null;
  const url = new URL(handover.url);
  const body = url.searchParams.get('body');
  const repository = repositoryOf(row);
  return !!repository &&
    url.origin + url.pathname ===
      'https://github.com/' + repository + '/issues/new' &&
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
    case 'running':
      return [
        'Preparing',
        'The change is being prepared from public source. Nothing is public yet.',
      ];
    case 'change_ready':
      return [
        'Ready for review',
        'The change is ready. Nothing is public until you approve it.',
      ];
    case 'authorizing':
      return [
        'Waiting for you',
        'Enter the code on GitHub to publish. Nothing is public yet.',
      ];
    case 'discarded':
      return ['Discarded', 'You discarded the change. Nothing was published.'];
    case 'expired':
      return [
        'Expired',
        'The change was not approved in time and was discarded. Nothing was published.',
      ];
    case 'publication_pending':
      return [
        'Unconfirmed',
        postedAddress(row)
          ? 'GitHub opened it. Preloop has not confirmed yet that it shows what you approved. Nothing is sent again.'
          : 'Publication is not confirmed yet. Nothing is sent again.',
      ];
    case 'private_code':
      return [
        'Needs private code',
        'The run was charged. It cannot read private code. Review a separate public issue to ask for this feature.',
      ];
    case 'failed':
      return [
        'Failed',
        {
          not_started: 'The run did not start. Nothing was charged.',
          run: 'The run produced no change. The attempt was charged.',
          checks:
            'The change did not pass the checks and was discarded. The attempt was charged.',
          isolation:
            'The run could not be confirmed as isolated, so its change was discarded.',
          access:
            'Publishing from here was turned off before this finished. Nothing was published.',
          mismatch: postedAddress(row)
            ? 'What GitHub shows is not what you approved. Look at it on GitHub, and close it there if it is wrong.'
            : 'What GitHub shows is not what you approved, so no link is shown. Check your GitHub account.',
          not_found: postedAddress(row)
            ? 'GitHub no longer shows this. It may have been deleted or moved. Look at it on GitHub.'
            : 'GitHub does not show what was published. Check your GitHub account.',
        }[row.refusal?.reason ?? ''] ??
          (row.started
            ? 'The run started but did not produce a change. Nothing was published.'
            : 'The run did not start. Nothing was charged.'),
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
          ? 'You can test your branch before release. An unmerged branch is unsupported.'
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
  private timer?: ReturnType<typeof setTimeout>;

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
    clearTimeout(this.timer);
    this.timer = undefined;
    super.disconnectedCallback();
  }
  /** While a run or a read-back is open, look again without being asked. */
  protected updated(): void {
    const status = this.receipt?.status ?? '';
    const wait = ['confirmed', 'running'].includes(status)
      ? 15_000
      : status === 'publication_pending'
        ? 30_000
        : 0;
    if (!wait || this.error || this.denied) {
      clearTimeout(this.timer);
      this.timer = undefined;
    } else if (!this.timer)
      this.timer = setTimeout(() => {
        this.timer = undefined;
        if (this.isConnected && !this.busy) void this.load(true);
      }, wait);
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
          ? `Paste a link that starts with github.com/${repositoryOf(row)}/issues/.`
          : 'Could not keep the link. Try again.';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private handedOver(row: Proposal): unknown {
    const address = handoverAddress(row);
    const repository = repositoryOf(row);
    const issues = 'https://github.com/' + repository + '/issues/';
    const reported =
      repository &&
      row.reported_url?.startsWith(issues) &&
      /^\d+$/.test(row.reported_url.slice(issues.length))
        ? row.reported_url
        : '';
    if (reported)
      return html`<p>
        <a href=${reported} target="_blank" rel="noopener noreferrer"
          >Issue #${reported.split('/').pop()} · ${repository}</a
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
            placeholder=${issues + '…'}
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
    const repository = row ? repositoryOf(row) : '';
    const site = 'https://github.com/' + repository + '/';
    const href =
      repository &&
      row?.number &&
      site + (pull ? 'pull/' : 'issues/') + row.number;
    const waits = row && ['change_ready', 'authorizing'].includes(row.status);
    const posted = row ? postedAddress(row) : '';
    const branch =
      row?.fork &&
      row.branch &&
      /^[\w.-]{1,100}\/[\w.-]{1,100}$/.test(row.fork) &&
      /^contribution-[a-f0-9]{16}$/.test(row.branch)
        ? 'https://github.com/' + row.fork + '/tree/' + row.branch
        : '';
    return html`<section tabindex="-1" aria-label="Preloop contribution">
      ${
        row
          ? html`
              <div class="row request">
                ${statusBadge(label, row.status === 'available' ? 'success' : row.status === 'failed' ? 'danger' : 'neutral')}
                ${href && row.url === href ? html`<a href=${href} target="_blank" rel="noreferrer">${pull ? 'PR' : 'Issue'} #${row.number} · ${repository}</a>` : 'Preloop contribution'}
              </div>
              <h3>${row.title}</h3>
              <p class="words">${row.body}</p>
              <p role="status">${next}</p>
              ${
                posted
                  ? html`<p>
                      <a
                        href=${posted}
                        target="_blank"
                        rel="noopener noreferrer"
                        data-testid="contribution-posted"
                        >${pull ? 'PR' : 'Issue'} #${posted.split('/').pop()} on
                        GitHub, not confirmed</a
                      >
                    </p>`
                  : nothing
              }
              ${row.status === 'handed_over' ? this.handedOver(row) : nothing}
              ${
                waits
                  ? html`<sl-button
                      size="small"
                      variant="primary"
                      data-testid="contribution-resume"
                      @click=${() => this.dispatchEvent(new CustomEvent('resume-contribution', { detail: row, bubbles: true, composed: true }))}
                      >${row.status === 'change_ready' ? 'Review the change' : 'Continue on GitHub'}</sl-button
                    >`
                  : nothing
              }
              ${repository && row.change_url?.startsWith(site + 'pull/') && /^\d+$/.test(row.change_url.slice((site + 'pull/').length)) ? html`<a href=${row.change_url} rel="noreferrer">Open linked pull request</a>` : nothing}
              ${row.login && href && row.url === href ? html`<p class="meta">Published under your GitHub name, ${row.login}.</p>` : nothing}
              ${pull && (row.funding.where || row.funding.model) ? html`<p class="meta">Prepared on ${[row.funding.where, row.funding.model].filter(Boolean).join(' · ')}</p>` : nothing}
              ${
                row.fork && row.branch
                  ? html`<details class="meta" ?open=${local}>
                      <summary>Your fork and branch</summary>
                      ${
                        branch
                          ? html`<a
                              href=${branch}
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
              ${row.release && repository ? html`<p><a href=${site + 'releases/tag/' + encodeURIComponent(row.release)} rel="noreferrer">${local && !row.installed && !row.rolled_back ? 'Upgrade to ' : 'Release '}${row.release}</a>${row.installed ? ' · Running ' + row.installed : nothing}</p>` : nothing}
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
          (row?.status === 'handed_over' || waits) && !this.error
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
