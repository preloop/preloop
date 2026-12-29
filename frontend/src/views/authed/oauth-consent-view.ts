import { memberName } from '../../utils/member-name';
import { isNewConsole } from '../../utils/console-preferences';
import { REST_API_PREFIX } from '../../api-path';
import { ConsoleStatus } from '../../controllers/console-status';
import {
  LitElement,
  html,
  css,
  nothing,
  unsafeCSS,
  type TemplateResult,
} from 'lit';
import { customElement, state } from 'lit/decorators.js';
import consoleStyles from '../../styles/console-styles.css?inline';
import { Router } from '../../router';
import { DraftPreview, draftStyles } from './settings/draft-preview';
import {
  consoleSessionReady,
  currentConsoleSession,
} from '../../console-session';
import {
  fetchWithAuth,
  getUserProfile,
  getAccountOrganization,
} from '../../api';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';

/** Native URLs have a null origin. Match the exact reviewed scheme and path. */
export function matchesConsentReturn(
  uri: string,
  redirect: string,
  state: string
): boolean {
  const target = new URL(uri);
  const callback = new URL(redirect);
  const web = ['http:', 'https:'].includes(target.protocol);
  if (
    !web &&
    (!/^[a-z][a-z0-9-]*(?:[.][a-z][a-z0-9-]*)+:\/(?!\/)[A-Za-z0-9_/-]+$/.test(
      uri
    ) ||
      redirect.split('?')[0] !== uri ||
      !state)
  )
    return false;
  return (
    callback.protocol === target.protocol &&
    callback.origin === target.origin &&
    callback.host === target.host &&
    callback.pathname === target.pathname &&
    !callback.username &&
    !callback.password &&
    !callback.hash &&
    (!state ||
      (callback.searchParams.getAll('state').length === 1 &&
        callback.searchParams.get('state') === state))
  );
}

@customElement('oauth-consent-view')
export class OAuthConsentView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state() private clientId = '';
  @state() private clientName = '';
  @state() private redirectUri = '';
  @state() private codeChallenge = '';
  @state() private stateParam = '';
  @state() private scopes = '';
  @state() private resource = '';
  @state() private redirectUriProvidedExplicitly = 'true';
  @state() private error = '';
  @state() private manualCode = '';
  @state() private loading = false;
  @state() private signupRequested = false;

  static styles = [
    unsafeCSS(consoleStyles),
    draftStyles,
    css`
      :host {
        display: flex;
        justify-content: center;
        align-items: center;
        min-height: 100%;
        box-sizing: border-box;
        width: 100%;
        padding: 1rem;
      }

      .review {
        text-align: left;
        overflow-wrap: anywhere;
        border-block: 1px solid var(--console-hairline);
        padding-block: var(--sl-spacing-medium);
      }
      .review .fact {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        column-gap: var(--sl-spacing-small);
        margin: 0;
      }
      .fact strong {
        color: var(--sl-color-neutral-900);
      }
      .review p {
        margin-block: var(--sl-spacing-small);
      }
      .container.modern {
        box-sizing: border-box;
        max-width: var(--console-reading-width);
        min-width: 0;
        padding: var(--sl-spacing-large);
        overflow-wrap: anywhere;
        text-align: left;
        margin-block: auto;
      }
      .modern .actions {
        margin-top: var(--sl-spacing-medium);
        flex-direction: row-reverse;
        justify-content: flex-start;
      }
      .modern sl-button {
        width: auto;
      }
      .modern .review {
        padding-block: var(--sl-spacing-small);
      }
      .modern > p {
        margin-block: var(--sl-spacing-small) var(--sl-spacing-medium);
      }
      @media (max-width: 767px) {
        .container.modern {
          padding: var(--sl-spacing-medium);
        }
        .modern sl-button::part(base) {
          min-height: 44px;
        }
      }
      .container {
        display: block;
        background: var(--console-surface);
        border: var(--console-card-border);
        border-radius: var(--console-card-radius);
        padding: 2.5rem;
        width: 100%;
        max-width: 480px;
        box-shadow: var(--console-card-shadow);
        text-align: center;
      }

      .header-icon {
        font-size: 3rem;
        color: var(--sl-color-primary-600);
        margin-bottom: 1rem;
      }

      h1 {
        font-size: var(--console-text-h1, 26px);
        margin: 0 0 0.5rem 0;
        color: var(--sl-color-neutral-900);
      }

      p {
        color: var(--console-meta-color);
        line-height: var(--sl-line-height-normal);
        margin-bottom: 1.5rem;
        font-size: var(--console-text-body, 14px);
      }

      .actions {
        display: flex;
        flex-direction: column;
        gap: 1rem;
        margin-top: 2rem;
      }

      sl-button {
        width: 100%;
      }

      .manual-code-box {
        margin: 1.5rem 0;
        padding: 1rem 0;
        font-family: var(--sl-font-mono);
        font-size: var(--console-stat-value, 22px);
        font-weight: 600;
        user-select: all;
        color: var(--sl-color-neutral-900);
        word-break: break-all;
      }

      .error-box {
        background: var(--sl-color-danger-50);
        border: 1px solid var(--sl-color-danger-200);
        color: var(--sl-color-danger-700);
        padding: 1rem;
        border-radius: var(--sl-border-radius-medium);
        margin-bottom: 1.5rem;
        text-align: left;
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    const urlParams = new URLSearchParams(window.location.search);
    this.clientId = urlParams.get('client_id') || 'cli';
    this.clientName = urlParams.get('client_name') || 'Preloop CLI';
    this.redirectUri = urlParams.get('redirect_uri') || '';
    this.codeChallenge = urlParams.get('code_challenge') || '';
    this.stateParam = urlParams.get('state') || '';
    this.scopes = urlParams.get('scopes') || '';
    this.resource = urlParams.get('resource') || '';
    this.redirectUriProvidedExplicitly =
      urlParams.get('redirect_uri_provided_explicitly') || 'true';
    this.signupRequested = urlParams.get('signup') === '1';

    // If the user is not authenticated, route them to the right entry point
    // (sign-up if the CLI requested signup, otherwise sign-in) and remember
    // this URL so they end up back on the consent page once they're logged
    // in. Without this the user lands on a "Authorize" button they can't use
    // and there is no obvious path forward for new users.
    if (typeof window !== 'undefined' && !localStorage.getItem('accessToken')) {
      try {
        localStorage.setItem(
          'loginRedirect',
          window.location.pathname +
            window.location.search +
            window.location.hash
        );
      } catch (e) {
        // Ignore localStorage failures - worst case the user has to navigate back manually.
      }
      const target = this.signupRequested ? '/register' : '/login';
      Router.go(target);
    } else {
      void this.preview();
    }
  }

  @state() private review = '';
  @state() private identity = '';
  @state() private account = '';
  private release?: () => void;
  private generation = 0;
  private expiry?: number;
  /** The CLI gets the person's own access: there is no limit to preview. */
  private get isCli(): boolean {
    return this.clientId === 'cli';
  }
  private readonly examples = new DraftPreview(
    this,
    () =>
      this.review &&
      !this.isCli &&
      isNewConsole() &&
      currentConsoleSession()?.enabled
        ? {
            path: '/auth/oauth-consent/preview',
            body: { request: this.payload() },
            review: this.review,
            revision: this.generation,
          }
        : null,
    () => {
      this.review = '';
      this.error = 'This request changed or expired. Review it again.';
    }
  );

  disconnectedCallback(): void {
    ++this.generation;
    window.clearTimeout(this.expiry);
    this.release?.();
    this.review = this.manualCode = this.identity = this.account = '';
    super.disconnectedCallback();
  }

  private payload(): Record<string, string> {
    return {
      client_id: this.clientId,
      redirect_uri: this.redirectUri,
      code_challenge: this.codeChallenge,
      state: this.stateParam,
      scopes: this.scopes,
      resource: this.resource,
      redirect_uri_provided_explicitly: this.redirectUriProvidedExplicitly,
    };
  }

  private async preview(): Promise<void> {
    const generation = ++this.generation;
    const session = await consoleSessionReady();
    if (!session?.enabled || generation !== this.generation) return;
    this.release?.();
    this.release = session.cache.onDispose(() => {
      ++this.generation;
      this.review = this.manualCode = this.identity = this.account = '';
      this.loading = false;
      this.error = 'This sign-in changed. Start again in the app.';
    });
    this.review = '';
    this.loading = true;
    this.error = '';
    try {
      const [response, person, account] = await Promise.all([
        fetchWithAuth(REST_API_PREFIX + '/auth/oauth-consent/review', {
          method: 'POST',
          cache: 'no-store',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(this.payload()),
        }),
        getUserProfile(),
        getAccountOrganization().catch(() => null),
      ]);
      if (!response.ok) throw Error();
      const data = await response.json();
      if (generation !== this.generation) return;
      if (
        person.account_id !== session.cache.scope.account ||
        person.id !== session.cache.scope.effectivePerson ||
        (account && account.id !== person.account_id) ||
        !data.handle ||
        !data.client_name
      )
        throw Error();
      this.clientName = data.client_name;
      this.review = data.handle;
      window.clearTimeout(this.expiry);
      this.expiry = window.setTimeout(() => {
        if (generation !== this.generation || !this.review || this.loading)
          return;
        this.review = '';
        this.error = 'This request expired. Review it again.';
      }, 300_000);
      this.identity = memberName(person);
      this.account = account?.organization_name || person.account_id;
    } catch {
      if (generation === this.generation)
        this.error = 'Cannot verify this request. Start again in the app.';
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }

  private async handleAuthorize(): Promise<void> {
    return this.decide(false);
  }

  private async decide(decline: boolean): Promise<void> {
    if (
      this.loading ||
      (isNewConsole() &&
        (!this.review ||
          !currentConsoleSession()?.enabled ||
          (!decline && !this.isCli && !this.examples.ready)))
    )
      return;
    const generation = this.generation;
    this.error = '';
    this.loading = true;

    try {
      const response = await fetchWithAuth(
        REST_API_PREFIX +
          '/auth/oauth-consent' +
          (isNewConsole() ? '/allow' : ''),
        {
          method: 'POST',
          cache: 'no-store',
          headers: {
            'Content-Type': 'application/json',
            ...(isNewConsole()
              ? {
                  'X-Console-Review': this.review,
                  'X-Console-Decision': decline ? 'decline' : 'allow',
                }
              : {}),
          },
          body: JSON.stringify(this.payload()),
        }
      );

      if (generation !== this.generation) return;
      if (!response.ok) {
        if (isNewConsole()) {
          this.review = '';
          throw Error('Review the request again.');
        }
        let errorMessage = 'Failed to authorize client.';
        try {
          const errorData = await response.json();
          if (errorData.detail) {
            errorMessage =
              typeof errorData.detail === 'string'
                ? errorData.detail
                : JSON.stringify(errorData.detail);
          }
        } catch (e) {}
        throw new Error(errorMessage);
      }

      const resp = await response.json();

      if (generation !== this.generation) return;
      if (isNewConsole()) {
        this.review = '';
        if (decline && resp.action === 'cancelled') {
          Router.go('/console');
          return;
        }
        if (decline && resp.action !== 'redirect')
          throw Error('Invalid callback.');
        if (
          resp.action === 'manual' &&
          (this.clientId !== 'cli' ||
            this.redirectUri !== 'urn:ietf:wg:oauth:2.0:oob')
        )
          throw Error('Invalid callback.');
        if (
          resp.action === 'redirect' &&
          !matchesConsentReturn(
            this.redirectUri,
            resp.redirect_url,
            this.stateParam
          )
        )
          throw Error('Invalid callback.');
      }
      if (resp.action === 'manual') {
        this.manualCode = resp.code;
      } else if (resp.action === 'redirect' && resp.redirect_url) {
        window.location.href = resp.redirect_url;
      }
    } catch (e: any) {
      if (generation === this.generation)
        this.error = isNewConsole()
          ? 'Could not confirm access. Check the request in your app.'
          : e.message || 'Failed to authorize client.';
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }

  private handleCancel(): void {
    if (isNewConsole() && this.review) {
      void this.decide(true);
      return;
    }
    Router.go('/console');
  }

  /** Who the CLI will be, what that means and what comes next. */
  private renderCli(): TemplateResult {
    const manual = this.redirectUri === 'urn:ietf:wg:oauth:2.0:oob';
    return html`<p>
        The CLI ${manual ? 'in your terminal' : 'on this computer'} will act as
        <strong>${this.identity}</strong> in <strong>${this.account}</strong>,
        with the same access you have. You can sign it out in Settings, under
        Security.
      </p>
      <p>
        Continue only if you just started this sign-in in your terminal.
        ${manual ? 'Next, you get a one-time code to paste there.' : nothing}
      </p>`;
  }

  render(): TemplateResult {
    const isCli = this.isCli;
    if (this.manualCode) {
      return html`
        <div class="container">
          <sl-icon
            name="check-circle"
            class="header-icon"
            style="color: var(--sl-color-success-600);"
          ></sl-icon>
          <h1>
            ${isCli ? 'Finish login in your terminal' : 'Finish authorization in your application'}
          </h1>
          <p>
            Browser approval is complete. Your ${isCli ? 'CLI' : 'application'}
            is still waiting for this code.
          </p>
          ${
            isCli
              ? html`<p>
                  Copy the one-time code, then paste it at
                  <strong>Authorization code:</strong> in the terminal that is
                  waiting for it.
                </p>`
              : html`<p>
                  Copy the one-time code and paste it into the application that
                  requested access.
                </p>`
          }
          <div class="manual-code-box" aria-label="One-time authorization code">
            ${this.manualCode}
          </div>
          <sl-copy-button
            .value=${this.manualCode}
            copy-label="Copy authorization code"
            success-label="Code copied"
            error-label="Select and copy the code above"
            ><span slot="copy-icon">Copy authorization code</span
            ><span slot="success-icon">Copied</span
            ><span slot="error-icon"
              >Select the code to copy</span
            ></sl-copy-button
          >
          <p>
            Finish this step before closing this tab. The code expires 5 minutes
            after approval and can be used only once.
          </p>
          ${
            isCli
              ? html`<p>
                  Wait for <strong>Successfully authenticated!</strong> in your
                  terminal. Then you can close this tab.
                </p>`
              : html`<p>
                  Close this tab after your application confirms authorization.
                </p>`
          }
        </div>
      `;
    }

    if (isNewConsole()) {
      const title = isCli ? 'Sign in to the Preloop CLI?' : 'Review access';
      return html` <div
        class="container modern"
        role="region"
        aria-label=${title}
      >
        <h1>${title}</h1>
        ${
          this.review && isCli
            ? this.renderCli()
            : this.review
              ? html` <p>
                    <strong>${this.clientName}</strong> wants to act as
                    ${this.identity} in ${this.account.replace(/\.$/, '')}.
                  </p>
                  <div class="review">
                    <p class="fact">
                      <strong>Verified callback</strong>
                      ${this.redirectUri === 'urn:ietf:wg:oauth:2.0:oob' ? 'Manual return to the CLI' : new URL(this.redirectUri).origin === 'null' ? this.redirectUri : new URL(this.redirectUri).origin}
                    </p>
                    <p class="fact">
                      <strong>Requested scope</strong>
                      ${this.scopes.trim() || 'No scope specified'}
                    </p>
                    <p>
                      OAuth scopes describe the request. Your permissions, the
                      app’s tool set and current rules limit calls.
                    </p>
                  </div>
                  ${this.examples.render()}`
              : this.loading
                ? html`<div aria-busy="true">
                    <sl-skeleton></sl-skeleton><sl-skeleton></sl-skeleton>
                  </div>`
                : nothing
        }
        ${
          this.error
            ? html`<p role="alert">${this.error}</p>
                <sl-button @click=${this.preview}>Retry</sl-button>`
            : nothing
        }
        <div class="actions">
          <sl-button
            variant="primary"
            ?loading=${this.loading}
            ?disabled=${!this.review || this.loading || (!isCli && !this.examples.ready)}
            @click=${this.handleAuthorize}
            >${isCli ? 'Sign in' : 'Allow'}</sl-button
          >
          <sl-button @click=${this.handleCancel} ?disabled=${this.loading}
            >Cancel</sl-button
          >
        </div>
      </div>`;
    }
    return html`
      <div class="container">
        <sl-icon name="shield-lock" class="header-icon"></sl-icon>
        <h1>
          ${this.clientId === 'cli' ? 'Authorize CLI login' : 'Authorize access?'}
        </h1>
        <p>
          <strong>${this.clientName}</strong> wants to connect to your Preloop
          account.
        </p>

        ${
          this.error
            ? html`<div class="error-box">
                <sl-icon
                  name="exclamation-triangle"
                  style="margin-right: 0.5rem;"
                ></sl-icon>
                ${this.error}
              </div>`
            : nothing
        }

        <sl-divider></sl-divider>
        <p
          style="text-align: left; font-size: var(--sl-font-size-small); margin: 1rem 0;"
        >
          This will allow ${this.clientName} to perform operations on your
          behalf, governed by your workspace rules.
        </p>

        ${
          this.clientId === 'cli'
            ? html`<p>
                Only approve if you just started a sign-in from the Preloop CLI
                or its installer.
                ${
                  this.redirectUri === 'urn:ietf:wg:oauth:2.0:oob'
                    ? html`Next, copy the one-time code shown here and paste it
                      into your waiting terminal.`
                    : html`After approval, login will finish automatically in
                      your waiting terminal.`
                }
                The CLI will say
                <strong>Successfully authenticated!</strong> when login is
                complete.
              </p>`
            : nothing
        }
        <div class="actions">
          <sl-button
            variant="primary"
            size="large"
            ?loading=${this.loading}
            @click=${this.handleAuthorize}
          >
            ${this.clientId === 'cli' ? 'Authorize CLI' : 'Authorize Application'}
          </sl-button>
          <sl-button
            variant="default"
            size="large"
            ?disabled=${this.loading}
            @click=${this.handleCancel}
          >
            Cancel
          </sl-button>
        </div>
      </div>
    `;
  }
}
