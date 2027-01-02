/**
 * The common case frame of the new console: approval, run and session.
 *
 * All three share the breadcrumb, a one-sentence title, one state chip with
 * its facts, the primary action on the right, the "In this case" column and
 * the Record line. Only approvals and runs draw the vertical chain; a
 * session fills the main column with its reader (the `reader` slot).
 *
 * The frame paints its labels at once (skeleton), keeps them in place when
 * the data arrives, and never covers content with a spinner. Page bodies own
 * their data: this element renders what it is given.
 */
import { agentMarkdownCss } from '../utils/markdown';
import { pageCrumb } from './page-crumb';
import { pageFrameStyles } from '../styles/page-frame';
import {
  css,
  html,
  LitElement,
  nothing,
  unsafeCSS,
  type TemplateResult,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import consoleStyles from '../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../styles/reduced-motion';
import type { CaseKind, CaseLink, CaseRecord } from '../work-case-api';
import { CHAIN_LABELS } from '../case-labels';
import { retentionText } from '../work-case-api';
import { focusConsoleHeading } from '../console-transition';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';

export type ChipTone = 'ok' | 'warn' | 'bad' | 'info' | '';

export interface CaseStep {
  /** Stable id for deep links and tests. */
  id: string;
  label: string;
  body: TemplateResult | string;
  tone?: 'ok' | 'warn' | 'bad';
  /** Mark an inapplicable step as unavailable rather than dropping it. */
  unavailable?: boolean;
}

export interface CaseTab {
  id: string;
  label: string;
}

export { CHAIN_LABELS };

const LINK_ICONS: Record<string, string> = {
  agent: 'robot',
  approval: 'clipboard-check',
  person: 'person',
  tool: 'wrench',
  rule: 'shield',
  flow: 'diagram-3',
  model: 'cpu',
  repository: 'git',
  session: 'chat-square',
  run: 'play',
  review: 'box-arrow-up-right',
};

const CHIP_VARIANT: Record<ChipTone, string> = {
  ok: 'success',
  warn: 'warning',
  bad: 'danger',
  info: 'primary',
  '': 'neutral',
};

/** Below this the "In this case" column folds into a disclosure. */
const MEDIUM = '(max-width: 1099px)';
/** Below this a decision follows the call it is about. */
const NARROW = '(max-width: 767px)';

@customElement('work-case')
export class WorkCase extends LitElement {
  @property({ reflect: true }) kind: CaseKind = 'approval';
  @property() crumb = '';
  @property() crumbHref = '';
  @property() heading = '';
  @property() chip = '';
  @property() chipTone: ChipTone = '';
  @property({ attribute: false }) facts: string[] = [];
  @property({ attribute: false }) condensedFact = '';
  /** Why it failed or stopped. The chain that says so is further down. */
  @property() cause = '';
  /** What the state means for the person, under the heading at every width. */
  @property() note = '';
  @property({ attribute: false }) steps: CaseStep[] = [];
  @property({ attribute: false }) links: CaseLink[] = [];
  @property({ attribute: false }) record?: CaseRecord;
  /** The case record read failed, so the record line can say why. */
  @property({ type: Boolean }) recordFailed = false;
  @property({ attribute: false }) tabs: CaseTab[] = [];
  @property() tab = '';
  @property({ type: Boolean }) loading = false;
  /** One sentence; the frame keeps whatever content it already has. */
  @property() error = '';
  @property() empty = '';
  @property() noAccess = '';
  /** What the person can do instead; the same for hidden and missing cases. */
  @property() noAccessHelp = 'Ask an admin for access.';
  /**
   * A plain way out of the no-access state, which a compact window needs
   * because it has no breadcrumb. Never names the refused case.
   */
  @property({ attribute: false }) noAccessLink?: {
    href: string;
    label: string;
  };
  @property({ attribute: false }) retry?: () => void;
  /**
   * A session window: no breadcrumb, no "In this case" column and a compact
   * header. The host puts a link back to the full console in `actions`.
   */
  @property({ type: Boolean, reflect: true }) compact = false;
  /**
   * On a phone, one line for the header while the person reads or writes
   * below it. "Details" asks the host for the whole header again.
   */
  @property({ type: Boolean, reflect: true }) condensed = false;
  /**
   * Where the page actions sit. A decision follows the call on a phone, and
   * at every width when it needs a form, so the two are read in order.
   */
  @property({ attribute: false }) actionsAt:
    'header' | 'narrow-decision' | 'decision' = 'header';
  @state() private medium = false;
  @state() private narrow = false;
  /** The heading is longer than two lines and is currently cut. */
  @state() private titleClamped = false;
  /** The person asked to see the whole heading. */
  @state() private titleOpen = false;
  private titleObserver?: ResizeObserver;
  /** Whether the loaded title has had its one chance to take focus. */
  private headingFocused = false;

  private query?: MediaQueryList;
  private readonly onMedia = (event: MediaQueryListEvent | MediaQueryList) => {
    this.medium = event.matches;
  };
  private narrowQuery?: MediaQueryList;
  private readonly onNarrow = (event: MediaQueryListEvent | MediaQueryList) => {
    this.narrow = event.matches;
  };

  static styles = [
    unsafeCSS(consoleStyles),
    reducedMotionStyles,
    // The Result step of a run draws the agent's report in this root.
    unsafeCSS(agentMarkdownCss),
    css`
      :host {
        display: block;
      }
      .page-top {
        margin-bottom: var(--sl-spacing-medium);
      }
      /*
       * A session's title can be its whole first message. Two lines keep
       * the tabs on the first screen; the heading text stays whole for
       * assistive technology and "Show full title" reveals it on screen.
       */
      h1 .title-text {
        display: -webkit-box;
        -webkit-box-orient: vertical;
        -webkit-line-clamp: 2;
        line-clamp: 2;
        overflow: hidden;
      }
      h1.open .title-text {
        display: block;
        -webkit-line-clamp: unset;
        line-clamp: none;
        overflow: visible;
      }
      .title-toggle {
        background: none;
        border: none;
        padding: 0;
        margin: 0 0 6px;
        justify-self: start;
        text-align: start;
        min-height: 24px;
        color: var(--console-link-color);
        font: inherit;
        font-size: var(--console-text-meta);
        cursor: pointer;
      }
      .title-toggle:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: 2px;
        border-radius: 2px;
      }
      @media (pointer: coarse) {
        .title-toggle {
          min-height: 44px;
        }
      }
      .details-toggle {
        display: none;
      }
      @media (max-width: 767px) {
        :host([condensed]) .page-crumb.page-crumb,
        :host([condensed]) .page-head .actions.actions,
        :host([condensed]) .page-head .title-toggle.title-toggle,
        :host([condensed]) .facts > span,
        :host([condensed]) .page-head .cause.cause {
          display: none;
        }
        :host([condensed]) .page-top {
          margin-bottom: var(--sl-spacing-x-small);
        }
        :host([condensed]) .page-head.page-head {
          grid-template-columns: minmax(0, 1fr) auto auto;
          align-items: center;
          gap: 8px;
        }
        :host([condensed]) .page-head.page-head > * > * {
          grid-row: 1;
          grid-column: auto;
        }
        :host([condensed]) .page-head > div > h1 {
          font-size: var(--console-text-body);
        }
        :host([condensed]) h1 .title-text {
          display: block;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
        :host([condensed]) .page-tabs.page-tabs {
          margin-top: 0;
        }
        :host([condensed]) .details-toggle {
          display: inline-flex;
          align-items: center;
          flex-shrink: 0;
          min-height: 44px;
          padding: 0 4px;
          background: none;
          border: none;
          color: var(--console-link-color);
          font: inherit;
          font-size: var(--console-text-meta);
          cursor: pointer;
        }
        :host([condensed]) .details-toggle:focus-visible {
          outline: 2px solid var(--sl-color-primary-600);
          outline-offset: -2px;
        }
      }
      .no-access-link {
        color: var(--console-link-color);
      }
      .facts > span,
      .condensed-fact {
        overflow-wrap: anywhere;
      }
      .facts {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 4px;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .cause {
        display: -webkit-box;
        -webkit-box-orient: vertical;
        -webkit-line-clamp: 4;
        overflow: hidden;
        overflow-wrap: anywhere;
        max-width: 90ch;
        margin: var(--sl-spacing-x-small) 0 0;
        font-size: var(--console-text-body);
      }
      .cause.bad {
        color: var(--sl-color-danger-700);
      }
      .note {
        margin: var(--sl-spacing-x-small) 0 0;
        font-size: var(--console-text-body);
        overflow-wrap: anywhere;
      }
      .actions {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 8px;
        flex-shrink: 0;
      }
      .grid {
        display: grid;
        grid-template-columns: minmax(0, 1fr) 300px;
        gap: 16px;
        align-items: start;
      }
      .grid > * {
        min-width: 0;
      }
      :host([compact]) {
        /* A window has no shell gutter of its own. */
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
      }
      :host([compact]) .grid {
        grid-template-columns: minmax(0, 1fr);
      }
      :host([compact]) h1 {
        font-size: var(--console-text-card);
      }
      .card {
        background: var(--console-surface);
        border: var(--console-card-border);
        border-radius: var(--console-card-radius);
        box-shadow: var(--console-card-shadow);
        padding: 16px 18px;
        margin: 0;
      }
      .stack {
        display: flex;
        flex-direction: column;
        gap: 16px;
      }
      .chain {
        list-style: none;
        margin: 0;
        padding: 20px 22px 4px 46px;
      }
      .step {
        position: relative;
        padding-bottom: 20px;
      }
      .step::before {
        content: '';
        position: absolute;
        left: -24px;
        top: 4px;
        width: 9px;
        height: 9px;
        border-radius: 50%;
        background: var(--sl-color-neutral-400);
      }
      .step::after {
        content: '';
        position: absolute;
        left: -20px;
        top: 18px;
        bottom: -1px;
        width: 1px;
        background: var(--sl-color-neutral-200);
      }
      .step:last-child::after {
        display: none;
      }
      .step.ok::before {
        background: var(--sl-color-success-600);
      }
      .step.warn::before {
        background: var(--sl-color-warning-600);
      }
      .step.bad::before {
        background: var(--sl-color-danger-600);
      }
      .step .eyebrow {
        display: block;
        margin-bottom: 4px;
      }
      .step .body {
        color: var(--sl-color-neutral-700);
        line-height: 1.55;
        overflow-wrap: anywhere;
      }
      .run-check .trail-reason {
        display: block;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .run-check + .run-check {
        margin-top: 8px;
      }
      .run-check a {
        display: inline-flex;
        align-items: center;
        max-width: 100%;
      }
      .step.unavailable .body {
        color: var(--console-meta-color);
      }
      .side h2 {
        font-size: var(--console-text-card-title);
        font-weight: 600;
        margin: 0 0 6px;
      }
      .side-obj {
        display: flex;
        align-items: center;
        gap: 10px;
        min-height: 32px;
        font-size: var(--console-text-meta);
        color: var(--sl-color-neutral-700);
        text-decoration: none;
        overflow-wrap: anywhere;
      }
      .side-obj:hover {
        color: var(--sl-color-primary-600);
      }
      .side-obj .grow {
        flex: 1;
      }
      details.side > summary {
        cursor: pointer;
        font-weight: 600;
        list-style-position: inside;
        min-height: 32px;
        display: flex;
        align-items: center;
      }
      nav.tabs {
        display: flex;
        gap: 4px;
        border-bottom: 1px solid var(--sl-color-neutral-200);
        margin-bottom: 0;
        overflow-x: auto;
      }
      nav.tabs button {
        background: none;
        border: 0;
        border-bottom: 2px solid transparent;
        color: var(--console-meta-color);
        font: inherit;
        font-size: var(--console-text-body);
        padding: 8px 12px;
        cursor: pointer;
        white-space: nowrap;
      }
      nav.tabs button[aria-selected='true'] {
        color: var(--sl-color-neutral-900);
        border-bottom-color: var(--sl-color-primary-600);
      }
      .notice {
        margin: 0 0 16px;
        padding: 10px 14px;
        border-radius: var(--sl-border-radius-medium);
        background: var(--sl-color-neutral-100);
        font-size: var(--console-text-body);
        display: flex;
        gap: 12px;
        align-items: center;
        justify-content: space-between;
      }
      .notice.error {
        background: color-mix(
          in srgb,
          var(--sl-color-danger-600) 14%,
          transparent
        );
      }
      .notice button {
        font: inherit;
        background: none;
        border: 1px solid var(--sl-color-neutral-300);
        border-radius: var(--sl-border-radius-medium);
        color: inherit;
        padding: 4px 12px;
        min-height: 32px;
        min-width: 64px;
        cursor: pointer;
      }
      .notice button:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }
      .stroke {
        display: inline-block;
        width: 12em;
        max-width: 100%;
        height: 0.8em;
        border-radius: 4px;
        background: var(--sl-color-neutral-200);
        vertical-align: middle;
      }
      h1 .stroke {
        width: min(12em, 45vw);
        height: 1em;
      }
      /* A decision stays in reach however long the call under it is: in the
         header it holds the top of the page, below a form the bottom. */
      @media (min-width: 768px) {
        .page-top.stay {
          position: sticky;
          top: calc(-1 * var(--console-page-padding-top, 0px));
          z-index: 2;
          margin-top: calc(-1 * var(--console-page-padding-top, 0px));
          padding-top: var(--console-page-padding-top, 0px);
          padding-bottom: var(--sl-spacing-x-small);
          background: var(--console-page);
        }
      }
      .actions.after-form {
        position: sticky;
        bottom: calc(-1 * var(--console-page-padding-bottom, 0px));
        z-index: 2;
        padding-block: var(--sl-spacing-x-small);
        background: var(--console-page);
      }
      @media (max-width: 1099px) {
        .grid {
          grid-template-columns: minmax(0, 1fr);
        }
      }
      @media (max-width: 767px) {
        /* One column, so the bar's place is the end of the whole case. It is
           in the flow there: at the end of the page it covers nothing. */
        .pins {
          display: flex;
          flex-direction: column;
          align-items: stretch;
        }
        .pins .stack {
          display: contents;
        }
        .actions.pinned {
          order: 1;
          position: sticky;
          /* Over the scroller's own padding, down to the navigation. */
          bottom: calc(-1 * var(--console-page-padding-x-compact));
          margin-inline: calc(-1 * var(--console-page-padding-x-compact));
          width: auto;
          z-index: 2;
          box-sizing: border-box;
          flex-wrap: wrap;
          justify-content: flex-end;
          padding: var(--sl-spacing-x-small)
            var(--console-page-padding-x-compact);
          background: var(--console-page-background, var(--sl-color-neutral-0));
          border-top: 1px solid var(--console-hairline);
        }
        .chain {
          padding: 16px 14px 0 34px;
        }
        .step::before {
          left: -18px;
        }
        .step::after {
          left: -14px;
        }
        .card {
          padding: 14px;
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        .side-obj,
        .run-check a,
        details.side > summary,
        nav.tabs button,
        .notice button,
        .crumb a,
        .no-access-link {
          min-height: 44px;
        }
        .crumb a,
        .no-access-link {
          display: inline-flex;
          align-items: center;
        }
        ::slotted([slot='actions']) {
          min-height: 44px;
        }
        /* Buttons a case draws inside a step, such as Inspect model reply. */
        .chain sl-button {
          --sl-input-height-small: 44px;
        }
      }
    `,
    pageFrameStyles,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.query = window.matchMedia?.(MEDIUM);
    if (this.query) {
      this.onMedia(this.query);
      this.query.addEventListener?.('change', this.onMedia);
    }
    this.narrowQuery = window.matchMedia?.(NARROW);
    if (this.narrowQuery) {
      this.onNarrow(this.narrowQuery);
      this.narrowQuery.addEventListener?.('change', this.onNarrow);
    }
  }

  disconnectedCallback(): void {
    this.query?.removeEventListener?.('change', this.onMedia);
    this.narrowQuery?.removeEventListener?.('change', this.onNarrow);
    this.titleObserver?.disconnect();
    this.titleObserver = undefined;
    super.disconnectedCallback();
  }

  protected willUpdate(changed: Map<string, unknown>): void {
    if (changed.has('heading')) this.titleOpen = false;
  }

  protected updated(changed: Map<string, unknown>): void {
    const text = this.renderRoot.querySelector<HTMLElement>('.title-text');
    if (text && typeof ResizeObserver !== 'undefined' && !this.titleObserver) {
      this.titleObserver = new ResizeObserver(() => this.measureTitle());
      this.titleObserver.observe(text);
    }
    if (changed.has('heading') || changed.has('compact'))
      requestAnimationFrame(() => this.measureTitle());
    if (changed.has('heading') || changed.has('noAccess')) this.takeLoadFocus();
  }

  /**
   * On a full load nothing holds focus, so it rests on the page body. Move
   * it to the case title once the title (or the no-access heading) exists.
   * Focus anything else already holds, such as a field or a link the person
   * reached while the case loaded, is left where it is.
   */
  private takeLoadFocus(): void {
    if (this.headingFocused || !(this.heading || this.noAccess)) return;
    this.headingFocused = true;
    const active = document.activeElement;
    if (active && active !== document.body) return;
    const h1 = this.renderRoot.querySelector<HTMLElement>('h1');
    if (h1) focusConsoleHeading(h1);
  }

  /** Whether the two-line clamp hides part of the heading right now. */
  private measureTitle(): void {
    const text = this.renderRoot.querySelector<HTMLElement>('.title-text');
    if (!text || this.titleOpen) return;
    const clamped = text.scrollHeight > text.clientHeight + 1;
    if (clamped !== this.titleClamped) this.titleClamped = clamped;
  }

  private toggleTitle(): void {
    this.titleOpen = !this.titleOpen;
    if (!this.titleOpen)
      void this.updateComplete.then(() => this.measureTitle());
  }

  /** Move focus to the case title (after navigation or a decision). */
  focusHeading(): void {
    this.renderRoot
      .querySelector<HTMLElement>('h1')
      ?.focus({ preventScroll: true });
  }

  private selectTab(id: string): void {
    if (id === this.tab) return;
    this.tab = id;
    this.dispatchEvent(
      new CustomEvent('case-tab', {
        detail: { tab: id },
        bubbles: true,
        composed: true,
      })
    );
  }

  private onTabKey(event: KeyboardEvent): void {
    const keys = ['ArrowLeft', 'ArrowRight', 'Home', 'End'];
    if (!keys.includes(event.key) || !this.tabs.length) return;
    event.preventDefault();
    const index = this.tabs.findIndex((tab) => tab.id === this.tab);
    const last = this.tabs.length - 1;
    const next =
      event.key === 'Home'
        ? 0
        : event.key === 'End'
          ? last
          : event.key === 'ArrowLeft'
            ? index <= 0
              ? last
              : index - 1
            : index >= last
              ? 0
              : index + 1;
    this.selectTab(this.tabs[next]!.id);
    void this.updateComplete.then(() =>
      this.renderRoot
        .querySelector<HTMLElement>(`[data-tab="${this.tabs[next]!.id}"]`)
        ?.focus()
    );
  }

  private stroke(): TemplateResult {
    return html`<span class="stroke" aria-hidden="true"></span>`;
  }

  private renderRecordLine(record: CaseRecord | undefined): TemplateResult {
    if (!record && this.loading) return this.stroke();
    return html`${retentionText(record, this.recordFailed)}${
      record?.can_open && record.href
        ? html` ·
            <a href=${record.href} data-testid="record-link"
              >Open in the audit log</a
            >`
        : record && !record.can_open
          ? html` · <span>Audit log access is needed to open the record.</span>`
          : nothing
    }${
      record?.can_open && record.missing
        ? html` · <span>No audit events name this case yet.</span>`
        : nothing
    }`;
  }

  private renderChain(): TemplateResult | typeof nothing {
    if (this.kind === 'session') return nothing;
    const steps: CaseStep[] = this.steps.length
      ? this.steps
      : CHAIN_LABELS[this.kind]
          .filter((label) => label !== 'Record')
          .map((label) => ({ id: label, label, body: this.stroke() }));
    const record: CaseStep = {
      id: 'record',
      label: 'Record',
      body: this.renderRecordLine(this.record),
    };
    return html`<ol
      class="chain card"
      aria-busy=${this.loading && !this.steps.length}
    >
      ${[...steps, record].map(
        (step) =>
          html`<li
            class="step ${step.tone ?? ''} ${step.unavailable ? 'unavailable' : ''}"
            ?data-skeleton-row=${this.loading && !this.steps.length}
            data-step=${step.id}
          >
            <span class="eyebrow">${step.label}</span>
            <div class="body">${step.body}</div>
          </li>`
      )}
    </ol>`;
  }

  private renderLinks(): TemplateResult {
    const links = this.links.map(
      (link) =>
        html`<a
          class="side-obj"
          href=${link.href}
          target=${link.kind === 'pull_request' ? '_blank' : nothing}
          rel="noreferrer"
          data-kind=${link.kind}
        >
          <sl-icon name=${LINK_ICONS[link.kind] ?? 'link-45deg'}></sl-icon>
          <span class="grow">${link.label}</span>
          <sl-icon name="chevron-right"></sl-icon>
        </a>`
    );
    // Case facts (a session's Asked by, Rules, Result, Cost and Record) sit
    // in the same card above the links, and fold with it below medium.
    const body = html`<slot name="case-blocks"></slot>${
        links.length
          ? links
          : this.loading
            ? html`<div class="side-obj">${this.stroke()}</div>`
            : this.recordFailed || this.error
              ? // A failed read says so; it is not a lack of access.
                html`<div class="meta" data-testid="links-failed">
                  Case details could not load, so related items are not shown.
                </div>`
              : html`<div class="meta">
                  Nothing else in this case is visible to you.
                </div>`
      }`;
    if (this.medium)
      return html`<details class="side card" data-testid="in-this-case">
        <summary>In this case</summary>
        ${body}
      </details>`;
    return html`<section class="side card" data-testid="in-this-case">
      <h2>In this case</h2>
      ${body}
    </section>`;
  }

  private renderTabs(): TemplateResult | typeof nothing {
    if (!this.tabs.length) return nothing;
    return html`<nav
      class="page-tabs"
      role="tablist"
      aria-label="Case views"
      @keydown=${this.onTabKey}
    >
      ${this.tabs.map(
        (tab) =>
          html`<button
            role="tab"
            data-tab=${tab.id}
            aria-selected=${tab.id === this.tab ? 'true' : 'false'}
            tabindex=${tab.id === this.tab ? 0 : -1}
            @click=${() => this.selectTab(tab.id)}
          >
            ${tab.label}
          </button>`
      )}
    </nav>`;
  }

  /** The button goes with the line it opens, so focus moves to the title. */
  private expand = async (): Promise<void> => {
    this.dispatchEvent(
      new CustomEvent('case-expand', { bubbles: true, composed: true })
    );
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('#case-title')?.focus();
  };

  render(): TemplateResult {
    const crumb =
      this.crumb && !this.compact
        ? pageCrumb([{ label: this.crumb, href: this.crumbHref }], 'Case')
        : nothing;
    if (this.noAccess)
      return html`<div class="page-top">
        ${crumb}
        <header class="page-head">
          <div>
            <h1 tabindex="-1">${this.noAccess}</h1>
            <div class="facts page-state" data-testid="no-access-help">
              ${this.noAccessHelp}
            </div>
            ${
              this.noAccessLink
                ? html`<p class="page-below">
                    <a
                      class="no-access-link"
                      data-testid="no-access-link"
                      href=${this.noAccessLink.href}
                      >${this.noAccessLink.label}</a
                    >
                  </p>`
                : nothing
            }
          </div>
        </header>
      </div>`;
    const below =
      this.actionsAt === 'decision' ||
      (this.actionsAt === 'narrow-decision' && this.narrow);
    // On a phone the decision stays in reach: it follows the call in reading
    // order and is drawn at the bottom of the screen while the case scrolls.
    const pinned = this.actionsAt === 'narrow-decision' && this.narrow;
    const actions = html`<div
      class=${pinned ? 'actions pinned page-bar' : below ? 'actions after-form page-bar' : 'actions page-actions'}
    >
      <slot name="actions"></slot>
    </div>`;
    const timeline = !this.tabs.length || this.tab === this.tabs[0]?.id;
    return html`
      <div
        class=${this.actionsAt === 'narrow-decision' ? 'page-top stay' : 'page-top'}
      >
        ${crumb}
        <header class="page-head">
          <div>
            <h1
              tabindex="-1"
              id="case-title"
              class=${this.titleOpen || this.kind === 'approval' ? 'open' : ''}
              title=${this.heading && this.titleClamped && !this.titleOpen ? this.heading : nothing}
            >
              ${
                this.heading
                  ? html`<span class="title-text" data-testid="case-title-text"
                      >${this.heading}</span
                    >`
                  : html`${this.kind === 'run' ? 'Run' : this.kind === 'approval' ? 'Approval' : 'Session'}
                    ${this.stroke()}`
              }
            </h1>
            ${
              this.kind !== 'approval' &&
              this.heading &&
              (this.titleClamped || this.titleOpen)
                ? html`<button
                    type="button"
                    class="title-toggle page-below"
                    aria-controls="case-title"
                    aria-expanded=${this.titleOpen ? 'true' : 'false'}
                    data-testid="case-title-toggle"
                    @click=${this.toggleTitle}
                  >
                    ${this.titleOpen ? 'Show less' : 'Show full title'}
                  </button>`
                : nothing
            }
            <div
              class="facts page-state"
              ?data-skeleton-facts=${this.loading}
              data-testid="case-facts"
            >
              ${
                this.chip
                  ? html`<sl-badge
                      class="chip"
                      pill
                      variant=${CHIP_VARIANT[this.chipTone]}
                      data-testid="case-chip"
                      >${this.chip}</sl-badge
                    >`
                  : this.loading
                    ? this.stroke()
                    : nothing
              }
              ${this.facts.map((fact) => html`<span>· ${fact}</span>`)}
            </div>
            ${
              this.condensed
                ? html`<button
                    type="button"
                    class="details-toggle"
                    aria-expanded="false"
                    data-testid="case-expand"
                    @click=${this.expand}
                  >
                    Details
                  </button>`
                : nothing
            }
            ${this.cause ? html`<p class="cause page-below ${this.chipTone}" data-testid="case-cause">${this.cause}</p>` : nothing}
            ${this.note ? html`<p class="note page-below" role="status" data-testid="case-note">${this.note}</p>` : nothing}
          </div>
          ${below ? nothing : actions}
        </header>
        ${
          this.condensed && this.condensedFact
            ? html`<div class="facts condensed-fact">
                ${this.condensedFact}
              </div>`
            : nothing
        }
        ${this.renderTabs()}
      </div>
      ${
        this.error
          ? html`<div class="notice error" role="alert">
              <span>${this.error}</span>
              ${this.retry ? html`<button @click=${this.retry}>Retry</button>` : nothing}
            </div>`
          : nothing
      }
      ${this.empty ? html`<p class="notice" role="status">${this.empty}</p>` : nothing}
      <div class=${pinned ? 'grid pins' : 'grid'}>
        <div class="stack">
          <div class="stack" data-tab-panel>
            ${
              this.kind === 'approval'
                ? html`<slot name="call"></slot><slot name="intent"></slot
                    ><slot name="decision"></slot>${below ? actions : nothing}`
                : nothing
            }
            ${timeline ? this.renderChain() : nothing}
            ${
              this.kind === 'session'
                ? html`${
                      this.loading
                        ? html`<div class="card" aria-busy="true">
                            ${[1, 2, 3].map(() => html`<p data-skeleton-row>${this.stroke()}</p>`)}
                          </div>`
                        : nothing
                    }
                    <slot name="reader"></slot>
                    ${
                      // The side panel's Record block states retention; the
                      // line under the body is only for the compact window,
                      // which has no side panel.
                      this.compact
                        ? html`<div class="meta" data-testid="record-line">
                            ${this.renderRecordLine(this.record)}
                          </div>`
                        : nothing
                    }`
                : nothing
            }
            <slot></slot>
          </div>
        </div>
        ${
          this.compact
            ? nothing
            : html`<div class="stack">
                ${this.renderLinks()}
                <slot name="side"></slot>
              </div>`
        }
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'work-case': WorkCase;
  }
}
