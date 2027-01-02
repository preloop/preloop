import { LitElement, css, html, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import {
  checkInventory,
  previewInventoryRisk,
  type InventoryIdentity,
  type InventoryPlan,
  type RiskEntry,
} from '../extension-risk-api';
import { agentKindLabel } from '../utils/agent-kinds';
import { checkLine, costWords } from '../utils/extension-risk';
import { nounOf } from '../utils/extension-step';
import { visibleText } from '../utils/visible-text';
import './extension-risk-result';

import { readAdvice, skillOrigin } from '../utils/extension-read';

const groups = [
  'High risk',
  'Look closer',
  'Partly checked',
  'Not checked',
  'Checking',
  'No risk found',
  'Preloop’s own hooks',
];
function rank(entry: RiskEntry): number {
  const c = entry.check;
  if (c.own) return 6;
  if (c.status === 'waiting' || c.status === 'running') return 4;
  if (c.status !== 'done') return 3;
  if (c.risk === 'high') return 0;
  if (c.risk === 'look') return 1;
  return c.clear ? 5 : c.coverage === 'none' ? 3 : 2;
}
const version = (e: RiskEntry): string =>
  JSON.stringify([
    e.agent_kind,
    e.extension_kind,
    e.extension_id,
    e.content_hash,
    e.baseline_hash,
  ]);

/** An explicit preview, independent of review decisions and inventory pagination. */
@customElement('inventory-risk-check')
export class InventoryRiskCheck extends LitElement {
  @property({ attribute: false }) selected:
    ReadonlySet<string> | ReadonlyMap<string, unknown> = new Set();
  @property({ attribute: false }) selection: InventoryIdentity[] = [];
  @property({ attribute: false }) preview = previewInventoryRisk;
  @property({ attribute: false }) start = checkInventory;
  @state() private plan?: InventoryPlan;
  @state() private model = '';
  @state() private busy = false;
  @state() private error = '';
  @state() private filter = -1;
  @state() private expanded = '';
  private generation = 0;
  private timer?: number;

  static styles = css`
    :host {
      display: block;
      min-width: 0;
      margin-block: var(--sl-spacing-medium);
      font-size: var(--console-text-body);
      overflow-wrap: anywhere;
    }
    .bar,
    .filters {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-small);
      flex-wrap: wrap;
    }
    section {
      border-block: 1px solid var(--console-hairline);
      padding-block: var(--sl-spacing-medium);
      margin-top: var(--sl-spacing-small);
    }
    select,
    button {
      font: inherit;
      color: inherit;
      cursor: pointer;
      background: transparent;
      border: 0;
    }
    select {
      display: block;
      border: 1px solid var(--sl-color-neutral-400);
      border-radius: var(--sl-border-radius-medium);
      padding: 8px;
      max-width: 100%;
      background: var(--console-surface);
    }
    button {
      padding: 6px 0;
      color: var(--console-link-color, var(--sl-color-primary-700));
    }
    button[aria-pressed='true'] {
      color: inherit;
      font-weight: 600;
      box-shadow: inset 0 -2px var(--sl-color-primary-600);
    }
    button:focus-visible,
    select:focus-visible {
      outline: var(--sl-focus-ring);
      outline-offset: 3px;
    }
    .filters {
      column-gap: 18px;
      margin-block: 12px;
    }
    p {
      margin: 8px 0;
      line-height: 1.5;
    }
    ul {
      list-style: none;
      padding: 0;
      margin: 0;
      max-height: 60vh;
      overflow: auto;
    }
    li {
      display: grid;
      grid-template-columns: minmax(0, 1fr) minmax(0, 1.6fr);
      gap: 8px 16px;
      border-top: 1px solid var(--console-hairline);
      padding-block: 12px;
      line-height: 1.45;
    }
    small {
      display: block;
      color: var(--console-meta-color);
      font-size: var(--console-text-meta);
    }
    extension-risk-result {
      grid-column: 1/-1;
    }
    [data-level='0'],
    [role='alert'] {
      color: var(--sl-color-danger-700);
    }
    [data-level='1'],
    [data-level='2'] {
      color: var(--sl-color-warning-700);
    }
    @media (max-width: 767px), (pointer: coarse) {
      button,
      select {
        min-height: 44px;
      }
      .filters {
        gap: 0 12px;
      }
    }
    @media (max-width: 600px) {
      li {
        grid-template-columns: minmax(0, 1fr);
        gap: 4px;
      }
      select {
        width: 100%;
      }
    }
  `;

  protected willUpdate(changes: PropertyValues): void {
    if (changes.has('selected')) this.close();
  }
  disconnectedCallback(): void {
    this.close();
    super.disconnectedCallback();
  }
  private close(): void {
    this.generation++;
    window.clearTimeout(this.timer);
    this.plan = undefined;
    this.busy = false;
    this.error = '';
    this.filter = -1;
    this.model = '';
    this.expanded = '';
  }
  private async load(refresh = false): Promise<void> {
    window.clearTimeout(this.timer);
    const id = ++this.generation;
    this.error = '';
    this.busy = !refresh;
    try {
      const plan = await this.preview(
        this.selection.length ? this.selection : undefined
      );
      if (id !== this.generation) return;
      const previous = this.plan?.models.find((m) => m.id === this.model);
      if (
        refresh &&
        this.plan?.items.length &&
        previous &&
        !plan.models.some(
          (m) =>
            m.id === previous.id && m.confirmation === previous.confirmation
        )
      ) {
        this.error = 'The estimate changed. Refresh before confirming.';
        return;
      }
      this.plan = plan;
      if (!plan.models.some((m) => m.id === this.model))
        this.model =
          plan.models.find((m) => m.id === plan.model_id)?.id ??
          plan.models[0]?.id ??
          '';
      if (plan.entries.some((e) => rank(e) === 4))
        this.timer = window.setTimeout(() => void this.load(true), 5000);
    } catch {
      if (id === this.generation)
        this.error =
          'Could not refresh the estimate. Open the risk check again.';
    } finally {
      if (id === this.generation) this.busy = false;
    }
  }
  private async confirm(): Promise<void> {
    const plan = this.plan;
    const model = plan?.models.find((m) => m.id === this.model);
    if (
      this.busy ||
      !model ||
      !plan?.items.length ||
      this.error ||
      plan.problem
    )
      return;
    window.clearTimeout(this.timer);
    const id = ++this.generation;
    this.busy = true;
    try {
      await this.start({
        inventory: true,
        model_id: model.id,
        items: plan.items,
        confirmation: model.confirmation,
      });
      if (id === this.generation) await this.load();
    } catch {
      if (id === this.generation) {
        this.busy = false;
        this.error =
          'Could not start the check. Refresh the estimate and try again.';
      }
    }
  }

  private results(plan: InventoryPlan): unknown {
    const counts = groups.map(
      (_, i) => plan.entries.filter((e) => rank(e) === i).length
    );
    const entries = plan.entries
      .filter((e) => this.filter === -1 || rank(e) === this.filter)
      .sort(
        (a, b) =>
          rank(a) - rank(b) || a.extension_id.localeCompare(b.extension_id)
      );
    return html`<div class="filters" aria-label="Filter results">
        ${['All', ...groups].map((label, i) => (i && !counts[i - 1] && this.filter !== i - 1 ? nothing : html`<button aria-pressed=${this.filter === i - 1} @click=${() => (this.filter = i - 1)}>${label} ${i ? counts[i - 1] : plan.entries.length}</button>`))}
      </div>
      <ul aria-label="Results by risk">
        ${repeat(entries, version, (e) => {
          const line = checkLine(e.check);
          const open = this.expanded === version(e);
          return html`<li>
            <div>
              <strong>${visibleText(e.extension_id)}</strong>
              <small
                >${agentKindLabel(e.agent_kind)} · ${nounOf(e.extension_kind)}
                ${e.content_hash ? '· ' + e.content_hash.slice(7, 15) : ''}
                ${e.skill_origin ? '· ' + skillOrigin(e.skill_origin) : nothing}</small
              >
            </div>
            <div>
              <span data-level=${rank(e)}>${line?.text ?? 'Not checked'}</span>
              ${e.check.own ? html`<small>The whole command is one Preloop writes.</small>` : nothing}
              ${e.problem ? html`<small>${readAdvice(e.problem)}</small>` : nothing}
              ${rank(e) < 2 && e.check.coverage !== 'full' ? html`<small>Partly checked</small>` : nothing}
              ${e.check.status === 'done' && !e.check.clear ? html`<br /><button aria-expanded=${open} @click=${() => (this.expanded = open ? '' : version(e))}>${open ? 'Hide details' : rank(e) < 2 ? 'Show quoted lines' : 'Show gaps'}</button>` : nothing}
            </div>
            ${open ? html`<extension-risk-result .entry=${e}></extension-risk-result>` : nothing}
          </li>`;
        })}
      </ul>`;
  }
  render(): unknown {
    const plan = this.plan;
    const model = plan?.models.find((m) => m.id === this.model);
    const n = plan?.items.length ?? 0;
    return html`<div class="bar">
        <sl-button
          size="small"
          data-open
          ?disabled=${this.busy}
          aria-expanded=${!!plan}
          @click=${() => (plan ? this.close() : void this.load())}
          >${plan ? 'Close risk check' : this.selection.length ? 'Check selected for risks' : 'Check inventory for risks'}</sl-button
        >
        <small
          >${this.busy ? 'Updating…' : this.selection.length ? this.selection.length + ' selected' : 'Entire account, including approved extensions'}</small
        >
      </div>
      ${this.error ? html`<p role="alert">${this.error} <button @click=${() => this.load()}>Refresh</button></p>` : nothing}
      ${
        plan
          ? html`<section aria-label="Risk check">
              ${
                n
                  ? html`<strong
                        >${n} distinct ${n === 1 ? 'version' : 'versions'} to
                        check</strong
                      >
                      <p>
                        Shared copies count once. Existing results are kept.
                      </p>
                      ${
                        model
                          ? html`
                              <select
                                aria-label="Model for this check"
                                ?disabled=${this.busy}
                                @change=${(event: Event) => (this.model = (event.target as HTMLSelectElement).value)}
                              >
                                ${plan.models.map((m) => html`<option value=${m.id} .selected=${m.id === this.model}>${m.name} · ${m.provider_name}${m.included_model ? ' · Hosted' : ''}</option>`)}
                              </select>
                              <p>
                                On confirmation, Preloop sends extension names,
                                stored redacted text and available changes to
                                ${model.provider_name} for ${model.name}.
                              </p>
                              <div class="bar">
                                <sl-button
                                  variant="primary"
                                  data-confirm
                                  ?disabled=${this.busy || !!this.error || !!plan.problem}
                                  @click=${this.confirm}
                                  >Confirm and check ${n}</sl-button
                                >
                                <span>${costWords({ ...plan, ...model })}</span>
                              </div>
                            `
                          : html`<p>
                              No model available. Ask an administrator to
                              connect a model with an API key or enable a hosted
                              model.
                            </p>`
                      }
                      ${plan.problem ? html`<p role="alert">${plan.problem}</p>` : nothing} `
                  : html`<strong
                      >${plan.entries.some((e) => rank(e) === 4) ? 'Checking extensions…' : 'No more stored text to check'}</strong
                    >`
              }
              ${this.results(plan)}
            </section>`
          : nothing
      }`;
  }
}
