import { isNewConsole } from '../utils/console-preferences';
import { pressConsoleLink } from '../console-transition';
import type { ConsolePage } from './console-page';
import type { ConsoleShell } from '../views/authed/console-shell';
import {
  LitElement,
  html,
  css,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import consoleStyles from '../styles/console-styles.css?inline';
import { pageTitle } from '../utils/page-title';
import { lastInputModality, trackInputModality } from '../utils/input-modality';

export { pageTitle };

@customElement('view-header')
export class ViewHeader extends LitElement {
  @property({ type: String })
  headerText = '';

  @property({ type: String })
  description = '';

  @property({ type: String })
  width = '';

  /** Optional counts beside page tabs, keyed by tab label. */
  @property({ attribute: false })
  tabCounts: Readonly<Record<string, number | string>> = {};

  connectedCallback(): void {
    super.connectedCallback();
    trackInputModality();
    this.toggleAttribute('modern', isNewConsole());
    // Only the routed view participates. An embedded view may also use a
    // header, but it does not own the page title or the section links.
    const shell = this.routedShell();
    if (shell) {
      this.shell = shell as ConsoleShell;
      this.shell.addEventListener('console-page-changed', this.readPage);
      this.readPage();
    }
  }

  /**
   * The shell when this header belongs to the routed view, else null. A view
   * that renders into its own light DOM (no shadow root) is found as the
   * light ancestor placed directly in the shell.
   *
   * @returns The console shell hosting the routed view, or null.
   */
  private routedShell(): HTMLElement | null {
    const isShell = (el: Element | null | undefined): el is HTMLElement =>
      el?.localName === 'console-shell';
    for (let el = this.parentElement; el; el = el.parentElement) {
      if (isShell(el.parentElement)) return el.parentElement;
    }
    const root = this.getRootNode();
    if (root instanceof ShadowRoot && this.hasAttribute('directory')) {
      const parent = root.host.getRootNode();
      const shell =
        root.host.closest('console-shell') ??
        (parent instanceof ShadowRoot ? parent.host.parentElement : null);
      if (isShell(shell)) return shell;
    }
    const host = root instanceof ShadowRoot ? root.host.parentElement : null;
    return isShell(host) ? host : null;
  }

  private shell?: ConsoleShell;
  @state() private page?: ConsolePage;
  private readPage = (): void => {
    const more = this.renderRoot?.querySelector('details');
    if (more) more.open = false;
    this.page = this.shell?.pageNavigation;
  };

  disconnectedCallback(): void {
    this.shell?.removeEventListener('console-page-changed', this.readPage);
    this.shell = undefined;
    super.disconnectedCallback();
  }

  private _onHeadingFocus(event: FocusEvent): void {
    const heading = event.currentTarget as HTMLElement;
    heading.toggleAttribute(
      'data-quiet-focus',
      lastInputModality() !== 'keyboard'
    );
  }

  private _onHeadingBlur(event: FocusEvent): void {
    (event.currentTarget as HTMLElement).removeAttribute('data-quiet-focus');
  }

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        /* The header owns the gap to the page content below it. Pages must
           not add their own spacers or negative margins to compensate. */
        margin-bottom: var(--sl-spacing-large);
      }
      /* The shared .header margin and the column's flex gap are for page
         sections. Inside the header they stacked to ~44px between the
         title and the line that explains it, so the description read as
         the start of the page body. Spacing here is set per slot instead. */
      .main-column {
        gap: 0;
      }
      .header {
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: var(--sl-spacing-medium);
        margin-bottom: 0;
      }
      ::slotted([slot='top']) {
        margin-bottom: var(--sl-spacing-small);
      }
      /* The shell focuses this heading after each navigation for screen
         readers. The ring is for keyboard users; a pointer or direct load
         marks the focus quiet. */
      h1[data-quiet-focus]:focus {
        outline: none;
      }
      h1 {
        margin: 0;
        font-size: var(--console-text-h1);
        line-height: 2rem;
        font-weight: 600;
        letter-spacing: -0.01em;
      }
      nav {
        display: flex;
        flex-wrap: wrap;
        gap: 0 var(--sl-spacing-medium);
        margin-top: var(--sl-spacing-small);
        border-bottom: 1px solid var(--console-hairline);
      }
      nav a,
      nav summary {
        display: inline-flex;
        align-items: center;
        min-height: 32px;
        min-width: 44px;
        box-sizing: border-box;
        text-decoration: none;
        color: var(--console-help-color);
        border-bottom: 2px solid transparent;
        font-size: var(--console-text-body);
      }
      nav summary {
        cursor: pointer;
      }
      nav summary::after {
        content: '▾';
        margin-left: var(--sl-spacing-2x-small);
      }
      nav details[open] summary::after {
        transform: rotate(180deg);
      }
      nav details a {
        display: flex;
        border: none;
      }
      nav summary:hover,
      nav summary:focus-visible,
      nav a:hover,
      nav a:focus-visible,
      nav a[aria-current] {
        color: var(--console-link-color);
      }
      nav.tabs a.pending,
      nav.tabs a:active {
        background: var(--console-hover-tint);
      }
      nav a[aria-current] {
        border-color: currentColor;
        font-weight: 600;
      }
      .tab-count {
        margin-left: 6px;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        font-weight: 400;
        font-variant-numeric: tabular-nums;
      }
      nav.sections {
        border-bottom: none;
      }
      /* Section links carry no underline, so a minimum width only left an
         empty gap after short words ("Plan"). Touch keeps the target size. */
      nav.sections a {
        font-size: var(--console-text-meta);
        border: none;
        min-width: 0;
      }
      @media (max-width: 767px), (pointer: coarse) {
        nav a,
        nav summary {
          min-height: 44px;
        }
        nav.sections a {
          min-width: 44px;
          justify-content: center;
        }
      }
      .description,
      ::slotted([slot='description']) {
        margin: var(--sl-spacing-2x-small) 0 0;
        color: var(--console-help-color);
        font-size: var(--console-text-prose);
        line-height: var(--console-prose-leading);
        max-inline-size: var(--console-reading-width);
        overflow-wrap: anywhere;
      }
      /* Page-level meta ("Updated just now") sits opposite the title, in the
         meta register: it says when, not what. */
      ::slotted([slot='meta']) {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        font-variant-numeric: tabular-nums;
      }
      /* Phones: the title and its actions cannot share one nowrap row, so the
         actions drop to their own full-width row and wrap inside it. Without
         this the primary button is clipped at the right edge (390px). */
      @media (max-width: 640px) {
        .header {
          flex-wrap: wrap;
          align-items: flex-start;
        }
        ::slotted([slot='main-column']) {
          width: 100%;
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-small);
        }
        /* One reading order on every phone page: title, the sentence, then
           the action row, then the page tabs. */
        :host([modern]) .main-column {
          display: flex;
          flex-direction: column;
        }
        :host([modern]) .main-column .header {
          display: contents;
        }
        :host([modern]) .main-column h1 {
          order: 1;
        }
        :host([modern]) .description,
        :host([modern]) ::slotted([slot='description']) {
          order: 2;
        }
        :host([modern]) ::slotted([slot='main-column']) {
          order: 3;
          margin-top: var(--sl-spacing-small);
        }
        /* A lone action keeps its natural width, like a row of actions. */
        :host([modern]) ::slotted(sl-button[slot='main-column']),
        :host([modern]) ::slotted(button[slot='main-column']),
        :host([modern]) ::slotted(a[slot='main-column']) {
          width: auto;
          align-self: flex-start;
        }
        :host([modern]) ::slotted([slot='meta']) {
          order: 4;
        }
        :host([modern]) .main-column > nav,
        :host([modern]) .main-column > :not(.header, .description, slot) {
          order: 5;
        }
      }
    `,
  ];

  /**
   * Every console page renders one view-header, so it is the one place that
   * can name the browser tab after the page. Without it every tab, history
   * entry and bookmark carried the marketing tagline.
   */
  protected updated(changed: PropertyValues): void {
    super.updated(changed);
    if ((changed.has('headerText') || changed.has('page')) && this.headerText) {
      document.title = pageTitle(this.page?.title ?? this.headerText);
      this.dispatchEvent(
        new CustomEvent('console-view-heading-ready', {
          bubbles: true,
          composed: true,
        })
      );
    }
  }

  private closeMore(event: KeyboardEvent): void {
    const details = event.currentTarget as HTMLDetailsElement;
    if (event.key !== 'Escape' || !details.open) return;
    event.stopPropagation();
    details.open = false;
    details.querySelector('summary')?.focus();
  }

  private navigation(
    sections = false
  ): ReturnType<typeof html> | typeof nothing {
    const links = sections ? this.page?.sections : this.page?.tabs;
    if (!links?.length) return nothing;
    const active = sections ? this.page?.section : this.page?.current;
    const more = sections ? undefined : this.page?.more;
    return html`<nav
      class=${sections ? 'sections' : 'tabs'}
      aria-label=${sections ? 'Page sections' : 'Page tabs'}
    >
      ${links.map((item) => {
        const count = sections ? undefined : this.tabCounts[item.label];
        return html`<a
          href=${item.href}
          @pointerdown=${pressConsoleLink}
          aria-current=${item.label === active ? 'page' : nothing}
          >${item.label}${count === undefined ? nothing : html`<span class="tab-count">${count}</span>`}</a
        >`;
      })}
      ${
        more?.length
          ? html`<details @keydown=${this.closeMore}>
              <summary>More</summary>
              ${more.map((item) => html`<a href=${item.href}>${item.label}</a>`)}
            </details>`
          : nothing
      }
    </nav>`;
  }

  render() {
    return html`
      <div class="column-layout ${this.width}">
        <div class="main-column">
          <slot name="top"></slot>
          <div class="header">
            <h1
              tabindex="-1"
              @focus=${this._onHeadingFocus}
              @blur=${this._onHeadingBlur}
              style="display: flex; align-items: center; gap: 12px;"
            >
              <slot name="title-prefix"></slot
              >${this.page?.title ?? this.headerText}
            </h1>
            <slot name="main-column"></slot>
            <slot name="meta"></slot>
          </div>
          ${
            this.description
              ? html`<p class="description">${this.description}</p>`
              : html`<slot name="description"></slot>`
          }
          ${this.navigation()} ${this.navigation(true)}
        </div>
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'view-header': ViewHeader;
  }
}
