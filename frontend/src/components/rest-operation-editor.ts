import { LitElement, css, html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import {
  METHODS,
  isRead,
  suggestedToolName,
  type ManualOperation,
} from '../utils/rest-api';

interface Field {
  name: string;
  in: 'query' | 'header';
  type: string;
  required: boolean;
}

const value = (event: Event): string =>
  (event.target as HTMLInputElement).value;

/** Describe one operation by hand. Emits `operation-added`. */
@customElement('rest-operation-editor')
export class RestOperationEditor extends LitElement {
  @state() private method = 'GET';
  @state() private path = '';
  @state() private toolName = '';
  @state() private description = '';
  @state() private fields: Field[] = [];
  @state() private body = '';
  @state() private error = '';

  static styles = css`
    :host {
      display: grid;
      gap: var(--sl-spacing-small);
      padding: var(--sl-spacing-medium);
      border: 1px solid var(--console-hairline);
      border-radius: var(--sl-border-radius-small);
    }
    .row {
      display: grid;
      grid-template-columns: 8rem minmax(0, 1fr);
      gap: var(--sl-spacing-small);
    }
    .field {
      display: grid;
      grid-template-columns: minmax(0, 1fr) 7rem 7rem auto auto;
      align-items: end;
      gap: var(--sl-spacing-x-small);
    }
    .buttons {
      display: flex;
      flex-wrap: wrap;
      gap: var(--sl-spacing-x-small);
    }
    p {
      margin: 0;
    }
    [role='alert'] {
      color: var(--sl-color-danger-700);
      overflow-wrap: anywhere;
    }
    @media (max-width: 767px) {
      .row,
      .field {
        grid-template-columns: minmax(0, 1fr);
      }
    }
  `;

  /** An open editor with something in it is not saved with the service. */
  get dirty(): boolean {
    return !!(this.path.trim() || this.description.trim() || this.body.trim());
  }

  private change(index: number, values: Partial<Field>): void {
    this.fields = this.fields.map((field, at) =>
      at === index ? { ...field, ...values } : field
    );
  }

  private add(): void {
    const path = this.path.trim();
    if (!path.startsWith('/')) {
      this.error = 'The path starts with a slash, for example /v1/items/{id}.';
      return;
    }
    const fields = this.fields.filter((field) => field.name.trim());
    let body: ManualOperation['body'] = null;
    if (this.body.trim() && !isRead(this.method)) {
      try {
        const schema: unknown = JSON.parse(this.body);
        if (!schema || typeof schema !== 'object' || Array.isArray(schema))
          throw new Error();
        body = { required: true, schema: schema as Record<string, unknown> };
      } catch {
        this.error = 'The body schema is not a JSON object.';
        return;
      }
    }
    this.error = '';
    const detail: ManualOperation = {
      method: this.method,
      path,
      name: this.toolName.trim() || suggestedToolName(this.method, path),
      description: this.description.trim() || null,
      parameters: fields.map((field) => ({
        name: field.name.trim(),
        in: field.in,
        required: field.required,
        schema: { type: field.type },
      })),
      body,
    };
    this.dispatchEvent(new CustomEvent('operation-added', { detail }));
  }

  render() {
    return html`
      <div class="row">
        <sl-select
          size="small"
          label="Method"
          name="method"
          .value=${this.method}
          @sl-change=${(e: Event) => (this.method = value(e))}
        >
          ${METHODS.map((name) => html`<sl-option value=${name}>${name}</sl-option>`)}
        </sl-select>
        <sl-input
          size="small"
          label="Path"
          name="path"
          placeholder="/v1/items/{id}"
          help-text="Placeholders in braces become arguments."
          .value=${this.path}
          @sl-input=${(e: Event) => (this.path = value(e))}
        ></sl-input>
      </div>
      <sl-input
        size="small"
        label="Tool name (optional)"
        name="tool_name"
        placeholder=${this.path ? suggestedToolName(this.method, this.path) : 'get_item'}
        .value=${this.toolName}
        @sl-input=${(e: Event) => (this.toolName = value(e))}
      ></sl-input>
      <sl-input
        size="small"
        label="What it does"
        name="description"
        help-text="Agents read this to choose the tool."
        .value=${this.description}
        @sl-input=${(e: Event) => (this.description = value(e))}
      ></sl-input>
      ${this.fields.map(
        (field, index) =>
          html`<div class="field">
            <sl-input
              size="small"
              label="Parameter"
              placeholder="limit"
              .value=${field.name}
              @sl-input=${(e: Event) => this.change(index, { name: value(e) })}
            ></sl-input>
            <sl-select
              size="small"
              label="Sent in"
              .value=${field.in}
              @sl-change=${(e: Event) => this.change(index, { in: value(e) as Field['in'] })}
            >
              <sl-option value="query">Query</sl-option>
              <sl-option value="header">Header</sl-option>
            </sl-select>
            <sl-select
              size="small"
              label="Type"
              .value=${field.type}
              @sl-change=${(e: Event) => this.change(index, { type: value(e) })}
            >
              ${['string', 'integer', 'number', 'boolean'].map((type) => html`<sl-option value=${type}>${type}</sl-option>`)}
            </sl-select>
            <sl-checkbox
              size="small"
              ?checked=${field.required}
              @sl-change=${(e: Event) => this.change(index, { required: (e.target as HTMLInputElement).checked })}
              >Required</sl-checkbox
            >
            <sl-button
              size="small"
              variant="text"
              @click=${() => (this.fields = this.fields.filter((_, at) => at !== index))}
              >Remove</sl-button
            >
          </div>`
      )}
      ${
        isRead(this.method)
          ? nothing
          : html`<sl-textarea
              size="small"
              rows="4"
              label="Body schema (optional)"
              name="body_schema"
              placeholder='{"type": "object", "properties": {"name": {"type": "string"}}}'
              help-text="JSON Schema of the request body."
              .value=${this.body}
              @sl-input=${(e: Event) => (this.body = value(e))}
            ></sl-textarea>`
      }
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      <div class="buttons">
        <sl-button
          size="small"
          data-testid="add-parameter"
          @click=${() => (this.fields = [...this.fields, { name: '', in: 'query', type: 'string', required: false }])}
          >Add parameter</sl-button
        >
        <sl-button
          size="small"
          variant="primary"
          outline
          data-testid="add-operation"
          @click=${() => this.add()}
          >Add to the list</sl-button
        >
        <sl-button
          size="small"
          variant="text"
          @click=${() => this.dispatchEvent(new CustomEvent('editor-closed'))}
          >Cancel</sl-button
        >
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'rest-operation-editor': RestOperationEditor;
  }
}
