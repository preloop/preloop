import { css } from 'lit';

export const rulePageStyles = css`
  :host {
    display: block;
    color: var(--console-body-color);
    font: 14px/1.5 var(--sl-font-sans);
  }
  * {
    box-sizing: border-box;
    min-width: 0;
  }
  main {
    max-width: 820px;
    margin: 0 auto;
    padding: 24px;
    scroll-margin-top: 68px;
    overflow-wrap: anywhere;
  }
  main.wide {
    max-width: 1200px;
  }
  header,
  nav,
  footer,
  .split,
  .options,
  .chips,
  button,
  a,
  .choice,
  .argument {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  header,
  .split {
    justify-content: space-between;
  }
  nav,
  .options,
  .chips {
    flex-wrap: wrap;
  }
  nav {
    margin: 18px 0 24px;
    gap: 4px;
    color: var(--console-meta-color);
  }
  nav button {
    border: none;
    background: none;
    min-height: 36px;
    padding: 4px 8px;
    color: var(--sl-color-primary-600);
    text-align: left;
  }
  nav button[aria-current] {
    color: inherit;
    font-weight: 600;
    opacity: 1;
    border-bottom: 2px solid var(--sl-color-primary-600);
    border-radius: 0;
  }
  nav button:disabled:not([aria-current]) {
    color: inherit;
    opacity: 0.85;
  }
  .layout {
    display: grid;
    align-items: start;
    gap: 32px;
  }
  .wide .layout {
    grid-template-columns: minmax(0, 1.05fr) minmax(0, 1fr);
  }
  .editor {
    background: var(--console-surface);
    padding: 28px;
    border-radius: 6px;
  }
  fieldset {
    margin: 0;
    padding: 0;
    border: 0;
  }
  h2 {
    width: fit-content;
    font-weight: 550;
    font-size: 23px;
    margin: 0 0 20px;
    letter-spacing: -0.4px;
    outline: none;
  }
  h3 {
    margin: 0 0 8px;
    font-size: 16px;
    font-weight: 600;
  }
  small,
  .help {
    font-size: 13px;
    color: var(--console-meta-color);
  }
  .help {
    margin: 8px 0;
  }
  button,
  input,
  textarea,
  select {
    font: inherit;
    color: inherit;
    border: 1px solid var(--sl-color-neutral-300);
    border-radius: 4px;
    background: var(--console-page);
    padding: 8px 12px;
    max-width: 100%;
  }
  button,
  a,
  summary,
  .choice,
  .argument,
  input[type='checkbox'],
  select {
    cursor: pointer;
  }
  button {
    justify-content: center;
    min-height: 38px;
    background: none;
    overflow-wrap: anywhere;
  }
  button:hover:not(:disabled),
  button[aria-pressed='true'] {
    border-color: var(--sl-color-primary-600);
    color: var(--sl-color-primary-600);
  }
  button[aria-pressed='true'] {
    background: color-mix(in srgb, var(--sl-color-primary-600) 9%, transparent);
  }
  button:disabled {
    opacity: 0.55;
    cursor: default;
  }
  .primary {
    background: var(--sl-color-primary-600);
    color: var(--sl-color-neutral-0);
    border-color: transparent;
    font-weight: 600;
    padding-inline: 18px;
  }
  button.primary:hover:not(:disabled) {
    background: var(--sl-color-primary-700);
    color: var(--sl-color-neutral-0);
  }
  sl-icon {
    flex: none;
  }
  .back,
  .link,
  a {
    border: 0;
    color: var(--sl-color-primary-600);
    padding-left: 0;
    text-decoration: none;
  }
  a:hover,
  .link:hover {
    text-decoration: underline;
  }
  :focus-visible:not(h2) {
    outline: 2px solid var(--sl-color-primary-600);
    outline-offset: 2px;
  }
  label {
    display: block;
    font-size: 13px;
    font-weight: 500;
    margin: 14px 0 6px;
  }
  input,
  textarea,
  select {
    display: block;
    width: 100%;
    margin: 5px 0;
    font-size: 14px;
    font-weight: 400;
  }
  input[type='checkbox'] {
    width: 17px;
    height: 17px;
    flex: none;
    accent-color: var(--sl-color-primary-600);
  }
  textarea {
    resize: vertical;
    min-height: 64px;
  }
  .filters,
  .row-fields {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 12px;
  }
  .row + .row,
  .effect,
  tool-rule-ladder,
  footer {
    margin-top: 20px;
    padding-top: 16px;
    border-top: 1px solid var(--console-hairline);
  }
  footer {
    justify-content: space-between;
  }
  .choice,
  .argument {
    margin: 0;
    padding: 6px 0;
    gap: 10px;
    font-size: 14px;
    font-weight: 400;
  }
  .choice small {
    margin-left: auto;
    text-align: right;
  }
  .choice:hover span {
    text-decoration: underline;
  }
  .argument {
    align-items: flex-start;
  }
  .argument > div {
    min-width: 0;
    overflow-wrap: anywhere;
    flex: 1;
  }
  .skip:not(:focus) {
    position: absolute;
    clip-path: inset(100%);
    width: 1px;
    height: 1px;
    overflow: hidden;
  }
  .list {
    max-height: 300px;
    overflow: auto;
    scrollbar-width: thin;
    padding: 0 8px 0 3px;
  }
  .list .choice,
  .summary button {
    border: 0;
    border-bottom: 1px solid var(--console-hairline);
    border-radius: 0;
  }
  .summary button {
    padding: 12px 0;
    width: 100%;
    text-align: left;
    justify-content: space-between;
  }
  .summary small {
    flex: 0 0 68px;
  }
  .summary span {
    flex: 1;
  }
  details {
    margin: 14px 0;
    color: var(--console-meta-color);
  }
  pre {
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    max-height: 136px;
    overflow: auto;
    font: 13px/1.5 var(--sl-font-mono);
    margin: 6px 0;
  }
  .chips button {
    font-size: 13px;
    padding: 5px 8px;
    min-height: 30px;
  }
  .decisions button {
    flex: 1;
  }
  .allow,
  .allow sl-icon {
    color: var(--sl-color-success-700);
  }
  .require_approval,
  .require_approval sl-icon,
  .warning {
    color: var(--sl-color-warning-700);
  }
  .deny,
  .deny sl-icon,
  [role='alert'] {
    color: var(--sl-color-danger-700);
  }
  aside {
    padding: 14px 0;
  }
  .sentence {
    font-size: 18px;
    line-height: 1.55;
    margin: 6px 0 16px;
  }
  .effect h3 {
    margin: 0 0 16px;
    color: var(--sl-color-primary-600);
  }
  @media (max-width: 1000px) {
    .wide .layout {
      grid-template-columns: 1fr;
    }
    .layout {
      gap: 12px;
    }
  }
  @media (max-width: 600px) {
    main {
      padding: 12px;
    }
    .editor {
      padding: 16px;
    }
    nav {
      gap: 0;
      margin: 8px 0 14px;
    }
    nav button {
      padding: 4px;
    }
    .filters,
    .row-fields {
      grid-template-columns: 1fr;
      gap: 0;
    }
    button,
    nav button,
    .choice,
    select,
    input:not([type='checkbox']) {
      min-height: 44px;
    }
    h2 {
      font-size: 20px;
    }
    .options button {
      flex: auto;
      padding-inline: 8px;
    }
    .list {
      max-height: 240px;
    }
    .summary small {
      flex-basis: 54px;
    }
    .decisions button {
      flex: 1;
    }
  }
`;
