import { disclose } from '../console-motion';
import type { PinDescriptor } from '../console-pins';
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import {
  BRIEFING_SECTIONS,
  DEFAULT_OPEN,
  readSection,
  sectionCacheKey,
  type ActivityDetails,
  type ActivityItem,
  type BriefingRange,
  type BriefingSection,
  type BriefingSectionId,
  type ComplianceDetails,
  type ComplianceItem,
  type DeliveryDetails,
  type DeliveryItem,
  type GatewayDetails,
  type InventoryDetails,
  type UsageDetails,
  type UsageUnit,
} from '../console-briefing-api';
import { readStatus } from '../console-read-cache';
import { briefingVisit, type BriefingVisit } from '../utils/briefing-visit';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import consoleStyles from '../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../styles/reduced-motion';
import {
  activityText,
  complianceText,
  deliveryText,
  gatewayText,
  inventoryText,
  plural,
  RANGE_LABEL,
  trendLabel,
  usageText,
  type RowAction,
  type RowRights,
  type RowText,
} from '../utils/briefing-format';
import {
  getConsolePreferences,
  getNavigation,
  subscribeConsolePreferences,
  updateConsolePreferences,
} from '../utils/console-preferences';
import { warmDestination } from '../router';
import './budget-limits-dialog';
import { checkTarget } from './briefing-compliance';
import './briefing-inventory';
import {
  usageSeries,
  usageChartLabel,
  type BriefingGateway,
} from './briefing-traffic';
import { renderTrend, trendStyles } from './briefing-trend';
import type { BriefingActivity } from './briefing-work';
import './briefing-work';

type AnyRead = BriefingSection<
  Record<string, unknown>,
  Record<string, unknown>
>;
type Status = 'loading' | 'ready' | 'error';

/** Sections whose open body gets extra breathing space. */
const ROOMY: ReadonlySet<BriefingSectionId> = new Set([
  'usage',
  'activity',
  'compliance',
]);

/** Today's browser-only unit choice (the old Usage card's key). */
const LEGACY_UNIT_KEY = 'overview_usage_unit';
const PASSIVE_REFRESH_MS = 60_000;

const NAMES: Record<BriefingSectionId, string> = {
  usage: 'Usage',
  activity: 'Activity',
  delivery: 'Delivery',
  compliance: 'Compliance',
  gateway: 'Connections',
  inventory: 'Inventory',
};

const ICONS: Record<BriefingSectionId, string> = {
  usage: 'currency-dollar',
  activity: 'activity',
  delivery: 'send',
  compliance: 'shield-check',
  gateway: 'plug',
  inventory: 'stack',
};

/** What each section's trend measures, for its text equivalent. */
const MEASURE: Record<BriefingSectionId, string> = {
  usage: 'Estimated spend',
  activity: 'Tool calls',
  delivery: 'Outputs',
  compliance: 'Checks with findings',
  gateway: 'Active keys',
  inventory: 'Count',
};

/**
 * The person's Usage unit: the scoped choice, else an explicit legacy
 * browser choice, else estimated dollars. A fallback never overwrites a
 * saved choice.
 */
export function initialUnit(saved: UsageUnit | null | undefined): UsageUnit {
  if (saved === 'dollars' || saved === 'tokens') return saved;
  try {
    const legacy = localStorage.getItem(LEGACY_UNIT_KEY);
    if (legacy === 'tokens' || legacy === 'dollars') return legacy;
  } catch {
    /* No browser choice. */
  }
  return 'dollars';
}

/** Whether a read leaves a row on Home. */
export function rowShown(
  id: BriefingSectionId,
  read: AnyRead | undefined,
  status: Status | undefined,
  manageDelivery: boolean
): boolean {
  if (status === 'loading' || status === 'error') return true;
  if (!read) return false;
  if (read.visible) return true;
  if (
    id === 'inventory' &&
    Object.values((read.details as InventoryDetails).counts ?? {}).some(
      (v) => v == null
    )
  )
    return true;
  if (
    id === 'compliance' &&
    read.items.some(
      (check) => check.state === 'unavailable' || check.state === 'unmeasured'
    )
  )
    return true;
  if (id === 'usage' && read.coverage.budgets === 'unavailable') return true;
  // An empty Delivery stays only with somewhere to manage it.
  return id === 'delivery' && manageDelivery;
}

export interface BriefingUpdate {
  asOf: string | null;
  /** Every permitted row has answered (or failed): Home has settled. */
  settled: boolean;
  /** How many rows are on the page once settled. */
  shown: number;
}

/**
 * Home's closed sections share a surface. Each open section stands alone. Each closed
 * row is one disclosure button: icon and name, one tabular headline, a
 * static trend line and one sentence. Opening a row leaves its header in
 * place and shows the body under it. Each section reads independently,
 * paints its cached answer at once and refreshes behind it, can fail and
 * retry alone, and disappears when the server says it has no authorized
 * evidence. Usage and Activity start open; every choice is remembered per
 * person and account.
 */
@customElement('briefing-sections')
export class BriefingSections extends LitElement {
  @property({ type: String }) range: BriefingRange = '30d';
  @state() private reads: Partial<Record<BriefingSectionId, AnyRead>> = {};
  @state() private status: Partial<Record<BriefingSectionId, Status>> = {};
  @property({ attribute: false }) pinned?: PinDescriptor;
  private focusSection?: BriefingSectionId;
  @state() private openLocal: Partial<Record<BriefingSectionId, boolean>> = {};
  @state() private unit: UsageUnit = 'dollars';
  @state() private filtered: Partial<Record<BriefingSectionId, AnyRead>> = {};
  @state() private savingUnit = false;
  @state() private limitsOpen = false;
  @state() private notice = '';
  @state() private refused?: BriefingSectionId;
  private abort = new AbortController();
  private pending = new Map<BriefingSectionId, AbortController>();
  private timer = 0;
  private visit?: BriefingVisit;
  private toggleRevision = new Map<BriefingSectionId, number>();
  private readonly phone = window.matchMedia('(max-width:767px)');
  private resize = (): void => this.requestUpdate();

  private nextRead = new Map<BriefingSectionId, number>();

  private refresh = (): void => {
    window.clearTimeout(this.timer);
    if (this.abort.signal.aborted || document.hidden) return;
    const cache = currentConsoleSession()?.cache;
    const now = Date.now();
    let delay = PASSIVE_REFRESH_MS;
    for (const id of this.permitted) {
      const remaining = (this.nextRead.get(id) ?? 0) - now;
      // Only a successful answer still present in the current scope can
      // suppress a focus read. Invalidation and errors get an immediate retry.
      const current =
        this.status[id] === 'ready' &&
        cache?.peek(sectionCacheKey(id, this.range, this.filters(id)))
          ?.value === this.reads[id];
      if (
        remaining > 0 &&
        remaining <= PASSIVE_REFRESH_MS &&
        (current || this.pending.has(id))
      ) {
        delay = Math.min(delay, remaining);
      } else if (!this.pending.has(id)) {
        void this.load(id);
      }
    }
    this.timer = window.setTimeout(this.refresh, delay);
  };

  private cleanup: (() => void)[] = [];

  static styles = [
    unsafeCSS(consoleStyles),
    reducedMotionStyles,
    trendStyles,
    css`
      :host {
        display: block;
        container-type: inline-size;
      }
      :host([hidden]) {
        display: none;
      }
      ul.rows {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      ul.rows > li {
        background: var(--console-surface);
      }
      ul.rows > li:first-child,
      ul.rows > li:has(.line.open),
      ul.rows > li:has(.line.open) + li {
        border-start-start-radius: var(--sl-border-radius-large);
        border-start-end-radius: var(--sl-border-radius-large);
      }
      ul.rows > li:last-child,
      ul.rows > li:has(+ li .line.open) {
        border-end-start-radius: var(--sl-border-radius-large);
        border-end-end-radius: var(--sl-border-radius-large);
      }
      ul.rows > li:has(.line.open) {
        margin-block: var(--sl-spacing-medium);
        border-radius: var(--sl-border-radius-large);
      }
      ul.rows > li + li {
        border-top: 1px solid var(--console-hairline);
      }
      ul.rows > li:has(.line.open),
      ul.rows > li:has(.line.open) + li {
        border-top: none;
      }
      .line.open {
        border-bottom: 1px solid var(--sl-color-neutral-300);
        margin-bottom: var(--sl-spacing-small);
      }
      .line.open .name {
        color: var(--console-link-color);
      }
      button.head,
      .manage .cells {
        display: grid;
        grid-template-columns:
          1.25rem minmax(6.5rem, 8rem) minmax(7rem, 10rem) 6.5rem
          minmax(0, 1fr);
        align-items: center;
        column-gap: var(--sl-spacing-medium);
        inline-size: 100%;
        min-height: 3.25rem;
        box-sizing: border-box;
        padding: var(--sl-spacing-x-small) var(--sl-spacing-large);
        font: inherit;
        font-size: var(--console-text-body);
        color: inherit;
        text-align: start;
        background: none;
        border: 0;
        border-radius: var(--sl-border-radius-large);
      }
      button.head {
        cursor: pointer;
      }
      .line {
        display: flex;
        align-items: center;
      }
      .line button.head,
      .manage .cells {
        flex: 1 1 0;
        min-inline-size: 0;
        padding-inline-end: var(--sl-spacing-medium);
      }
      .line sl-button {
        flex: none;
      }
      .line:not(.manage):hover {
        background: var(--console-hover-tint);
        border-radius: var(--sl-border-radius-large);
      }
      /* Something here needs a person. The row keeps its place. */
      .mark {
        display: inline-block;
        inline-size: 6px;
        block-size: 6px;
        border-radius: 50%;
        background: var(--sl-color-warning-500);
        margin-inline-end: var(--sl-spacing-x-small);
        vertical-align: middle;
      }
      .needs .sentence {
        color: inherit;
      }
      button.head:focus-visible {
        outline: 2px solid var(--sl-color-primary-500);
        outline-offset: -2px;
      }
      .icon {
        color: var(--console-meta-color);
        display: flex;
      }
      .name {
        font-weight: 600;
        font-size: var(--console-text-card-title);
      }
      .figure {
        overflow-wrap: anywhere;
        display: flex;
        flex-direction: column;
        font-variant-numeric: tabular-nums;
        font-weight: 600;
        min-width: 0;
      }
      .figure .sub {
        font-weight: 400;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .sentence {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        min-width: 0;
        overflow-wrap: anywhere;
      }
      /* Last on every row, after the button, so the column never moves. The
         row's own button is the control; this is only a larger target. */
      .chevron {
        flex: none;
        box-sizing: content-box;
        inline-size: 1rem;
        padding-block: var(--sl-spacing-small);
        padding-inline: var(--sl-spacing-medium) var(--sl-spacing-large);
        text-align: center;
        color: var(--console-meta-color);
        cursor: pointer;
      }
      .chevron span {
        display: inline-block;
        transition: transform 120ms ease;
      }
      .open .chevron span {
        transform: rotate(90deg);
      }
      .body {
        padding: 0 var(--sl-spacing-large) var(--sl-spacing-medium);
      }
      /* Usage, Activity and Compliance carry the most facts: give the open
         body room under its head and a calm end before the next row. */
      .body.roomy {
        padding-block: var(--sl-spacing-small) var(--sl-spacing-large);
      }
      .manage a {
        flex: none;
        margin-inline-end: var(--sl-spacing-large);
        color: var(--console-link-color);
        font-size: var(--console-text-body);
        text-decoration: underline;
      }
      .manage sl-icon {
        color: var(--console-meta-color);
      }
      @media (max-width: 767px), (pointer: coarse) {
        .manage a,
        .row-error button {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
        }
      }
      .row-error {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        min-height: 3.25rem;
        padding: var(--sl-spacing-x-small) var(--sl-spacing-large);
        font-size: var(--console-text-body);
      }
      .row-error .name {
        min-width: 8rem;
      }
      .row-error button {
        font: inherit;
        color: var(--console-link-color);
        background: none;
        border: 0;
        padding: 0;
        cursor: pointer;
        text-decoration: underline;
        min-height: 2rem;
      }
      @media (max-width: 767px), (pointer: coarse) {
        .row-error button {
          min-height: 44px;
        }
      }
      /* A reserved row: same height as a closed row, no spinner. */
      ul.rows:not(:has(.head, .manage, .row-error)) {
        display: var(--briefing-placeholder-display, block);
      }
      .reserved {
        display: grid;
        grid-template-columns: 1.25rem 8rem 8rem 6.5rem minmax(0, 1fr);
        align-items: center;
        column-gap: var(--sl-spacing-medium);
        min-height: 3.25rem;
        box-sizing: border-box;
        padding: var(--sl-spacing-x-small) var(--sl-spacing-large);
      }
      .reserved span.bar {
        display: block;
        block-size: 0.8em;
        background: var(--sl-color-neutral-100);
        border-radius: var(--sl-border-radius-medium);
      }
      .reserved span.bar.wide {
        inline-size: 70%;
      }
      .notice {
        margin: 0 var(--sl-spacing-medium) var(--sl-spacing-small);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .reserved.usage,
      .reserved.activity {
        align-content: start;
        grid-auto-rows: 2rem;
        padding-top: var(--sl-spacing-small);
      }
      .reserved.usage {
        min-height: 12rem;
      }
      .reserved.activity {
        min-height: 23rem;
      }
      .reserved.usage:after,
      .reserved.activity:after {
        content: '';
        grid-column: 1/-1;
        background: var(--sl-color-neutral-100);
        height: 0.75rem;
        width: 70%;
        align-self: center;
        box-shadow:
          0 2rem var(--sl-color-neutral-100),
          0 4rem var(--sl-color-neutral-100),
          0 6rem var(--sl-color-neutral-100);
      }
      /* Medium: headline and trend stay together, the sentence wraps. */
      @container (max-width: 52rem) {
        button.head,
        .manage .cells {
          grid-template-columns:
            1.25rem minmax(6rem, 8rem) minmax(0, 1fr)
            6.5rem;
          row-gap: 2px;
        }
        .sentence {
          grid-column: 2 / 5;
          grid-row: 2;
        }
        .reserved {
          grid-template-columns: 1.25rem 8rem minmax(0, 1fr) 6.5rem;
        }
        .reserved span.bar.wide {
          display: none;
        }
      }
      /* Narrow: name, number and trend above the sentence. */
      @container (max-width: 30rem) {
        .manage a {
          grid-area: 1 / 2;
          align-self: center;
          margin-inline: var(--sl-spacing-small) var(--sl-spacing-medium);
        }
        button.head,
        .manage .cells {
          grid-template-columns: max-content minmax(0, 1fr) 4.5rem;
          column-gap: var(--sl-spacing-x-small);
          padding-inline: var(--sl-spacing-medium);
          min-height: 44px;
        }
        .icon {
          display: none;
        }
        .sentence {
          grid-column: 1 / 4;
        }
        .line {
          display: grid;
          grid-template-columns: minmax(0, 1fr) auto;
          align-items: start;
        }
        .line button.head,
        .manage .cells {
          padding-inline-end: 0;
        }
        .line .chevron {
          grid-area: 1 / 2;
          padding-inline: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        }
        .line sl-button {
          --sl-input-height-small: 44px;
          grid-column: 1 / -1;
          justify-self: start;
          margin: 0 var(--sl-spacing-medium) var(--sl-spacing-x-small);
        }
        .figure {
          overflow-wrap: anywhere;
        }
        .reserved {
          grid-template-columns: 7rem minmax(0, 1fr) 4rem;
          column-gap: var(--sl-spacing-x-small);
        }
        .reserved.usage {
          min-height: 21rem;
        }
        .body,
        .row-error,
        .reserved {
          padding-inline: var(--sl-spacing-medium);
        }
        .trend {
          inline-size: 4.5rem;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.abort = new AbortController();
    this.visit = briefingVisit();
    this.openLocal = { ...this.visit?.open };
    this.refused = this.visit?.refused;
    this.notice = '';
    const requested = this.pinned?.tab;
    if (
      requested === 'gateway' ||
      requested === 'activity' ||
      requested === 'delivery' ||
      requested === 'inventory'
    ) {
      if (!this.visit?.back) this.focusSection = requested;
      this.openLocal = { [requested]: true, ...this.openLocal };
    }
    this.unit = initialUnit(getConsolePreferences().usage_unit);
    const cache = currentConsoleSession()?.cache;
    if (cache)
      this.cleanup.push(
        cache.onDispose(() => {
          this.stop();
          this.visit = undefined;
          this.openLocal = {};
          this.refused = undefined;
          this.notice = '';
          this.limitsOpen = false;
          this.filtered = {};
          this.reads = {};
          this.status = {};
        })
      );
    // Another tab or the switch saved a choice: follow the saved unit
    // unless this page is saving its own.
    this.cleanup.push(
      subscribeConsolePreferences(() => {
        if (this.abort.signal.aborted) return;
        this.requestUpdate();
        const saved = getConsolePreferences().usage_unit;
        if (
          !this.savingUnit &&
          (saved === 'dollars' || saved === 'tokens') &&
          saved !== this.unit
        ) {
          this.unit = saved;
          void this.load('usage');
        }
      })
    );
    this.phone.addEventListener('change', this.resize);
    this.refresh();
    window.addEventListener('focus', this.refresh);
    document.addEventListener('visibilitychange', this.refresh);
  }

  private stop(): void {
    this.phone.removeEventListener('change', this.resize);
    window.clearTimeout(this.timer);
    this.nextRead.clear();
    window.removeEventListener('focus', this.refresh);
    document.removeEventListener('visibilitychange', this.refresh);
    this.abort.abort();
    for (const request of this.pending.values()) request.abort();
    this.pending.clear();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.stop();
    for (const release of this.cleanup.splice(0)) release();
  }

  protected willUpdate(changed: Map<PropertyKey, unknown>): void {
    if (changed.has('range') && changed.get('range') !== undefined) {
      this.reads = {};
      this.filtered = {};
      this.loadAll();
    }
  }

  protected updated(changed: Map<PropertyKey, unknown>): void {
    if (this.focusSection) {
      const header = this.renderRoot.querySelector<HTMLElement>(
        `[data-section="${this.focusSection}"] :is(button.head, .manage a, .row-error button)`
      );
      if (header) {
        this.focusSection = undefined;
        header.focus({ preventScroll: true });
        header.scrollIntoView({ block: 'center' });
      } else if (this.status[this.focusSection] === 'ready') {
        this.notice = 'No results for this saved view in the selected range.';
        this.focusSection = undefined;
      }
    }
    if (changed.has('reads') || changed.has('status')) this.announce();
  }

  // Navigation hints describe earlier activity. Only the independent
  // projections can authorize personal evidence and newly populated rows.
  get permitted(): readonly BriefingSectionId[] {
    return BRIEFING_SECTIONS;
  }

  private get manageDelivery(): boolean {
    const details = this.reads.delivery?.details as DeliveryDetails | undefined;
    return details?.can_manage === true;
  }

  private loadAll(): void {
    if (this.abort.signal.aborted) return;
    for (const id of this.permitted) void this.load(id);
  }

  private filters(id: BriefingSectionId): Record<string, string> {
    return id === 'usage' ? { unit: this.unit } : {};
  }

  /** One independent read. A slow or failed row never holds up another. */
  async load(id: BriefingSectionId): Promise<void> {
    if (this.abort.signal.aborted) return;
    this.pending.get(id)?.abort();
    const request = new AbortController();
    this.pending.set(id, request);
    this.nextRead.set(id, Date.now() + PASSIVE_REFRESH_MS);
    const { signal } = request;
    const range = this.range;
    try {
      const { hit, refresh } = readSection<AnyRead>(
        currentConsoleSession()?.cache,
        id,
        range,
        this.filters(id),
        signal
      );
      if (hit) {
        this.reads = { ...this.reads, [id]: hit };
        this.status = { ...this.status, [id]: 'ready' };
      } else if (!this.reads[id])
        this.status = { ...this.status, [id]: 'loading' };
      const fresh = await refresh;
      if (signal.aborted || range !== this.range) return;
      this.reads = { ...this.reads, [id]: fresh };
      this.status = { ...this.status, [id]: 'ready' };
    } catch (error) {
      if (signal.aborted) return;
      if ([401, 403, 409, 422].includes(readStatus(error) ?? 0)) {
        const reads = { ...this.reads };
        delete reads[id];
        this.reads = reads;
        currentConsoleSession()?.cache.invalidate('console.briefing.' + id);
      }
      this.status = { ...this.status, [id]: 'error' };
    } finally {
      if (this.pending.get(id) === request) this.pending.delete(id);
    }
  }

  private recheck(id: BriefingSectionId): void {
    const reads = { ...this.reads };
    delete reads[id];
    this.filtered = { ...this.filtered, [id]: undefined };
    this.reads = reads;
    this.retry(id);
  }

  private retry(id: BriefingSectionId): void {
    this.status = { ...this.status, [id]: 'loading' };
    void this.load(id);
  }

  private isOpen(id: BriefingSectionId): boolean {
    return (
      this.openLocal[id] ??
      getConsolePreferences().sections?.[id] ??
      DEFAULT_OPEN[id]
    );
  }

  /** A failed preference write must not undo the current visit's choice. */
  private async toggle(id: BriefingSectionId): Promise<void> {
    const next = !this.isOpen(id);
    const revision = (this.toggleRevision.get(id) ?? 0) + 1;
    this.toggleRevision.set(id, revision);
    const { signal } = this.abort;
    this.openLocal = { ...this.openLocal, [id]: next };
    this.refused = undefined;
    if (this.visit) {
      this.visit.open[id] = next;
      this.visit.refused = undefined;
    }
    if (!next) this.filtered = { ...this.filtered, [id]: undefined };
    this.notice = '';
    if (!getConsolePreferences().scope) return;
    try {
      await updateConsolePreferences({ sections: { [id]: next } });
      if (signal.aborted || this.toggleRevision.get(id) !== revision) return;
      if (this.visit) delete this.visit.open[id];
      const local = { ...this.openLocal };
      delete local[id];
      this.openLocal = local;
    } catch {
      if (signal.aborted || this.toggleRevision.get(id) !== revision) return;
      this.refused = id;
      if (this.visit) this.visit.refused = id;
    }
  }

  /** Change the unit at once, then save it; restore on refusal. */
  private async changeUnit(unit: UsageUnit): Promise<void> {
    if (unit === this.unit || this.savingUnit) return;
    const before = this.unit;
    this.unit = unit;
    this.savingUnit = true;
    void this.load('usage');
    try {
      if (getConsolePreferences().scope)
        await updateConsolePreferences({ usage_unit: unit });
    } catch {
      if (!this.isConnected || this.abort.signal.aborted) return;
      this.unit = getConsolePreferences().usage_unit ?? before;
      void this.load('usage');
      this.notice = 'Could not save the unit. Showing your saved choice.';
    } finally {
      this.savingUnit = false;
    }
  }

  private announce(): void {
    const permitted = this.permitted;
    const settled = permitted.every(
      (id) => this.status[id] === 'ready' || this.status[id] === 'error'
    );
    const stamps = Object.values(this.reads)
      .map((r) => r?.as_of)
      .filter((v): v is string => !!v)
      .sort();
    const shown = permitted.filter((id) => this.shown(id)).length;
    this.hidden = settled && shown === 0;
    this.dispatchEvent(
      new CustomEvent<BriefingUpdate>('briefing-updated', {
        detail: { asOf: stamps[stamps.length - 1] ?? null, settled, shown },
        bubbles: true,
        composed: true,
      })
    );
  }

  private get traffic(): BriefingSection<GatewayDetails> | undefined {
    const gateway = this.reads.gateway;
    return gateway?.visible &&
      gateway.scope === this.reads.activity?.scope &&
      gateway.range === this.range
      ? (gateway as BriefingSection<GatewayDetails>)
      : undefined;
  }

  private text(id: BriefingSectionId, read: AnyRead): RowText {
    switch (id) {
      case 'usage':
        return usageText(
          read as BriefingSection<UsageDetails>,
          this.unit,
          this.rights(read as BriefingSection<UsageDetails>)
        );
      case 'activity': {
        const feed = activityText(
          read as unknown as BriefingSection<ActivityDetails, ActivityItem>
        );
        const traffic = this.traffic;
        const model = traffic?.details.planes?.model;
        if (!traffic || !model?.requests) return feed;
        const summary = gatewayText(traffic);
        return {
          headline: read.visible
            ? feed.headline
            : plural(model.requests, 'request'),
          sub: read.visible
            ? plural(model.requests, 'model request')
            : undefined,
          sentence: [
            feed.action ? feed.sentence : '',
            model.failed
              ? summary.sentence
              : feed.action
                ? ''
                : 'No model requests failed.',
          ]
            .join(' ')
            .trim(),
          action: summary.action ?? feed.action,
        };
      }
      case 'delivery':
        return deliveryText(
          read as unknown as BriefingSection<DeliveryDetails, DeliveryItem>
        );
      case 'compliance':
        return complianceText(
          read as unknown as BriefingSection<ComplianceDetails, ComplianceItem>,
          (item) => this.checkFix(item, read)
        );
      case 'gateway': {
        const { active_keys, planes } = (
          read as BriefingSection<GatewayDetails>
        ).details;
        return {
          headline:
            active_keys == null
              ? ''
              : active_keys + ' active ' + (active_keys === 1 ? 'key' : 'keys'),
          sentence: [
            planes?.model ? 'Model gateway' : '',
            planes?.tool ? 'Tool firewall' : '',
          ]
            .filter(Boolean)
            .join(' · '),
        };
      }
      default:
        return inventoryText(read as BriefingSection<InventoryDetails>);
    }
  }

  private rights(read: BriefingSection<UsageDetails>): RowRights {
    const permissions = currentConsoleSession()?.permissions;
    const navigation = getNavigation();
    const pricing =
      permissions !== undefined &&
      hasPermission(permissions, 'view_cost') &&
      (!navigation || !!navigation.children.spend?.includes('spend'));
    return {
      budgets: read.details.can_manage === true,
      pricing,
      // The server knows whether this account can enter a price at all.
      prices: pricing && read.details.can_set_prices === true,
    };
  }

  /** Where a compliance finding is put right, when this person may do it. */
  private checkFix(
    item: ComplianceItem,
    read: AnyRead
  ): Omit<RowAction, 'label'> | null {
    const permissions = currentConsoleSession()?.permissions;
    const target = checkTarget(item, read);
    if (target.action)
      return (this.reads.usage?.details as UsageDetails | undefined)?.can_manage
        ? { run: 'limits' }
        : null;
    if (
      !target.href ||
      permissions === undefined ||
      !hasPermission(permissions, 'manage_agents')
    )
      return null;
    return { href: target.href };
  }

  /** Do what the row's button says, here on Home. */
  private async act(id: BriefingSectionId, action: RowAction): Promise<void> {
    if (action.run === 'limits') {
      this.limitsOpen = true;
      return;
    }
    // Opened for this visit: looking at a cause is not a saved choice.
    if (!this.isOpen(id)) {
      this.openLocal = { ...this.openLocal, [id]: true };
      if (this.visit) this.visit.open[id] = true;
    }
    await this.updateComplete;
    if (action.run === 'failures')
      await this.renderRoot
        .querySelector<BriefingActivity>('briefing-activity')
        ?.showFailures();
    else
      await this.renderRoot
        .querySelector('briefing-activity')
        ?.shadowRoot?.querySelector<BriefingGateway>(
          'briefing-gateway[traffic]'
        )
        ?.showCauses();
  }

  private actionButton(id: BriefingSectionId, action: RowAction) {
    return action.href
      ? html`<sl-button
          size="small"
          href=${action.href}
          aria-describedby=${`say-${id}`}
          >${action.label}</sl-button
        >`
      : html`<sl-button
          size="small"
          aria-describedby=${`say-${id}`}
          @click=${() => void this.act(id, action)}
          >${action.label}</sl-button
        >`;
  }

  /** Only warm a local route module, without running its action or guard. */
  private warmLink(event: Event): void {
    if (this.abort.signal.aborted || !currentConsoleSession()?.enabled) return;
    const link = event
      .composedPath()
      .find(
        (node): node is HTMLAnchorElement => node instanceof HTMLAnchorElement
      );
    const href = link?.getAttribute('href');
    if (href?.startsWith('/console/')) warmDestination(href);
  }

  private body(id: BriefingSectionId, read: AnyRead) {
    switch (id) {
      case 'usage':
        return html`<briefing-usage
          .data=${read}
          .unit=${this.unit}
          ?saving=${this.savingUnit}
          @unit-change=${(e: CustomEvent<UsageUnit>) =>
            void this.changeUnit(e.detail)}
          @configure-limits=${() => (this.limitsOpen = true)}
        ></briefing-usage>`;
      case 'activity':
        return html`<briefing-activity
          .gateway=${this.traffic}
          .selection=${this.pinned?.tab === id ? this.pinned.filters.options : undefined}
          .agentCount=${(this.reads.inventory?.details as InventoryDetails | undefined)?.counts?.agents ?? 0}
          @feed-summary=${(e: CustomEvent<AnyRead>) => (this.filtered = { ...this.filtered, activity: e.detail })}
          @refresh-feed=${() => void this.load('activity')}
          @feed-denied=${() => this.recheck('activity')}
          .data=${read}
          .range=${this.range}
        ></briefing-activity>`;
      case 'delivery':
        return html`<briefing-delivery
          .selection=${this.pinned?.tab === id ? this.pinned.filters.options : undefined}
          @feed-summary=${(e: CustomEvent<AnyRead>) => (this.filtered = { ...this.filtered, delivery: e.detail })}
          @refresh-feed=${() => void this.load('delivery')}
          @feed-denied=${() => this.recheck('delivery')}
          .data=${read}
          .range=${this.range}
          .manageHref=${this.manageDelivery ? '/console/delivery' : null}
        ></briefing-delivery>`;
      case 'compliance':
        return html`<briefing-compliance
          .data=${read}
          ?can-manage-budgets=${!!(this.reads.usage?.details as UsageDetails | undefined)?.can_manage}
          @configure-limits=${() => (this.limitsOpen = true)}
        ></briefing-compliance>`;
      case 'gateway':
        return html`<briefing-gateway .data=${read}></briefing-gateway>`;
      default:
        return html`<briefing-inventory
          ?defer-rows=${!this.toggleRevision.has(id) && this.pinned?.tab !== id}
          .selection=${this.pinned?.tab === id ? this.pinned.filters.options : undefined}
          @retry-counts=${() => void this.load('inventory')}
          .data=${read}
          .range=${this.range}
        ></briefing-inventory>`;
    }
  }

  private shown(id: BriefingSectionId): boolean {
    return (
      (id === 'activity' && !!this.traffic?.details.planes?.model?.requests) ||
      rowShown(id, this.reads[id], this.status[id], this.manageDelivery)
    );
  }

  private row(id: BriefingSectionId) {
    const status = this.status[id];
    const read = this.reads[id];
    if (!this.shown(id)) return nothing;
    if (status === 'error' && !read?.visible)
      return html`<li data-section=${id}>
        <div class="row-error" role="alert">
          <span class="icon"
            ><sl-icon name=${ICONS[id]} aria-hidden="true"></sl-icon
          ></span>
          <span class="name">${NAMES[id]}</span>
          <span>This section could not load.</span>
          <button @click=${() => this.retry(id)}>Retry ${NAMES[id]}</button>
        </div>
      </li>`;
    if (!read)
      return html`<li data-section=${id} aria-busy="true">
        <div
          class="reserved ${this.isOpen(id) ? id : ''}"
          aria-label=${`Loading ${NAMES[id]}`}
        >
          <span class="icon"
            ><sl-icon name=${ICONS[id]} aria-hidden="true"></sl-icon
          ></span>
          <span class="name">${NAMES[id]}</span>
          <span class="bar"></span>
          <span class="bar"></span>
          <span class="bar wide"></span>
        </div>
      </li>`;
    const open = this.isOpen(id);
    const summary = open && read.visible ? (this.filtered[id] ?? read) : read;
    // A filter inside the row changes its figures, not what needs doing.
    const text = {
      ...this.text(id, summary),
      action: this.text(id, read).action,
    };
    const body = `briefing-body-${id}`;
    const series =
      id === 'gateway'
        ? undefined
        : id === 'activity' && !read.visible
          ? this.traffic?.series
          : id === 'usage'
            ? usageSeries(read as BriefingSection<UsageDetails>, this.unit)
            : summary.series;
    const measure =
      id === 'usage' && this.unit === 'tokens'
        ? 'Tokens'
        : id === 'activity' && !read.visible
          ? 'Model requests'
          : id === 'activity' && summary.unit === 'cases'
            ? 'Cases'
            : MEASURE[id];
    if (
      id === 'delivery' &&
      !read.visible &&
      this.manageDelivery &&
      status !== 'error'
    )
      return html`<li data-section="delivery">
        <div class="line manage">
          <div class="cells">
            <span class="icon"
              ><sl-icon name="send" aria-hidden="true"></sl-icon
            ></span>
            <span class="name">Delivery</span>
            <span class="figure"></span>
            <span></span>
            <span class="sentence">${text.sentence}</span>
          </div>
          <a href="/console/delivery">Manage delivery</a>
        </div>
      </li>`;
    return html`<li
      data-section=${id}
      aria-busy=${status === 'loading' ? 'true' : 'false'}
    >
      <div class=${`line${text.action ? ' needs' : ''}${open ? ' open' : ''}`}>
        <button
          class="head"
          aria-expanded=${open ? 'true' : 'false'}
          aria-controls=${body}
          @click=${() => this.toggle(id)}
        >
          <span class="icon"
            ><sl-icon name=${ICONS[id]} aria-hidden="true"></sl-icon
          ></span>
          <span class="name">${NAMES[id]}</span>
          <span class="figure"
            ><span>${text.headline}</span>${
              text.sub ? html`<span class="sub">${text.sub}</span>` : nothing
            }</span
          >
          ${id === 'gateway' ? html`<span aria-hidden="true"></span>` : renderTrend(series, id === 'usage' ? usageChartLabel(read as BriefingSection<UsageDetails>, this.unit) : trendLabel(measure, series, read.range))}
          <span class="sentence" id=${`say-${id}`}
            >${text.action ? html`<span class="mark" role="img" aria-label="Needs attention"></span>` : nothing}${text.sentence}</span
          >
        </button>
        ${text.action ? this.actionButton(id, text.action) : nothing}
        <span class="chevron" aria-hidden="true" @click=${() => this.toggle(id)}
          ><span>›</span></span
        >
      </div>
      ${this.refused === id ? html`<p class="notice" role="status">Could not remember ${NAMES[id]} ${open ? 'open' : 'closed'}. This choice applies only to this visit.</p>` : nothing}
      ${
        status === 'error'
          ? html`<div class="row-error" role="status">
              Last read ${new Date(read.as_of).toLocaleString()}. Could not
              refresh.
              <button @click=${() => this.retry(id)}>Retry ${NAMES[id]}</button>
            </div>`
          : nothing
      }
      ${disclose(
        open,
        () =>
          html`<div
            class=${ROOMY.has(id) ? 'body roomy' : 'body'}
            id=${body}
            role="region"
            aria-label=${`${NAMES[id]}, ${RANGE_LABEL[read.range]}`}
          >
            ${this.body(id, read)}
          </div>`
      )}
    </li>`;
  }

  render() {
    // On a phone put an empty management shortcut after the measured
    // sections. Keep reading order and keyboard order identical.
    const order =
      this.phone.matches && this.reads.delivery?.visible === false
        ? [
            ...this.permitted.filter((id) => id !== 'delivery'),
            'delivery' as const,
          ]
        : this.permitted;
    return html`<ul
        class="rows"
        aria-label="Briefing"
        @focusin=${this.warmLink}
        @pointerover=${this.warmLink}
      >
        ${repeat(
          order,
          (id) => id,
          (id) => this.row(id)
        )}
      </ul>
      ${
        this.notice
          ? html`<p class="notice" role="status">${this.notice}</p>`
          : nothing
      }
      ${
        this.limitsOpen
          ? html`<budget-limits-dialog
              open
              billingEnabled
              @budget-limits-hide=${() => (this.limitsOpen = false)}
              @budget-policies-changed=${() => {
                currentConsoleSession()?.cache.invalidate(
                  'console.briefing.usage',
                  'console.briefing.compliance'
                );
                void this.load('usage');
                void this.load('compliance');
              }}
            ></budget-limits-dialog>`
          : nothing
      }`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'briefing-sections': BriefingSections;
  }
}
