import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import { consoleDialogStyles } from '../styles/console-dialog';
import {
  subscriptionOptions,
  saveSubscription,
  type SubscriptionBasis,
  type SubscriptionCatalog,
  type SubscriptionEditor,
  type SubscriptionPeriod,
  type SubscriptionPerson,
} from '../api';

const providers = {
  anthropic: 'Anthropic',
  openai: 'OpenAI',
  cursor: 'Cursor',
  github_copilot: 'GitHub Copilot',
  other: 'Other',
};

/** Keep a catalog prefill distinct from a price the user explicitly entered. */
@customElement('subscription-edit-dialog')
export class SubscriptionEditDialog extends LitElement {
  @property({ attribute: false }) target!: SubscriptionEditor;
  @state() private catalog?: SubscriptionCatalog;
  private members: SubscriptionPerson[] = [];
  @state() private error = '';
  @state() private busy = false;
  @state() private removing = false;
  @state() private ending = false;
  @state() private provider = '';
  @state() private key = '';
  @state() private period: SubscriptionPeriod = 'monthly';
  @state() private currency = 'USD';
  @state() private basis: SubscriptionBasis = 'flat';
  @state() private manual: string | null = null;
  @state() private tier = '';

  static styles = [
    consoleDialogStyles,
    css`
      sl-dialog {
        --width: 36rem;
      }
      form {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: var(--sl-spacing-medium);
      }
      label {
        display: grid;
        gap: 4px;
        align-content: start;
        font-size: var(--sl-font-size-small);
        font-weight: 500;
      }
      input,
      select,
      textarea {
        box-sizing: border-box;
        width: 100%;
        min-width: 0;
        height: var(--sl-input-height-medium);
        border: 1px solid var(--sl-input-border-color);
        border-radius: var(--sl-input-border-radius-medium);
        background: var(--sl-input-background-color);
        color: var(--sl-input-color);
        font: inherit;
        font-weight: 400;
        padding: 0 10px;
      }
      textarea {
        height: 4rem;
        padding: 8px 10px;
        resize: vertical;
      }
      input:focus,
      select:focus,
      textarea:focus {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: 1px;
      }
      input[type='checkbox'] {
        width: auto;
        height: auto;
      }
      .wide {
        grid-column: 1/-1;
      }
      .line,
      footer {
        display: flex;
        align-items: center;
        gap: 8px;
        flex-wrap: wrap;
      }
      footer {
        justify-content: flex-end;
      }
      .start {
        margin-right: auto;
      }
      small {
        color: var(--console-meta-color, var(--sl-color-neutral-600));
        font-size: var(--console-text-meta, 13px);
      }
      [role='alert'] {
        color: var(--sl-color-danger-700);
        overflow-wrap: anywhere;
      }
      @media (max-width: 480px) {
        form {
          grid-template-columns: minmax(0, 1fr);
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    const { group } = this.target;
    this.provider = group?.provider ?? 'anthropic';
    this.key = group?.plan_key ?? '';
    this.period = group?.price?.billing_period ?? 'monthly';
    this.currency = group?.price?.currency ?? 'USD';
    this.basis = group?.price?.basis ?? 'flat';
    this.ending = !!group?.ended_on;
    this.tier = this.seat?.tier ?? '';
    this.manual =
      this.target.kind === 'seat'
        ? (this.seat?.price_override ?? null)
        : group?.price?.source === 'manual'
          ? group.price.amount
          : null;
    void this.load();
  }

  private async load(): Promise<void> {
    this.error = '';
    try {
      const [catalog, members] = await subscriptionOptions();
      if (!this.isConnected) return;
      this.catalog = catalog;
      this.members = members;
      if (!this.target.group) this.chooseProvider(this.provider);
      else if (!this.plan) this.key = 'custom';
    } catch {
      this.error = 'Could not load plans and members.';
    }
  }

  private get seat() {
    return this.target.kind === 'seat' ? this.target.seat : undefined;
  }
  private get plans() {
    return (
      this.catalog?.plans.filter(
        (p) => p.provider === this.provider && p.key !== 'custom'
      ) ?? []
    );
  }
  private get plan() {
    return this.plans.find((p) => p.key === this.key);
  }
  private chooseProvider(provider: string): void {
    this.provider = provider;
    this.choosePlan(this.plans[0]?.key ?? 'custom');
  }
  private choosePlan(key: string): void {
    this.key = key;
    this.basis = this.plan?.price_basis ?? 'flat';
    this.manual = null;
    this.currency = 'USD';
  }

  private get listPrice(): string | null {
    const plan = this.plan;
    if (!plan || plan.price_basis !== this.basis || this.currency !== 'USD')
      return null;
    const options = plan.price_options?.[this.period];
    return (
      plan.tiers?.[this.tier]?.[this.period] ??
      plan.prices[this.period] ??
      (options?.length === 1 ? options[0] : null)
    );
  }

  private close(saved = false): void {
    this.dispatchEvent(new CustomEvent(saved ? 'saved' : 'dismiss'));
  }

  private async submit(): Promise<void> {
    if (this.busy || !this.catalog) return;
    const form = this.renderRoot.querySelector('form')!;
    if (!this.removing && !form.reportValidity()) return;
    const fields = new FormData(form);
    const value = (key: string): string | null =>
      String(fields.get(key) ?? '').trim() || null;
    const group = this.target.group;
    const body: Record<string, string | number | null> = {};
    if (this.target.kind === 'seat') {
      if (!this.seat || this.seat.identity_source === 'manual')
        body.email = value('email');
      body.assigned_user_id = value('member');
      if (this.basis === 'per_seat') {
        body.seat_tier = this.tier.trim() || null;
        body.price_amount = this.manual || null;
      }
    } else {
      if (!group) {
        body.provider = this.provider;
        if (value('external_ref')) body.external_ref = value('external_ref');
      }
      if (
        !group ||
        this.key !== (group.plan_key ?? 'custom') ||
        (this.key === 'custom' && value('label') !== group.plan_label)
      ) {
        body.plan_key = this.key;
        if (this.key === 'custom') body.plan_label = value('label');
      }
      Object.assign(body, {
        price_amount: this.manual || null,
        price_basis: this.basis,
        billing_period: this.period,
        currency: this.currency,
        seats_purchased: value('purchased') ? Number(value('purchased')) : null,
        started_on: value('start'),
        ended_on: this.ending ? value('end') : null,
        owner_user_id: value('member'),
        note: value('note'),
      });
    }
    this.error = '';
    this.busy = true;
    try {
      await saveSubscription(this.target, this.removing ? null : body);
      if (this.isConnected) this.close(true);
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'Could not save your changes.';
    } finally {
      this.busy = false;
    }
  }

  private memberField(label: string, member?: SubscriptionPerson | null) {
    const choices =
      member && !this.members.some((m) => m.id === member.id)
        ? [member, ...this.members]
        : this.members;
    return html`<label class="wide"
      >${label}<select name="member">
        <option value="">Unassigned</option>
        ${choices.map((m) => html`<option value=${m.id} ?selected=${m.id === member?.id}>${m.name}</option>`)}
      </select></label
    >`;
  }

  private priceField() {
    const seat = this.target.kind === 'seat';
    const inherited =
      seat && this.target.group?.price?.source === 'manual'
        ? this.target.group.price.amount
        : null;
    const suggested = inherited ?? this.listPrice;
    const options = this.plan?.price_options?.[this.period];
    return html`<label
        >${seat ? 'Seat price (' + this.currency + ')' : 'Price'}
        <input
          type="number"
          step="0.01"
          min="0"
          name="price"
          placeholder="No price"
          .value=${this.manual ?? suggested ?? ''}
          @input=${(e: Event) => {
            this.manual = (e.target as HTMLInputElement).value;
          }}
        />
      </label>
      ${
        seat
          ? nothing
          : html`<label
              >Currency<input
                name="currency"
                maxlength="3"
                required
                pattern="[A-Z]{3}"
                .value=${this.currency}
                @input=${(e: Event) => {
                  this.currency = (
                    e.target as HTMLInputElement
                  ).value.toUpperCase();
                }}
            /></label>`
      }
      <div class="wide line">
        ${
          suggested != null
            ? html`<small
                >${inherited != null ? 'Subscription price' : 'List price, ' + this.catalog!.as_of}
                · ${this.currency} ${suggested}</small
              >`
            : html`<small
                >${options?.length && this.currency === 'USD' ? 'Choose your price in USD (' + options.join(', ') + ').' : Object.keys(this.plan?.tiers ?? {}).length && !seat ? 'Set a tier on each seat or enter a price for all seats.' : 'Enter a price or leave it blank for now.'}</small
              >`
        }
        ${
          this.manual != null && suggested != null
            ? html`<sl-button
                size="small"
                @click=${() => {
                  this.manual = null;
                }}
                >${inherited != null ? 'Use subscription price' : 'Use list price'}</sl-button
              >`
            : nothing
        }
      </div>`;
  }

  private seatFields() {
    const seat = this.seat;
    const tiers = Object.keys(this.plan?.tiers ?? {});
    return html`${this.memberField('Assign person', seat?.assigned_user)}
      <label class="wide"
        >Seat email<input
          type="email"
          name="email"
          .value=${seat?.email ?? ''}
          ?readonly=${!!seat && seat.identity_source !== 'manual'}
      /></label>
      ${
        this.basis === 'per_seat'
          ? html`<label
                >Tier<input
                  name="tier"
                  list="tiers"
                  maxlength="32"
                  .value=${this.tier}
                  @input=${(e: Event) => {
                    this.tier = (e.target as HTMLInputElement).value;
                  }}
                />
                <datalist id="tiers">
                  ${tiers.map((t) => html`<option value=${t}></option>`)}
                </datalist></label
              >${this.priceField()}`
          : nothing
      }`;
  }

  private planFields() {
    const group = this.target.group;
    return html`
      <label
        >Provider<select
          name="provider"
          ?disabled=${!!group}
          @change=${(e: Event) => this.chooseProvider((e.target as HTMLSelectElement).value)}
        >
          ${Object.entries(providers).map(([id, label]) => html`<option value=${id} ?selected=${this.provider === id}>${label}</option>`)}
        </select></label
      >
      <label
        >Plan<select
          name="plan"
          @change=${(e: Event) => this.choosePlan((e.target as HTMLSelectElement).value)}
        >
          ${this.plans.map((p) => html`<option value=${p.key} ?selected=${p.key === this.key}>${p.label}</option>`)}
          <option value="custom" ?selected=${this.key === 'custom'}>
            Other
          </option>
        </select></label
      >
      ${this.key === 'custom' ? html`<label class="wide">Plan name<input name="label" maxlength="128" ?required=${!group || !!group.plan_key} .value=${group?.plan_label ?? ''} /></label>` : nothing}
      ${!group && ['copilot_business', 'copilot_enterprise'].includes(this.key) ? html`<label class="wide">GitHub organization<input name="external_ref" maxlength="128" /></label>` : nothing}
      <label
        >Billing period<select
          name="period"
          @change=${(e: Event) => {
            this.period = (e.target as HTMLSelectElement)
              .value as SubscriptionPeriod;
          }}
        >
          <option value="monthly" ?selected=${this.period === 'monthly'}>
            Monthly
          </option>
          <option value="annual" ?selected=${this.period === 'annual'}>
            Annual
          </option>
        </select></label
      >
      <label
        >Price basis<select
          name="basis"
          @change=${(e: Event) => {
            this.basis = (e.target as HTMLSelectElement)
              .value as SubscriptionBasis;
          }}
        >
          <option value="flat" ?selected=${this.basis === 'flat'}>Flat</option>
          <option value="per_seat" ?selected=${this.basis === 'per_seat'}>
            Per seat
          </option>
        </select></label
      >
      ${this.priceField()}
      <label
        >Seats purchased<input
          name="purchased"
          type="number"
          step="1"
          min="1"
          max="2147483647"
          .value=${String(group?.seats_purchased ?? '')}
      /></label>
      <label
        >Start date<input
          type="date"
          name="start"
          .value=${group?.started_on ?? ''}
      /></label>
      ${this.memberField('Owner', group?.owner)}
      <label class="wide"
        >Note<textarea
          name="note"
          maxlength="512"
          .value=${group?.note ?? ''}
        ></textarea>
      </label>
      ${
        group
          ? html`<label class="line"
                ><input
                  type="checkbox"
                  name="ending"
                  .checked=${this.ending}
                  @change=${() => {
                    this.ending = !this.ending;
                  }}
                />End subscription</label
              >
              ${this.ending ? html`<label>End date<input type="date" name="end" required .value=${group.ended_on ?? ''} /></label>` : nothing}`
          : nothing
      }
    `;
  }

  render() {
    const seat = this.target.kind === 'seat';
    const existing = seat ? this.seat : this.target.group;
    const label =
      (existing ? 'Edit ' : 'Add ') + (seat ? 'seat' : 'subscription');
    const removable =
      this.seat?.identity_source === 'manual' && !this.seat.login_ids.length;
    return html`<sl-dialog
      open
      data-console-form
      label=${this.removing ? 'Remove seat' : label}
      @sl-request-close=${(event: Event) => {
        event.preventDefault();
        if (!this.busy) this.close();
      }}
    >
      ${
        this.catalog
          ? html`<form
              @submit=${(event: Event) => {
                event.preventDefault();
                void this.submit();
              }}
            >
              ${this.removing ? html`<p class="wide">Remove this manual seat and its assignment? The purchased seat count stays the same.</p>` : seat ? this.seatFields() : this.planFields()}
            </form>`
          : this.error
            ? html`<sl-button @click=${this.load}>Try again</sl-button>`
            : html`<sl-skeleton aria-label="Loading options"></sl-skeleton>`
      }
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      <footer slot="footer">
        ${
          removable && !this.removing
            ? html`<sl-button
                class="start"
                variant="text"
                @click=${() => {
                  this.removing = true;
                }}
                >Remove seat</sl-button
              >`
            : nothing
        }
        <sl-button ?disabled=${this.busy} @click=${() => this.close()}
          >Cancel</sl-button
        >
        <sl-button
          data-save
          variant=${this.removing ? 'danger' : 'primary'}
          ?disabled=${!this.catalog || this.busy}
          ?loading=${this.busy}
          @click=${this.submit}
          >${this.removing ? 'Remove seat' : existing ? 'Save changes' : label}</sl-button
        >
      </footer>
    </sl-dialog>`;
  }
}
