import { css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { AddAIModelModal } from './add-ai-model-modal';
import {
  fetchWithAuth,
  getAIModel,
  getAIModelPricing,
  getFeatures,
} from '../api';
import { currentConsoleSession } from '../console-session';
import { CONSOLE_PAGE_SIZE, type CursorSource } from '../console-paging';
import { readStatus } from '../console-read-cache';
import { hasPermission } from '../permissions';
import type { AIModel, AIModelPricingResponse } from '../types';
import {
  modelsPath,
  modelSource,
  priceLabels,
  type ModelRow,
} from '../views/authed/model-data';
import { modelAccess } from './model-access';
import { modelStyles } from '../styles/model-console';
import consoleStyles from '../styles/console-styles.css?inline';

type RouteRow = Pick<ModelRow, 'ownership' | 'alias'>;

export function accountAliases(rows: readonly RouteRow[]): Set<string> {
  const aliases = new Set<string>();
  for (const row of rows) {
    if (row.ownership === 'Account' && row.alias) aliases.add(row.alias);
  }
  return aliases;
}

function flowReturn(id: string): string | null {
  const request = new URLSearchParams(location.search);
  const target = request.get('return_to') || request.get('back');
  if (!target?.startsWith('/console/flows')) return null;
  const url = new URL(target, location.origin);
  if (
    url.origin !== location.origin ||
    !/^\/console\/flows(\/|$)/.test(url.pathname)
  )
    return null;
  url.searchParams.set('ai_model_id', id);
  return url.pathname + url.search + url.hash;
}

@customElement('add-model')
export class AddModel extends AddAIModelModal {
  @property({ attribute: false }) startingConnection?: ModelRow;
  @property({ attribute: false }) aliasSource?: Pick<
    CursorSource<RouteRow>,
    'page'
  >;
  protected guided = true;
  @state() private checkingAliases = false;
  @state() private aliasesUnavailable = false;
  @state() private step = 0;
  @state() private connections: ModelRow[] = [];
  @state() private more: string | null = null;
  @state() private loading = false;
  @state() private listingFailed = false;
  @state() private catalog?: AIModelPricingResponse;
  @state() private created?: Pick<
    AIModel,
    'id' | 'name' | 'executor_eligibility'
  >;
  @state() private verified = false;
  @state() private canPrice = false;
  @state() private advanced = false;
  private lifetime = new AbortController();
  private session = currentConsoleSession();
  private source = modelSource({ reusable: 'true' }, 'last-30', 'name');

  connectedCallback(): void {
    super.connectedCallback();
    this.addEventListener('model-created', this.createdModel);
    if (this.aliasSource) void this.loadAliases();
    if (this.startingConnection) {
      const row = this.startingConnection;
      this.connectionId = row.id;
      this.connections = [row];
      this.step = 1;
      void this.updateComplete.then(() => {
        this._currentModel = {
          provider_name: row.provider_id,
          model_kind: row.kind as AIModel['model_kind'],
        };
      });
    } else void this.list();
    void getFeatures()
      .then((f) => (this.canPrice = f.features?.model_price_overrides === true))
      .catch(() => {});
  }
  disconnectedCallback(): void {
    this.lifetime.abort();
    this.removeEventListener('model-created', this.createdModel);
    this.discard();
    super.disconnectedCallback();
  }
  private discard(): void {
    this._invalidateModelDiscovery();
    this._reviewedModels = undefined;
    this._currentModel = {};
    this.connectionId = undefined;
    this._resetBedrockFields();
  }
  private async list(): Promise<void> {
    this.loading = true;
    this.listingFailed = false;
    try {
      const page = await this.source.page(this.more, 50, this.lifetime.signal);
      this.connections = [...this.connections, ...page.items];
      this.more = page.nextCursor;
    } catch {
      this.listingFailed = true;
    } finally {
      this.loading = false;
    }
  }
  /** Complete one snapshot per dialog, independent of the reusable connections. */
  private async loadAliases(): Promise<void> {
    if (!this.aliasSource || !this.allowed) return;
    const { signal } = this.lifetime;
    this.checkingAliases = true;
    try {
      const aliases = new Set<string>();
      const seen = new Set<string | null>();
      let cursor: string | null = null;
      do {
        if (seen.has(cursor)) throw new Error('Repeated page cursor');
        seen.add(cursor);
        const page = await this.aliasSource.page(
          cursor,
          CONSOLE_PAGE_SIZE,
          signal
        );
        if (signal.aborted || !this.allowed) return;
        for (const alias of accountAliases(page.items)) aliases.add(alias);
        cursor = page.nextCursor;
      } while (cursor);
      this.takenGatewayAliases = aliases;
    } catch (error) {
      if (signal.aborted || !this.allowed) return;
      if ([401, 403].includes(readStatus(error) ?? 0)) {
        this.session?.cache.dispose();
        return;
      }
      this.aliasesUnavailable = true;
    } finally {
      this.checkingAliases = false;
    }
  }
  private choose(event: Event): void {
    const id = (event.target as HTMLSelectElement).value;
    this._populateForm();
    this.connectionId = id || undefined;
    this._formError = null;
    const source = this.connections.find((r) => r.id === id);
    if (source)
      this._currentModel = {
        provider_name: source.provider_id,
        model_kind: source.kind as AIModel['model_kind'],
      };
  }
  private get routing(): boolean {
    return (
      this._currentModel.model_kind === 'llm' && this._preloopGatewayEnabled
    );
  }
  private get allowed(): boolean {
    return (
      !!this.session?.enabled &&
      !this.session.cache.disposed &&
      hasPermission(this.session.permissions, 'create_ai_models')
    );
  }
  private async preview(): Promise<void> {
    this.catalog = undefined;
    this.loading = true;
    try {
      const result = await fetchWithAuth(modelsPath + '/catalog-price', {
        method: 'POST',
        signal: this.lifetime.signal,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider: this._currentModel.provider_name,
          identifier: this._currentModel.model_identifier,
          connection_id: this.connectionId,
          endpoint: this._currentModel.api_endpoint || undefined,
        }),
      });
      if (result.ok) this.catalog = await result.json();
    } catch {
      this.catalog = undefined;
    } finally {
      this.loading = false;
    }
  }
  private createdModel = (event: Event): void => {
    if (!this.isConnected || !this.allowed) return;
    const model = (event as CustomEvent<{ model: AIModel }>).detail.model;
    this.created = { id: model.id, name: model.name };
    this.step = 3;
    this.discard();
    this.focusHeading();
    void this.verify();
  };
  private async verify(): Promise<void> {
    if (!this.created) return;
    const id = this.created.id;
    this.loading = true;
    this.catalog = undefined;
    try {
      const [model, price] = await Promise.all([
        getAIModel(id),
        getAIModelPricing(id).catch(() => undefined),
      ]);
      if (!this.isConnected || id !== this.created?.id) return;
      this.verified = model.id === id;
      this.created = {
        id,
        name: model.name,
        executor_eligibility: model.executor_eligibility,
      };
      this.catalog = price;
    } catch {
      this.verified = false;
    } finally {
      this.loading = false;
    }
  }
  private advance = async (event: Event): Promise<void> => {
    if (!this.allowed || this._isSubmitting) return;
    this._formError = null;
    this._syncFormFromDom();
    const model = this._currentModel;
    if (this.step === 0) {
      if (!model.provider_name) {
        this._formError = 'Choose a provider.';
        return;
      }
      if (!this._isBedrock && !this.connectionId) {
        try {
          const endpoint = new URL(model.api_endpoint || '');
          if (
            !['http:', 'https:'].includes(endpoint.protocol) ||
            endpoint.password ||
            endpoint.username ||
            endpoint.search ||
            endpoint.hash
          )
            throw new Error();
        } catch {
          this._formError =
            'Enter an HTTP or HTTPS API URL without credentials or a query.';
          return;
        }
      }
      if (this._isBedrock && !this._bedrockCredsComplete) {
        this._formError = 'Enter the region and a complete set of credentials.';
        return;
      }
      if (
        !this.connectionId &&
        !this._isAzureEntra &&
        !this._isBedrock &&
        !model.api_key?.trim() &&
        !['openai-compatible', 'custom'].includes(model.provider_name)
      ) {
        this._formError = 'Enter an API key or choose a saved connection.';
        return;
      }
    } else if (this.step === 1) {
      if (this.routing && this.checkingAliases) return;
      model.model_identifier = model.model_identifier?.trim();
      if (
        !model.model_identifier ||
        /[\s\x00-\x1f]/.test(model.model_identifier)
      ) {
        this._formError = 'Enter a model ID without spaces.';
        return;
      }
      if (this.routing && !this._canEnablePreloopGateway) {
        this._formError = 'Add a credential or turn off gateway routing.';
        return;
      }
      if (
        this.routing &&
        this.takenGatewayAliases.has(this._effectiveGatewayAlias)
      ) {
        this._formError =
          'This gateway alias is already in use. Choose a different alias.';
        return;
      }
      model.name = model.name?.trim() || model.model_identifier;
      this._invalidateModelDiscovery();
      this._reviewedModels = this._reviewModels();
      void this.preview();
    } else if (this.step === 2) {
      await this._handleFormSubmit(event);
      return;
    } else {
      this._handleClose();
      return;
    }
    this.step++;
    this.focusHeading();
  };
  private focusHeading = (): void => {
    void this.updateComplete.then(() => {
      const heading = this.renderRoot.querySelector<HTMLElement>('h2');
      if (heading && this.isConnected) heading.focus({ preventScroll: true });
    });
  };
  protected firstUpdated(): void {
    this.focusHeading();
  }
  private get rate(): string {
    if (this.loading) return 'Checking price…';
    const rate = this.catalog;
    if (!rate || rate.source === 'none') return 'Unknown price';
    const p = rate.price;
    const amounts = [
      p.input_per_1m != null ? '$' + p.input_per_1m + ' input' : '',
      p.output_per_1m != null ? '$' + p.output_per_1m + ' output' : '',
      p.blended_per_1m != null ? '$' + p.blended_per_1m + ' blended' : '',
    ].filter(Boolean);
    return [
      priceLabels[rate.source],
      amounts.length ? amounts.join(', ') + ' per million tokens' : '',
      p.request_price != null ? '$' + p.request_price + ' per request' : '',
    ]
      .filter(Boolean)
      .join(' · ');
  }
  private body(): unknown {
    const model = this._currentModel;
    switch (this.step) {
      case 0:
        return html`<div class="form-grid">
          ${
            this.connections.length
              ? html`<sl-select
                  class="full-width"
                  label="Connection"
                  .value=${this.connectionId || ''}
                  @sl-change=${this.choose}
                >
                  <sl-option value="">New connection</sl-option>
                  ${this.connections.map((r) => html`<sl-option value=${r.id}>${r.name} · ${r.provider} · ${r.kind === 'llm' ? 'Inference' : r.kind === 'tts' ? 'Text to speech' : 'Speech to text'} · ${priceLabels[r.price]} · ${r.health}</sl-option>`)}
                </sl-select>`
              : nothing
          }
          ${this.more || this.listingFailed ? html`<sl-button @click=${this.list} ?disabled=${this.loading}>${this.listingFailed ? 'Retry saved connections' : 'More connections'}</sl-button>` : nothing}
          ${
            this.connectionId
              ? html`<p class="full-width">
                  This model will reuse the selected sign-in and endpoint.
                </p>`
              : html`${this.providerFields()}
                ${
                  model.provider_name
                    ? html`<div
                          class="full-width auth ${this.advanced || ['azure', 'custom', 'qwen', 'openai-compatible'].includes(model.provider_name) ? '' : 'standard'}"
                        >
                          ${this.authFields()}
                        </div>
                        ${!['azure', 'custom', 'qwen', 'openai-compatible', 'bedrock'].includes(model.provider_name) ? html`<sl-button variant="text" size="small" @click=${() => (this.advanced = !this.advanced)}>More options</sl-button>` : nothing}`
                    : nothing
                }`
          }
        </div>`;
      case 1:
        return html`${this.connectionId ? html`<p>${this._currentModel.provider_name} · Fetch models to query this connection. No prompt is sent.</p>` : nothing}
          <div class="form-grid">${this.nameField()}${this.modelFields()}</div>
          ${this.routing && this.checkingAliases ? html`<p role="status">Checking gateway aliases…</p>` : nothing}
          ${this.routing && this.aliasesUnavailable ? html`<p role="status">Could not check all gateway aliases. Choose a unique alias.</p>` : nothing}
          <p class="muted">
            Leave Name blank to use the model ID. Check the price on Review.
          </p>`;
      case 2:
        return html`<strong>${model.name}</strong> · ${model.provider_name}
          <p>Model ID · ${model.model_identifier}</p>
          ${this.routing ? html`<p>Gateway alias · ${this._effectiveGatewayAlias}</p>` : nothing}
          <p>${this.rate}</p>
          <p>
            ${this.connectionId ? 'Uses the selected connection.' : 'Uses the sign-in configured for this model.'}
            ${this.routing ? 'Eligible callers can request this alias through the gateway.' : 'Gateway routing stays off.'}
            The account default stays unchanged.
          </p>
          ${this._reviewedModels?.extras.length ? html`<p>Also sharing this sign-in · ${this._reviewedModels.extras.join(', ')}</p>` : nothing}
          ${modelAccess(this._effectiveGatewayAlias, this.routing)}
          <p class="muted">
            Adding a model sends no prompt. A later live check may cost money.
          </p>`;
      default: {
        const id = this.created!.id;
        const href = '/console/models/' + encodeURIComponent(id);
        const back = flowReturn(id);
        const eligibility = this.created?.executor_eligibility?.hosted;
        return html`<strong>${this.created?.name} added</strong>
          <p>${this.rate}</p>
          ${!this.verified && !this.loading ? html`<p>Could not check the saved model. <sl-button @click=${this.verify}>Retry</sl-button></p>` : nothing}
          <p>
            ${eligibility?.eligible ? 'Compatible with hosted flows.' : eligibility?.message || ''}
            Connection not yet verified.
          </p>
          <div class="neighbours">
            <a href=${href}>Open model</a>
            ${this.canPrice && hasPermission(this.session?.permissions, 'edit_ai_models') ? html`<a href=${href + '?pricing=edit'}>Edit price</a>` : nothing}
            <a href=${href + '?check=1'}>Review metered check</a>
            ${back ? html`<a href=${back}>Return to flow</a>` : nothing}
          </div>`;
      }
    }
  }
  render(): ReturnType<typeof html> {
    if (!this.open || !this.allowed) return html``;
    return html`<sl-dialog
      class="console-form"
      open
      data-agent-form="model.add"
      label="Add a model"
      data-console-form
      @sl-initial-focus=${(e: Event) => {
        e.preventDefault();
        this.focusHeading();
      }}
      @sl-request-close=${(e: Event) => {
        if (this._isSubmitting) e.preventDefault();
        else this._handleClose();
      }}
    >
      <div slot="label">
        <div class="muted">
          Step ${this.step + 1} of 4 ·
          ${['Provider', 'Model', 'Review', 'Verify'][this.step]}
        </div>
        <h2 tabindex="-1">Add a model</h2>
      </div>
      ${this.body()}
      ${this._formError ? html`<p role="alert" class="error">${this._formError}</p>` : nothing}
      ${
        this.step < 3
          ? html`<sl-button
              size="small"
              slot="footer"
              ?disabled=${this._isSubmitting || (this.loading && this.step === 2)}
              @click=${() => {
                if (!this.step) this._handleClose();
                else {
                  this._reviewedModels = undefined;
                  this.step--;
                  if (
                    this.step === 0 &&
                    this.startingConnection &&
                    this.connections.length === 1
                  ) {
                    this.connections = [];
                    void this.list();
                  }
                  this._formError = null;
                  this.focusHeading();
                }
              }}
              >${this.step ? 'Back' : 'Cancel'}</sl-button
            >`
          : nothing
      }
      <sl-button
        size="small"
        slot="footer"
        variant="primary"
        ?disabled=${this._isSubmitting || (this.loading && this.step === 2) || this._isFetchingModels || (this.step === 1 && this.routing && this.checkingAliases)}
        @click=${this.advance}
        >${['Next', 'Review', 'Add model', 'Done'][this.step]}</sl-button
      >
    </sl-dialog>`;
  }
  static styles = [
    ...AddAIModelModal.styles,
    unsafeCSS(consoleStyles),
    modelStyles,
    css`
      .auth {
        display: grid;
        gap: var(--sl-spacing-medium);
      }
      .standard [data-field='api_endpoint'] {
        display: none;
      }
      .form-grid > * {
        min-width: 0;
      }
      h2 {
        font-size: var(--console-stat-value);
        margin: 0;
        outline: none;
      }
      @media (max-width: 767px) {
        .form-grid {
          grid-template-columns: 1fr;
        }
      }
    `,
  ];
}
