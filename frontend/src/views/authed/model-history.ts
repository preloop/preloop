import { LitElement, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repricePastUsage, type RepricePreview } from '../../spend-api';
import { formatUsdExact } from '../../utils/money';
import { formatLocalDateTime } from '../../utils/date';
import { modelStyles } from '../../styles/model-console';

@customElement('model-price-history')
export class ModelPriceHistory extends LitElement {
  static styles = modelStyles;
  @property() since = '';
  @property({ type: Boolean }) hideCost = false;
  @state() private preview?: RepricePreview;
  @state() private busy = false;
  @state() private error = '';
  @state() private result = '';
  private period?: {
    start_date: string;
    end_date: string;
    only_unpriced: boolean;
  };

  private async updateHistory(apply: boolean): Promise<void> {
    if (this.busy) return;
    const token = this.preview?.preview_token;
    if (apply && !token) return;
    if (!apply) {
      const end = new Date();
      this.period = {
        start_date: new Date(
          Math.max(Date.parse(this.since), end.getTime() - 92 * 86400000)
        ).toISOString(),
        end_date: end.toISOString(),
        only_unpriced: false,
      };
    }
    if (!this.period) return;
    this.busy = true;
    this.error = '';
    try {
      const answer = await repricePastUsage({
        ...this.period,
        dry_run: !apply,
        preview: apply ? this.preview : undefined,
      });
      if (!apply) {
        if (
          !answer.dry_run ||
          !answer.preview_token ||
          answer.rows_updated == null ||
          answer.cost_before == null ||
          answer.cost_after == null
        )
          throw new Error('Impact unavailable.');
        this.preview = answer;
      } else {
        if (answer.dry_run || answer.rows_updated == null)
          throw new Error('Update unconfirmed.');
        this.result = `Updated ${answer.rows_updated.toLocaleString()} requests. The price is saved.`;
        this.dispatchEvent(new CustomEvent('history-updated'));
      }
    } catch {
      this.error =
        'Could not confirm the historical update. The saved price is unchanged. Review the impact again.';
      this.preview = undefined;
    } finally {
      this.busy = false;
    }
  }

  protected willUpdate(): void {
    const p = this.preview;
    if (
      p &&
      (this.hideCost || ('cost_withheld' in p && p.cost_withheld === true))
    ) {
      // The reviewed write checks this object's identity. Keep its counts and
      // token, but a later permission change must not revive this comparison.
      p.cost_before = p.cost_after = null;
    }
  }

  render() {
    const p = this.preview;
    if (this.result) return html`<p role="status">${this.result}</p>`;
    return html`<p>
        Apply to past usage across this account, including other models. Review
        up to 92 days from the effective time.
      </p>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      ${
        p && this.period
          ? html`<p>
                ${formatLocalDateTime(this.period.start_date)} –
                ${formatLocalDateTime(this.period.end_date)}
              </p>
              <p>
                ${p.rows_updated} of ${p.rows_examined ?? 'unknown'} requests
                would change.
                ${
                  p.cost_before == null || p.cost_after == null
                    ? 'Cost withheld.'
                    : html`Estimated cost ${formatUsdExact(p.cost_before)} →
                      ${formatUsdExact(p.cost_after)} (change
                      ${formatUsdExact(p.cost_after - p.cost_before)}).`
                }
                This cannot be undone.
              </p>
              <sl-button
                ?disabled=${this.busy || !p.rows_updated}
                @click=${() => this.updateHistory(true)}
                >Apply to past usage</sl-button
              >
              <sl-button
                ?disabled=${this.busy}
                @click=${() => (this.preview = undefined)}
                >Cancel</sl-button
              >`
          : html`<sl-button
              ?loading=${this.busy}
              @click=${() => this.updateHistory(false)}
              >Review past usage</sl-button
            >`
      }`;
  }
}
