import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import { consoleSessionReady } from '../../../console-session';
import { isNewConsole } from '../../../utils/console-preferences';
import { ConsoleStatus } from '../../../controllers/console-status';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '../../../components/view-header.ts';
import consoleStyles from '../../../styles/console-styles.css?inline';
import {
  currentAccountId,
  getSharedResource,
  type SharedResource,
} from '../../../hierarchy-api';
import { isCapabilityOff } from '../../../capabilities';
import { sharedFromBadge } from './shared-badge';

const KIND_LABELS: Record<string, string> = {
  ai_model: 'AI model',
  mcp_server: 'MCP server',
  managed_agent: 'Managed agent',
  flow: 'Flow',
  runner_pool: 'Runner pool',
  policy: 'Policy baseline',
};

/**
 * The only fields a subaccount sees of a shared resource. Rendering goes
 * through this list and nothing else, so a credential the server might send
 * by mistake still never reaches the page.
 */
const VISIBLE_FIELDS: ReadonlyArray<[keyof SharedResource, string]> = [
  ['name', 'Name'],
  ['provider', 'Provider'],
  ['identifier', 'Identifier'],
  ['price', 'Price'],
  ['description', 'Description'],
];

/**
 * Read-only view of a resource a parent account shared with this subaccount
 * (capability `account_hierarchy`). It can be used here, never edited,
 * reshared or inspected for credentials.
 */
@customElement('shared-resource-view')
export class SharedResourceView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      dl {
        display: grid;
        grid-template-columns: max-content 1fr;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-large);
        margin: 0;
      }
      dt {
        color: var(--sl-color-neutral-600);
      }
      dd {
        margin: 0;
        overflow-wrap: anywhere;
        min-width: 0;
      }
    `,
  ];

  kind = '';
  resourceId = '';
  @state() private resource: SharedResource | null = null;
  @state() private status: 'loading' | 'ready' | 'not-found' | 'off' =
    'loading';

  onBeforeEnter(location: { params: { kind?: string; resourceId?: string } }) {
    this.kind = location.params.kind ?? '';
    this.resourceId = location.params.resourceId ?? '';
    void this.load();
  }

  private generation = 0;
  private release?: () => void;
  private clear = (): void => {
    ++this.generation;
    this.release?.();
    this.resource = null;
    this.status = 'not-found';
  };
  disconnectedCallback(): void {
    this.clear();
    super.disconnectedCallback();
  }

  async load() {
    const generation = ++this.generation;
    const kind = this.kind;
    const id = this.resourceId;
    this.status = 'loading';
    this.resource = null;
    try {
      const session = await consoleSessionReady();
      if (generation !== this.generation) return;
      this.release?.();
      this.release = session?.cache.onDispose(this.clear);
      const accountId = await currentAccountId();
      const resource = await getSharedResource(accountId, kind, id);
      // The server answers for the id it was asked about, or not at all.
      if (generation !== this.generation) return;
      if (
        resource?.id !== id ||
        resource.kind !== kind ||
        (isNewConsole() && (await currentAccountId()) !== accountId)
      ) {
        this.status = 'not-found';
        return;
      }
      if (generation !== this.generation) return;
      this.resource = resource;
      this.status = 'ready';
    } catch (error) {
      if (generation !== this.generation) return;
      // Any other failure also reads as not found: this view must never
      // guess at a resource it could not load.
      this.status = isCapabilityOff(error) ? 'off' : 'not-found';
    }
  }

  render() {
    if (isNewConsole() && this.status !== 'ready')
      return html`<view-header headerText="Shared resource"></view-header> ${
          this.status === 'loading'
            ? html`<p role="status">Checking shared access…</p>
                <sl-skeleton></sl-skeleton>`
            : html`<p data-testid="shared-not-found">
                  This resource is missing or is no longer shared.
                </p>
                <sl-button
                  size="small"
                  variant="primary"
                  @click=${() => history.back()}
                  >Go back</sl-button
                >
                <sl-button size="small" @click=${this.load}>Retry</sl-button>`
        }`;
    if (this.status === 'off') return nothing;
    if (this.status === 'loading') return html`<sl-spinner></sl-spinner>`;
    if (this.status === 'not-found' || !this.resource) {
      return html`<view-header headerText="Not found"></view-header>
        <p class="empty-state" data-testid="shared-not-found">
          This resource does not exist or is not shared with this account.
        </p>`;
    }
    const resource = this.resource;
    return html`
      <view-header
        headerText=${resource.name}
        description=${`${KIND_LABELS[resource.kind] ?? resource.kind}, read only`}
        >${isNewConsole() ? html`<sl-button slot="main-column" size="small" variant="primary" @click=${() => history.back()}>Go back</sl-button>` : nothing}</view-header
      >
      <sl-card>
        <div slot="header">${sharedFromBadge(resource)}</div>
        <dl data-testid="shared-fields">
          ${VISIBLE_FIELDS.map(([key, label]) => {
            const value = resource[key];
            return typeof value === 'string' && value
              ? html`<dt>${label}</dt>
                  <dd>${value}</dd>`
              : nothing;
          })}
        </dl>
        <p class="muted">
          Shared by ${resource.shared_from.account_name}. You can use it here,
          and add your own limits, but only the owning account can change it.
        </p>
      </sl-card>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'shared-resource-view': SharedResourceView;
  }
}
