import { selectArrowStyles } from '../styles/page-frame';
import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { toolSetRequest, type ToolSet } from '../services/tool-sets';

@customElement('tool-set-binding')
export class ToolSetBinding extends LitElement {
  @property({ attribute: false }) sets: ToolSet[] | null = null;
  @property() value = '';
  @property() path = '';
  @state() private pending = false;
  @state() private error = '';
  static styles = css`
    select {
      font: inherit;
      max-width: 13rem;
      color: var(--sl-input-color);
      background: var(--sl-input-background-color);
      border: 1px solid var(--sl-input-border-color);
      border-radius: 4px;
      padding: 4px;
      ${selectArrowStyles}
    }
    [role='alert'] {
      display: block;
      color: var(--sl-color-danger-600);
    }
  `;
  private async bind(event: Event) {
    const control = event.target as HTMLSelectElement;
    const previous = this.value;
    this.pending = true;
    this.error = '';
    try {
      await toolSetRequest(this.path, 'PUT', {
        tool_set_id: control.value || null,
      });
      this.value = control.value;
      this.dispatchEvent(
        new CustomEvent('binding-changed', { detail: this.value })
      );
    } catch (error) {
      this.error = (error as Error).message;
      control.value = previous;
    } finally {
      this.pending = false;
    }
  }
  @property() emptyLabel = 'No direct assignment';
  render() {
    return html`<select
        part="select"
        aria-label="Tool set"
        ?disabled=${!this.sets || this.pending}
        @change=${this.bind}
      >
        <option value="" .selected=${!this.value}>${this.emptyLabel}</option>
        ${this.value && !this.sets?.some((set) => set.id === this.value) ? html`<option value=${this.value} selected>Assigned tool set</option>` : nothing}
        ${this.sets?.map((set) => html`<option value=${set.id} .selected=${this.value === set.id}>${set.name}</option>`)}</select
      >${this.error ? html`<span role="alert">${this.error}</span>` : nothing}`;
  }
}
