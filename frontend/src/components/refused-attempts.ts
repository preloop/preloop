/**
 * Whether a stop held: what was refused since an agent was paused, and which
 * deleted keys something still tries. Silence and "still hammering" look the
 * same everywhere else, because a refused key leaves no call behind.
 */
import {
  LitElement,
  css,
  html,
  nothing,
  type PropertyValues,
  type TemplateResult,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { getAccountAgent, getDeletedKeysInUse } from '../api';
import type { DeletedKeyInUse, RefusedAttempts } from '../types';
import {
  formatAbsoluteTime,
  formatRelativeTime,
  parseUTCDate,
} from '../utils/date';

/** How often an open page asks again. A hidden one does not. */
export const REFUSED_REREAD_MS = 10_000;

/** "5 s ago" under a minute, because "just now" does not say it goes on. */
export function sinceLast(value: string, now = new Date()): string {
  const seconds = Math.floor(
    (now.getTime() - parseUTCDate(value).getTime()) / 1000
  );
  return seconds < 60
    ? `${Math.max(0, seconds)} s ago`
    : formatRelativeTime(value, now);
}

const attempts = (count: number): string =>
  `${count.toLocaleString()} ${count === 1 ? 'attempt' : 'attempts'}`;

/** Rereads while it is on screen, and never shows a read it could not make. */
abstract class Watching extends LitElement {
  private timer: number | null = null;
  private reading = false;

  static styles = css`
    :host {
      display: block;
    }
    p {
      margin: 0 0 var(--sl-spacing-small);
      color: var(--sl-color-neutral-700);
      line-height: 1.5;
      overflow-wrap: anywhere;
    }
    strong {
      color: var(--sl-color-neutral-900);
      font-weight: 600;
    }
  `;

  protected abstract read(): Promise<void>;

  connectedCallback(): void {
    super.connectedCallback();
    document.addEventListener('visibilitychange', this.wake);
    this.wake();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    document.removeEventListener('visibilitychange', this.wake);
    if (this.timer !== null) window.clearTimeout(this.timer);
    this.timer = null;
  }

  protected wake = (): void => {
    if (this.timer !== null) window.clearTimeout(this.timer);
    this.timer = null;
    if (!document.hidden && this.isConnected) void this.cycle();
  };

  private async cycle(): Promise<void> {
    if (this.reading) return;
    this.reading = true;
    try {
      await this.read();
    } finally {
      this.reading = false;
    }
    if (this.isConnected && !document.hidden && this.timer === null)
      this.timer = window.setTimeout(() => {
        this.timer = null;
        void this.cycle();
      }, REFUSED_REREAD_MS);
  }
}

/** "Paused. 58 attempts refused since, last 5 s ago." */
@customElement('stopped-agent-attempts')
export class StoppedAgentAttempts extends Watching {
  @property() agentId = '';
  /** `suspended` or `decommissioned`. */
  @property() lifecycle = '';
  @state() private refused: RefusedAttempts | null | undefined;

  protected willUpdate(changed: PropertyValues): void {
    if (changed.has('agentId') || changed.has('lifecycle')) {
      this.refused = undefined;
      if (this.hasUpdated) this.wake();
    }
  }

  protected async read(): Promise<void> {
    const { agentId, lifecycle } = this;
    if (!agentId) return;
    let next: RefusedAttempts | null | undefined;
    try {
      next = (
        await getAccountAgent(agentId, { include: [], lightweight: true })
      ).refused_attempts;
    } catch {
      // Unknown is not "nothing tried".
      next = undefined;
    }
    if (agentId !== this.agentId || lifecycle !== this.lifecycle) return;
    this.refused = next;
    this.requestUpdate();
  }

  render(): TemplateResult | typeof nothing {
    if (this.refused === undefined) return nothing;
    const state =
      this.lifecycle === 'suspended' ? 'Paused.' : 'Decommissioned.';
    const refused = this.refused;
    return html`<p data-testid="refused-attempts">
      ${
        refused
          ? html`${state}
              <strong>${attempts(refused.count)} refused</strong> since, last
              <span title=${formatAbsoluteTime(refused.last_at)}
                >${sinceLast(refused.last_at)}</span
              >.`
          : html`${state} Nothing has tried its keys since.`
      }
    </p>`;
  }
}

/** Deleted keys that something still tries. Quiet when there are none. */
@customElement('deleted-keys-in-use')
export class DeletedKeysInUse extends Watching {
  @state() private keys: DeletedKeyInUse[] = [];

  protected async read(): Promise<void> {
    this.keys = await getDeletedKeysInUse().catch(() => this.keys);
  }

  render(): TemplateResult | typeof nothing {
    if (!this.keys.length) return nothing;
    return html`${this.keys.map(
      (key) =>
        html`<p data-testid="deleted-key-in-use">
          <strong>${key.name}</strong> was deleted, and something still tries
          it. ${attempts(key.refused_count)} refused since, last
          <span title=${formatAbsoluteTime(key.last_refused_at)}
            >${sinceLast(key.last_refused_at)}</span
          >.
        </p>`
    )}`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'stopped-agent-attempts': StoppedAgentAttempts;
    'deleted-keys-in-use': DeletedKeysInUse;
  }
}
