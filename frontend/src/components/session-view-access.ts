import { html, nothing } from 'lit';
import { readStatus, type ConsoleReadCache } from '../console-read-cache';
import {
  sessionViews,
  type SessionViewDecision,
  type SessionViewMembers,
  type SessionViewPreview,
  type SessionViewProposal,
} from '../session-reader-api';
import { statusBadge } from '../utils/status-badge';
import { outcomeLabel, outcomeVariant } from './what-this-allows';

/** Transient state belongs to this dialog only. Never cache a decision. */
export class SessionViewAccess {
  private cache?: ConsoleReadCache;
  private read?: AbortController;
  private delay?: number;
  private proposal?: SessionViewProposal;
  private members?: SessionViewMembers;
  private offset = 0;
  private member = '';
  private decision?: SessionViewPreview;
  private failed = false;
  pending = false;

  constructor(private readonly redraw: () => void) {}

  clear(): void {
    this.read?.abort();
    window.clearTimeout(this.delay);
    this.cache = this.proposal = this.members = this.decision = undefined;
    this.member = '';
    this.offset = 0;
    this.failed = this.pending = false;
  }

  /** Revoke any earlier answer before the changed definition paints. */
  update(cache: ConsoleReadCache, proposal?: SessionViewProposal): void {
    if (cache !== this.cache || !proposal || cache.disposed) this.clear();
    if (!proposal || cache.disposed) return;
    if (JSON.stringify(this.proposal) === JSON.stringify(proposal)) return;
    this.cache = cache;
    this.proposal = proposal;
    this.refresh(!!this.members);
  }

  private refresh(debounce = false): void {
    this.read?.abort();
    window.clearTimeout(this.delay);
    this.failed = false;
    this.decision = undefined;
    const cache = this.cache;
    const proposal = this.proposal;
    if (!cache || cache.disposed || !proposal) return;
    this.pending = true;
    this.read = new AbortController();
    const { signal } = this.read;
    const load = async (): Promise<void> => {
      try {
        if (!this.members) {
          const page = await sessionViews.members(this.offset, signal);
          if (signal.aborted || cache.disposed) return;
          this.members = page;
          this.member = page.items[0]?.id ?? '';
          this.redraw();
        }
        if (!this.member || !proposal.draft.name) return;
        const result = await sessionViews.preview(
          proposal,
          this.member,
          signal
        );
        if (!signal.aborted && !cache.disposed) this.decision = result;
      } catch (error) {
        if (signal.aborted || cache.disposed) return;
        this.members = undefined;
        this.member = '';
        this.failed = true;
        if ([401, 403].includes(readStatus(error) ?? 0)) cache.dispose();
      } finally {
        if (!signal.aborted && !cache.disposed) {
          this.pending = false;
          this.redraw();
        }
      }
    };
    if (debounce) this.delay = window.setTimeout(load, 150);
    else void load();
  }

  private page(offset: number): void {
    this.members = undefined;
    this.member = '';
    this.offset = offset;
    this.refresh();
    this.redraw();
  }

  private row(
    title: string,
    value: SessionViewDecision | undefined,
    rule: string
  ): unknown {
    const outcome =
      value === 'allowed' || value === 'blocked' ? value : 'indeterminate';
    return html`<div class="access-row">
      <strong>${title}</strong>
      ${statusBadge(outcomeLabel(outcome), outcomeVariant(outcome))}
      <span class="meta">${rule}</span>
    </div>`;
  }

  private results(): unknown {
    if (this.pending)
      return html` <div class="access-row">
          <strong>Open this view</strong>
          <span class="meta">Checking access…</span>
          <span class="meta placeholder"></span>
        </div>
        <div class="access-row">
          <strong>Read a restricted turn</strong>
          <span class="meta placeholder"></span>
        </div>`;
    if (!this.member)
      return html`<span class="meta"
          >Cannot tell yet.
          ${
            this.failed || !this.proposal
              ? 'Member preview is unavailable.'
              : 'No other member is available on this page.'
          }</span
        >
        ${this.failed ? html`<button class="link" @click=${() => this.page(0)}>Retry preview</button>` : nothing}`;
    if (!this.proposal?.draft.name)
      return html`<span class="meta">Name this view to check access.</span>`;
    const { definition, turn } = this.decision ?? {};
    return html`
      ${this.row(
        'Open this view',
        definition,
        definition === 'allowed'
          ? 'Session access lets this member see the filters and search words.'
          : definition === 'blocked'
            ? 'The account denies this member access to Sessions.'
            : 'Session access could not be verified.'
      )}
      ${this.row(
        'Read a restricted turn',
        turn,
        turn === 'allowed'
          ? 'Session visibility allows this sample. Redaction still applies.'
          : turn === 'blocked'
            ? 'Session visibility rules block this sample. Sharing gives no extra access.'
            : 'A readable example could not be verified for these filters.'
      )}
    `;
  }

  render(writing: boolean): unknown {
    const next = this.members?.next_offset;
    return html`<section class="stack access" aria-label="What this allows">
      <strong>What this allows</strong>
      <span
        >The account can read this search text. Each person sees only their own
        permitted results.</span
      >
      ${
        this.members?.items.length || (this.pending && !this.members)
          ? html` <label
              >Preview for
              <select
                name="member"
                ?disabled=${writing || !this.members}
                @change=${(event: Event) => {
                  this.member = (event.target as HTMLSelectElement).value;
                  this.refresh();
                  this.redraw();
                }}
              >
                ${!this.members ? html`<option>Loading members…</option>` : this.members.items.map((item) => html`<option value=${item.id} ?selected=${item.id === this.member}>${item.name}</option>`)}
              </select>
            </label>`
          : nothing
      }
      ${
        this.members && (this.offset || next != null)
          ? html`<div class="pages">
              <button
                ?disabled=${writing || !this.offset}
                @click=${() => this.page(Math.max(0, this.offset - 50))}
              >
                Previous members
              </button>
              <button
                ?disabled=${writing || next == null}
                @click=${() => this.page(next!)}
              >
                Next members
              </button>
            </div>`
          : nothing
      }
      <div class="stack" role="status" aria-live="polite">
        ${this.results()}
      </div>
      <span class="meta"
        >Each member uses their own sign-in. No approver is asked.</span
      >
    </section>`;
  }
}
