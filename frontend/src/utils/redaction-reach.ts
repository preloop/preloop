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
  type RestoreDestination,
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
  .reach .destination {
    display: grid;
    gap: 0.5rem;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 9rem), 1fr));
  }
  .reach .destination label {
    display: grid;
    gap: 0.25rem;
    font-size: 0.875rem;
    min-width: 0;
  }
  .reach .destination input {
    width: 100%;
    min-width: 0;
    box-sizing: border-box;
    padding: 0.5rem;
    border-radius: var(--sl-border-radius-medium);
    border: 1px solid var(--sl-color-neutral-500);
    background: var(--sl-color-neutral-0);
    color: inherit;
    font: inherit;
  }
  .reach .links {
    display: flex;
    gap: 1rem;
    align-items: center;
  }
  .reach .links button {
    background: transparent;
    border: none;
    color: var(--sl-color-primary-600);
    font: inherit;
    padding: 0.25rem 0;
    cursor: pointer;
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
  change: (live: boolean) => void,
  routes?: RestoreDestination[],
  update?: (next: RestoreDestination[]) => void
): unknown {
  if (!canRedactLive(on)) return nothing;
  const blank = () => ({ server: '', tool: '', arguments: [''] });
  const restore = live && on.includes('tool.result') && routes && update;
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
        on.includes('tool.args') && !restore
          ? html`<strong>A tool that needs the value will break.</strong> For
              example, an email tool cannot send a message without the address.`
          : nothing
      }
      ${
        on.includes('tool.result') && !restore
          ? 'The agent cannot pass on a value it does not see.'
          : nothing
      }`
    )}
    ${
      restore
        ? html`
            <label>
              <input
                name="restore"
                type="checkbox"
                .checked=${routes.length > 0}
                @change=${(e: Event) => update((e.target as HTMLInputElement).checked ? [blank()] : [])}
              />
              Use reversible placeholders
            </label>
            <p>
              The agent sees a placeholder for each email address or phone
              number. Only the listed tools get the value back in matching
              arguments after policy checks and approval.
            </p>
            ${routes.map(
              (route, i) => html`
                <div class="destination">
                  ${(['server', 'tool', 'arguments'] as const).map(
                    (key) =>
                      html` <label
                        >${key === 'arguments' ? 'Argument paths' : capitalize(key)}
                        <input
                          required
                          name=${'restore-' + key}
                          .value=${key === 'arguments' ? route.arguments.join(',') : route[key]}
                          placeholder=${key === 'arguments' ? 'recipients[].email' : key === 'tool' ? 'send' : 'mail'}
                          @input=${(e: Event) => {
                            const value = (e.target as HTMLInputElement).value;
                            update(
                              routes.map((item, index) =>
                                index === i
                                  ? {
                                      ...item,
                                      [key]:
                                        key === 'arguments'
                                          ? value
                                              .split(',')
                                              .map((p) => p.trim())
                                          : value,
                                    }
                                  : item
                              )
                            );
                          }}
                        />
                      </label>`
                  )}
                </div>
                <div class="links">
                  ${routes.length > 1 ? html`<button type="button" @click=${() => update(routes.filter((_, n) => n !== i))}>Remove destination</button>` : nothing}
                  ${i === routes.length - 1 ? html`<button type="button" @click=${() => update([...routes, blank()])}>Add destination</button>` : nothing}
                </div>
              `
            )}
            ${routes.length ? html`<p>Separate paths with commas. Notes and message text keep the placeholder. Only allow tools you trust with the original value.</p>` : nothing}
          `
        : nothing
    }
    ${
      on.includes('model.response')
        ? html`<p>Model replies are hidden in records only.</p>`
        : nothing
    }
  </fieldset>`;
}
