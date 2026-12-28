import { pageFrameStyles } from '../../../styles/page-frame';
import { pinControl, readPinOptions } from '../../../components/pin-view';
import '../../../components/issue-key';
import type { IssueKey } from '../../../components/issue-key';
import {
  ConsoleWindowedList,
  type ConsoleRow,
} from '../../../components/console-windowed-list';
import {
  consoleSessionReady,
  currentConsoleSession,
} from '../../../console-session';
import { ConsolePager } from '../../../console-paging';
import { REST_API_PREFIX } from '../../../api-path';
import { hasPermission } from '../../../permissions';
import { keyFacts, readKeyFacts } from './key-facts';
import { fetchWithAuth } from '../../../api';
import {
  SettingsSections,
  settingsStyles,
  settingsBadge,
} from './settings-sections';
import { isNewConsole } from '../../../utils/console-preferences';
import { consoleHref } from '../../../console-route-aliases';
import {
  apiKeyDisplayName,
  apiKeySearchQuery,
} from '../../../utils/api-key-name';
import { ConsoleStatus } from '../../../controllers/console-status';
import { tableScrollStyles } from '../../../styles/table-scroll';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { relativeTime } from '../../../utils/relative-time';
import { customElement, state } from 'lit/decorators.js';
import {
  getApiKeysPage,
  createApiKey,
  deleteApiKey,
  getApprovalWorkflows,
  getApiKeyGovernance,
  getFeatures,
  getTools,
  updateApiKeyGovernance,
} from '../../../api';
import type { ApiKey, SubjectGovernanceConfig } from '../../../types';
import type { AccessRuleSummary } from '../../../components/governance-rule-set-editor';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import type SlMenuItem from '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '../../../components/governance-rule-set-editor.ts';
import '../../../components/budget-policy-editor.ts';
import '../../../components/resource-actions.ts';
import '../../../components/list-selection.ts';
import {
  ListSelectionController,
  confirmBulkAction,
  type BulkAction,
} from '../../../components/list-selection';
import { confirmDialog, showToast } from '../../../components/confirm-dialog';
import consoleStyles from '../../../styles/console-styles.css?inline';
import {
  ListTable,
  dataTableStyles,
  listTableStyles,
  renderDataTableToolbar,
  renderHeaderColumnPicker,
} from '../../../table';
import type { ListColumn, ListQuery } from '../../../table';
import '../../../table/data-table';
import { parseUTCDate } from '../../../utils/date';
import { unifiedWebSocketManager } from '../../../services/unified-websocket-manager';
import {
  normalizeScopedToolRules,
  serializeScopedToolRules,
  type ScopedToolRules,
} from '../../../utils/scoped-governance';
import type { FormRequest } from '../../../services/console-form';
import { consoleDialogStyles } from '../../../styles/console-dialog';
import '../../../components/refused-attempts';
import '../../../components/view-header';
import '../../../components/tool-set-binding';
import { toolSetRequest, type ToolSet } from '../../../services/tool-sets';

interface GovernanceToolDefinition {
  name: string;
  description?: string;
  schema?: Record<string, unknown>;
}

/**
 * The key inventory with a selection box at the start of each row, as the
 * old table had. The box rides in the row annotation so the shared list
 * keeps its window, anchors and focus.
 */
@customElement('api-key-inventory-list')
export class ApiKeyInventoryList extends ConsoleWindowedList<ApiKey> {
  static styles = [
    ...ConsoleWindowedList.styles,
    css`
      .name {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
      }
      .name a {
        flex: 1;
        min-width: 0;
      }
      .name .pick {
        order: -1;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        min-width: 32px;
        min-height: 32px;
        margin: 0;
        cursor: pointer;
      }
      @media (max-width: 767px), (pointer: coarse) {
        .name .pick {
          min-width: 44px;
          min-height: 44px;
        }
      }
    `,
    pageFrameStyles,
  ];
}

@customElement('api-keys-view')
export class ApiKeysView extends LitElement {
  @state() private sets: ToolSet[] | null = null;
  private readonly sections = new SettingsSections(this, 'Integrations');
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state()
  private apiKeys: ApiKey[] = [];

  /** Keys matching the search and retired filter, across every page. */
  @state()
  private serverTotal: number | null = null;

  /** Retired keys matching the search, or null when the server sent none. */
  @state()
  private retiredCount: number | null = null;

  @state()
  private isLoading = true;

  @state()
  private error: string | null = null;

  @state()
  private isCreateModalOpen = false;

  @state()
  private isShowKeyModalOpen = false;

  @state()
  private newKeyName = '';

  @state()
  private newKeyExpiry = 'never';

  @state()
  private newKeyExpiryLabel = 'Never';

  @state()
  private newlyCreatedKey: ApiKey | null = null;

  /** Feedback for the one-time key dialog's Copy button. */
  @state()
  private keyCopyStatus: 'idle' | 'copied' | 'manual' = 'idle';

  @state()
  private isSelectOpen = false;

  @state()
  private createError: string | null = null;

  @state()
  private governanceKeyId: string | null = null;

  @state()
  private governanceKeyName = '';

  @state()
  private governanceAllowedModels = '';

  @state()
  private governanceModelBudgets = '{}';

  @state()
  private governanceToolRules = '{}';

  @state()
  private scopedToolRules: ScopedToolRules = {};

  @state()
  private toolCatalog: GovernanceToolDefinition[] = [];

  @state()
  private approvalWorkflows: any[] = [];

  @state()
  private featureFlags: { [key: string]: boolean | string[] } = {};

  @state()
  private governanceToolToAdd = '';

  @state()
  private governanceCustomToolName = '';

  @state()
  private governanceError: string | null = null;

  /**
   * Revoked and expired keys are history, not credentials. An account that
   * mints a key per flow run accumulates dozens of them and they push the
   * long-lived keys off the first screen, so they stay behind a footer until
   * the operator asks for them.
   */
  @state()
  private showAllKeys = false;

  @state()
  private liveActivity: Record<
    string,
    { modelCalls: number; toolCalls: number; lastActivityAt: string | null }
  > = {};

  private unsubscribeRealtime?: () => void;

  /**
   * Multi-select for the key table. Only keys that can still sign a request
   * are selectable: a revoked key has nothing left to revoke.
   */
  readonly selection = new ListSelectionController<ApiKey>(this, {
    idOf: (key) => key.id,
    selectable: (key) => !this.isRetired(key),
  });

  /** Columns, sort, search, density and page size for the key table. */
  readonly table = new ListTable<ApiKey>(this, {
    listId: 'api-keys',
    getRowId: (key) => key.id,
    // 25 a page keeps the list within three viewports at 1440x900 (#1585),
    // and the server sends only that page (#1694).
    mode: 'server',
    pageSize: 25,
    defaultSorting: [{ id: 'created', desc: true }],
    onQueryChange: (query) => void this.fetchApiKeys(query),
    url: true,
    columns: this.keyColumns(),
  });

  async connectedCallback() {
    super.connectedCallback();
    this.shell = this.parentElement;
    this.shell?.addEventListener('console-page-changed', this.routeChanged);
    await this.routeChanged();
  }

  private shell: HTMLElement | null = null;
  private activeFrame?: boolean;
  private routeChanged = async (): Promise<void> => {
    const session = await consoleSessionReady();
    if (!this.isConnected) return;
    const frame = isNewConsole();
    if (this.sections.landing || this.activeFrame !== frame)
      this.stopInventory();
    if (this.sections.landing || this.activeFrame === frame) return;
    this.activeFrame = frame;
    this.requestUpdate();
    void toolSetRequest<ToolSet[]>()
      .then((sets) => {
        if (
          this.isConnected &&
          this.activeFrame === frame &&
          currentConsoleSession() === session
        )
          this.sets = sets;
      })
      .catch(() => {
        this.sets = null;
      });
    if (isNewConsole()) {
      const options = readPinOptions('keys');
      this.keyState = options.state || 'active';
      this.sort = options.sort || '-created';
      this.startInventory();
    } else await this.fetchApiKeys();
    if (this.isConnected && this.activeFrame === frame) this.connectRealtime();
  };

  disconnectedCallback(): void {
    this.shell?.removeEventListener('console-page-changed', this.routeChanged);
    this.stopInventory();
    super.disconnectedCallback();
  }

  private stopInventory(): void {
    this.activeFrame = undefined;
    this.apiKeys = [];
    this.selection.clear();
    this.sets = null;
    this.unsubscribeRealtime?.();
    this.unsubscribeRealtime = undefined;
    this.pager?.disconnect();
    this.pager = undefined;
    this.fetchRequest++;
  }

  /** Server sort keys for the sortable columns. */
  private static readonly SERVER_SORTS: Record<string, string> = {
    name: 'name',
    created: 'created',
    expires: 'expires',
  };

  /** Bumped per request so a slow page never overwrites a newer one. */
  private fetchRequest = 0;

  /**
   * Fetch the page the table is on. Only the page in view is transferred;
   * search, sort and the retired filter run on the server (#1694).
   */
  async fetchApiKeys(query: ListQuery = this.table.query) {
    if (this.pager && isNewConsole()) {
      currentConsoleSession()?.cache.invalidate(
        'api-keys',
        'api-keys.count',
        'settings:API keys',
        'api-key'
      );
      return this.pager.refresh();
    }
    const request = ++this.fetchRequest;
    this.isLoading = true;
    this.error = null;
    const sorted = query.sorting[0];
    const sortKey = sorted ? ApiKeysView.SERVER_SORTS[sorted.id] : undefined;
    try {
      const page = await getApiKeysPage({
        limit: query.pageSize || 25,
        offset: query.offset,
        search: query.search ? apiKeySearchQuery(query.search) : undefined,
        includeRetired: this.showAllKeys,
        sort: sortKey ? `${sorted!.desc ? '-' : ''}${sortKey}` : '-created',
      });
      if (request !== this.fetchRequest) return;
      const pageSize = query.pageSize || 25;
      if (page.items.length === 0 && page.total > 0 && query.offset > 0) {
        // The last key on this page was deleted or revoked: step back to the
        // last page that still has keys. Changing the page refetches.
        this.table.setPageIndex(
          Math.max(0, Math.ceil(page.total / pageSize) - 1)
        );
        return;
      }
      this.apiKeys = page.items;
      this.serverTotal = page.total;
      this.retiredCount = page.retired;
    } catch (error) {
      if (request !== this.fetchRequest) return;
      this.error =
        error instanceof Error ? error.message : 'Failed to fetch API keys';
    } finally {
      if (request === this.fetchRequest) this.isLoading = false;
    }
  }

  /** Shows or hides retired keys; the server filters, so this refetches. */
  private setShowAllKeys(show: boolean): void {
    this.showAllKeys = show;
    if (this.table.pageIndex !== 0) {
      // Resetting the page fires onQueryChange, which refetches.
      this.table.setPageIndex(0);
      return;
    }
    void this.fetchApiKeys();
  }

  private async fetchGovernanceEditorContext(): Promise<void> {
    try {
      const [tools, workflows, features] = await Promise.all([
        getTools(),
        getApprovalWorkflows(),
        getFeatures(),
      ]);
      this.toolCatalog = (tools || []).map((tool: any) => ({
        name: tool.name,
        description: tool.description,
        schema:
          tool.schema && typeof tool.schema === 'object'
            ? tool.schema
            : undefined,
      }));
      this.approvalWorkflows = workflows || [];
      this.featureFlags = features?.features || {};
    } catch (error) {
      console.error('Failed to load governance editor context:', error);
    }
  }

  private connectRealtime(): void {
    const unsubscribe = unifiedWebSocketManager.subscribe(
      'gateway_activity',
      (message) => this.handleGatewayActivity(message)
    );
    this.unsubscribeRealtime = () => unsubscribe();
    void unifiedWebSocketManager.connect();
  }

  private handleGatewayActivity(message: any): void {
    const payload = message?.payload ?? {};
    const keyId = payload.api_key_id;
    if (!keyId || !this.apiKeys.some((key) => key.id === keyId)) {
      return;
    }
    currentConsoleSession()?.cache.invalidate('api-keys', 'api-key');
    const type = message?.type;
    const previous = this.liveActivity[keyId] ?? {
      modelCalls: 0,
      toolCalls: 0,
      lastActivityAt: null,
    };
    const next = {
      modelCalls: previous.modelCalls + (type === 'model_gateway_call' ? 1 : 0),
      toolCalls: previous.toolCalls + (type === 'mcp_call' ? 1 : 0),
      lastActivityAt:
        payload.timestamp ??
        payload.last_activity_at ??
        previous.lastActivityAt ??
        new Date().toISOString(),
    };
    this.liveActivity = {
      ...this.liveActivity,
      [keyId]: next,
    };
    this.apiKeys = this.apiKeys.map((key) =>
      key.id !== keyId
        ? key
        : {
            ...key,
            activity_status: 'active_now',
            last_activity_at: next.lastActivityAt,
            last_used_at: next.lastActivityAt ?? key.last_used_at,
            recent_model_calls:
              (key.recent_model_calls ?? 0) +
              (type === 'model_gateway_call' ? 1 : 0),
            recent_tool_calls:
              (key.recent_tool_calls ?? 0) + (type === 'mcp_call' ? 1 : 0),
          }
    );
  }

  private isRevoked(key: ApiKey): boolean {
    return key.activity_status === 'revoked';
  }

  private isExpired(key: ApiKey): boolean {
    if (!key.expires_at) return false;
    return parseUTCDate(key.expires_at).getTime() <= Date.now();
  }

  /** Whether the key can no longer sign a request. */
  private isRetired(key: ApiKey): boolean {
    return this.isRevoked(key) || this.isExpired(key);
  }

  private getActivityVariant(key: ApiKey): string {
    if (this.isRevoked(key)) return 'danger';
    if (this.isExpired(key)) return 'neutral';
    if (key.activity_status === 'active_now') return 'success';
    if (key.activity_status === 'recently_active') return 'success';
    return 'neutral';
  }

  private getActivityLabel(key: ApiKey): string {
    if (this.isRevoked(key)) return 'Revoked';
    if (this.isExpired(key)) return 'Expired';
    if (key.activity_status === 'active_now') return 'Active now';
    if (key.activity_status === 'recently_active') return 'Recently active';
    return 'Idle';
  }

  private visibleKeys(): ApiKey[] {
    if (this.showAllKeys) return this.apiKeys;
    // The server already leaves retired keys out; a key that expired since
    // the page loaded is dropped here too.
    return this.apiKeys.filter((key) => !this.isRetired(key));
  }

  private hiddenKeyCount(): number {
    return (
      this.retiredCount ??
      this.apiKeys.filter((key) => this.isRetired(key)).length
    );
  }

  /**
   * Prunes the selection to the keys this pass paints, before the bulk bar is
   * built. Doing it here rather than inside `render` keeps the bar's count and
   * the table's checkboxes from ever disagreeing by one pass.
   */
  protected willUpdate(): void {
    if (isNewConsole() && this.pager) {
      this.selection.setItems(this.apiKeys);
      return;
    }
    const visible = this.isLoading || this.error ? [] : this.visibleKeys();
    this.table.data = visible;
    this.table.totalRows = Math.max(
      visible.length,
      (this.serverTotal ?? visible.length) -
        (this.apiKeys.length - visible.length)
    );
    this.selection.setItems(this.table.rows);
  }

  private keyColumns(): Array<ListColumn<ApiKey>> {
    const day = (value?: string | null) =>
      value ? parseUTCDate(value).getTime() : 0;
    const lastActivity = (key: ApiKey) =>
      key.last_activity_at || key.last_used_at || '';
    const usage = (key: ApiKey) =>
      (key.recent_model_calls ?? 0) + (key.recent_tool_calls ?? 0);
    return [
      {
        id: 'name',
        header: 'Name',
        hideable: false,
        value: (key) => key.name,
        cell: (key) =>
          html`<div class="key-name">
            <a href=${consoleHref(`/console/settings/api-keys/${key.id}`)}
              >${apiKeyDisplayName(key.name).name}</a
            >
            ${
              key.managed_agent_id
                ? html`<sl-badge class="chip" pill variant="neutral"
                    >Agent</sl-badge
                  >`
                : ''
            }
          </div>`,
      },
      {
        id: 'tool_set',
        header: 'Tool set',
        cell: (key) =>
          html`<tool-set-binding
            .sets=${this.sets}
            .value=${key.tool_set_id || ''}
            .path=${'/keys/' + key.id}
            @binding-changed=${(e: CustomEvent<string>) => {
              key.tool_set_id = e.detail || null;
            }}
          ></tool-set-binding>`,
      },
      {
        id: 'status',
        header: 'Status',
        cell: (key) =>
          html`<sl-badge
            class="chip"
            pill
            variant=${this.getActivityVariant(key)}
          >
            ${this.getActivityLabel(key)}
          </sl-badge>`,
      },
      {
        id: 'created',
        header: 'Created',
        sort: 'number',
        value: (key) => day(key.created_at),
        searchText: () => '',
        cell: (key) => relativeTime(key.created_at),
      },
      {
        id: 'last_activity',
        header: 'Last activity',
        cell: (key) => relativeTime(lastActivity(key), 'Never'),
      },
      {
        id: 'usage',
        header: 'Recent usage',
        cell: (key) =>
          html`${usage(key)} (${key.recent_model_calls ?? 0} model /
          ${key.recent_tool_calls ?? 0} tool)`,
      },
      {
        id: 'expires',
        header: 'Expires',
        sort: 'number',
        // "Never" sorts after every date, descending first.
        value: (key) =>
          key.expires_at ? day(key.expires_at) : Number.MAX_SAFE_INTEGER,
        searchText: () => '',
        cell: (key) => relativeTime(key.expires_at, 'Never'),
      },
    ];
  }

  /** Retired keys can be removed from the history. */
  private rowActionsFor(key: ApiKey) {
    const retired = this.isRetired(key);
    return [
      {
        id: retired ? 'delete' : 'revoke',
        label: retired ? 'Delete key' : 'Revoke key',
        icon: 'trash',
        variant: 'danger' as const,
        onClick: () => this.handleDeleteApiKey(key, retired),
      },
    ];
  }

  private get isClientSetup(): boolean {
    return (
      new URLSearchParams(window.location.search).get('purpose') ===
      'mcp_client'
    );
  }

  async handleCreateApiKey() {
    if (!this.newKeyName) {
      return;
    }

    this.createError = null;
    const trimmedName = this.newKeyName.trim();
    if (!trimmedName) {
      this.createError = 'Please enter a name for your key.';
      return;
    }

    const existingNames = new Set(
      this.apiKeys.map((k) => k.name.trim().toLowerCase())
    );
    if (existingNames.has(trimmedName.toLowerCase())) {
      this.createError = 'API key with this name already exists.';
      return;
    }

    let expires_at: string | null = null;
    if (this.newKeyExpiry !== 'never') {
      const now = new Date();
      const days = parseInt(this.newKeyExpiry.replace('days', ''));
      now.setDate(now.getDate() + days);
      expires_at = now.toISOString();
    }

    try {
      const newKey = await createApiKey(
        trimmedName,
        expires_at,
        this.isClientSetup ? 'mcp_client' : undefined
      );
      this.newlyCreatedKey = newKey;
      this.keyCopyStatus = 'idle';
      this.isCreateModalOpen = false;
      this.isShowKeyModalOpen = true;
      this.newKeyName = ''; // Reset for next time
      this.newKeyExpiry = 'never'; // Reset for next time
      this.newKeyExpiryLabel = 'Never'; // Reset for next time
      await this.fetchApiKeys();
    } catch (error) {
      this.createError =
        error instanceof Error ? error.message : 'Failed to create API key';
    }
  }

  private async handleDeleteApiKey(
    key: ApiKey,
    retired: boolean
  ): Promise<void> {
    const verb = retired ? 'Delete' : 'Revoke';
    const confirmed = await confirmDialog({
      title: `${verb} API key`,
      message: `${verb} "${key.name}"?`,
      detail: retired
        ? 'This permanently deletes the retired key and its credential record.'
        : 'Anything still authenticating with this key stops working immediately. This cannot be undone.',
      confirmLabel: `${verb} key`,
      variant: 'danger',
    });
    if (!confirmed) {
      return;
    }
    try {
      await deleteApiKey(key.id);
      showToast(retired ? 'Key deleted.' : 'Key revoked.', 'success');
      await this.fetchApiKeys();
    } catch (error) {
      showToast(
        error instanceof Error
          ? error.message
          : 'The key could not be removed.',
        'danger'
      );
    }
  }

  /** The only bulk action a key has: revoke. */
  private get bulkActions(): BulkAction[] {
    return [
      {
        id: 'revoke',
        label: 'Revoke',
        icon: 'trash',
        variant: 'danger',
      },
    ];
  }

  /**
   * Revokes every selected key, one DELETE each with the shared bound.
   *
   * There is no batch endpoint and a transaction would be the wrong shape
   * here: each key is independent, and a single failure must not silently
   * un-revoke the keys that already went.
   */
  private async handleBulkRevoke(): Promise<void> {
    const keys = this.selection.selectedItems;
    if (keys.length === 0) return;
    const confirmed = await confirmBulkAction({
      title: keys.length === 1 ? 'Revoke API key' : 'Revoke API keys',
      message: `Revoke ${keys.length} ${keys.length === 1 ? 'key' : 'keys'}?`,
      names: keys.map((key) => key.name),
      detail:
        'Anything still authenticating with these keys stops working immediately. This cannot be undone.',
      confirmLabel: keys.length === 1 ? 'Revoke key' : 'Revoke keys',
      variant: 'danger',
    });
    if (!confirmed) return;

    await this.selection.run(
      'revoke',
      keys.map((key) => ({ id: key.id, name: key.name })),
      (key) => deleteApiKey(key.id),
      { verb: 'revoke', verbPast: 'revoked', noun: 'key' }
    );
    await this.fetchApiKeys();
  }

  private async openGovernanceDialog(key: ApiKey): Promise<void> {
    this.governanceError = null;
    this.governanceKeyId = key.id;
    this.governanceKeyName = key.name;
    try {
      const [response] = await Promise.all([
        getApiKeyGovernance(key.id),
        this.fetchGovernanceEditorContext(),
      ]);
      this.governanceAllowedModels = response.config.allowed_models.join(', ');
      this.governanceModelBudgets = JSON.stringify(
        response.config.model_budgets || {},
        null,
        2
      );
      this.scopedToolRules = normalizeScopedToolRules(
        response.config.tool_rules
      );
      this.governanceToolRules = JSON.stringify(
        response.config.tool_rules || {},
        null,
        2
      );
    } catch (error) {
      this.governanceError =
        error instanceof Error
          ? error.message
          : 'Failed to load API key governance';
    }
  }

  private async saveGovernance(): Promise<void> {
    if (!this.governanceKeyId) {
      return;
    }
    this.governanceError = null;
    try {
      const config: SubjectGovernanceConfig = {
        allowed_models: this.governanceAllowedModels
          .split(',')
          .map((value) => value.trim())
          .filter(Boolean),
        model_budgets: JSON.parse(this.governanceModelBudgets || '{}'),
        tool_rules: serializeScopedToolRules(this.scopedToolRules),
      };
      const response = await updateApiKeyGovernance(
        this.governanceKeyId,
        config
      );
      this.governanceAllowedModels = response.config.allowed_models.join(', ');
      this.governanceModelBudgets = JSON.stringify(
        response.config.model_budgets || {},
        null,
        2
      );
      this.scopedToolRules = normalizeScopedToolRules(
        response.config.tool_rules
      );
      this.governanceToolRules = JSON.stringify(
        response.config.tool_rules || {},
        null,
        2
      );
    } catch (error) {
      this.governanceError =
        error instanceof Error
          ? error.message
          : 'Failed to update API key governance';
    }
  }

  private getGovernanceTool(toolName: string): GovernanceToolDefinition | null {
    return (
      this.toolCatalog.find((tool) => tool.name === toolName.trim()) ?? null
    );
  }

  private getAvailableGovernanceTools(): GovernanceToolDefinition[] {
    const configured = new Set(Object.keys(this.scopedToolRules));
    return this.toolCatalog.filter((tool) => !configured.has(tool.name));
  }

  private addGovernanceToolScope(): void {
    const toolName = (
      this.governanceCustomToolName.trim() || this.governanceToolToAdd.trim()
    ).trim();
    if (!toolName || this.scopedToolRules[toolName]) {
      return;
    }
    this.scopedToolRules = {
      ...this.scopedToolRules,
      [toolName]: [],
    };
    this.governanceToolToAdd = '';
    this.governanceCustomToolName = '';
    this.governanceToolRules = JSON.stringify(
      serializeScopedToolRules(this.scopedToolRules),
      null,
      2
    );
  }

  private removeGovernanceToolScope(toolName: string): void {
    const nextRules = { ...this.scopedToolRules };
    delete nextRules[toolName];
    this.scopedToolRules = nextRules;
    this.governanceToolRules = JSON.stringify(
      serializeScopedToolRules(nextRules),
      null,
      2
    );
  }

  private saveScopedToolRule(
    toolName: string,
    existingRule: AccessRuleSummary | null,
    formData: {
      action: 'allow' | 'deny' | 'require_approval';
      condition_expression: string | null;
      condition_type: 'simple' | 'cel';
      description: string | null;
      is_enabled: boolean;
      approval_workflow_id: string | null;
    }
  ): void {
    const currentRules = [...(this.scopedToolRules[toolName] || [])].sort(
      (left, right) => left.priority - right.priority
    );
    const nextRules = existingRule
      ? currentRules.map((rule) =>
          rule.id === existingRule.id ? { ...rule, ...formData } : rule
        )
      : [
          ...currentRules,
          {
            id: `scoped:${toolName}:${Date.now()}:${currentRules.length}`,
            priority: currentRules.length,
            ...formData,
          },
        ];
    this.scopedToolRules = {
      ...this.scopedToolRules,
      [toolName]: nextRules.map((rule, index) => ({
        ...rule,
        priority: index,
      })),
    };
    this.governanceToolRules = JSON.stringify(
      serializeScopedToolRules(this.scopedToolRules),
      null,
      2
    );
  }

  private deleteScopedToolRule(toolName: string, ruleId: string): void {
    const nextRules = (this.scopedToolRules[toolName] || [])
      .filter((rule) => rule.id !== ruleId)
      .map((rule, index) => ({
        ...rule,
        priority: index,
      }));
    this.scopedToolRules = {
      ...this.scopedToolRules,
      [toolName]: nextRules,
    };
    this.governanceToolRules = JSON.stringify(
      serializeScopedToolRules(this.scopedToolRules),
      null,
      2
    );
  }

  private reorderScopedToolRules(
    toolName: string,
    reorderedRules: { id: string; priority: number }[]
  ): void {
    const priorities = new Map(
      reorderedRules.map((rule) => [rule.id, rule.priority] as const)
    );
    const nextRules = [...(this.scopedToolRules[toolName] || [])]
      .map((rule) => ({
        ...rule,
        priority: priorities.get(rule.id) ?? rule.priority,
      }))
      .sort((left, right) => left.priority - right.priority)
      .map((rule, index) => ({
        ...rule,
        priority: index,
      }));
    this.scopedToolRules = {
      ...this.scopedToolRules,
      [toolName]: nextRules,
    };
    this.governanceToolRules = JSON.stringify(
      serializeScopedToolRules(this.scopedToolRules),
      null,
      2
    );
  }

  private async refreshGovernanceWorkflows(): Promise<void> {
    try {
      this.approvalWorkflows = await getApprovalWorkflows();
    } catch (error) {
      console.error('Failed to refresh approval routes:', error);
      this.governanceError =
        error instanceof Error
          ? error.message
          : 'Failed to refresh approval routes';
    }
  }

  /**
   * `navigator.clipboard` only exists in secure contexts, so a self-hosted
   * console served over plain HTTP has none.
   */
  private _clipboardAvailable(): boolean {
    return typeof navigator.clipboard?.writeText === 'function';
  }

  private _keyField(): (HTMLElement & { select: () => void }) | null {
    return this.renderRoot.querySelector('sl-input.key-field');
  }

  private async _copyKey() {
    const key = this.newlyCreatedKey?.key;
    if (!key) return;
    if (this._clipboardAvailable()) {
      try {
        await navigator.clipboard.writeText(key);
        this.keyCopyStatus = 'copied';
        return;
      } catch (error) {
        console.warn('Clipboard write failed, falling back:', error);
      }
    }
    // Select the key so Ctrl/Cmd+C copies it, and try the legacy copy
    // command, which still works without a secure context.
    const field = this._keyField();
    field?.focus();
    field?.select();
    let copied = false;
    try {
      copied = document.execCommand('copy');
    } catch {
      copied = false;
    }
    this.keyCopyStatus = copied ? 'copied' : 'manual';
  }

  private _closeKeyDialog() {
    this.isShowKeyModalOpen = false;
    this.keyCopyStatus = 'idle';
  }

  /** The key is shown once: only the deliberate close controls dismiss it. */
  private _guardKeyDialogClose(event: CustomEvent<{ source: string }>) {
    if (event.detail?.source !== 'close-button') {
      event.preventDefault();
    }
  }

  /** Open Create API key for the person, with nothing sent. */
  async openConsoleForm({ id, signal }: FormRequest): Promise<void> {
    if (id !== 'key.issue' || signal.aborted || !isNewConsole()) return;
    await this.updateComplete;
    if (signal.aborted) return;
    this.renderRoot.querySelector<IssueKey>('issue-key')?.show(signal);
  }

  private _handleExpirySelect(e: CustomEvent) {
    const item = e.detail.item as SlMenuItem;
    this.newKeyExpiry = item.value;
    this.newKeyExpiryLabel = item.textContent?.trim() ?? 'Never';
  }

  private pager?: ConsolePager<ApiKey>;
  private query = '';
  private keyState = 'active';
  private sort = '-created';

  private startInventory(): void {
    const session = currentConsoleSession();
    if (!session?.enabled) return;
    this.pager?.disconnect();
    this.error = null;
    this.apiKeys = [];
    const filters = { q: apiKeySearchQuery(this.query), state: this.keyState };
    const sort = this.sort;
    const url = REST_API_PREFIX + '/auth/api-keys/inventory';
    const read = async (
      path: string,
      signal: AbortSignal
    ): Promise<Response> => {
      const response = await fetchWithAuth(url + path, { signal });
      if (!response.ok) {
        if (response.status === 401 || response.status === 403) {
          session.cache.invalidate('api-keys', 'api-keys.count', 'api-key');
          if (this.pager === pager) {
            pager.disconnect();
            this.apiKeys = [];
            this.error = 'Access to these keys has changed.';
          }
        }
        throw Error('Could not load API keys.');
      }
      return response;
    };
    const pager: ConsolePager<ApiKey> = new ConsolePager<ApiKey>(
      session.cache,
      { resource: 'api-keys', filters, sort },
      {
        page: async (cursor, limit, signal) => {
          const response = await read(
            '?' +
              new URLSearchParams({
                ...filters,
                sort,
                offset: cursor ?? '0',
                limit: String(limit),
              }),
            signal
          );
          const items: ApiKey[] = await response.json();
          return {
            items: items.map(keyFacts),
            nextCursor: response.headers.get('X-Next-Cursor'),
          };
        },
        count: async (signal) =>
          (await read('/count?' + new URLSearchParams(filters), signal)).json(),
      },
      () => {
        if (this.pager !== pager) return;
        this.apiKeys = pager.rows;
        this.requestUpdate();
      }
    );
    this.pager = pager;
    void pager.refresh();
  }

  private get inventoryColumns() {
    return [
      { id: 'name', label: 'Key', sort: 'name' },
      { id: 'status', label: 'State' },
      { id: 'connection', label: 'Connection' },
      { id: 'created', label: 'Created', sort: 'created' },
      { id: 'last_activity', label: 'Last activity' },
      { id: 'expires', label: 'Expires', sort: 'expires' },
      { id: 'tool_set', label: 'Tool set' },
      { id: 'usage', label: 'Recent usage' },
    ].filter(({ id }) => id === 'connection' || this.table.isVisible(id));
  }

  private keyRow = (key: ApiKey): ConsoleRow => {
    const retired = this.isRetired(key);
    const session = currentConsoleSession();
    const href = consoleHref('/console/settings/api-keys/' + key.id);
    const connection = key.managed_agent_id
      ? session && hasPermission(session.permissions, 'view_agents')
        ? html`<a
            href=${'/console/agents/' + key.managed_agent_id + '?tab=access'}
            >Agent connections</a
          >`
        : 'Restricted connection'
      : 'Personal';
    const facts: Record<string, unknown> = {
      status: settingsBadge(
        this.getActivityLabel(key),
        this.getActivityVariant(key)
      ),
      connection,
      created: relativeTime(key.created_at),
      last_activity: relativeTime(
        key.last_activity_at || key.last_used_at,
        'Never'
      ),
      expires: relativeTime(key.expires_at, 'Never'),
      tool_set: key.tool_set_id
        ? (this.sets?.find((set) => set.id === key.tool_set_id)?.name ??
          'Assigned')
        : 'No direct set',
      usage: (key.recent_model_calls ?? 0) + (key.recent_tool_calls ?? 0),
    };
    return {
      id: key.id,
      name: apiKeyDisplayName(key.name).name,
      href,
      warm: () => {
        const cache = currentConsoleSession()?.cache;
        if (!cache) return;
        void cache
          .read({ resource: 'api-key', filters: { id: key.id } }, () =>
            readKeyFacts(key.id)
          )
          .refresh.catch(() => undefined);
      },
      facts: this.inventoryColumns.slice(1).map(({ id }) => facts[id]),
      annotation: html`<label class="pick" data-key-pick
        >${
          retired
            ? nothing
            : html`<input
                type="checkbox"
                aria-label=${'Select ' + apiKeyDisplayName(key.name).name}
                .checked=${this.selection.isSelected(key.id)}
                ?disabled=${this.selection.busy}
                @change=${() => this.selection.toggle(key.id)}
              />`
        }</label
      >`,
      actions: html` <p>
          Recent usage · ${key.recent_model_calls ?? 0} model calls ·
          ${key.recent_tool_calls ?? 0} tool calls
        </p>
        <div class="settings-controls">
          ${
            !retired
              ? html` <tool-set-binding
                    .sets=${this.sets}
                    .value=${key.tool_set_id || ''}
                    .path=${'/keys/' + key.id}
                    @binding-changed=${() => this.fetchApiKeys()}
                  ></tool-set-binding>
                  <a href=${href}>Edit limits</a>`
              : nothing
          }
          <sl-button
            size="small"
            variant="danger"
            outline
            @click=${() => this.handleDeleteApiKey(key, retired)}
            >${retired ? 'Delete key' : 'Revoke key'}</sl-button
          >
        </div>`,
    };
  };

  private renderInventory() {
    const pager = this.pager;
    const count = pager?.count;
    const empty = pager?.ready && !this.apiKeys.length;
    const selectable = this.selection.order.length;
    const selectionLabel =
      selectable < this.apiKeys.length
        ? 'Select all loaded active keys'
        : pager?.hasMore || this.query.trim()
          ? 'Select all loaded keys'
          : 'Select all keys';
    return html` <view-header
        headerText="API keys"
        description="Manage the credentials you own. Open a key to check its access and recent activity."
      >
        <sl-button
          slot="main-column"
          class="settings-button"
          size="small"
          variant="primary"
          @click=${() => this.renderRoot.querySelector<IssueKey>('issue-key')?.show()}
          >Create API key</sl-button
        >
      </view-header>
      <div class="main-column">
        <div class="settings-controls page-bar">
          <input
            type="search"
            aria-label="Search API keys"
            placeholder="Search keys"
            maxlength="200"
            .value=${this.query}
            @input=${(e: Event) => {
              this.query = (e.target as HTMLInputElement).value;
              this.startInventory();
            }}
          />
          <select
            aria-label="Key state"
            .value=${this.keyState}
            @change=${(e: Event) => {
              this.keyState = (e.target as HTMLSelectElement).value;
              this.startInventory();
            }}
          >
            <option value="active">Active</option>
            <option value="retired">Retired</option>
            <option value="all">Any state</option>
          </select>
          ${
            selectable > 0
              ? html`<label class="select-all">
                  <input
                    type="checkbox"
                    data-select-all
                    .checked=${this.selection.allSelected}
                    .indeterminate=${this.selection.someSelected}
                    ?disabled=${this.selection.busy}
                    @change=${(e: Event) =>
                      this.selection.toggleAll(
                        (e.target as HTMLInputElement).checked
                      )}
                  />
                  ${selectionLabel}
                </label>`
              : nothing
          }
          ${renderHeaderColumnPicker(this.table)}
          ${pinControl('keys', { state: this.keyState, sort: this.sort })}
          <span class="settings-meta key-count" aria-live="polite">
            ${count ? count.matched + ' of ' + count.total + ' keys' : pager?.countFailed || this.error ? 'Count unavailable' : html`<sl-skeleton data-skeleton-count effect="none"></sl-skeleton>`}
          </span>
        </div>
        ${
          this.selection.count
            ? html`<div class="settings-controls">
                <span aria-live="polite">
                  ${this.selection.count}
                  selected${
                    pager?.hasMore
                      ? html`<span class="settings-meta">
                          of ${selectable} active keys loaded. Scroll to load
                          more.</span
                        >`
                      : nothing
                  }
                </span>
                <sl-button @click=${() => this.selection.clear()}
                  >Clear</sl-button
                >
                <sl-button
                  variant="danger"
                  outline
                  ?disabled=${this.selection.busy}
                  @click=${this.handleBulkRevoke}
                  >Revoke selected</sl-button
                >
              </div>`
            : nothing
        }
        ${this.error ? html`<p role="alert">${this.error} <sl-button @click=${this.startInventory}>Retry</sl-button></p>` : nothing}
        ${
          pager?.pageFailed || pager?.countFailed
            ? html`<p role="alert">
                Could not refresh ${pager.pageFailed ? 'keys' : 'the count'}.
                ${pager.staleSince ? 'Last updated ' + relativeTime(new Date(pager.staleSince).toISOString()) : ''}
                <sl-button size="small" @click=${() => pager.retry()}
                  >Retry</sl-button
                >
              </p>`
            : nothing
        }
        <deleted-keys-in-use></deleted-keys-in-use>
        <section class="settings-panel">
          ${
            empty
              ? html`<div class="settings-body">
                  ${
                    count?.total === 0
                      ? 'Create a key to connect an app or agent.'
                      : html`No matching keys.
                          <sl-button
                            @click=${() => {
                              this.query = '';
                              this.keyState = 'all';
                              this.startInventory();
                            }}
                            >Clear filters</sl-button
                          >`
                  }
                </div>`
              : html` <api-key-inventory-list
                  label="API keys"
                  .columns=${this.inventoryColumns}
                  .compact=${this.table.density === 'compact'}
                  .rows=${this.apiKeys}
                  .present=${this.keyRow}
                  .count=${count}
                  .sort=${this.sort}
                  .loading=${!pager || (!pager.ready && pager.loading)}
                  .more=${!!pager?.hasMore}
                  .fetching=${!!pager?.loading}
                  @load-more=${() => pager?.loadMore()}
                  @sort-change=${(e: CustomEvent<string>) => {
                    this.sort = e.detail;
                    this.startInventory();
                  }}
                >
                </api-key-inventory-list>`
          }
          ${
            this.keyState === 'active' && !empty
              ? html`<div class="table-footnote" data-show-all>
                  <span>Revoked and expired keys are hidden.</span>
                  <span aria-hidden="true">·</span>
                  <button
                    type="button"
                    class="link-button"
                    @click=${() => {
                      this.keyState = 'all';
                      this.startInventory();
                    }}
                  >
                    Show all
                  </button>
                </div>`
              : nothing
          }
        </section>
      </div>
      <issue-key
        .sets=${this.sets}
        @keys-changed=${() => this.fetchApiKeys()}
      ></issue-key>`;
  }

  render() {
    if (this.sections.landing) return this.sections.render();
    if (isNewConsole()) return this.renderInventory();
    const renderContent = () => {
      if (
        !this.isLoading &&
        !this.error &&
        this.apiKeys.length === 0 &&
        !this.table.query.search &&
        this.hiddenKeyCount() === 0
      ) {
        return html`<sl-card class="table-card">
          <table-state
            kind="empty"
            heading="No API keys yet"
            message="Keys authenticate the gateway and MCP endpoints."
            icon="key"
          >
            <sl-button
              size="small"
              variant="primary"
              @click=${() => {
                this.isCreateModalOpen = true;
              }}
            >
              Add an API key
            </sl-button>
          </table-state>
        </sl-card>`;
      }

      const hiddenCount = this.hiddenKeyCount();
      const hiddenLabel = `${hiddenCount} ${
        hiddenCount === 1 ? 'key is' : 'keys are'
      } revoked or expired and hidden`;
      const shownLabel = `Showing ${(this.serverTotal ?? this.apiKeys.length).toLocaleString()} keys, including ${hiddenCount} revoked or expired`;
      const shown = this.table.totalRows ?? 0;

      return html`
        ${renderDataTableToolbar({
          table: this.table,
          searchPlaceholder: 'Search keys',
          searchLabel: 'Search API keys',
          count: this.isLoading
            ? ''
            : `${shown.toLocaleString()} ${shown === 1 ? 'key' : 'keys'}`,
          selection: this.selection,
          bulkActions: this.bulkActions,
          bulkLabel: 'API key bulk actions',
          onBulkAction: () => void this.handleBulkRevoke(),
        })}
        <deleted-keys-in-use></deleted-keys-in-use>
        <sl-card class="table-card">
          <data-table
            .table=${this.table}
            .rows=${this.table.rows}
            .selection=${this.selection}
            .rowSelectable=${(key: ApiKey) => !this.isRetired(key)}
            .rowActions=${(key: ApiKey) => this.rowActionsFor(key)}
            .rowLabel=${(key: ApiKey) => apiKeyDisplayName(key.name).name}
            .loading=${this.isLoading}
            .error=${this.error}
            .empty=${{
              heading: 'No active keys',
              message: 'Every key is revoked or expired.',
            }}
            label="API keys"
            noun="keys"
            @retry=${() => void this.fetchApiKeys()}
          ></data-table>
          ${
            hiddenCount > 0 && !this.showAllKeys
              ? html`<div class="table-footnote">
                  <span>${hiddenLabel}</span>
                  <span aria-hidden="true">·</span>
                  <button
                    type="button"
                    class="link-button"
                    @click=${() => this.setShowAllKeys(true)}
                  >
                    Show all
                  </button>
                </div>`
              : ''
          }
          ${
            this.showAllKeys && hiddenCount > 0
              ? html`<div class="table-footnote">
                  <span>${shownLabel}</span>
                  <span aria-hidden="true">·</span>
                  <button
                    type="button"
                    class="link-button"
                    @click=${() => this.setShowAllKeys(false)}
                  >
                    Hide them
                  </button>
                </div>`
              : ''
          }
        </sl-card>
      `;
    };

    return html`
      <view-header
        headerText="API keys"
        description='Credentials for the gateway and MCP endpoints. Keys labeled "Managed Agent" were minted automatically when an agent was onboarded, and "Flow Execution" keys are minted for a single flow run and revoked when it ends.'
        width="narrow"
      >
        <div slot="main-column">
          <sl-button
            variant="primary"
            @click=${() => {
              this.isCreateModalOpen = true;
            }}
            >Create API key</sl-button
          >
        </div>
      </view-header>
      <div class="column-layout narrow">
        <div class="main-column">
          <p data-agent-keys-hint>
            Create new agent keys in each agent's Credentials tab.
            <a href="/console/agents">Choose an agent</a>, then open Credentials
            to manage its keys.
          </p>
          ${renderContent()}
        </div>
        <div class="side-column"></div>
      </div>

      <sl-dialog
        label=${this.isClientSetup ? 'Create MCP client key' : 'Create API key'}
        .open=${this.isCreateModalOpen}
      >
        ${
          this.createError
            ? html`<sl-alert variant="danger" open style="margin-bottom: 1rem;">
                <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                <strong>Error:</strong> ${this.createError}
              </sl-alert>`
            : null
        }
        <sl-input
          autofocus
          style="margin-bottom: 1rem;"
          label="Key name"
          placeholder="Enter a name for your key"
          .value=${this.newKeyName}
          @sl-input=${(e: Event) =>
            (this.newKeyName = (e.target as HTMLInputElement).value)}
          @keydown=${(e: KeyboardEvent) => {
            if (e.key === 'Enter' && this.newKeyName) {
              this.handleCreateApiKey();
            }
          }}
        ></sl-input>
        <label class="form-label">Key Expiry</label>
        <sl-dropdown class="expiry-dropdown">
          <sl-button slot="trigger" caret>${this.newKeyExpiryLabel}</sl-button>
          <sl-menu @sl-select=${this._handleExpirySelect}>
            <sl-menu-item value="never">Never</sl-menu-item>
            <sl-menu-item value="7days">7 Days</sl-menu-item>
            <sl-menu-item value="30days">30 Days</sl-menu-item>
            <sl-menu-item value="90days">90 Days</sl-menu-item>
          </sl-menu>
        </sl-dropdown>
        <sl-button
          slot="footer"
          @click=${() => {
            this.isCreateModalOpen = false;
            this.createError = null;
          }}
          >Cancel</sl-button
        >
        <sl-button
          slot="footer"
          variant="primary"
          @click=${this.handleCreateApiKey}
          .disabled=${!this.newKeyName}
          >Create</sl-button
        >
      </sl-dialog>

      <sl-dialog
        label="API key created"
        .open=${this.isShowKeyModalOpen && this.newlyCreatedKey}
        @sl-request-close=${this._guardKeyDialogClose}
        @sl-hide=${(e: Event) => {
          if (e.target === e.currentTarget) this._closeKeyDialog();
        }}
      >
        <div class="key-row">
          <sl-input
            class="key-field"
            label="API key"
            readonly
            .value=${this.newlyCreatedKey?.key ?? ''}
            @sl-focus=${(e: Event) =>
              (e.target as HTMLElement & { select: () => void }).select()}
          ></sl-input>
          <sl-button class="copy-key" size="medium" @click=${this._copyKey}>
            <sl-icon
              slot="prefix"
              name=${this.keyCopyStatus === 'copied' ? 'check' : 'clipboard'}
            ></sl-icon>
            ${this.keyCopyStatus === 'copied' ? 'Copied' : 'Copy key'}
          </sl-button>
        </div>
        <div class="copy-status" role="status" aria-live="polite">
          ${
            this.keyCopyStatus === 'copied'
              ? 'API key copied to clipboard.'
              : this.keyCopyStatus === 'manual'
                ? "Couldn't copy automatically. The key is selected: press Ctrl+C (Cmd+C on Mac)."
                : nothing
          }
        </div>
        ${
          this.keyCopyStatus === 'idle' && !this._clipboardAvailable()
            ? html`<p class="copy-hint">
                Copying isn't available on this connection. Click the key and
                press Ctrl+C (Cmd+C on Mac).
              </p>`
            : nothing
        }
        <p class="usage-hint">
          Send it in the <code>Authorization: Bearer &lt;key&gt;</code> header.
        </p>
        <div class="warning-text">
          <sl-icon name="exclamation-triangle"></sl-icon>
          <span>Please copy it now. You will not be able to see it again.</span>
        </div>
        <sl-button
          slot="footer"
          variant="primary"
          autofocus
          @click=${this._closeKeyDialog}
          >I have copied my key</sl-button
        >
      </sl-dialog>
    `;
  }

  static styles = [
    tableScrollStyles,
    [
      consoleDialogStyles,
      unsafeCSS(consoleStyles),
      settingsStyles,
      listTableStyles,
      dataTableStyles,
      css`
        @media (max-width: 767px), (pointer: coarse) {
          .settings-controls column-picker {
            --column-picker-target: 44px;
          }
        }
        .key-name {
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-2x-small);
          flex-wrap: wrap;
        }
        .key-name a {
          font-weight: 600;
          text-decoration: none;
          color: var(--sl-color-primary-600);
        }
        .loading-indicator {
          display: flex;
          justify-content: center;
          align-items: center;
          height: 200px;
        }
        .form-label {
          font-size: var(--sl-input-label-font-size-medium);
          display: inline-block;
          color: var(--sl-input-label-color);
          margin-bottom: var(--sl-spacing-3x-small);
        }
        .expiry-dropdown {
          display: block;
          margin-bottom: 1rem;
        }
        .expiry-dropdown::part(trigger) {
          width: 100%;
        }
        .expiry-dropdown sl-button {
          width: 100%;
          text-align: left;
        }
        table {
          width: 100%;
          border-collapse: collapse;
        }
        /* The bulk bar's containing block. It wraps the table rather than
         being the table head: WebKit does not make a positioned table section
         a containing block, so a bar anchored to the head escaped to the
         viewport in Safari. The wrapper is a plain block, which every engine
         positions against, and the bar still covers only the header row
         because it is anchored to the top and sized by its own content. */
        .settings-controls input[type='search'] {
          flex-basis: 18ch;
        }
        @media (max-width: 767px) {
          .settings-controls .key-count {
            width: auto;
            min-inline-size: 0;
          }
        }
        .key-count {
          min-inline-size: 16ch;
          display: flex;
          align-items: center;
          min-block-size: var(--sl-spacing-large);
          line-height: 1.5;
          font-variant-numeric: tabular-nums;
        }
        .key-count sl-skeleton {
          width: 12ch;
        }
        .select-all {
          display: inline-flex;
          align-items: center;
          gap: var(--sl-spacing-x-small);
          min-height: 32px;
          font-size: var(--console-text-meta);
          cursor: pointer;
        }
        @media (max-width: 767px), (pointer: coarse) {
          .select-all {
            min-height: 44px;
          }
        }
        /* A hairline footer, not a card: the count of what is not on screen and
         the one control that reveals it. */
        .table-footnote {
          border-top: 1px solid
            var(--console-hairline, var(--sl-color-neutral-200));
          padding: var(--sl-spacing-small) var(--sl-spacing-medium);
          color: var(--console-meta-color, var(--sl-color-neutral-600));
          font-size: var(--sl-font-size-small);
        }
        .link-button {
          background: none;
          border: none;
          padding: 0;
          font: inherit;
          color: var(--sl-color-primary-600);
          cursor: pointer;
        }
        .link-button:hover {
          text-decoration: underline;
        }
        .key-row {
          display: flex;
          align-items: flex-end;
          gap: var(--sl-spacing-x-small);
        }
        .key-field {
          flex: 1;
          min-width: 0;
        }
        .key-field::part(input) {
          font-family: var(--sl-font-mono);
        }
        .copy-status {
          margin-top: var(--sl-spacing-x-small);
          font-size: var(--sl-font-size-small);
          color: var(--sl-color-neutral-700);
        }
        .copy-hint,
        .usage-hint {
          margin: var(--sl-spacing-x-small) 0 0;
          font-size: var(--sl-font-size-small);
          color: var(--console-meta-color, var(--sl-color-neutral-600));
        }
        .warning-text {
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-x-small);
          color: var(--sl-color-neutral-600);
          margin-top: var(--sl-spacing-medium);
          font-size: var(--sl-font-size-small);
        }
      `,
    ],
  ];
}
