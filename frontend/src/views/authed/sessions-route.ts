import { html, nothing, type LitElement, type ReactiveController } from 'lit';
import {
  consoleSessionReady,
  currentConsoleSession,
} from '../../console-session';
import type { ConsoleRouteShape } from '../../components/console-route-skeleton';
import { router } from '../../router';
import { sessionCasePath } from '../../utils/runtime-session-route';

export const sessionsShape: ConsoleRouteShape = {
  heading: 'Sessions',
  state: 'Follow live work or return to an earlier turn.',
  filters: ['Find a session or turn', 'Filters', 'Saved views'],
  columns: [
    'Session',
    'State',
    'Agent',
    'Model',
    'Turns',
    'Duration',
    'Cost',
  ].map((label, index) => ({ label, numeric: index >= 4 })),
};

export function sessionsPath(path: string): boolean {
  return path === '/console/sessions' || path === '/console/runtime-sessions';
}

/** Both legacy list routes can mount before the shell resolves the personal choice. */
export class SessionsRoute implements ReactiveController {
  private ready = false;
  private legacy = false;
  private search = '';
  private loading = false;
  private failed = false;
  private hosted = '';
  private opted = false;

  constructor(
    private host: LitElement,
    private start: () => void,
    private stop?: () => void
  ) {
    host.addController(this);
  }

  hostConnected(): void {
    this.search = location.search;
    if (currentConsoleSession() || !this.host.closest('console-shell')) {
      this.ready = true;
    } else {
      void consoleSessionReady().then(() => {
        this.ready = true;
        this.host.requestUpdate();
      });
    }
  }

  hostDisconnected(): void {
    if (this.legacy) this.stop?.();
    this.legacy = false;
    this.ready = false;
    this.opted = false;
    this.hosted = '';
  }

  enter(): boolean {
    this.search = location.search;
    this.host.requestUpdate();
    return this.legacy && !this.collection && !this.hostedPath();
  }

  /**
   * A selected runtime id opens its case. Until the case adopts hosted
   * modes, a typed thread belongs to the hosted reader.
   */
  private hostedPath(): string {
    if (!currentConsoleSession()?.enabled) return '';
    const params = new URLSearchParams(this.search);
    const thread = /^thread-([\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12})$/i.exec(
      params.get('sessionId') ?? ''
    );
    if (!thread) {
      // A selected id goes to the case; search text stays in Back history.
      const id = params.get('sessionId');
      return id ? sessionCasePath(id, this.search, location.hash) : '';
    }
    params.delete('sessionId');
    params.delete('q');
    return (
      '/console/flow-conversations/' +
      thread[1] +
      '/talk' +
      (params.size ? '?' + params : '') +
      location.hash
    );
  }

  private get collection(): boolean {
    return (
      !!currentConsoleSession()?.enabled &&
      !new URLSearchParams(this.search).has('sessionId')
    );
  }

  hostUpdate(): void {
    if (!this.ready || !this.host.isConnected) return;
    const session = currentConsoleSession();
    // Revocation disposes the cache. Wait for a resolved choice before
    // starting another reader, including the previous frame's list.
    if (!session && this.opted) return;
    this.opted = !!session?.enabled;
    if (this.legacy && this.opted) this.search = location.search;
    const path = this.hostedPath();
    if (path) {
      if (this.hosted !== path)
        void router.render(path, { history: 'replace' });
      this.hosted = path;
      return;
    }
    this.hosted = '';
    if (!this.collection && !this.legacy) {
      this.legacy = true;
      this.start();
    } else if (this.collection && this.legacy) {
      this.legacy = false;
      this.stop?.();
    }
  }

  private load(): void {
    this.loading = true;
    this.failed = false;
    void import('./sessions-collection').then(
      () => {
        this.loading = false;
        this.host.requestUpdate();
      },
      () => {
        this.failed = true;
        this.loading = false;
        this.host.requestUpdate();
      }
    );
  }

  render(): unknown {
    if (!this.ready || this.hosted || (this.opted && !currentConsoleSession()))
      return nothing;
    if (this.legacy) return null;
    if (!customElements.get('sessions-collection')) {
      if (!this.loading && !this.failed) this.load();
      return html`<console-route-skeleton
        .shape=${sessionsShape}
        .retry=${this.failed ? () => this.load() : undefined}
      ></console-route-skeleton>`;
    }
    return html`<sessions-collection
      .session=${currentConsoleSession()}
      .search=${this.search}
    ></sessions-collection>`;
  }
}
