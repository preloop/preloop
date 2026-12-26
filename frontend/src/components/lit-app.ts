import { withWeeklyReportRoutes } from '../weekly-report-routes';
import { REST_API_PREFIX } from '../api-path';
import { installSupportAssistant } from '../support-loader';
import { runtimeSessionPathRedirect } from '../utils/runtime-session-route';
import { talkAliasTarget } from '../utils/session-window';
import {
  isNewConsole,
  consoleRouteSuffix,
  prepareConsoleFrame,
  returningToOverview,
} from '../utils/console-preferences';
import {
  classicConsoleTarget,
  consoleHref,
  directoryAliasTarget,
  withConsoleAliases,
} from '../console-route-aliases';
import { INBOX_PATHS, inboxRoutes } from '../console-inbox-item';
import { consumeLoginReturn } from '../utils/login-return';
import { releaseBlogFallback } from '../release-blog';
import { LitElement, html, css } from 'lit';
import { customElement } from 'lit/decorators.js';
import { router, Router, LOCATION_CHANGED, type Route } from '../router';
import {
  CapabilityRouteGate,
  isCapabilityPath,
  withLazyRoutes,
} from '../lazy-routes';
import { loadCapabilities, NO_CAPABILITIES } from '../capabilities';
import { consoleRouteLoaders } from './console-route-loaders';
import { publicRouteLoaders } from './public-route-loaders';
import { routeLoadingRenderer } from './route-loading';
import { getBrandConfig, isSaaS, isSelfHosted } from '../brand-config';
import {
  pagesFromRuntimeConfig,
  type StaticMarkdownPage,
} from '../static-markdown-pages';
import { getFeatures, getUserProfile, hasAnyPermission } from '../api';
import { enrollmentOnly } from '../services/mfa';
import { trackGoal } from '../services/web-analytics';
import '../views/public/landing-view';
import './static-view-wrapper';
import './article-install';
import '../views/public/login-view';
import '../views/public/static-view';
import './app-header';
import './logo-component';
import './app-footer';
import './update-banner';
import './licence-banner';
import { unifiedWebSocketManager } from '../services/unified-websocket-manager';

/** Preserve bookmark filters and fragments on routes which already redirected. */
function consoleRedirect(destination: string, tab?: string): Route['action'] {
  return (context, commands) => {
    const params = context.searchParams;
    if (tab) params.set('tab', tab);
    const search = tab ? '?' + params.toString() : context.search;
    return commands.redirect(consoleHref(destination) + search + context.hash);
  };
}

/**
 * Today's console pages, relative to `/console`. The route table mounts
 * them at these paths and, through `withConsoleAliases`, at their paths in
 * the new navigation.
 */
export function consoleChildRoutes(): Route[] {
  return [
    // The new frame's Home; the old frame keeps today's dashboard.
    {
      path: '',
      component: 'briefing-view',
      matchesSearch: () => isNewConsole(),
      // The switch runs the router's draft guard before saving. Keep that
      // handoff independent of the New Home module and its private reads.
      action: (_, commands) =>
        returningToOverview() ? commands.component('route-loading') : undefined,
    },
    { path: '', component: 'dashboard-view' },
    {
      path: 'delivery',
      component: 'delivery-definition-view',
      matchesSearch: () => isNewConsole(),
    },
    { path: 'delivery', action: consoleRedirect('/console') },
    {
      path: 'map',
      component: 'home-map',
      matchesSearch: () => isNewConsole(),
    },
    // The old frame has no Map page; its launcher lives on the dashboard.
    { path: 'map', action: consoleRedirect('/console') },
    {
      path: 'start',
      component: 'start-view',
      matchesSearch: () => isNewConsole(),
    },
    {
      path: 'plan',
      component: 'rollout-plan',
      matchesSearch: () => isNewConsole(),
    },
    {
      path: 'trackers',
      children: [
        { path: '', component: 'trackers-view' },
        {
          path: ':trackerId/issues/:issueId',
          component: 'tracker-issue-view',
        },
        { path: ':trackerId', component: 'tracker-detail-view' },
      ],
    },
    {
      path: 'rule-editor',
      component: 'tool-rule-page',
    },
    { path: 'tools', component: 'tools-view' },
    { path: 'policies', component: 'policies-view', reuseAcrossAliases: true },
    {
      path: 'issues',
      children: [
        { path: '', component: 'issues-view' },
        { path: 'compliance', component: 'issues-compliance-view' },
        {
          path: 'dependencies',
          component: 'issues-dependencies-view',
        },
        // Two removed placeholder pages; an old bookmark lands on
        // Similar issues.
        { path: 'duplicates', action: consoleRedirect('/console/issues') },
        { path: 'assignments', action: consoleRedirect('/console/issues') },
      ],
    },
    {
      path: 'flows',
      children: [
        { path: '', component: 'flows-view' },
        { path: 'new', component: 'flow-view' },
        { path: 'proposals', component: 'flow-proposals-view' },
        { path: 'executions', component: 'flow-executions-view' },
        {
          path: 'executions/:executionId',
          component: 'flow-execution-view',
        },
        { path: ':flowId', component: 'flow-view' },
      ],
    },
    {
      path: 'runners',
      action: consoleRedirect('/console/settings/runners'),
    },
    {
      path: '/sessions',
      component: 'agent-sessions-view',
      matchesSearch: (params) =>
        !params.has('sessionId') &&
        (params.get('view') === 'continue' ||
          (!isNewConsole() && params.get('view') !== 'all')),
    },
    { path: '/sessions', component: 'runtime-sessions-view' },
    { path: '/runtime-sessions', component: 'runtime-sessions-view' },
    { path: '/worker-results', component: 'worker-results-view' },
    {
      path: '/runtime-sessions/:sessionId',
      action: (context, commands) =>
        commands.redirect(
          runtimeSessionPathRedirect(
            String(context.params.sessionId),
            context.search,
            context.hash
          )
        ),
    },
    { path: '/artifacts', component: 'artifacts-view' },
    // The plan's Reports step names the group, not one of its pages.
    {
      path: 'reports',
      action: consoleRedirect('/console/delivery-reports'),
    },
    { path: '/delivery-reports', component: 'delivery-reports-view' },
    {
      path: '/delivery-reports/:reportId',
      component: 'delivery-report-view',
    },
    { path: '/agent', component: 'agent-conversations-view' },
    { path: '/agents', component: 'agents-view' },
    // Before ':agentId' would not matter to Vaadin Router (it matches
    // the full path), but keeping the more specific route first is how
    // the file reads elsewhere.
    {
      // In the new console an old Talk link that names a session opens its
      // case in Live with the composer focused. Without a session the Talk
      // page still resolves the latest one or offers New session.
      path: '/agents/:agentId/talk',
      component: 'agent-talk-view',
      action: (context, commands) => {
        if (!isNewConsole()) return undefined;
        const target = talkAliasTarget(
          context.pathname,
          context.search,
          context.hash
        );
        return target ? commands.redirect(target) : undefined;
      },
    },
    {
      // A hosted thread's old Talk link opens its case (`thread-<id>`) in
      // Live with the composer focused. The old frame keeps the Talk page.
      path: '/flow-conversations/:conversationId/talk',
      component: 'agent-talk-view',
      action: (context, commands) => {
        if (!isNewConsole()) return undefined;
        const target = talkAliasTarget(
          context.pathname,
          context.search,
          context.hash
        );
        return target ? commands.redirect(target) : undefined;
      },
    },
    { path: '/agents/:agentId', component: 'agent-detail-view' },
    {
      path: '/onboarding',
      action: (context, commands) => {
        // The new frame's Start owns onboarding; the old frame keeps the
        // Agents page (or the dashboard get-started wizard).
        return commands.redirect(
          (isNewConsole() ? '/console/start' : '/console/agents') +
            context.search +
            context.hash
        );
      },
    },
    // Cost is a nav group like Audit and Settings: Spend answers "what
    // did we pay", Gateway traffic answers "how much did we send and how
    // close are we to the rate limits". The old flat URLs keep working
    // (digest emails, bookmarks) and carry their query and hash along.
    // Work items and issues are tabs on Spend now; old links land there.
    {
      path: 'cost/by-issue',
      action: consoleRedirect('/console/cost/spend', 'issues'),
    },
    {
      path: 'cost/work-items',
      action: consoleRedirect('/console/cost/spend', 'work-items'),
    },
    { path: 'cost/spend', component: 'cost-view' },
    { path: 'cost/allowance', component: 'allowance-view' },
    { path: 'cost/gateway', component: 'api-usage-view' },
    {
      path: 'cost',
      action: consoleRedirect('/console/cost/spend'),
    },
    {
      path: '/api-usage',
      action: consoleRedirect('/console/cost/gateway'),
    },
    {
      path: 'settings',
      action: async (context, commands) => {
        let target = '/console/settings/profile';
        if (isNewConsole()) {
          const user = await getUserProfile().catch(() => null);
          target =
            user &&
            hasAnyPermission(user.permissions, [
              'manage_account',
              'view_billing',
            ])
              ? '/console/settings/account'
              : '/console/settings/personal';
        }
        return commands.redirect(target + context.search + context.hash);
      },
    },
    { path: 'settings/my-access', component: 'my-access-view' },
    { path: 'settings/profile', component: 'profile-view' },
    { path: 'settings/security', component: 'security-view' },
    { path: 'settings/ci-identities', component: 'ci-identities-view' },
    { path: 'settings/api-keys', component: 'api-keys-view' },
    { path: 'settings/runners', component: 'runners-view' },
    { path: 'settings/flows', component: 'flows-settings-view' },
    { path: 'settings/device-fleet', redirect: '/console' },
    { path: 'settings/webhooks', component: 'webhooks-view' },
    { path: 'settings/compliance', component: 'compliance-view' },
    {
      path: 'settings/compliance/extensions/:agentKind/:extensionKind/:extensionId',
      component: 'extension-detail-view',
    },
    {
      path: 'settings/compliance/devices/:fingerprint',
      component: 'compliance-device-view',
    },
    {
      path: 'settings/api-keys/:keyId',
      component: 'api-key-view',
    },
    { path: 'ai-models', component: 'ai-models-view' },
    {
      path: 'ai-models/:modelId',
      component: 'ai-model-detail-view',
    },
    { path: 'settings/appearance', component: 'appearance-view' },
    { path: 'settings/account', component: 'account-view' },
    { path: 'settings/plan', component: 'plan-view' },
    { path: 'settings/records', component: 'records-view' },
    { path: 'settings/emergency', component: 'emergency-view' },
    {
      path: 'settings/claude-organization',
      component: 'claude-organization-view',
    },
    {
      path: 'settings/subscriptions',
      component: 'subscriptions-view',
    },
    { path: 'settings/users', component: 'user-management-view' },
    {
      path: 'settings/roles',
      component: 'roles-view',
      matchesSearch: (params) =>
        isNewConsole() && params.get('editor') !== 'custom',
    },
    { path: 'settings/roles', component: 'classic-roles-view' },
    {
      path: 'settings/users/:userId',
      component: 'user-detail-view',
    },
    { path: 'settings/teams', component: 'team-management-view' },
    {
      path: 'settings/invitations',
      component: 'invitation-management-view',
    },
    {
      path: 'settings/notification-preferences',
      component: 'notification-preferences-view',
    },
    {
      // No 'pricing-view' element exists (the public page is
      // 'public-pricing-view'), so this route rendered a blank frame.
      // The plan page shows the same cards as the public one, with the
      // account's current plan marked on them.
      path: 'pricing',
      action: consoleRedirect('/console/settings/plan'),
    },
    { path: 'approvals', component: 'approvals-view' },
    { path: 'approval/:requestId', component: 'approval-view' },
    { path: 'authorize', component: 'oauth-consent-view' },
    {
      path: 'governance/findings/:findingId',
      action: (context, commands) => {
        if (!isNewConsole() && !context.pathname.includes('/reports/'))
          return commands.component('not-found-view');
        const params = new URLSearchParams(context.search);
        params.set('weekly', 'unavailable');
        return commands.redirect('/console/rules?' + params + context.hash);
      },
    },
    {
      path: 'governance',
      action: async (context, commands) => {
        // Policy-match lists also work without the optional review plugin.
        if (
          new URLSearchParams(context.search).get('kind') === 'policy_notices'
        ) {
          await import('./weekly-report-list');
          return commands.component('weekly-report-list');
        }
        if (
          new URLSearchParams(context.search).get('unsubscribe') ===
          'weekly-report'
        ) {
          await import('../views/authed/governance-view');
          return commands.component('governance-view');
        }
        if (isNewConsole() || context.pathname.includes('/reports/')) {
          const params = new URLSearchParams(context.search);
          params.set('weekly', 'unavailable');
          return commands.redirect('/console/rules?' + params + context.hash);
        }
        return commands.redirect(
          consoleHref('/console/policies') + context.search + context.hash
        );
      },
    },
    { path: 'audit', component: 'audit-view' },
    { path: 'code-flows/:id', component: 'code-flow-view' },
    { path: 'code-executions', component: 'code-executions-view' },
    { path: 'code-executions/:id', component: 'code-executions-view' },
    { path: 'attention', component: 'attention-view' },
    // The bell used to link here; the list lives under flows.
    {
      path: 'flow-executions',
      action: consoleRedirect('/console/flows/executions'),
    },
    // Must stay the last console child: an unknown /console/* path (a
    // typo, a stale bookmark, a capability route this deployment does
    // not serve) renders the 404 inside the shell, with the sidebar,
    // instead of falling through to the bare top-level page.
    // CapabilityRouteGate prepends its routes, so they still match
    // first.
    { path: '(.*)', component: 'not-found-view' },
  ];
}

@customElement('lit-app')
export class LitApp extends LitElement {
  private hasNavigated = false;
  private syncInConsole?: () => void;
  private websocketFrame?: number;
  private websocketStarted = false;
  private resumeRouteInstallation?: () => void;

  /**
   * The document title the page was served with. Console pages retitle the
   * tab after themselves (view-header); leaving the console puts this back,
   * so the sign-in page never keeps the name of the last console page.
   */
  private readonly publicTitle = document.title;

  private restorePublicTitle = () => {
    void installSupportAssistant();
    const path = window.location.pathname;
    const inConsole = path === '/console' || path.startsWith('/console/');
    if (!inConsole) {
      document.title = this.publicTitle;
    }
  };

  connectedCallback() {
    super.connectedCallback();
    void installSupportAssistant();
    window.addEventListener(LOCATION_CHANGED, this.restorePublicTitle);
    if (this.syncInConsole) {
      window.addEventListener(LOCATION_CHANGED, this.syncInConsole);
    }
    if (this.hasUpdated) {
      this.scheduleWebSocketConnection();
      this.resumeRouteInstallation?.();
    }
  }

  private scheduleWebSocketConnection(): void {
    if (
      !this.isConnected ||
      this.websocketStarted ||
      this.websocketFrame !== undefined
    )
      return;
    this.websocketFrame = requestAnimationFrame(() => {
      this.websocketFrame = undefined;
      if (this.isConnected && !this.websocketStarted) {
        this.websocketStarted = true;
        this.connectWebSocket();
      }
    });
  }

  private ownsRouterOutlet(): boolean {
    return (
      this.isConnected &&
      router.getOutlet() === this.renderRoot.querySelector('main')
    );
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    window.removeEventListener(LOCATION_CHANGED, this.restorePublicTitle);
    if (this.syncInConsole) {
      window.removeEventListener(LOCATION_CHANGED, this.syncInConsole);
    }
    if (this.websocketFrame !== undefined) {
      cancelAnimationFrame(this.websocketFrame);
      this.websocketFrame = undefined;
    }
  }

  static styles = css`
    :host {
      display: flex;
      flex-direction: column;
      height: 100vh;
    }
    .console-start {
      display: flex;
      align-items: center;
      gap: 16px;
      padding: 0 16px;
      height: 56px;
      background: var(--console-surface);
      border-bottom: 1px solid var(--console-hairline);
    }
    .console-start::after {
      content: '';
      width: min(36vw, 320px);
      height: 14px;
      border-radius: var(--sl-border-radius-medium);
      background: var(--sl-color-neutral-100);
    }
    main {
      flex: 1;
      overflow-y: auto;
    }
  `;

  firstUpdated() {
    this.setupEventListeners();

    // Defer WebSocket connection until after initial render
    // This ensures the landing page loads quickly without waiting for WebSocket
    this.scheduleWebSocketConnection();

    const outlet = this.renderRoot.querySelector('main');
    const ssrRoute = this.getAttribute('data-ssr-route');
    // Normalize path: remove .html suffix for comparison
    const currentPath = window.location.pathname.replace(/\.html$/, '');

    // Check if SSR content matches current route
    const ssrContent = this.querySelector('landing-view, static-view-wrapper');

    if (ssrContent && ssrRoute === currentPath) {
      // SSR content matches current route - move it to outlet for router to use
      outlet?.appendChild(ssrContent);
    } else if (ssrContent) {
      // SSR content doesn't match current route - remove it
      // This happens when index.html is served for non-root routes
      ssrContent.remove();
    }

    // Always initialize router
    router.setOutlet(outlet);
    // Route chunks are fetched on demand, so the router needs somewhere to say
    // "still loading" and somewhere to offer a retry when a chunk never lands.
    router.setLoadingRenderer(routeLoadingRenderer);

    // Note: Page view tracking is handled in main.ts to avoid duplication
    // and ensure all navigation methods are tracked

    const routes: Route[] = [
      {
        path: '/',
        action: (context, commands) => {
          if (isSelfHosted()) return commands.redirect('/login');
          // Check if landing-view already exists in the outlet (from SSR moved in firstUpdated)
          const routerOutlet = this.renderRoot.querySelector('main');
          const existingLandingView =
            routerOutlet?.querySelector<HTMLElement>('landing-view');

          if (existingLandingView) {
            // Reuse existing SSR landing-view - it will load its own content
            return existingLandingView;
          }

          // No existing landing-view, create a new one
          return commands.component('landing-view');
        },
      },
      { path: '/login', component: 'login-view' },
      {
        path: '/join-invitation',
        component: 'join-invitation-view',
        load: () => import('../views/public/join-invitation-view'),
      },
      {
        path: '/enroll-sign-in',
        component: 'sign-in-enrollment-view',
        load: () => import('../views/public/sign-in-enrollment-view'),
      },
      {
        path: '/register',
        // The guard only redirects. Returning nothing lets the router load
        // the chunk through `component`, with its pending and retry panels.
        component: 'register-view',
        action: async (context, commands) => {
          // Check if registration is enabled
          try {
            const features = await getFeatures();
            if (features.features['registration'] === false) {
              // Registration disabled, redirect to login
              return commands.redirect('/login');
            }
          } catch (error) {
            // If we can't check, allow registration (fail open)
          }
          return undefined;
        },
      },
      { path: '/forgot-password', component: 'forgot-password-view' },
      { path: '/reset-password', component: 'reset-password-view' },
      { path: '/verify-email', component: 'verify-email-view' },
      { path: '/request-demo', component: 'request-demo-view' },
      {
        path: '/delete-account/confirm',
        component: 'delete-account-confirm-view',
      },
      { path: '/delete-account', component: 'delete-account-view' },
      {
        path: '/docs',
        action: (_context, commands) => {
          const view = commands.component('static-view') as HTMLElement & {
            src: string;
          };
          view.src = '/content/docs.md';
          return view;
        },
      },
      ...this.contentMarkdownRoutes(),
      {
        path: '/pricing',
        component: 'public-pricing-view',
        action: (_context, commands) => {
          if (isSelfHosted()) return commands.redirect('/login');
          const existing = this.reuseSsrStaticWrapper('/pricing');
          if (existing) {
            return existing;
          }
          return undefined;
        },
      },
      {
        // Competitor comparison landing pages at /vs/<slug>. One dynamic
        // route handles every slug. Each slug is pre-rendered at build time
        // (dist/vs/<slug>.html); this action reuses the SSR'd content on
        // first load and falls back to fetching /content/vs/<slug>.md for
        // client-side navigation.
        path: '/vs/:slug',
        action: (context, commands) => {
          const slug = (context.params?.slug as string) || '';

          // Reject obviously unsafe slug input (route params are strings but
          // Vaadin Router does not constrain characters). Allow standard
          // slug characters only.
          if (!/^[a-z0-9][a-z0-9-]*$/i.test(slug)) {
            return commands.redirect('/');
          }

          const existing = this.reuseSsrStaticWrapper(`/vs/${slug}`);
          if (existing) {
            return existing;
          }

          const view = commands.component('static-view') as HTMLElement & {
            src: string;
          };
          view.src = `/content/vs/${slug}.md`;
          return view;
        },
      },
      {
        // Blog index. Like /vs/<slug>, the page is prerendered at build time
        // (dist/blog/index.html); this action reuses the SSR'd markup on first
        // load and otherwise fetches the rendered fragment. <static-view>
        // serves .html fragments verbatim, so no blog-specific component is
        // needed and no landing content ends up trapped in a shadow root.
        path: '/blog',
        action: (context, commands) => {
          // The blog is Preloop Cloud only. A self-hosted install serves its
          // own landing page from this same bundle and must not surface
          // preloop.ai's marketing blog.
          if (!isSaaS()) {
            return commands.redirect('/');
          }
          const existing = this.reuseSsrStaticWrapper('/blog');
          if (existing) {
            return existing;
          }

          const view = commands.component('static-view') as HTMLElement & {
            src: string;
          };
          view.src = '/content/blog/index.html';
          return view;
        },
      },
      {
        path: '/blog/:slug',
        action: (context, commands) => {
          if (!isSaaS()) {
            return commands.redirect('/');
          }
          const slug = (context.params?.slug as string) || '';

          // Route params are unconstrained strings; accept slug characters
          // only, matching the filenames the build is willing to emit.
          if (!/^[a-z0-9][a-z0-9-]*$/.test(slug)) {
            return commands.redirect('/blog');
          }

          const existing = this.reuseSsrStaticWrapper(`/blog/${slug}`);
          if (existing) {
            return existing;
          }

          const fallback = releaseBlogFallback(
            slug,
            getBrandConfig().blog_release_slugs || []
          );
          if (fallback) return commands.redirect(fallback);

          const view = commands.component('static-view') as HTMLElement & {
            src: string;
          };
          view.src = `/content/blog/${slug}.html`;
          return view;
        },
      },
      { path: '/welcome', component: 'welcome-view' },
      {
        path: '/console',
        component: 'console-shell',
        action: async (context, commands) => {
          // Handle OAuth callback tokens from URL fragment only.
          // Fragment-based delivery prevents tokens from appearing in browser
          // history, server access logs, and Referrer headers.
          const params = new URLSearchParams(
            window.location.hash.startsWith('#')
              ? window.location.hash.substring(1)
              : ''
          );
          if (params.has('sso_error')) {
            return commands.redirect('/login?sso_error=sign_in_failed');
          }
          const accessToken = params.get('access_token');
          const refreshToken = params.get('refresh_token');

          if (accessToken) {
            localStorage.setItem('accessToken', accessToken);
            if (refreshToken) {
              localStorage.setItem('refreshToken', refreshToken);
            }

            // Store onboarding hints for the dashboard
            if (params.get('new_user')) {
              sessionStorage.setItem('oauth_new_user', '1');
            }
            if (params.get('setup_tracker')) {
              sessionStorage.setItem(
                'oauth_setup_tracker',
                params.get('setup_tracker')!
              );
            }

            // Clean tokens from URL fragment
            const cleanUrl = new URL(window.location.href);
            cleanUrl.hash = '';
            window.history.replaceState({}, '', cleanUrl.pathname);

            // The email form fires this goal itself; an OAuth signup only
            // comes back here. Keep it after the cleanup above: the analytics
            // script reports the page URL, which held the tokens until then.
            if (params.get('new_user')) {
              trackGoal('Signup');
            }

            // Notify components of auth change
            window.dispatchEvent(
              new CustomEvent('auth-change', {
                bubbles: true,
                composed: true,
              })
            );

            if (enrollmentOnly(accessToken)) {
              return commands.redirect('/enroll-sign-in');
            }

            // Signup is card-free (T2 paywall move): new OAuth users go
            // straight into the console; premium features request the card
            // in-product via the upgrade modal.
            if (params.get('setup_tracker') === 'github') {
              // No billing — go straight to GitHub App installation
              this._autoStartGitHubAppInstall(accessToken);
            } else {
              // Standard OAuth entry point w/o setup blockers
              const redirectPath = consumeLoginReturn();
              if (redirectPath) {
                setTimeout(() => {
                  Router.go(redirectPath);
                }, 0);
              }
            }
          } else if (window.location.pathname === '/console') {
            // Handled when returning from e.g. Stripe without an access token hash
            const redirectPath = consumeLoginReturn();
            if (redirectPath) {
              setTimeout(() => {
                Router.go(redirectPath);
              }, 0);
            }
          }

          // After returning from Stripe, check if GitHub tracker setup is still pending
          if (
            !accessToken &&
            !window.location.pathname.includes('/trackers') &&
            sessionStorage.getItem('oauth_setup_tracker') === 'github'
          ) {
            const token = localStorage.getItem('accessToken');
            if (token) {
              this._autoStartGitHubAppInstall(token);
            }
          }

          // The frame can change the matching leaf. Resolve it before any
          // provisional child guard runs or a child instance is attached.
          if (!localStorage.getItem('accessToken')) return;
          if (!router.getOutlet()?.querySelector('console-shell')) {
            void consoleRouteLoaders['console-shell']().catch(() => undefined);
            // Warm only unambiguous destinations during the identity read.
            const path = context.pathname.replace(/^\/console\/?|\/$/g, '');
            if (
              path &&
              context.route.component !== 'session-case-view' &&
              ![
                'sessions',
                'start',
                'plan',
                'people/roles',
                'settings/roles',
                ...INBOX_PATHS,
              ].includes(path)
            )
              void context.route.load?.().catch(() => undefined);
          }
          const frame = await prepareConsoleFrame();
          if (!frame) {
            // Credentials changed while the first page was still pending.
            return commands.redirect(
              localStorage.getItem('accessToken') ? '/console' : '/login'
            );
          }
          // Keep the requested URL until the shell can verify membership.
          if (!frame.profile) return;
          if (frame.profile.enroll_only)
            return commands.redirect('/enroll-sign-in');
          if (!isNewConsole()) {
            const fallback = classicConsoleTarget(
              context.pathname,
              context.search,
              !!frame.profile &&
                frame.features?.features?.rbac === true &&
                hasAnyPermission(frame.profile.permissions ?? null, [
                  'view_users',
                ])
            );
            if (fallback)
              return commands.redirect(
                fallback +
                  consoleRouteSuffix(
                    context.search,
                    accessToken ? '' : context.hash
                  )
              );
          }
          const resolved = router.match(context.pathname, context.search);
          const directory = directoryAliasTarget(
            context.pathname,
            context.search,
            accessToken ? '' : context.hash
          );
          if (
            directory &&
            resolved &&
            resolved.chain[resolved.chain.length - 1]?.component !==
              'not-found-view'
          )
            return commands.redirect(directory);
          if (resolved && !resolved.chain.includes(context.route)) {
            return commands.redirect(
              context.pathname +
                context.search +
                (accessToken ? '' : context.hash)
            );
          }
        },
        // Today's pages, then each again at its path in the new navigation
        // (prepended, so the local wildcard stays last). One parent, one
        // registry: both frames route through the same children.
        children: [
          ...inboxRoutes(),
          ...withConsoleAliases(consoleChildRoutes()),
        ],
      },
      // Must stay last: Vaadin Router matches in order, so a catch-all above
      // any real route would swallow it.
      { path: '(.*)', component: 'not-found-view' },
    ];
    const table = withLazyRoutes(withWeeklyReportRoutes(routes), {
      ...publicRouteLoaders,
      ...consoleRouteLoaders,
    });
    this.installRoutes(table);
  }

  /**
   * Install the route table, plus the console routes that `/features`
   * capabilities turn on (multi-account, account hierarchy, access rules).
   * Those register only once the capability is known to be present, so a
   * deployment without them never matches, loads or links to them.
   */
  private installRoutes(table: Route[]) {
    const consoleRoute = table.find((route) => route.path === '/console');
    if (!consoleRoute) {
      void router.setRoutes(table);
      return;
    }
    const gate = new CapabilityRouteGate(router, consoleRoute, async () => {
      const capabilities = await loadCapabilities();
      return this.ownsRouterOutlet() ? capabilities : NO_CAPABILITIES;
    });
    this.syncInConsole = () => {
      if (
        this.ownsRouterOutlet() &&
        window.location.pathname.startsWith('/console')
      ) {
        void gate.sync();
      }
    };
    window.addEventListener(LOCATION_CHANGED, this.syncInConsole);
    if (isCapabilityPath(window.location.pathname)) {
      // A deep link to a gated view waits for the answer, so it never flashes
      // the not-found page before its route exists.
      let attempt = 0;
      const install = (): void => {
        if (!this.ownsRouterOutlet()) return;
        const currentAttempt = ++attempt;
        void gate.sync({ render: false }).finally(() => {
          if (
            currentAttempt !== attempt ||
            !this.ownsRouterOutlet() ||
            this.resumeRouteInstallation !== install
          )
            return;
          this.resumeRouteInstallation = undefined;
          void router.setRoutes(table);
        });
      };
      this.resumeRouteInstallation = install;
      install();
      return;
    }
    void router.setRoutes(table);
    this.syncInConsole();
  }

  /**
   * Reuse SSR-slotted static markup on the first load of this exact path.
   * Client-side navigations always build a fresh <static-view>.
   */
  private reuseSsrStaticWrapper(path: string): HTMLElement | undefined {
    const outlet = this.renderRoot.querySelector('main');
    const existingWrapper = outlet?.querySelector<HTMLElement>(
      'static-view-wrapper'
    );
    const ssrRoute = this.getAttribute('data-ssr-route');
    if (existingWrapper && ssrRoute === path && !this.hasNavigated) {
      this.hasNavigated = true;
      return existingWrapper;
    }
    return undefined;
  }

  /**
   * Markdown pages come from BRAND_CONFIG.static_markdown_pages, which the
   * Vite plugin fills from files on disk. EE adds a page by dropping
   * markdown under frontend/content/<brand>/; OSS never registers routes
   * for files it does not ship.
   */
  private contentMarkdownRoutes() {
    let pages: StaticMarkdownPage[] = [];
    try {
      pages = pagesFromRuntimeConfig(getBrandConfig());
    } catch {
      pages = [];
    }
    return pages.map(({ path, src }) => ({
      path,
      action: (
        _context: unknown,
        commands: { component: (name: string) => HTMLElement }
      ) => {
        const existing = this.reuseSsrStaticWrapper(path);
        if (existing) {
          return existing;
        }
        const view = commands.component('static-view') as HTMLElement & {
          src: string;
        };
        view.src = src;
        return view;
      },
    }));
  }

  /**
   * Auto-redirect to GitHub App installation page for new OAuth users.
   * Called after OAuth sign-in (or after Stripe checkout returns).
   */
  private _autoStartGitHubAppInstall(token: string) {
    // Clear the flag to prevent redirect loops
    sessionStorage.removeItem('oauth_setup_tracker');
    sessionStorage.removeItem('oauth_new_user');

    fetch(REST_API_PREFIX + '/auth/github/authorize', {
      headers: { Authorization: `Bearer ${token}` },
    })
      .then((res) => {
        if (!res.ok) throw new Error('GitHub App not configured');
        return res.json();
      })
      .then((data) => {
        if (data.authorization_url) {
          sessionStorage.setItem('github_oauth_state', data.state);
          window.location.href = data.authorization_url;
        }
      })
      .catch((err) => {
        console.error('Failed to start GitHub App install:', err);
        // Fall back — user can add tracker manually from the trackers page
      });
  }

  render() {
    // The banners render empty except for superusers on outdated
    // self-hosted instances (update-banner.ts) or on an Enterprise install
    // whose licence needs attention (licence-banner.ts).
    return html`<update-banner></update-banner>
      <licence-banner></licence-banner>
      <main>
        ${
          /^\/console(?:\/|$)/.test(window.location.pathname)
            ? html`<div
                class="console-start"
                aria-busy="true"
                role="status"
                aria-label="Loading console"
              >
                <logo-component aria-hidden="true"></logo-component>
              </div>`
            : null
        }
      </main> `;
  }

  connectWebSocket() {
    // Connect unified WebSocket manager when app initializes
    // This establishes a single persistent connection that all views can subscribe to
    unifiedWebSocketManager.connect().catch((error) => {
      console.error('Failed to connect unified WebSocket:', error);
    });
  }

  setupEventListeners() {
    // Event listeners can be added here as needed
  }
}
