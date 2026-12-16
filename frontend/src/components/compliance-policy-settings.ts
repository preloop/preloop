import { consoleHref } from '../console-route-aliases';
import { isNewConsole } from '../utils/console-preferences';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import './budget-limits-dialog';
import consoleStyles from '../styles/console-styles.css?inline';
import {
  getBudgetPolicies,
  getFeatures,
  getTools,
  getUserProfile,
  hasPermission,
} from '../api';
import {
  getEnforcementPolicy,
  saveEnforcementPolicy,
  type EnforcementPolicy,
} from '../extension-enforcement-api';
import {
  getFleetRules,
  saveFleetRules,
  type FleetRule,
  type FleetRuleSet,
} from '../device-fleet-api';
import {
  runnerPolicyRequest,
  type RunnerPolicy,
  type RunnerRequirement,
} from '../api/runner-policy';
import {
  DEFAULT_ONBOARDING_DAYS,
  EXTENSION_MODES,
  RUNNER_REQUIREMENTS,
  SECTION_IDS,
  alertForMode,
  budgetSummary,
  complianceDefaults,
  extensionMode,
  isRestrictedTool,
  noPoliciesConfigured,
  onboardingConsequence,
  optionsForMode,
  runnerOverrides,
  type BudgetLimitLike,
  type ComplianceDefault,
  type DefaultKey,
  type ExtensionMode,
  type ToolLike,
} from '../compliance-settings';
import { confirmDialog, showToast } from './confirm-dialog';

export const EXTENSIONS_HREF = '/console/agents?section=extensions';
export const RUNNERS_HREF = '/console/settings/runners';
export const REDACTION_HREF = '/console/policies?tab=sensitive-data';
export const POLICIES_HREF = '/console/policies';
export const AGENTS_HREF = '/console/agents#not-yet-governed';
export const SET_UP_TITLE = 'Set up compliance';

/** What this account may see and change, resolved once per load. */
export interface ComplianceAccess {
  fleet: boolean;
  runnerPolicy: boolean;
  manageAgents: boolean;
  viewFleet: boolean;
  manageFleet: boolean;
  viewPolicies: boolean;
  managePolicies: boolean;
  viewCost: boolean;
  manageBudgets: boolean;
}

/** Overridable reads and writes; the defaults are the shared API clients. */
export interface ComplianceSettingsDeps {
  access: () => Promise<ComplianceAccess>;
  enforcement: () => Promise<EnforcementPolicy>;
  saveEnforcement: (policy: EnforcementPolicy) => Promise<EnforcementPolicy>;
  fleetRules: () => Promise<FleetRuleSet>;
  saveFleetRules: (
    items: FleetRule[],
    unknown: Record<string, unknown>
  ) => Promise<FleetRuleSet>;
  runnerPolicy: () => Promise<RunnerPolicy>;
  saveRunnerPolicy: (policy: RunnerPolicy) => Promise<RunnerPolicy>;
  budgets: () => Promise<BudgetLimitLike[]>;
  tools: () => Promise<ToolLike[]>;
  confirm: (title: string, message: string) => Promise<boolean>;
}

async function loadAccess(): Promise<ComplianceAccess> {
  const [features, user] = await Promise.all([getFeatures(), getUserProfile()]);
  const can = (permission: string) =>
    hasPermission(user.permissions, permission);
  const fleet = features.features.fleet_coverage === true;
  return {
    fleet,
    runnerPolicy: features.features.runner_requirement_policy === true,
    manageAgents: can('manage_agents'),
    viewFleet: fleet && can('view_device_fleet'),
    manageFleet: fleet && can('manage_device_fleet'),
    viewPolicies: can('view_policies'),
    managePolicies: can('manage_policies'),
    viewCost: can('view_cost'),
    manageBudgets: can('manage_budgets'),
  };
}

export const defaultDeps: ComplianceSettingsDeps = {
  access: loadAccess,
  enforcement: getEnforcementPolicy,
  saveEnforcement: saveEnforcementPolicy,
  fleetRules: () => getFleetRules(),
  saveFleetRules: (items, unknown) => saveFleetRules(items, undefined, unknown),
  runnerPolicy: () => runnerPolicyRequest<RunnerPolicy>('runner-policy'),
  saveRunnerPolicy: (policy) =>
    runnerPolicyRequest<RunnerPolicy>('runner-policy', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(policy),
    }),
  budgets: () => getBudgetPolicies(),
  tools: () => getTools(),
  confirm: (title, message) =>
    confirmDialog({ title, message, confirmLabel: 'Save' }),
};

/** One line naming what the paid editions add, for the checks missing here. */
export function editionNote(access: ComplianceAccess): string | null {
  const missing: string[] = [];
  if (!access.fleet)
    missing.push(
      'warnings on unapproved extensions',
      'required onboarding of discovered agents',
      'a register across people and devices'
    );
  if (!access.runnerPolicy) missing.push('a required or forbidden runner');
  if (!missing.length) return null;
  const list =
    missing.length === 1
      ? missing[0]
      : `${missing.slice(0, -1).join(', ')} and ${missing[missing.length - 1]}`;
  return `Preloop Cloud Team and Preloop Enterprise add ${list}.`;
}

const settle = <T>(promise: Promise<T>): Promise<T | null> =>
  promise.catch(() => null);

/**
 * The top of Settings > Compliance: one row per check the Overview
 * Compliance card evaluates, each with its current setting and, for people
 * allowed to change it, the control that changes it. Every row reads and
 * writes the store its own page uses, so this page and that page can never
 * disagree.
 */
@customElement('compliance-policy-settings')
export class CompliancePolicySettings extends LitElement {
  @property({ attribute: false }) deps: ComplianceSettingsDeps = defaultDeps;

  @state() private loaded = false;
  @state() private access: ComplianceAccess | null = null;
  @state() private enforcement: EnforcementPolicy | null = null;
  @state() private rules: FleetRuleSet | null = null;
  @state() private runner: RunnerPolicy | null = null;
  @state() private budgets: BudgetLimitLike[] | null = null;
  @state() private tools: ToolLike[] | null = null;
  @state() private busy = '';
  @state() private error = '';
  @state() private budgetOpen = false;
  @state() private onboardingDays = DEFAULT_ONBOARDING_DAYS;
  @state() private chosenDefaults = new Set<DefaultKey>();

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      h2 {
        font-size: var(--console-text-card-title);
        margin: 0 0 var(--sl-spacing-small);
      }
      section + section {
        margin-top: var(--sl-spacing-large);
      }
      .rows {
        display: grid;
      }
      .row {
        display: grid;
        grid-template-columns: minmax(10rem, 14rem) 1fr auto;
        gap: var(--sl-spacing-small) var(--sl-spacing-medium);
        align-items: center;
        padding: var(--sl-spacing-small) 0;
        border-bottom: 1px solid var(--console-hairline);
        scroll-margin-top: var(--sl-spacing-large);
      }
      .row:last-child {
        border-bottom: none;
      }
      .row:target,
      .row.highlight {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: 4px;
        border-radius: var(--sl-border-radius-medium);
      }
      .name {
        font-weight: 600;
      }
      .value strong {
        font-weight: 600;
      }
      .meta,
      .value .sub {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .value .sub {
        display: block;
      }
      .control {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small);
        justify-content: flex-end;
      }
      .control sl-select {
        min-width: 9rem;
      }
      .control sl-input {
        width: 6.5rem;
      }
      .defaults ul {
        list-style: none;
        padding: 0;
        margin: 0 0 var(--sl-spacing-medium);
        display: grid;
        gap: var(--sl-spacing-small);
      }
      .defaults .sub {
        display: block;
        margin-left: 1.75rem;
      }
      .error {
        color: var(--sl-color-danger-700);
      }
      @media (max-width: 640px) {
        .row {
          grid-template-columns: 1fr;
        }
        .control {
          justify-content: flex-start;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
  }

  async load(): Promise<void> {
    this.error = '';
    const access = await settle(this.deps.access());
    this.access = access;
    if (!access) {
      this.loaded = true;
      this.dispatchEvent(new CustomEvent('settings-loaded'));
      return;
    }
    const [enforcement, rules, runner, budgets, tools] = await Promise.all([
      // The enforcement policy is administrator-only: marketplace headers
      // may hold credentials.
      access.manageAgents
        ? settle(this.deps.enforcement())
        : Promise.resolve(null),
      access.viewFleet ? settle(this.deps.fleetRules()) : Promise.resolve(null),
      access.runnerPolicy && access.viewPolicies
        ? settle(this.deps.runnerPolicy())
        : Promise.resolve(null),
      access.viewCost ? settle(this.deps.budgets()) : Promise.resolve(null),
      settle(this.deps.tools()),
    ]);
    this.enforcement = enforcement;
    this.rules = rules;
    this.runner = runner;
    this.budgets = Array.isArray(budgets) ? budgets : null;
    this.tools = Array.isArray(tools) ? tools : null;
    const onboarding = this.rule('discovered_not_onboarded');
    if (onboarding?.days) this.onboardingDays = onboarding.days;
    this.chosenDefaults = new Set(this.defaults.map((d) => d.key));
    this.loaded = true;
    this.dispatchEvent(new CustomEvent('settings-loaded'));
  }

  private rule(name: FleetRule['rule']): FleetRule | null {
    return this.rules?.items.find((r) => r.rule === name) ?? null;
  }

  get mode(): ExtensionMode | null {
    if (!this.enforcement) return null;
    // Warn lives in the fleet rule: unread, the mode is unknown, not Record.
    if (this.access?.fleet && !this.rules) return null;
    return extensionMode(
      this.enforcement.options,
      this.rule('unapproved_extension')
    );
  }

  /** True only when every setting was read and none is configured. */
  get unconfigured(): boolean {
    if (!this.loaded || !this.access) return false;
    const onboarding = this.rule('discovered_not_onboarded');
    return noPoliciesConfigured({
      mode: this.mode,
      // On a fleet edition an unread onboarding rule is unknown, not unset.
      onboardingRequired: onboarding
        ? onboarding.enabled
        : this.access.fleet
          ? null
          : false,
      runnerRequirement: this.runner?.account.requirement ?? null,
      runnerOverrides: this.runner ? runnerOverrides(this.runner) : 0,
      budgetLimits: this.budgets
        ? this.budgets.filter(
            (p) => (p.soft_limit_usd ?? 0) > 0 || (p.hard_limit_usd ?? 0) > 0
          ).length
        : null,
      restrictedTools: this.tools
        ? this.tools.filter(isRestrictedTool).length
        : null,
    });
  }

  private get defaults(): ComplianceDefault[] {
    const access = this.access;
    if (!access) return [];
    return complianceDefaults({
      fleet: access.fleet && this.rules !== null,
      canManageAgents: access.manageAgents && this.enforcement !== null,
      canManageFleet: access.manageFleet && this.rules !== null,
    });
  }

  /** Scroll to and outline a row; used for links from the Overview card. */
  reveal(id: string): boolean {
    const target = this.renderRoot.querySelector<HTMLElement>(
      `#${CSS.escape(id)}`
    );
    if (!target) return false;
    target.scrollIntoView({ block: 'start' });
    target.classList.add('highlight');
    window.setTimeout(() => target.classList.remove('highlight'), 2400);
    return true;
  }

  private async run(key: string, work: () => Promise<void>): Promise<void> {
    if (this.busy) return;
    this.busy = key;
    this.error = '';
    try {
      await work();
      this.dispatchEvent(
        new CustomEvent('compliance-settings-changed', {
          bubbles: true,
          composed: true,
        })
      );
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'The setting was not saved.';
    } finally {
      this.busy = '';
    }
  }

  private async writeRules(
    change: (rule: FleetRule) => FleetRule | null
  ): Promise<void> {
    if (!this.rules) return;
    const items = this.rules.items.map((rule) => change(rule) ?? rule);
    this.rules = await this.deps.saveFleetRules(items, this.rules.unknown);
  }

  private async writeMode(mode: ExtensionMode): Promise<void> {
    const policy = this.enforcement;
    if (!policy) return;
    if (
      optionsForMode(policy.options, mode).deny_unapproved_at_runtime !==
      policy.options.deny_unapproved_at_runtime
    )
      this.enforcement = await this.deps.saveEnforcement({
        ...policy,
        options: optionsForMode(policy.options, mode),
      });
    const alert = alertForMode(mode);
    if (alert !== null && this.access?.manageFleet && this.rules)
      await this.writeRules((rule) =>
        rule.rule === 'unapproved_extension' && rule.enabled !== alert
          ? {
              ...rule,
              enabled: alert,
              channels: rule.channels.length ? rule.channels : ['attention'],
            }
          : null
      );
  }

  private async changeMode(event: Event): Promise<void> {
    const select = event.target as HTMLSelectElement;
    const next = select.value as ExtensionMode;
    const current = this.mode;
    // Keep the saved mode on screen until the server accepts the change.
    select.value = current ?? '';
    if (!current || next === current || !this.access?.manageAgents) return;
    const label = EXTENSION_MODES.find(([m]) => m === next)?.[1] ?? next;
    const detail = EXTENSION_MODES.find(([m]) => m === next)?.[2] ?? '';
    if (
      !(await this.deps.confirm(
        `Set unapproved extensions to ${label}?`,
        detail
      ))
    )
      return;
    await this.run('mode', async () => {
      await this.writeMode(next);
      showToast(`Unapproved extensions: ${label}.`, 'success');
    });
  }

  private async changeOnboarding(required: boolean): Promise<void> {
    if (!this.access?.manageFleet) return;
    const days = Math.max(1, Math.round(this.onboardingDays || 1));
    const message = required
      ? `A discovered agent not onboarded after ${days} ${days === 1 ? 'day' : 'days'} opens a finding.`
      : 'Discovered agents stay listed; no finding is opened.';
    if (
      !(await this.deps.confirm(
        required
          ? 'Require discovered agents to be onboarded?'
          : 'Stop requiring onboarding?',
        message
      ))
    ) {
      this.requestUpdate();
      return;
    }
    await this.run('onboarding', async () => {
      await this.writeRules((rule) =>
        rule.rule === 'discovered_not_onboarded'
          ? {
              ...rule,
              enabled: required,
              days,
              channels: rule.channels.length ? rule.channels : ['attention'],
            }
          : null
      );
      showToast('Onboarding requirement saved.', 'success');
    });
  }

  private async changeRunner(event: Event): Promise<void> {
    const select = event.target as HTMLSelectElement;
    const next = select.value as RunnerRequirement;
    const policy = this.runner;
    select.value = policy?.account.requirement ?? '';
    if (
      !policy ||
      !this.access?.managePolicies ||
      next === policy.account.requirement
    )
      return;
    const label = RUNNER_REQUIREMENTS.find(([r]) => r === next)?.[1] ?? next;
    if (
      !(await this.deps.confirm(
        `Set the account runner policy to ${label}?`,
        'Applies to everyone without a role or team override.'
      ))
    )
      return;
    await this.run('runner', async () => {
      this.runner = await this.deps.saveRunnerPolicy({
        ...policy,
        account: {
          ...policy.account,
          requirement: next,
          mandated_capabilities:
            next === 'required' ? policy.account.mandated_capabilities : [],
        },
      });
      window.dispatchEvent(new Event('runner-policy-changed'));
      showToast(`Runner policy: ${label}.`, 'success');
    });
  }

  private async applyDefaults(): Promise<void> {
    const chosen = this.defaults.filter((d) => this.chosenDefaults.has(d.key));
    if (!chosen.length) return;
    await this.run('defaults', async () => {
      for (const item of chosen) {
        if (item.key === 'extension-mode')
          await this.writeMode(item.mode ?? 'block');
        if (item.key === 'onboarding')
          await this.writeRules((rule) =>
            rule.rule === 'discovered_not_onboarded'
              ? {
                  ...rule,
                  enabled: true,
                  days: DEFAULT_ONBOARDING_DAYS,
                  channels: rule.channels.length
                    ? rule.channels
                    : ['attention'],
                }
              : null
          );
      }
      showToast(
        `${chosen.length} ${chosen.length === 1 ? 'default' : 'defaults'} applied.`,
        'success'
      );
    });
  }

  private toggleDefault(key: DefaultKey, on: boolean): void {
    const next = new Set(this.chosenDefaults);
    if (on) next.add(key);
    else next.delete(key);
    this.chosenDefaults = next;
  }

  private renderSetUp() {
    const defaults = this.defaults;
    return html`<section
      class="content-card defaults"
      aria-labelledby="setup-title"
      data-testid="setup"
    >
      <h2 id="setup-title">${SET_UP_TITLE}</h2>
      <p class="meta">
        No compliance policies are configured on this account.
        ${
          defaults.length
            ? 'These defaults are a starting point. Nothing is saved until you apply them.'
            : 'Someone who manages agents or the device fleet can set them up here.'
        }
      </p>
      ${
        defaults.length
          ? html`<ul>
                ${defaults.map(
                  (item) =>
                    html`<li data-default=${item.key}>
                      <sl-checkbox
                        ?checked=${this.chosenDefaults.has(item.key)}
                        @sl-change=${(e: Event) =>
                          this.toggleDefault(
                            item.key,
                            (e.target as HTMLInputElement).checked
                          )}
                        >${item.title}</sl-checkbox
                      >
                      <span class="meta sub">${item.detail}</span>
                    </li>`
                )}
                <li class="meta">
                  Budget limits and tool rules need amounts and names only you
                  know: set them in the rows below.
                </li>
              </ul>
              <sl-button
                variant="primary"
                size="small"
                data-testid="apply-defaults"
                ?loading=${this.busy === 'defaults'}
                ?disabled=${!!this.busy || this.chosenDefaults.size === 0}
                @click=${this.applyDefaults}
                >Apply ${this.chosenDefaults.size}
                ${this.chosenDefaults.size === 1 ? 'default' : 'defaults'}</sl-button
              >`
          : nothing
      }
    </section>`;
  }

  private renderRow(
    id: string,
    name: string,
    value: unknown,
    control: unknown = nothing
  ) {
    return html`<div class="row" id=${id} data-row=${id}>
      <div class="name">${name}</div>
      <div class="value">${value}</div>
      <div class="control">${control}</div>
    </div>`;
  }

  private renderExtensions() {
    const mode = this.mode;
    const access = this.access!;
    const option = EXTENSION_MODES.find(([m]) => m === mode);
    const value = option
      ? html`<strong>${option[1]}</strong>
          <span class="sub">${option[2]}</span>`
      : html`<span class="meta" data-testid="mode-unknown"
          >${
            access.manageAgents && this.enforcement
              ? 'Unknown: the device fleet alert rule could not be read.'
              : 'Visible to people who manage agents.'
          }</span
        >`;
    const control =
      access.manageAgents && mode
        ? html`<sl-select
              size="small"
              aria-label="Unapproved extensions"
              data-control="extension-mode"
              value=${mode}
              ?disabled=${!!this.busy}
              @sl-change=${this.changeMode}
            >
              ${EXTENSION_MODES.map(
                ([m, label]) =>
                  html`<sl-option
                    value=${m}
                    ?disabled=${m === 'warn' && !access.manageFleet}
                    >${label}</sl-option
                  >`
              )}
            </sl-select>
            <a href=${consoleHref(EXTENSIONS_HREF)}>Extensions</a>`
        : html`<a href=${consoleHref(EXTENSIONS_HREF)}>Extensions</a>`;
    return this.renderRow(
      SECTION_IDS.extensions,
      'Unapproved extensions',
      value,
      control
    );
  }

  private renderOnboarding() {
    const access = this.access!;
    const rule = this.rule('discovered_not_onboarded');
    if (!access.fleet || !rule)
      return this.renderRow(
        SECTION_IDS.onboarding,
        'Discovered agents',
        html`Listed under Agents, not required.
          <span class="sub"
            >${
              access.fleet
                ? 'Visible to people who view the device fleet.'
                : 'Requiring onboarding needs the device fleet.'
            }</span
          >`,
        html`<a href=${AGENTS_HREF}>Agents</a>`
      );
    return this.renderRow(
      SECTION_IDS.onboarding,
      'Discovered agents must be onboarded',
      html`<strong>${rule.enabled ? 'Required' : 'Not required'}</strong>
        <span class="sub" data-testid="onboarding-consequence"
          >${onboardingConsequence(rule)}</span
        >`,
      access.manageFleet
        ? html`<sl-input
              type="number"
              size="small"
              min="1"
              aria-label="Days to onboard"
              data-control="onboarding-days"
              .value=${String(this.onboardingDays)}
              ?disabled=${!!this.busy}
              @sl-change=${(e: Event) => {
                this.onboardingDays = Number(
                  (e.target as HTMLInputElement).value
                );
                if (rule.enabled) void this.changeOnboarding(true);
              }}
            >
              <span slot="suffix">days</span>
            </sl-input>
            <sl-switch
              size="small"
              data-control="onboarding"
              ?checked=${rule.enabled}
              ?disabled=${!!this.busy}
              @sl-change=${(e: Event) =>
                this.changeOnboarding((e.target as HTMLInputElement).checked)}
              >Required</sl-switch
            >`
        : nothing
    );
  }

  private renderRunner() {
    const access = this.access!;
    const policy = this.runner;
    if (!access.runnerPolicy || !policy)
      return this.renderRow(
        SECTION_IDS.runner,
        'Runner policy',
        access.runnerPolicy
          ? html`<span class="meta">Visible to people who view policies.</span>`
          : html`Optional.
              <span class="sub"
                >Agents may run with or without a Preloop runner.</span
              >`
      );
    const overrides = runnerOverrides(policy);
    const label =
      RUNNER_REQUIREMENTS.find(
        ([r]) => r === policy.account.requirement
      )?.[1] ?? policy.account.requirement;
    return this.renderRow(
      SECTION_IDS.runner,
      'Runner policy',
      html`<strong>${label}</strong>
        <span class="sub"
          >${
            overrides
              ? `${overrides} role or team ${overrides === 1 ? 'override' : 'overrides'}`
              : 'No role or team overrides'
          }</span
        >`,
      html`${
          access.managePolicies
            ? html`<sl-select
                size="small"
                aria-label="Runner policy"
                data-control="runner"
                value=${policy.account.requirement}
                ?disabled=${!!this.busy}
                @sl-change=${this.changeRunner}
              >
                ${RUNNER_REQUIREMENTS.map(
                  ([r, text]) => html`<sl-option value=${r}>${text}</sl-option>`
                )}
              </sl-select>`
            : nothing
        } <a href=${consoleHref(RUNNERS_HREF)}>Overrides</a>`
    );
  }

  private renderBudgets() {
    const access = this.access!;
    const summary = this.budgets ? budgetSummary(this.budgets) : null;
    return this.renderRow(
      SECTION_IDS.budgets,
      'Budget limits',
      this.budgets
        ? summary
          ? html`<strong>${summary}</strong>
              <span class="sub"
                >Soft limits notify, hard limits stop requests.</span
              >`
          : html`No limits set.`
        : html`<span class="meta">Visible to people who view cost.</span>`,
      access.manageBudgets
        ? html`<sl-button
            size="small"
            data-control="budgets"
            @click=${() => (this.budgetOpen = true)}
            >${summary ? 'Edit limits' : 'Set limits'}</sl-button
          >`
        : nothing
    );
  }

  private renderPolicyRows() {
    const restricted = this.tools
      ? this.tools.filter(isRestrictedTool).length
      : null;
    return html`${this.renderRow(
      SECTION_IDS.redaction,
      'Redaction',
      html`Set in the policy file.
        <span class="sub"
          >Which fields are masked in requests, responses and stored
          records.</span
        >`,
      html`<a href=${consoleHref(REDACTION_HREF)}>Sensitive data</a>`
    )}
    ${this.renderRow(
      SECTION_IDS.blocks,
      'Policy blocks',
      restricted === null
        ? html`<span class="meta">Tool rules could not be read.</span>`
        : restricted
          ? html`<strong
                >${restricted}
                ${restricted === 1 ? 'tool restricted' : 'tools restricted'}</strong
              >
              <span class="sub">Disabled, approval-gated or rule-bound.</span>`
          : html`No tool is restricted.`,
      html`<a href=${consoleHref(POLICIES_HREF)}
        >${isNewConsole() ? 'Rules' : 'Policies'}</a
      >`
    )}`;
  }

  render() {
    if (!this.loaded) return nothing;
    const access = this.access;
    if (!access)
      return html`<p class="meta" data-testid="settings-unavailable">
        Policy settings could not be loaded.
      </p>`;
    const note = editionNote(access);
    return html`
      ${this.unconfigured ? this.renderSetUp() : nothing}
      <section
        class="content-card"
        aria-labelledby="policy-settings-title"
        data-testid="policy-settings"
      >
        <h2 id="policy-settings-title">Policy settings</h2>
        ${
          this.error
            ? html`<p class="error" role="alert" data-testid="settings-error">
                ${this.error}
              </p>`
            : nothing
        }
        <div class="rows">
          ${this.renderExtensions()} ${this.renderOnboarding()}
          ${this.renderRunner()} ${this.renderBudgets()}
          ${this.renderPolicyRows()}
          ${
            /*
             * Agent approval (approve an agent before it may run) is specified
             * separately and not built yet. Its row goes here, last, with the
             * same id pattern (policy-agent-approval) so the Overview card can
             * link to it.
             */
            nothing
          }
        </div>
        ${
          note
            ? html`<p class="meta" data-testid="edition-note">${note}</p>`
            : nothing
        }
      </section>
      <budget-limits-dialog
        ?open=${this.budgetOpen}
        billingEnabled
        @budget-limits-hide=${() => (this.budgetOpen = false)}
        @budget-policies-changed=${(
          e: CustomEvent<{ policies: BudgetLimitLike[] }>
        ) => (this.budgets = e.detail.policies)}
      ></budget-limits-dialog>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'compliance-policy-settings': CompliancePolicySettings;
  }
}
