import { css } from 'lit';

const selectArrowImage = css`url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16' fill='none' stroke='%23888892' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m2 5 6 6 6-6'/%3E%3C/svg%3E")`;

/**
 * The console's arrow for a native select that keeps a box of its own.
 * Declarations, not a rule: put them last in the rule that draws the box, so
 * a `background` shorthand above cannot leave the select without an arrow.
 */
export const selectArrowStyles = css`
  appearance: none;
  padding-inline-end: 28px;
  background-image: ${selectArrowImage};
  background-repeat: no-repeat;
  background-position: right 9px center;
  background-size: 12px;
  text-overflow: ellipsis;
`;

const selectBox = css`
  appearance: none;
  height: var(--page-control, 32px);
  min-height: var(--page-control, 32px);
  box-sizing: border-box;
  padding: 0 28px 0 10px;
  border: 1px solid var(--console-button-border);
  border-radius: var(--sl-border-radius-medium);
  background: no-repeat right 9px center / 12px ${selectArrowImage};
  color: inherit;
  font: inherit;
  font-size: var(--console-text-meta);
  text-overflow: ellipsis;
`;

/**
 * One look for a native select that stands outside the page frame, in a card
 * for example: give the select `class="page-select"` and add this to the
 * component's styles. Inside a frame it has the frame's height; elsewhere
 * 32 px, and 44 px where a finger presses it. A page that includes
 * `pageFrameStyles` has this rule already.
 */
export const pageSelectStyles = css`
  select.page-select {
    ${selectBox}
  }
  select.page-select:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }
  @media (max-width: 767px), (pointer: coarse) {
    select.page-select {
      height: var(--page-control, 44px);
      min-height: var(--page-control, 44px);
    }
  }
`;

/**
 * The page frame of the New console.
 *
 * Every page opens with the same block, so the title, the tabs, the buttons
 * and the first control stand in one place from page to page:
 *
 *     <div class="page-top">
 *       <nav class="page-crumb" aria-label="Breadcrumb">…</nav>  detail pages
 *       <header class="page-head">
 *         <div><h1>Title</h1><p class="page-state">One sentence.</p></div>
 *         <div class="page-actions">secondary, More, primary last</div>
 *       </header>
 *       <nav class="page-tabs">…</nav>
 *     </div>
 *     <div class="page-bar">search, filters, Pin view, count</div>
 *
 * The block has no gaps from its container: list pages put the tabs at 68 px
 * and detail pages, which add a breadcrumb line, at 92 px below their start.
 * `tests/csp/page-frame.spec.ts` holds the pages to these positions.
 *
 * `view-header` and `console-route-skeleton` draw the same block, so a page
 * that uses one of them needs none of this markup. Put `pageFrameStyles`
 * last in `static styles`: it replaces, on purpose, what a page says about
 * these elements itself.
 */
export const pageFrameStyles = css`
  :host {
    --page-control: 32px;
  }
  /* A grid or column that already spaces its children owns the gap. */
  :is(.page, .flow-page):has(> :is(.page-top, view-header)) {
    --page-top-gap: 0px;
  }
  .page-top {
    display: flex;
    flex-direction: column;
    min-width: 0;
    margin: 0 0 var(--page-top-gap, 16px);
    padding: 0;
  }
  .page-crumb.page-crumb {
    display: flex;
    flex-wrap: nowrap;
    align-items: center;
    gap: 6px;
    min-height: 20px;
    margin: 0 0 4px;
    border: 0;
    font-size: var(--console-text-meta);
    line-height: 20px;
    color: var(--console-meta-color);
    white-space: nowrap;
  }
  .page-head .page-crumb {
    margin: 0;
    grid-column: 1 / -1;
  }
  .page-crumb.page-crumb a {
    position: relative;
    display: inline;
    min-width: 0;
    min-height: 0;
    padding: 0;
    border: 0;
    color: var(--console-link-color);
  }
  .page-crumb.page-crumb > :last-child {
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .page-crumb.page-crumb svg {
    flex: none;
  }
  .page-head.page-head {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: start;
    gap: 4px 16px;
    margin: 0;
    padding: 0;
    min-width: 0;
  }
  /* The title and its sentence are rows of the block, not a box in it. */
  .page-head > div:not(.page-actions, .page-state, .sr-only) {
    display: contents;
  }
  .page-head h1,
  .page-head .page-state,
  .page-head .page-below {
    grid-column: 1;
    min-width: 0;
    max-width: none;
    margin: 0;
    padding: 0;
    overflow-wrap: anywhere;
  }
  .page-head h1 {
    min-height: 32px;
    font-size: var(--console-text-h1);
    font-weight: 600;
    line-height: 32px;
    letter-spacing: -0.01em;
  }
  .page-head h1:focus:not(:focus-visible) {
    outline: none;
  }
  .page-head .page-state {
    min-height: 20px;
    font-size: var(--console-text-meta);
    line-height: 20px;
    color: var(--console-meta-color);
  }
  /* A chip must not make its line taller than a line of text. */
  .page-head .page-state :is(sl-badge, .chip) {
    margin-block: -2px;
    vertical-align: middle;
  }
  .page-head .page-state sl-skeleton,
  .page-head .page-state .stroke {
    display: inline-block;
    max-width: 100%;
    height: 12px;
    margin: 0;
    vertical-align: middle;
  }
  .page-head .page-actions {
    grid-column: 2;
    grid-row: 1 / span 2;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: flex-end;
    gap: 8px;
    width: auto;
    margin: 0;
  }
  .page-head:has(.page-crumb) .page-actions {
    grid-row: 2 / span 2;
  }
  .page-tabs.page-tabs {
    display: flex;
    flex-wrap: nowrap;
    justify-content: flex-start;
    gap: 20px;
    min-width: 0;
    height: 36px;
    box-sizing: border-box;
    margin: 12px 0 0;
    padding: 0;
    border: 0;
    border-bottom: 1px solid var(--console-hairline);
    overflow: auto hidden;
    scrollbar-width: none;
  }
  .page-tabs :is(a, button) {
    flex: none;
    display: inline-flex;
    align-items: center;
    justify-content: flex-start;
    min-width: 32px;
    min-height: 0;
    height: 35px;
    box-sizing: border-box;
    margin: 0;
    padding: 0;
    border: 0;
    border-bottom: 2px solid transparent;
    border-radius: 0;
    background: none;
    color: var(--console-meta-color);
    font: inherit;
    font-size: var(--console-text-body);
    font-weight: 500;
    line-height: 20px;
    text-decoration: none;
    white-space: nowrap;
    cursor: pointer;
  }
  .page-tabs :is(a, button):is(:hover, :focus-visible) {
    color: var(--console-body-color);
  }
  .page-tabs :is(a, button):focus-visible {
    outline-offset: -2px;
  }
  .page-tabs :is(a, button):is(.pending, :active) {
    background: var(--console-hover-tint);
  }
  .page-tabs :is([aria-current='page'], [aria-selected='true']) {
    color: var(--console-body-color);
    border-bottom-color: var(--console-action);
  }

  /* One height, one text size and one look for every control of the frame. */
  .page-actions,
  .page-bar {
    --sl-input-height-small: var(--page-control);
    --sl-input-height-medium: var(--page-control);
    --sl-button-font-size-small: var(--console-text-meta);
    --sl-button-font-size-medium: var(--console-text-meta);
    --sl-input-font-size-small: var(--console-text-meta);
    --sl-input-font-size-medium: var(--console-text-meta);
  }
  .page-actions sl-button,
  .page-bar sl-button {
    --sl-spacing-medium: var(--sl-spacing-small);
  }
  .page-actions
    :is(button, summary, .button, .btn, .start, .tool, .primary, select),
  .page-bar
    :is(button, .button, .btn, .tool, select, input:not([type='checkbox'])) {
    min-height: var(--page-control);
    height: var(--page-control);
    box-sizing: border-box;
    font-size: var(--console-text-meta);
    line-height: 1;
  }
  .page-actions
    :is(button, summary, .button, .btn, .start, .tool, .primary):not(
      .icon,
      .link,
      .menu *
    ) {
    padding-block: 0;
    padding-inline: 12px;
    border-radius: var(--sl-border-radius-medium);
    font-size: var(--console-text-meta);
    font-weight: 500;
    white-space: nowrap;
  }
  .page-top select,
  .page-bar select,
  select.page-select {
    ${selectBox}
  }

  .page-actions,
  .page-bar {
    --sl-input-border-color: var(
      --console-button-border,
      var(--sl-color-neutral-300)
    );
    --sl-input-background-color: transparent;
  }
  .page-bar
    :is(button, .button, .btn, select, input:not([type='checkbox'])):not(
      :is(label, .search, .field) > input
    ) {
    border-color: var(--console-button-border);
  }
  .page-bar > input[type='search'] {
    flex: 1 1 12rem;
    max-width: 20rem;
    min-width: 0;
    padding-inline: 10px;
    border: 1px solid var(--console-button-border);
    border-radius: var(--sl-border-radius-medium);
    background: transparent;
    color: inherit;
  }
  .page-bar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    min-width: 0;
    min-height: var(--page-control);
    margin: 0 0 12px;
    padding: 0;
  }
  .page-bar :is(.count, .record-count, .pager) {
    min-height: 20px;
    margin-inline-start: auto;
    font-size: var(--console-text-meta);
    line-height: 20px;
    color: var(--console-meta-color);
    font-variant-numeric: tabular-nums;
  }

  @media (max-width: 767px), (pointer: coarse) {
    :host {
      --page-control: 44px;
    }
    .page-tabs.page-tabs {
      height: 45px;
    }
    .page-tabs :is(a, button) {
      min-width: 44px;
      height: 44px;
    }
    /* The line stays 20 px high; the area to press does not. */
    .page-crumb a::after {
      content: '';
      position: absolute;
      inset: -12px -6px;
    }
  }
  @media (max-width: 767px) {
    .page-head.page-head {
      grid-template-columns: minmax(0, 1fr);
    }
    .page-head .page-actions,
    .page-head:has(.page-crumb) .page-actions {
      grid-column: 1;
      grid-row: auto;
      justify-content: flex-start;
      margin-top: 4px;
    }
    .page-head .page-actions:not(:has(*)) {
      display: none;
    }
    .page-tabs.page-tabs {
      margin-top: 8px;
    }
    .page-top {
      margin-bottom: var(--page-top-gap, 12px);
    }
    .page-bar.page-bar > :is(input[type='search'], sl-input) {
      flex-grow: 1;
      width: auto;
      min-width: 0;
      flex-basis: 8rem;
      max-width: none;
    }
    .page-bar :is(.count, .record-count, .pager) {
      min-height: 20px;
      order: 2;
    }
  }
`;
