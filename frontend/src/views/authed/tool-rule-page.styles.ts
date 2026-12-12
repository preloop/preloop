import { css } from 'lit';

export const rulePageStyles = css`
  :host {
    display: block;
    color: var(--console-body-color);
    font: inherit;
    padding-bottom: 100px;
    --muted: var(--console-meta-color);
    --line: var(--console-hairline);
    --blue: var(--sl-color-primary-600);
  }
  * {
    box-sizing: border-box;
  }
  .page {
    max-width: 1180px;
    margin: 0 auto;
  }
  nav {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    font-size: 13px;
    color: var(--muted);
  }
  a,
  .link {
    color: var(--blue);
    text-decoration: none;
  }
  a:hover,
  .link:hover {
    text-decoration: underline;
  }
  h1 {
    font-size: clamp(25px, 2.4vw, 36px);
    line-height: 1.15;
    letter-spacing: -0.04em;
    font-weight: 580;
    margin: 15px 0 7px;
  }
  .tool-heading {
    margin: 0;
    color: var(--muted);
    font-size: 14px;
    overflow-wrap: anywhere;
  }
  .tool-heading code {
    color: var(--console-body-color);
  }
  .workspace {
    display: grid;
    grid-template-columns: minmax(0, 1.14fr) minmax(0, 1fr);
    gap: clamp(16px, 2vw, 32px);
    align-items: start;
    margin-top: 24px;
  }
  .editor,
  .rail {
    min-width: 0;
  }
  .rail {
    position: sticky;
    top: 8px;
    display: grid;
    gap: 13px;
  }
  .step,
  .advanced {
    border-bottom: 1px solid var(--line);
    margin: 0;
  }
  .step:first-child {
    border-top: 1px solid var(--line);
  }
  button,
  input,
  select,
  textarea {
    font: inherit;
    color: inherit;
  }
  button {
    cursor: pointer;
  }
  button:disabled {
    opacity: 0.52;
    cursor: default;
  }
  button:focus-visible,
  select:focus-visible,
  input:focus-visible,
  textarea:focus-visible,
  summary:focus-visible,
  a:focus-visible {
    outline: 2px solid var(--blue);
    outline-offset: 3px;
  }
  .step-toggle,
  .advanced > summary {
    display: flex;
    align-items: center;
    gap: 12px;
    width: 100%;
    text-align: left;
    background: none;
    border: 0;
    padding: 16px 0;
    cursor: pointer;
    list-style: none;
  }
  summary::-webkit-details-marker {
    display: none;
  }
  .step-no {
    flex: none;
    display: grid;
    place-items: center;
    width: 25px;
    height: 25px;
    border: 1px solid var(--line);
    border-radius: 50%;
    font: 500 12px var(--sl-font-sans);
    color: var(--muted);
  }
  .step.active .step-no {
    background: var(--sl-color-primary-100);
    border-color: transparent;
    color: var(--blue);
  }
  h2,
  h3,
  p {
    margin: 0;
  }
  h2,
  .step-name {
    font-size: 17px;
    font-weight: 590;
    letter-spacing: -0.015em;
  }
  .summary {
    font-size: 13px;
    color: var(--muted);
    margin-left: auto;
    max-width: 52%;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .chev {
    margin-left: auto;
    font-size: 13px;
    color: var(--muted);
  }
  .summary + .chev {
    margin-left: 0;
  }
  .step-body {
    padding: 0 0 19px 37px;
  }
  .choices {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 7px;
  }
  .choice {
    min-height: 84px;
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    justify-content: center;
    gap: 8px;
    border: 1px solid var(--line);
    border-radius: 5px;
    background: var(--console-surface);
    padding: 11px 9px;
    font-size: 13px;
    font-weight: 560;
  }
  .choice:hover,
  .choice[aria-pressed='true'] {
    border-color: var(--blue);
  }
  .choice sl-icon {
    font-size: 19px;
  }
  .allow {
    color: var(--sl-color-success-600);
  }
  .require_approval {
    color: var(--sl-color-warning-600);
  }
  .deny {
    color: var(--sl-color-danger-600);
  }
  .panel {
    padding: 17px 19px;
    background: var(--console-surface);
    border-radius: 6px;
    min-width: 0;
  }
  .sentence-panel {
    border-left: 3px solid var(--blue);
  }
  .sentence {
    margin-top: 7px;
    font-size: 18px;
    line-height: 1.4;
    letter-spacing: -0.02em;
    overflow-wrap: anywhere;
  }
  .eyeline {
    font-size: 12px;
    font-weight: 600;
    letter-spacing: 0.025em;
    color: var(--muted);
  }
  .panel h3 {
    font-size: 16px;
    line-height: 1.35;
    font-weight: 600;
  }
  .help,
  .sub {
    font-size: 13px;
    color: var(--muted);
    line-height: 1.5;
  }
  .sub {
    margin-top: 4px;
  }
  .options,
  .actions,
  .chips,
  .info-row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
  }
  .options {
    margin-bottom: 13px;
  }
  .actions {
    margin-top: 14px;
  }
  .option,
  .small,
  .chip,
  .move,
  .primary,
  .secondary {
    border-radius: 4px;
    padding: 7px 10px;
    background: transparent;
    border: 1px solid var(--line);
    font-size: 13px;
  }
  .option[aria-pressed='true'] {
    background: var(--sl-color-primary-100);
    color: var(--blue);
    border-color: var(--blue);
  }
  .link {
    border: 0;
    background: none;
    padding: 4px 0;
    text-align: left;
    font-size: 13px;
  }
  .primary {
    background: var(--sl-color-primary-600);
    color: var(--sl-color-neutral-0);
    border-color: transparent;
    font-weight: 600;
    padding: 9px 16px;
  }
  .secondary {
    padding: 9px 14px;
  }
  label {
    display: grid;
    gap: 5px;
    font-size: 13px;
    color: var(--muted);
  }
  input:not([type='checkbox']),
  select,
  textarea {
    width: 100%;
    min-width: 0;
    max-width: 100%;
    background: var(--console-surface);
    color: var(--console-body-color);
    border: 1px solid var(--sl-color-neutral-300);
    border-radius: 4px;
    padding: 8px 9px;
    font-size: 14px;
  }
  select {
    color-scheme: inherit;
    text-overflow: ellipsis;
  }
  option {
    background: var(--console-surface);
    color: var(--console-body-color);
  }
  textarea {
    resize: vertical;
    min-height: 65px;
    line-height: 1.5;
  }
  .row {
    padding-block: 10px;
    border-top: 1px solid var(--line);
    min-width: 0;
  }
  .row-fields {
    display: grid;
    grid-template-columns: minmax(95px, 0.85fr) minmax(90px, 1fr);
    gap: 9px;
    margin-top: 10px;
  }
  .row .info-row {
    justify-content: space-between;
    margin-top: 5px;
  }
  .row .help {
    margin-top: 4px;
  }
  .kind {
    font-family: var(--sl-font-mono);
    font-size: 12px;
  }
  .chip {
    display: inline-flex;
    gap: 5px;
    max-width: 100%;
    font-size: 12px;
    text-align: left;
    overflow: hidden;
  }
  .chip span {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .chips {
    margin-top: 8px;
  }
  .pinned {
    border-left: 3px solid var(--sl-color-warning-600);
  }
  .pinned-header {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .pinned-header a {
    margin-left: auto;
    font-size: 12px;
  }
  .order {
    list-style: none;
    padding: 0;
    margin: 9px 0 0;
    max-height: 180px;
    overflow: auto;
    scrollbar-width: thin;
  }
  .order li {
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: 34px;
    border-top: 1px solid var(--line);
    font-size: 13px;
    padding: 2px 3px;
  }
  .order .current {
    border-left: 2px solid var(--blue);
    background: var(--sl-color-primary-100);
    padding-left: 6px;
    cursor: grab;
  }
  .position {
    color: var(--muted);
    width: 1.3em;
    font-variant-numeric: tabular-nums;
  }
  .rule-label {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .move {
    border: none;
    padding: 4px 7px;
    font-size: 16px;
  }
  .advanced > summary {
    font-size: 15px;
    font-weight: 550;
  }
  .advanced .step-body {
    display: grid;
    gap: 12px;
  }
  .advanced summary sl-icon {
    width: 25px;
    color: var(--muted);
  }
  .workflow-facts {
    margin: 12px 0 0;
    display: grid;
    grid-template-columns: max-content 1fr;
    gap: 6px 12px;
    font-size: 13px;
  }
  .workflow-facts dt {
    color: var(--muted);
  }
  .workflow-facts dd {
    margin: 0;
    overflow-wrap: anywhere;
  }
  .words {
    margin: 13px 0 0;
  }
  .words .small {
    margin-top: 8px;
  }
  pre,
  code {
    font-family: var(--sl-font-mono);
    overflow-wrap: anywhere;
  }
  pre {
    white-space: pre-wrap;
    max-height: 145px;
    overflow: auto;
  }
  .savebar {
    z-index: 5;
    position: fixed;
    inset: auto 0 0 var(--console-main-offset, 0px);
    background: var(--console-surface);
    border-top: 1px solid var(--line);
    padding: 12px var(--console-page-padding-x, 24px)
      max(12px, env(safe-area-inset-bottom));
  }
  .save-inner {
    display: flex;
    align-items: center;
    gap: 14px;
    max-width: 1180px;
    margin: auto;
  }
  .save-copy {
    flex: 1;
    min-width: 0;
    color: var(--muted);
    font-size: 13px;
    overflow-wrap: anywhere;
  }
  [role='alert'] {
    color: var(--sl-color-danger-600);
    font-size: 13px;
    margin: 8px 0;
    overflow-wrap: anywhere;
  }
  .preset {
    margin: 14px 0;
  }
  .preset summary {
    cursor: pointer;
    font-size: 14px;
    font-weight: 600;
  }
  .check {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  @media (min-width: 1000px) and (max-height: 800px) {
    .rail {
      position: sticky;
      max-height: calc(100dvh - 146px);
      overflow: auto;
      scrollbar-width: thin;
    }
  }
  @media (max-width: 1050px) {
    .workspace {
      gap: 16px;
    }
    .step-body {
      padding-left: 0;
    }
    .panel {
      padding: 14px;
    }
    .choice {
      padding: 9px 6px;
    }
  }
  @media (max-width: 850px) {
    .workspace {
      grid-template-columns: 1fr;
    }
    .rail {
      position: static;
    }
    .save-inner {
      gap: 8px;
    }
    .save-copy {
      font-size: 12px;
    }
    .savebar {
      padding: 10px 14px;
    }
    .step-body {
      padding-left: 0;
    }
    .choices {
      gap: 6px;
    }
    .choice {
      min-height: 66px;
    }
    .page {
      padding-bottom: 30px;
    }
  }
  @media (max-width: 480px) {
    .workspace {
      margin-top: 15px;
    }
    .save-copy {
      display: -webkit-box;
      -webkit-line-clamp: 3;
      -webkit-box-orient: vertical;
      overflow: hidden;
    }
    .save-inner > .secondary {
      display: none;
    }
    .summary {
      max-width: 46%;
    }
    .tool-heading {
      font-size: 13px;
    }
    .step-toggle,
    .advanced > summary {
      padding: 13px 0;
    }
    .panel {
      padding: 14px 12px;
    }
  }
`;
