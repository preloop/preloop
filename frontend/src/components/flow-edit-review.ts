import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import './what-this-allows';
import { diffLines } from '../utils/line-diff';
import consoleStyles from '../styles/console-styles.css?inline';
import {
  fieldLabel,
  RUN_INPUT_FIELDS,
  valueText,
  type FlowEditReview,
} from '../flow-edit-api';

/**
 * The step list of a flow editor: "1 Change · 2 Review · 3 Saved" for an
 * edit, four steps for New flow. The current step is marked for assistive
 * technology; earlier steps read as done.
 */
export function renderFlowSteps(labels: readonly string[], current: number) {
  return html`<ol class="flow-steps" aria-label="Steps">
    ${labels.map(
      (label, index) =>
        html`<li
          data-step=${index + 1}
          class=${
            index + 1 === current
              ? 'current'
              : index + 1 < current
                ? 'done'
                : ''
          }
          aria-current=${index + 1 === current ? 'step' : nothing}
        >
          <span class="n" aria-hidden="true">${index + 1}</span>${label}
        </li>`
    )}
  </ol>`;
}

export const flowStepsStyles = css`
  ol.flow-steps {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sl-spacing-medium);
    list-style: none;
    margin: 0 0 var(--sl-spacing-medium);
    padding: 0;
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
  }
  ol.flow-steps li {
    display: inline-flex;
    align-items: center;
    gap: var(--sl-spacing-x-small);
  }
  ol.flow-steps .n {
    display: inline-grid;
    place-items: center;
    width: 1.25rem;
    height: 1.25rem;
    border-radius: 50%;
    border: 1px solid var(--console-hairline);
    font-size: var(--console-text-meta);
  }
  ol.flow-steps li.current {
    color: var(--sl-color-neutral-900);
    font-weight: 600;
  }
  ol.flow-steps li.current .n {
    border-color: var(--sl-color-primary-600);
    color: var(--sl-color-primary-600);
  }
  ol.flow-steps li.done .n {
    background: var(--console-hover-tint);
  }
`;

/**
 * Review step of the shared flow editor: what the save changes, which
 * repositories the flow reaches and, when its tools change, what a run of
 * the draft would be allowed to do (decided by the gateway evaluator, see
 * `previewFlowEdit`).
 *
 * The host owns the primary action (Save changes). It keeps it disabled
 * until `review` holds a fresh preview: while `busy`, on `error` and while
 * `stale`, the step says why and offers Compare again (`flow-compare-again`)
 * without losing the draft.
 */
@customElement('flow-edit-review')
export class FlowEditReviewStep extends LitElement {
  @property({ attribute: false }) review: FlowEditReview | null = null;
  @property({ type: Boolean }) busy = false;
  @property() error = '';
  @property({ type: Boolean }) stale = false;
  /** How sentences name the caller in What this allows. */
  @property() flowName = 'This flow';

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: grid;
        gap: var(--sl-spacing-large);
        font-size: var(--console-text-body);
        overflow-wrap: anywhere;
      }
      h3 {
        margin: 0 0 var(--sl-spacing-x-small);
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      ul {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      li {
        display: grid;
        grid-template-columns: minmax(9rem, 14rem) minmax(0, 1fr);
        gap: var(--sl-spacing-small);
        padding-block: var(--sl-spacing-x-small);
        border-bottom: 1px solid var(--console-hairline);
      }
      .label {
        color: var(--console-meta-color);
      }
      ins {
        color: var(--sl-color-success-700);
        font-weight: 600;
      }
      del {
        color: var(--sl-color-danger-700);
        margin-inline-end: var(--sl-spacing-2x-small);
      }
      .before {
        text-decoration: line-through;
        color: var(--console-meta-color);
      }
      .value {
        display: grid;
        gap: var(--sl-spacing-3x-small);
        max-height: 12rem;
        overflow: auto;
      }
      .value > span {
        white-space: pre-wrap;
      }
      section > .note,
      section > .meta {
        margin-top: var(--sl-spacing-x-small);
      }
      .note,
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        margin: 0;
      }
      .notice {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        align-items: center;
        justify-content: space-between;
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        border-radius: var(--sl-border-radius-medium);
        background: var(--sl-color-neutral-100);
      }
      .stroke {
        display: block;
        height: 1rem;
        margin-block: var(--sl-spacing-x-small);
        border-radius: var(--sl-border-radius-small);
        background: var(--console-hover-tint);
      }
      @media (max-width: 767px) {
        li {
          grid-template-columns: minmax(0, 1fr);
          gap: var(--sl-spacing-2x-small);
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button::part(base) {
          min-height: 44px;
          align-items: center;
        }
      }
    `,
  ];

  private compareAgain(): void {
    this.dispatchEvent(
      new CustomEvent('flow-compare-again', { bubbles: true, composed: true })
    );
  }

  private renderNotice() {
    if (this.stale)
      return html`<div class="notice" role="alert" data-testid="edit-stale">
        <span>Flow changed. Compare again.</span>
        <sl-button size="small" @click=${() => this.compareAgain()}
          >Compare again</sl-button
        >
      </div>`;
    if (this.error)
      return html`<div class="notice" role="alert" data-testid="edit-error">
        <span>${this.error}</span>
        <sl-button size="small" @click=${() => this.compareAgain()}
          >Try again</sl-button
        >
      </div>`;
    return nothing;
  }

  private renderDescription(before: string, after: string) {
    // Preserve whitespace and punctuation. The shared diff bounds its matrix.
    const words = (value: string) =>
      value.match(/[\p{L}\p{N}\p{M}]+|\s+|[^\p{L}\p{N}\p{M}\s]+/gu) ?? [];
    const changes = diffLines(words(before), words(after));
    return html`<span
      >${changes.map(({ type, text }) =>
        type === 'context'
          ? text
          : type === 'removed'
            ? html`<del>${text}</del>`
            : html`<ins>${text}</ins>`
      )}</span
    >`;
  }

  private renderChanges(review: FlowEditReview) {
    const setting = (field: string, value: unknown) =>
      field === 'git_clone_config.ci_project_selection' &&
      typeof value === 'boolean'
        ? value
          ? 'On'
          : 'Off'
        : valueText(value);
    if (!review.changes.length)
      return html`<p class="note" data-testid="edit-no-changes">
        Nothing changed.
      </p>`;
    return html`<ul data-testid="edit-changes">
      ${review.changes.map(
        (change) =>
          html`<li data-field=${change.field}>
            <span class="label">${fieldLabel(change.field)}</span>
            <span class="value"
              >${
                change.field === 'description' &&
                typeof change.before === 'string' &&
                typeof change.after === 'string'
                  ? this.renderDescription(change.before, change.after)
                  : change.kind === 'removed'
                    ? html`<span class="before"
                          >${setting(change.field, change.before)}</span
                        ><span class="meta">Removed by this save</span>`
                    : change.kind === 'added'
                      ? html`<span
                          >${setting(change.field, change.after)}</span
                        >`
                      : html`<span class="before"
                            >${setting(change.field, change.before)}</span
                          ><span>${setting(change.field, change.after)}</span>`
              }</span
            >
          </li>`
      )}
    </ul>`;
  }

  private renderRepositories(review: FlowEditReview) {
    if (!review.repository_total) return nothing;
    const changed = review.repositories.some((r) => r.change !== 'kept');
    return html`<section data-testid="edit-repositories">
      <h3>Affected repositories</h3>
      <ul>
        ${review.repositories.map(
          (repo) =>
            html`<li data-change=${repo.change}>
              <span class="label"
                >${
                  repo.change === 'added'
                    ? 'Added'
                    : repo.change === 'removed'
                      ? 'No longer reviewed'
                      : 'Unchanged'
                }</span
              >
              <span>${repo.name}</span>
            </li>`
        )}
      </ul>
      ${
        review.repository_total > review.repositories.length
          ? html`<p class="meta">
              ${review.repositories.length} of ${review.repository_total} shown.
            </p>`
          : nothing
      }
      ${changed ? nothing : html`<p class="meta">The scope does not change.</p>`}
    </section>`;
  }

  render() {
    const review = this.review;
    if (this.busy && !review)
      return html`<section aria-busy="true" data-testid="edit-review-loading">
        <h3>What changes</h3>
        <span class="stroke"></span><span class="stroke"></span>
      </section>`;
    if (!review) return this.renderNotice();
    const inputs = review.changes.some((c) =>
      RUN_INPUT_FIELDS.has(c.field.split('.')[0]!)
    );
    return html`
      ${this.renderNotice()}
      <section aria-busy=${this.busy ? 'true' : 'false'}>
        <h3>What changes</h3>
        ${this.renderChanges(review)}
        ${
          inputs
            ? html`<p class="note" data-testid="edit-future-runs">
                Future runs use this prompt and model. Existing runs keep their
                original inputs.
              </p>`
            : nothing
        }
        ${
          typeof review.revision === 'number'
            ? html`<p class="meta">
                Compared with revision ${review.revision}.
              </p>`
            : nothing
        }
      </section>
      ${this.renderRepositories(review)}
      ${
        review.access_changed
          ? html`<what-this-allows
              data-testid="edit-access"
              .samples=${review.samples}
              .subject=${null}
              subjectName=${this.flowName}
              .allowCustom=${false}
              heading="What this allows"
            ></what-this-allows>`
          : nothing
      }
      ${review.unknowns.map(
        (unknown) =>
          html`<p class="meta" data-testid="edit-unknown">${unknown}</p>`
      )}
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'flow-edit-review': FlowEditReviewStep;
  }
}
