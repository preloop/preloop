/**
 * The choice between hiding redacted values in Preloop's records only and
 * also hiding them from whoever receives the call. Shared by the Sensitive
 * data form and the data rule form of the new console, so both explain it in
 * the same words. It writes `redact_upstream` on the rule.
 */
import { css, html, nothing } from 'lit';
import {
  canRedactLive,
  receivers,
  type SensitiveTarget,
} from './sensitive-data-policy';

export const redactionReachStyles = css`
  .reach {
    border: 0;
    margin: 0;
    padding: 0;
    display: grid;
    gap: 0.5rem;
    min-width: 0;
  }
  .reach legend {
    padding: 0;
    margin-bottom: 0.5rem;
    font-weight: 600;
  }
  .reach label {
    display: flex;
    flex-direction: row;
    align-items: center;
    gap: 0.5rem;
  }
  .reach input[type='radio'] {
    flex: none;
    width: 1rem;
    min-height: 0;
    margin: 0;
  }
  .reach p {
    margin: 0.125rem 0 0;
    font-size: 0.8125rem;
    font-weight: 400;
    color: var(--console-meta-color, var(--sl-color-neutral-600));
  }
  .reach .option p {
    padding-left: 1.5rem;
  }
`;

const capitalize = (text: string): string =>
  text.charAt(0).toUpperCase() + text.slice(1);

/**
 * The choice, or nothing when no direction in scope can be rewritten.
 *
 * @param on Directions the rule checks.
 * @param live Whether live calls are rewritten too.
 * @param change Called with the new value of `live`.
 */
export function redactionReach(
  on: SensitiveTarget[],
  live: boolean,
  change: (live: boolean) => void
): unknown {
  if (!canRedactLive(on)) return nothing;
  const option = (value: boolean, title: string, detail: unknown) => {
    const id = `redaction-reach-${value ? 'live' : 'records'}`;
    return html`<div class="option">
      <label>
        <input
          type="radio"
          name="redaction-reach"
          value=${value ? 'live' : 'records'}
          aria-describedby=${id}
          .checked=${live === value}
          @change=${() => change(value)}
        />
        <span>${title}</span>
      </label>
      <p id=${id}>${detail}</p>
    </div>`;
  };
  return html`<fieldset class="reach" data-testid="redaction-reach">
    <legend>Where values are hidden</legend>
    ${option(
      false,
      'In records only',
      `${capitalize(receivers(on))} still ${
        receivers(on).includes(' and ') ? 'get' : 'gets'
      } the original value.`
    )}
    ${option(
      true,
      'In records and live calls',
      html`Also hidden from ${receivers(on, true)}.
      ${
        on.includes('tool.args')
          ? html`<strong>A tool that needs the value will break.</strong> For
              example, an email tool cannot send a message without the address.`
          : nothing
      }
      ${
        on.includes('tool.result')
          ? 'The agent cannot pass on a value it does not see.'
          : nothing
      }`
    )}
    ${
      on.includes('model.response')
        ? html`<p>Model replies are hidden in records only.</p>`
        : nothing
    }
  </fieldset>`;
}
