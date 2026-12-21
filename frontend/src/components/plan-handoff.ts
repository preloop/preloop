import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import {
  changeStep,
  findPeople,
  type ConsolePlan,
  type PlanPerson,
  type PlanStep,
} from '../console-plan-api';
import { currentConsoleSession } from '../console-session';
import consoleStyles from '../styles/console-styles.css?inline';
import { stepWords } from '../utils/plan-catalogue';

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

/** What a marked person lacks, per step. */
export const MISSING_ACCESS: Record<string, string> = {
  team: 'cannot invite people',
  agents: 'cannot manage agents',
  review: 'cannot create flows',
  presets: 'cannot create flows',
  controls: 'cannot change rules',
  reports: 'cannot create flows',
};

/** The step's own address on this instance, for pasting into chat. */
export function stepLink(key: string): string {
  return `${location.origin}/console/plan#${encodeURIComponent(key)}`;
}

/**
 * Hand off: give one rollout step a responsible owner. The recipient sees
 * the step in their Inbox; their access stays the same. An outside
 * colleague is invited through the People invitation first.
 */
@customElement('plan-handoff')
export class PlanHandoff extends LitElement {
  @property({ attribute: false }) step?: PlanStep;
  @property({ type: Boolean }) open = false;
  @property({ type: Boolean }) canInvite = false;
  @property({ attribute: false }) invitation?: {
    id: string;
    email: string;
    changed?: boolean;
  };
  @state() private query = '';
  @state() private people: PlanPerson[] = [];
  @state() private nextOffset: number | null = null;
  @state() private searching = false;
  @state() private chosen?: PlanPerson;
  @state() private error = '';
  @state() private saving = false;
  @state() private blocked = false;
  @state() private active = -1;
  /** After a hand-off the form becomes a receipt in the same dialog. */
  @state() private receipt?:
    { member: string } | { email: string; owner: string };
  @state() private copied = '';
  private timer?: number;
  private get canSearch(): boolean {
    return this.step?.facts.can_search !== false;
  }
  private search?: AbortController;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      sl-dialog::part(panel) {
        max-width: 560px;
      }
      .need {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        margin: 0 0 var(--sl-spacing-medium);
      }
      label {
        display: block;
        font-weight: 600;
        margin-bottom: var(--sl-spacing-x-small);
      }
      input {
        width: 100%;
        box-sizing: border-box;
        font: inherit;
        color: inherit;
        background: var(--console-surface);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        padding: 6px 10px;
        min-height: 34px;
      }
      ul {
        list-style: none;
        margin: var(--sl-spacing-x-small) 0 0;
        padding: 0;
        max-height: 240px;
        overflow: auto;
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
      }
      li {
        padding: 6px 10px;
        cursor: pointer;
        overflow-wrap: anywhere;
      }
      li {
        display: flex;
        flex-wrap: wrap;
        justify-content: space-between;
        gap: 2px var(--sl-spacing-medium);
      }
      li[aria-selected='true'],
      li:hover {
        background: var(--console-hover-tint);
      }
      li.marked {
        cursor: default;
        color: var(--console-meta-color);
      }
      li.marked:hover {
        background: none;
      }
      .missing {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .copied {
        margin-top: var(--sl-spacing-x-small);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      li .email,
      .slot {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .slot {
        display: block;
        height: 1.4em;
        margin: 6px 10px;
        background: var(--console-hairline);
        border-radius: 4px;
      }
      .summary {
        overflow-wrap: anywhere;
        margin-top: var(--sl-spacing-medium);
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-medium);
      }
      .error {
        color: var(--sl-color-danger-600);
        margin-top: var(--sl-spacing-small);
      }
      .more,
      a {
        color: var(--console-link-color);
        background: none;
        border: 0;
        padding: 6px 10px;
        font: inherit;
        cursor: pointer;
      }
      @media (max-width: 767px) {
        sl-dialog::part(panel) {
          width: 100vw;
          max-width: 100vw;
          height: 100dvh;
          max-height: 100dvh;
          border-radius: 0;
        }
        input,
        .more,
        sl-button::part(base) {
          min-height: 44px;
          align-items: center;
        }
        sl-dialog::part(footer) {
          display: flex;
          justify-content: flex-end;
          gap: var(--sl-spacing-small);
        }
        .more {
          white-space: normal;
          overflow-wrap: anywhere;
        }
        li {
          min-height: 44px;
        }
      }
    `,
  ];

  protected willUpdate(changed: Map<string, unknown>): void {
    if (changed.has('open')) {
      clearTimeout(this.timer);
      this.search?.abort();
      this.people = [];
      this.nextOffset = null;
      this.searching = false;
      this.query = '';
      this.blocked = false;
      this.chosen = undefined;
      this.error = '';
      this.active = -1;
      this.receipt = undefined;
      this.copied = '';
      if (this.open && !this.invitation && this.canSearch)
        void this.find('', 0);
    }
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    clearTimeout(this.timer);
    this.search?.abort();
  }

  private async find(query: string, offset: number): Promise<void> {
    this.search?.abort();
    const controller = new AbortController();
    this.search = controller;
    this.searching = true;
    try {
      const key = this.step?.key;
      if (!key) return;
      const page = await findPeople(key, query, offset, controller.signal);
      if (controller.signal.aborted) return;
      this.people = offset ? [...this.people, ...page.people] : page.people;
      this.nextOffset = page.next_offset;
    } catch {
      if (!controller.signal.aborted)
        this.error = 'Could not search people. Keep typing to retry.';
    } finally {
      if (!controller.signal.aborted) this.searching = false;
    }
  }

  private onInput(value: string): void {
    this.search?.abort();
    this.people = [];
    this.nextOffset = null;
    this.query = value;
    this.chosen = undefined;
    this.active = -1;
    this.error = '';
    clearTimeout(this.timer);
    if (!this.canSearch) return;
    this.searching = true;
    this.timer = window.setTimeout(() => void this.find(value, 0), 200);
  }

  private onKey(event: KeyboardEvent): void {
    if (!this.people.length || this.chosen) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const step = event.key === 'ArrowDown' ? 1 : -1;
      this.active =
        this.active < 0 && step < 0
          ? this.people.length - 1
          : (this.active + step + this.people.length) % this.people.length;
      this.renderRoot
        .querySelector('#person-' + this.active)
        ?.scrollIntoView({ block: 'nearest' });
    } else if (event.key === 'Enter' && this.active >= 0) {
      event.preventDefault();
      this.choose(this.people[this.active]);
    }
  }

  private choose(person: PlanPerson): void {
    // A person without the step's access stays listed but cannot be chosen.
    if (this.saving || this.blocked || person.eligible === false) return;
    this.chosen = person;
    this.query = person.name ?? person.email;
    this.active = -1;
  }

  private close(): void {
    if (this.blocked && this.invitation) {
      this.dispatchEvent(
        new CustomEvent('plan-dialog-close', { detail: { preserve: true } })
      );
      return;
    }
    this.dispatchEvent(new CustomEvent('plan-dialog-close', { bubbles: true }));
  }

  private async submit(): Promise<void> {
    const step = this.step;
    const chosen = this.chosen;
    const recipient =
      this.invitation && this.canInvite
        ? { invitation_id: this.invitation.id }
        : chosen
          ? { owner_id: chosen.id }
          : null;
    if (!this.open || !step || !recipient || this.saving || this.blocked)
      return;
    this.saving = true;
    this.error = '';
    try {
      const plan: ConsolePlan = await changeStep(step.key, {
        action: 'hand_off',
        revision: step.revision ?? 1,
        ...recipient,
      });
      if (!this.open || this.step !== step) return;
      this.receipt =
        'invitation_id' in recipient
          ? {
              email: this.invitation?.email ?? '',
              owner: step.owner?.name ?? 'the current owner',
            }
          : {
              member:
                plan.team?.steps.find((saved) => saved.key === step.key)?.owner
                  ?.name ??
                chosen?.name ??
                chosen?.email ??
                '',
            };
      this.dispatchEvent(
        new CustomEvent('plan-saved', { detail: plan, bubbles: true })
      );
      void this.updateComplete.then(() =>
        this.renderRoot
          .querySelector<HTMLElement>('.receipt sl-button[variant="primary"]')
          ?.focus()
      );
    } catch (error) {
      if (!this.open || this.step !== step) return;
      const status = (error as { status?: number }).status;
      this.blocked = status === 409 || status === 403;
      this.error =
        status === 409
          ? 'This step changed. Close and review the current owner before handing it off.'
          : status === 422
            ? this.invitation
              ? 'This invitation is no longer eligible. Check its status and role in People.'
              : 'This person needs more access.'
            : status === 403
              ? 'Cannot assign this step. Ask the plan editor.'
              : 'Could not deliver the assignment.';
      if (this.blocked)
        this.dispatchEvent(new CustomEvent('plan-stale', { bubbles: true }));
    } finally {
      this.saving = false;
    }
  }

  private async copyLink(): Promise<void> {
    const key = this.step?.key;
    if (!key) return;
    try {
      await navigator.clipboard.writeText(stepLink(key));
      this.copied = 'Link copied.';
    } catch {
      this.copied = 'Could not copy. ' + stepLink(key);
    }
  }

  private renderReceipt(): unknown {
    const receipt = this.receipt!;
    return html`<div class="receipt summary" role="status">
        ${
          'member' in receipt
            ? html`<strong>Handed to ${receipt.member}.</strong> It is in their
                Inbox now. Their access stays the same.`
            : `${receipt.email} gets this step when they accept. Until then it stays with ${receipt.owner}.`
        }
        ${this.copied ? html`<div class="copied">${this.copied}</div>` : nothing}
      </div>
      <sl-button slot="footer" @click=${this.copyLink}>Copy link</sl-button>
      <sl-button slot="footer" variant="primary" @click=${this.close}
        >Done</sl-button
      >`;
  }

  private invite(): void {
    // The People invitation owns roles and What this allows; a step bound
    // to the invitation keeps its owner until it is accepted.
    if (
      this.invitation ||
      this.saving ||
      this.blocked ||
      this.searching ||
      !this.canInvite
    )
      return;
    this.dispatchEvent(
      new CustomEvent('plan-invite', {
        detail: { step: this.step, email: this.query.trim() },
        bubbles: true,
        composed: true,
      })
    );
  }

  private renderResults(): unknown {
    if (this.searching && !this.people.length)
      return html`<ul aria-hidden="true">
        ${[0, 1, 2].map(() => html`<li><span class="slot"></span></li>`)}
      </ul>`;
    if (this.error && !this.people.length && !this.invitation) return nothing;
    if (!this.people.length) {
      const email = EMAIL.test(this.query.trim());
      return html`<p class="need" role="status">
        ${this.canSearch ? 'No match.' : 'Enter an address to invite a new person.'}
        ${
          email && this.canInvite
            ? html`<button class="more" @click=${this.invite}>
                Invite ${this.query.trim()} first
              </button>`
            : nothing
        }
      </p>`;
    }
    if (this.chosen) return nothing;
    const self = currentConsoleSession()?.cache.scope.effectivePerson;
    return html`<ul role="listbox" id="people" aria-label="People">
      ${this.people.map(
        (person, index) =>
          html`<li
            role="option"
            id=${`person-${index}`}
            class=${person.eligible === false ? 'marked' : ''}
            aria-disabled=${person.eligible === false ? 'true' : 'false'}
            aria-selected=${index === this.active ? 'true' : 'false'}
            @click=${() => this.choose(person)}
          >
            <span class="who">
              ${person.name ?? person.email}
              <span class="email"
                >${person.email}${person.role ? ' · ' + person.role : ''}${person.id === self ? ' · you' : ''}</span
              >
            </span>
            ${
              person.eligible === false
                ? html`<span class="missing"
                    >Needs more access:
                    ${MISSING_ACCESS[this.step?.key ?? ''] ?? 'missing access'}</span
                  >`
                : nothing
            }
          </li>`
      )}
      ${
        this.nextOffset !== null
          ? html`<li>
              <button
                class="more"
                @click=${() => void this.find(this.query, this.nextOffset!)}
              >
                Show more people
              </button>
            </li>`
          : nothing
      }
    </ul>`;
  }

  render() {
    const step = this.step;
    const words = step ? stepWords(step) : undefined;
    const who = this.chosen?.name ?? this.chosen?.email;
    return html`<sl-dialog
      label="Hand off"
      ?open=${this.open}
      @sl-initial-focus=${(event: Event) => {
        if (!this.invitation) {
          event.preventDefault();
          this.renderRoot.querySelector('input')?.focus();
        }
      }}
      @sl-request-close=${(event: CustomEvent) => {
        if ((event.target as Element).localName !== 'sl-dialog') return;
        if (this.saving) {
          event.preventDefault();
          return;
        }
        this.close();
      }}
    >
      ${
        this.receipt && step && words
          ? html`<p class="need">
                <strong>${words.title}</strong> · ${words.need}
                ${
                  'member' in this.receipt
                    ? html`<br />Current owner: ${this.receipt.member}`
                    : nothing
                }
              </p>
              ${this.renderReceipt()}`
          : step && words
            ? html`<p class="need">
                  <strong>${words.title}</strong> · ${words.need}
                  ${step.owner?.name ? html`<br />Current owner: ${step.owner.name}` : nothing}
                </p>
                ${
                  this.invitation
                    ? html`<div class="summary" role="status">
                        ${this.invitation.changed ? html`<strong>This step changed. Review the current owner before handing it off.</strong><br />` : nothing}
                        Invitation created for ${this.invitation.email}. Hand
                        off this step when they accept. Cancelling leaves the
                        invitation pending.
                      </div>`
                    : html`<label for="person">Person or email</label>
                        <input
                          id="person"
                          type="search"
                          maxlength="200"
                          role="combobox"
                          ?disabled=${this.saving || this.blocked}
                          autocomplete="off"
                          aria-controls="people"
                          aria-expanded=${this.people.length && !this.chosen ? 'true' : 'false'}
                          aria-activedescendant=${this.active >= 0 ? `person-${this.active}` : ''}
                          .value=${this.query}
                          @input=${(e: Event) =>
                            this.onInput((e.target as HTMLInputElement).value)}
                          @keydown=${this.onKey}
                        />
                        ${this.renderResults()}`
                }
                ${
                  who
                    ? html`<div class="summary" role="status">
                        ${who} will receive this step in Inbox. Their access
                        stays the same.
                      </div>`
                    : nothing
                }
                ${
                  this.error
                    ? html`<div class="error" role="alert">${this.error}</div>`
                    : nothing
                }`
            : nothing
      }
      ${
        this.receipt
          ? nothing
          : html`<sl-button
                slot="footer"
                ?disabled=${this.saving}
                @click=${this.close}
                >Cancel</sl-button
              >
              <sl-button
                slot="footer"
                variant="primary"
                ?disabled=${this.blocked || (!this.chosen && !(this.invitation && this.canInvite))}
                ?loading=${this.saving}
                @click=${this.submit}
                >${this.error === 'Could not deliver the assignment.' ? 'Retry' : 'Hand off'}</sl-button
              >`
      }
    </sl-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'plan-handoff': PlanHandoff;
  }
}
