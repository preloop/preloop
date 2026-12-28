import { consoleHref } from '../../../console-route-aliases';
import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import { getUserProfile } from '../../../api';
import { isCapabilityOff } from '../../../capabilities';
import { showToast } from '../../../components/confirm-dialog';
import {
  createRootAccount,
  EmailNotVerifiedError,
  getMemberships,
  lastUsedAccounts,
  switchAccount,
  type Membership,
} from '../../../hierarchy-api';
import {
  groupMemberships,
  isOrphanMembership,
  membershipPath,
  membershipTree,
  type MembershipRow,
} from './membership-order';
import { portableSwitchUrl } from '../../../components/console-launchers';

/** Above this many accounts the menu gets a search box. */
export const SEARCH_THRESHOLD = 8;

/**
 * Header account switcher (capability `multi_account`). Lists the person's
 * memberships grouped by tree, last used first, and switches with a fresh
 * token pair for the chosen account.
 *
 * The last item, "New account…", creates a root account owned by the
 * person and switches to it. It lives here, where accounts live, rather
 * than in the user menu (personal) or Settings > Account (the current
 * account). A person with one account still gets the menu, so the entry is
 * always reachable.
 */
@customElement('account-switcher')
export class AccountSwitcher extends LitElement {
  static styles = css`
    :host {
      display: inline-flex;
      align-items: center;
    }
    sl-menu sl-input {
      margin: var(--sl-spacing-2x-small) var(--sl-spacing-x-small);
    }
    :host([new-frame]) .trigger-name {
      display: inline-block;
      max-width: min(22vw, 150px);
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      vertical-align: bottom;
    }
    :host([new-frame]) sl-menu {
      min-width: 300px;
      max-width: min(420px, calc(100vw - 16px));
    }
    :host([new-frame]) [data-testid='account-trigger']::part(base) {
      color: inherit;
      font-size: 14px;
    }
    :host([new-frame]) sl-menu-item::part(label) {
      font-size: 14px;
    }
    /* The connector lines run through the row edge to edge, so the row owns
       the vertical space instead of the item's padding. */
    :host([new-frame]) sl-menu-item[data-account]::part(base) {
      padding-block: 0;
    }
    :host([new-frame]) .search {
      box-sizing: border-box;
      min-width: 300px;
      max-width: min(420px, calc(100vw - 16px));
      padding: var(--sl-spacing-x-small);
      border: solid var(--sl-panel-border-width) var(--sl-panel-border-color);
      border-bottom: 0;
      border-radius: var(--sl-border-radius-medium)
        var(--sl-border-radius-medium) 0 0;
      background: var(--sl-panel-background-color);
    }
    :host([new-frame]) .search + sl-menu {
      border-top: 0;
      border-radius: 0 0 var(--sl-border-radius-medium)
        var(--sl-border-radius-medium);
    }
    .tree-row {
      display: flex;
      align-items: center;
      min-height: 36px;
    }
    .tree-row .label {
      min-width: 0;
      padding-block: 6px;
      white-space: normal;
      overflow-wrap: anywhere;
    }
    .rail {
      position: relative;
      flex: none;
      align-self: stretch;
      width: 18px;
    }
    .rail::before,
    .rail.branch::after {
      position: absolute;
      left: 6px;
      content: '';
      border-color: var(--console-hairline, var(--sl-color-neutral-300));
      border-style: solid;
      border-width: 0;
    }
    .rail.through::before {
      inset-block: 0;
      border-left-width: 1px;
    }
    .rail.branch:not(.through)::before {
      top: 0;
      height: 50%;
      border-left-width: 1px;
    }
    .rail.branch::after {
      top: 50%;
      width: 8px;
      border-top-width: 1px;
    }
    .tree-row.context .name {
      color: var(--console-meta-color);
    }
    .menu-heading {
      padding: var(--sl-spacing-x-small) var(--sl-spacing-medium);
      font-weight: 600;
    }
    .search .menu-heading {
      padding: var(--sl-spacing-2x-small) var(--sl-spacing-x-small)
        var(--sl-spacing-x-small);
    }
    .kind {
      display: block;
      font-size: var(--sl-font-size-x-small);
      color: var(--console-meta-color);
      white-space: normal;
    }
    .switch-note {
      padding: var(--sl-spacing-2x-small) var(--sl-spacing-medium);
      font-size: var(--sl-font-size-small);
    }
    @media (max-width: 767px), (pointer: coarse) {
      :host([new-frame]) [data-testid='account-trigger']::part(base),
      :host([new-frame]) sl-menu-item::part(base) {
        min-height: 44px;
        min-width: 44px;
        align-items: center;
      }
      .tree-row {
        min-height: 44px;
      }
    }
    @media (max-width: 767px) {
      :host([new-frame]) .trigger-name {
        /* All the room that the icon, Add and the picture leave. */
        max-width: calc(100vw - 222px);
      }
    }
    .dialog-error {
      color: var(--sl-color-danger-700);
      margin: var(--sl-spacing-small) 0 0;
    }
  `;

  @query('sl-dialog.new-account') private newAccountDialog?: HTMLElement & {
    show: () => void;
    hide: () => void;
  };

  @property({ attribute: false }) context: Record<string, unknown> = {};
  /** Where the page goes after a switch; a full load by default. */
  @property({ attribute: false }) navigate?: (url: string) => void;

  @state() private memberships: Membership[] = [];
  @state() private currentId = '';
  @state() private query = '';
  @state() private loaded = false;
  @state() private newAccountName = '';
  @state() private creating = false;
  @state() private createError = '';
  @state() private verificationRequired = false;
  /**
   * The account this dialog already created. A failed switch after a
   * successful create retries only the switch: running the create again
   * would make a second account and leave the first unseen.
   */
  @state() private createdAccountId = '';
  /** The account a switch is under way to, for the confirmation line. */
  @state() private switchingTo = '';

  /** New console frame: headed menu, kind lines, portable landing. */
  private get newFrame(): boolean {
    return this.context?.frame === 'new';
  }

  /** Collection pages a switch in the new frame may keep. */
  private get collections(): ReadonlySet<string> {
    const raw = this.context?.collections;
    return new Set(typeof raw === 'string' && raw ? raw.split('\n') : []);
  }

  /**
   * Where the page goes after a switch. In the new frame an object id,
   * free text or unknown page from the old account never carries over.
   */
  private get go(): ((url: string) => void) | undefined {
    if (!this.newFrame) return this.navigate;
    const navigate =
      this.navigate ?? ((url: string) => window.location.assign(url));
    return (url: string) => {
      // The sign-in challenge sends the person to /login: keep that.
      if (!url.startsWith('/console')) return navigate(url);
      navigate(portableSwitchUrl(url, this.collections));
    };
  }

  protected updated(): void {
    this.toggleAttribute('new-frame', this.newFrame);
  }

  private openMenu = (): void => {
    this.renderRoot
      .querySelector<HTMLElement>('[data-testid="account-trigger"]')
      ?.click();
  };

  disconnectedCallback(): void {
    window.removeEventListener('open-account-switcher', this.openMenu);
    super.disconnectedCallback();
  }

  connectedCallback() {
    window.addEventListener('open-account-switcher', this.openMenu);
    super.connectedCallback();
    const { memberships, accountId } = this.context;
    if (
      this.newFrame &&
      Array.isArray(memberships) &&
      typeof accountId === 'string' &&
      memberships.some((m) => m.account_id === accountId)
    ) {
      this.memberships = memberships;
      this.currentId = accountId;
      this.loaded = true;
      return;
    }
    void this.load();
  }

  private async load() {
    try {
      const [memberships, profile] = await Promise.all([
        getMemberships(),
        getUserProfile(),
      ]);
      this.memberships = memberships;
      this.currentId = profile.account_id;
      this.loaded = true;
    } catch (error) {
      if (isCapabilityOff(error)) {
        this.dispatchEvent(
          new CustomEvent('capability-off', { bubbles: true })
        );
      }
      // Anything else: the header simply shows no switcher.
      this.memberships = [];
      this.loaded = true;
    }
  }

  private async pick(accountId: string) {
    if (accountId === this.currentId) return;
    const target = this.memberships.find((m) => m.account_id === accountId);
    this.switchingTo = target ? membershipPath(target, this.memberships) : '';
    try {
      await switchAccount(accountId, this.go);
    } catch (error) {
      if (isCapabilityOff(error)) {
        this.dispatchEvent(
          new CustomEvent('capability-off', { bubbles: true })
        );
        return;
      }
      showToast(
        error instanceof Error ? error.message : 'Could not switch account',
        'danger'
      );
    } finally {
      this.switchingTo = '';
    }
  }

  private openNewAccount = () => {
    this.newAccountName = '';
    this.createError = '';
    this.verificationRequired = false;
    this.createdAccountId = '';
    this.newAccountDialog?.show();
  };

  private createAccount = async (event?: Event) => {
    event?.preventDefault();
    const name = this.newAccountName.trim();
    if (!name && !this.createdAccountId) {
      this.createError = 'Give the account a name.';
      return;
    }
    this.creating = true;
    this.createError = '';
    this.verificationRequired = false;
    try {
      if (!this.createdAccountId) {
        const created = await createRootAccount(name);
        this.createdAccountId = created.account.id;
        // Listed right away, so the account is reachable from the menu even
        // if the switch below fails and the dialog is closed.
        this.memberships = [...this.memberships, created.membership];
      }
      // The person owns the new account now; sign in to it the same way a
      // pick from the list does.
      await switchAccount(this.createdAccountId, this.go);
      this.newAccountDialog?.hide();
    } catch (error) {
      this.verificationRequired =
        !this.createdAccountId && error instanceof EmailNotVerifiedError;
      this.createError = this.createdAccountId
        ? `The account was created, but switching to it failed: ${
            error instanceof Error ? error.message : 'unknown error'
          }. Try again, or pick it from the menu.`
        : isCapabilityOff(error)
          ? 'This server cannot create accounts from the console yet.'
          : error instanceof Error
            ? error.message
            : 'Could not create the account';
    } finally {
      this.creating = false;
    }
  };

  private renderNewAccountDialog() {
    return html`<sl-dialog
      class="new-account"
      label="New account"
      @sl-initial-focus=${(e: Event) => {
        e.preventDefault();
        this.renderRoot
          .querySelector<HTMLElement>('[data-testid="new-account-name"]')
          ?.focus();
      }}
    >
      <form @submit=${this.createAccount}>
        <sl-input
          data-testid="new-account-name"
          label="Account name"
          required
          ?disabled=${!!this.createdAccountId}
          maxlength="255"
          .value=${this.newAccountName}
          @sl-input=${(e: Event) =>
            (this.newAccountName = (e.target as HTMLInputElement).value)}
          help-text="A separate account with its own members and resources. You will be its owner."
        ></sl-input>
        ${
          this.newFrame
            ? html`<p class="kind" data-testid="new-account-allows">
                You will be the Admin and owner. No servers or sign-ins carry
                over.
              </p>`
            : nothing
        }
        ${
          this.createError
            ? html`<p class="dialog-error" role="alert">${this.createError}</p>
                ${
                  this.verificationRequired
                    ? html`<p>
                        <a href=${consoleHref('/console/settings/profile')}
                          >Check email verification or resend the email in
                          Profile settings</a
                        >
                      </p>`
                    : nothing
                }`
            : nothing
        }
      </form>
      <sl-button slot="footer" @click=${() => this.newAccountDialog?.hide()}
        >Cancel</sl-button
      >
      <sl-button
        slot="footer"
        variant="primary"
        data-testid="create-account"
        ?loading=${this.creating}
        @click=${() => this.createAccount()}
        >${this.createdAccountId ? 'Switch to it' : 'Create account'}</sl-button
      >
    </sl-dialog>`;
  }

  private matchesSearch(m: Membership): boolean {
    const q = this.query.trim().toLowerCase();
    return (
      !q ||
      m.account_name.toLowerCase().includes(q) ||
      (this.newFrame &&
        membershipPath(m, this.memberships).toLowerCase().includes(q)) ||
      (m.slug ?? '').toLowerCase().includes(q)
    );
  }

  private item(m: Membership, depth: number) {
    return html`<sl-menu-item
      class=${depth > 0 ? 'child' : 'root'}
      style=${depth > 0 ? `padding-left: ${depth * 1.25}rem` : ''}
      data-account=${m.account_id}
      type="checkbox"
      ?checked=${m.account_id === this.currentId}
      @click=${() => this.pick(m.account_id)}
      >${m.account_name}</sl-menu-item
    >`;
  }

  /**
   * One account of the tree. The place in the tree is drawn, so the visible
   * text is only the name; the full path is the accessible name and tooltip.
   */
  private treeItem({ membership: m, rails, matches }: MembershipRow) {
    const orphan = isOrphanMembership(m, this.memberships);
    const path =
      membershipPath(m, this.memberships) + (orphan ? ', sub-account' : '');
    return html`<sl-menu-item
      data-account=${m.account_id}
      type="checkbox"
      aria-label=${path}
      title=${path}
      ?checked=${m.account_id === this.currentId}
      @click=${() => this.pick(m.account_id)}
      ><span class="tree-row ${matches ? '' : 'context'}"
        >${rails.map(
          (through, level) =>
            html`<span
              class="rail ${through ? 'through' : ''} ${
                level === rails.length - 1 ? 'branch' : ''
              }"
              aria-hidden="true"
            ></span>`
        )}<span class="label"
          ><span class="name">${m.account_name}</span>${
            orphan ? html`<span class="kind">Sub-account</span>` : nothing
          }</span
        ></span
      ></sl-menu-item
    >`;
  }

  /** From the search box, Down enters the list and Escape closes the menu. */
  private searchKey(event: KeyboardEvent): void {
    if (event.key === 'Escape' || event.key === 'Tab') return;
    event.stopPropagation();
    if (event.key !== 'ArrowDown') return;
    event.preventDefault();
    const menu = this.renderRoot.querySelector('sl-menu');
    const first = menu?.getAllItems()[0];
    if (!menu || !first) return;
    menu.setCurrentItem(first);
    first.focus();
  }

  /** The new frame's Account and scope menu. */
  private renderNewFrame() {
    const current = this.memberships.find(
      (m) => m.account_id === this.currentId
    );
    const name = current?.account_name ?? 'Account';
    const path = current ? membershipPath(current, this.memberships) : name;
    const shown = membershipTree(this.memberships, lastUsedAccounts(), (m) =>
      this.matchesSearch(m)
    );
    const heading = html`<div class="menu-heading" role="presentation">
      Account and scope
    </div>`;
    const searchable = this.memberships.length > SEARCH_THRESHOLD;
    return html`<sl-dropdown
        distance="8"
        placement="bottom-start"
        @sl-after-hide=${() => (this.query = '')}
      >
        <sl-button
          slot="trigger"
          size="small"
          variant="text"
          caret
          data-testid="account-trigger"
          aria-label=${`Account and scope: ${path}`}
          title=${path}
        >
          <sl-icon slot="prefix" name="building" aria-hidden="true"></sl-icon>
          <span class="trigger-name">${name}</span>
        </sl-button>
        ${
          searchable
            ? html`<div class="search">
                ${heading}
                <sl-input
                  aria-label="Find an account"
                  size="small"
                  placeholder="Find an account"
                  data-testid="account-search"
                  clearable
                  .value=${this.query}
                  @keydown=${this.searchKey}
                  @sl-input=${(e: Event) =>
                    (this.query = (e.target as HTMLInputElement).value)}
                ></sl-input>
              </div>`
            : nothing
        }
        <sl-menu aria-label="Account and scope">
          ${searchable ? nothing : heading}
          ${shown.map((row) => this.treeItem(row))}
          ${
            this.query.trim() && shown.length === 0
              ? html`<div class="switch-note" role="status">
                  No account matches. Clear the words to see all.
                </div>`
              : nothing
          }
          ${
            this.switchingTo
              ? html`<div class="switch-note" role="status">
                  You’ll work in ${this.switchingTo}.
                </div>`
              : nothing
          }
          <sl-divider></sl-divider>
          <sl-menu-item
            class="new-account"
            data-testid="new-account"
            @click=${this.openNewAccount}
          >
            <sl-icon slot="prefix" name="plus-lg"></sl-icon>
            New account
          </sl-menu-item>
        </sl-menu>
      </sl-dropdown>
      ${this.renderNewAccountDialog()}`;
  }

  render() {
    if (!this.loaded || this.memberships.length === 0) return nothing;
    if (this.newFrame) return this.renderNewFrame();
    const current = this.memberships.find(
      (m) => m.account_id === this.currentId
    );
    const label = current?.account_name ?? 'Account';
    const groups = groupMemberships(this.memberships, lastUsedAccounts());
    return html`<sl-dropdown distance="8" placement="bottom-end">
        <sl-button
          slot="trigger"
          size="small"
          caret
          data-testid="account-trigger"
          >${label}</sl-button
        >
        <sl-menu>
          ${
            this.memberships.length > SEARCH_THRESHOLD
              ? html`<sl-input
                  aria-label="Find an account"
                  size="small"
                  placeholder="Find an account"
                  data-testid="account-search"
                  clearable
                  @sl-input=${(e: Event) =>
                    (this.query = (e.target as HTMLInputElement).value)}
                ></sl-input>`
              : nothing
          }
          ${groups.map((group) => {
            const children = group.children.filter((m) =>
              this.matchesSearch(m)
            );
            const showRoot =
              this.matchesSearch(group.root) || children.length > 0;
            return showRoot
              ? html`${this.item(group.root, 0)}
                ${children.map((m) =>
                  this.item(m, group.depth.get(m.account_id) ?? 1)
                )}`
              : nothing;
          })}
          <sl-divider></sl-divider>
          <sl-menu-item
            class="new-account"
            data-testid="new-account"
            @click=${this.openNewAccount}
          >
            <sl-icon slot="prefix" name="plus-lg"></sl-icon>
            New account…
          </sl-menu-item>
        </sl-menu>
      </sl-dropdown>
      ${this.renderNewAccountDialog()}`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'account-switcher': AccountSwitcher;
  }
}
