import { css, html, LitElement, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { request } from './tool-directory';
import { confirmDialog } from './confirm-dialog';
import '@shoelace-style/shoelace/dist/components/radio/radio.js';
import '@shoelace-style/shoelace/dist/components/radio-group/radio-group.js';

export function audienceChoice(
  onlyMe: boolean,
  change: (mine: boolean) => void
) {
  return html`<sl-radio-group
      label="Who can use this server"
      name="audience"
      .value=${onlyMe ? 'mine' : 'team'}
      @sl-change=${(event: Event) => change((event.target as HTMLInputElement).value === 'mine')}
    >
      <sl-radio style="display:block;padding:0.4rem 0" value="team"
        >Everyone in the account</sl-radio
      >
      <sl-radio style="display:block;padding:0.2rem 0" value="mine"
        >Only me</sl-radio
      >
    </sl-radio-group>
    <p style="font-size:0.875rem;line-height:1.45;margin:0.5rem 0 1rem">
      ${
        onlyMe
          ? 'You can use these tools, and so can agents that only you use and that you onboarded while signed in. An agent’s page says when it cannot. Account rules and audit still apply. Owners and admins can see the name, host, owner and last use, and remove the server. They cannot use your credentials.'
          : 'Members and their agents can use these tools under account rules. Choose “Each member signs in” if everyone needs their own credentials.'
      }
    </p>`;
}

interface Row {
  id: string;
  name: string;
  owned: boolean;
  only_me: boolean;
  hidden: boolean;
}
interface Overview {
  enabled: boolean;
  servers: {
    id: string;
    name: string;
    owner: string;
    host: string;
    last_use?: string;
  }[];
}
interface Review {
  revision: string;
  only_me: boolean;
  connection_mode: string;
  rules: string[];
  sets: string[];
  flows: string[];
  agents: string[];
}

export type Audience = 'visible' | 'team' | 'mine' | 'hidden';

export function matchesAudience(
  row: { only_me?: boolean; hidden?: boolean },
  view: Audience
): boolean {
  if (view === 'hidden') return !!row.hidden;
  return (
    !row.hidden && (view === 'visible' || !!row.only_me === (view === 'mine'))
  );
}

/** A member's list preferences are independent of changes to the audience. */
@customElement('server-audience')
export class ServerAudience extends LitElement {
  @property() audience: Audience = 'visible';
  @state() private data?: { servers: Row[]; admin: boolean };
  @state() private oversight?: Overview;
  @state() private review?: Review & { row: Row };
  @state() private busy = false;
  @state() private message = '';
  static styles = css`
    :host {
      display: block;
      margin: 0.8rem 0;
      line-height: 1.45;
    }
    .bar,
    .row,
    .actions {
      display: flex;
      flex-wrap: wrap;
      gap: 0.5rem;
      align-items: center;
    }
    @media (max-width: 380px) {
      :host {
        margin: 0.35rem 0;
      }
      .bar {
        gap: 0.25rem;
      }
      .bar sl-button::part(label) {
        padding-inline: 0.375rem;
      }
      .bar sl-button:last-child::part(base) {
        min-width: 0;
      }
      .bar .extra {
        display: none;
      }
    }
    .row {
      padding: 0.8rem 0;
      border-bottom: 1px solid var(--sl-color-neutral-200);
      overflow-wrap: anywhere;
    }
    .label {
      flex: 1 1 11rem;
      min-width: 0;
    }
    small {
      display: block;
      color: var(--sl-color-neutral-600);
    }
    sl-dialog {
      --width: 38rem;
      --body-spacing: 1rem;
    }
    sl-dialog::part(panel) {
      max-width: calc(100vw - 1rem);
    }
    sl-dialog::part(body) {
      overflow-wrap: anywhere;
    }
  `;

  private async run(task: () => Promise<void>): Promise<void> {
    if (this.busy) return;
    this.busy = true;
    this.message = '';
    try {
      await task();
    } catch (error) {
      this.message =
        error instanceof Error ? error.message : 'Refresh and try again.';
    } finally {
      this.busy = false;
    }
  }

  private async load(): Promise<void> {
    this.data = await request('/mcp-server-view');
    this.review = undefined;
    this.oversight = undefined;
  }

  private async save(
    path: string,
    method = 'PUT',
    body?: unknown
  ): Promise<void> {
    await request(path, {
      method,
      noReplay: true,
      body: body ? JSON.stringify(body) : undefined,
    });
    this.dispatchEvent(new CustomEvent('servers-changed'));
    if (this.oversight) this.oversight = await request('/private-mcp-servers');
    else await this.load();
  }

  private settings(row: Row) {
    const path = '/mcp-servers/' + encodeURIComponent(row.id);
    return html`<div class="row">
      <div class="label">
        ${row.name}<small>${row.only_me ? 'Only me' : 'Team'}</small>
      </div>
      <div class="actions">
        ${
          row.owned
            ? html`<sl-button
                size="small"
                ?disabled=${this.busy}
                @click=${() =>
                  this.run(async () => {
                    this.review = {
                      ...(await request<Review>(path + '/audience')),
                      row,
                    };
                  })}
                >${row.only_me ? 'Share…' : 'Make private…'}</sl-button
              >`
            : nothing
        }
        <sl-button
          size="small"
          ?disabled=${this.busy}
          @click=${() => this.run(() => this.save(path + '/hidden?hidden=' + !row.hidden))}
          >${row.hidden ? 'Show' : 'Hide'}</sl-button
        >
      </div>
    </div>`;
  }

  private confirm(review: Review & { row: Row }) {
    const share = review.only_me;
    return html`<h3>${review.row.name}</h3>
      <p>
        ${
          share
            ? review.connection_mode === 'per_member'
              ? 'Members can discover these tools. They must sign in separately to call them.'
              : 'Members and their agents will be able to call these tools with the saved connection and its permissions.'
            : 'Other members, shared keys, shared agents and flows will lose access. Existing rules stay attached and will still apply if you share again.'
        }
      </p>
      ${['Rules', 'Tool sets', 'Flows', 'Agents'].map((label, i) => html`<p><b>${label}</b> · ${[review.rules, review.sets, review.flows, review.agents][i].join(', ') || 'None'}</p>`)}
      <div class="actions">
        <sl-button @click=${() => (this.review = undefined)}>Back</sl-button>
        <sl-button
          variant="primary"
          ?disabled=${this.busy}
          @click=${() => this.run(() => this.save('/mcp-servers/' + review.row.id + '/audience', 'PUT', { only_me: !share, revision: review.revision }))}
          >${share ? 'Share with everyone' : 'Make private'}</sl-button
        >
      </div>`;
  }

  private admin(view: Overview) {
    return html`<sl-button
        size="small"
        @click=${() => this.run(() => this.load())}
        >Back</sl-button
      >
      <h3>Private servers</h3>
      <p>
        Members can ${view.enabled ? '' : 'no longer '}add or use private
        servers. Account owners and admins retain their own access.
      </p>
      <sl-button
        ?disabled=${this.busy}
        @click=${() =>
          this.run(async () => {
            if (
              view.enabled &&
              !(await confirmDialog({
                title: 'Turn off private servers?',
                message:
                  'Members and their agents lose access to existing private servers until you turn this back on.',
                confirmLabel: 'Turn off',
                variant: 'danger',
              }))
            )
              return;
            await this.save('/private-mcp-servers?enabled=' + !view.enabled);
          })}
        >${view.enabled ? 'Turn off for members' : 'Allow for members'}</sl-button
      >
      ${view.servers.map(
        (row) =>
          html`<div class="row">
            <div class="label">
              <strong>${row.name}</strong> · ${row.host}<small
                >${row.owner} · Last use
                ${row.last_use ? new Date(row.last_use).toLocaleString() : 'unknown'}</small
              >
            </div>
            <sl-button
              size="small"
              ?disabled=${this.busy}
              @click=${() =>
                this.run(async () => {
                  if (
                    await confirmDialog({
                      title: 'Remove ' + row.name + '?',
                      message:
                        'The server and its saved credentials will be removed.',
                      confirmLabel: 'Remove',
                      variant: 'danger',
                    })
                  )
                    await this.save('/private-mcp-servers/' + row.id, 'DELETE');
                })}
              >Remove</sl-button
            >
          </div>`
      )}`;
  }

  render() {
    return html`<div class="bar" role="group" aria-label="Show servers">
        ${Object.entries({ visible: 'All', team: 'Team', mine: 'Only me', hidden: 'Hidden' }).map(([id, label]) => html`<sl-button size="small" aria-pressed=${this.audience === id} variant=${this.audience === id ? 'primary' : 'default'} @click=${() => this.dispatchEvent(new CustomEvent('audience-change', { detail: id }))}>${label}</sl-button>`)}
        <sl-button
          size="small"
          ?loading=${this.busy && !this.data}
          @click=${() => this.run(() => this.load())}
          >Manage<span class="extra"> servers</span></sl-button
        >
      </div>
      ${
        this.data
          ? html`<sl-dialog
              label="Manage servers"
              open
              @sl-after-hide=${(event: Event) => {
                if (event.target === event.currentTarget) this.data = undefined;
              }}
            >
              ${
                this.review
                  ? this.confirm(this.review)
                  : this.oversight
                    ? this.admin(this.oversight)
                    : html` <p>
                          Hide servers from your view. Everyone keeps their
                          access.
                        </p>
                        ${
                          this.data.admin
                            ? html`<sl-button
                                size="small"
                                @click=${() =>
                                  this.run(async () => {
                                    this.oversight = await request(
                                      '/private-mcp-servers'
                                    );
                                  })}
                                >Review private servers</sl-button
                              >`
                            : nothing
                        }
                        ${this.data.servers.map((row) => this.settings(row))}`
              }
              ${this.message ? html`<p role="alert">${this.message}</p>` : nothing}
            </sl-dialog>`
          : this.message
            ? html`<p role="alert">${this.message}</p>`
            : nothing
      }`;
  }
}
