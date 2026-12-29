import { LitElement, html, css, nothing } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import type { LoadingRenderer, LoadingSlot } from '../router';
import {
  reloadConsoleRoute,
  isNewConsole,
  preparedConsoleFrame,
  isNewHomePage,
} from '../utils/console-preferences';
import { isMissingModule, recoverStaleBuild } from '../utils/stale-build';

/**
 * How long a route's chunk may take before the wait is worth mentioning.
 *
 * A warm cache resolves in single-digit milliseconds, so drawing anything
 * immediately would be a flicker on almost every navigation, and a flicker
 * reads as a fault. Past this point the page looks stuck instead, so it says
 * something. 150ms is the bottom of DESIGN.md's "short" band.
 */
export const PENDING_DELAY_MS = 150;

/**
 * The quiet line shown while a route's chunk is in flight.
 *
 * Text, not a spinner: the console's motion budget is two ambient animations
 * and neither of them is this. The only movement is a 150ms opacity fade,
 * which reduced motion drops entirely (D19).
 */
@customElement('route-loading')
export class RouteLoading extends LitElement {
  /** Set when the outlet has no shell around it paying the page padding. */
  @property({ type: Boolean, reflect: true }) standalone = false;

  static styles = css`
    :host {
      display: block;
      padding: 1.5rem 0;
      opacity: 0;
      animation: appear 150ms ease-out forwards;
    }

    :host([standalone]) {
      padding: 1.5rem 2rem;
    }

    p {
      margin: 0;
      font-size: 0.8125rem;
      color: var(--console-meta-color);
    }

    @keyframes appear {
      to {
        opacity: 1;
      }
    }

    @media (prefers-reduced-motion: reduce) {
      :host {
        animation: none;
        opacity: 1;
      }
    }
  `;

  render() {
    return html`<p role="status" aria-live="polite">Loading…</p>`;
  }
}

/**
 * What a route that never arrived looks like.
 *
 * The usual cause is a deploy that replaced the hashed chunk this tab was
 * still pointing at. Retrying this page requires a reload. The browser caches
 * a failed import in the module map, so another import of the same URL would
 * fail again without touching the network.
 */
@customElement('route-load-error')
export class RouteLoadError extends LitElement {
  @property({ type: Boolean, reflect: true }) standalone = false;
  @property({ attribute: false }) offerSettings = false;
  /** A newer console is out, and this tab holds words nobody has sent. */
  @property({ type: Boolean }) unsaved = false;

  /**
   * How the page is fetched again. A seam for tests, which cannot let a real
   * reload tear the test runner's page down.
   */
  @property({ attribute: false }) recover: () => void = reloadConsoleRoute;

  @property({ attribute: false }) asset = '';

  static styles = css`
    :host {
      display: block;
      padding: 2rem 0;
    }

    :host([standalone]) {
      padding: 2rem;
    }

    .panel {
      max-width: 34rem;
      padding: 1.25rem 1.5rem;
      border: 1px solid var(--sl-color-neutral-200);
      border-radius: var(--sl-border-radius-large);
      background: var(--sl-color-neutral-0);
    }

    h2 {
      margin: 0 0 0.5rem;
      font-size: 0.9375rem;
      font-weight: 600;
      color: var(--sl-color-neutral-900);
    }

    p {
      margin: 0 0 1rem;
      font-size: 0.8125rem;
      line-height: 1.5;
      color: var(--sl-color-neutral-600);
    }

    .actions {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 0.5rem;
    }

    .actions:has(a) > * {
      min-height: 44px;
    }

    a {
      display: inline-flex;
      align-items: center;
      color: var(--console-link-color);
      font-size: 0.8125rem;
    }

    button {
      font: inherit;
      font-size: 0.8125rem;
      padding: 0.375rem 0.875rem;
      border-radius: var(--sl-border-radius-medium);
      border: 1px solid var(--sl-color-neutral-300);
      background: var(--sl-color-neutral-0);
      color: var(--sl-color-neutral-800);
      cursor: pointer;
      transition: background-color 100ms ease-out;
    }

    button.primary {
      border-color: var(--sl-color-primary-600);
      background: var(--sl-color-primary-600);
      color: var(--sl-color-neutral-0);
    }

    button:hover {
      background: var(--sl-color-neutral-100);
    }

    button.primary:hover {
      background: var(--sl-color-primary-500);
    }

    @media (prefers-reduced-motion: reduce) {
      button {
        transition: none;
      }
    }
  `;

  render() {
    if (this.unsaved)
      return html`
        <div class="panel" role="alert">
          <h2>A new version of the console is out</h2>
          <p>
            This page needs it. You have text in this tab that is not sent or
            saved. Send or copy it first, then open the page.
          </p>
          <div class="actions">
            <button class="primary" @click=${() => this.recover()}>
              Open the page
            </button>
          </div>
        </div>
      `;
    return html`
      <div class="panel" role="alert">
        <h2>This page did not load</h2>
        <p>
          Its code could not be fetched. That usually means the connection
          dropped, or a new version of the console was deployed while this tab
          was open. Reloading picks up the current version.
        </p>
        ${this.asset ? html`<p>Failed file · <code style="overflow-wrap:anywhere">${this.asset}</code></p>` : nothing}
        ${
          this.offerSettings
            ? html`<p>
                You can also return to Classic from your person menu in
                Settings.
              </p>`
            : nothing
        }
        <div class="actions">
          <button class="primary" @click=${() => this.recover()}>
            Reload the page
          </button>
          ${
            this.offerSettings
              ? html`<a href="/console/settings/appearance">Open Settings</a>`
              : nothing
          }
        </div>
      </div>
    `;
  }
}

/**
 * Let a renderer survive a deploy. A module the server no longer has takes
 * the person to the same address in a fresh document; only when that is not
 * possible does the renderer show its failure.
 */
export function recoverMissingRoute(
  renderer: LoadingRenderer
): LoadingRenderer {
  return {
    pending: (slot) => renderer.pending(slot),
    failed(slot, error) {
      if (!isMissingModule(error)) return renderer.failed(slot, error);
      const isCurrent = slot.isCurrent ?? (() => true);
      const stop = renderer.pending(slot);
      void recoverStaleBuild(error, slot.parent, isCurrent).then((outcome) => {
        if (outcome === 'reloading' && isCurrent()) return;
        stop();
        if (!isCurrent()) return;
        if (outcome === 'failed') return renderer.failed(slot, error);
        const element = document.createElement(
          'route-load-error'
        ) as RouteLoadError;
        element.standalone = slot.atOutlet;
        element.unsaved = true;
        slot.parent.replaceChildren(element);
      });
    },
  };
}

/**
 * The console's answer to a route module that is slow or missing. Handed to
 * the router by `lit-app`; the router itself stays free of design decisions.
 */
export const plainRouteLoading: LoadingRenderer = {
  pending({ parent, atOutlet, isCurrent }: LoadingSlot) {
    let element: RouteLoading | undefined;
    const timer = window.setTimeout(() => {
      if (isCurrent && !isCurrent()) return;
      element = document.createElement('route-loading') as RouteLoading;
      element.standalone = atOutlet;
      parent.replaceChildren(element);
    }, PENDING_DELAY_MS);
    return () => {
      window.clearTimeout(timer);
      element?.remove();
    };
  },

  failed({ parent, atOutlet, pathname }: LoadingSlot, error) {
    const element = document.createElement(
      'route-load-error'
    ) as RouteLoadError;
    element.standalone = atOutlet;
    if (error instanceof Error && isMissingModule(error)) {
      element.asset =
        error.message.match(/\/assets\/([\w.-]+\.(?:js|css))\b/)?.[1] ?? '';
    }
    // On direct entry the verified shell is still detached when a child
    // fails. Use its ordinary guarded settings route and single person menu.
    element.offerSettings =
      atOutlet &&
      !!customElements.get('console-shell') &&
      isNewConsole() &&
      !!preparedConsoleFrame()?.profile &&
      !!pathname &&
      (/^\/console\/?$/.test(pathname) || isNewHomePage(pathname));
    parent.replaceChildren(element);
  },
};

export const routeLoadingRenderer = recoverMissingRoute(plainRouteLoading);

declare global {
  interface HTMLElementTagNameMap {
    'route-loading': RouteLoading;
    'route-load-error': RouteLoadError;
  }
}
