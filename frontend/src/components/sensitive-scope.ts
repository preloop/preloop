import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import type { ToolRuleIndexRow } from '../api';
import {
  hasExceptions,
  readScope,
  scopeMode,
  type Scope,
  type ScopeMode,
} from '../utils/sensitive-data-policy';

export type ScopeRoute = Pick<
  ToolRuleIndexRow,
  'name' | 'source' | 'source_name' | 'missing_tool'
>;
type Choice = { key: string; label: string; group: string };
const pageSize = 8;
const modes: [ScopeMode, string][] = [
  ['all', 'All tools'],
  ['except', 'All tools except'],
  ['targets', 'Selected tools or servers'],
];

/** Both editors already have an inventory. Keep selections independent of search and paging. */
@customElement('sensitive-scope')
export class SensitiveScope extends LitElement {
  @property({ attribute: false }) scope: Scope = readScope({});
  @property({ attribute: false }) mode?: ScopeMode;
  @property({ attribute: false }) routes: ScopeRoute[] = [];
  @property({ attribute: false }) tools: string[] = [];
  @property({ attribute: false }) servers: string[] = [];
  @property({ attribute: false }) agents: { id: string; name: string }[] = [];
  @property({ attribute: false }) changeScope!: (
    scope: Scope,
    mode: ScopeMode
  ) => void;
  @state() private referenceMode?: ScopeMode;
  @state() private queries: Record<string, string> = {};
  @state() private limits: Record<string, number> = {};

  static styles = css`
    :host {
      display: block;
      min-width: 0;
      overflow-wrap: anywhere;
      margin-block: 0.5rem;
    }
    fieldset {
      border: 0;
      padding: 0;
      margin: 0;
      min-width: 0;
    }
    legend,
    strong {
      font-weight: 600;
    }
    label,
    summary,
    button {
      display: flex;
      align-items: center;
      gap: 0.5rem;
      min-height: 44px;
      cursor: pointer;
    }
    summary {
      display: list-item;
      line-height: 2.75rem;
    }
    input {
      accent-color: var(--sl-color-primary-600);
      min-width: 1rem;
    }
    input[type='search'],
    button {
      box-sizing: border-box;
      background: var(--sl-color-neutral-0);
      border: 1px solid var(--sl-color-neutral-400);
      border-radius: 6px;
      color: inherit;
      font: inherit;
      padding: 0.5rem 0.75rem;
      min-height: 44px;
      max-width: 100%;
    }
    input[type='search'] {
      width: 100%;
      margin: 0.5rem 0;
    }
    button {
      text-align: left;
      overflow-wrap: anywhere;
      display: block;
    }
    .selected,
    .choices {
      display: flex;
      flex-wrap: wrap;
      gap: 0.25rem 0.75rem;
    }
    .selected {
      margin: 0.5rem 0;
    }
    section {
      margin: 0.75rem 0;
      border-top: 1px solid var(--sl-color-neutral-300);
      padding-top: 0.75rem;
    }
    small,
    p {
      color: var(--sl-color-neutral-700);
      font-size: 0.9em;
    }
    p {
      margin: 0.25rem 0 0.75rem;
    }
    label:hover {
      background: var(--sl-color-neutral-100);
    }
    input:focus-visible,
    button:focus-visible,
    summary:focus-visible {
      outline: 2px solid var(--sl-color-primary-600);
      outline-offset: 2px;
    }
  `;

  private picker(
    label: string,
    choices: Choice[],
    selected: string[],
    update: (items: string[]) => void,
    fallback: (id: string) => string = (id) => id
  ) {
    const query = this.queries[label] || '';
    const limit = this.limits[label] || pageSize;
    const matches = choices
      .filter((item) =>
        (item.group + ' ' + item.label)
          .toLowerCase()
          .includes(query.trim().toLowerCase())
      )
      .sort(
        (a, b) =>
          a.group.localeCompare(b.group) || a.label.localeCompare(b.label)
      );
    const visible = matches.slice(0, limit);
    const remove = (key: string) => update(selected.filter((id) => id !== key));
    return html`<section aria-label=${label}>
      <strong>${label}</strong> ·
      <span role="status"
        >${selected.length} selected · ${matches.length} found</span
      >
      <div class="selected">
        ${repeat(
          selected,
          (key) => key,
          (key) => {
            const item = choices.find((c) => c.key === key);
            const title = item
              ? [item.group, item.label].filter(Boolean).join(' / ')
              : fallback(key) + ' (unavailable)';
            return html`<button
              type="button"
              aria-label=${'Remove ' + title}
              @click=${(event: Event) => {
                const parent = (event.currentTarget as HTMLElement).closest(
                  'section'
                );
                remove(key);
                void this.updateComplete.then(() =>
                  parent?.querySelector('input')?.focus()
                );
              }}
            >
              ${title} ×
            </button>`;
          }
        )}
      </div>
      <input
        type="search"
        aria-label=${'Search ' + label}
        placeholder=${'Search ' + label.toLowerCase()}
        .value=${query}
        @input=${(event: Event) => {
          this.queries = {
            ...this.queries,
            [label]: (event.target as HTMLInputElement).value,
          };
          this.limits = { ...this.limits, [label]: pageSize };
        }}
      />
      ${
        visible.length
          ? repeat(
              visible,
              (item) => JSON.stringify([item.group, item.key]),
              (item, i) => html`
                ${item.group && visible[i - 1]?.group !== item.group ? html`<small>${item.group}</small>` : nothing}
                <label
                  ><input
                    type="checkbox"
                    .value=${item.key}
                    aria-label=${[item.label, item.group].filter(Boolean).join(' · ')}
                    .checked=${selected.includes(item.key)}
                    @change=${() => (selected.includes(item.key) ? remove(item.key) : update([...selected, item.key]))}
                  />${item.label}</label
                >
              `
            )
          : html`<p>No matches</p>`
      }
      ${
        matches.length > limit
          ? html`<button
              type="button"
              @click=${() => {
                this.limits = { ...this.limits, [label]: limit + pageSize };
              }}
            >
              Show more ${label.toLowerCase()}
            </button>`
          : nothing
      }
    </section>`;
  }

  render() {
    const scope = this.scope;
    const current =
      this.mode ??
      this.referenceMode ??
      (hasExceptions(scope) || scope.tools.length || scope.servers.length
        ? scopeMode(scope)
        : 'targets');
    const mode = current === 'agents' ? 'all' : current;
    const set = (patch: Partial<Scope>) =>
      this.changeScope({ ...scope, ...patch }, mode);
    const seen = new Set<string>();
    const routes = this.routes
      .filter((t) => !t.missing_tool)
      .map((t) => ({
        group:
          t.source === 'builtin'
            ? 'preloop-mcp'
            : t.source === 'mcp'
              ? t.source_name
              : '',
        label: t.name,
      }))
      .filter((route) => {
        const key = JSON.stringify([route.group, route.label]);
        if (seen.has(key)) return false;
        seen.add(key);
        return true;
      });
    if (!routes.length)
      routes.push(...this.tools.map((label) => ({ label, group: '' })));
    const servers = [
      ...new Set([
        ...this.servers,
        ...routes.map((t) => t.group).filter(Boolean),
      ]),
    ].map((key) => ({ key, label: key, group: '' }));
    const pair = (server: string, tool: string) =>
      JSON.stringify([server, tool]);
    const choices = (except: boolean) => {
      const tools = routes
        .filter((t) => !except || t.group)
        .map((t) => ({ ...t, key: except ? pair(t.group, t.label) : t.label }));
      const ids = scope.exclude_tools?.map((t) => pair(t.server, t.tool)) || [];
      return html`${this.picker(
          except ? 'Excluded tools' : 'Tools',
          tools,
          except ? ids : scope.tools,
          (items) => {
            if (!except) set({ tools: items });
            else
              set({
                exclude_tools: items.map((id) => {
                  const [server, tool] = JSON.parse(id);
                  return { server, tool };
                }),
              });
          },
          (key) => (except ? JSON.parse(key).join(' / ') : key)
        )}
        <details
          ?open=${!!(except ? scope.exclude_servers : scope.servers)?.length}
        >
          <summary>
            ${except ? 'Exclude MCP servers' : 'MCP servers'} ·
            ${(except ? scope.exclude_servers : scope.servers)?.length || 0}
            selected
          </summary>
          <p>
            ${except ? 'Excludes every tool on these servers, including future tools.' : 'When both lists are set, a call must match both.'}
          </p>
          ${this.picker(except ? 'Excluded servers' : 'Servers', servers, except ? scope.exclude_servers || [] : scope.servers, (items) => set(except ? { exclude_servers: items } : { servers: items }))}
        </details>`;
    };
    return html`<fieldset>
        <legend>Apply to</legend>
        <div class="choices">
          ${modes.map(
            ([value, label]) =>
              html`<label
                ><input
                  type="radio"
                  name="scope-mode"
                  .value=${value}
                  .checked=${mode === value}
                  @change=${() => {
                    this.referenceMode = value;
                    this.changeScope(
                      { agents: scope.agents, tools: [], servers: [] },
                      value
                    );
                  }}
                />${label}</label
              >`
          )}
        </div>
      </fieldset>
      ${this.mode !== undefined ? html`<p>Tool and server choices only affect tool inputs and results. Model prompts and replies use the agent selection alone.</p>` : nothing}
      ${mode === 'all' ? nothing : choices(mode === 'except')}
      ${
        mode === 'targets'
          ? html`<details ?open=${hasExceptions(scope)}>
              <summary>Exceptions</summary>
              ${choices(true)}
            </details>`
          : nothing
      }
      <details ?open=${!!scope.agents.length}>
        <summary>
          ${scope.agents.length ? scope.agents.length + ' selected agents' : 'All agents'}
        </summary>
        ${this.picker(
          'Agents',
          this.agents.map((item) => ({
            label: item.name,
            key: item.id,
            group: '',
          })),
          scope.agents,
          (agents) => set({ agents })
        )}
      </details>`;
  }
}
