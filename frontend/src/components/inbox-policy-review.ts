import { inboxRow } from './rule-proposal-summary';
import { css, html, nothing, type ReactiveControllerHost } from 'lit';
import {
  INBOX_POLICIES_EVENT,
  refreshInboxPolicies,
} from '../console-inbox-item';
import {
  canPreviewPolicies,
  policyPreview,
  policyReviewLabel,
} from '../console-inbox-policy';
import type { ConsoleReadCache } from '../console-read-cache';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';

/** A separate link, outside the routed list's selection and decision controls. */
export class InboxPolicyReview {
  private cache?: ConsoleReadCache;
  private request?: AbortController;
  private loading = false;

  constructor(
    private host: ReactiveControllerHost,
    private activeCache: () => ConsoleReadCache | undefined
  ) {
    host.addController(this);
  }

  hostConnected(): void {
    window.addEventListener(INBOX_POLICIES_EVENT, this.changed);
    window.addEventListener('focus', this.refresh);
  }

  hostUpdate(): void {
    const cache = this.activeCache();
    if (cache === this.cache) return;
    this.request?.abort();
    this.cache = cache;
    this.loading = false;
    if (cache) void this.refresh();
  }

  hostDisconnected(): void {
    window.removeEventListener(INBOX_POLICIES_EVENT, this.changed);
    window.removeEventListener('focus', this.refresh);
    this.request?.abort();
    this.cache = undefined;
  }

  private changed = (): void => {
    if (this.cache) this.host.requestUpdate();
  };

  refresh = async (): Promise<void> => {
    if (!canPreviewPolicies(this.cache) || this.loading) return;
    const { signal } = (this.request = new AbortController());
    this.loading = true;
    this.changed();
    await refreshInboxPolicies(this.cache, signal);
    if (!signal.aborted) {
      this.loading = false;
      this.changed();
    }
  };

  get preview() {
    return policyPreview(this.cache);
  }

  get visible(): boolean {
    const preview = this.preview;
    return preview
      ? !!(preview.first || preview.failed)
      : this.loading && canPreviewPolicies(this.cache);
  }

  render(mode: 'summary' | 'list' = 'list'): unknown {
    if (!this.visible) return nothing;
    const preview = this.preview;
    if (!preview)
      return html`<div class="policy-preview" aria-busy="true" role="status">
        Checking rule reviews…
      </div>`;
    if (preview.failed)
      return html`<div class="policy-preview" role="status">
        Could not check rule reviews.
        <button
          type="button"
          data-policy-retry
          ?disabled=${this.loading}
          @click=${this.refresh}
        >
          Retry
        </button>
      </div>`;
    const { count, first } = preview;
    if (!first) return nothing;
    const permissions = currentConsoleSession()!.permissions;
    const rules = hasPermission(permissions, 'view_policies');
    const all = rules
      ? '/console/rules'
      : hasPermission(permissions, 'view_approvals')
        ? '/console/inbox/approvals'
        : null;
    const target = rules ? '/console/rules' : '/console/inbox';
    const label = policyReviewLabel(preview);
    return html`<div class="policy-preview">
      <a
        data-policy-review
        href=${target + '?proposal=' + encodeURIComponent(first.id)}
      >
        <span
          ><strong>${label}</strong>
          <span class="policy-detail"
            >${first.loosens ? 'May loosen access' : 'Proposed rule changes'}</span
          >
        </span>
        <span>${count > 1 ? 'Review latest' : 'Review change'}</span>
      </a>
      ${count > 1 && all ? html`<a data-policy-all href=${all}>All rule reviews</a>` : nothing}
      ${mode === 'list' ? preview.proposals?.map((row) => inboxRow(row, target)) : nothing}
    </div>`;
  }
}

export const policyReviewStyles = css`
  .policy-preview {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 0 var(--sl-spacing-medium);
    padding-inline: var(--sl-spacing-medium);
    background: var(--console-surface);
    border-radius: var(--sl-border-radius-large);
    font-size: var(--console-text-meta);
    color: var(--console-meta-color);
    min-height: 44px;
    margin-top: var(--sl-spacing-small);
  }
  .proposal-link {
    display: flex;
    width: 100%;
    border-top: 1px solid var(--console-hairline);
    align-items: center;
    gap: 8px;
    justify-content: space-between;
    overflow-wrap: anywhere;
  }
  .proposal-link a {
    padding-block: 10px;
  }
  .proposal-link button {
    white-space: nowrap;
    flex-shrink: 0;
  }
  .policy-preview a,
  .policy-preview button {
    display: flex;
    align-items: center;
    min-height: 44px;
    padding: 0 var(--sl-spacing-x-small);
    margin-inline: calc(-1 * var(--sl-spacing-x-small));
    font: inherit;
    border: 0;
    background: none;
    color: var(--console-link-color);
    cursor: pointer;
    text-decoration: none;
    border-radius: var(--sl-border-radius-medium);
  }
  .policy-preview a[data-policy-review] {
    flex: 1 1 18rem;
    gap: var(--sl-spacing-small);
    justify-content: space-between;
    padding-block: var(--sl-spacing-x-small);
    box-sizing: border-box;
  }
  .policy-preview a > span:first-child {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 0 var(--sl-spacing-small);
  }
  .policy-preview strong {
    color: var(--console-body-color);
    font-size: var(--console-text-body);
  }
  .policy-preview .policy-detail {
    display: inline-block;
    color: var(--console-meta-color);
  }
  .policy-preview a > span + span {
    flex: none;
  }
  .policy-preview a:hover,
  .policy-preview button:hover {
    background: var(--console-hover-tint);
  }
  .policy-preview a:focus-visible,
  .policy-preview button:focus-visible {
    outline: 2px solid var(--sl-color-primary-600);
    outline-offset: -2px;
  }
`;
