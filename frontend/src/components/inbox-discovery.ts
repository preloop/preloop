import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { setAgentApproval } from '../agent-approval-api';
import { pendingDecision, type InboxRow } from '../console-inbox-item';
import { decideExtension } from '../extension-decide-api';
import type { ExtensionKey } from '../extension-inventory-api';
import consoleStyles from '../styles/console-styles.css?inline';
import { formatLocalDateTime, formatRelativeTime } from '../utils/date';

/** A discovery grouped by decision identity, as the routed read projects it. */
export interface DiscoveryEvidence {
  agent_kind: string;
  extension_kind: string;
  extension_id?: string;
  name?: string;
  versions?: string[];
  sources?: string[];
  devices: number;
  device_refs?: string[];
  people?: number;
  approval_state?: string;
  effective_state?: string;
  pin_count?: number;
  content_hashes?: Array<{ content_hash?: string | null; count?: number }>;
  capabilities?: string[];
  last_seen_at?: string | null;
}

type Choice = 'approve' | 'deny' | 'pin';

const KIND_WORDS: Record<string, string> = {
  skill: 'Skill',
  plugin: 'Plugin',
  mcp_server: 'MCP server',
  hook: 'Hook',
  agent: 'Agent type',
};

function plural(count: number, word: string): string {
  return `${count} ${word}${count === 1 ? '' : 's'}`;
}

/** The consequence named before a discovery decision is saved. */
export function discoveryConsequence(
  evidence: DiscoveryEvidence,
  choice: Choice
): string {
  const devices = plural(evidence.devices, 'device');
  if (evidence.extension_kind === 'agent')
    return choice === 'deny'
      ? `Denying blocks this agent type on ${devices} after delivery.`
      : `Approving allows this agent type on ${devices} after delivery.`;
  if (choice === 'pin')
    return `Only this version will be allowed on matching devices after delivery. ${devices} reported it.`;
  if (choice === 'deny')
    return `Denying blocks ${evidence.name ?? evidence.extension_id} on ${devices} after delivery.`;
  return `Approving allows ${evidence.name ?? evidence.extension_id} in any version on ${devices} after delivery.`;
}

/**
 * Review one discovery on its reported content and scope, never its name.
 *
 * A choice first shows its consequence; Save writes through the same
 * governance writers as Agents > Extensions. Saved and delivered are
 * separate facts: this element reports the save and leaves delivery to the
 * device receipt on the extension page.
 */
@customElement('inbox-discovery')
export class InboxDiscovery extends LitElement {
  @property({ attribute: false }) row?: InboxRow;
  @state() private choice: Choice | null = null;
  @state() private busy = false;
  @state() private message = '';
  @state() private saved = false;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      /* The one decision action reads as a tint, like the mock, not a paint. */
      sl-button[variant='success']::part(base) {
        background: color-mix(
          in srgb,
          var(--sl-color-success-500) 16%,
          transparent
        );
        border-color: transparent;
        color: var(--sl-color-success-800);
      }
      sl-button[variant='success']::part(base):hover {
        background: color-mix(
          in srgb,
          var(--sl-color-success-500) 24%,
          transparent
        );
      }
      :host {
        display: block;
        min-width: 0;
        overflow-wrap: anywhere;
      }
      dl {
        margin: 0;
      }
      .fact {
        padding: var(--sl-spacing-x-small) 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      dd {
        margin: 2px 0 0;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        overflow-wrap: anywhere;
      }
      p {
        margin: var(--sl-spacing-medium) 0 var(--sl-spacing-small);
      }
      .actions {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
      }
      a {
        color: var(--console-link-color);
      }
      [role='alert'] {
        font-size: var(--console-text-meta);
        color: var(--sl-color-warning-800);
      }
      @media (max-width: 767px) {
        sl-button {
          --sl-input-height-small: 44px;
        }
      }
    `,
  ];

  private get evidence(): DiscoveryEvidence | undefined {
    return this.row?.evidence as unknown as DiscoveryEvidence | undefined;
  }

  focusDecision(): void {
    this.renderRoot.querySelector<HTMLElement>('sl-button')?.focus();
  }

  private async save(): Promise<void> {
    const evidence = this.evidence;
    const choice = this.choice;
    if (!evidence || !choice || this.busy) return;
    this.busy = true;
    this.message = '';
    const settle = pendingDecision();
    try {
      if (evidence.extension_kind === 'agent') {
        await setAgentApproval(evidence.agent_kind, {
          approval_state: choice === 'deny' ? 'unapproved' : 'approved',
          min_version: null,
          blocked_versions: [],
          note: null,
        });
      } else {
        await decideExtension(
          {
            agent_kind: evidence.agent_kind,
            extension_kind:
              evidence.extension_kind as ExtensionKey['extension_kind'],
            extension_id: evidence.extension_id ?? '',
          },
          choice === 'deny' ? 'unapproved' : 'approved',
          null,
          choice === 'pin'
            ? { contentScope: 'exact' }
            : choice === 'approve'
              ? { contentScope: 'any' }
              : {}
        );
      }
      settle(false);
      this.saved = true;
      this.dispatchEvent(
        new CustomEvent('inbox-decided', {
          detail: { id: this.row!.id, approved: choice !== 'deny' },
          bubbles: true,
          composed: true,
        })
      );
    } catch (error) {
      settle(true);
      this.message =
        (error as Error)?.message ||
        'The decision could not be saved. Try again.';
    } finally {
      this.busy = false;
    }
  }

  private target(evidence: DiscoveryEvidence): string {
    if (evidence.extension_kind === 'agent')
      return `/console/agents?kind=${encodeURIComponent(evidence.agent_kind)}`;
    const params = new URLSearchParams({
      agent_kind: evidence.agent_kind,
      extension_kind: evidence.extension_kind,
      extension_id: evidence.extension_id ?? '',
    });
    return `/console/agents/extensions?${params}`;
  }

  render(): unknown {
    const evidence = this.evidence;
    if (!evidence) return nothing;
    const kind = KIND_WORDS[evidence.extension_kind] ?? evidence.extension_kind;
    const versions = evidence.versions?.length
      ? evidence.versions.join(', ')
      : 'Not reported';
    const changed = evidence.effective_state === 'content_changed';
    const seen = evidence.last_seen_at;
    const agent = evidence.extension_kind !== 'agent';
    return html`<dl>
        <div class="fact">
          <dt>${kind}</dt>
          <dd>
            ${evidence.name ?? evidence.agent_kind}${
              agent ? ` · ${evidence.agent_kind}` : ''
            }
          </dd>
        </div>
        <div class="fact">
          <dt>Reported by</dt>
          <dd>
            ${plural(evidence.devices, 'device')}${
              evidence.people ? ` · ${plural(evidence.people, 'person')}` : ''
            }${
              evidence.device_refs?.length
                ? ` · ${evidence.device_refs.join(', ')}`
                : ''
            }${
              seen
                ? html` · last seen
                    <time datetime=${seen} title=${formatLocalDateTime(seen)}
                      >${formatRelativeTime(seen)}</time
                    >`
                : nothing
            }
          </dd>
        </div>
        ${
          agent
            ? html`<div class="fact">
                  <dt>Version and source</dt>
                  <dd>
                    ${versions}${evidence.sources?.length ? ` · ${evidence.sources.join(', ')}` : ''}
                  </dd>
                </div>
                <div class="fact">
                  <dt>State</dt>
                  <dd>
                    ${
                      changed
                        ? 'Content changed outside its pin. Decide on the reported content, not its name.'
                        : evidence.approval_state === 'unknown'
                          ? 'Present and undecided.'
                          : 'Content not verified.'
                    }
                    ${evidence.pin_count ? ` ${plural(evidence.pin_count, 'pinned version')}.` : ''}
                  </dd>
                </div>`
            : nothing
        }
      </dl>
      ${
        this.saved
          ? html`<p role="status">Saved. Waiting for the device.</p>
              <div class="actions">
                <a href=${this.target(evidence)}>Open in Agents</a>
              </div>`
          : this.choice
            ? html`<p>${discoveryConsequence(evidence, this.choice)}</p>
                <div class="actions">
                  <sl-button
                    size="small"
                    variant=${this.choice === 'deny' ? 'default' : 'success'}
                    ?loading=${this.busy}
                    ?disabled=${this.busy}
                    @click=${() => this.save()}
                    >Save</sl-button
                  >
                  <sl-button
                    size="small"
                    ?disabled=${this.busy}
                    @click=${() => {
                      this.choice = null;
                    }}
                    >Cancel</sl-button
                  >
                </div>`
            : html`<div
                class="actions"
                style="margin-top: var(--sl-spacing-medium)"
              >
                <sl-button
                  size="small"
                  variant="success"
                  @click=${() => (this.choice = 'approve')}
                  >Approve</sl-button
                >
                <sl-button size="small" @click=${() => (this.choice = 'deny')}
                  >Deny</sl-button
                >
                ${
                  agent && evidence.content_hashes?.length
                    ? html`<sl-button
                        size="small"
                        @click=${() => (this.choice = 'pin')}
                        >Pin this version</sl-button
                      >`
                    : nothing
                }
                <a href=${this.target(evidence)}>Open in Agents</a>
              </div>`
      }
      ${this.message ? html`<div role="alert">${this.message}</div>` : nothing}`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-discovery': InboxDiscovery;
  }
}
