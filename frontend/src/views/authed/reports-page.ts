import '../../components/page-filters';
import { pageFrameStyles } from '../../styles/page-frame';
import '../../components/view-header';
import { css, html, nothing, type LitElement, type TemplateResult } from 'lit';
import {
  consoleSessionReady,
  consoleSessionResolving,
  currentConsoleSession,
  type ConsoleSession,
} from '../../console-session';
import { hasPermission } from '../../permissions';
import {
  RecordList,
  recordRead,
  recordStyles,
  type Selection,
} from './record-list';
import type { ConsoleRow } from '../../components/console-windowed-list';
import { readStatus } from '../../console-read-cache';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';

export const reportStyles = [
  recordStyles,
  css`
    .reports {
      min-width: 0;
      overflow-wrap: anywhere;
    }
    .reports a {
      color: var(--console-link-color);
    }
    .reports .record-grid {
      gap: var(--sl-spacing-large);
    }
    .reports .record-tools {
      align-items: center;
    }
    .reports .record-tools .record-count {
      min-inline-size: 0;
    }
    .reports .record-tools > select {
      width: auto;
      max-width: min(100%, 13rem);
    }
    .reports nav,
    .reports .actions,
    .reports footer {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-small);
      flex-wrap: wrap;
    }
    .reports nav {
      gap: var(--sl-spacing-large);
      border-bottom: 1px solid var(--console-hairline);
      margin-block-end: var(--sl-spacing-large);
    }
    .reports nav button {
      font-size: var(--console-text-body);
      border: 0;
      border-bottom: 2px solid transparent;
      background: none;
      border-radius: 0;
      color: var(--console-meta-color);
      padding: 0 0 var(--sl-spacing-small);
    }
    .reports nav [aria-current] {
      border-color: var(--console-link-color);
      color: var(--sl-color-neutral-900);
    }
    .reports .advanced {
      margin: 0;
      position: relative;
    }
    .reports .advanced > summary {
      border: 1px solid var(--console-hairline);
      padding-inline: var(--sl-spacing-small);
      color: inherit;
    }
    .reports .advanced[open] {
      flex-basis: 100%;
    }
    .reports .advanced .actions {
      margin-top: var(--sl-spacing-x-small);
    }
    .reports button:active,
    .reports summary:active,
    .reports a:active {
      background: var(--console-hover-tint);
    }
    .reports dialog h2:focus {
      outline: none;
    }
    .reports view-header {
      display: block;
    }
    .reports .record-facts {
      margin-top: 0;
      padding-block: var(--sl-spacing-small);
    }
    .reports aside {
      gap: var(--sl-spacing-small);
    }
    /* On a phone it stands below the list and would slide up when a long
       placeholder becomes a short answer. */
    @media (max-width: 767px) {
      .reports aside.waiting {
        display: none;
      }
    }
    .reports aside button {
      width: fit-content;
    }
    .reports dialog {
      background: var(--console-surface-raised);
      color: inherit;
      max-width: min(34rem, 100%);
      width: 100%;
      max-height: 90dvh;
      padding: 0;
      border: 1px solid var(--console-hairline);
      border-radius: var(--sl-border-radius-large);
      box-shadow: var(--sl-shadow-large);
    }
    .reports dialog[open] {
      display: flex;
      flex-direction: column;
    }
    .reports dialog::backdrop {
      background: var(--sl-overlay-background-color);
    }
    .reports dialog header,
    .reports dialog footer,
    .reports .dialog-body {
      padding: var(--sl-spacing-large);
    }
    .reports dialog header {
      border-bottom: 1px solid var(--console-hairline);
      display: flex;
      justify-content: space-between;
      align-items: center;
    }
    .reports dialog footer {
      justify-content: end;
      border-top: 1px solid var(--console-hairline);
    }
    .reports .dialog-body {
      overflow: auto;
      display: grid;
      gap: var(--sl-spacing-medium);
    }
    .reports dialog input[type='checkbox'] {
      width: 1rem;
      height: 1rem;
      min-height: 0;
      min-width: 0;
      display: inline;
    }
    .reports dialog label:has(input[type='checkbox']) {
      min-height: var(--hit);
      display: flex;
      gap: var(--sl-spacing-small);
      align-items: center;
    }
    .reports dialog label {
      display: grid;
      gap: var(--sl-spacing-2x-small);
    }
    .reports dialog textarea {
      font: inherit;
      background: var(--console-button-face);
      color: inherit;
      border: 1px solid var(--console-hairline);
      border-radius: var(--sl-border-radius-medium);
      padding: var(--sl-spacing-small);
      resize: vertical;
    }
    .reports .dialog-body > [role='alert'] {
      scroll-margin-block: var(--sl-spacing-medium);
    }
    .reports dialog p {
      margin: 0;
    }
    .reports [role='alert'] {
      color: var(--sl-color-danger-700);
    }
    .reports details > summary {
      border: 0;
      background: none;
      color: var(--console-link-color);
      padding: 0;
    }
    .reports details > summary::before {
      content: '›';
      margin-inline-end: var(--sl-spacing-x-small);
    }
    .reports details[open] > summary::before {
      content: '⌄';
    }
    .reports .summary-row {
      display: flex;
      justify-content: space-between;
      gap: var(--sl-spacing-medium);
      border-top: 1px solid var(--console-hairline);
      padding-block: var(--sl-spacing-small);
    }
    .reports sl-button::part(base) {
      min-height: var(--hit);
      align-items: center;
    }
    .reports .meta {
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
    }
    .reports .record-panel {
      min-width: 0;
    }
    .reports .record-panel p {
      margin-block: var(--sl-spacing-x-small);
    }
    .reports .placeholder {
      height: var(--sl-spacing-medium);
      background: var(--console-hairline);
      border-radius: var(--sl-border-radius-medium);
      width: 70%;
      margin-block: var(--sl-spacing-large);
    }
    .reports .placeholder:nth-child(2n) {
      width: 50%;
    }
    @media (max-width: 767px) {
      .reports dialog {
        margin: 0;
        inset: 0;
        height: 100dvh;
        max-height: 100dvh;
        max-width: 100vw;
        border: 0;
        border-radius: 0;
      }
      .reports dialog footer {
        margin-top: auto;
        padding-bottom: calc(
          var(--sl-spacing-large) + env(safe-area-inset-bottom)
        );
      }
      .reports dialog footer sl-button {
        flex: 1;
      }
      .reports nav {
        gap: var(--sl-spacing-medium);
      }
    }
  `,
  pageFrameStyles,
];

export function day(date?: string | null): string {
  return date
    ? new Date(date).toLocaleDateString('en-GB', {
        day: 'numeric',
        month: 'short',
        year: 'numeric',
        timeZone: 'UTC',
      })
    : 'Unavailable';
}

export function selectField(
  label: string,
  value: string,
  values: Record<string, string>,
  change: (value: string) => void
): TemplateResult {
  return html`<select
    aria-label=${label}
    @change=${(e: Event) => change((e.target as HTMLSelectElement).value)}
  >
    ${Object.entries(values).map(([v, name]) => html`<option value=${v} ?selected=${v === value}>${name}</option>`)}
  </select>`;
}

export function facts(items: Record<string, unknown>): TemplateResult {
  return html`<dl class="record-facts">
    ${Object.entries(items).map(
      ([label, value]) =>
        html`<div>
          <dt>${label}</dt>
          <dd>${value}</dd>
        </div>`
    )}
  </dl>`;
}

export function warm(session: ConsoleSession, path: string): void {
  void session.cache
    .read({ resource: 'reports.detail', filters: { path } }, (signal) =>
      recordRead(path, signal)
    )
    .refresh.catch(() => undefined);
}

/** A refusal that says where the person can put it right. */
export class DialogProblem extends Error {
  constructor(
    message: string,
    readonly next: { href: string; label: string }
  ) {
    super(message);
  }
}

interface Dialog {
  title: string;
  body: () => unknown;
  action: string;
  submit: () => Promise<string | void> | string | void;
}

/** State owned by one mounted route. All server reads share the frame's scope. */
export abstract class ReportsPage<T extends { id: string }, D> {
  list?: RecordList<T>;
  data?: D;
  /** A cached document can paint before the server confirms current access. */
  protected readConfirmed = false;
  filters: Selection = {};
  private stop = new AbortController();
  private detach: () => void;
  private generation = 0;
  private failed = '';
  private retry?: () => void;
  protected filterTimer?: number;
  private modal?: Dialog;
  private saving = false;
  private problem = '';
  private next?: DialogProblem['next'];
  private unavailable = false;
  private verified = '';
  private cards = false;
  private viewKey = '';

  constructor(
    readonly host: LitElement,
    readonly session: ConsoleSession,
    readonly title: string
  ) {
    this.detach = session.cache.onDispose(() => {
      this.disconnect();
      this.changed();
    });
  }
  changed = (): void => this.host.requestUpdate();
  can = (key: string): boolean => hasPermission(this.session.permissions, key);
  get active(): boolean {
    return !this.stop.signal.aborted && !this.session.cache.disposed;
  }
  abstract render(): unknown;
  disconnect(): void {
    this.stop.abort();
    this.detach?.();
    this.list?.disconnect();
    this.list = undefined;
    this.data = undefined;
    this.modal = undefined;
    this.filters = {};
    window.clearTimeout(this.filterTimer);
  }
  protected bind(path: string, filters: Selection = {}, viewKey = ''): void {
    this.viewKey = viewKey;
    if (viewKey) this.cards = localStorage.getItem(viewKey) === 'cards';
    this.list?.disconnect();
    this.list = new RecordList<T>(
      this.host,
      this.session,
      'reports.' + path,
      path,
      this.changed
    );
    this.filters = filters;
    this.list.load(filters);
  }
  protected filter(key: string, value: string, delay = false): void {
    this.filters = { ...this.filters, [key]: value };
    if (!value) delete this.filters[key];
    window.clearTimeout(this.filterTimer);
    this.changed();
    const load = () => {
      this.filterTimer = undefined;
      this.list?.load(this.filters);
    };
    if (delay) this.filterTimer = window.setTimeout(load, 160);
    else load();
  }
  protected read(path: string, done?: (data: D) => void): Promise<void> {
    const generation = ++this.generation;
    this.readConfirmed = false;
    this.unavailable = false;
    this.failed = '';
    this.retry = () => void this.read(path, done);
    const saved = this.session.cache.read(
      { resource: 'reports.detail', filters: { path } },
      (signal) => recordRead<D>(path, signal),
      this.stop.signal
    );
    if (saved.hit) {
      this.data = saved.hit.value;
      done?.(this.data);
      this.changed();
    }
    return saved.refresh.then(
      (value) => {
        if (!this.active || generation !== this.generation) return;
        this.readConfirmed = true;
        this.data = value;
        done?.(value);
        this.changed();
      },
      (error) => {
        if (!this.active || generation !== this.generation) return;
        if (readStatus(error) === 404) {
          this.data = undefined;
          this.unavailable = true;
          this.failed =
            this.title === 'Finding'
              ? 'This finding is no longer available.'
              : 'This item is no longer available.';
        } else
          this.failed =
            'Could not load ' +
            this.title +
            '. ' +
            (saved.hit
              ? 'Last updated ' +
                new Date(saved.hit.savedAt).toLocaleTimeString() +
                '.'
              : '');
        this.changed();
      }
    );
  }
  protected invalidate(): void {
    this.session.cache.invalidate(
      'reports.detail',
      'console.home',
      'console.home.inbox',
      'console.inbox',
      'console.inbox.count'
    );
    void this.list?.pager?.refresh();
  }
  protected open(dialog: Dialog): void {
    if (!this.active) return;
    this.modal = dialog;
    this.problem = '';
    this.next = undefined;
    this.verified = '';
    this.changed();
    void this.host.updateComplete.then(() => {
      const node = this.host.renderRoot.querySelector<HTMLDialogElement>(
        'dialog.report-dialog'
      );
      if (!node?.open) node?.showModal();
      else node?.querySelector<HTMLElement>('h2')?.focus();
    });
  }
  protected dialogCurrent(): () => boolean {
    const modal = this.modal;
    return () =>
      this.active &&
      !!modal &&
      this.modal === modal &&
      !!this.host.renderRoot.querySelector('dialog[open]');
  }
  /** A dialog can scroll, and the refusal stands after its last field. */
  private async showProblem(): Promise<void> {
    await this.host.updateComplete;
    const alert = this.host.renderRoot.querySelector<HTMLElement>(
      '.dialog-body > [role=alert]'
    );
    alert?.focus({ preventScroll: true });
    alert?.scrollIntoView({ block: 'nearest' });
  }
  private submit = async (): Promise<void> => {
    if (!this.modal || this.saving) return;
    const current = this.modal;
    this.saving = true;
    this.problem = '';
    this.changed();
    try {
      const result = await this.modal.submit();
      if (result && this.modal === current) this.verified = result;
    } catch (error) {
      if (this.modal !== current) return;
      this.problem =
        readStatus(error) === 409
          ? 'Review the change again.'
          : error instanceof Error
            ? error.message
            : 'Could not verify yet. Check again.';
      this.next = error instanceof DialogProblem ? error.next : undefined;
    } finally {
      this.saving = false;
      this.changed();
      if (this.problem) void this.showProblem();
    }
  };
  protected primary(
    label: string,
    action: () => void,
    disabled = false
  ): TemplateResult {
    return html`<sl-button
      variant="primary"
      size="small"
      slot="main-column"
      ?disabled=${disabled}
      @click=${action}
      >${label}</sl-button
    >`;
  }
  protected shell(
    description: string,
    primary: unknown,
    content: unknown,
    aside: unknown,
    tabs?: string[],
    selected?: string,
    change?: (tab: string) => void,
    top?: unknown
  ): unknown {
    if (this.unavailable)
      return html`<view-header
          width="wide"
          headerText=${this.title}
        ></view-header>
        <p>
          ${this.failed}
          <a
            href=${this.title === 'Finding' ? '/console/reports/weekly-review' : this.title === 'Compliance' ? '/console/reports/compliance' : '/console/reports/delivery'}
            >Go back</a
          >
        </p>`;
    if (!this.active)
      return html`<p role="alert">
        An admin can grant the required access. <a href="/console">Go back</a>
      </p>`;
    const modal = this.modal;
    const close = () =>
      this.host.renderRoot
        .querySelector<HTMLDialogElement>('dialog.report-dialog')
        ?.close();
    return html`<div class="records-page reports">
      <view-header
        width="wide"
        headerText=${this.title}
        description=${description}
        >${primary}</view-header
      >
      <div class="column-layout wide">
        <div class="main-column">
          ${tabs ? html`<nav aria-label="Report tabs">${tabs.map((label) => html`<button aria-current=${label === selected ? 'page' : nothing} @click=${() => change?.(label)}>${label}</button>`)}</nav>` : nothing}
          ${this.failed ? html`<p role="alert">${this.failed} <button @click=${this.retry}>Retry</button></p>` : nothing}
          ${top}
          <div class="record-grid">
            <div>${content}</div>
            ${aside === nothing ? nothing : html`<aside class=${this.list?.pager && !this.list.pager.ready && !this.list.pager.pageFailed ? 'waiting' : ''}>${aside}</aside>`}
          </div>
        </div>
      </div>
      ${
        modal
          ? html`<dialog
              class="report-dialog"
              aria-labelledby="report-dialog-title"
              @close=${() => {
                this.modal = undefined;
                this.changed();
              }}
            >
              <header>
                <h2 tabindex="-1" id="report-dialog-title">${modal.title}</h2>
                <button aria-label="Close" @click=${close}>
                  <sl-icon name="x-lg"></sl-icon>
                </button>
              </header>
              <div class="dialog-body">
                ${this.verified ? html`<p role="status">${this.verified}</p>` : modal.body()}
                ${this.problem ? html`<p role="alert" tabindex="-1">${this.problem} ${this.next ? html`<a href=${this.next.href}>${this.next.label}</a>` : nothing}</p>` : nothing}
              </div>
              <footer>
                ${this.verified ? html`<sl-button variant="primary" @click=${close}>Done</sl-button>` : html`<button @click=${close}>Cancel</button><sl-button variant="primary" ?loading=${this.saving} @click=${this.submit}>${modal.action}</sl-button>`}
              </footer>
            </dialog>`
          : nothing
      }
    </div>`;
  }
  protected skeleton(): unknown {
    return html`<div
      class="record-panel"
      role="status"
      aria-label=${'Loading ' + this.title}
      aria-busy="true"
    >
      <div class="summary-row" aria-hidden="true">
        <span class="pending-count" data-skeleton-facts></span>
        ${this.title === 'Compliance' ? html`<span class="pending-count" data-skeleton-count></span>` : nothing}
      </div>
      ${Array.from({ length: 4 }, () => html`<div aria-hidden="true" data-skeleton-row class="placeholder"></div>`)}
    </div>`;
  }
  protected table(
    title: string,
    columns: string[],
    present: (item: T) => ConsoleRow,
    empty: string,
    extra?: unknown,
    base: Selection = {}
  ): unknown {
    const list = this.list;
    if (!list) return this.skeleton();
    const filtered = JSON.stringify(this.filters) !== JSON.stringify(base);
    if (
      !base.section &&
      list.pager?.ready &&
      !list.pager.rows.length &&
      !filtered &&
      !list.pager.pageFailed
    )
      return html`<p class="record-panel">${empty}</p>`;
    return html`<div class="record-tools page-bar">
        <input
          type="search"
          aria-label=${'Search ' + this.title}
          placeholder=${'Search ' + this.title.toLowerCase()}
          .value=${String(this.filters.q ?? '')}
          @input=${(e: Event) => this.filter('q', (e.target as HTMLInputElement).value, true)}
        />
        ${extra ? html`<page-filters>${extra}</page-filters>` : nothing}
        ${list.pager?.count?.total === 1 && list.pager.count.matched === 1 ? html`<span class="record-count" role="status">1 result</span>` : list.count()}
        ${
          this.viewKey
            ? html`<button
                aria-label=${this.cards ? 'List view' : 'Card view'}
                @click=${() => {
                  this.cards = !this.cards;
                  localStorage.setItem(
                    this.viewKey,
                    this.cards ? 'cards' : 'list'
                  );
                  this.changed();
                }}
              >
                <sl-icon name=${this.cards ? 'list-ul' : 'grid'}></sl-icon>
              </button>`
            : nothing
        }
      </div>
      ${list.render(
        title,
        columns,
        (item) => {
          const row = present(item);
          if (this.cards)
            row.content = html`<article class="details">
              <a href=${row.href}>${row.name}</a> ${row.facts[0]}
              <div>
                ${row.facts.slice(1).map((v, i) => html`${columns[i + 2]} · ${v} `)}
              </div>
              ${row.actions}
            </article>`;
          return row;
        },
        !filtered
          ? html`<p class="record-panel">${empty}</p>`
          : html`<p>
              No matches.
              <button
                @click=${() => {
                  this.filters = { ...base };
                  this.filter('q', '');
                }}
              >
                Clear filters
              </button>
            </p>`
      )} `;
  }
}

/** Resolve the frame before starting either the original or replacement read. */
export function mountReports(
  host: LitElement,
  start: (session: ConsoleSession) => void,
  legacy: () => void
): void {
  const mount = (session: ConsoleSession | null) => {
    if (!host.isConnected) return;
    if (session?.enabled) {
      start(session);
      host.requestUpdate();
    } else legacy();
  };
  if (consoleSessionResolving()) void consoleSessionReady().then(mount);
  else mount(currentConsoleSession());
}
