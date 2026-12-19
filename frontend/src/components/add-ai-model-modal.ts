import { LitElement, html, css } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { when } from 'lit/directives/when.js';
import { repeat } from 'lit/directives/repeat.js';
import {
  getAvailableModelsForProvider,
  createAIModel,
  updateAIModel,
  type AvailableModelsResult,
  type AwsDiscoveryAuth,
} from '../api';
import { modelAccess } from './model-access';
import type { AIModel } from '../types';
import {
  defaultGatewayAlias,
  gatewayAliasForModel,
} from '../utils/model-allowlist';
import type SlSelect from '@shoelace-style/shoelace/dist/components/select/select.js';
import type SlInput from '@shoelace-style/shoelace/dist/components/input/input.js';

import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/radio-group/radio-group.js';
import '@shoelace-style/shoelace/dist/components/radio/radio.js';
import { consoleDialogStyles } from '../styles/console-dialog';

type ServiceKind = 'llm' | 'stt' | 'tts';

interface ModelSelection {
  primary: string;
  selection: readonly string[];
  extras: readonly string[];
}

interface ProviderOption {
  value: string;
  label: string;
  serviceKinds: ServiceKind[];
}

const PROVIDER_OPTIONS: ProviderOption[] = [
  { value: 'openai', label: 'OpenAI', serviceKinds: ['llm', 'stt', 'tts'] },
  { value: 'anthropic', label: 'Anthropic', serviceKinds: ['llm'] },
  { value: 'moonshot', label: 'Moonshot (Kimi)', serviceKinds: ['llm'] },
  { value: 'google', label: 'Google', serviceKinds: ['llm', 'stt'] },
  {
    value: 'qwen',
    label: 'Alibaba Cloud Model Studio (Qwen)',
    serviceKinds: ['llm'],
  },
  { value: 'deepseek', label: 'DeepSeek', serviceKinds: ['llm'] },
  { value: 'zai', label: 'Z.ai (GLM)', serviceKinds: ['llm'] },
  { value: 'mistral', label: 'Mistral', serviceKinds: ['llm'] },
  { value: 'bedrock', label: 'AWS Bedrock', serviceKinds: ['llm'] },
  { value: 'azure', label: 'Azure OpenAI', serviceKinds: ['llm'] },
  { value: 'openrouter', label: 'OpenRouter', serviceKinds: ['llm'] },
  {
    value: 'openai-compatible',
    label: 'OpenAI-compatible',
    serviceKinds: ['llm', 'stt', 'tts'],
  },
  { value: 'custom', label: 'Custom', serviceKinds: ['llm', 'stt', 'tts'] },
];

/**
 * Base URLs we already know, prefilled when the provider is chosen. Empty
 * string means "the user has to supply it". OpenRouter has a fixed base URL,
 * so it is prefilled here and also defaulted server-side
 * (ai_model_provider.DEFAULT_PROVIDER_ENDPOINTS); the form still needs a value
 * because api_endpoint is a required field on submit.
 */
const PROVIDER_DEFAULT_ENDPOINTS: Record<string, string> = {
  openai: 'https://api.openai.com/v1',
  anthropic: 'https://api.anthropic.com/v1',
  google: 'https://generativelanguage.googleapis.com/v1beta',
  qwen: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
  deepseek: 'https://api.deepseek.com/v1',
  moonshot: 'https://api.moonshot.ai/v1',
  zai: 'https://api.z.ai/api/paas/v4',
  mistral: 'https://api.mistral.ai/v1',
  openrouter: 'https://openrouter.ai/api/v1',
  // Per-resource: https://<resource>.openai.azure.com
  azure: '',
  'openai-compatible': '',
  custom: '',
};

/**
 * Providers with no fixed model catalog: their models are listed from the
 * endpoint's own OpenAI-compatible GET /models. Fetching needs an endpoint, so
 * one must be present before we can ask; for providers with a known default
 * (OpenRouter) that is already satisfied without the user typing anything.
 */
const ENDPOINT_LISTED_PROVIDERS = ['openai-compatible', 'custom', 'openrouter'];

/**
 * Default AWS region prefilled for the bedrock provider. Bedrock model
 * availability is regional, so the region must be resolved before listing.
 */
const BEDROCK_DEFAULT_REGION = 'us-east-1';

/**
 * Shown as the Azure OpenAI api-version placeholder. Blank means the server
 * default; the gateway (services/azure_openai.py) also reads a version from a
 * pasted `?api-version=` URL.
 */
const AZURE_EXAMPLE_API_VERSION = '2024-10-21';

/** Read one string field of `meta_data.provider_runtime`, trimmed. */
function providerRuntimeString(
  metaData: Record<string, unknown> | undefined | null,
  key: string
): string {
  const runtime = metaData?.provider_runtime;
  if (!runtime || typeof runtime !== 'object') return '';
  const value = (runtime as Record<string, unknown>)[key];
  return typeof value === 'string' ? value.trim() : '';
}

const QWEN_SINGAPORE_KEY_URL =
  'https://modelstudio.console.alibabacloud.com/ap-southeast-1?tab=globalset#/efm/api_key';
const QWEN_BEIJING_KEY_URL = 'https://dashscope.console.aliyun.com/apiKey';
const QWEN_US_KEY_HELP_URL =
  'https://www.alibabacloud.com/help/en/model-studio/get-api-key';

/**
 * Hostname of an API endpoint. Substring matches on the raw URL are unsafe:
 * `dashscope-intl.aliyuncs.com` can appear in a path or as a prefix of another
 * host. Empty / unparseable endpoints are treated as omitted.
 */
function hostnameFromEndpoint(endpoint: string | undefined): string {
  if (!endpoint?.trim()) {
    return '';
  }
  const trimmed = endpoint.trim();
  try {
    const withScheme = /^[a-z][a-z0-9+.-]*:/i.test(trimmed)
      ? trimmed
      : `https://${trimmed}`;
    return (new URL(withScheme).hostname || '')
      .toLowerCase()
      .replace(/\.+$/, '');
  } catch {
    return '';
  }
}

function hostnameEqualsOrSuffix(host: string, expected: string): boolean {
  return host === expected || host.endsWith(`.${expected}`);
}

/**
 * Assemble the credential blob stored for a bedrock model. The gateway
 * (openai_gateway._bedrock_credential_kwargs) parses this JSON back into
 * litellm's aws_* kwargs, so the shape here is load-bearing.
 */
function buildBedrockCredentialBlob(creds: {
  bearerToken?: string;
  accessKeyId?: string;
  secretAccessKey?: string;
  sessionToken?: string;
}): string | undefined {
  if (creds.bearerToken?.trim()) {
    return JSON.stringify({
      aws_bearer_token_bedrock: creds.bearerToken.trim(),
    });
  }
  if (!creds.accessKeyId?.trim() || !creds.secretAccessKey?.trim()) {
    return undefined;
  }
  const payload: Record<string, string> = {
    aws_access_key_id: creds.accessKeyId.trim(),
    aws_secret_access_key: creds.secretAccessKey.trim(),
  };
  if (creds.sessionToken?.trim()) {
    payload.aws_session_token = creds.sessionToken.trim();
  }
  return JSON.stringify(payload);
}

/**
 * Human wording for the server's fixed fallback-reason vocabulary.
 *
 * Keys must stay in step with `AvailableModelsFallbackReason` in api.ts, which
 * mirrors the server's set. Anything unrecognized falls back to a generic
 * phrase rather than being rendered, so a server-side code can never put raw
 * upstream text on screen.
 */
const FALLBACK_REASON_LABELS: Record<string, string> = {
  timeout: 'timed out',
  network: 'network error',
  empty_response: 'empty response',
  unsupported: 'live listing not supported',
  missing_endpoint: 'no API endpoint configured',
  sdk_missing: 'provider SDK not installed',
  missing_key: 'no API key',
  auth: 'authentication failed',
  subscription_oauth:
    'subscription-billed credential: live listing is not queried server-side',
  unknown: 'provider unavailable',
};

/**
 * Reusable AI model add/edit dialog.
 *
 * Usage:
 *   <add-ai-model-modal
 *     ?open=${this.isOpen}
 *     .model=${modelToEdit}        <!-- null/undefined for "Add" mode -->
 *     @model-created=${handler}
 *       <!-- detail: { model, additionalModels, additionalModelsWarning? } -->
 *     @model-updated=${handler}     <!-- detail: { model } -->
 *     @close-modal=${handler}
 *   ></add-ai-model-modal>
 */
@customElement('add-ai-model-modal')
export class AddAIModelModal extends LitElement {
  static styles = [
    consoleDialogStyles,
    css`
      .provider-routing {
        border: 0;
        border-top: 1px solid var(--console-hairline);
        padding: var(--sl-spacing-medium) 0 0;
        margin: var(--sl-spacing-medium) 0 0;
        display: grid;
        gap: var(--sl-spacing-medium);
        min-width: 0;
      }
      .provider-routing legend {
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      .provider-routing p {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        margin: 0;
      }

      sl-dialog::part(panel) {
        width: 620px;
      }
      .form-grid {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 1rem;
      }
      @media (max-width: 767px) {
        sl-dialog[data-console-form] .form-grid {
          grid-template-columns: minmax(0, 1fr);
        }
      }
      .full-width {
        grid-column: 1 / -1;
      }
    `,
  ];

  @property({ type: Boolean, attribute: 'model-only' }) modelOnly = false;
  protected connectionId?: string;
  protected guided = false;

  /** Whether the dialog is open. */
  @property({ type: Boolean })
  open = false;

  /**
   * If provided, the dialog opens in "Edit" mode for this model.
   * Pass null / undefined for "Add" mode.
   */
  @property({ type: Object })
  model: AIModel | null = null;

  /** Enabled routes in this account, when opened from the Models page. */
  @property({ attribute: false })
  takenGatewayAliases: ReadonlySet<string> = new Set();

  // ── internal state ───────────────────────────────────

  @state() protected _currentModel: Partial<AIModel> = {};
  @state() protected _formError: string | null = null;
  @state() protected _isSubmitting = false;
  private _saveRevision = 0;
  @state() private _modelSuggestions: string[] = [];
  @state() private _isOtherModel = false;
  @state() private _manualFallbackTouched = false;
  @state() protected _isFetchingModels = false;
  @state() private _modelsFetchError: string | null = null;
  /** Where the current suggestions came from: null until a fetch completes. */
  @state() private _modelsSource: 'live' | 'fallback' | null = null;
  /** Short safe reason code accompanying a fallback listing. */
  @state() private _modelsFallbackReason: string | null = null;
  @state() private _modelsWarnings: string[] = [];
  private _bedrockDiscoveryRevision = 0;
  private _discoveryController?: AbortController;
  /**
   * Extra models to create alongside the primary one, all sharing the single
   * provider key entered on this form. Create-mode only.
   */
  @state() protected _additionalModelIds: string[] = [];
  @state() private _removedExtras = '';
  protected _reviewedModels?: ModelSelection;
  /** When true, register this model for Preloop gateway routing (requires upstream API key). */
  @state() protected _preloopGatewayEnabled = true;

  /**
   * The gateway needs upstream credentials, but saying so on a form nobody has
   * typed into yet is noise: the checkbox defaults to on, so the alert used to
   * be the first thing on a blank Add dialog. It waits until the operator has
   * left the API key field or pressed Save.
   */
  @state() private _apiKeyTouched = false;
  @state() private _saveAttempted = false;
  /** AWS credential inputs for the bedrock provider. */
  @state() private _bedrockAuth: 'iam' | 'api_key' = 'iam';
  @state() private _bedrockApiKey = '';
  @state() private _bedrockAccessKeyId = '';
  @state() private _bedrockSecretAccessKey = '';
  @state() private _bedrockSessionToken = '';
  @state() private _bedrockRegion = BEDROCK_DEFAULT_REGION;
  /** Azure OpenAI api-version and pricing base model (provider_runtime). */
  @state() private _azureApiVersion = '';
  @state() private _azureBaseModel = '';
  /**
   * Azure auth: a resource key, or Microsoft Entra ID tokens from the
   * server's workload or managed identity (provider_runtime.azure_auth).
   */
  @state() private _azureAuth: 'key' | 'entra' = 'key';
  @state() private _azureClientId = '';

  private get _isEditing(): boolean {
    return !!this.model;
  }

  protected get _isBedrock(): boolean {
    return this._currentModel.provider_name === 'bedrock';
  }

  private get _isAzure(): boolean {
    return this._currentModel.provider_name === 'azure';
  }

  /** True once enough AWS material is present to attempt a live listing. */
  protected get _bedrockCredsComplete(): boolean {
    return Boolean(
      (this._bedrockAuth === 'api_key'
        ? this._bedrockApiKey.trim()
        : this._bedrockAccessKeyId.trim() &&
          this._bedrockSecretAccessKey.trim()) && this._bedrockRegion.trim()
    );
  }

  private get _hasStoredBedrockCredentials(): boolean {
    const storedAuth =
      providerRuntimeString(this.model?.meta_data, 'auth_method') === 'api_key'
        ? 'api_key'
        : 'iam';
    return Boolean(
      this._isEditing &&
      this.model?.has_api_key &&
      this._bedrockAuth === storedAuth
    );
  }

  /** Azure with Entra ID: the server's identity replaces the key. */
  protected get _isAzureEntra(): boolean {
    return this._isAzure && this._azureAuth === 'entra';
  }

  protected get _canEnablePreloopGateway(): boolean {
    if (
      this._currentModel.model_kind === 'llm' &&
      (this._isAzureEntra || this.connectionId)
    ) {
      return true;
    }
    const apiKey = (this._currentModel.api_key || '').trim();
    const hasStoredKey = this._isBedrock
      ? this._hasStoredBedrockCredentials
      : Boolean(this._isEditing && this.model?.has_api_key);
    return (
      this._currentModel.model_kind === 'llm' &&
      (apiKey.length > 0 || hasStoredKey)
    );
  }

  private get _selectedServiceKind(): ServiceKind {
    return (this._currentModel.model_kind || 'llm') as ServiceKind;
  }

  /**
   * The providers offered for the selected service kind, plus whatever the
   * model already stores.
   *
   * Not every stored provider is one this dialog can create: `openai-codex` is
   * written by Codex onboarding and routes through the OpenAI Responses
   * passthrough (`backend/preloop/services/openai_responses_passthrough.py:75`,
   * `litellm_routing.py:58`). It has no entry in PROVIDER_OPTIONS, so editing
   * such a model opened the select empty and saving would have cleared the
   * provider. The stored value is appended as its own option so the select
   * preselects it and an edit that does not touch the provider keeps it.
   */
  private get _availableProviders(): ProviderOption[] {
    const serviceKind = this._selectedServiceKind;
    const offered = PROVIDER_OPTIONS.filter((provider) =>
      provider.serviceKinds.includes(serviceKind)
    );
    const stored = (this._currentModel.provider_name || '').trim();
    if (!stored || offered.some((provider) => provider.value === stored)) {
      return offered;
    }
    return [...offered, { value: stored, label: stored, serviceKinds: [] }];
  }

  // ── lifecycle ────────────────────────────────────────

  updated(changedProps: Map<string, unknown>) {
    if (changedProps.has('open') || changedProps.has('model')) {
      this._invalidateModelDiscovery();
      if (changedProps.has('open') && this.open) this._populateForm();
    }
  }

  disconnectedCallback() {
    this._invalidateModelDiscovery();
    super.disconnectedCallback();
  }

  /** Revoke ownership before aborting: even transports ignoring abort are safe. */
  protected _invalidateModelDiscovery() {
    const controller = this._discoveryController;
    this._discoveryController = undefined;
    controller?.abort();
    this._isFetchingModels = false;
  }

  // ── form helpers ─────────────────────────────────────

  protected _populateForm() {
    if (this.model) {
      this._currentModel = {
        ...this.model,
        model_kind: this.model.model_kind || 'llm',
      };
      const gw = this.model.meta_data?.gateway;
      if (gw && typeof gw === 'object' && 'enabled' in gw) {
        this._preloopGatewayEnabled = Boolean(
          (gw as { enabled?: boolean }).enabled
        );
      } else {
        this._preloopGatewayEnabled = true;
      }
    } else {
      this._currentModel = { model_kind: 'llm' };
      this._preloopGatewayEnabled = true;
    }
    this._modelSuggestions = [];
    this._isOtherModel = false;
    this._manualFallbackTouched = false;
    this._additionalModelIds = [];
    this._removedExtras = '';
    this._reviewedModels = undefined;
    this._formError = null;
    this._isSubmitting = false;
    this._apiKeyTouched = false;
    this._saveAttempted = false;
    this._isFetchingModels = false;
    this._modelsFetchError = null;
    this._modelsSource = null;
    this._modelsFallbackReason = null;
    this._modelsWarnings = [];
    this._resetBedrockFields();
    // Restore the persisted routing region so editing a model configured for
    // e.g. eu-west-1 does not silently re-route it to the default region on
    // save (the gateway reads the region from meta_data.provider_runtime).
    if (this.model) {
      const runtime = this.model.meta_data?.provider_runtime;
      const storedRegion =
        runtime && typeof runtime === 'object'
          ? (runtime as { region?: unknown }).region
          : undefined;
      if (typeof storedRegion === 'string' && storedRegion.trim()) {
        this._bedrockRegion = storedRegion.trim();
      }
      this._bedrockAuth =
        providerRuntimeString(this.model.meta_data, 'auth_method') === 'api_key'
          ? 'api_key'
          : 'iam';
      // Same for Azure: an edit must not drop the api-version the gateway
      // sends or the base model that prices a custom deployment name.
      this._azureApiVersion = providerRuntimeString(
        this.model.meta_data,
        'api_version'
      );
      this._azureBaseModel = providerRuntimeString(
        this.model.meta_data,
        'base_model'
      );
      this._azureAuth =
        providerRuntimeString(
          this.model.meta_data,
          'azure_auth'
        ).toLowerCase() === 'entra'
          ? 'entra'
          : 'key';
      this._azureClientId = providerRuntimeString(
        this.model.meta_data,
        'azure_client_id'
      );
    }
  }

  /** Clear the AWS credential inputs; editing falls back to "keep stored key". */
  protected _resetBedrockFields() {
    this._bedrockAuth = 'iam';
    this._bedrockApiKey = '';
    this._bedrockAccessKeyId = '';
    this._bedrockSecretAccessKey = '';
    this._bedrockSessionToken = '';
    this._bedrockRegion = BEDROCK_DEFAULT_REGION;
    this._azureApiVersion = '';
    this._azureBaseModel = '';
    this._azureAuth = 'key';
    this._azureClientId = '';
  }

  /** Invalidate in-flight discovery and clear state derived from its listing. */
  private _clearModelDiscovery() {
    this._invalidateModelDiscovery();
    this._bedrockDiscoveryRevision += 1;
    this._setModelSuggestions([]);
    this._modelsWarnings = [];
    this._modelsSource = null;
    this._modelsFallbackReason = null;
    this._modelsFetchError = null;
  }

  /**
   * Mirror the assembled AWS credential blob into `api_key` so submit,
   * gateway gating, and extra-model creation all keep working unchanged:
   * for bedrock the stored secret IS this JSON payload.
   */
  private _syncBedrockApiKey() {
    if (!this._isBedrock) return;
    this._clearModelDiscovery();
    this._currentModel.api_key =
      buildBedrockCredentialBlob({
        bearerToken:
          this._bedrockAuth === 'api_key' ? this._bedrockApiKey : undefined,
        accessKeyId:
          this._bedrockAuth === 'iam' ? this._bedrockAccessKeyId : undefined,
        secretAccessKey: this._bedrockSecretAccessKey,
        sessionToken: this._bedrockSessionToken,
      }) || undefined;
  }

  private _suggestGatewayAlias(
    modelId: string,
    taken = this.takenGatewayAliases
  ): string {
    const base = defaultGatewayAlias({
      provider_name: this._currentModel.provider_name,
      model_identifier: modelId,
    });
    if (!taken.has(base)) return base;
    let candidate = `${base}-api`;
    for (let n = 2; taken.has(candidate); n++) candidate = `${base}-api-${n}`;
    return candidate;
  }

  protected get _effectiveGatewayAlias(): string {
    return (
      this._gatewayAlias?.trim() ||
      this._suggestGatewayAlias(this._currentModel.model_identifier || '')
    );
  }

  private _renderGatewayAlias() {
    const { provider_name, model_identifier } = this._currentModel;
    if (
      this._selectedServiceKind !== 'llm' ||
      !this._preloopGatewayEnabled ||
      !provider_name ||
      !model_identifier
    )
      return null;

    const suggested = this._suggestGatewayAlias(model_identifier);
    return html`
      <sl-input
        class="full-width"
        label="Gateway alias"
        data-field="model_alias"
        .value=${this._gatewayAlias ?? suggested}
        placeholder=${suggested}
        ?disabled=${this._isSubmitting}
        @sl-input=${(event: Event) => {
          this._gatewayAlias = (event.target as SlInput).value;
        }}
        help-text=${
          this.takenGatewayAliases.has(defaultGatewayAlias(this._currentModel))
            ? 'Another model uses the default alias. Use this alias for API calls or choose a unique name.'
            : 'Use this unique name in gateway requests. The provider model ID stays the same.'
        }
      ></sl-input>
    `;
  }

  /**
   * @param modelIdOverride Build the gateway alias for this model id instead of
   *   the primary one. Used when creating extra models that share one key —
   *   each needs its own alias or they would all resolve to the same entry.
   */
  protected _buildMetaDataForSubmit(
    modelIdOverride?: string
  ): Record<string, unknown> {
    const existing =
      this._isEditing &&
      !modelIdOverride &&
      this.model?.meta_data &&
      typeof this.model.meta_data === 'object'
        ? { ...this.model.meta_data }
        : {};
    const provider = this._currentModel.provider_name;
    const modelId = modelIdOverride ?? this._currentModel.model_identifier;
    const modelKind = this._currentModel.model_kind || 'llm';
    const baseMeta: Record<string, unknown> = {
      ...existing,
      service_kind: modelKind,
    };
    if (!provider || !modelId) {
      return baseMeta;
    }
    if (provider === 'bedrock') {
      // The gateway reads the routing region from here
      // (openai_gateway._bedrock_region) when litellm needs aws_region_name.
      baseMeta.provider_runtime = {
        ...(baseMeta.provider_runtime as Record<string, unknown> | undefined),
        region: this._bedrockRegion.trim() || BEDROCK_DEFAULT_REGION,
        // Older/API-created secrets may have no auth metadata. Preserve that
        // absence on a no-op save rather than guessing the encrypted shape.
        ...(this._currentModel.api_key ||
        providerRuntimeString(this.model?.meta_data, 'auth_method')
          ? { auth_method: this._bedrockAuth }
          : {}),
      };
    }
    if (provider === 'azure') {
      // Read by the gateway (services/azure_openai.py and model_pricing.py).
      // Blank fields are removed so the server defaults apply.
      const runtime: Record<string, unknown> = {
        ...(baseMeta.provider_runtime as Record<string, unknown> | undefined),
      };
      const apiVersion = this._azureApiVersion.trim();
      const baseModel = this._azureBaseModel.trim();
      if (apiVersion) runtime.api_version = apiVersion;
      else delete runtime.api_version;
      if (baseModel) runtime.base_model = baseModel;
      else delete runtime.base_model;
      // Key mode is the default and leaves no auth keys behind; Entra ID
      // marks the model as using ambient (server identity) credentials.
      const clientId = this._azureClientId.trim();
      if (this._azureAuth === 'entra') {
        runtime.azure_auth = 'entra';
        runtime.ambient_credentials = true;
        if (clientId) runtime.azure_client_id = clientId;
        else delete runtime.azure_client_id;
      } else {
        delete runtime.azure_auth;
        delete runtime.ambient_credentials;
        delete runtime.azure_client_id;
      }
      baseMeta.provider_runtime = runtime;
    } else if (
      String(this.model?.provider_name || '').toLowerCase() === 'azure' &&
      baseMeta.provider_runtime &&
      typeof baseMeta.provider_runtime === 'object'
    ) {
      // An Azure model switched to another provider must not keep the
      // Azure-form keys: pricing reads base_model for any provider and
      // would price the new model from the old deployment's base model.
      // Only a switch away from Azure strips them, so a base_model set
      // through the API on, say, a Bedrock ARN survives an edit.
      const {
        api_version: _apiVersion,
        base_model: _baseModel,
        azure_auth: _azureAuth,
        azure_client_id: _azureClientId,
        ambient_credentials: _ambient,
        ...rest
      } = baseMeta.provider_runtime as Record<string, unknown>;
      baseMeta.provider_runtime = rest;
    }
    const gatewayEnabled =
      modelKind === 'llm' &&
      this._preloopGatewayEnabled &&
      this._canEnablePreloopGateway;
    // Editing a model must not discard the rest of its gateway block. `url`
    // is written by `preloop agents onboard` for runtimes that cannot reach
    // the default gateway host, and a saved edit that dropped it sent the
    // model's traffic somewhere else.
    const previousGateway =
      baseMeta.gateway &&
      typeof baseMeta.gateway === 'object' &&
      !Array.isArray(baseMeta.gateway)
        ? (baseMeta.gateway as Record<string, unknown>)
        : {};
    return {
      ...baseMeta,
      gateway: {
        ...previousGateway,
        enabled: gatewayEnabled,
        provider_adapter: 'preloop',
        model_alias: modelIdOverride
          ? this._suggestGatewayAlias(modelId, taken)
          : this._effectiveGatewayAlias,
      },
    };
  }

  /**
   * Read current input values directly from shadow DOM elements.
   *
   * Fields are located by their stable `data-field` attribute, never by the
   * visible label text: renaming or translating a label must not silently
   * stop a field from syncing into the submitted model.
   */
  protected _syncFormFromDom() {
    // A DOM read can catch a missed input event. Only an actual change
    // invalidates the listing and the extra models selected from it.
    let bedrockChanged = false;
    let listingChanged = false;
    let extras: string[] | undefined;
    let manual = false;
    const inputs = this.shadowRoot?.querySelectorAll('[data-field]') ?? [];
    for (const input of inputs) {
      const field = input.getAttribute('data-field');
      const val = (input as SlInput | SlSelect).value;
      if (field === 'additional_models') {
        extras = Array.isArray(val) ? val : [];
        continue;
      }
      if (typeof val !== 'string') continue;
      if (field === 'name') this._currentModel.name = val || undefined;
      else if (field === 'model_alias') {
        // Review also syncs the form. Keep an untouched suggestion linked to
        // the model ID if the person goes Back and chooses another model.
        if (val !== (this._gatewayAlias ?? (input as SlInput).placeholder))
          this._gatewayAlias = val;
      } else if (field === 'provider_name') {
        listingChanged ||= this._currentModel.provider_name !== val;
      } else if (field === 'api_endpoint' || field === 'api_key') {
        listingChanged ||= (this._currentModel[field] || '') !== val;
        if (val) this._currentModel[field] = val;
      } else if (field === 'bedrock_api_key') {
        bedrockChanged ||= this._bedrockApiKey !== val;
        this._bedrockApiKey = val || '';
      } else if (field === 'bedrock_access_key_id') {
        bedrockChanged ||= this._bedrockAccessKeyId !== val;
        this._bedrockAccessKeyId = val || '';
      } else if (field === 'bedrock_secret_access_key') {
        bedrockChanged ||= this._bedrockSecretAccessKey !== val;
        this._bedrockSecretAccessKey = val || '';
      } else if (field === 'bedrock_session_token') {
        bedrockChanged ||= this._bedrockSessionToken !== val;
        this._bedrockSessionToken = val || '';
      } else if (field === 'bedrock_region') {
        bedrockChanged ||= this._bedrockRegion !== val;
        this._bedrockRegion = val || BEDROCK_DEFAULT_REGION;
      } else if (field === 'azure_api_version') {
        this._azureApiVersion = val || '';
      } else if (field === 'azure_base_model') {
        this._azureBaseModel = val || '';
      } else if (field === 'azure_client_id') {
        this._azureClientId = val || '';
      } else if (field === 'model_selection') {
        if (val !== 'other' || !this._isOtherModel) {
          this._isOtherModel = val === 'other';
          this._currentModel.model_identifier = this._isOtherModel ? '' : val;
        }
      } else if (field === 'model_identifier') {
        this._currentModel.model_identifier = val || undefined;
        manual = true;
      }
    }
    if (this._isBedrock && bedrockChanged) this._syncBedrockApiKey();
    const serviceKindSelect = this.shadowRoot?.querySelector(
      'sl-select[data-field="model_kind"]'
    ) as SlSelect | null;
    if (serviceKindSelect?.value) {
      listingChanged ||= this._selectedServiceKind !== serviceKindSelect.value;
      this._currentModel.model_kind = serviceKindSelect.value as
        'llm' | 'stt' | 'tts';
    }
    if (listingChanged) this._clearModelDiscovery();
    this._reconcileAdditionalModels(manual ? [] : extras);
  }

  protected _handleClose() {
    this._invalidateModelDiscovery();
    this.dispatchEvent(new CustomEvent('close-modal'));
  }

  private _handleRequestClose(event: CustomEvent) {
    if (this.modelOnly) {
      this._handleClose();
      return;
    }
    const source = (event.detail as any).source;
    if (source === 'close-button' || !this._currentModel.provider_name) {
      this._handleClose();
    } else {
      event.preventDefault();
    }
  }

  // ── provider / model fetching ────────────────────────

  private async _handleProviderChange(e: Event) {
    if (this._isSubmitting) return;
    this._invalidateModelDiscovery();
    const provider = (e.target as SlSelect).value as string;
    if (!this._isEditing) this._gatewayAlias = null;

    this._currentModel = {
      ...this._currentModel,
      provider_name: provider,
      ...(this.guided ? { api_key: undefined } : {}),
      api_endpoint: PROVIDER_DEFAULT_ENDPOINTS[provider] || '',
      model_identifier: '',
    };

    // Bedrock uses its own credential inputs; start from a clean slate with
    // a usable default region so only key + secret are required.
    this._resetBedrockFields();
    if (provider === 'bedrock') {
      this._currentModel.api_endpoint = '';
      this._currentModel.api_key = undefined;
    }

    this._modelSuggestions = [];
    this._isOtherModel = false;
    this._manualFallbackTouched = false;
    this._additionalModelIds = [];
    this._removedExtras = '';
    this._modelsFetchError = null;
    this._modelsSource = null;
    this._modelsFallbackReason = null;
    this._modelsWarnings = [];
    this.requestUpdate();
    if (!this.guided && this._selectedServiceKind !== 'llm') {
      void this._fetchModelsForCurrentProvider();
    }
  }

  private _getProviderKeyUrl(provider: string | undefined): string {
    switch (provider) {
      case 'openai':
        return 'https://platform.openai.com/api-keys';
      case 'anthropic':
        return 'https://console.anthropic.com/settings/keys';
      case 'google':
        return 'https://aistudio.google.com/app/apikey';
      case 'qwen': {
        const host = hostnameFromEndpoint(this._currentModel.api_endpoint);
        if (
          hostnameEqualsOrSuffix(host, 'dashscope-intl.aliyuncs.com') ||
          hostnameEqualsOrSuffix(host, 'ap-southeast-1.maas.aliyuncs.com')
        ) {
          return QWEN_SINGAPORE_KEY_URL;
        }
        if (hostnameEqualsOrSuffix(host, 'dashscope-us.aliyuncs.com')) {
          return QWEN_US_KEY_HELP_URL;
        }
        return QWEN_BEIJING_KEY_URL;
      }
      case 'deepseek':
        return 'https://platform.deepseek.com/api_keys';
      case 'moonshot':
        return 'https://platform.moonshot.ai/console/api-keys';
      case 'zai':
        return 'https://z.ai/manage-apikey/apikey-list';
      case 'mistral':
        return 'https://console.mistral.ai/api-keys';
      case 'openrouter':
        return 'https://openrouter.ai/keys';
      case 'azure':
        return 'https://portal.azure.com/';
      case 'openai-compatible':
      case 'custom':
        return 'https://platform.openai.com/api-keys';
      default:
        return '';
    }
  }

  private _handleServiceKindChange(e: Event) {
    if (this._isSubmitting) return;
    this._invalidateModelDiscovery();
    const modelKind = (e.target as SlSelect).value as ServiceKind;
    if (!this._isEditing) this._gatewayAlias = null;
    const provider = this._currentModel.provider_name;
    const providerSupported = PROVIDER_OPTIONS.some(
      (option) =>
        option.value === provider && option.serviceKinds.includes(modelKind)
    );

    this._currentModel = {
      ...this._currentModel,
      model_kind: modelKind,
      provider_name: providerSupported ? provider : '',
      model_identifier: '',
    };
    if (modelKind !== 'llm') {
      this._preloopGatewayEnabled = false;
    }
    this._modelSuggestions = [];
    this._isOtherModel = false;
    this._manualFallbackTouched = false;
    this._additionalModelIds = [];
    this._removedExtras = '';
    this._modelsFetchError = null;
    this._modelsSource = null;
    this._modelsFallbackReason = null;
    this._modelsWarnings = [];
    this.requestUpdate();
    if (!this.guided && providerSupported && modelKind !== 'llm') {
      void this._fetchModelsForCurrentProvider();
    }
  }

  private async _fetchModelSuggestionsForProvider(
    provider: string,
    apiKey?: string,
    apiEndpoint?: string,
    awsAuth?: AwsDiscoveryAuth,
    aiModelId?: string,
    signal?: AbortSignal
  ): Promise<AvailableModelsResult> {
    return await getAvailableModelsForProvider(
      provider,
      apiKey,
      this._selectedServiceKind,
      apiEndpoint,
      awsAuth,
      aiModelId,
      signal
    );
  }

  private async _fetchModelsForCurrentProvider() {
    if (this._isSubmitting) return;
    this._invalidateModelDiscovery();
    if (!this._currentModel.provider_name) {
      this._setModelSuggestions([]);
      this._modelsFetchError = 'Select a provider first';
      return;
    }

    const provider = this._currentModel.provider_name;
    const storedModelId =
      this._isEditing && this.model?.id
        ? String(this.model.id)
        : this.connectionId;
    const hasStoredKey = this._isBedrock
      ? this._hasStoredBedrockCredentials
      : Boolean(this._isEditing && this.model?.has_api_key);
    // Bedrock authenticates with AWS credential fields, not a key/endpoint.
    let awsAuth: AwsDiscoveryAuth | undefined;
    if (provider === 'bedrock') {
      if (this._bedrockCredsComplete) {
        awsAuth = {
          ...(this._bedrockAuth === 'api_key'
            ? { bearerToken: this._bedrockApiKey.trim() }
            : {
                accessKeyId: this._bedrockAccessKeyId.trim(),
                secretAccessKey: this._bedrockSecretAccessKey.trim(),
                sessionToken: this._bedrockSessionToken.trim() || undefined,
              }),
          region: this._bedrockRegion.trim(),
        };
      } else if (hasStoredKey) {
        awsAuth = { region: this._bedrockRegion.trim() };
      } else {
        this._setModelSuggestions([]);
        this._modelsFetchError =
          'Enter the AWS Bedrock API key or IAM keys and region first, then fetch models';
        return;
      }
    }
    // A provider with a known base URL can be listed even if the field was
    // cleared: the default stands in, matching the server-side default.
    const apiEndpoint = this.connectionId
      ? ''
      : this._currentModel.api_endpoint?.trim() ||
        PROVIDER_DEFAULT_ENDPOINTS[provider] ||
        '';
    // These providers have no fixed catalog: the list comes from the
    // endpoint's own /models, so without an endpoint there is nothing to ask.
    if (
      !this.connectionId &&
      ENDPOINT_LISTED_PROVIDERS.includes(provider) &&
      !apiEndpoint
    ) {
      this._setModelSuggestions([]);
      this._modelsFetchError =
        'Enter the API endpoint first, then fetch models';
      return;
    }

    const controller = new AbortController();
    this._discoveryController = controller;
    const bedrockDiscoveryRevision = this._bedrockDiscoveryRevision;
    this._isFetchingModels = true;
    this._modelsFetchError = null;
    this._modelsSource = null;
    this._modelsFallbackReason = null;
    this._modelsWarnings = [];

    try {
      const typedKey = (this._currentModel.api_key || '').trim();
      const result = await this._fetchModelSuggestionsForProvider(
        provider,
        // Bedrock credentials travel via the dedicated aws_* body fields;
        // sending the stored JSON blob as api_key would be redundant.
        this._isBedrock ? undefined : typedKey || undefined,
        apiEndpoint,
        awsAuth,
        storedModelId,
        controller.signal
      );
      if (
        this._discoveryController !== controller ||
        provider !== this._currentModel.provider_name ||
        (provider === 'bedrock' &&
          bedrockDiscoveryRevision !== this._bedrockDiscoveryRevision)
      )
        return;
      this._setModelSuggestions(result.models);
      if (this._modelSuggestions.length) this._manualFallbackTouched = false;
      this._modelsWarnings = result.warnings || [];
      this._modelsSource = result.source;
      this._modelsFallbackReason =
        result.source === 'fallback' ? result.error || null : null;
      if (this._modelSuggestions.length === 0) {
        // missing_key and subscription_oauth are expected states with their
        // own provenance notices, not fetch failures.
        this._modelsFetchError =
          result.error === 'missing_key' ||
          result.error === 'subscription_oauth'
            ? null
            : `No ${this._selectedServiceKind.toUpperCase()} models available for this provider`;
      }
    } catch (error) {
      if (
        this._discoveryController !== controller ||
        provider !== this._currentModel.provider_name ||
        (provider === 'bedrock' &&
          bedrockDiscoveryRevision !== this._bedrockDiscoveryRevision)
      )
        return;
      if (!this.guided) console.error('Failed to fetch models:', error);
      this._setModelSuggestions([]);
      this._modelsSource = null;
      this._modelsFallbackReason = null;
      this._modelsWarnings = [];
      this._modelsFetchError = this.guided
        ? 'Check the provider and sign-in or enter the model ID.'
        : error instanceof Error
          ? error.message
          : 'Failed to fetch models';
    } finally {
      if (this._discoveryController === controller) {
        this._discoveryController = undefined;
        this._isFetchingModels = false;
      }
    }
  }

  private _setModelSuggestions(models: string[]): void {
    this._modelSuggestions = [
      ...new Set(models.map((id) => id.trim()).filter(Boolean)),
    ];
    const primary = this._currentModel.model_identifier?.trim();
    if (primary && !this._isAzure) {
      this._isOtherModel = !this._modelSuggestions.includes(primary);
    }
    this._reconcileAdditionalModels();
  }

  private _handleModelNameChange(e: Event) {
    const selectedValue = (e.target as SlSelect).value as string;
    if (selectedValue === 'other') {
      this._isOtherModel = true;
      this._currentModel.model_identifier = '';
    } else {
      this._isOtherModel = false;
      this._currentModel.model_identifier = selectedValue;
    }
    this._reconcileAdditionalModels();
    this.requestUpdate();
  }

  private _handleCustomModelInput(e: Event) {
    // Refresh clears the error that revealed this input. Keep it editable
    // without selecting Other if the next listing includes the typed ID.
    if (this._modelsFetchError && !this._modelSuggestions.length) {
      this._manualFallbackTouched = true;
    }
    this._currentModel = {
      ...this._currentModel,
      model_identifier: (e.target as SlInput).value,
    };
    this._reconcileAdditionalModels([]);
  }

  private _handleAdditionalModelsChange(e: Event) {
    const value = (e.target as SlSelect).value;
    this._removedExtras = '';
    this._reconcileAdditionalModels(Array.isArray(value) ? value : []);
  }

  /**
   * Models offered as extras: everything discovered for this provider except
   * the one already chosen as primary.
   */
  private get _additionalModelChoices(): string[] {
    const primary = this._currentModel.model_identifier?.trim();
    if (
      this._isEditing ||
      this._isOtherModel ||
      !primary ||
      !this._modelSuggestions.includes(primary)
    )
      return [];
    return this._modelSuggestions.filter((id) => id !== primary);
  }

  private _reconcileAdditionalModels(ids = this._additionalModelIds): void {
    if (!ids.length && !this._additionalModelIds.length) return;
    const choices = new Set(this._additionalModelChoices);
    const selected = [...new Set(ids.map((id) => id.trim()))].filter((id) =>
      choices.has(id)
    );
    const previous = this._additionalModelIds;
    if (
      previous.length === selected.length &&
      previous.every((id, i) => id === selected[i])
    )
      return;
    const removed = previous.filter((id) => !choices.has(id));
    if (removed.length) this._removedExtras = removed.join(', ');
    this._additionalModelIds = selected;
  }

  /** Capture the visible choices before Classic saves or the guide leaves Model. */
  protected _reviewModels(): ModelSelection {
    const picker = this.shadowRoot?.querySelector<SlSelect>(
      '[data-field="additional_models"]'
    );
    const visible = new Set(
      picker && !picker.hidden && Array.isArray(picker.value)
        ? picker.value
        : []
    );
    this._reconcileAdditionalModels(
      this._additionalModelIds.filter((id) => visible.has(id))
    );
    const selection = this._additionalModelIds;
    return {
      primary: this._currentModel.model_identifier?.trim() || '',
      selection,
      extras: [...selection],
    };
  }

  /** A reopened dialog owns a new selection, even for the same IDs. */
  private _ownsSelection(plan: ModelSelection): boolean {
    return (
      plan.selection === this._additionalModelIds &&
      plan.primary === this._currentModel.model_identifier?.trim() &&
      plan.extras.length === plan.selection.length &&
      plan.extras.every((id, i) => id === plan.selection[i])
    );
  }

  private _additionalModelsWarning(
    added: string[],
    incomplete: readonly string[],
    reason: 'skipped' | 'unconfirmed'
  ): string {
    const ids = incomplete.join(', ');
    const detail =
      reason === 'skipped'
        ? `Did not attempt ${ids} because the sign-in could not be reused.`
        : `Could not confirm ${ids}. Check Models before adding again.`;
    this._formError = `Added ${added.join(', ')}. ${detail}`;
    return this._formError;
  }

  /**
   * Create the extra selected models, each reusing the primary model's secret
   * so a single provider key backs all of them.
   *
   * A failure here must not look like a total failure: the primary model was
   * already created successfully, so we surface a partial-success message
   * rather than throwing.
   */
  private async _createAdditionalModels(
    primary: AIModel,
    plan: ModelSelection
  ): Promise<{
    additionalModels: AIModel[];
    additionalModelsWarning?: string;
  }> {
    const secretId = primary.credentials_secret_id;
    if (!plan.extras.length || !this._ownsSelection(plan))
      return { additionalModels: [] };
    if (!secretId) {
      return {
        additionalModels: [],
        additionalModelsWarning: this._additionalModelsWarning(
          [primary.model_identifier],
          plan.extras,
          'skipped'
        ),
      };
    }

    const created: AIModel[] = [];
    const failed: string[] = [];
    const taken = new Set(this.takenGatewayAliases);
    taken.add(gatewayAliasForModel(primary));

    for (const modelId of plan.extras) {
      if (!this._ownsSelection(plan)) break;
      try {
        const extra = await createAIModel({
          name: modelId,
          description: this._currentModel.description,
          provider_name: this._currentModel.provider_name,
          model_identifier: modelId,
          model_kind: this._currentModel.model_kind,
          api_endpoint: this._currentModel.api_endpoint,
          credentials_secret_id: secretId,
          is_default: false,
          meta_data: this._buildMetaDataForSubmit(modelId, taken),
          model_parameters: this._buildModelParametersForSubmit(),
        });
        created.push(extra);
        taken.add(gatewayAliasForModel(extra));
      } catch (error) {
        console.error(`Failed to create additional model ${modelId}:`, error);
        failed.push(modelId);
      }
    }

    if (failed.length && this._ownsSelection(plan)) {
      const added = [primary, ...created].map(
        (model) => model.model_identifier
      );
      const warning = this._additionalModelsWarning(
        added,
        failed,
        'unconfirmed'
      );
      return { additionalModels: created, additionalModelsWarning: warning };
    }
    return { additionalModels: created };
  }

  private get _isOpenRouter(): boolean {
    if (this._currentModel.provider_name?.toLowerCase() === 'openrouter')
      return true;
    try {
      const host = new URL(this._currentModel.api_endpoint || '').hostname;
      return host === 'openrouter.ai' || host.endsWith('.openrouter.ai');
    } catch {
      return false;
    }
  }

  private _buildModelParametersForSubmit():
    Record<string, unknown> | undefined {
    const parameters = this._currentModel.model_parameters;
    if (!parameters) return undefined;
    const result = { ...parameters };
    if (!this._isOpenRouter) delete result.provider;
    return result;
  }

  private _setRoutingPreference(key: string, value: unknown): void {
    const parameters = this._currentModel.model_parameters || {};
    const provider = {
      ...((parameters.provider as Record<string, unknown>) || {}),
    };
    if (value === undefined) delete provider[key];
    else provider[key] = value;
    this._currentModel = {
      ...this._currentModel,
      model_parameters: { ...parameters, provider },
    };
  }

  private _renderProviderRouting() {
    if (!this._isOpenRouter) return '';
    const provider = (this._currentModel.model_parameters?.provider ||
      {}) as Record<string, unknown>;
    return html`
      <fieldset class="provider-routing">
        <legend>Provider routing</legend>
        <p>
          Choose which hosts may serve this model. Saved preferences apply to
          every request. OpenRouter account settings also apply.
        </p>
        ${[
          ['only', 'Only these providers'],
          ['ignore', 'Never these providers'],
        ].map(
          ([key, label]) => html`
            <sl-input
              label=${label}
              data-routing=${key}
              help-text="Provider slugs separated by commas. Leave empty for no restriction."
              .value=${Array.isArray(provider[key]) ? (provider[key] as string[]).join(', ') : ''}
              ?disabled=${this._isSubmitting}
              @sl-input=${(event: Event) => {
                const values = (event.target as HTMLInputElement).value
                  .split(',')
                  .map((value) => value.trim())
                  .filter(Boolean);
                this._setRoutingPreference(
                  key,
                  values.length ? values : undefined
                );
              }}
            ></sl-input>
          `
        )}
        ${[
          ['data_collection', 'Deny data collection'],
          ['zdr', 'Zero data retention only'],
          ['allow_fallbacks', 'Allow fallbacks'],
        ].map(
          ([key, label]) => html`
            <sl-checkbox
              data-routing=${key}
              ?disabled=${this._isSubmitting}
              .checked=${key === 'data_collection' ? provider[key] === 'deny' : key === 'allow_fallbacks' ? provider[key] !== false : provider[key] === true}
              @sl-change=${(event: Event) => {
                const checked = (event.target as HTMLInputElement).checked;
                this._setRoutingPreference(
                  key,
                  key === 'data_collection'
                    ? checked
                      ? 'deny'
                      : 'allow'
                    : checked
                );
              }}
              >${label}</sl-checkbox
            >
          `
        )}
        <p>
          Fallbacks stay within your provider restrictions. For strict zero
          retention, also exclude Safety Retention in OpenRouter privacy
          settings.
        </p>
      </fieldset>
    `;
  }

  // ── submit ───────────────────────────────────────────

  /** Keep the visible listing stable through the primary and all extras. */
  private _beginSave(): () => void {
    const revision = ++this._saveRevision;
    this._isSubmitting = true;
    this._invalidateModelDiscovery();
    return () => {
      // An earlier dialog can finish after a reopened one starts saving.
      if (revision === this._saveRevision) this._isSubmitting = false;
    };
  }

  protected async _handleFormSubmit(e: Event) {
    e.preventDefault();
    if (this._isSubmitting) return;
    this._formError = null;
    this._saveAttempted = true;

    // Sync values from DOM in case event handlers missed a mutation
    this._syncFormFromDom();

    // Shared required-field guard. Only `api_endpoint` is provider-specific:
    // Bedrock has no HTTP endpoint (the region travels in meta_data instead).
    if (
      !this._currentModel.name ||
      !this._currentModel.provider_name ||
      !this._currentModel.model_identifier
    ) {
      this._formError = 'Please fill in all required fields';
      return;
    }
    if (this._isBedrock) {
      // Blank credential fields on an edited model mean "keep the stored key".
      const hasStoredBedrockKey = this._hasStoredBedrockCredentials;
      if (!hasStoredBedrockKey && !this._bedrockCredsComplete) {
        this._formError =
          'Please fill in the AWS Bedrock API key or IAM keys and region';
        return;
      }
    } else if (!this._currentModel.api_endpoint && !this.connectionId) {
      this._formError = 'Please fill in all required fields';
      return;
    }

    if (
      this._currentModel.model_kind === 'llm' &&
      this._preloopGatewayEnabled &&
      !this._canEnablePreloopGateway
    ) {
      this._formError =
        'Preloop gateway routing needs upstream API credentials. Enter an API key or turn off gateway routing.';
      return;
    }

    const finishSave = this._beginSave();

    try {
      // Build the payload from form-managed fields only. Spreading the whole
      // model would echo stored credential bookkeeping (credential_type,
      // credentials_secret_id, credentials_backend_type, ...) back into the
      // update schema, whose validator rejects inline + external credential
      // fields together, breaking every edit. A key is sent only when the
      // user typed a new one; blank means "keep the existing key".
      const typedApiKey = this._isAzureEntra
        ? ''
        : (this._currentModel.api_key || '').trim();
      const payload: Record<string, unknown> = {
        name: this._currentModel.name,
        description: this._currentModel.description,
        provider_name: this._currentModel.provider_name,
        model_identifier: this._currentModel.model_identifier,
        model_kind: this._currentModel.model_kind,
        // Bedrock has no HTTP endpoint; region travels in meta_data.
        api_endpoint: this._isBedrock ? null : this._currentModel.api_endpoint,
        is_default: this._currentModel.is_default,
        meta_data: this._buildMetaDataForSubmit(),
        model_parameters: this._buildModelParametersForSubmit(),
        ...(typedApiKey ? { api_key: typedApiKey } : {}),
      };
      if (this._isEditing) {
        const updated = await updateAIModel(
          this._currentModel.id!,
          payload,
          this.modelOnly
        );
        this.dispatchEvent(
          new CustomEvent('model-updated', {
            detail: { model: updated },
            bubbles: true,
            composed: true,
          })
        );
      } else {
        const selection = this.guided
          ? this._reviewedModels
          : this._reviewModels();
        if (!selection || !this._ownsSelection(selection)) {
          this._formError =
            'The model selection changed. Go back and review it again.';
          return;
        }
        const created = await createAIModel(payload, this.connectionId);
        const extras = await this._createAdditionalModels(created, selection);
        this.dispatchEvent(
          new CustomEvent('model-created', {
            detail: { model: created, ...extras },
            bubbles: true,
            composed: true,
          })
        );
      }
      if (!this.guided) this._handleClose();
    } catch (error) {
      if (this.guided || this.modelOnly) {
        this._formError =
          error instanceof Error && /alias.*already/i.test(error.message)
            ? this.guided
              ? 'This gateway alias is already in use. Go back and choose a different alias.'
              : 'This gateway alias is already in use. Choose a different alias.'
            : 'Could not save this model. Check the provider and sign-in.';
        return;
      }
      this._formError =
        error instanceof Error
          ? error.message
          : 'Failed to save model. Please try again.';
      console.error('Failed to save model:', error);
    } finally {
      finishSave();
    }
  }

  // ── render ───────────────────────────────────────────

  private _renderBedrockDiscoveryWarnings() {
    if (!this._isBedrock) return html``;
    return html`
      ${
        this._modelsWarnings.includes('bedrock_inference_profiles_unavailable')
          ? html`<sl-alert variant="warning" open style="margin-top: 0.5rem;">
              Inference profiles could not be listed. Check credentials and
              grant bedrock:ListInferenceProfiles, then refresh. You can also
              paste a profile ID or ARN from AWS Bedrock &gt; Cross-region
              inference.
            </sl-alert>`
          : ''
      }
      ${
        this._modelsWarnings.includes('bedrock_inference_profile_required')
          ? html`<sl-alert variant="warning" open style="margin-top: 0.5rem;">
              Some models are hidden because they require an inference profile
              and no active matching profile was found. Check Cross-region
              inference in AWS Bedrock for the selected region, then paste the
              profile ID or ARN here.
            </sl-alert>`
          : ''
      }
    `;
  }

  /**
   * Non-blocking provenance notice for the model list. Fallback listings say
   * so, with a short safe reason; live listings get a subtle count. Never
   * renders raw upstream text. There is no bundled catalog, so a fallback
   * means the picker is empty until the user retries or types an id.
   */
  private _renderModelsProvenanceNotice() {
    if (this._modelsSource === 'fallback') {
      if (this._modelsFallbackReason === 'subscription_oauth') {
        // Not a failure: subscription-billed OAuth credentials (e.g. Claude
        // Code) are never used for server-initiated provider calls, so the
        // list shows what the account catalog already knows.
        return html`
          <div
            class="models-provenance-notice"
            style="color: var(--sl-color-neutral-600); font-size: 0.875rem; margin-top: 0.5rem;"
          >
            This model uses a subscription-billed credential, so the live
            provider listing is not queried server-side. Showing models already
            in this account's catalog; new ones appear as agents use them. You
            can also enter any model id via Other...
          </div>
        `;
      }
      if (this._modelsFallbackReason === 'missing_key') {
        return html`
          <div
            class="models-provenance-notice"
            style="color: var(--sl-color-neutral-600); font-size: 0.875rem; margin-top: 0.5rem;"
          >
            Enter an API key and fetch again for this provider's live list. When
            editing, refresh uses the stored key. You can also enter any model
            id via Other...
          </div>
        `;
      }
      const reason =
        FALLBACK_REASON_LABELS[this._modelsFallbackReason || ''] ||
        'provider unavailable';
      return html`
        <div
          class="models-provenance-notice"
          style="color: var(--sl-color-warning-700); font-size: 0.875rem; margin-top: 0.5rem;"
        >
          Could not fetch the live model list (${reason}). You can still enter
          any model id via Other...
        </div>
      `;
    }
    if (this._modelsSource === 'live' && this._modelSuggestions.length > 0) {
      return html`
        <div
          class="models-provenance-notice"
          style="color: var(--console-meta-color); font-size: 0.8125rem; margin-top: 0.5rem;"
        >
          Fetched ${this._modelSuggestions.length} models
        </div>
      `;
    }
    return html``;
  }

  /**
   * Azure OpenAI has no model listing: the operator names the deployment.
   * The deployment name is the model identifier the gateway routes to
   * (`azure/<deployment>`). The fetch button is hidden for Azure, so the
   * suggestion picker below never renders and this input is the only one.
   */
  private _renderAzureDeploymentInput() {
    return html`
      <sl-input
        class="full-width"
        label="Deployment name"
        data-field="model_identifier"
        placeholder="The deployment name, not the model name"
        .value=${this._currentModel.model_identifier || ''}
        @sl-input=${this._handleCustomModelInput}
        ?disabled=${this._isSubmitting}
      >
        <div slot="help-text">
          Azure portal &gt; your resource &gt; Model deployments. Requests go to
          this deployment.
        </div>
      </sl-input>
    `;
  }

  /** Key or Entra ID auth for Azure, stored in provider_runtime. */
  private _renderAzureAuthChoice() {
    return html`
      <div class="full-width">
        <sl-radio-group
          label="Authentication"
          name="azure_auth"
          data-testid="azure-auth"
          .value=${this._azureAuth}
          @sl-change=${(e: Event) => {
            const value = (e.target as HTMLInputElement).value;
            this._azureAuth = value === 'entra' ? 'entra' : 'key';
            this.requestUpdate();
          }}
          ?disabled=${this._isSubmitting}
        >
          <sl-radio value="key">API key</sl-radio>
          <sl-radio value="entra">Microsoft Entra ID</sl-radio>
        </sl-radio-group>
        ${
          this._isAzureEntra
            ? html`
                <div
                  style="font-size: 0.875rem; color: var(--sl-color-neutral-600); margin-top: 0.35rem;"
                >
                  No key needed. The Preloop server authenticates with its
                  workload identity, managed identity or AZURE_CLIENT_* client
                  credentials. That identity needs the Cognitive Services OpenAI
                  User role on the resource.
                </div>
                <sl-input
                  label="Identity client id (optional)"
                  data-field="azure_client_id"
                  .value=${this._azureClientId}
                  @sl-input=${(e: Event) => {
                    this._azureClientId = (e.target as HTMLInputElement).value;
                    this.requestUpdate();
                  }}
                  placeholder="Client id of a user-assigned identity"
                  ?disabled=${this._isSubmitting}
                  style="margin-top: 0.5rem;"
                >
                  <div slot="help-text">
                    Blank uses the default identity of the server.
                  </div>
                </sl-input>
              `
            : ''
        }
      </div>
    `;
  }

  /** api-version and pricing base model, stored in provider_runtime. */
  private _renderAzureFields() {
    return html`
      <sl-input
        label="API version"
        data-field="azure_api_version"
        .value=${this._azureApiVersion}
        @sl-input=${(e: Event) => {
          this._azureApiVersion = (e.target as HTMLInputElement).value;
          this.requestUpdate();
        }}
        placeholder=${AZURE_EXAMPLE_API_VERSION}
        ?disabled=${this._isSubmitting}
      >
        <div slot="help-text">
          e.g. ${AZURE_EXAMPLE_API_VERSION}, or v1 for the v1 API. Blank uses
          the server default.
        </div>
      </sl-input>
      <sl-input
        label="Base model (for pricing)"
        data-field="azure_base_model"
        .value=${this._azureBaseModel}
        @sl-input=${(e: Event) => {
          this._azureBaseModel = (e.target as HTMLInputElement).value;
          this.requestUpdate();
        }}
        placeholder="gpt-4o-mini"
        ?disabled=${this._isSubmitting}
      >
        <div slot="help-text">
          The model behind the deployment. Prices a deployment whose name is not
          a catalog model.
        </div>
      </sl-input>
    `;
  }

  protected nameField(): ReturnType<typeof html> {
    return html`
      <sl-input
        class="full-width"
        label="Name"
        data-field="name"
        .value=${this._currentModel.name || ''}
        @sl-input=${(e: Event) => {
          this._currentModel.name = (e.target as HTMLInputElement).value;
          this.requestUpdate();
        }}
        ?disabled=${this._isSubmitting}
      ></sl-input>
    `;
  }
  protected providerFields(): ReturnType<typeof html> {
    return html`
      <sl-select
        label="Type"
        data-field="model_kind"
        .value=${this._currentModel.model_kind || 'llm'}
        @sl-change=${this._handleServiceKindChange}
        ?disabled=${this._isSubmitting}
      >
        <sl-option value="llm">Inference / chat</sl-option>
        <sl-option value="stt">Speech to text</sl-option>
        <sl-option value="tts">Text to speech</sl-option>
      </sl-select>

      <sl-select
        label="Provider"
        data-field="provider_name"
        .value=${this._currentModel.provider_name || ''}
        @sl-change=${this._handleProviderChange}
        ?disabled=${this._isSubmitting}
      >
        ${this._availableProviders.map(
          (provider) => html`
            <sl-option value=${provider.value}>${provider.label}</sl-option>
          `
        )}
      </sl-select>
    `;
  }
  protected authFields(): ReturnType<typeof html> {
    return html`
      ${
        this._isBedrock
          ? html`
              <sl-select
                label="Authentication"
                .value=${this._bedrockAuth}
                ?disabled=${this._isSubmitting}
                @sl-change=${(e: Event) => {
                  this._bedrockAuth = (e.target as HTMLSelectElement).value as
                    'iam' | 'api_key';
                  this._bedrockApiKey = '';
                  this._bedrockAccessKeyId = '';
                  this._bedrockSecretAccessKey = '';
                  this._bedrockSessionToken = '';
                  this._syncBedrockApiKey();
                }}
              >
                <sl-option value="api_key">Bedrock API key</sl-option>
                <sl-option value="iam">IAM access keys</sl-option>
              </sl-select>
              ${
                this._bedrockAuth === 'api_key'
                  ? html`
                      <sl-input
                        type="password"
                        ?password-toggle=${!this.guided}
                        label="Bedrock API Key"
                        data-field="bedrock_api_key"
                        .value=${this._bedrockApiKey}
                        ?disabled=${this._isSubmitting}
                        placeholder=${this._isEditing ? 'Leave blank to keep existing key' : ''}
                        @sl-input=${(e: Event) => {
                          this._bedrockApiKey = (
                            e.target as HTMLInputElement
                          ).value;
                          this._syncBedrockApiKey();
                        }}
                      >
                        <div slot="help-text">
                          Generate a key in the AWS Bedrock console Quickstart.
                          Use the same AWS region. Short-term keys expire.
                        </div>
                      </sl-input>
                    `
                  : html`
                      <sl-input
                        label="AWS Access Key ID"
                        data-field="bedrock_access_key_id"
                        .value=${this._bedrockAccessKeyId}
                        @sl-input=${(e: Event) => {
                          this._bedrockAccessKeyId = (
                            e.target as HTMLInputElement
                          ).value;
                          this._syncBedrockApiKey();
                          this.requestUpdate();
                        }}
                        placeholder=${
                          this._isEditing
                            ? 'Leave blank to keep existing key'
                            : ''
                        }
                        ?disabled=${this._isSubmitting}
                      >
                        <div slot="help-text">
                          IAM credentials with Bedrock access. Find them in the
                          AWS console under IAM &gt; Access keys.
                        </div>
                      </sl-input>
                      <sl-input
                        type="password"
                        ?password-toggle=${!this.guided}
                        label="AWS Secret Access Key"
                        data-field="bedrock_secret_access_key"
                        .value=${this._bedrockSecretAccessKey}
                        @sl-input=${(e: Event) => {
                          this._bedrockSecretAccessKey = (
                            e.target as HTMLInputElement
                          ).value;
                          this._syncBedrockApiKey();
                          this.requestUpdate();
                        }}
                        placeholder=${
                          this._isEditing
                            ? 'Leave blank to keep existing key'
                            : ''
                        }
                        ?disabled=${this._isSubmitting}
                      ></sl-input>
                      <sl-input
                        type="password"
                        ?password-toggle=${!this.guided}
                        label="AWS Session Token"
                        data-field="bedrock_session_token"
                        .value=${this._bedrockSessionToken}
                        @sl-input=${(e: Event) => {
                          this._bedrockSessionToken = (
                            e.target as HTMLInputElement
                          ).value;
                          this._syncBedrockApiKey();
                          this.requestUpdate();
                        }}
                        placeholder="Optional, for temporary credentials"
                        ?disabled=${this._isSubmitting}
                      ></sl-input>
                    `
              }
              <sl-input
                label="AWS region"
                data-field="bedrock_region"
                .value=${this._bedrockRegion}
                @sl-input=${(e: Event) => {
                  this._bedrockRegion = (e.target as HTMLInputElement).value;
                  this._clearModelDiscovery();
                  this.requestUpdate();
                }}
                placeholder=${BEDROCK_DEFAULT_REGION}
                ?disabled=${this._isSubmitting}
              >
                <div slot="help-text">
                  Use the same region where your Bedrock API key was generated
                  and where the model or inference profile is available. Refresh
                  models after changing the region.
                </div>
              </sl-input>
            `
          : html`
              <sl-input
                class="full-width"
                label="API URL"
                data-field="api_endpoint"
                .value=${this._currentModel.api_endpoint || ''}
                @sl-input=${(e: Event) => {
                  this._clearModelDiscovery();
                  this._currentModel.api_endpoint = (
                    e.target as HTMLInputElement
                  ).value;
                  this.requestUpdate();
                }}
                ?disabled=${this._isSubmitting}
              >
                ${
                  this._currentModel.provider_name === 'qwen'
                    ? html`
                        <div slot="help-text">
                          Default is China (Beijing):
                          https://dashscope.aliyuncs.com/compatible-mode/v1.
                          International (Singapore):
                          https://dashscope-intl.aliyuncs.com/compatible-mode/v1.
                          US:
                          https://dashscope-us.aliyuncs.com/compatible-mode/v1.
                          Workspace URLs ending in
                          .maas.aliyuncs.com/compatible-mode/v1 are also
                          supported. Keys are not interchangeable across
                          regions.
                        </div>
                      `
                    : this._isAzure
                      ? html`
                          <div slot="help-text">
                            The resource endpoint from the Azure portal (Keys
                            and Endpoint), e.g.
                            https://my-resource.openai.azure.com. A pasted
                            deployment URL is reduced to this root.
                          </div>
                        `
                      : ''
                }
              </sl-input>
              ${this._isAzure ? this._renderAzureAuthChoice() : ''}
              <sl-input
                class="full-width"
                type="password"
                ?password-toggle=${!this.guided}
                label="API key"
                ?hidden=${this._isAzureEntra}
                data-field="api_key"
                .value=${this._currentModel.api_key || ''}
                @sl-input=${(e: Event) => {
                  this._clearModelDiscovery();
                  this._currentModel.api_key = (
                    e.target as HTMLInputElement
                  ).value;
                  this.requestUpdate();
                }}
                @sl-blur=${() => {
                  this._apiKeyTouched = true;
                }}
                placeholder=${
                  this._isEditing ? 'Leave blank to keep existing key' : ''
                }
                ?disabled=${this._isSubmitting}
              >
                ${
                  !this._isEditing &&
                  this._getProviderKeyUrl(this._currentModel.provider_name)
                    ? html`
                        <div slot="help-text">
                          Enter your API key to fetch available models.
                          <a
                            href=${this._getProviderKeyUrl(
                              this._currentModel.provider_name
                            )}
                            target="_blank"
                            rel="noopener noreferrer"
                            >Get your API key here.</a
                          >
                        </div>
                      `
                    : html`
                        <div slot="help-text">
                          ${
                            this._isEditing
                              ? ''
                              : 'Enter your API key to fetch available models'
                          }
                        </div>
                      `
                }
              </sl-input>
              ${this._isAzure ? this._renderAzureFields() : ''}
            `
      }
    `;
  }
  protected modelFields(): ReturnType<typeof html> {
    return html` <div class="full-width">
        <sl-checkbox
          .checked=${this._preloopGatewayEnabled}
          @sl-change=${(e: Event) => {
            const el = e.target as unknown as { checked: boolean };
            this._preloopGatewayEnabled = Boolean(el.checked);
            this.requestUpdate();
          }}
          ?disabled=${
            this._isSubmitting || this._currentModel.model_kind !== 'llm'
          }
        >
          Route inference through the Preloop gateway (OpenAI-compatible
          /openai/v1)
        </sl-checkbox>
        <div
          style="font-size: 0.875rem; color: var(--sl-color-neutral-600); margin-top: 0.35rem;"
        >
          ${
            this._currentModel.model_kind !== 'llm'
              ? html`STT/TTS models are used directly for server audio fallback.`
              : this._currentModel.provider_name &&
                  this._currentModel.model_identifier
                ? html`Gateway alias
                    <code
                      >${String(
                        this._currentModel.provider_name
                      ).toLowerCase()}/${
                        this._currentModel.model_identifier
                      }</code
                    >`
                : // Nothing to say yet on a fresh form: the alias appears
                  // as soon as the provider and model id are chosen.
                  ''
          }
          ${
            this._currentModel.model_kind === 'llm' &&
            !this._canEnablePreloopGateway &&
            this._preloopGatewayEnabled &&
            (this._apiKeyTouched || this._saveAttempted)
              ? html`
                  <sl-alert variant="warning" open style="margin-top: 0.5rem;">
                    Add an API key (or keep an existing one when editing) to
                    enable gateway routing.
                  </sl-alert>
                `
              : ''
          }
        </div>
      </div>

      ${
        this._isBedrock
          ? html`<div class="full-width" style="font-size: 0.875rem;">
              Some Bedrock models require an inference profile: an AWS ID that
              routes requests to the model in its supported regions. Fetch
              models to select a model ID or profile. To find a profile
              yourself, open AWS Bedrock &gt; Cross-region inference in the same
              region, select the model, and copy its profile ID or ARN. Check
              the profile's destination regions before choosing it. Listing a
              model does not verify your permission to invoke it.
            </div>`
          : ''
      }
      ${this._isAzure ? this._renderAzureDeploymentInput() : ''}
      <div class="full-width" ?hidden=${this._isAzure}>
        <!-- A secondary action at natural width: full width made it read
                 as the primary action of the form. -->
        <sl-button
          @click=${this._fetchModelsForCurrentProvider}
          ?loading=${this._isFetchingModels}
          ?disabled=${this._isSubmitting || this._isFetchingModels}
        >
          ${
            this._modelSuggestions.length > 0
              ? 'Refresh models'
              : 'Fetch models from provider'
          }
        </sl-button>
        <div role="alert" aria-atomic="true">
          ${
            this._modelsFetchError
              ? html`
                  <div
                    style="color: var(--sl-color-danger-600); font-size: 0.875rem; margin-top: 0.5rem;"
                  >
                    ${this._modelsFetchError}
                  </div>
                `
              : ''
          }
        </div>
        <div role="status" aria-atomic="true">
          ${this._renderModelsProvenanceNotice()}
        </div>
        ${this._renderBedrockDiscoveryWarnings()}
      </div>

      ${
        this._modelSuggestions.length > 0
          ? html`
              <sl-select
                class="full-width"
                data-field="model_selection"
                label=${this._isBedrock ? 'Model ID or inference profile ID / ARN' : 'Model Name / ID'}
                .value=${
                  this._isOtherModel
                    ? 'other'
                    : this._currentModel.model_identifier || ''
                }
                @sl-change=${this._handleModelNameChange}
                ?disabled=${this._isSubmitting}
              >
                ${repeat(
                  this._modelSuggestions,
                  (s) => s,
                  (s) => html`<sl-option value="${s}">${s}</sl-option>`
                )}
                <sl-option value="other">Other...</sl-option>
              </sl-select>

              ${when(
                this._isOtherModel,
                () => html`
                  <sl-input
                    class="full-width"
                    label=${this._isBedrock ? 'Model ID or inference profile ID / ARN' : 'Custom Model Name / ID'}
                    data-field="model_identifier"
                    placeholder="Enter custom model name"
                    .value=${this._currentModel.model_identifier || ''}
                    @sl-input=${this._handleCustomModelInput}
                    ?disabled=${this._isSubmitting}
                  ></sl-input>
                `
              )}
              ${when(
                this._additionalModelChoices.length > 0,
                () => html`
                  <sl-select
                    class="full-width"
                    label="Also add (optional)"
                    data-field="additional_models"
                    max-options-visible="0"
                    multiple
                    clearable
                    .value=${this._additionalModelIds}
                    @sl-change=${this._handleAdditionalModelsChange}
                    ?disabled=${this._isSubmitting}
                    help-text="Add more models from this provider. They all reuse the same API key you entered above. Each is created as a separate model entry, managed on its own."
                  >
                    ${repeat(
                      this._additionalModelChoices,
                      (s) => s,
                      (s) => html`<sl-option value="${s}">${s}</sl-option>`
                    )}
                  </sl-select>
                `
              )}
            `
          : (this.guided && !this._isAzure) ||
              this._modelsFetchError ||
              this._manualFallbackTouched ||
              this._isBedrock ||
              this._isOtherModel
            ? html`
                <sl-input
                  class="full-width"
                  label=${this._isBedrock ? 'Model ID or inference profile ID / ARN' : 'Model Name / ID'}
                  data-field="model_identifier"
                  placeholder="Enter model name manually"
                  .value=${this._currentModel.model_identifier || ''}
                  @sl-input=${this._handleCustomModelInput}
                  ?disabled=${this._isSubmitting}
                  help-text=${
                    this._isBedrock
                      ? 'Paste an inference profile ID or ARN if AWS requires one. A bare model ID works only when AWS supports on-demand invocation.'
                      : this.guided
                        ? 'Choose a catalog entry or enter the exact model ID.'
                        : 'Could not fetch models. You can enter the model name manually.'
                  }
                ></sl-input>
              `
            : ''
      }
      ${when(
        this._removedExtras,
        () => html`
          <div class="full-width" role="status" style="overflow-wrap: anywhere">
            Removed from Also add · ${this._removedExtras}
          </div>
        `
      )}
      ${this._renderGatewayAlias()} ${this._renderProviderRouting()}`;
  }
  render() {
    if (!this.open) return html``;

    return html`
      <sl-dialog
        label="${this._isEditing ? 'Edit model' : 'Add model'}"
        .open=${this.open}
        @sl-request-close=${this._handleRequestClose}
      >
        ${when(
          this._formError,
          () => html`
            <sl-alert variant="danger" open>
              <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
              <strong>Error:</strong> ${this._formError}
            </sl-alert>
          `
        )}
        <div class="form-grid">
          ${this.nameField()}${this.providerFields()}${this.authFields()}${this.modelFields()}
        </div>
        ${
          this.modelOnly && this._currentModel.model_kind === 'llm'
            ? modelAccess(
                this._effectiveGatewayAlias,
                this._preloopGatewayEnabled
              )
            : ''
        }
        <sl-button
          slot="footer"
          @click=${this._handleClose}
          ?disabled=${this._isSubmitting}
          >Cancel</sl-button
        >
        <sl-button
          slot="footer"
          variant="primary"
          @click=${this._handleFormSubmit}
          ?loading=${this._isSubmitting}
          ?disabled=${this._isSubmitting}
          >Save</sl-button
        >
      </sl-dialog>
    `;
  }
}
