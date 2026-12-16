import '../settings/settings-list';
import { settingsStyles } from '../settings/settings-sections';
import type { ConsoleReadCache } from '../../../console-read-cache';
import { consoleSessionReady } from '../../../console-session';
import { isNewConsole } from '../../../utils/console-preferences';
import { consoleHref } from '../../../console-route-aliases';
import { ConsoleStatus } from '../../../controllers/console-status';
import { tableScrollStyles } from '../../../styles/table-scroll';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '../../../components/view-header.ts';
import consoleStyles from '../../../styles/console-styles.css?inline';
import { confirmDialog } from '../../../components/confirm-dialog';
import { PermissionError } from '../../../permissions';
import { isCapabilityOff } from '../../../capabilities';
import {
  createSubaccount,
  currentAccountId,
  deleteSubaccount,
  detachSubaccount,
  getMemberships,
  listSubaccounts,
  switchAccount,
  updateSubaccount,
  type Subaccount,
  isNotFound,
} from '../../../hierarchy-api';
import { formatTags, parseTags } from './tags';

const HIERARCHY_DOCS_URL =
  'https://docs.preloop.ai/guide/accounts-and-profiles';

/**
 * The subaccounts of the current account (capability `account_hierarchy`):
 * create, open, rename, tag, detach and delete.
 *
 * Settings > Account renders it as a card (`embedded`). The card shows only
 * on a root account: a subaccount creates subaccounts of its own only when
 * its parent allowed it, which the console cannot read, so it does not
 * offer what the server would refuse. `/console/settings/subaccounts` still
 * renders the full page for deep links, with no nav entry pointing at it.
 */
@customElement('subaccounts-view')
export class SubaccountsView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  static styles = [
    tableScrollStyles,
    settingsStyles,
    [
      unsafeCSS(consoleStyles),
      css`
        table {
          width: 100%;
          border-collapse: collapse;
        }
        th,
        td {
          text-align: left;
          padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
          border-bottom: 1px solid var(--sl-color-neutral-200);
          vertical-align: middle;
        }
        .create {
          display: flex;
          gap: var(--sl-spacing-small);
          align-items: flex-end;
          margin-bottom: var(--sl-spacing-medium);
          flex-wrap: wrap;
        }
        .actions {
          display: flex;
          gap: var(--sl-spacing-2x-small);
          justify-content: flex-end;
        }
        .error {
          color: var(--sl-color-danger-700);
        }
        .off-state,
        .hint {
          color: var(--console-meta-color, var(--sl-color-neutral-600));
        }
        .directory {
          display: grid;
          grid-template-columns: minmax(0, 1fr);
          gap: var(--sl-spacing-medium);
        }
        .directory .create {
          margin: 0;
        }
        .directory sl-input {
          min-width: 0;
          flex: 1 1 12rem;
        }
        .directory .settings-panel h2 {
          padding-bottom: 0;
        }
        .directory p {
          margin: 0;
        }
        .table-scroll {
          overflow-x: auto;
        }
        .subaccounts-card {
          display: block;
          margin-bottom: 2rem;
        }
      `,
    ],
  ];

  /** Render as the Subaccounts card of the Account page. */
  @property({ type: Boolean }) embedded = false;
  /** For tests: where "Open" goes after the switch. */
  @property({ attribute: false }) navigate?: (url: string) => void;

  @state() private accountId = '';
  /** The current account sits below another one (embedded card hides). */
  @state() private nonRoot = false;
  @state() private subaccounts: Subaccount[] = [];
  @state() private loading = true;
  /** The endpoint is missing: the capability is off on this server. */
  @state() private off = false;
  @state() private error = '';
  @state() private editingId: string | null = null;
  @state() private busy = false;

  @state() private filter = '';
  @state() private adding = false;
  private cache?: ConsoleReadCache;
  private generation = 0;
  private release?: () => void;
  private expired = false;
  @state() private failed = false;

  private clearScope = (): void => {
    this.generation++;
    this.expired = true;
    this.off = this.nonRoot = false;
    this.cache = undefined;
    this.filter = '';
    this.adding = false;
    this.subaccounts = [];
    this.editingId = null;
    this.accountId = '';
    this.busy = this.loading = false;
    this.failed = true;
    this.error = 'Unavailable in this scope.';
  };

  disconnectedCallback(): void {
    this.release?.();
    this.clearScope();
    super.disconnectedCallback();
  }

  async connectedCallback(): Promise<void> {
    super.connectedCallback();
    const generation = this.generation;
    const session = await consoleSessionReady();
    if (!this.isConnected || generation !== this.generation) return;
    this.expired = false;
    if (session?.enabled) {
      this.cache = session.cache;
      this.release = session.cache.onDispose(this.clearScope);
    }
    void this.load();
  }

  private async load(): Promise<void> {
    if (this.expired) return;
    const generation = ++this.generation;
    this.off = this.failed = false;
    this.loading = true;
    this.error = '';
    try {
      const accountId = await currentAccountId();
      if (generation !== this.generation) return;
      this.accountId = accountId;
      if (this.embedded) {
        // Memberships name the current account's parent. Without the
        // multi-account capability the list is unavailable; the account is
        // then treated as a root and the server has the last word.
        const memberships = await getMemberships().catch(() => []);
        if (generation !== this.generation) return;
        const current = memberships.find(
          (m) => m.account_id === this.accountId
        );
        this.nonRoot = !!current?.parent_account_id;
        if (this.nonRoot) return;
      }
      // The extension returns a complete array or {items}. Paint a scoped
      // hit while rechecking access, with all actions disabled until verified.
      const read = this.cache?.read(
        { resource: 'subaccounts', range: accountId },
        async () => {
          try {
            const rows = await listSubaccounts(accountId);
            return rows.map(({ id, name, tags }) => ({ id, name, tags }));
          } catch (error) {
            // Hierarchy can require direct membership even when the console
            // session is still valid. Evict this list and let the person retry.
            if (error instanceof PermissionError) return null;
            throw error;
          }
        }
      );
      if (read?.hit) this.subaccounts = read.hit.value ?? [];
      const rows = await (read?.refresh ?? listSubaccounts(accountId));
      if (rows === null)
        throw new PermissionError('Sub-account access denied.');
      if (generation === this.generation) this.subaccounts = rows;
    } catch (error) {
      if (generation !== this.generation) return;
      this.cache?.invalidate('subaccounts');
      if (isCapabilityOff(error)) {
        this.off = true;
      } else {
        this.subaccounts = [];
        this.adding = false;
        this.editingId = null;
        this.failed = true;
        this.error = isNewConsole()
          ? 'Could not load sub-accounts. Check your access and try again.'
          : error instanceof Error
            ? error.message
            : 'Could not load subaccounts';
      }
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }

  private field(id: string): string {
    const input = this.renderRoot.querySelector<HTMLInputElement>(`#${id}`);
    return (input?.value ?? '').trim();
  }

  private async run(action: () => Promise<void>) {
    if (!this.accountId || this.busy || this.loading) return;
    this.cache?.invalidate('subaccounts');
    const generation = this.generation;
    this.busy = true;
    this.error = '';
    try {
      await action();
      if (generation !== this.generation) return;
      const rows = await listSubaccounts(this.accountId);
      if (generation === this.generation) this.subaccounts = rows;
    } catch (error) {
      if (generation !== this.generation) return;
      if (isCapabilityOff(error)) {
        this.off = true;
      } else if (isNotFound(error)) {
        // Gone, or never in this account: say so and show the fresh list.
        this.error = 'That subaccount is not in this account.';
        this.editingId = null;
        const rows = await listSubaccounts(this.accountId).catch(() => []);
        if (generation === this.generation) this.subaccounts = rows;
      } else {
        this.error = error instanceof Error ? error.message : 'Request failed';
      }
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private create = () => {
    const name = this.field('new-name');
    const { tags, errors } = parseTags(this.field('new-tags'));
    if (!name) {
      this.error = 'Give the subaccount a name.';
      return;
    }
    if (errors.length) {
      this.error = errors.join('. ');
      return;
    }
    void this.run(async () => {
      const generation = this.generation;
      await createSubaccount(this.accountId, { name, tags });
      if (generation !== this.generation) return;
      this.adding = false;
      this.filter = '';
      for (const id of ['new-name', 'new-tags']) {
        const input = this.renderRoot.querySelector<HTMLInputElement>(`#${id}`);
        if (input) input.value = '';
      }
    });
  };

  private save(sub: Subaccount) {
    const name = this.field(`name-${sub.id}`);
    const { tags, errors } = parseTags(this.field(`tags-${sub.id}`));
    if (!name) {
      this.error = 'A subaccount needs a name.';
      return;
    }
    if (errors.length) {
      this.error = errors.join('. ');
      return;
    }
    void this.run(async () => {
      const generation = this.generation;
      await updateSubaccount(this.accountId, sub.id, { name, tags });
      if (generation === this.generation) this.editingId = null;
    });
  }

  private async open(sub: Subaccount): Promise<void> {
    if (this.expired || this.loading || this.busy) return;
    const generation = this.generation;
    try {
      await switchAccount(sub.id, this.navigate);
    } catch (error) {
      if (generation !== this.generation) return;
      this.error =
        error instanceof Error
          ? error.message
          : 'Could not open the subaccount';
    }
  }

  private async detach(sub: Subaccount) {
    const generation = this.generation;
    const ok = await confirmDialog({
      title: `Detach ${sub.name}?`,
      message:
        'The subaccount becomes a separate account on the Free plan. Its shares and access grants are revoked.',
      confirmLabel: 'Detach',
      variant: 'danger',
    });
    if (ok && generation === this.generation)
      void this.run(() => detachSubaccount(this.accountId, sub.id));
  }

  private async removeSubaccount(sub: Subaccount) {
    const generation = this.generation;
    const ok = await confirmDialog({
      title: `Delete ${sub.name}?`,
      message: 'The subaccount and everything in it are deleted.',
      confirmLabel: 'Delete',
      variant: 'danger',
    });
    if (ok && generation === this.generation)
      void this.run(() => deleteSubaccount(this.accountId, sub.id));
  }

  private renderRow(sub: Subaccount) {
    if (this.editingId === sub.id) {
      return html`<tr data-id=${sub.id}>
        <td>
          <sl-input
            id=${`name-${sub.id}`}
            size="small"
            value=${sub.name}
            label="Name"
          ></sl-input>
        </td>
        <td>
          <sl-input
            id=${`tags-${sub.id}`}
            size="small"
            value=${formatTags(sub.tags)}
            label="Tags"
            help-text="key=value, comma separated"
          ></sl-input>
        </td>
        <td class="actions">
          <sl-button size="small" @click=${() => (this.editingId = null)}
            >Cancel</sl-button
          >
          <sl-button
            size="small"
            variant="primary"
            ?loading=${this.busy}
            @click=${() => this.save(sub)}
            >Save</sl-button
          >
        </td>
      </tr>`;
    }
    return html`<tr data-id=${sub.id}>
      <td>${sub.name}</td>
      <td>
        ${Object.entries(sub.tags ?? {}).map(
          ([key, value]) =>
            html`<sl-badge variant="neutral" pill>${key}=${value}</sl-badge> `
        )}
      </td>
      <td class="actions">
        <sl-button
          size="small"
          data-testid="open-subaccount"
          @click=${() => this.open(sub)}
          >Open</sl-button
        >
        <sl-button size="small" @click=${() => (this.editingId = sub.id)}
          >Edit</sl-button
        >
        <sl-button size="small" @click=${() => this.detach(sub)}
          >Detach</sl-button
        >
        <sl-button
          size="small"
          variant="danger"
          outline
          @click=${() => this.removeSubaccount(sub)}
          >Delete</sl-button
        >
      </td>
    </tr>`;
  }

  private async edit(sub?: Subaccount): Promise<void> {
    if (this.loading || this.busy || this.expired) return;
    this.error = '';
    this.editingId = sub?.id ?? null;
    this.adding = !sub;
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('.create sl-input')?.focus();
  }

  private directory() {
    const term = this.filter.trim().toLowerCase();
    const rows = term
      ? this.subaccounts.filter((sub) =>
          (sub.name + ' ' + formatTags(sub.tags)).toLowerCase().includes(term)
        )
      : this.subaccounts;
    const editing = this.subaccounts.find((sub) => sub.id === this.editingId);
    const disabled = this.loading || this.busy || this.adding || !!editing;
    return html`<section class="directory">
      <div class="settings-controls">
        <input
          type="search"
          placeholder="Search name or tag"
          aria-label="Search sub-accounts"
          .value=${this.filter}
          @input=${(e: Event) => (this.filter = (e.target as HTMLInputElement).value)}
        />
        <sl-button
          class="settings-button"
          variant="primary"
          size="small"
          ?disabled=${disabled}
          @click=${() => this.edit()}
          >Add sub-account</sl-button
        >
      </div>
      ${
        this.adding || editing
          ? html`<div class="create">
              <sl-input
                id=${editing ? 'name-' + editing.id : 'new-name'}
                label="Name"
                .value=${editing?.name ?? ''}
              ></sl-input>
              <sl-input
                id=${editing ? 'tags-' + editing.id : 'new-tags'}
                label="Tags"
                placeholder="key=value, key=value"
                .value=${formatTags(editing?.tags)}
              ></sl-input>
              <sl-button
                class="settings-button"
                ?disabled=${this.busy}
                @click=${() => {
                  this.adding = false;
                  this.editingId = null;
                  this.error = '';
                }}
                >Cancel</sl-button
              >
              <sl-button
                class="settings-button"
                variant="primary"
                ?loading=${this.busy}
                @click=${() => (editing ? this.save(editing) : this.create())}
                >${editing ? 'Save' : 'Create'}</sl-button
              >
            </div>`
          : nothing
      }
      ${this.error ? html`<p class="error" role="alert">${this.error}</p>` : nothing}
      ${this.loading && !this.subaccounts.length ? nothing : html`<p class="settings-meta" role="status">${rows.length} of ${this.subaccounts.length} ${this.subaccounts.length === 1 ? 'sub-account' : 'sub-accounts'}${this.loading ? ' · Checking access' : ''}</p>`}
      ${
        !this.loading && !rows.length
          ? html`<p>
              ${term ? 'No matching sub-accounts.' : 'No sub-accounts yet.'}
            </p>`
          : html`<settings-window
              remember
              label="Sub-accounts"
              .loading=${this.loading && !rows.length}
              .rows=${rows}
              .count=${{ matched: rows.length, total: this.subaccounts.length }}
              .present=${(sub: Subaccount) => ({
                id: sub.id,
                content: html`<details>
                  <summary class="entry">
                    <strong>${sub.name}</strong><span></span
                    ><small>${formatTags(sub.tags) || 'No tags'}</small>
                  </summary>
                  <div class="entry-body actions">
                    <sl-button
                      size="small"
                      data-testid="open-subaccount"
                      ?disabled=${disabled}
                      @click=${() => this.open(sub)}
                      >Open</sl-button
                    >
                    <sl-button
                      size="small"
                      ?disabled=${disabled}
                      @click=${() => this.edit(sub)}
                      >Edit</sl-button
                    >
                    <sl-button
                      size="small"
                      ?disabled=${disabled}
                      @click=${() => this.detach(sub)}
                      >Detach</sl-button
                    >
                    <sl-button
                      size="small"
                      variant="danger"
                      outline
                      ?disabled=${disabled}
                      @click=${() => this.removeSubaccount(sub)}
                      >Delete</sl-button
                    >
                  </div>
                </details>`,
              })}
            ></settings-window>`
      }
      ${
        this.embedded
          ? nothing
          : html`<section class="settings-panel">
              <h2>Sharing from this account</h2>
              <p class="settings-body">
                Owners can open their own sub-account. Only shared resources are
                visible there. Detaching removes shared resources and inherited
                access.
                <a href="/console/people/access">Review grants in People</a>
              </p>
            </section>`
      }
    </section>`;
  }

  private renderBody() {
    if (isNewConsole() && this.failed)
      return html`<p role="alert">${this.error}</p>
        ${this.expired ? nothing : html`<sl-button @click=${this.load}>Retry</sl-button>`}`;
    if (isNewConsole()) return this.directory();
    return html`
      ${
        this.loading
          ? html`<sl-spinner></sl-spinner>`
          : html`
              <div class="create">
                <sl-input id="new-name" size="small" label="Name"></sl-input>
                <sl-input
                  id="new-tags"
                  size="small"
                  label="Tags"
                  placeholder="site=north, env=prod"
                ></sl-input>
                <sl-button
                  size="small"
                  variant="primary"
                  ?loading=${this.busy}
                  @click=${this.create}
                  >Create subaccount</sl-button
                >
              </div>
              ${
                this.error
                  ? html`<p class="error" role="alert">${this.error}</p>`
                  : nothing
              }
              ${
                this.subaccounts.length === 0
                  ? html`<p class="empty-state">No subaccounts yet.</p>`
                  : html`
                      <div class="table-scroll">
                        <table>
                          <thead>
                            <tr>
                              <th>Name</th>
                              <th>Tags</th>
                              <th></th>
                            </tr>
                          </thead>
                          <tbody>
                            ${this.subaccounts.map((sub) => this.renderRow(sub))}
                          </tbody>
                        </table>
                      </div>
                    `
              }
            `
      }
    `;
  }

  render() {
    if (this.embedded) {
      // On the Account page the card is simply absent where it does not
      // apply: no extension, or an account below another one.
      if (this.off || this.nonRoot || this.loading) return nothing;
      return html`<sl-card id="subaccounts" class="subaccounts-card">
        <h2
          slot="header"
          style="margin: 0; font-size: var(--console-text-card-title);"
        >
          Subaccounts
        </h2>
        <p class="hint">
          Accounts below this one. They share your resources only where you
          share them, and never see each other. Give people and teams access
          from the Users and Teams pages, or see every grant on
          <a href=${consoleHref('/console/settings/access-grants')}
            >Access grants</a
          >.
        </p>
        ${this.renderBody()}
      </sl-card>`;
    }
    if (this.off) {
      // A bookmarked link on a server without the extension: say so rather
      // than leave a blank page, and raise no error toast.
      return html`
        <view-header headerText="Subaccounts"></view-header>
        <p class="off-state">
          Subaccounts aren't available on this deployment: the server does not
          have the account hierarchy extension enabled.
          <a href=${HIERARCHY_DOCS_URL} target="_blank" rel="noopener"
            >Learn about subaccounts</a
          >
        </p>
      `;
    }
    return html`
      <view-header
        headerText=${isNewConsole() ? 'Sub-accounts' : 'Subaccounts'}
        description="Accounts below this one. They share your resources only where you share them, and never see each other."
      ></view-header>
      ${this.renderBody()}
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'subaccounts-view': SubaccountsView;
  }
}
