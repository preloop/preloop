import { css, html, nothing } from 'lit';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { visibleLine, visibleText } from '../utils/visible-text';

export interface WritePreview {
  id: string;
  name: string;
  server: string;
  server_id: string;
  effect: string;
  arguments: Record<string, unknown>;
  version_field: string | null;
}

export interface WriteApproval {
  digest: string;
  actor: string;
  expires_at: string;
  state: string;
  calls: WritePreview[];
}

export const reviewStyles = css`
  .review {
    border: 1px solid var(--sl-color-neutral-300);
    border-radius: var(--sl-border-radius-large);
    padding: clamp(0.75rem, 3vw, 1.5rem);
    margin-block: 1rem;
  }
  .review h2 {
    margin-top: 0;
  }
  .review h3 {
    font-size: 1rem;
    margin-bottom: 0.35rem;
  }
  .review ul {
    padding-inline-start: 1.25rem;
  }
  .review .actions {
    margin-top: 1rem;
  }
  .inputs {
    margin: 0.5rem 0 0;
    background: var(--sl-color-neutral-50);
    padding: 0.5rem 0.75rem;
    border-radius: var(--sl-border-radius-medium);
  }
  .inputs > div {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 2fr);
    gap: 0.75rem;
    padding-block: 0.2rem;
  }
  .inputs dd {
    margin: 0;
    white-space: pre-wrap;
  }
  @media (max-width: 600px) {
    .inputs > div {
      grid-template-columns: minmax(0, 1fr);
      gap: 0;
    }
  }
`;

/** Only the server's redacted preview belongs in the review and receipts. */
export function writePreview(call: WritePreview) {
  return html` <div class="row">
      <strong><bdi>${visibleLine(call.name)}</bdi></strong>
      <span>${call.effect} on <bdi>${visibleLine(call.server)}</bdi></span>
    </div>
    <div class="meta">Server · <bdi>${visibleLine(call.server_id)}</bdi></div>
    <dl class="inputs">
      ${Object.entries(call.arguments).map(
        ([key, value]) =>
          html`<div>
            <dt>
              <bdi>${visibleLine(key)}</bdi>
              ${key === call.version_field ? '(required version)' : nothing}
            </dt>
            <dd>
              <code
                ><bdi>${visibleText(JSON.stringify(value, null, 2))}</bdi></code
              >
            </dd>
          </div>`
      )}
    </dl>`;
}

function groups(calls: WritePreview[]) {
  const groups = new Map<string, { call: WritePreview; count: number }>();
  for (const call of calls) {
    const key = JSON.stringify([call.server_id, call.id]);
    const group = groups.get(key);
    if (group) group.count++;
    else groups.set(key, { call, count: 1 });
  }
  return html`<ul aria-label="Changes by destination">
    ${Array.from(
      groups.values(),
      ({ call, count }) =>
        html`<li>
          <strong>${count} × <bdi>${visibleLine(call.name)}</bdi></strong>
          on <bdi>${visibleLine(call.server)}</bdi>
        </li>`
    )}
  </ul>`;
}

export function reviewWrites(
  approval: WriteApproval,
  plan: boolean,
  completed: WritePreview[],
  busy: boolean,
  decide: (approve: boolean) => void
) {
  const { calls, digest, actor, expires_at } = approval;
  const count = calls.length;
  const expired = !(Date.parse(expires_at) > Date.now());
  const label = count === 1 ? '1 change' : count + ' changes';
  const complete =
    count > 0 &&
    (plan || count === 1) &&
    !!actor &&
    /^[a-f0-9]{64}$/i.test(digest);
  return html`<section class="review" aria-labelledby="review-title">
    <h2 id="review-title">
      ${plan ? 'Review frozen plan' : 'Review next write'} · ${label}
    </h2>
    <div>
      Requested by <strong><bdi>${visibleLine(actor)}</bdi></strong>
    </div>
    <div class="meta">
      Expires
      <time datetime=${expires_at}
        >${new Date(expires_at).toLocaleString()}</time
      >
    </div>
    ${
      completed.length
        ? html`
            <h3>Already completed · ${completed.length}</h3>
            <p>Denying the next write leaves these changes in place.</p>
            <ol>
              ${completed.map((call) => html`<li>${writePreview(call)}</li>`)}
            </ol>
          `
        : nothing
    }
    ${plan ? groups(calls) : nothing}
    <h3>Proposed changes</h3>
    <p>
      Inputs may be redacted. Approve only if you can verify the targets and
      effects.
    </p>
    <ol aria-label="Proposed changes">
      ${calls.map((call) => html`<li>${writePreview(call)}</li>`)}
    </ol>
    <details>
      <summary>Approval digest</summary>
      <code>${digest}</code>
    </details>
    ${
      expired
        ? html`<p role="alert">
            This approval expired. Check status for the latest outcome.
          </p>`
        : !complete
          ? html`<p role="alert">
              The review is incomplete. Check status before deciding.
            </p>`
          : html`
              <p>
                ${
                  plan
                    ? 'One approval covers all changes in order. Denying blocks the entire plan. If a call fails, earlier changes may remain.'
                    : 'Approval covers this write only. Later writes need separate review.'
                }
              </p>
              <div class="row actions">
                <sl-button ?disabled=${busy} @click=${() => decide(false)}
                  >${plan ? 'Deny plan' : 'Deny write'}</sl-button
                >
                <sl-button
                  variant="primary"
                  ?disabled=${busy}
                  @click=${() => decide(true)}
                  >${plan ? 'Approve ' + label : 'Approve write'}</sl-button
                >
              </div>
            `
    }
  </section>`;
}
