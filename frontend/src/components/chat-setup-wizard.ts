import { REST_API_PREFIX } from '../api-path';
import { LitElement, css, html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import { fetchWithAuth } from '../api';
import type { ChatProvider } from '../services/chat-api';

interface SetupDraft {
  id: string;
  name: string;
  provider: ChatProvider;
  bot_username?: string;
  expires_at: string;
  callback_url: string;
  workspaces: { id: string; name: string }[];
  install_url?: string;
  callback_conflict?: boolean;
  signing_secret_required: boolean;
  manifest?: object;
  manifest_yaml?: string;
}

class SlackReplacementRequired extends Error {
  constructor(
    message: string,
    readonly connectionId: string,
    readonly sameWorkspace: boolean
  ) {
    super(message);
  }
}

@customElement('chat-setup-wizard')
export class ChatSetupWizard extends LitElement {
  @state() provider: ChatProvider | '' = '';
  @state() private draft?: SetupDraft;
  @state() private manual?: SetupDraft;
  @state() private workspaceId = '';
  @state() private slackAppName = 'Preloop';
  @state() private slackAppId = '';
  @state() private token = '';
  @state() private secret = '';
  @state() private origin = '';
  @state() private teamHint = '';
  @state() private teamsAppId = '';
  @state() private teamsTenantId = '';
  @state() private teamsDeveloperUrl = '';
  @state() private teamsPrivacyUrl = '';
  @state() private teamsTermsUrl = '';
  @state() private workspace = '';
  @state() private name = '';
  @state() private busy = false;
  @state() private error = '';
  @state() private replaceCallback = false;
  @state() private slackReplacement?: SlackReplacementRequired;
  @state() private oauth = false;
  @state() private authorizeUrl = '';
  private generation = 0;

  connectedCallback(): void {
    super.connectedCallback();
    const generation = this.generation;
    void this.request('/options')
      .then((result) => {
        if (this.isConnected && this.generation === generation)
          this.oauth = result.slack_oauth === true;
      })
      .catch(() => {});
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.generation++;
    this.token = this.secret = '';
    this.draft = undefined;
  }

  private async request(path: string, body?: unknown, method = 'POST') {
    const response = await fetchWithAuth(
      `${REST_API_PREFIX}/chat/setup${path}`,
      {
        method: body === undefined && method === 'POST' ? 'GET' : method,
        cache: 'no-store',
        ...(body === undefined
          ? {}
          : {
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(body),
            }),
      }
    );
    const data = await response.json();
    if (
      response.status === 409 &&
      typeof data.detail?.connection_id === 'string' &&
      typeof data.detail?.message === 'string'
    ) {
      throw new SlackReplacementRequired(
        data.detail.message,
        data.detail.connection_id,
        data.detail.same_workspace === true
      );
    }
    if (!response.ok)
      throw new Error(
        typeof data.detail === 'string'
          ? data.detail
          : 'Unable to complete setup.'
      );
    return data;
  }

  private async act(action: () => Promise<void>) {
    if (this.busy) return;
    this.busy = true;
    this.error = '';
    try {
      await action();
    } catch (error) {
      if (this.isConnected && error instanceof SlackReplacementRequired)
        this.slackReplacement = error;
      else if (this.isConnected)
        this.error = error instanceof Error ? error.message : 'Setup failed.';
    } finally {
      if (this.isConnected) this.busy = false;
    }
  }

  private setDraft(draft: SetupDraft) {
    if (!this.isConnected) return;
    this.draft = draft;
    this.workspace =
      draft.workspaces.length === 1 ? draft.workspaces[0].id : '';
    this.name = draft.name;
  }

  private discover = (event: Event) => {
    event.preventDefault();
    const provider = this.provider;
    if (
      !provider ||
      this.busy ||
      ![...this.renderRoot.querySelectorAll('sl-input')].every((input) =>
        input.reportValidity()
      )
    )
      return;
    void this.act(async () => {
      const draft = await this.request('', {
        provider,
        ...(this.provider === 'slack' && this.manual
          ? {
              slack_draft_id: this.manual.id,
              slack_workspace_id: this.workspaceId.trim(),
              slack_app_id: this.slackAppId.trim(),
            }
          : {}),
        bot_token: this.token,
        verification_secret: this.secret,
        base_url: this.origin,
        team_hint: this.teamHint,
        ...(this.provider === 'teams'
          ? {
              teams_app_id: this.teamsAppId,
              teams_app_tenant_id: this.teamsTenantId,
              teams_developer_url: this.teamsDeveloperUrl,
              teams_privacy_url: this.teamsPrivacyUrl,
              teams_terms_url: this.teamsTermsUrl,
            }
          : {}),
      });
      this.token = this.secret = '';
      this.setDraft(draft);
    });
  };

  private downloadTeams = () =>
    void this.act(async () => {
      if (!this.draft) return;
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/chat/setup/${this.draft.id}/teams-package`,
        { cache: 'no-store' }
      );
      if (!response.ok)
        throw new Error(
          'Unable to download Teams package. Refresh setup and try again.'
        );
      const url = URL.createObjectURL(await response.blob());
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = 'preloop-teams.zip';
      anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });

  private refresh = () =>
    void this.act(async () => {
      this.slackReplacement = undefined;
      if (this.draft)
        this.setDraft(await this.request(`/${this.draft.id}/refresh`, {}));
    });

  private finish = (replaceSlackConnectionId?: string) =>
    void this.act(async () => {
      if (!this.draft) return;
      this.slackReplacement = undefined;
      if (this.draft.signing_secret_required) {
        if (!this.secret.trim())
          throw new Error('Enter the Slack Signing Secret.');
        this.setDraft(
          await this.request(
            `/${this.draft.id}/signing-secret`,
            { verification_secret: this.secret },
            'PUT'
          )
        );
        this.secret = '';
      }
      const connection = await this.request(`/${this.draft!.id}/finish`, {
        workspace_id: this.workspace,
        name: this.name,
        replace_callback: this.replaceCallback,
        replace_slack_connection_id: replaceSlackConnectionId,
      });
      if (this.isConnected)
        window.dispatchEvent(new Event('preloop-support-conversion'));
      if (this.isConnected)
        this.dispatchEvent(
          new CustomEvent('chat-connection-created', {
            detail: {
              ...connection,
              replaced_connection_id: replaceSlackConnectionId,
            },
            bubbles: true,
            composed: true,
          })
        );
    });

  render() {
    const draft = this.draft;
    return html`<section aria-label="Connect a chat service">
      <h2>Connect a chat service</h2>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      ${this.busy ? html`<p role="status">Checking provider…</p>` : nothing}
      ${
        draft
          ? html`
              <h3>2. Confirm ${draft.name}</h3>
              <p>
                Credentials verified. Finish installation, then link your own
                Preloop account. Worker readiness appears after saving.
              </p>
              ${
                draft.workspaces.length
                  ? html`<sl-select
                      label=${this.provider === 'mattermost' ? 'Team' : this.provider === 'discord' ? 'Server' : this.provider === 'teams' ? 'Directory (tenant)' : 'Workspace'}
                      .value=${this.workspace}
                      @sl-change=${(event: Event) => {
                        this.workspace = (
                          event.target as HTMLSelectElement
                        ).value;
                        this.slackReplacement = undefined;
                      }}
                    >
                      ${draft.workspaces.map((workspace) => html`<sl-option value=${workspace.id}>${workspace.name}</sl-option>`)}
                    </sl-select>`
                  : this.provider === 'mattermost'
                    ? html`<div role="status">
                        <p>
                          This
                          bot${draft.bot_username ? html` (<strong>@${draft.bot_username}</strong>)` : nothing}
                          is not a member of any team. Add it to the team whose
                          members should use Preloop:
                        </p>
                        <ol>
                          <li>
                            In Mattermost, open that team's menu →
                            <strong>Invite People</strong> →
                            <strong>Invite Member</strong>.
                          </li>
                          <li>
                            Find the bot in
                            <strong>Add or Invite People</strong>, then select
                            <strong>Invite Members</strong>.
                          </li>
                        </ol>
                        <p>
                          If invitations are restricted, ask a Mattermost
                          administrator to open
                          <strong
                            >System Console → User Management → Teams</strong
                          >, select the team, then
                          <strong>Members → Add Members</strong>, select the
                          bot, and <strong>Add → Save</strong>.
                        </p>
                        <p>
                          Return here and select
                          <strong>Refresh installation</strong>. Your encrypted
                          setup is kept for 30 minutes from discovery; you do
                          not need to enter the token again. Finish becomes
                          available after a team is found and selected.
                        </p>
                        <a
                          href="https://docs.mattermost.com/developers/integrate/reference/bot-accounts/"
                          target="_blank"
                          rel="noopener noreferrer"
                          >Mattermost bot invitation instructions</a
                        >
                      </div>`
                    : html`<p role="status">
                        ${this.provider === 'slack' ? 'Complete Slack authorization, then refresh.' : 'Install the bot in your server, then refresh.'}
                      </p>`
              }
              ${
                this.provider === 'teams'
                  ? html`
                      <p>
                        Set this callback as the Azure Bot messaging endpoint
                        and enable the Microsoft Teams channel. Finish here to
                        activate the endpoint.
                      </p>
                      <sl-button
                        ?disabled=${this.busy}
                        @click=${this.downloadTeams}
                        >Download Teams app package</sl-button
                      >
                      <p>
                        A Teams administrator must upload and allow the app.
                        Policy changes can take a few hours. Then open the app
                        in Teams and link your account. Personal chat only.
                      </p>
                    `
                  : nothing
              }
              ${this.authorizeUrl && !draft.workspaces.length ? html`<a href=${this.authorizeUrl} target="_blank" rel="noopener noreferrer">Continue to Slack</a>` : nothing}
              ${draft.install_url ? html`<a href=${draft.install_url} target="_blank" rel="noopener noreferrer">Install in Discord</a>` : nothing}
              ${this.provider !== 'mattermost' ? html`<p>Callback URL: <code>${draft.callback_url}</code><sl-copy-button value=${draft.callback_url} copy-label="Copy callback URL"></sl-copy-button></p>` : html`<p>Send the bot a direct message. No slash command or command token is needed.</p>`}
              ${
                draft.manifest && draft.signing_secret_required
                  ? html`<p>
                        Slack uses direct messages and app mentions; no slash
                        command is needed.
                      </p>
                      <details>
                        <summary>Own Slack app manifest</summary>
                        <pre>${JSON.stringify(draft.manifest, null, 2)}</pre>
                        <sl-copy-button
                          value=${JSON.stringify(draft.manifest, null, 2)}
                          copy-label="Copy Slack manifest"
                        ></sl-copy-button>
                      </details>
                      <p>
                        <a
                          href="https://api.slack.com/apps"
                          target="_blank"
                          rel="noopener noreferrer"
                          >Open Slack app settings</a
                        >. Install the app to your workspace, enable Events with
                        this callback and enable the Messages tab. Basic
                        Information → App Credentials contains the Signing
                        Secret; your bot token cannot reveal it.
                      </p>
                      ${draft.signing_secret_required ? html`<sl-input label="Signing Secret" type="password" autocomplete="new-password" .value=${this.secret} @sl-input=${(event: Event) => (this.secret = (event.target as HTMLInputElement).value)}></sl-input>` : nothing}`
                  : nothing
              }
              ${
                draft.callback_conflict
                  ? html`<p role="alert">
                        This Discord app already has a different interactions
                        callback. Replacing it affects its existing integration.
                      </p>
                      <label
                        ><input
                          type="checkbox"
                          .checked=${this.replaceCallback}
                          @change=${(event: Event) => (this.replaceCallback = (event.target as HTMLInputElement).checked)}
                        />Replace the existing callback</label
                      >`
                  : nothing
              }
              <details>
                <summary>Advanced settings</summary>
                <sl-input
                  label="Connection name"
                  .value=${this.name}
                  @sl-input=${(event: Event) => (this.name = (event.target as HTMLInputElement).value)}
                ></sl-input>
              </details>
              <sl-button ?disabled=${this.busy} @click=${this.refresh}
                >Refresh installation</sl-button
              >
              ${
                this.slackReplacement
                  ? html`
                      <p role="alert">${this.slackReplacement.message}</p>
                      <p>
                        Replacing it moves saved Slack approval routes to the
                        new connection. Members will need to link their accounts
                        to the new app.
                        ${this.slackReplacement.sameWorkspace ? '' : 'Choose new Slack channels in the affected routes after switching workspaces.'}
                      </p>
                      <sl-button
                        variant="primary"
                        ?disabled=${this.busy}
                        @click=${() =>
                          this.finish(this.slackReplacement?.connectionId)}
                        >Replace the existing connection</sl-button
                      >
                    `
                  : html`<sl-button
                      variant="primary"
                      ?disabled=${this.busy || !this.workspace || (!!draft.callback_conflict && !this.replaceCallback)}
                      @click=${() => this.finish()}
                      >Finish${this.provider === 'discord' ? ' and install /preloop' : ''}</sl-button
                    >`
              }
            `
          : html`<form @submit=${this.discover}>
              <h3>1. Choose and connect</h3>
              <sl-select
                label="Service"
                data-agent-field="provider"
                placeholder="Choose a service"
                ?disabled=${this.busy}
                .value=${this.provider}
                @sl-change=${(event: Event) => {
                  this.provider = (event.target as HTMLSelectElement)
                    .value as ChatProvider;
                  this.token = this.secret = this.origin = this.teamHint = '';
                  this.manual = undefined;
                  this.workspaceId = this.slackAppId = '';
                }}
              >
                <sl-option value="mattermost">Mattermost</sl-option
                ><sl-option value="slack">Slack</sl-option
                ><sl-option value="discord">Discord</sl-option
                ><sl-option value="teams">Microsoft Teams</sl-option>
              </sl-select>
              ${
                this.provider === 'slack' && this.oauth
                  ? html`<sl-button
                      @click=${() =>
                        void this.act(async () => {
                          const result = await this.request('/slack/oauth', {});
                          this.draft = {
                            id: result.id,
                            provider: 'slack',
                            name: 'Slack authorization',
                            expires_at: '',
                            callback_url: '',
                            workspaces: [],
                            signing_secret_required: false,
                          };
                          this.authorizeUrl = result.authorization_url;
                          window.open(
                            result.authorization_url,
                            '_blank',
                            'noopener,noreferrer'
                          );
                        })}
                      >Add to Slack</sl-button
                    >`
                  : nothing
              }
              ${
                this.provider === 'teams'
                  ? html`
                      <p>
                        Register your own single-tenant Entra app and Azure Bot
                        resource. A Teams administrator must allow the app for
                        your users.
                      </p>
                      <sl-input
                        label="Application (client) ID"
                        required
                        .value=${this.teamsAppId}
                        @sl-input=${(event: Event) => (this.teamsAppId = (event.target as HTMLInputElement).value)}
                      ></sl-input>
                      <sl-input
                        label="Directory (tenant) ID"
                        required
                        .value=${this.teamsTenantId}
                        @sl-input=${(event: Event) => (this.teamsTenantId = (event.target as HTMLInputElement).value)}
                      ></sl-input>
                      <details>
                        <summary>Advanced manifest URLs</summary>
                        <p>
                          Blank URLs default to this installation's own public
                          origin. Set pages appropriate for your installation
                          before downloading the package.
                        </p>
                        <sl-input
                          label="Developer website URL"
                          type="url"
                          .value=${this.teamsDeveloperUrl}
                          @sl-input=${(event: Event) => (this.teamsDeveloperUrl = (event.target as HTMLInputElement).value)}
                        ></sl-input>
                        <sl-input
                          label="Privacy URL"
                          type="url"
                          .value=${this.teamsPrivacyUrl}
                          @sl-input=${(event: Event) => (this.teamsPrivacyUrl = (event.target as HTMLInputElement).value)}
                        ></sl-input>
                        <sl-input
                          label="Terms of use URL"
                          type="url"
                          .value=${this.teamsTermsUrl}
                          @sl-input=${(event: Event) => (this.teamsTermsUrl = (event.target as HTMLInputElement).value)}
                        ></sl-input>
                      </details>
                    `
                  : nothing
              }
              ${this.provider === 'mattermost' ? html`<sl-input label="Mattermost address" type="url" required placeholder="https://chat.example.com" .value=${this.origin} @sl-input=${(event: Event) => (this.origin = (event.target as HTMLInputElement).value)}></sl-input>` : nothing}
              ${
                this.provider === 'slack'
                  ? html`
                      ${
                        this.manual
                          ? html`
                              <ol>
                                <li>
                                  Open
                                  <a
                                    href=${`https://api.slack.com/apps?new_app=1&manifest_yaml=${encodeURIComponent(this.manual.manifest_yaml || '')}`}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    >Create a Slack app from a manifest</a
                                  >, select your workspace and review the
                                  prefilled YAML.
                                  <details open>
                                    <summary>Slack app manifest</summary>
                                    <pre>${this.manual.manifest_yaml}</pre>
                                    <sl-copy-button
                                      value=${this.manual.manifest_yaml}
                                      copy-label="Copy manifest YAML"
                                    ></sl-copy-button>
                                  </details>
                                </li>
                                <li>
                                  Choose <strong>Create and Install</strong>. If
                                  Slack creates the app without installing it,
                                  open
                                  <strong
                                    >OAuth &amp; Permissions → Install to
                                    &lt;workspace&gt;</strong
                                  >
                                  and select <strong>Allow</strong>. Copy the
                                  Bot User OAuth Token from that page.
                                </li>
                                <li>
                                  Copy the Signing Secret from
                                  <strong
                                    >Basic Information → App Credentials</strong
                                  >. Open Slack in a browser and copy the
                                  workspace ID after <code>/client/</code> (for
                                  example, <code>TEXAMPLE</code>). To add an
                                  icon, open Basic Information → Display
                                  Information → App icon.
                                </li>
                              </ol>
                              <sl-input
                                label="Workspace ID"
                                required
                                .value=${this.workspaceId}
                                @sl-input=${(e: Event) => (this.workspaceId = (e.target as HTMLInputElement).value)}
                              ></sl-input>
                              <sl-input
                                label="Slack app ID"
                                help-text="Optional. Find the App ID under Basic Information → App Credentials."
                                maxlength="32"
                                pattern="A[A-Z0-9]{2,31}"
                                .value=${this.slackAppId}
                                @sl-input=${(e: Event) => (this.slackAppId = (e.target as HTMLInputElement).value)}
                              ></sl-input>
                            `
                          : html`<p>
                                Slack needs public HTTPS access to this instance
                                for buttons and chat.
                              </p>
                              <sl-input
                                label="Slack app name"
                                maxlength="35"
                                .value=${this.slackAppName}
                                @sl-input=${(e: Event) => (this.slackAppName = (e.target as HTMLInputElement).value)}
                              ></sl-input>
                              <sl-button
                                ?disabled=${this.busy}
                                @click=${() =>
                                  this.act(async () => {
                                    this.manual = await this.request(
                                      '/slack/manifest',
                                      { app_name: this.slackAppName }
                                    );
                                  })}
                                >Set up with an app manifest</sl-button
                              >`
                      }
                    `
                  : nothing
              }
              ${
                this.provider && (this.provider !== 'slack' || this.manual)
                  ? html`
                      <sl-input
                        label=${this.provider === 'slack' ? 'Bot User OAuth Token' : this.provider === 'teams' ? 'Client secret' : this.provider === 'mattermost' ? 'Bot access token' : 'Bot token'}
                        type="password"
                        autocomplete="new-password"
                        required
                        help-text=${this.provider === 'teams' ? 'Use the client secret value from your single-tenant Entra app registration.' : this.provider === 'mattermost' ? 'Paste the token secret, not the Token ID. Use a bot account, not a system-admin token.' : 'Use the bot token from your provider developer console. Identity and workspace are discovered automatically.'}
                        .value=${this.token}
                        @sl-input=${(event: Event) => (this.token = (event.target as HTMLInputElement).value)}
                      ></sl-input>
                      ${this.provider === 'slack' ? html`<sl-input label="Signing Secret" required type="password" autocomplete="new-password" .value=${this.secret} @sl-input=${(event: Event) => (this.secret = (event.target as HTMLInputElement).value)}></sl-input>` : nothing}
                    `
                  : nothing
              }
              ${
                this.provider === 'mattermost'
                  ? html`<details>
                      <summary>Advanced team lookup</summary>
                      <sl-input
                        label="Team name or normal team URL"
                        help-text="Optional. Invite and channel links cannot identify a team."
                        .value=${this.teamHint}
                        @sl-input=${(event: Event) => (this.teamHint = (event.target as HTMLInputElement).value)}
                      ></sl-input>
                    </details>`
                  : nothing
              }
              ${
                this.provider
                  ? html`<p>
                      <a
                        href=${this.provider === 'slack' ? 'https://docs.preloop.ai/guide/approvals/slack/' : `https://docs.preloop.ai/chat-connections/#${this.provider}-setup`}
                        target="_blank"
                        rel="noopener noreferrer"
                        >Provider setup guide</a
                      >
                    </p>`
                  : nothing
              }
              ${
                this.provider !== 'slack' || this.manual
                  ? html`<sl-button
                      type="submit"
                      variant="primary"
                      ?loading=${this.busy}
                      ?disabled=${!this.provider}
                      >${!this.provider ? 'Save' : this.provider === 'teams' ? 'Verify Teams credentials' : 'Discover bot and workspace'}</sl-button
                    >`
                  : nothing
              }
            </form>`
      }
      <sl-button
        ?disabled=${this.busy}
        @click=${() => this.dispatchEvent(new CustomEvent('chat-setup-cancel', { bubbles: true, composed: true }))}
        >Cancel</sl-button
      >
    </section>`;
  }

  static styles = css`
    :host {
      display: block;
    }
    section {
      border: 1px solid var(--sl-color-neutral-200);
      border-radius: 8px;
      padding: 1.5rem;
      margin-top: 1rem;
    }
    sl-input,
    sl-select {
      display: block;
      margin: 1rem 0;
    }
    sl-button {
      margin: 0.5rem 0.5rem 0.5rem 0;
    }
    code,
    pre {
      overflow-wrap: anywhere;
      white-space: pre-wrap;
    }
    pre {
      max-height: 12rem;
      overflow: auto;
    }
    a {
      color: var(--sl-color-primary-600);
    }
    [role='alert'] {
      color: var(--sl-color-danger-700);
    }
  `;
}
