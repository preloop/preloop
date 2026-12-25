import { pageCrumb, type CrumbLink } from './page-crumb';
import { pageFrameStyles } from '../styles/page-frame';
import {
  focusConsoleHeading,
  navigateConsoleOutlet,
  pressConsoleLink,
} from '../console-transition';
import {
  adoptStyles,
  css,
  html,
  LitElement,
  nothing,
  unsafeCSS,
  type CSSResult,
  type TemplateResult,
} from 'lit';
import { customElement, property } from 'lit/decorators.js';
import type { LoadingRenderer } from '../router';
import type { ConsoleCount } from '../console-paging';
import { type ConsoleColumn } from './console-windowed-list';
import './console-windowed-list';
import consoleStyles from '../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../styles/reduced-motion';

interface Link {
  label: string;
  href: string;
}
/** Lightweight metadata available before the route module or any reads. */
export interface ConsoleRouteShape {
  heading: string;
  /** The pages above a detail page. */
  crumbs?: readonly CrumbLink[];
  state?: string;
  action?: Link;
  tabs?: readonly Link[];
  filters?: readonly string[];
  tools?: readonly Link[];
  columns?: readonly ConsoleColumn[];
  /** The tab to mark current when it is not named like the heading. */
  current?: string;
  /** Page actions behind More, before the primary action. */
  more?: readonly Link[];
  /** Count noun; with it the count always reads "N of M <noun>". */
  noun?: string;
  /** Replaces the lowercased heading for a standalone count of one. */
  singularNoun?: string;
  chain?: readonly string[];
  reader?: boolean;
  /** A page with its own grid can share that layout before its module loads. */
  pending?: { styles: CSSResult[]; content: TemplateResult };
}

export function skeletonStroke(): unknown {
  return html`<span class="stroke" aria-hidden="true"></span>`;
}

/** Keep all slots in place on fill. Only the body and unknown values change. */
@customElement('console-route-skeleton')
export class ConsoleRouteSkeleton extends LitElement {
  @property({ attribute: false }) shape: ConsoleRouteShape = { heading: '' };
  @property({ attribute: false }) count?: ConsoleCount;
  @property({ attribute: false }) retry?: () => void;
  @property({ type: Boolean }) busy = true;
  @property({ type: Boolean }) empty = false;

  protected createRenderRoot(): HTMLElement | DocumentFragment {
    const layout = this.shape.pending;
    if (!layout || this.retry) return super.createRenderRoot();
    const root = this.attachShadow({ mode: 'open' });
    adoptStyles(root, [
      unsafeCSS(consoleStyles),
      ...layout.styles,
      pageFrameStyles,
      reducedMotionStyles,
    ]);
    return root;
  }

  private announced = '';

  focusHeading(): void {
    const heading = this.renderRoot.querySelector('h1');
    if (heading) focusConsoleHeading(heading);
  }

  /** Tell the frame a page title exists, as view-header does, so the frame
   * can focus it on entry or after it replaced a focused pending title. */
  protected updated(changed: Map<PropertyKey, unknown>): void {
    super.updated(changed);
    // Hosts rebuild the shape on every render. Announce a new title only.
    const heading = this.shape.pending && !this.retry ? '' : this.shape.heading;
    if (heading === this.announced) return;
    this.announced = heading;
    if (!heading) return;
    this.dispatchEvent(
      new CustomEvent('console-view-heading-ready', {
        bubbles: true,
        composed: true,
      })
    );
  }

  render(): unknown {
    if (this.shape.pending && !this.retry)
      return html`<section aria-busy="true">
        ${this.shape.pending.content}
      </section>`;
    const { heading, state, action, tabs, filters, columns, tools, more } =
      this.shape;
    const current = this.shape.current ?? heading;
    const noun = this.shape.noun;
    const singular =
      this.count?.total === 1 ? this.shape.singularNoun : undefined;
    return html`<section aria-busy=${this.busy && !this.retry}>
      <div class="page-top">
        ${this.shape.crumbs ? pageCrumb(this.shape.crumbs, heading || skeletonStroke()) : nothing}
        <header class="page-head">
          <div>
            <h1 part="heading" tabindex="-1">${heading || skeletonStroke()}</h1>
            <div class="page-state">${state ?? skeletonStroke()}</div>
          </div>
          <div class="page-actions">
            ${
              more?.length
                ? html`<details class="more">
                    <summary class="tool">More</summary>
                    <div class="menu">
                      ${more.map((link) => html`<a href=${link.href}>${link.label}</a>`)}
                    </div>
                  </details>`
                : nothing
            }
            <slot name="actions"></slot>
            ${action ? html`<a class="primary" href=${action.href}>${action.label}</a>` : nothing}
          </div>
        </header>
        ${
          tabs?.length
            ? html`<nav class="page-tabs" aria-label=${heading}>
                ${tabs.map((tab) => html`<a href=${tab.href} @pointerdown=${pressConsoleLink} aria-current=${tab.label === current ? 'page' : 'false'}>${tab.label}</a>`)}
              </nav>`
            : nothing
        }
      </div>
      ${
        this.retry
          ? html`<div role="alert">
              This page could not load.
              <button @click=${this.retry}>Retry</button>
            </div>`
          : html`
              <slot name="lead"></slot>
              ${
                !this.empty && (filters || columns || tools)
                  ? html`<div part="toolbar" class="toolbar page-bar">
                      <slot name="filters"
                        >${filters?.map((label) => html`<span class="placeholder" aria-hidden="true">${label}</span>`)}</slot
                      >
                      ${tools?.map((link) => html`<a class="tool" href=${link.href}>${link.label}</a>`)}
                      <span
                        part="count"
                        class="count"
                        role="status"
                        data-skeleton-count
                        >${
                          this.count && (this.count.total || !this.busy)
                            ? noun
                              ? `${this.count.matched.toLocaleString()} of ${this.count.total.toLocaleString()} ${noun}`
                              : this.count.matched === this.count.total
                                ? this.count.total.toLocaleString() +
                                  ' ' +
                                  (singular ?? heading.toLowerCase())
                                : this.count.matched.toLocaleString() +
                                  ' of ' +
                                  this.count.total.toLocaleString()
                            : this.busy
                              ? skeletonStroke()
                              : nothing
                        }</span
                      >
                    </div>`
                  : nothing
              }
              <slot name="notice"></slot>
              ${
                this.busy && this.shape.reader
                  ? html`<div aria-hidden="true">
                      ${[1, 2, 3].map(() => html`<p data-skeleton-row>${skeletonStroke()}</p>`)}
                    </div>`
                  : nothing
              }
              ${
                this.busy && this.shape.chain
                  ? html`<ol class="case-chain">
                      ${this.shape.chain.map(
                        (label) =>
                          html`<li data-skeleton-row>
                            ${label} ${skeletonStroke()}
                          </li>`
                      )}
                    </ol>`
                  : nothing
              }
              ${this.busy && columns ? html`<console-windowed-list loading .columns=${columns} .label=${heading}></console-windowed-list>` : html`<slot></slot>`}
            `
      }
    </section>`;
  }

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      .case-chain {
        list-style: none;
        color: var(--console-meta-color);
        padding: var(--sl-spacing-medium);
      }
      .case-chain li {
        display: grid;
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-medium);
        border-inline-start: 1px solid var(--console-hairline);
      }
      :host {
        display: block;
        min-width: 0;
        font-size: var(--console-text-body);
        color: var(--console-body-color);
        --hit: 32px;
      }
      .toolbar {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
      }
      .more {
        position: relative;
      }
      .more summary {
        list-style: none;
        display: inline-flex;
        align-items: center;
        min-height: var(--hit);
        box-sizing: border-box;
      }
      .more summary::-webkit-details-marker {
        display: none;
      }
      .more .menu {
        position: absolute;
        inset-inline-end: 0;
        z-index: 2;
        display: grid;
        min-width: 12rem;
        padding: var(--sl-spacing-2x-small);
        background: var(--console-surface);
        border: var(--console-card-border);
        border-radius: var(--console-card-radius);
        box-shadow: var(--console-card-shadow);
      }
      .more .menu a {
        justify-content: flex-start;
        padding-inline: var(--sl-spacing-small);
        color: inherit;
      }
      .count {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      a,
      button,
      .placeholder {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        min-height: var(--hit);
        box-sizing: border-box;
        font: inherit;
      }
      button,
      .tool,
      .primary,
      .placeholder {
        border: 1px solid var(--console-button-border);
        border-radius: var(--sl-border-radius-medium);
        padding-inline: var(--sl-spacing-small);
      }
      button,
      .tool {
        cursor: pointer;
        background: var(--console-button-face);
        color: inherit;
      }
      .primary {
        background: var(--console-action);
        color: var(--sl-color-neutral-0);
        border: none;
        font-weight: var(--sl-font-weight-semibold);
      }
      .page-actions .more summary::after {
        content: '';
        height: var(--sl-spacing-2x-small);
        width: var(--sl-spacing-2x-small);
        margin-inline-start: var(--sl-spacing-small);
        border-inline-end: 1px solid;
        border-block-end: 1px solid;
        transform: rotate(45deg);
      }
      @media (max-width: 767px) {
        .more .menu {
          inset-inline: 0 auto;
        }
        .count {
          margin-inline-start: 0;
          text-align: left;
        }
      }
      .toolbar {
        min-height: var(--hit);
        gap: var(--sl-spacing-small);
        margin-block: var(--sl-spacing-medium);
      }
      .count {
        margin-inline-start: auto;
        min-width: 8rem;
        text-align: right;
        font-variant-numeric: tabular-nums;
      }
      .stroke,
      .placeholder {
        background: var(--console-hairline);
        border-radius: var(--sl-border-radius-small);
        color: transparent;
      }
      .stroke {
        display: inline-block;
        width: 10ch;
        height: 0.75em;
      }
      @media (max-width: 767px), (pointer: coarse) {
        :host {
          --hit: 44px;
        }
      }
    `,
    pageFrameStyles,
    reducedMotionStyles,
  ];
}

/** Install only for opted-in authenticated routes. The router owns cancellation. */
export function consoleLoadingRenderer(
  shape: () => ConsoleRouteShape,
  retry: () => void
): LoadingRenderer {
  return {
    pending({ parent, isCurrent, onTransitionStart }) {
      if (isCurrent && !isCurrent()) return () => {};
      const element = new ConsoleRouteSkeleton();
      element.shape = shape();
      const start = document.timeline.currentTime;
      if (parent.firstElementChild && typeof start === 'number')
        onTransitionStart?.(start);
      const stop = navigateConsoleOutlet(parent as HTMLElement, element, () =>
        element.focusHeading()
      );
      return () => {
        stop();
        element.remove();
      };
    },
    failed({ parent }) {
      const element = new ConsoleRouteSkeleton();
      element.shape = shape();
      element.retry = retry;
      parent.replaceChildren(element);
      void element.updateComplete.then(() => element.focusHeading());
    },
  };
}
