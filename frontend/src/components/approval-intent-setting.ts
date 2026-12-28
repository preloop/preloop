import { selectArrowStyles } from '../styles/page-frame';
import { LitElement, css, html, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { live } from 'lit/directives/live.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import {
  getAccountGovernanceDefaults,
  onApiCachesInvalidated,
  onUserProfileRead,
  type UserProfile,
  updateAccountGovernanceDefaults,
} from '../api';
import { currentConsoleSession, type ConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import type { AccountGovernanceDefaults } from '../types';

type Mode = NonNullable<AccountGovernanceDefaults['justification_mode']>;

const LABELS: Record<Mode, string> = {
  off: 'Off',
  optional: 'Optional',
  required: 'Required',
};

export type IntentViewer = Pick<
  UserProfile,
  'id' | 'account_id' | 'person_id' | 'permissions'
>;

/** Legacy profiles may omit grants only when RBAC is known to be off. */
export function approvalIntentViewer(
  profile: (IntentViewer & { enroll_only?: boolean }) | null,
  rbac: unknown
): IntentViewer | null {
  if (!profile || profile.enroll_only) return null;
  const { id, account_id, person_id, permissions } = profile;
  const viewer = { id, account_id, person_id, permissions };
  if (permissions === undefined && rbac === false) viewer.permissions = null;
  if (permissions === null && rbac === true) viewer.permissions = [];
  return viewer;
}

function sameReader(a: IntentViewer, b: IntentViewer): boolean {
  return (
    a.id === b.id &&
    a.account_id === b.account_id &&
    (a.person_id ?? a.id) === (b.person_id ?? b.id)
  );
}

function allows(
  grants: IntentViewer['permissions'],
  permission: string
): boolean {
  return (
    grants === null ||
    (Array.isArray(grants) &&
      grants.every((p) => typeof p === 'string' && p.trim()) &&
      hasPermission(grants, permission))
  );
}

/** This setting belongs to the account, independent of the surrounding draft. */
@customElement('approval-intent-setting')
export class ApprovalIntentSetting extends LitElement {
  @property({ attribute: false }) session: ConsoleSession | null =
    currentConsoleSession();
  // Session-only hosts omit viewer. An editor awaiting its own read passes null.
  @property({ attribute: false }) viewer?: IntentViewer | null;
  @state() private mode?: Mode;
  @state() private saving = false;
  @state() private message = '';
  private revision = 0;
  // Losing a source of authority cannot turn the remaining one into a grant.
  private framed = false;
  private requiresList = false;
  private needsViewer = false;
  @state() private withdrawn = false;
  private stop?: () => void;

  private can(permission: string): boolean {
    const { session, viewer } = this;
    if (
      !this.isConnected ||
      this.withdrawn ||
      (this.framed && !session) ||
      (this.needsViewer && viewer === undefined) ||
      viewer === null ||
      (this.requiresList &&
        (viewer ? viewer.permissions : session?.permissions) == null)
    )
      return false;
    if (
      session &&
      (session.cache.disposed || !allows(session.permissions, permission))
    )
      return false;
    if (viewer === undefined) return !!session;
    const scope = session?.cache.scope;
    return (
      typeof viewer.id === 'string' &&
      !!viewer.id.trim() &&
      typeof viewer.account_id === 'string' &&
      !!viewer.account_id.trim() &&
      (!scope ||
        (scope.account === viewer.account_id &&
          scope.effectivePerson === viewer.id &&
          scope.person === (viewer.person_id ?? viewer.id))) &&
      allows(viewer.permissions, permission)
    );
  }

  connectedCallback(): void {
    super.connectedCallback();
    if (this.hasUpdated) this.watchSession();
  }

  protected willUpdate(changes: PropertyValues<this>): void {
    const previous = changes.get('viewer');
    const frame = changes.get('session');
    if (
      this.session &&
      changes.has('session') &&
      frame?.cache !== this.session.cache
    )
      this.requiresList = false;
    if (
      !this.hasUpdated ||
      (changes.has('session') &&
        (frame?.cache !== this.session?.cache ||
          frame?.permissions !== this.session?.permissions)) ||
      (changes.has('viewer') &&
        (!previous ||
          !this.viewer ||
          !sameReader(previous, this.viewer) ||
          previous.permissions !== this.viewer.permissions))
    )
      this.watchSession();
  }

  private watchSession(): void {
    this.stop?.();
    this.reset();
    const cache = this.session?.cache;
    this.framed ||= !!cache;
    this.requiresList ||=
      Array.isArray(this.viewer?.permissions) ||
      Array.isArray(this.session?.permissions);
    this.needsViewer ||= this.viewer !== undefined;
    this.withdrawn = false;
    const dispose = cache?.onDispose(() => this.reset());
    const withdraw = () => {
      this.withdrawn = true;
      this.reset();
    };
    const stopReset = onApiCachesInvalidated((reason) => {
      if (reason !== 'refresh') withdraw();
    });
    // With no preference cache, follow accepted reads for this member only.
    const observe =
      !cache && this.viewer
        ? onUserProfileRead((profile) => {
            const current = this.viewer;
            if (!current || this.withdrawn) return;
            if (!sameReader(current, profile) || profile.enroll_only) {
              withdraw();
              return;
            }
            this.viewer = approvalIntentViewer(profile, undefined);
          })
        : undefined;
    this.stop = () => {
      dispose?.();
      stopReset();
      observe?.();
    };
    if (this.can('view_policies')) void this.load();
  }

  disconnectedCallback(): void {
    this.stop?.();
    this.reset();
    super.disconnectedCallback();
  }

  private reset(): void {
    ++this.revision;
    this.mode = undefined;
    this.chosen = undefined;
    this.saving = false;
    this.message = '';
  }

  private async load(): Promise<void> {
    if (!this.can('view_policies')) return;
    const revision = ++this.revision;
    this.mode = undefined;
    this.message = '';
    try {
      const { defaults } = await getAccountGovernanceDefaults();
      if (revision === this.revision && this.can('view_policies'))
        this.mode = defaults.justification_mode ?? 'off';
    } catch {
      if (revision === this.revision)
        this.message =
          'Ask agents why is unavailable. Check your rule permissions.';
    }
  }

  /** In a form of plain selects it is one too, not a second kind of control. */
  @property({ type: Boolean }) plain = false;
  /** Chosen here, not saved: the whole account changes only on a press. */
  @state() private chosen?: Mode;

  private choose(event: Event): void {
    const field = event.currentTarget as HTMLSelectElement;
    const mode = field.value as Mode;
    if (
      this.saving ||
      !this.mode ||
      !this.can('view_policies') ||
      !this.can('manage_policies') ||
      !['off', 'optional', 'required'].includes(mode)
    ) {
      if (this.mode) field.value = this.mode;
      return;
    }
    this.chosen = mode === this.mode ? undefined : mode;
    this.message = '';
  }

  private async keep(): Promise<void> {
    this.chosen = undefined;
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('sl-select, select')?.focus();
  }

  private async save(): Promise<void> {
    const mode = this.chosen;
    if (
      this.saving ||
      !mode ||
      !this.mode ||
      !this.can('view_policies') ||
      !this.can('manage_policies')
    )
      return;
    const revision = this.revision;
    this.saving = true;
    this.message = 'Saving account default…';
    this.dispatchEvent(
      new CustomEvent('setting-pending', { bubbles: true, detail: true })
    );
    try {
      const { defaults } = await updateAccountGovernanceDefaults({
        justification_mode: mode,
      });
      if (revision !== this.revision) return;
      if (defaults.justification_mode !== mode)
        throw new Error('Unconfirmed change');
      this.mode = mode;
      this.chosen = undefined;
      this.session?.cache.invalidate('tool.defaults', 'native.defaults');
      this.message = 'Account default saved.';
    } catch {
      if (revision !== this.revision) return;
      this.chosen = undefined;
      this.message =
        'Could not save the account default. Check your rule permissions.';
    } finally {
      if (revision === this.revision) {
        this.saving = false;
        this.dispatchEvent(
          new CustomEvent('setting-pending', { bubbles: true, detail: false })
        );
      }
    }
  }

  render(): unknown {
    if (this.withdrawn || this.session?.cache.disposed) return nothing;
    if (this.viewer === null)
      return html`<sl-skeleton
        effect="none"
        aria-label="Checking rule permissions"
      ></sl-skeleton>`;
    if (!this.can('view_policies')) return nothing;
    const editable = this.can('manage_policies');
    const guidance = !editable
      ? 'Account default. You need permission to manage rules to change it.'
      : 'Applies to the whole account, not only to this rule. Nothing is saved until you confirm it.';
    const help =
      guidance +
      (this.session?.enabled
        ? ' Per-tool settings override this default for MCP approvals.'
        : ' Per-tool choices take precedence.');
    return html`${
        this.mode
          ? this.plain
            ? html`<label
                >Ask agents why<select
                  .value=${live(this.chosen ?? this.mode)}
                  ?disabled=${this.saving || !editable}
                  @change=${this.choose}
                >
                  ${Object.entries(LABELS).map(([id, label]) => html`<option value=${id} ?selected=${id === (this.chosen ?? this.mode)}>${label}</option>`)}</select
                ><small>${help}</small></label
              >`
            : html`<sl-select
                label="Ask agents why"
                hoist
                .value=${this.chosen ?? this.mode}
                ?disabled=${this.saving || !editable}
                @sl-change=${this.choose}
                help-text=${help}
              >
                <sl-option value="off">Off</sl-option>
                <sl-option value="optional">Optional</sl-option>
                <sl-option value="required">Required</sl-option>
              </sl-select>`
          : !this.message
            ? html`<sl-skeleton
                effect="none"
                aria-label="Loading account default"
              ></sl-skeleton>`
            : nothing
      }
      ${
        this.chosen
          ? html`<div class="confirm" role="group" aria-label="Account change">
              <span
                >Change “Ask agents why” from ${LABELS[this.mode!]} to
                ${LABELS[this.chosen]} for every rule in this account?</span
              >
              <sl-button
                size="small"
                data-confirm
                ?loading=${this.saving}
                @click=${this.save}
                >Change for the account</sl-button
              >
              <sl-button
                size="small"
                ?disabled=${this.saving}
                @click=${this.keep}
                >Keep ${LABELS[this.mode!]}</sl-button
              >
            </div>`
          : nothing
      }
      <span role="status">${this.message}</span>
      ${!this.mode && this.message && this.session?.enabled ? html`<sl-button size="small" @click=${this.load}>Retry</sl-button>` : nothing}`;
  }
  static styles = css`
    :host {
      display: block;
      margin-block: var(--sl-spacing-medium);
      font-size: var(--console-text-body);
    }
    label {
      display: grid;
      gap: var(--sl-spacing-x-small);
      font-weight: 500;
    }
    label small {
      color: var(--console-meta-color);
      font-size: var(--console-text-meta);
      font-weight: 400;
    }
    select {
      width: 100%;
      min-height: var(--target, 32px);
      padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
      border: 1px solid var(--sl-input-border-color);
      border-radius: var(--sl-border-radius-medium);
      background: var(--console-surface);
      color: inherit;
      font: inherit;
      ${selectArrowStyles}
    }
    .confirm {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: var(--sl-spacing-x-small);
      margin-top: var(--sl-spacing-x-small);
    }
    .confirm span {
      flex: 1 1 16rem;
    }
    span,
    sl-select::part(form-control-help-text) {
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
    }
    @media (pointer: coarse), (max-width: 767px) {
      sl-select::part(combobox),
      sl-button::part(base) {
        min-height: 44px;
      }
    }
  `;
}
