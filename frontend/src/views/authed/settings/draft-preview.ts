import {
  css,
  html,
  nothing,
  type LitElement,
  type ReactiveController,
  type TemplateResult,
} from 'lit';
import { keyed } from 'lit/directives/keyed.js';
import { ApiError, fetchWithAuth } from '../../../api';
import { REST_API_PREFIX } from '../../../api-path';
import { currentConsoleSession } from '../../../console-session';
import {
  callPhrase,
  decidingPhrase,
  outcomeSentence,
  OUTCOME_WORD,
  type DraftCall,
  type EffectiveAccess,
  type PreviewOutcome,
  type TestDraft,
} from '../../../components/effective-access-preview';
import { settingsBadge } from './settings-sections';

type Draft =
  | {
      path: '/auth/oauth-consent/preview';
      body: Record<string, unknown>;
      review: string;
      revision: number;
    }
  | {
      path: '/account/kill-switch/preview';
      body: Record<string, unknown>;
      review?: never;
    };

function draftKey(draft: Draft | null): string {
  if (!draft) return '';
  // Consent inputs are immutable for the lifetime of a review. Keep the
  // handle and PKCE request out of the key and the console read cache.
  return draft.path === '/auth/oauth-consent/preview'
    ? String(draft.revision)
    : JSON.stringify(draft.body);
}

interface Example {
  label: string;
  reason: string;
  before: PreviewOutcome | null;
  preview: EffectiveAccess;
}

interface Evaluation {
  samples: Example[];
  can_test_tools: boolean;
}

const toolExamples = new Set(['recent', 'rule', 'read', 'write', 'outside']);

export const draftStyles = css`
  .examples {
    overflow-wrap: anywhere;
    font-size: var(--console-text-body);
    text-align: left;
  }
  .examples header,
  .example,
  .example-outcome {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
  }
  .examples header,
  .example {
    justify-content: space-between;
    padding-block: var(--sl-spacing-x-small);
  }
  .examples small,
  .example-outcome {
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
  }
  .example {
    border-top: 1px solid var(--console-hairline);
  }
  .example small {
    flex-basis: 100%;
    line-height: var(--sl-line-height-normal);
  }
  .examples effective-access-preview {
    margin-top: var(--sl-spacing-small);
  }
  .examples sl-skeleton {
    margin-block: var(--sl-spacing-medium);
  }
`;

/** Keep private evaluations in this mounted view only, bound to the exact draft. */
export class DraftPreview implements ReactiveController {
  private request?: AbortController;
  private result?: Evaluation;
  private failed = false;
  private key = '';

  constructor(
    private readonly host: LitElement,
    private readonly draft: () => Draft | null,
    private readonly invalid: () => void
  ) {
    host.addController(this);
  }

  get ready(): boolean {
    return !!this.result && this.key === draftKey(this.draft());
  }

  /** Whether the comparison for this draft finished, failed or is running. */
  get state(): 'none' | 'checking' | 'failed' | 'ready' {
    if (this.ready) return 'ready';
    if (!this.key) return 'none';
    return this.failed ? 'failed' : 'checking';
  }

  hostUpdate(): void {
    const draft = this.draft();
    if (!draft || !this.host.isConnected) {
      this.clear();
      return;
    }
    const key = draftKey(draft);
    if (key !== this.key) void this.load(draft, key);
  }

  hostDisconnected(): void {
    this.clear();
  }

  private clear(): void {
    this.request?.abort();
    this.request = undefined;
    this.result = undefined;
    this.failed = false;
    this.key = '';
  }

  private async evaluate(
    draft: Draft,
    signal: AbortSignal,
    call?: DraftCall
  ): Promise<Evaluation> {
    const session = currentConsoleSession();
    if (!session?.enabled) throw new ApiError('Unavailable', 403);
    const response = await fetchWithAuth(REST_API_PREFIX + draft.path, {
      method: 'POST',
      signal,
      cache: 'no-store',
      headers: {
        'Content-Type': 'application/json',
        ...(draft.review ? { 'X-Console-Review': draft.review } : {}),
      },
      body: JSON.stringify({ ...draft.body, call }),
    });
    const data = await response.json().catch(() => null);
    if (
      signal.aborted ||
      session.cache.disposed ||
      session.cache !== currentConsoleSession()?.cache ||
      this.key !== draftKey(this.draft())
    )
      throw new Error();
    if (!response.ok) {
      const schemaChange =
        call &&
        response.status === 409 &&
        data?.detail?.code === 'schema_changed';
      if (!schemaChange && [401, 403, 409].includes(response.status)) {
        this.clear();
        this.invalid();
        throw new Error();
      }
      throw new ApiError('Preview failed', response.status);
    }
    if (
      !Array.isArray(data?.samples) ||
      typeof data.can_test_tools !== 'boolean' ||
      !data.samples.length ||
      data.samples.length > 5 ||
      (call && (!data.can_test_tools || data.samples.length !== 1)) ||
      !data.samples.every(
        (row: Example) =>
          row.preview?.scope === 'proposed' &&
          Object.keys(OUTCOME_WORD).includes(row.preview.outcome) &&
          (draft.review || Object.keys(OUTCOME_WORD).includes(row.before ?? ''))
      )
    )
      throw new Error();
    return data;
  }

  private async load(draft: Draft, key: string): Promise<void> {
    this.clear();
    this.key = key;
    const { signal } = (this.request = new AbortController());
    try {
      const result = await this.evaluate(draft, signal);
      if (!signal.aborted) this.result = result;
    } catch {
      if (!signal.aborted) this.failed = true;
    } finally {
      if (!signal.aborted) this.host.requestUpdate();
    }
  }

  private retry = (): void => {
    this.clear();
    this.host.requestUpdate();
  };

  private test: TestDraft = async (call, signal) => {
    const draft = this.draft();
    if (!draft || !this.ready) throw new Error();
    const result = await this.evaluate(draft, signal, call);
    return result.samples[0];
  };

  private example({ label, reason, before, preview }: Example): TemplateResult {
    const outcome = preview.outcome;
    const tone =
      outcome === 'allowed'
        ? 'success'
        : outcome === 'approval_required'
          ? 'warning'
          : 'neutral';
    const title = toolExamples.has(reason) ? callPhrase(label) : label;
    const outside =
      preview.controlling?.key === 'requested_scope' && outcome === 'blocked';
    const rule = outcome === 'allowed' && preview.rule?.description;
    const detail =
      reason === 'scope' ? decidingPhrase(preview) : outcomeSentence(preview);
    return html`<div class="example">
      <span
        ><strong>${title}</strong>
        ${reason === 'recent' ? html`<small>· Last 30 days</small>` : nothing}</span
      >
      <span class="example-outcome">
        ${before ? html`Now ${OUTCOME_WORD[before]} →` : nothing}
        ${settingsBadge(outside ? 'Outside request' : OUTCOME_WORD[outcome], tone)}
      </span>
      <small
        >${rule ? html`${rule} · ` : nothing}${outside ? 'This call goes beyond the access requested by the app.' : detail}</small
      >
    </div>`;
  }

  render(): TemplateResult {
    return html`<section class="examples" aria-label="What this allows">
      <header>
        <strong>What this allows</strong>
        <small
          >${this.draft()?.review ? 'Requested access' : 'Now → After recovery'}</small
        >
      </header>
      ${
        this.failed
          ? html`<div role="alert">
              Cannot tell yet. Could not check this request.
              <sl-button size="small" @click=${this.retry}>Retry</sl-button>
            </div>`
          : this.result
            ? html`
                ${this.result.samples.map((row) => this.example(row))}
                ${
                  this.result.can_test_tools
                    ? keyed(
                        this.request,
                        html`<effective-access-preview
                          collapsed
                          .testDraft=${this.test}
                          @preview-denied=${() => {
                            if (this.ready) this.invalid();
                          }}
                        ></effective-access-preview>`
                      )
                    : nothing
                }
              `
            : html`<div aria-busy="true" aria-label="Checking examples">
                <sl-skeleton></sl-skeleton><sl-skeleton></sl-skeleton
                ><sl-skeleton></sl-skeleton>
              </div>`
      }
    </section>`;
  }
}
