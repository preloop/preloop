import { pageCrumb } from './page-crumb';
import { toolLabel, observeToolLabels } from '../utils/tool-label';
import './builtin-prefix-setting';
import { canConfigureTool, canReviewToolRule } from '../utils/rule-authority';
import { html, LitElement, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { createToolConfiguration, updateToolConfiguration } from '../api';
import { type ConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import { pageTitle } from '../utils/page-title';
import { confirmDialog } from './confirm-dialog';
import { type ConsoleRow } from './console-windowed-list';
import { anyOf, builtinColumns } from './tools-route';
import { anyOfLine, withoutValue } from './any-of-filters';
import {
  DirectoryError,
  filter,
  invalidateTools,
  request,
  tabs,
  toolsStyles,
} from './tool-directory';
import './console-windowed-list';

/** The built-in tools as the summary read returns them. */
export interface BuiltinTool {
  name: string;
  description: string;
  source: 'builtin' | 'mcp' | 'agent';
  is_enabled: boolean;
  is_supported: boolean;
  unsupported_reason: string | null;
  config_id: string | null;
  approval_workflow_id: string | null;
  has_approval_condition: boolean;
  access_rules: { is_enabled?: boolean; action?: string }[];
  caller_rules?: { is_enabled?: boolean; action?: string }[];
  required_tracker_types: string[];
  in_tool_sets?: boolean | null;
  read_only_hint?: boolean | null;
}

const summary = '/tools/summary';
const labels: Record<string, string> = {
  enabled: 'Enabled',
  disabled: 'Disabled',
  unavailable: 'Unavailable',
  no_rules: 'No rule',
  with_rules: 'With rules',
  require_approval: 'Asks for approval',
};

const state_ = (t: BuiltinTool): string =>
  !t.is_supported ? 'Unavailable' : t.is_enabled ? 'Enabled' : 'Disabled';

/** Rules that are switched on decide coverage; a workflow alone is a rule. */
export function ruleCount(t: BuiltinTool): number {
  return (
    [...(t.caller_rules || []), ...t.access_rules].filter(
      (r) => r.is_enabled !== false
    ).length + (t.approval_workflow_id ? 1 : 0)
  );
}

function ruleState(t: BuiltinTool): string {
  if (!t.is_supported || !t.is_enabled) return 'Not offered';
  const n = ruleCount(t);
  return n === 0 ? 'No rule' : n === 1 ? '1 rule' : n + ' rules';
}

const SORT_KEYS = ['name', 'state', 'rules'] as const;
type SortKey = (typeof SORT_KEYS)[number];

/**
 * Reads a sort token such as `rules` or `-rules`. Only the listed keys are
 * honoured; anything else, prefixed or not, sorts by name ascending.
 */
export function sortOf(token: string): { key: SortKey; desc: boolean } {
  const desc = token.startsWith('-');
  const name = desc ? token.slice(1) : token;
  const key = SORT_KEYS.find((k) => k === name);
  return key ? { key, desc } : { key: 'name', desc: false };
}

const sortToken = (token: string): string => {
  const { key, desc } = sortOf(token);
  return (desc ? '-' : '') + key;
};

/** Built-in Preloop tools: a short fixed catalogue, filtered in place. */
@customElement('builtin-tools')
export class BuiltinTools extends LitElement {
  static styles = toolsStyles;
  @property({ attribute: false }) session!: ConsoleSession;
  @property() address = '';
  @state() private tools?: BuiltinTool[];
  @state() private failed = false;
  @state() private denied = false;
  @state() private pending = '';
  @state() private notice = '';
  private observer?: AbortController;

  constructor() {
    super();
    observeToolLabels(this);
  }

  private get params(): URLSearchParams {
    return new URL(this.address || location.href).searchParams;
  }
  private get filters(): Record<string, string> {
    const p = this.params;
    return {
      q: p.get('mcp_q') || '',
      status: p.get('mcp_status') || '',
      rule: p.get('mcp_rule') || '',
      sort: p.get('mcp_sort') || 'name',
    };
  }
  private can(permission: string): boolean {
    return hasPermission(this.session.permissions, permission);
  }

  protected willUpdate(changed: PropertyValues<this>): void {
    if (changed.has('session')) this.read();
  }
  connectedCallback(): void {
    super.connectedCallback();
    document.title = pageTitle('Preloop tools');
    if (this.hasUpdated) this.read();
  }
  disconnectedCallback(): void {
    this.observer?.abort();
    super.disconnectedCallback();
  }

  /** Show the saved list at once, then the fresh one. */
  private read(): void {
    if (!this.session || this.session.cache.disposed) return;
    this.observer?.abort();
    const observer = (this.observer = new AbortController());
    const read = this.session.cache.read(
      { resource: summary },
      (signal) => request<BuiltinTool[]>(summary, { signal }),
      observer.signal
    );
    if (read.hit) this.tools = builtin(read.hit.value);
    this.failed = false;
    void read.refresh.then(
      (rows) => {
        if (!observer.signal.aborted) this.tools = builtin(rows);
      },
      (error: unknown) => {
        if (observer.signal.aborted) return;
        if (
          error instanceof DirectoryError &&
          [401, 403].includes(error.status)
        )
          this.denied = true;
        else this.failed = true;
      }
    );
  }

  private update_(key: string, value: string): void {
    const url = new URL(location.href);
    if (value) url.searchParams.set(key, value);
    else url.searchParams.delete(key);
    history.replaceState(history.state, '', url);
    this.address = url.href;
  }

  private visible(): BuiltinTool[] {
    const f = this.filters;
    const q = f.q.toLowerCase();
    const statuses = [...new Set(this.params.getAll('mcp_status'))].filter(
      Boolean
    );
    const rules = [...new Set(this.params.getAll('mcp_rule'))].filter(Boolean);
    const rows = (this.tools || []).filter(
      (t) =>
        (!q ||
          toolLabel(t).toLowerCase().includes(q) ||
          t.description.toLowerCase().includes(q)) &&
        // Repeated values of old bookmarks match any of them.
        (!statuses.length || statuses.includes(state_(t).toLowerCase())) &&
        (!rules.length ||
          rules.some((rule) =>
            rule === 'no_rules'
              ? ruleState(t) === 'No rule'
              : rule === 'with_rules'
                ? ruleCount(t) > 0
                : rule === 'require_approval'
                  ? !!t.approval_workflow_id ||
                    !!t.caller_rules?.some(
                      (r) =>
                        r.is_enabled !== false &&
                        r.action === 'require_approval'
                    )
                  : true
          ))
    );
    const { key, desc } = sortOf(f.sort);
    const by = (t: BuiltinTool): string | number =>
      key === 'state' ? state_(t) : key === 'rules' ? ruleCount(t) : t.name;
    const dir = desc ? -1 : 1;
    // Ties stay in name order whichever way the column is sorted.
    return rows.sort((a, b) => {
      const x = by(a);
      const y = by(b);
      return x < y ? -dir : x > y ? dir : a.name.localeCompare(b.name);
    });
  }

  private async toggle(t: BuiltinTool): Promise<void> {
    const session = this.session;
    if (!canConfigureTool(session.permissions) || session.cache.disposed)
      return;
    const on = !t.is_enabled;
    const verb = on ? 'Enable' : 'Disable';
    if (
      !(await confirmDialog({
        title: verb + ' ' + toolLabel(t) + '?',
        message: on
          ? 'Calls can resume subject to existing rules.'
          : 'Calls to this tool will stop.',
        confirmLabel: verb,
        variant: on ? 'primary' : 'danger',
      })) ||
      !this.isConnected ||
      this.session !== session ||
      !canConfigureTool(session.permissions) ||
      session.cache.disposed
    )
      return;
    this.pending = t.name;
    this.notice = '';
    try {
      if (t.config_id)
        await updateToolConfiguration(t.config_id, { is_enabled: on });
      else
        await createToolConfiguration({
          tool_name: t.name,
          tool_source: 'builtin',
          mcp_server_id: null,
          is_enabled: on,
          account_id: '',
        });
      invalidateTools(this.session.cache);
      this.session.cache.invalidate(summary);
      this.notice = toolLabel(t) + (on ? ' is enabled.' : ' is disabled.');
      this.read();
    } catch {
      this.notice = 'Could not change ' + toolLabel(t) + '. Try again.';
    } finally {
      this.pending = '';
    }
  }

  private present = (t: BuiltinTool): ConsoleRow => {
    const advanced =
      '/console/tools?editor=advanced&mcp_server=preloop#tool=' +
      encodeURIComponent(t.name);
    const write =
      '/console/rules/edit?' +
      new URLSearchParams({ tool: t.name, source: 'builtin' });
    const manage = canConfigureTool(this.session.permissions);
    return {
      id: t.name,
      name: toolLabel(t),
      href: '/console/rules?tool=' + encodeURIComponent(t.name),
      busy: this.pending === t.name,
      facts: [
        state_(t),
        ruleState(t),
        t.required_tracker_types.length
          ? 'A ' + t.required_tracker_types.join(' or ') + ' connection'
          : '—',
      ],
      actions: html`<section>
        <p>${t.description}</p>
        ${!t.is_supported && t.unsupported_reason ? html`<p class="note">${t.unsupported_reason}</p>` : nothing}
        ${canReviewToolRule(this.session.permissions) ? html`<a href=${write}>Write a rule</a>` : nothing}
        ${manage && t.is_supported ? html`<sl-button size="small" ?loading=${this.pending === t.name} @click=${() => this.toggle(t)}>${t.is_enabled ? 'Disable' : 'Enable'}</sl-button>` : nothing}
        <a href=${advanced}>Open in the advanced editor</a>
      </section>`,
    };
  };

  render(): unknown {
    if (this.denied)
      return html`<div class="page">
        <h1 tabindex="-1">Preloop tools</h1>
        <p role="alert">
          You cannot see these tools here. An account admin can review your
          access. Return to <a href="/console">Home</a>.
        </p>
      </div>`;
    const f = this.filters;
    const rows = this.tools ? this.visible() : [];
    const total = this.tools?.length ?? 0;
    const noRule = (this.tools || []).filter(
      (t) => ruleState(t) === 'No rule'
    ).length;
    const filtered = !!(f.q || f.status || f.rule);
    const many = anyOf(this.params, ['mcp_status', 'mcp_rule']);
    return html`<div class="page">
      <div class="page-top">
        ${pageCrumb([{ label: 'Tools', href: '/console/tools' }], 'Preloop tools')}
        <header class="page-head">
          <div>
            <h1 tabindex="-1">Preloop tools</h1>
            <div class="page-state">
              Built into Preloop. Rules apply as for any server.
            </div>
          </div>
          ${this.can('view_policies') && this.can('manage_policies') ? html`<div class="page-actions"><builtin-server-settings></builtin-server-settings></div>` : nothing}
        </header>
      </div>
      <div class="bar page-bar">
        <sl-input
          size="small"
          type="search"
          aria-label="Search tools"
          placeholder="Search tools"
          .value=${f.q}
          @sl-input=${(e: Event) =>
            this.update_('mcp_q', (e.target as HTMLInputElement).value)}
        ></sl-input>
        ${filter(
          'All states',
          many.mcp_status ? '' : f.status,
          [
            ['enabled', 'Enabled'],
            ['disabled', 'Disabled'],
            ['unavailable', 'Unavailable'],
          ],
          (v) => this.update_('mcp_status', v)
        )}
        ${filter(
          'All rules',
          many.mcp_rule ? '' : f.rule,
          [
            ['no_rules', 'No rule'],
            ['with_rules', 'With rules'],
            ['require_approval', 'Asks for approval'],
          ],
          (v) => this.update_('mcp_rule', v)
        )}
        ${
          this.tools && noRule && f.rule !== 'no_rules'
            ? html`<a
                href="/console/tools?mcp_server=preloop&mcp_rule=no_rules"
                class="uncovered"
                >${noRule} No rule</a
              >`
            : nothing
        }
        ${
          filtered
            ? html`<a href="/console/tools?mcp_server=preloop"
                >Clear filters</a
              >`
            : nothing
        }
        <span class="count" role="status" aria-live="polite"
          >${this.tools ? (filtered ? rows.length + ' of ' + total : total) + (total === 1 ? ' tool' : ' tools') : html`<sl-skeleton effect="none"></sl-skeleton>`}</span
        >
      </div>
      ${anyOfLine(
        Object.entries(many).map(([key, values]) => ({
          key,
          label: key === 'mcp_status' ? 'State' : 'Rule state',
          values: values.map((value) => ({
            value,
            label: labels[value] || value,
          })),
        })),
        (key, value) => {
          const url = withoutValue(new URL(location.href), key, value);
          history.replaceState(history.state, '', url);
          this.address = url.href;
          void this.updateComplete.then(() =>
            (
              this.renderRoot.querySelector<HTMLElement>('[data-any-of]') ??
              this.renderRoot.querySelector<HTMLElement>('sl-input')
            )?.focus()
          );
        }
      )}
      ${this.notice ? html`<p role="status">${this.notice}</p>` : nothing}
      ${
        this.failed
          ? html`<p role="alert">
              Could not load tools.
              ${this.tools ? 'Showing the last saved list.' : nothing}
              <sl-button size="small" @click=${() => this.read()}
                >Retry</sl-button
              >
            </p>`
          : nothing
      }
      ${
        this.tools && !rows.length
          ? html`<div class="empty">
              ${filtered ? html`No tools match. <a href="/console/tools?mcp_server=preloop">Clear filters</a>` : 'No built-in tools are offered on this account.'}
            </div>`
          : this.failed && !this.tools
            ? nothing
            : html`<console-windowed-list
                label="Preloop tools"
                .loading=${!this.tools}
                .sort=${sortToken(f.sort)}
                .columns=${builtinColumns}
                .rows=${rows}
                .count=${this.tools ? { matched: rows.length, total } : undefined}
                .present=${this.present}
                @sort-change=${(e: CustomEvent<string>) =>
                  this.update_('mcp_sort', e.detail)}
              ></console-windowed-list>`
      }
    </div>`;
  }
}

function builtin(rows: BuiltinTool[]): BuiltinTool[] {
  return rows.filter((t) => t.source === 'builtin');
}

declare global {
  interface HTMLElementTagNameMap {
    'builtin-tools': BuiltinTools;
  }
}
