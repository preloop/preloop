import { css, html } from 'lit';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';

/** Keep the same search and compact controls across the People tabs. */
export const peopleControls = css`
  .filters {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sl-spacing-small);
    align-items: center;
    flex: 1;
    min-width: 0;
    --sl-input-height-small: 32px;
    --sl-input-font-size-small: var(--console-text-body);
  }
  .filters sl-input {
    flex: 1 1 12rem;
    max-width: 20rem;
    min-width: 0;
  }
  .filters sl-select {
    width: 10rem;
    max-width: 100%;
  }
  .filters .toggle,
  .filters .phone-sort {
    display: none;
  }
  .filters .choices {
    display: contents;
  }
  @media (max-width: 767px), (pointer: coarse) {
    .filters {
      --sl-input-height-small: 44px;
    }
    .filters a {
      display: inline-flex;
      align-items: center;
      min-height: 44px;
    }
  }
  @media (max-width: 767px) {
    .filters {
      flex-basis: 100%;
    }
    .filters sl-input {
      max-width: none;
      flex-basis: 55%;
    }
    .filters .toggle,
    .filters .phone-sort {
      display: block;
    }
    .filters .choices {
      display: flex;
      flex-wrap: wrap;
      gap: var(--sl-spacing-small);
      flex-basis: 100%;
    }
    .filters .choices:not([data-open]) {
      display: none;
    }
    .filters sl-select {
      min-width: 0;
      flex: 1 1 9rem;
    }
    console-windowed-list {
      --console-narrow-sort: none;
    }
  }
`;

export function peopleSearch(
  label: string,
  value: string,
  change: (value: string) => void
): unknown {
  return html`<sl-input
    type="search"
    size="small"
    clearable
    placeholder=${label}
    aria-label=${label}
    .value=${value}
    @sl-input=${(e: Event) => change((e.target as HTMLInputElement).value)}
    ><sl-icon slot="prefix" name="search"></sl-icon
  ></sl-input>`;
}

export function peopleFilters(
  open: boolean,
  toggle: () => void,
  choices: unknown
): unknown {
  return html`<sl-button
      class="toggle"
      size="small"
      aria-expanded=${String(open)}
      aria-controls="people-choices"
      @click=${toggle}
      >Filters</sl-button
    >
    <div class="choices" id="people-choices" ?data-open=${open}>
      ${choices}
    </div>`;
}

export function peopleSelect(
  label: string,
  value: string,
  options: readonly (readonly string[])[],
  change: (value: string) => void,
  phoneOnly = false
): unknown {
  return html`<sl-select
    size="small"
    class=${phoneOnly ? 'phone-sort' : ''}
    aria-label=${label}
    .value=${value}
    @sl-change=${(e: Event) => change((e.target as HTMLSelectElement).value)}
  >
    ${options.map(([key, text]) => html`<sl-option value=${key}>${text}</sl-option>`)}
  </sl-select>`;
}
