import { css } from 'lit';

const modelHost = css`:host(:is(model-directory, add-model, model-price-history, [data-model-console]))`;

export const modelStyles = css`
  ${modelHost} {
    display: block;
    color: var(--sl-color-neutral-900);
    font-size: var(--console-text-body);
    --target: 32px;
    overflow-wrap: anywhere;
  }
  .model-tabs,
  .neighbours,
  .bar,
  .tools {
    display: flex;
    align-items: center;
    gap: var(--sl-spacing-small);
    flex-wrap: wrap;
  }
  .model-tabs {
    gap: var(--sl-spacing-large);
    border-bottom: 1px solid var(--console-hairline);
    margin-block: var(--sl-spacing-small);
  }
  .model-tabs a,
  .model-tabs button,
  .neighbours a,
  .neighbours button {
    display: inline-flex;
    align-items: center;
    min-height: var(--target);
    background: none;
    border: none;
    padding: 0;
    color: var(--console-link-color);
    font: inherit;
    cursor: pointer;
  }
  .model-tabs a,
  .model-tabs button {
    min-height: 44px;
    color: var(--console-meta-color);
    border-bottom: 2px solid transparent;
    font-weight: 500;
  }
  .model-tabs [aria-current] {
    color: inherit;
    border-color: var(--console-action);
  }
  .neighbours {
    gap: var(--sl-spacing-large);
    margin-bottom: var(--sl-spacing-small);
  }
  .bar {
    margin-block: var(--sl-spacing-medium) var(--sl-spacing-small);
  }
  .bar input,
  .bar select,
  .bar button,
  .tools button {
    color: inherit;
    background: var(--console-button-face);
    font: inherit;
    border: 1px solid var(--console-button-border);
    border-radius: var(--sl-border-radius-medium);
    height: var(--target);
    min-width: 0;
    max-width: 100%;
    padding: 0 var(--sl-spacing-small);
    box-sizing: border-box;
  }
  .bar input {
    width: min(100%, 19rem);
    background: transparent;
  }
  .bar button,
  .bar select,
  .tools button {
    cursor: pointer;
  }
  .bar button:hover,
  .tools button:hover {
    background: var(--console-hover-tint);
  }
  .bar option {
    background: var(--console-surface);
  }
  .bar .count {
    margin-inline-start: auto;
  }
  .muted,
  .count,
  .caption {
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
  }
  .error {
    color: var(--sl-color-danger-700);
  }
  .sheet {
    background: var(--console-surface);
    border-radius: var(--console-card-radius);
    margin-block: var(--sl-spacing-medium);
    overflow: hidden;
  }
  .sheet h2,
  .sheet .line {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: var(--sl-spacing-small);
    margin: 0;
    padding: var(--sl-spacing-medium) var(--sl-spacing-large);
  }
  .sheet h2 {
    font-size: var(--console-text-card-title);
    font-weight: 600;
    flex-wrap: wrap;
  }
  .sheet .line {
    border-top: 1px solid var(--console-hairline);
    line-height: 1.55;
  }
  .sheet .line > div {
    min-width: 0;
  }
  .sheet summary {
    cursor: pointer;
    min-height: var(--target);
    display: flex;
    align-items: center;
    padding: var(--sl-spacing-small) var(--sl-spacing-large);
  }
  .sheet summary::before {
    content: '›';
    margin-right: var(--sl-spacing-small);
  }
  .sheet details[open] summary::before {
    transform: rotate(90deg);
  }
  .sketch {
    display: block;
    width: 60%;
    height: 1em;
    background: var(--sl-color-neutral-200);
    border-radius: var(--sl-border-radius-medium);
  }
  .console-form::part(footer) {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sl-spacing-small);
  }
  .console-form::part(title) {
    font-size: var(--console-stat-value);
    font-weight: 600;
  }
  .console-form::part(body) {
    line-height: 1.55;
    overflow-wrap: anywhere;
  }
  .console-form::part(panel) {
    width: min(38rem, 95vw);
  }
  .console-form::part(header),
  .console-form::part(body) {
    border-bottom: 1px solid var(--console-hairline);
  }
  @media (max-width: 767px), (pointer: coarse) {
    ${modelHost} {
      --target: 44px;
    }
    ${modelHost} sl-button::part(base),
    ${modelHost} sl-select::part(combobox),
    ${modelHost} sl-input::part(base) {
      min-height: 44px;
    }
    ${modelHost} sl-button::part(label) {
      display: flex;
      align-items: center;
    }
    .neighbours {
      gap: var(--sl-spacing-small);
    }
  }
  @media (max-width: 767px) {
    .bar input {
      width: 100%;
    }
    .bar select {
      flex: 1;
    }
    .sheet h2,
    .sheet .line {
      padding: var(--sl-spacing-medium);
    }
    .console-form::part(panel) {
      width: 100vw;
      max-width: none;
      max-height: 100dvh;
      height: 100dvh;
      border-radius: 0;
    }
    .console-form::part(body) {
      flex: 1;
      overflow: auto;
    }
    .console-form::part(footer) {
      padding-bottom: max(
        env(safe-area-inset-bottom),
        var(--sl-spacing-medium)
      );
    }
  }
`;
