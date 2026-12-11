import { css } from 'lit';

export const callRuleStyles = css`
  :host {
    font-family: var(--sl-font-sans);
    font-size: 14px;
    color: var(--console-body-color);
  }
  * {
    box-sizing: border-box;
  }
  button,
  input,
  select {
    font: inherit;
  }
  button,
  summary,
  label.pick {
    cursor: pointer;
  }
  button {
    color: inherit;
  }
  button:disabled {
    cursor: default;
  }
  button:focus-visible,
  summary:focus-visible,
  input:focus-visible,
  select:focus-visible,
  a:focus-visible {
    outline: var(--sl-focus-ring);
    outline-offset: 2px;
  }
  input[type='checkbox'],
  input[type='radio'] {
    accent-color: var(--sl-color-primary-600);
    width: 16px;
    height: 16px;
    flex: none;
    margin: 0;
  }
  .step {
    position: relative;
    padding: 20px 0 0 36px;
  }
  .step::before {
    content: '';
    position: absolute;
    left: 11px;
    top: 44px;
    bottom: -20px;
    width: 1px;
    background: var(--console-hairline);
  }
  .step:last-child::before {
    display: none;
  }
  h3,
  h4,
  p {
    margin: 0;
  }
  .step-heading {
    margin: 0;
    line-height: 24px;
  }
  .step-toggle {
    display: flex;
    align-items: center;
    text-align: left;
    background: none;
    border: 0;
    padding: 0;
    min-height: 26px;
    width: 100%;
    font-size: 17px;
    font-weight: 600;
    letter-spacing: -0.02em;
  }
  .step-toggle:disabled {
    color: var(--console-meta-color);
  }
  .step-number {
    position: absolute;
    left: 0;
    top: 21px;
    width: 24px;
    height: 24px;
    border-radius: 50%;
    border: 1px solid var(--console-button-border);
    display: grid;
    place-items: center;
    font-size: 12px;
    font-weight: 600;
  }
  [data-active] .step-number,
  .done .step-number {
    color: var(--console-link-color);
    border-color: var(--console-link-color);
  }
  .step-number sl-icon {
    font-size: 14px;
  }
  .summary,
  .muted,
  .source,
  .footnote {
    color: var(--console-meta-color);
    font-size: 13px;
    font-weight: 400;
  }
  .summary {
    overflow-wrap: anywhere;
    margin-top: 3px;
  }
  .step-body {
    margin-top: 12px;
  }
  .bar,
  .row,
  .actions,
  .decision,
  .outcome,
  .row-actions {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .bar,
  .actions {
    justify-content: space-between;
  }
  .bar {
    margin: 15px 0 6px;
  }
  h4,
  .label {
    font-size: 13px;
    font-weight: 600;
  }
  .count {
    font-variant-numeric: tabular-nums;
  }
  .all {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    cursor: pointer;
    font-size: 13px;
  }
  .calls {
    border-top: 1px solid var(--console-hairline);
  }
  .call {
    border-bottom: 1px solid var(--console-hairline);
  }
  .row {
    min-height: 47px;
    justify-content: space-between;
    gap: 5px;
  }
  .pick {
    display: flex;
    align-items: center;
    gap: 9px;
    min-width: 0;
    flex: 1;
    padding: 5px 0;
  }
  .call-text {
    min-width: 0;
    display: block;
  }
  .call-title,
  .source {
    display: block;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .call-title {
    font-weight: 550;
    font-size: 13px;
  }
  .source {
    font-size: 12px;
    margin-top: 2px;
  }
  .icon-button {
    flex: none;
    border: 0;
    background: transparent;
    color: var(--console-meta-color);
    padding: 7px;
    display: grid;
    place-items: center;
    border-radius: 4px;
  }
  .icon-button:hover,
  .quiet:hover {
    background: var(--console-hover-tint);
  }
  pre,
  code {
    font: 12px/1.5 var(--sl-font-mono);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
  pre {
    margin: 4px 0 10px;
    max-height: 140px;
    overflow: auto;
    padding: 6px 0;
  }
  .arguments {
    margin: 0 0 10px 24px;
    font-size: 13px;
  }
  .argument {
    display: grid;
    grid-template-columns: minmax(76px, 0.85fr) minmax(0, 1.15fr);
    gap: 8px;
    align-items: baseline;
    padding: 4px 0;
    overflow-wrap: anywhere;
  }
  .argument code {
    color: var(--console-meta-color);
  }
  .arguments details {
    margin: 2px 0;
  }
  .argument details:has(pre) {
    min-width: 0;
  }
  .choice {
    display: flex;
    align-items: baseline;
    gap: 8px;
    border: 0;
    background: none;
    text-align: left;
    padding: 7px 0;
    overflow-wrap: anywhere;
    line-height: 1.35;
    max-width: 100%;
  }
  .choice input {
    align-self: center;
  }
  .coverage {
    color: var(--console-meta-color);
    font-variant-numeric: tabular-nums;
    font-weight: 400;
  }
  .chosen {
    font-weight: 600;
  }
  .proposals {
    margin: 14px 0;
  }
  .words {
    margin: 14px 0 8px;
  }
  .text-input,
  select {
    width: 100%;
    background: var(--console-page);
    color: var(--console-body-color);
    border: 1px solid var(--console-button-border);
    border-radius: 4px;
    min-height: 36px;
    padding: 6px 9px;
  }
  .words .row {
    margin-top: 5px;
  }
  .quiet,
  .primary {
    border: 1px solid var(--console-button-border);
    border-radius: 4px;
    background: transparent;
    min-height: 36px;
    padding: 6px 12px;
    font-weight: 550;
  }
  .primary {
    background: var(--sl-color-primary-600);
    color: var(--sl-color-neutral-0);
    border-color: transparent;
  }
  .primary:disabled,
  .quiet:disabled {
    opacity: 0.55;
  }
  .link,
  summary,
  a {
    color: var(--console-link-color);
  }
  .link {
    padding: 4px 0;
    background: none;
    border: 0;
    font: inherit;
  }
  details {
    margin: 9px 0;
  }
  .builder {
    display: grid;
    grid-template-columns: 1.2fr 1fr 1fr;
    gap: 6px;
    margin: 9px 0;
    align-items: end;
  }
  .builder label {
    min-width: 0;
    font-size: 12px;
  }
  .builder input,
  .builder select {
    margin-top: 3px;
  }
  .cards {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 7px;
    margin: 12px 0 18px;
  }
  .card {
    display: grid;
    gap: 6px;
    position: relative;
    border: 1px solid var(--console-button-border);
    border-radius: 5px;
    padding: 11px 9px;
    cursor: pointer;
  }
  .card:has(:checked) {
    border-color: var(--console-link-color);
    background: var(--console-selected-tint);
  }
  .card:focus-within {
    outline: var(--sl-focus-ring);
  }
  .card input {
    position: absolute;
    opacity: 0;
  }
  .card sl-icon {
    font-size: 18px;
  }
  .card small {
    color: var(--console-meta-color);
    font-size: 12px;
    line-height: 1.25;
  }
  .allow {
    color: var(--sl-color-success-700);
  }
  .require_approval {
    color: var(--sl-color-warning-700);
  }
  .deny {
    color: var(--sl-color-danger-700);
  }
  .workflow select,
  .position select {
    margin: 5px 0;
  }
  .outcome {
    gap: 4px;
    font-size: 12px;
    font-weight: 600;
    white-space: nowrap;
  }
  .order {
    padding-inline-start: 24px;
    font-size: 13px;
  }
  .order li {
    padding: 3px 0 3px 4px;
    overflow-wrap: anywhere;
  }
  .draft {
    font-weight: 600;
    color: var(--console-link-color);
  }
  .sentence {
    margin-bottom: 10px;
    font-size: 14px;
    line-height: 1.45;
    overflow-wrap: anywhere;
  }
  .actions {
    justify-content: flex-end;
  }
  .error {
    color: var(--sl-color-danger-700);
    margin: 7px 0;
    overflow-wrap: anywhere;
  }
  .notice {
    color: var(--sl-color-warning-700);
    margin: 7px 0;
    font-size: 13px;
  }
  .section-label {
    margin-top: 13px;
  }
  @media (max-width: 540px) {
    .step {
      padding: 16px 0 0 30px;
    }
    .step-number {
      top: 17px;
    }
    .bar {
      flex-wrap: wrap;
    }
    .builder {
      grid-template-columns: 1fr 1fr;
    }
    .builder label:first-child {
      grid-column: span 2;
    }
  }
`;
