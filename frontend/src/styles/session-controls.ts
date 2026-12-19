import { css } from 'lit';

export const sessionControls = css`
  :host {
    --hit: 32px;
    font-size: var(--console-text-body);
    color: var(--console-body-color);
    line-height: 1.45;
  }
  .meta {
    font-size: var(--console-text-meta);
    color: var(--console-meta-color);
  }
  button,
  .button,
  input,
  select {
    font: inherit;
    box-sizing: border-box;
    min-width: 0;
    min-height: var(--hit);
    color: inherit;
    border-radius: var(--sl-border-radius-medium);
    border: 1px solid var(--console-button-border);
    background: var(--console-button-face);
    padding: 0 10px;
  }
  input,
  select {
    width: 100%;
    min-height: calc(var(--hit) + 2px);
  }
  option {
    color: var(--console-body-color);
    background: var(--console-surface);
  }
  button,
  .button {
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 8px;
    min-width: var(--hit);
    padding-inline: 12px;
    max-width: 100%;
    overflow-wrap: anywhere;
    font-size: var(--console-text-meta);
    font-weight: 500;
    text-decoration: none;
  }
  button:hover,
  .button:hover {
    background: var(--console-hover-tint);
    color: inherit;
  }
  button:disabled,
  button[aria-disabled='true'] {
    cursor: default;
    color: var(--console-meta-color);
  }
  .link {
    border: none;
    background: none;
    color: var(--console-link-color);
    padding-inline: 6px;
  }
  .primary {
    background: var(--console-action);
    border: none;
    color: var(--sl-color-neutral-0);
  }
  .primary:hover {
    background: var(--console-action-hover);
    color: var(--sl-color-neutral-0);
  }
  .primary:disabled,
  .primary[aria-disabled='true'] {
    opacity: 0.6;
  }
  sl-icon {
    flex: none;
    font-size: var(--console-text-body);
  }
  @media (max-width: 767px), (pointer: coarse) {
    :host {
      --hit: 44px;
    }
  }
`;
