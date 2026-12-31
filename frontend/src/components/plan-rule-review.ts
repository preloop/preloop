import { approvalRouteLabel } from '../utils/approval-route-label';
import { EditorSession, sameEditorGrants } from '../utils/editor-session';
import { html, nothing, type TemplateResult } from 'lit';
import { keyed } from 'lit/directives/keyed.js';
import {
  fetchWithAuth,
  getAccountGovernanceDefaults,
  getApprovalWorkflows,
  getMCPServers,
  getToolsSummary,
  hasConsoleIdentity,
  suggestServerRules,
  type SavedSuggestedRule,
  type RuleSuggestions,
  type SuggestedRule,
  type ToolSummary,
  type UserProfile,
} from '../api';
import { REST_API_PREFIX } from '../api-path';
import type { TargetOption } from '../console-plan-api';
import type { ConsoleReadCache } from '../console-read-cache';
import {
  consoleSessionResolving,
  currentConsoleSession,
} from '../console-session';
import { hasPermission, type UserPermissions } from '../permissions';
import { getConsoleAuthIdentity } from '../utils/console-auth-identity';
import {
  getConsolePreferences,
  isNewConsole,
  preparedConsoleFrame,
} from '../utils/console-preferences';
import { serverAccessText, toolHasRules } from '../utils/tools-organisation';
import { canReviewToolRule } from '../utils/rule-authority';
import type { MCPServer } from './mcp-server-card';
import {
  approvalWarning,
  canReviewPreset,
  completeInventory,
  enabledPresetTool,
  presetSnapshot,
  presetService,
  presetVerified,
  PresetSelection,
  type Choices,
  saveReadPreset,
} from './read-only-preset';
import type { PlanSuggestionReview } from './server-rule-suggestions';
import type { ApprovalWorkflow } from './tool-card';

type ReviewTarget =
  | (TargetOption & { source: 'plan' })
  | (PresetDiscovery & { source: 'server' });

function permitted(
  permissions: UserPermissions,
  source: ReviewTarget['source']
): boolean {
  if (permissions === null) {
    const features = preparedConsoleFrame()?.features?.features;
    return !!features && features.rbac !== true;
  }
  return (
    Array.isArray(permissions) &&
    canReviewToolRule(permissions) &&
    (source === 'server' || hasPermission(permissions, 'manage_account')) &&
    ['view_mcp_servers', 'view_tools', 'view_policies'].every((p) =>
      hasPermission(permissions, p)
    )
  );
}

/** Bind review to the resolved New frame. Only the plan picker needs account management. */
export function ruleReviewAvailable(
  cache: ConsoleReadCache | undefined,
  reviewer: string | null,
  source: ReviewTarget['source']
): boolean {
  const session = currentConsoleSession();
  const preferences = getConsolePreferences();
  const scope = cache?.scope;
  return !!(
    session?.enabled &&
    isNewConsole() &&
    !consoleSessionResolving() &&
    session.cache === cache &&
    scope?.account &&
    scope.person &&
    scope.effectivePerson &&
    scope.accessRevision &&
    preferences.scope &&
    scope.scope ===
      preferences.scope + (preferences.impersonating ? ':as' : '') &&
    reviewer &&
    reviewer === getConsoleAuthIdentity() &&
    permitted(session.permissions, source)
  );
}

/** Unfiltered facts from Verify, server detail or a successful scan. */
export interface PresetDiscovery extends TargetOption {
  auth_type: string;
  connection_mode: string;
  last_scan_at: string;
  tools: number;
}

interface Review {
  server: MCPServer;
  tools: ToolSummary[];
  workflow?: ApprovalWorkflow;
  snapshot: string;
}

/** Saving changes the rule and configuration IDs, not discovery or the default. */
function discoverySnapshot({ server, workflow, tools }: Review): string {
  return JSON.stringify([
    presetService(server),
    workflow,
    tools
      .map((t) => JSON.stringify([t.name, t.upstream_name, t.read_only_hint]))
      .sort(),
  ]);
}

const changed =
  'Tool access changed. Review the current rules before applying.';
const unavailable = 'Could not verify access, tools and approval routes.';

/** Only checked, selected rules from this server may reach the append endpoint. */
function canSaveDraft(
  review: Review,
  data: RuleSuggestions,
  chosen: SuggestedRule[]
): boolean {
  if (
    data.server_id !== review.server.id ||
    !chosen.length ||
    chosen.length > 5000 ||
    (data.tool_class &&
      (!data.inventory_version ||
        !data.total_tools ||
        data.total_tools !== data.checked_tools))
  )
    return false;
  const byName = new Map(review.tools.map((tool) => [tool.name, tool]));
  return chosen.every((rule) => {
    const tool = byName.get(rule.tool);
    if (!tool || !rule.ticked) return false;
    if (rule.action !== 'allow')
      return ['require_approval', 'deny'].includes(rule.action);
    return (
      !tool.approval_workflow_id &&
      !tool.has_approval_condition &&
      tool.access_rules.every((r) => r.action === 'allow')
    );
  });
}

/** A single selection. Closing or changing the control retires its review. */
export class ServerRuleReview {
  private readonly selection = new PresetSelection();
  private review?: Review;
  private saved?: {
    before: string;
    results: SavedSuggestedRule[];
    discovery?: string;
  };
  private saving = false;
  private submitting = false;
  private pending = false;
  private error = '';
  private authoring = false;
  private readonly request = new AbortController();
  private readonly session: EditorSession;

  constructor(
    readonly target: ReviewTarget,
    private readonly active: () => boolean,
    private readonly update: (focus?: boolean) => void,
    private readonly finish: (saved: boolean) => void
  ) {
    this.session = new EditorSession(
      async () => {
        // An interrupted inventory read restarts independently. Keep the
        // mounted split only if the new reader sees the same named service.
        const reviewed = this.review;
        if (!reviewed) return true;
        const fresh = await this.readCurrent();
        return this.submitting || this.saved
          ? discoverySnapshot(fresh) === discoverySnapshot(reviewed)
          : fresh.snapshot === reviewed.snapshot;
      },
      () => this.finish(false)
    );
  }

  dispose(): void {
    this.session.dispose();
    this.request.abort();
  }

  get accepted(): boolean {
    return !!this.saved;
  }

  close(): void {
    if (!this.saving) this.finish(false);
  }

  private current = (): boolean =>
    !this.request.signal.aborted && this.session.current && this.active();

  /** The plan and Tools both need the unfiltered summary, even for one server. */
  private async read(): Promise<Review> {
    const review = await this.session.read(() => this.readCurrent());
    if (!review) throw new Error(unavailable);
    return review;
  }

  private async readCurrent(): Promise<Review> {
    const session = currentConsoleSession();
    if (!session || !this.current()) throw new Error(unavailable);
    const { scope } = session.cache;
    const options = {
      signal: this.request.signal,
      cache: 'no-store',
      passive: true,
    } as const;
    const [servers, inventory, workflows, response] = await Promise.all([
      getMCPServers(options),
      getToolsSummary('no-store'),
      getApprovalWorkflows('no-store'),
      fetchWithAuth(REST_API_PREFIX + '/auth/users/me', options),
    ]);
    const profile: UserProfile | null = response.ok
      ? await response.json()
      : null;
    const matches: MCPServer[] = servers.filter((s) => s.id === this.target.id);
    const [server] = matches;
    const discovery = this.target.source === 'server' ? this.target : undefined;
    if (
      !this.current() ||
      !hasConsoleIdentity(profile) ||
      (this.session.revision > 0 &&
        (!this.session.matches(profile) ||
          !sameEditorGrants(profile.permissions, session.permissions))) ||
      profile.account_id !== scope.account ||
      profile.id !== scope.effectivePerson ||
      (profile.person_id || profile.id) !== scope.person ||
      !permitted(profile.permissions, this.target.source) ||
      Array.isArray(profile.permissions) !==
        Array.isArray(session.permissions) ||
      matches.length !== 1 ||
      server.name !== this.target.name ||
      server.account_id !== scope.account ||
      !canReviewPreset(server, profile) ||
      (discovery &&
        (server.last_scan_at !== discovery.last_scan_at ||
          server.auth_type !== discovery.auth_type ||
          server.connection_mode !== discovery.connection_mode ||
          (server.tool_count != null &&
            server.tool_count !== discovery.tools))) ||
      !completeInventory(
        discovery ? { ...server, tool_count: discovery.tools } : server,
        inventory
      ) ||
      !Array.isArray(workflows) ||
      workflows.some(
        (w) =>
          !w?.id ||
          typeof w.is_default !== 'boolean' ||
          (w.account_id && w.account_id !== scope.account)
      ) ||
      workflows.filter((w) => w.is_default).length > 1
    )
      throw new Error(unavailable);
    const tools = inventory.filter(
      (t) => t.source_id === server.id && enabledPresetTool(t)
    );
    if (tools.some((t) => t.source_name && t.source_name !== server.name))
      throw new Error(unavailable);
    const workflow = workflows.find((w) => w.is_default);
    const snapshot = JSON.stringify([
      presetSnapshot(server, tools, profile, workflows),
      workflow,
    ]);
    return { server, tools, workflow, snapshot };
  }

  async load(): Promise<void> {
    if (this.pending || !this.current()) return;
    this.pending = true;
    this.error = '';
    this.update();
    try {
      const review = await this.read();
      if (!this.current()) return;
      if (this.saved) {
        if (
          presetVerified(review.tools, this.saved.results) &&
          (!this.saved.discovery ||
            this.saved.discovery === discoverySnapshot(review))
        )
          this.finish(true);
        else if (review.snapshot === this.saved.before) {
          this.error = await this.unchangedRules(review);
        } else {
          this.error =
            'The server accepted the preset, but the rules or approval route changed. Calls follow the current rules and account defaults. Reload tools to check.';
        }
      } else this.review = review;
    } catch {
      this.error = this.saved
        ? 'The server accepted the preset. Could not verify the saved rules. Calls follow the current rules and account defaults.'
        : unavailable;
    } finally {
      this.pending = false;
      this.update();
    }
  }

  private async recheck(review: Review): Promise<boolean> {
    let fresh: Review | undefined;
    try {
      fresh = await this.read();
    } catch {
      // A refused or incomplete read invalidates the displayed action.
    }
    if (!this.current() || this.review !== review) return false;
    if (fresh?.snapshot === review.snapshot) return true;
    this.authoring = false;
    this.review = fresh;
    this.error =
      'No rules saved. ' +
      (fresh ? changed : unavailable) +
      ' Current rules and account defaults still apply.';
    this.update();
    return false;
  }

  private async apply(review: Review, choices: Choices): Promise<void> {
    if (
      this.pending ||
      this.authoring ||
      this.saved ||
      this.review !== review ||
      !this.current()
    )
      return;
    this.pending = true;
    this.error = '';
    this.update();
    try {
      if (!(await this.recheck(review)) || !this.current()) return;
      this.submitting = true;
      this.saving = this.target.source === 'server';
      if (this.saving) this.update();
      const results = await saveReadPreset(
        review.server,
        review.tools,
        choices
      );
      if (!(await this.session.verified()) || !this.current()) return;
      this.saved = {
        before: review.snapshot,
        results,
        discovery:
          this.target.source === 'server'
            ? discoverySnapshot(review)
            : undefined,
      };
    } catch {
      await this.checkFailedSave(review);
    } finally {
      this.submitting = false;
      this.saving = false;
      this.pending = false;
      if (this.review === review) this.review = undefined;
      this.update();
    }
    if (this.saved) await this.load();
  }

  /** A dropped response can follow a committed write. Check before claiming failure. */
  private async checkFailedSave(review: Review): Promise<void> {
    this.error =
      'Could not confirm the save. Calls follow the current rules and account defaults. Reload tools before retrying.';
    if (!this.current()) return;
    const fresh = await this.read().catch(() => undefined);
    if (!this.current() || !fresh || fresh.snapshot !== review.snapshot) return;
    this.error = await this.unchangedRules(fresh);
  }

  private async unchangedRules(fresh: Review): Promise<string> {
    const unruled = fresh.tools.filter((t) => !toolHasRules(t));
    const defaults = unruled.length
      ? await getAccountGovernanceDefaults().catch(() => undefined)
      : undefined;
    const existing = fresh.tools.length - unruled.length;
    return [
      'No rules saved.',
      existing
        ? 'Existing rules still apply to ' +
          existing +
          (existing === 1 ? ' tool.' : ' tools.')
        : '',
      unruled.length
        ? serverAccessText(unruled.length, defaults?.mcp_default ?? null)
        : '',
    ]
      .filter(Boolean)
      .join(' ');
  }

  private async suggestions(review: Review): Promise<void> {
    if (
      this.pending ||
      this.authoring ||
      !this.current() ||
      this.review !== review
    )
      return;
    this.pending = true;
    this.error = '';
    this.update();
    try {
      await import('./server-rule-suggestions');
      if (this.current() && this.review === review) this.authoring = true;
    } catch {
      this.error = 'Could not open suggestions. Try again.';
    } finally {
      this.pending = false;
      this.update(this.authoring);
    }
  }

  /** The suggestion editor cannot issue a plan write outside this exact review. */
  private suggestionReview(review: Review): PlanSuggestionReview {
    const current = (): boolean =>
      this.current() && this.authoring && this.review === review;
    const check = async (): Promise<void> => {
      if (!current() || !(await this.recheck(review))) throw new Error(changed);
    };
    return {
      request: async (id, options) => {
        if (!current() || id !== review.server.id) throw new Error(changed);
        if (!options?.startTool) await check();
        if (!current() || options?.signal?.aborted) throw new Error(changed);
        const data = await suggestServerRules(id, options);
        if (
          !current() ||
          data.server_id !== id ||
          (data.workflow !== undefined &&
            data.workflow !== (review.workflow?.name ?? null)) ||
          (data.tool_class &&
            !data.next_tool &&
            data.total_tools !== data.checked_tools)
        )
          throw new Error(changed);
        if (!data.next_tool) await check();
        if (!current()) throw new Error(changed);
        return data;
      },
      save: async (data, chosen) => {
        if (!current() || this.pending || !canSaveDraft(review, data, chosen))
          throw new Error(
            'Review these tools and their existing rules in Tools before saving.'
          );
        this.pending = true;
        this.update();
        try {
          await check();
          if (!current()) throw new Error(changed);
          const rules = chosen.map(
            ({ tool, expression, action, description }) => ({
              tool,
              expression,
              action,
              description,
            })
          );
          // A reviewed write must never replay after authentication changes.
          this.submitting = true;
          const response = await fetchWithAuth(
            REST_API_PREFIX +
              '/mcp-servers/' +
              encodeURIComponent(review.server.id) +
              '/rule-suggestions/save',
            {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ rules }),
              retryAuth: false,
            }
          );
          const results: SavedSuggestedRule[] = response.ok
            ? (await response.json()).results
            : [];
          if (
            !(await this.session.verified()) ||
            !current() ||
            results.length !== rules.length ||
            !rules.every((rule) =>
              results.some(
                (r) => r.tool === rule.tool && r.action === rule.action
              )
            )
          )
            throw new Error(
              'Could not confirm the save. Review the current rules in Tools.'
            );
          return results;
        } finally {
          this.submitting = false;
          this.pending = false;
          this.update();
        }
      },
    };
  }

  render(): unknown {
    const standalone = this.target.source === 'server';
    if (!this.current())
      return standalone ? html`<p role="alert">${changed}</p>` : nothing;
    if (this.saving) return html`<p role="status">Saving reviewed rules…</p>`;
    const review = this.review;
    const cancel = html`<sl-button @click=${() => this.close()}
      >${standalone && this.saved ? 'Close' : 'Cancel'}</sl-button
    >`;
    if (!review)
      return this.pending
        ? html`<p role="status">
            ${standalone && this.saved ? 'Checking saved rules…' : 'Checking tool access…'}
          </p>`
        : html`<p role="alert">${this.error}</p>
            ${cancel}
            <sl-button @click=${() => void this.load()}
              >Reload tools</sl-button
            >`;
    const { server, tools, workflow } = review;
    const warning = workflow
      ? html`<p>
          Default approval route · ${approvalRouteLabel(workflow.name)}
        </p>`
      : approvalWarning([]);
    const preset = tools.length > 0 && tools.length <= 5000;
    const split = (): TemplateResult =>
      preset
        ? this.selection.render(tools, {
            server: server.name,
            snapshot: review.snapshot,
            update: () => this.update(),
            warning,
            cancel,
            busy: this.pending,
            apply: (choices) => void this.apply(review, choices),
            keepApprovals: true,
          })
        : html`<p class="need">The server preset is unavailable.</p>
            ${cancel}`;
    if (standalone)
      return keyed(
        review,
        html`
          ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
          ${split()}
        `
      );
    const advanced =
      '/console/tools?editor=advanced&server=' + encodeURIComponent(server.id);
    return keyed(
      review,
      html`
        ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
        ${
          this.authoring
            ? html`
                ${warning}
                <server-rule-suggestions
                  authoring
                  ?inert=${this.pending}
                  .serverId=${server.id}
                  .serverName=${server.name}
                  .planReview=${this.suggestionReview(review)}
                  @suggestions-done=${(event: CustomEvent) => {
                    if (
                      this.current() &&
                      this.authoring &&
                      this.review === review
                    ) {
                      if (event.detail.results.length) this.finish(true);
                      else this.back();
                    }
                  }}
                ></server-rule-suggestions>
                <sl-button
                  size="small"
                  ?disabled=${this.pending}
                  @click=${this.back}
                  >Back</sl-button
                >
              `
            : html`
                ${split()}
                ${
                  tools.length
                    ? html` <div class="optional">
                        <p class="need">
                          Optional · Get a draft from the catalog or your
                          configured model.
                        </p>
                        <sl-button
                          size="small"
                          ?disabled=${this.pending}
                          @click=${() => void this.suggestions(review)}
                          >Request suggestions</sl-button
                        >
                      </div>`
                    : nothing
                }
              `
        }
        <a
          href=${advanced}
          @click=${(event: MouseEvent) => {
            if (!this.current() || this.review !== review)
              event.preventDefault();
          }}
          >Open server in Tools</a
        >
      `
    );
  }

  private back = (): void => {
    if (this.pending || !this.current()) return;
    this.authoring = false;
    this.review = undefined;
    void this.load();
    this.update(true);
  };
}
