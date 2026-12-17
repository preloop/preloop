import { Router } from '../router';
import { pressConsoleLink } from '../console-transition';
import { html, nothing } from 'lit';
import { customElement, state, property } from 'lit/decorators.js';
import { agentKindLabel } from '../utils/agent-kinds';
import { when } from '../views/authed/agent-collection';
import { DiscoveryRead } from './discovery-read';
import { request, DirectoryError } from './tool-directory';

const kinds: Record<string, string> = {
  skill: 'Skills',
  command: 'Commands',
  subagent: 'Subagents',
  mcp_server: 'MCP servers',
  plugin: 'Plugins',
  hook: 'Hooks',
  agent: 'Agent releases',
};
interface Draft {
  enabled: boolean;
  mode: 'review' | 'refuse';
  extension_kinds: string[];
  agent_kinds: string[];
  workflow_id: string | null;
  include_backlog: boolean;
}
interface Rule {
  revision: number;
  draft: Draft;
  agent_kinds: string[];
  workflows: { name: string; id: string }[];
  waiting: number;
  failed: number;
  missing: number | null;
  failed_device?: string;
  missing_device?: string;
  started_at?: string;
}
interface Impact {
  revision: number;
  backlog: number;
  checkable: number;
  manual: number;
  examples: { kind: string; name: string; devices: number }[];
  waiting: number;
  machines: number;
  organizations: { fail_mode: string; cache_seconds: number }[];
  options: Record<string, boolean>;
  overlay_revision: number;
  reviewers: string[];
  token: string;
}
const ruleName = 'New extensions need approval';
const address = '/console/rules?discovery=1';

@customElement('discovery-rule-form')
export class DiscoveryRuleForm extends DiscoveryRead<Rule> {
  @property({ type: Boolean }) summary = false;
  protected path = '/agents/discovery-rule';
  protected resource = 'discovery.rule';
  @state() private draft?: Draft;
  @state() private impact?: Impact;
  @state() private confirming = false;
  private preview?: AbortController;
  private dirty = false;
  private revision = 0;
  protected reset(): void {
    this.preview?.abort();
    this.draft = this.impact = undefined;
    this.confirming = this.dirty = false;
  }
  protected loaded(data: Rule): void {
    if (this.summary || !data.draft) return;
    if (this.dirty) {
      if (this.revision !== data.revision) {
        this.error = 'The saved rule changed. Reload before continuing.';
        this.impact = undefined;
      }
      return;
    }
    this.revision = data.revision;
    this.draft = { ...data.draft, include_backlog: false };
    void this.check();
  }
  private change(patch: Partial<Draft>): void {
    if (!this.draft || this.busy) return;
    this.dirty = true;
    this.message = '';
    this.draft = { ...this.draft, ...patch };
    void this.check();
  }
  private async check(): Promise<void> {
    this.preview?.abort();
    const { signal } = (this.preview = new AbortController());
    this.impact = undefined;
    this.confirming = false;
    this.error = '';
    const draft = this.draft!;
    if (!draft.extension_kinds.length || !draft.agent_kinds.length) {
      this.error = 'Choose at least one agent and one discovery kind.';
      return;
    }
    try {
      const data = await request<Impact>(this.path + '/preview', {
        method: 'POST',
        body: JSON.stringify(draft),
        signal,
      });
      if (!this.live || signal.aborted) return;
      if (data.revision !== this.revision) {
        this.error = 'The saved rule changed. Reload before continuing.';
        return;
      }
      this.impact = data;
    } catch (e) {
      if (this.live && !signal.aborted && !this.refused(e))
        this.error =
          e instanceof DirectoryError
            ? e.message
            : 'Could not check the rule. Retry here.';
    }
  }
  private async save(): Promise<void> {
    const draft = this.draft,
      impact = this.impact;
    if (
      !draft ||
      !impact ||
      !this.can('manage_agents') ||
      this.busy ||
      this.failed ||
      this.error
    )
      return;
    if (!this.confirming) {
      this.confirming = true;
      await this.updateComplete;
      this.renderRoot.querySelector<HTMLElement>('#confirm')?.focus();
      return;
    }
    this.stopRead();
    this.busy = true;
    try {
      const receipt = await request<Rule>(this.path, {
        method: 'PUT',
        body: JSON.stringify({ draft, token: impact.token }),
      });
      if (!this.live) return;
      this.changed();
      const saved = await request<Rule>(this.path);
      if (!this.live) return;
      if (
        receipt.revision !== impact.revision + 1 ||
        saved.revision !== receipt.revision ||
        [receipt, saved].some((r) =>
          Object.keys(draft).some(
            (k) =>
              JSON.stringify(r.draft[k as keyof Draft]) !==
              JSON.stringify(draft[k as keyof Draft])
          )
        )
      )
        throw new Error();
      this.data = saved;
      this.dirty = this.confirming = false;
      this.message =
        'Saved revision ' +
        saved.revision +
        '. ' +
        (saved.waiting
          ? saved.waiting + ' waiting for review.'
          : draft.enabled
            ? 'No matching discovery yet.'
            : 'Routing is off.');
      this.loaded(saved);
    } catch (e) {
      if (!this.live || this.refused(e)) return;
      this.changed();
      this.error =
        e instanceof DirectoryError
          ? e.message
          : 'Save could not be confirmed. Reload the current rule before retrying.';
      this.impact = undefined;
      this.confirming = false;
    } finally {
      this.busy = false;
    }
  }
  private options(
    field: 'agent_kinds' | 'extension_kinds',
    values: string[]
  ): unknown {
    const selected = this.draft![field];
    return html`<div class="options">
      ${values.map(
        (k) =>
          html`<label
            ><input
              type="checkbox"
              .checked=${selected.includes(k)}
              @change=${(e: Event) => this.change({ [field]: (e.target as HTMLInputElement).checked ? [...selected, k] : selected.filter((v) => v !== k) })}
            />${field === 'agent_kinds' ? agentKindLabel(k) : kinds[k]}</label
          >`
      )}
    </div>`;
  }
  private openRule(event: PointerEvent): void {
    if (
      event.pointerType !== 'touch' ||
      event.defaultPrevented ||
      event.button ||
      event.ctrlKey ||
      event.metaKey ||
      event.shiftKey ||
      event.altKey
    )
      return;
    // The editor shares this outlet. Let the link paint its pressed state
    // before replacing the list, even when both reads are already cached.
    event.preventDefault();
    const link = event.currentTarget as HTMLAnchorElement;
    requestAnimationFrame(() => {
      if (link.isConnected && this.live && !Router.go(address))
        location.assign(link.href);
    });
  }
  private gaps(rule: Rule): unknown {
    const link = (fp: string | undefined, label: string) =>
      fp
        ? html`<a
            @pointerdown=${pressConsoleLink}
            href=${'/console/devices/' + encodeURIComponent(fp) + '?tab=evidence'}
            >${label}</a
          >`
        : label;
    return html`<div class="options">
      <a @pointerdown=${pressConsoleLink} href="/console/inbox?kind=discoveries"
        >${rule.waiting} open review${rule.waiting === 1 ? '' : 's'}</a
      >
      ${rule.failed ? link(rule.failed_device, rule.failed + (rule.failed === 1 ? ' failed write' : ' failed writes')) : nothing}
      ${rule.missing ? link(rule.missing_device, rule.missing + (rule.missing === 1 ? ' missing report' : ' missing reports')) : nothing}
    </div>`;
  }
  render(): unknown {
    const r = this.data,
      d = this.draft,
      p = this.impact;
    if (!r?.draft)
      return this.summary || this.denied
        ? this.feedback()
        : html`<main class="page">
            <header>
              <div>
                <a @pointerdown=${pressConsoleLink} href="/console/rules"
                  >Rules</a
                >
                <h1 tabindex="-1">${ruleName}</h1>
                <small data-skeleton-facts
                  >Review each new or changed definition once across this
                  account.</small
                >
              </div>
            </header>
            ${this.feedback(6)}
          </main>`;
    const saved = r.draft;
    const state = saved.enabled
      ? html`<sl-badge variant="success" pill>On</sl-badge>`
      : html`<sl-badge variant="neutral" pill>Off</sl-badge>`;
    if (this.summary)
      return html`${this.feedback()}
        <section class="surface line">
          <div>
            <div class="options">
              <a
                @pointerdown=${pressConsoleLink}
                @click=${this.openRule}
                href=${address}
                >${ruleName}</a
              >${state}
            </div>
            <small
              >Discovery · ${saved.agent_kinds.map(agentKindLabel).join(', ')} ·
              ${saved.mode === 'review' ? 'Review only' : 'Refuse where supported'}</small
            >
          </div>
          ${this.gaps(r)}
        </section>`;
    if (!d) return nothing;
    const supported =
      d.agent_kinds.includes('claude_code') &&
      d.extension_kinds.some((k) =>
        ['skill', 'command', 'subagent', 'mcp_server'].includes(k)
      );
    const refuse = d.enabled && d.mode === 'refuse';
    const route = p
      ? p.reviewers.join(', ') || 'Eligible account admins'
      : 'Checking reviewers…';
    const verb = d.enabled
      ? saved.enabled
        ? 'Save rule'
        : 'Enable rule'
      : 'Disable rule';
    const toggle = (e: Event) =>
      this.change({ enabled: (e.target as HTMLInputElement).checked });
    return html`<main class="page">
      <header>
        <div>
          <a @pointerdown=${pressConsoleLink} href="/console/rules">Rules</a>
          <h1 tabindex="-1">${ruleName}</h1>
          <small
            >Review each new or changed definition once across this
            account.</small
          >
        </div>
        ${!this.confirming ? html`<sl-button size="small" variant="primary" ?disabled=${!p || this.failed || !!this.error || !this.dirty} @click=${this.save}>Review changes</sl-button>` : nothing}
      </header>
      ${this.feedback()}
      ${
        this.error
          ? html`<div class="actions">
              <sl-button
                size="small"
                @click=${() => {
                  this.dirty = false;
                  void this.load();
                }}
                >Reload rule</sl-button
              ><sl-button size="small" @click=${this.check}
                >Retry preview</sl-button
              >
            </div>`
          : nothing
      }
      <section class="surface">
        <h2>When a discovery arrives</h2>
        <div class="line">
          <div>
            ${route} · One Inbox item per definition and change
            <small
              >Changed pinned content opens a new review. Existing decisions
              stay in place.</small
            >
          </div>
          ${state}
        </div>
        ${
          this.confirming
            ? html`<div class="line">
                <div>
                  ${d.agent_kinds.map(agentKindLabel).join(', ')}<small
                    >${d.extension_kinds.map((k) => kinds[k]).join(', ')}</small
                  >
                </div>
              </div>`
            : html`
                <label class="line"
                  ><span>Route new discoveries to Inbox</span
                  ><input
                    type="checkbox"
                    .checked=${d.enabled}
                    @change=${toggle}
                /></label>
                ${(['review', 'refuse'] as const).map(
                  (mode) =>
                    html`<label class="line">
                      <div>
                        <strong
                          >${mode === 'review' ? 'Review only' : 'Refuse until approved'}</strong
                        >
                        <small
                          >${mode === 'review' ? 'Send discoveries to Inbox. Leave existing checks in place.' : supported ? 'Only on supported checks. The caller must try again after approval.' : 'Select a supported Claude Code kind first.'}</small
                        >
                      </div>
                      <input
                        type="radio"
                        name="mode"
                        .checked=${d.mode === mode}
                        ?disabled=${mode === 'refuse' && !supported}
                        @change=${() => this.change({ mode })}
                    /></label>`
                )}
                <details>
                  <summary>
                    Scope and reviewers · ${d.agent_kinds.length} agent
                    type${d.agent_kinds.length === 1 ? '' : 's'} ·
                    ${d.extension_kinds.length}
                    kind${d.extension_kinds.length === 1 ? '' : 's'}
                  </summary>
                  ${this.options('agent_kinds', r.agent_kinds)}${this.options('extension_kinds', Object.keys(kinds))}
                  <label class="line"
                    ><span>Approval workflow</span
                    ><select
                      @change=${(e: Event) => this.change({ workflow_id: (e.target as HTMLSelectElement).value || null })}
                    >
                      <option value="" .selected=${!d.workflow_id}>
                        Eligible account admins
                      </option>
                      ${d.workflow_id && !r.workflows.some((w) => w.id === d.workflow_id) ? html`<option value=${d.workflow_id} selected disabled>Saved workflow unavailable</option>` : nothing}
                      ${r.workflows.map((w) => html`<option value=${w.id} .selected=${d.workflow_id === w.id}>${w.name}</option>`)}
                    </select></label
                  >
                  <small
                    >Simple workflows with one decision and no required reason
                    can route reviews to people who manage agents. Account
                    admins cover an unavailable route.</small
                  >
                </details>
                ${d.enabled ? html`<label class="line"><span>Include existing undecided items ${p ? '(' + p.backlog + ')' : ''}</span><input type="checkbox" .checked=${d.include_backlog} @change=${(e: Event) => this.change({ include_backlog: (e.target as HTMLInputElement).checked })} /></label>` : nothing}
              `
        }
        <div class="line">
          <div>
            Limits<small
              >Offline or disabled checks can miss calls. A check that fails
              open lets a call through. Hooks cannot be refused individually.
              Unreported names, missing hashes and mixed content need manual
              checks.</small
            >
            ${p?.organizations.map((o) => html`<small>Organization cache · ${o.cache_seconds} seconds · Fails ${o.fail_mode} on expiry</small>`)}
          </div>
        </div>
      </section>
      <section class="surface">
        <h2>What this allows</h2>
        ${
          p
            ? html`<div class="line">
                  <div>
                    ${refuse ? 'A current Claude Code check refuses named third-party skills, commands, subagents or MCP servers in the selected scope while waiting.' : 'Existing runtime checks and device settings stay in place.'}
                    <small
                      >${p.machines} reporting
                      machine${p.machines === 1 ? '' : 's'} · ${p.waiting}
                      existing review${p.waiting === 1 ? '' : 's'} in scope ·
                      ${p.backlog} other undecided
                      item${p.backlog === 1 ? '' : 's'}</small
                    >
                  </div>
                  <sl-badge pill variant="neutral"
                    >${refuse ? 'Refused' : 'Review only'}</sl-badge
                  >
                </div>
                ${
                  refuse
                    ? html`<div class="line">
                        <div>
                          ${p.checkable} known
                          definition${p.checkable === 1 ? '' : 's'} with a
                          supported check · ${p.manual}
                          need${p.manual === 1 ? 's' : ''} manual review
                          ${p.examples.map((item) => html`<small>${item.name} · ${item.kind === 'mcp_server' ? 'MCP server' : item.kind} · ${item.devices} device${item.devices === 1 ? '' : 's'}</small>`)}
                          <small
                            >Existing denials stay in force where checked. A
                            first use before reporting may get through.</small
                          >
                        </div>
                      </div>`
                    : nothing
                }
                <div class="line">
                  <div>
                    Plugins and hooks need a local check. A saved decision
                    cannot prove use.
                    <small
                      >Device settings revision ${p.overlay_revision} · Delivery
                      ${p.options.deliver_to_devices ? 'on' : 'off'} · Managed
                      hooks only ${p.options.managed_hooks_only ? 'on' : 'off'}
                      · Separate runtime checks
                      ${p.options.deny_unapproved_at_runtime ? 'on' : 'off'}</small
                    >
                  </div>
                  <sl-badge variant="neutral" pill>Cannot tell yet</sl-badge>
                </div>`
            : this.error
              ? nothing
              : html`${[1, 2].map(
                  () =>
                    html`<div class="line" aria-busy="true">
                      <div class="preview-slot">
                        <sl-skeleton effect="none"></sl-skeleton
                        ><small
                          ><sl-skeleton effect="none"></sl-skeleton
                        ></small>
                      </div>
                    </div>`
                )}`
        }
      </section>
      ${
        this.confirming && p
          ? html`<section class="surface" id="confirm" tabindex="-1">
              <h2>Review changes</h2>
              <p>
                ${d.enabled ? html`Send new discoveries to ${route}. ${d.include_backlog ? 'Include' : 'Leave out'} ${p.backlog} existing undecided items. ${refuse ? 'Refuse supported calls until approved.' : 'Leave runtime behavior unchanged.'}` : 'Stop new reviews and close waiting discovery items. Existing decisions and device follow-ups remain.'}
              </p>
              <div class="actions">
                <sl-button
                  size="small"
                  ?disabled=${this.busy}
                  @click=${() => (this.confirming = false)}
                  >Back</sl-button
                >
                <sl-button
                  size="small"
                  variant="primary"
                  ?disabled=${this.busy}
                  ?loading=${this.busy}
                  @click=${this.save}
                  >${verb}</sl-button
                >
              </div>
            </section>`
          : nothing
      }
      <div class="actions">
        ${this.gaps(r)}<a
          @pointerdown=${pressConsoleLink}
          href="/console/agents/extensions#extension-enforcement"
          >Device settings</a
        >
        ${r.started_at ? html`<small>Started ${when(r.started_at)}</small>` : nothing}
      </div>
    </main>`;
  }
}
