import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import consoleStyles from '../styles/console-styles.css?inline';
import { getUserProfile, hasPermission } from '../api';
import { formatCurrencyAmount } from '../utils/money';
import {
  deleteOutcomeDefinition,
  listOutcomeDefinitions,
  updateOutcomeDefinition,
  type OutcomeDefinition,
  type OutcomeDefinitionList,
} from '../outcomes-api';
import { confirmDialog, showToast } from './confirm-dialog';
import './resource-actions';
import type { ResourceAction } from './resource-actions';
import './outcome-definition-dialog';

/** How long to wait before reading a backfill that is still counting. */
const BACKFILL_RECHECK_MS = 3000;
const BACKFILL_RECHECKS = 5;

/** The History cell: what the 30-day backfill found. */
export function historyLabel(definition: OutcomeDefinition): string {
  const { status, count, window_days: days } = definition.backfill;
  switch (status) {
    case 'complete':
      return `${days}d · ${(count ?? 0).toLocaleString()} counted`;
    case 'truncated':
      return `${days}d · ${(count ?? 0).toLocaleString()}+ counted`;
    case 'not_available':
      return 'Not available for argument filters';
    case 'failed':
      return 'Failed';
    default:
      return 'Counting…';
  }
}

/** The Matcher cell: what the definition counts, in one phrase. */
export function matcherLabel(definition: OutcomeDefinition): string {
  const matcher = definition.matcher;
  if (matcher.type === 'tool_call') {
    const filters = Object.keys(matcher.argument_filters).length;
    return [
      `Tool call · ${matcher.tool_name}`,
      matcher.server_name ? `on ${matcher.server_name}` : null,
      filters ? `${filters} filter${filters === 1 ? '' : 's'}` : null,
    ]
      .filter(Boolean)
      .join(' ');
  }
  if (matcher.type === 'flow_result') {
    return `Flow run · ${matcher.statuses
      .map((s) => s.charAt(0) + s.slice(1).toLowerCase())
      .join(', ')}`;
  }
  return `Reported · ${matcher.reported_type}`;
}

/**
 * Settings > Account > Outcomes: what counts as delivered work.
 *
 * The four built-in kinds come first, read only. Below them, the account's
 * own definitions: name (opens the dialog), matcher, unit, value, how much
 * history the backfill counted, and an enabled switch, with Edit and Delete
 * in the kebab. Every write control needs `manage_budgets`, the permission
 * the API checks; without it they are drawn disabled.
 */
@customElement('outcome-definition-settings')
export class OutcomeDefinitionSettings extends LitElement {
  @state() private list: OutcomeDefinitionList | null = null;
  @state() private canManage = false;
  @state() private failed = false;
  /** The definition the dialog edits; `undefined` keeps the dialog closed. */
  @state() private editing: OutcomeDefinition | null | undefined = undefined;

  private recheckTimer: ReturnType<typeof setTimeout> | null = null;
  private rechecks = 0;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        margin-bottom: 2rem;
      }
      sl-card {
        display: block;
        width: 100%;
      }
      .head {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-medium);
      }
      h2 {
        margin: 0;
        font-size: var(--console-text-card-title, 15px);
        font-weight: 600;
      }
      p {
        margin: 0 0 var(--sl-spacing-small);
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .table-wrap {
        overflow-x: auto;
      }
      .styled-table {
        font-size: var(--console-text-body);
      }
      .styled-table td.actions,
      .styled-table th.actions {
        width: 72px;
        padding-left: 8px;
        padding-right: 8px;
        overflow: visible;
      }
      resource-actions::part(container) {
        overflow: visible;
      }
      .name-button {
        background: none;
        border: none;
        padding: 0;
        font: inherit;
        color: var(--console-link-color, var(--sl-color-primary-600));
        cursor: pointer;
        text-align: left;
      }
      .name-button[disabled] {
        color: inherit;
        cursor: default;
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      /* On a phone a row folds: name, switch and kebab on one line, the
         matcher and the figures in meta text under it. */
      @media (max-width: 640px) {
        .styled-table thead {
          display: none;
        }
        .styled-table tbody tr {
          display: flex;
          flex-wrap: wrap;
          align-items: center;
          gap: 0 var(--sl-spacing-x-small);
          padding: var(--sl-spacing-small) 0;
          border-bottom: 1px solid var(--console-hairline);
        }
        .styled-table tbody td {
          border: none;
          padding: 0;
          text-align: left;
        }
        .styled-table td.name {
          flex: 1 1 auto;
          font-weight: 600;
        }
        .styled-table td.figure {
          order: 3;
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
        }
        .styled-table td.matcher {
          order: 2;
          flex-basis: 100%;
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
        }
        .styled-table td.figure.empty {
          display: none;
        }
        .styled-table td.figure:not(.empty) ~ td.figure:not(.empty)::before {
          content: '· ';
        }
        .styled-table td.actions {
          width: auto;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    if (this.recheckTimer) clearTimeout(this.recheckTimer);
  }

  private async load(): Promise<void> {
    const [profile, list] = await Promise.allSettled([
      getUserProfile(),
      listOutcomeDefinitions(),
    ]);
    this.canManage =
      profile.status === 'fulfilled' &&
      hasPermission(profile.value?.permissions, 'manage_budgets');
    if (list.status === 'fulfilled') {
      this.list = list.value;
      this.failed = false;
      this.scheduleRecheck();
    } else {
      this.failed = true;
    }
  }

  private async reload(): Promise<void> {
    try {
      this.list = await listOutcomeDefinitions();
      this.scheduleRecheck();
    } catch {
      this.failed = true;
    }
  }

  /** A backfill runs after the save returns; read it again a few times. */
  private scheduleRecheck(): void {
    if (this.recheckTimer) clearTimeout(this.recheckTimer);
    const counting = this.list?.items.some(
      (item) => item.backfill.status === 'pending'
    );
    if (!counting || this.rechecks >= BACKFILL_RECHECKS) {
      this.rechecks = 0;
      return;
    }
    this.rechecks += 1;
    this.recheckTimer = setTimeout(
      () => void this.reload(),
      BACKFILL_RECHECK_MS
    );
  }

  private async setEnabled(
    definition: OutcomeDefinition,
    enabled: boolean
  ): Promise<void> {
    try {
      await updateOutcomeDefinition(definition.id, { is_enabled: enabled });
      await this.reload();
    } catch (err) {
      showToast(err instanceof Error ? err.message : String(err), 'danger');
      // The switch already moved; put it back where the server left it.
      await this.reload();
      const control = this.renderRoot.querySelector<HTMLInputElement>(
        `tr[data-definition="${definition.id}"] sl-switch`
      );
      if (control) control.checked = definition.is_enabled;
    }
  }

  private async deleteDefinition(definition: OutcomeDefinition): Promise<void> {
    const confirmed = await confirmDialog({
      title: `Delete ${definition.name}?`,
      message: 'Its counted outcomes are deleted with it.',
      detail: 'The Delivery card stops counting it at once.',
      confirmLabel: 'Delete',
      variant: 'danger',
    });
    if (!confirmed) return;
    try {
      await deleteOutcomeDefinition(definition.id);
      showToast(`Deleted ${definition.name}`, 'success');
      await this.reload();
    } catch (err) {
      showToast(err instanceof Error ? err.message : String(err), 'danger');
    }
  }

  private actions(definition: OutcomeDefinition): ResourceAction[] {
    return [
      {
        id: 'edit',
        label: 'Edit',
        icon: 'pencil',
        disabled: !this.canManage,
        onClick: () => (this.editing = definition),
      },
      {
        id: 'delete',
        label: 'Delete',
        icon: 'trash',
        variant: 'danger',
        outline: true,
        separated: true,
        disabled: !this.canManage,
        onClick: () => void this.deleteDefinition(definition),
      },
    ];
  }

  private value(definition: OutcomeDefinition): string {
    if (!definition.value) return '—';
    return formatCurrencyAmount(
      Number(definition.value.amount),
      definition.value.currency
    );
  }

  private renderBuiltin(list: OutcomeDefinitionList) {
    return list.builtin.map(
      (kind) =>
        html`<tr data-builtin=${kind.kind}>
          <td class="name">${kind.label}</td>
          <td class="matcher">Built-in</td>
          <td class="meta figure empty">—</td>
          <td class="meta figure empty">—</td>
          <td class="meta figure">Always counted</td>
          <td class="enabled">On</td>
          <td class="actions"></td>
        </tr>`
    );
  }

  private renderDefinition(definition: OutcomeDefinition) {
    return html`<tr data-definition=${definition.id}>
      <td class="name">
        <button
          type="button"
          class="name-button"
          ?disabled=${!this.canManage}
          @click=${() => (this.editing = definition)}
        >
          ${definition.name}
        </button>
      </td>
      <td class="matcher">${matcherLabel(definition)}</td>
      <td class="figure">${definition.unit_label}</td>
      <td class="figure ${definition.value ? '' : 'empty'}">
        ${this.value(definition)}
      </td>
      <td class="meta figure">${historyLabel(definition)}</td>
      <td class="enabled">
        <sl-switch
          size="small"
          aria-label=${`Count ${definition.name}`}
          ?checked=${definition.is_enabled}
          ?disabled=${!this.canManage}
          @sl-change=${(e: Event) =>
            void this.setEnabled(
              definition,
              (e.target as HTMLInputElement).checked
            )}
        ></sl-switch>
      </td>
      <td class="actions">
        <resource-actions
          .actions=${this.actions(definition)}
          menu-only
        ></resource-actions>
      </td>
    </tr>`;
  }

  private renderDialog() {
    if (this.editing === undefined) return nothing;
    return html`<outcome-definition-dialog
      .definition=${this.editing}
      open
      @outcome-definition-saved=${() => void this.reload()}
      @outcome-definition-closed=${() => (this.editing = undefined)}
    ></outcome-definition-dialog>`;
  }

  render() {
    const list = this.list;
    return html`<sl-card class="outcomes-card">
      <div slot="header" class="head">
        <h2 id="outcomes-title">Outcomes</h2>
        <sl-button
          size="small"
          data-testid="add-outcome"
          ?disabled=${!this.canManage || !list}
          @click=${() => (this.editing = null)}
          >Add outcome</sl-button
        >
      </div>
      <p>
        What counts as delivered work on the Overview, next to the built-in
        kinds.${
          this.canManage
            ? ''
            : ' People who can manage budgets can change these.'
        }
      </p>
      ${
        this.failed && !list
          ? html`<div class="meta" role="alert">Outcomes are unavailable.</div>`
          : list
            ? html`<div class="table-wrap">
                <table class="styled-table" aria-labelledby="outcomes-title">
                  <thead>
                    <tr>
                      <th>Name</th>
                      <th>Matcher</th>
                      <th>Unit</th>
                      <th>Value</th>
                      <th>History</th>
                      <th>Enabled</th>
                      <th class="actions" aria-label="Actions"></th>
                    </tr>
                  </thead>
                  <tbody>
                    ${this.renderBuiltin(list)}
                    ${list.items.map((item) => this.renderDefinition(item))}
                  </tbody>
                </table>
              </div>`
            : html`<div class="meta">Loading…</div>`
      }
      ${this.renderDialog()}
    </sl-card>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'outcome-definition-settings': OutcomeDefinitionSettings;
  }
}
