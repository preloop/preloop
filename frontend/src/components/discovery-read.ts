import { LitElement, html, css, nothing } from 'lit';
import { property, state } from 'lit/decorators.js';
import type { ConsoleSession } from '../console-session';
import { INBOX_CHANGED_EVENT, refreshInboxCount } from '../console-inbox-item';
import { hasPermission } from '../permissions';
import { request, DirectoryError, toolsStyles } from './tool-directory';
import { invalidateDirectory } from '../views/authed/agent-collection';

/** A scoped summary read. Keep drafts, previews and receipts outside the cache. */
export abstract class DiscoveryRead<T> extends LitElement {
  @property({ attribute: false }) session!: ConsoleSession;
  @state() protected data?: T;
  @state() protected failed = false;
  @state() protected denied = false;
  @state() protected busy = false;
  @state() protected error = '';
  @state() protected message = '';
  private unsubscribe?: () => void;
  private read?: AbortController;
  private savedAt?: number;
  protected abstract get path(): string;
  protected abstract resource: string;
  protected abstract reset(): void;
  protected permission = 'manage_agents';

  static styles = [
    ...toolsStyles,
    css`
      :host {
        display: block;
        min-width: 0;
        overflow-wrap: anywhere;
        line-height: 1.5;
      }
      small {
        display: block;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      h2 {
        margin: 0;
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      .surface h2 {
        padding-bottom: var(--sl-spacing-small);
      }
      a {
        color: var(--console-link-color);
        display: inline-flex;
        align-items: center;
        min-height: var(--target);
      }
      a.pending,
      a:active {
        background: var(--sl-color-primary-100);
        color: var(--sl-color-primary-800);
      }
      .preview-slot {
        flex: 1;
      }
      .preview-slot sl-skeleton {
        display: block;
        height: 1.5em;
      }
      [data-skeleton-row] {
        padding-block: var(--sl-spacing-medium);
      }
      .line,
      .actions,
      .options {
        gap: var(--sl-spacing-small) var(--sl-spacing-medium);
      }
      .options,
      .actions {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
      }
      .options label,
      label.line {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
      }
      input {
        accent-color: var(--console-action);
      }
      input[type='checkbox'],
      input[type='radio'] {
        margin: 0;
      }
      select {
        color: inherit;
        font: inherit;
        background: var(--console-page);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        min-height: var(--target);
        max-width: 100%;
        padding-inline: var(--sl-spacing-small);
      }
      .line:last-child {
        padding-bottom: 0;
      }
      [role='alert'] {
        color: var(--sl-color-warning-800);
      }
      .meta {
        color: var(--console-meta-color);
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button {
          --sl-input-height-small: 44px;
        }
        a,
        label,
        summary,
        select {
          min-height: 44px;
          min-width: 44px;
        }
      }
    `,
  ];
  protected get live(): boolean {
    return (
      this.isConnected &&
      this.session?.enabled &&
      !this.session.cache.disposed &&
      !this.denied
    );
  }
  protected can(permission: string): boolean {
    return this.live && hasPermission(this.session.permissions, permission);
  }
  connectedCallback(): void {
    super.connectedCallback();
    if (!this.can(this.permission)) {
      this.revoke();
      return;
    }
    this.unsubscribe = this.session.cache.onDispose(() => this.revoke());
    void this.load();
  }
  disconnectedCallback(): void {
    this.unsubscribe?.();
    this.read?.abort();
    this.data = undefined;
    this.reset();
    super.disconnectedCallback();
  }
  protected revoke(): void {
    this.read?.abort();
    this.denied = true;
    this.data = undefined;
    this.error = this.message = '';
    this.reset();
  }
  protected refused(error: unknown): boolean {
    if (error instanceof DirectoryError && [401, 403].includes(error.status)) {
      this.session.cache.invalidate(this.resource);
      this.revoke();
      return true;
    }
    return false;
  }
  protected loaded(_result: T): void {}
  protected fetchData(path: string, signal: AbortSignal): Promise<T> {
    return request<T>(path, { signal });
  }
  protected stopRead(): void {
    this.read?.abort();
  }
  protected async load(): Promise<void> {
    if (!this.live) return;
    this.read?.abort();
    const { signal } = (this.read = new AbortController());
    const path = this.path;
    const read = this.session.cache.read(
      { resource: this.resource, filters: { path } },
      (s) => this.fetchData(path, s),
      signal
    );
    if (read.hit && !this.data) {
      this.data = read.hit.value;
      this.savedAt = read.hit.savedAt;
      this.loaded(this.data);
    }
    try {
      const data = await read.refresh;
      if (signal.aborted || !this.live) return;
      this.data = data;
      this.savedAt = Date.now();
      this.failed = false;
      this.loaded(data);
    } catch (error) {
      if (!signal.aborted && this.live && !this.refused(error)) {
        if (
          error instanceof DirectoryError &&
          [404, 409].includes(error.status)
        ) {
          this.session.cache.invalidate(this.resource);
          this.data = undefined;
          this.reset();
          this.error = error.message;
        }
        this.failed = true;
      }
    }
  }
  protected changed(): void {
    if (!this.live) return;
    this.session.cache.invalidate(
      'discovery.rule',
      'device.evidence',
      'agent.versions',
      'console.inbox',
      'console.inbox.count',
      'console.home.inbox',
      'extension.review'
    );
    invalidateDirectory(this.session);
    window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
    void refreshInboxCount();
  }
  protected feedback(rows = 1): unknown {
    if (this.denied)
      return html`<p role="alert">
        You cannot review this here. An account admin can review your access.
        <a href="/console">Home</a>
      </p>`;
    if (this.failed)
      return html`<p role="alert">
        ${this.error || 'Could not refresh this section.'}
        ${this.savedAt ? 'Showing results from ' + new Date(this.savedAt).toLocaleString() : ''}
        <sl-button size="small" @click=${this.load}>Retry</sl-button>
      </p>`;
    if (!this.data)
      return html`<div aria-busy="true" class="surface">
        ${Array.from({ length: rows }, () => html`<div data-skeleton-row><sl-skeleton effect="none"></sl-skeleton></div>`)}
      </div>`;
    return html`${this.error ? html`<p role="alert">${this.error}</p>` : nothing}${this.message ? html`<p role="status">${this.message}</p>` : nothing}`;
  }
}
