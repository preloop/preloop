import { css } from 'lit';

/**
 * The frame the Overview's Fleet activity, Delivery and Compliance cards
 * share with the Usage card: the same header padding and hairline, the same
 * 2rem headline and meta label, and the same footer links. On a phone each
 * card is a summary first; its detail opens in place under a toggle.
 */
export const overviewCardStyles = css`
  :host {
    display: block;
    min-width: 0;
    /* A histogram's full height: 40px of bars, the 1rem time axis under
       them and the legend line. A skeleton or an empty filter holds it, so
       the card does not jump when its data lands or the filter changes. */
    --overview-chart-height: calc(40px + 2px + 1rem + 4px + 1.125rem);
    --overview-chart-height-bare: calc(40px + 2px + 1rem);
  }

  .chart-empty {
    align-items: center;
    box-sizing: border-box;
    display: flex;
    min-height: var(--overview-chart-height);
  }

  .content-card {
    width: 100%;
  }

  .content-card::part(base) {
    width: 100%;
  }

  .content-card::part(header) {
    background-color: transparent;
    border-bottom: 1px solid var(--console-hairline);
    padding: var(--sl-spacing-medium);
  }

  .card-head {
    align-items: center;
    display: flex;
    flex-wrap: wrap;
    gap: var(--sl-spacing-small);
    justify-content: space-between;
    min-height: 32px;
  }

  /* The filter names itself; its label is for screen readers. */
  sl-radio-group::part(form-control-label) {
    clip: rect(0 0 0 0);
    height: 1px;
    overflow: hidden;
    position: absolute;
    white-space: nowrap;
    width: 1px;
  }

  sl-radio-button::part(button) {
    font-size: var(--sl-font-size-x-small);
  }

  .title {
    color: var(--sl-color-neutral-900);
    font-size: var(--console-text-card-title);
    font-weight: 600;
  }

  .range {
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
  }

  .body {
    display: flex;
    flex-direction: column;
    gap: var(--sl-spacing-small);
  }

  .primary-value {
    color: var(--sl-color-neutral-900);
    font-size: 2rem;
    font-variant-numeric: tabular-nums;
    font-weight: 700;
    line-height: 1.1;
  }

  .primary-label,
  .meta {
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
  }

  .figures {
    color: var(--sl-color-neutral-800);
    display: flex;
    flex-wrap: wrap;
    font-size: var(--console-text-meta);
    font-variant-numeric: tabular-nums;
    gap: 2px var(--sl-spacing-x-small);
  }

  .figures .sep {
    color: var(--console-meta-color);
  }

  .link-button {
    background: none;
    border: none;
    color: var(--sl-color-primary-600);
    cursor: pointer;
    font: inherit;
    padding: 0;
  }

  .link-button[aria-pressed='true'] {
    font-weight: 600;
    text-decoration: underline;
  }

  a {
    color: var(--sl-color-primary-600);
    text-decoration: none;
  }

  a:hover,
  .link-button:hover {
    text-decoration: underline;
  }

  .footer {
    align-items: center;
    display: flex;
    flex-wrap: wrap;
    font-size: var(--sl-font-size-small);
    gap: var(--sl-spacing-small);
    justify-content: space-between;
  }

  /* Rows: a hairline between them, weight and size rank the lines. */
  .outputs,
  .checks {
    display: flex;
    flex-direction: column;
  }

  .output-row,
  .check-row {
    border-top: 1px solid var(--console-hairline);
    min-width: 0;
    padding: var(--sl-spacing-x-small) 0;
  }

  .output-main,
  .check-row {
    align-items: baseline;
    display: flex;
    gap: var(--sl-spacing-small);
    justify-content: space-between;
    min-width: 0;
  }

  .row-primary {
    font-size: var(--sl-font-size-small);
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .output-when,
  .output-meta,
  .check-value {
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }

  .output-meta {
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .check-value {
    color: var(--sl-color-neutral-900);
    font-weight: 600;
  }

  .scope {
    color: var(--console-meta-color);
    font-size: 0.75rem;
    font-weight: 600;
    letter-spacing: 0.04em;
    padding-top: var(--sl-spacing-x-small);
    text-transform: uppercase;
  }

  .show-all {
    align-self: flex-start;
    font-size: var(--console-text-meta);
    padding-top: var(--sl-spacing-x-small);
  }

  .empty-line {
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
    padding: var(--sl-spacing-x-small) 0;
  }

  /* Summary first on a phone: the detail opens in place. */
  .detail-toggle,
  .detail-toggle-summary {
    display: none;
  }

  @media (max-width: 768px) {
    .detail-toggle-summary {
      display: flex;
    }

    .detail-toggle {
      align-self: flex-start;
      display: inline-flex;
    }

    .detail:not(.open) {
      display: none;
    }
  }
`;
