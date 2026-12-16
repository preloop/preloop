import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import consoleStyles from '../styles/console-styles.css?inline';
import { refinalizeExecution, type RefinalizePreview } from '../api';
import { currentConsoleSession } from '../console-session';
import { reasonText } from '../utils/platform-review';

/** An action exists only after the server confirms this person and run qualify. */
@customElement('execution-refinalize')
export class ExecutionRefinalize extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      p {
        font-size: var(--console-text-body, 14px);
      }
      sl-button {
        margin-block: var(--sl-spacing-small);
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button::part(base) {
          min-height: 44px;
        }
      }
      .meta {
        color: var(--console-meta-color);
      }
      pre {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
      ul {
        padding-inline-start: var(--sl-spacing-large);
      }
    `,
  ];

  @property({ type: String }) executionId = '';
  @property({ attribute: false }) mark: {
    at: string;
    user_name: string;
  } | null = null;
  @state() private preview: RefinalizePreview | null = null;
  @state() private busy = false;
  @state() private error = '';
  private generation = 0;
  private unbind?: () => void;
  @state() private expired = false;

  connectedCallback(): void {
    super.connectedCallback();
    this.expired = false;
    this.unbind = currentConsoleSession()?.cache.onDispose(() => {
      this.reset();
      this.expired = true;
    });
  }

  protected willUpdate(changed: Map<string, unknown>): void {
    if (changed.has('executionId') || changed.has('mark')) this.reset();
  }

  disconnectedCallback(): void {
    this.unbind?.();
    this.reset();
    super.disconnectedCallback();
  }

  private reset(): void {
    ++this.generation;
    this.preview = null;
    this.busy = false;
    this.error = '';
  }

  private async load(): Promise<void> {
    if (!this.executionId || this.expired || this.mark || this.busy) return;
    const generation = ++this.generation;
    this.busy = true;
    this.error = '';
    try {
      const preview = await refinalizeExecution(this.executionId);
      if (generation === this.generation) this.preview = preview;
    } catch {
      if (generation === this.generation)
        this.error =
          'Could not check the saved answer. Recovery requires an account owner or administrator.';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private async apply(): Promise<void> {
    // A missing digest would turn the API call into another dry run.
    if (
      this.expired ||
      !this.preview?.eligible ||
      !this.preview.digest ||
      this.busy ||
      this.mark
    )
      return;
    const generation = ++this.generation;
    this.busy = true;
    this.error = '';
    try {
      const response = await refinalizeExecution(
        this.executionId,
        this.preview.digest
      );
      if (generation !== this.generation) return;
      this.mark = response.refinalization ?? null;
      this.preview = null;
      this.dispatchEvent(
        new CustomEvent('execution-refinalized', {
          bubbles: true,
          composed: true,
        })
      );
    } catch (error) {
      if (generation !== this.generation) return;
      this.preview = null;
      this.error =
        error instanceof Error ? error.message : 'Re-finalization failed';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  render() {
    if (this.expired) return nothing;
    if (this.mark)
      return html`<p class="meta">
        Re-finalized by ${this.mark.user_name} on
        <time datetime=${this.mark.at}
          >${new Date(this.mark.at).toLocaleString()}</time
        >.
      </p>`;
    if (!this.preview)
      return html`
        ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
        <sl-button
          data-preview
          size="small"
          .loading=${this.busy}
          @click=${this.load}
          >Check saved answer for recovery</sl-button
        >
      `;
    if (!this.preview.eligible || !this.preview.digest)
      return html`<p role="status">
        This saved answer cannot be re-finalized.
      </p>`;
    const publication = this.preview.publication;
    const labels: Record<string, string> = {
      terminal_outcome: 'Recoverable control plane failure',
      flow_revision: 'Flow unchanged',
      read_only_review: 'Read-only review',
      capture_provenance: 'Saved answer captured',
      schema: 'Answer matches the required format',
      binding: 'Reviewed revision',
      inspection: 'Change inspected',
      integrity: 'Review integrity',
      confirmation: 'Review complete',
      tool_evidence: 'Evidence available',
      evidence_settled: 'Evidence capture finished',
      publication_receipt: 'Publication requirements',
    };
    return html`
      <p>
        The saved answer passed the review checks. Re-finalize it without
        running the model again.
      </p>
      <p class="meta">
        ${publication?.would_publish ? 'The review is eligible for posting. Posting checks run again when applied.' : `The review will not be posted: ${reasonText(publication?.reason) || publication?.reason || 'posting unavailable'}.`}
      </p>
      <sl-details summary="Review checks"
        ><ul>
          ${Object.entries(this.preview.gates).map(([name, gate]) => html`<li>${labels[name] || name}: ${gate.passed ? 'passed' : gate.reason}</li>`)}
        </ul></sl-details
      >
      <sl-details summary="Saved answer">
        <pre>${JSON.stringify(this.preview.selected_result, null, 2)}</pre>
      </sl-details>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      <sl-button variant="default" .loading=${this.busy} @click=${this.apply}
        >Re-finalize saved answer</sl-button
      >
    `;
  }
}
