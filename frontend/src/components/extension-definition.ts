import { Router } from '../router';
import { pageCrumb } from './page-crumb';
import { LitElement, html, css, nothing } from 'lit';
import { customElement, state, property } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import type { ConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import { agentKindLabel } from '../utils/agent-kinds';
import { hasInAppHistory } from '../utils/in-app-history';
import { INBOX_CHANGED_EVENT, refreshInboxCount } from '../console-inbox-item';
import { DirectoryError } from './tool-directory';
import {
  evidenceStyles,
  definition,
  capability,
  loads,
  decisionLabel,
  effects,
  label,
  inventory,
  readScope,
  keyOf,
  invalidate,
  route,
  type Key,
  type Selection,
  type Review,
} from './extension-evidence';
import { when } from '../views/authed/agent-collection';
import { focusConsoleHeading, pressConsoleLink } from '../console-transition';
import { plural } from '../views/authed/grouped-list';
import './extension-bulk-review';

@customElement('extension-definition')
export class ExtensionDefinition extends LitElement {
  static styles = [
    ...evidenceStyles,
    css`
      .crumbs {
        font-size: var(--console-text-meta);
      }
      header .state {
        margin-bottom: 0;
      }
      .surface {
        padding: var(--sl-spacing-medium) var(--sl-spacing-large);
      }
      .surface .line {
        padding-block: var(--sl-spacing-small);
      }
      .line .verdict {
        flex: none;
      }
      .surface details {
        margin-top: var(--sl-spacing-small);
      }
      .page {
        gap: var(--sl-spacing-medium);
      }
      .line:last-child {
        padding-bottom: 0;
      }
      .links {
        font-size: var(--console-text-meta);
      }
      .line summary {
        color: var(--console-link-color);
      }
      @media (max-width: 767px) {
        .surface {
          padding: var(--sl-spacing-medium);
        }
        header > div:first-child {
          flex-basis: 100%;
        }
        .links {
          gap: var(--sl-spacing-small);
        }
      }
    `,
  ];
  @property({ attribute: false }) session!: ConsoleSession;
  @property({ attribute: false }) identity!: Key;
  @property() address = '';
  @state() private data?: Review;
  @state() private failed = false;
  @state() private denied = false;
  @state() private checking = false;
  @state() private tab = 'content';
  @state() private epoch = 0;
  private completedReview?: string;
  private loadedAt?: number;
  private off?: () => void;
  private controller?: AbortController;
  private get allowed(): boolean {
    return (
      !this.denied &&
      !this.session.cache.disposed &&
      hasPermission(this.session.permissions, 'view_agents')
    );
  }
  private get manage(): boolean {
    return hasPermission(this.session.permissions, 'manage_agents');
  }
  protected willUpdate(changes: Map<PropertyKey, unknown>): void {
    if (
      changes.has('identity') ||
      changes.has('address') ||
      changes.has('session') ||
      !this.off
    ) {
      this.off?.();
      this.controller?.abort();
      this.denied = false;
      this.data = undefined;
      this.failed = false;
      const params = new URL(this.address || location.href, location.origin)
        .searchParams;
      this.tab = ['history', 'devices'].includes(params.get('tab') || '')
        ? params.get('tab')!
        : 'content';
      this.checking = params.get('review') === '1';
      this.off = this.session.cache.onDispose(() => this.revoke());
      if (this.allowed) void this.load();
    }
  }
  /** The frame cannot reach this title, so take a cold load's focus here.
   * Leave focus alone when a person or the frame has already moved it. */
  protected firstUpdated(): void {
    const heading = this.renderRoot.querySelector<HTMLElement>('h1');
    if (heading && document.activeElement === document.body)
      focusConsoleHeading(heading);
  }
  disconnectedCallback(): void {
    this.off?.();
    this.off = undefined;
    this.controller?.abort();
    this.data = undefined;
    super.disconnectedCallback();
  }
  private revoke(): void {
    this.controller?.abort();
    this.data = undefined;
    this.denied = true;
    this.checking = false;
    invalidate(this.session);
  }
  private async load(): Promise<void> {
    this.controller?.abort();
    const controller = (this.controller = new AbortController());
    this.failed = false;
    const read = readScope(this.session, this.identity, controller.signal);
    if (read.hit) {
      this.data = read.hit.value;
      this.loadedAt = read.hit.savedAt;
    }
    try {
      const r = await read.refresh;
      if (!controller.signal.aborted && this.allowed) {
        this.data = r;
        this.loadedAt = Date.now();
      }
    } catch (e) {
      if (controller.signal.aborted) return;
      if (e instanceof DirectoryError && [401, 403].includes(e.status))
        this.revoke();
      else this.failed = true;
    }
  }
  private refresh(event: Event): void {
    if (event.type === 'decisions-saved')
      this.completedReview = this.reviewSelection().review_id;
    invalidate(this.session);
    window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
    void refreshInboxCount();
    this.epoch++;
    void this.load();
  }
  private reviewSelection(): Selection {
    const params = new URL(this.address || location.href, location.origin)
      .searchParams;
    return {
      ...this.identity,
      review_id: params.get('reviewId') || undefined,
      content_hash: params.get('hash') || undefined,
    };
  }
  private dialog(open: boolean): void {
    const url = new URL(location.href);
    if (open) url.searchParams.set('review', '1');
    else {
      url.searchParams.delete('review');
      if (
        this.completedReview &&
        url.searchParams.get('reviewId') === this.completedReview
      ) {
        url.searchParams.delete('reviewId');
        url.searchParams.delete('hash');
        this.completedReview = undefined;
      }
    }
    history.replaceState(history.state, '', url);
    this.address = url.href;
    this.checking = open;
    if (!open)
      void this.updateComplete.then(() =>
        this.renderRoot.querySelector<HTMLElement>('#review')?.focus()
      );
  }
  private link(tab: string): string {
    const url = new URL(location.href);
    url.searchParams.set('tab', tab);
    url.searchParams.delete('review');
    return url.pathname + url.search + url.hash;
  }
  private reports(view: string, title: string): unknown {
    const filters: Record<string, string> = { ...keyOf(this.identity), view };
    const params = new URLSearchParams(location.search);
    if (view === 'installations') {
      const device = params.get('fingerprint') || params.get('device'),
        hash = params.get('hash') || params.get('content_hash');
      if (device) filters.fingerprint = device.replace(/^fp:/, '');
      if (hash) filters.content_hash = hash;
    }
    return keyed(
      view + this.epoch + route(this.identity),
      html`<extension-reports
        heading=${title}
        .filters=${filters}
        .session=${this.session}
      ></extension-reports>`
    );
  }
  private content(r: Review): unknown {
    return html`<section class="surface">
        <h2>Definition</h2>
        <div class="line">
          <div>${definition(r, false)}</div>
          <span class="verdict"
            >${!r.approval && r.needs_decision !== false ? html`<sl-badge variant="warning" pill>Review</sl-badge>` : nothing}</span
          >
        </div>
        <div class="line">
          <div>Reported loads<small>${loads(r)}</small></div>
        </div>
        ${
          r.latest
            ? html`<div class="line">
                <div>Capability<small>${capability(r)}</small></div>
              </div>`
            : nothing
        }
        ${
          r.latest?.details?.allowed_tools?.length
            ? html`<div class="line">
                <div>
                  Declared tools<small
                    >${r.latest.details.allowed_tools.join(', ')}</small
                  >
                </div>
              </div>`
            : nothing
        }
        ${
          r.approval
            ? html`<div class="line">
                <div>
                  Revision ${r.revision} · ${when(r.approval.decided_at)}
                  <small
                    >${r.approval.version_constraint ? 'Version constraint ' + r.approval.version_constraint : ''}
                    ${r.approval.note}</small
                  >
                </div>
              </div>`
            : nothing
        }
        ${!r.installations ? html`<p>${r.sessions ? 'Reported only.' : 'No current installation. Saved decisions and history remain available.'}</p>` : nothing}
        <extension-files .review=${r} .manage=${this.manage}></extension-files>
        <details
          @toggle=${(e: Event) => {
            this.showEvidence = (e.currentTarget as HTMLDetailsElement).open;
          }}
        >
          <summary>Review evidence</summary>
          ${this.showEvidence ? html`${effects(r)}${this.reports('installations', 'Installation details')}` : nothing}
        </details>
      </section>
      ${this.reports('history', 'Recent decisions')}`;
  }
  @state() private showEvidence = false;
  render(): unknown {
    if (!this.allowed)
      return html`<p role="alert">
        You cannot review this decision here. An account admin can review your
        access. <a href="/console">Home</a>
      </p>`;
    const r = this.data,
      k = this.identity,
      name = r?.latest?.details?.name || k.extension_id;
    return html`<div class="page">
      <div class="page-top">
        ${pageCrumb(
          [
            {
              label: 'Extensions',
              href: inventory,
              open: (e) => {
                if (e.metaKey || e.ctrlKey || e.shiftKey || !hasInAppHistory())
                  return;
                e.preventDefault();
                history.back();
              },
            },
          ],
          name
        )}
        <header class="page-head">
          <div>
            <h1 tabindex="-1" data-extension-heading>${name}</h1>
            <div class="page-state">
              ${label(k)} · ${agentKindLabel(k.agent_kind)} ·
              ${r ? html`${decisionLabel(r)} · ${plural(r.devices.length, 'device')}${r.delivered ? ' · ' + plural(r.delivered, 'current settings receipt') : ''}` : html`<sl-skeleton effect="none"></sl-skeleton>`}
            </div>
          </div>
          <div class="page-actions">
            <sl-dropdown hoist placement="bottom-end">
              <sl-button slot="trigger" size="small" caret>More</sl-button>
              <sl-menu
                @sl-select=${(event: CustomEvent) => Router.go(event.detail.item.value)}
              >
                <sl-menu-item
                  value=${'/console/agents?kinds=' + encodeURIComponent(k.agent_kind)}
                  >${agentKindLabel(k.agent_kind)} agents</sl-menu-item
                >
                ${hasPermission(this.session.permissions, 'view_device_fleet') ? html`<sl-menu-item value="/console/devices">Devices</sl-menu-item>` : nothing}
                ${this.manage ? html`<sl-menu-item value="/console/rules?discovery=1">New extensions need approval</sl-menu-item>` : nothing}
                <sl-menu-item value="/console/inbox">Inbox</sl-menu-item>
              </sl-menu>
            </sl-dropdown>
            <sl-button
              id="review"
              variant="primary"
              size="small"
              ?disabled=${!r?.decidable || this.failed}
              @click=${() => this.dialog(true)}
              >Review decision</sl-button
            >
          </div>
        </header>
        <nav class="page-tabs" aria-label="Extension">
          ${['Content', 'Devices', 'History'].map((t) => {
            const tab = t.toLowerCase();
            return html`<a
              href=${this.link(tab)}
              aria-current=${this.tab === tab ? 'page' : 'false'}
              @click=${(e: MouseEvent) => {
                if (e.metaKey || e.ctrlKey || e.shiftKey) return;
                e.preventDefault();
                this.tab = tab;
                history.replaceState(history.state, '', this.link(tab));
              }}
              >${t}</a
            >`;
          })}
        </nav>
      </div>
      ${
        this.failed
          ? html`<p role="alert">
              Could not load this extension’s evidence.
              ${r && this.loadedAt ? 'Showing results from ' + new Date(this.loadedAt).toLocaleString() : ''}
              <sl-button size="small" @click=${this.refresh}>Retry</sl-button>
            </p>`
          : nothing
      }
      ${!r && !this.failed ? html`<section aria-busy="true" class="surface">${Array.from({ length: 5 }, () => html`<div class="line"><sl-skeleton effect="none"></sl-skeleton></div>`)}</section>` : nothing}
      ${
        this.tab === 'devices'
          ? html`${r ? html`<div class="surface">${effects(r)}</div>` : nothing}${this.reports('installations', 'Installations')}${this.reports('loads', 'Seat reports · Device unknown')}`
          : this.tab === 'history'
            ? this.reports('history', 'Decision history')
            : r
              ? keyed(r.evidence_revision, this.content(r))
              : nothing
      }
      ${this.checking ? keyed(route(k) + this.address, html`<extension-bulk-review .session=${this.session} .selection=${[this.reviewSelection()]} @review-close=${() => this.dialog(false)} @decisions-saved=${this.refresh} @decision-uncertain=${this.refresh}></extension-bulk-review>`) : nothing}
    </div>`;
  }
}
