import { consoleHref } from './console-route-aliases';
/**
 * Policy settings shown on Settings > Compliance.
 *
 * Every value here is read from, and written back to, the store the owning
 * page already uses: the Claude Code enforcement policy (Extensions tab), the
 * device fleet alert rules, the runner policy, budget policies and the tool
 * configurations behind the Policies page. Nothing is stored twice.
 */
import type { EnforcementOptions } from './extension-enforcement-api';
import type { FleetRule } from './device-fleet-api';
import type { RunnerPolicy } from './api/runner-policy';

/**
 * How the account treats an extension marked Unapproved.
 *
 * - `record`: it is listed here and on the Extensions tab, nothing else.
 * - `warn`: the fleet `unapproved_extension` rule raises a finding and
 *   notifies; nothing is stopped. Needs the device fleet (Cloud Team,
 *   Enterprise).
 * - `block`: the Preloop approval hook denies calls to it
 *   (`deny_unapproved_at_runtime`).
 */
export type ExtensionMode = 'record' | 'warn' | 'block';

export const EXTENSION_MODES: Array<[ExtensionMode, string, string]> = [
  ['record', 'Record', 'Listed on this page and the Extensions tab only.'],
  [
    'warn',
    'Warn',
    'Opens a finding and notifies when a device loads it. Nothing is stopped.',
  ],
  [
    'block',
    'Block',
    'The Preloop approval hook denies calls to it on every agent with the hook installed.',
  ],
];

export function extensionMode(
  options: Pick<EnforcementOptions, 'deny_unapproved_at_runtime'>,
  alertRule?: Pick<FleetRule, 'enabled'> | null
): ExtensionMode {
  if (options.deny_unapproved_at_runtime) return 'block';
  if (alertRule?.enabled) return 'warn';
  return 'record';
}

/** The enforcement options for a mode; every other option is kept. */
export function optionsForMode(
  options: EnforcementOptions,
  mode: ExtensionMode
): EnforcementOptions {
  return { ...options, deny_unapproved_at_runtime: mode === 'block' };
}

/** Whether the fleet alert rule must be on for a mode; null leaves it alone. */
export function alertForMode(mode: ExtensionMode): boolean | null {
  if (mode === 'warn') return true;
  if (mode === 'record') return false;
  return null;
}

/** "Opens a finding after 7 days and notifies by attention, email." */
export function onboardingConsequence(rule: FleetRule): string {
  if (!rule.enabled) return 'Not required. Discovered agents are listed only.';
  const days = rule.days ?? 0;
  const after =
    days > 0 ? `after ${days} ${days === 1 ? 'day' : 'days'}` : 'at once';
  const channels = rule.channels.length
    ? ` and notifies by ${rule.channels.join(', ')}`
    : '';
  return `Opens a finding ${after}${channels}.`;
}

export const RUNNER_REQUIREMENTS: Array<
  [RunnerPolicy['account']['requirement'], string]
> = [
  ['optional', 'Optional'],
  ['required', 'Required'],
  ['forbidden', 'Forbidden'],
];

export function runnerOverrides(policy: RunnerPolicy): number {
  return (
    Object.keys(policy.roles ?? {}).length +
    Object.keys(policy.teams ?? {}).length
  );
}

export interface BudgetLimitLike {
  subject_type?: string | null;
  soft_limit_usd?: number | null;
  hard_limit_usd?: number | null;
}

/** "2 soft limits · 1 hard limit", or null with no limit set. */
export function budgetSummary(policies: BudgetLimitLike[]): string | null {
  const soft = policies.filter((p) => (p.soft_limit_usd ?? 0) > 0).length;
  const hard = policies.filter((p) => (p.hard_limit_usd ?? 0) > 0).length;
  if (!soft && !hard) return null;
  const part = (n: number, word: string) =>
    `${n} ${word} ${n === 1 ? 'limit' : 'limits'}`;
  return [soft ? part(soft, 'soft') : '', hard ? part(hard, 'hard') : '']
    .filter(Boolean)
    .join(' · ');
}

export interface ToolLike {
  name?: string;
  config_id?: string | null;
  is_enabled?: boolean;
  approval_workflow_id?: string | null;
  has_approval_condition?: boolean;
  access_rules?: unknown[] | null;
  source?: string;
}

/**
 * A tool somebody restricted: it has a configuration that disables it,
 * gates it on an approval or carries access rules. The seeded send-note
 * tool is set up by Preloop itself and does not count.
 */
export function isRestrictedTool(tool: ToolLike): boolean {
  if (!tool.config_id) return false;
  const seededSendNote =
    tool.name === 'send_note' &&
    tool.source === 'builtin' &&
    !tool.is_enabled &&
    !tool.approval_workflow_id;
  if (seededSendNote) return false;
  return (
    tool.is_enabled === false ||
    Boolean(tool.approval_workflow_id) ||
    tool.has_approval_condition === true ||
    (tool.access_rules?.length ?? 0) > 0
  );
}

/** Section anchors on the page; the Overview card links to these. */
export const SECTION_IDS = {
  extensions: 'policy-extensions',
  onboarding: 'policy-onboarding',
  runner: 'policy-runner',
  budgets: 'policy-budgets',
  redaction: 'policy-redaction',
  blocks: 'policy-blocks',
  outOfPolicy: 'out-of-policy',
} as const;

export type SectionKey = keyof typeof SECTION_IDS;

export function complianceSectionHref(section: SectionKey): string {
  return consoleHref(`/console/settings/compliance#${SECTION_IDS[section]}`);
}

/**
 * The mode as far as an approval dialog can tell: `runs` when runtime denial
 * is off but Warn and Record could not be told apart, null when unknown.
 */
export type ChangedContentMode = ExtensionMode | 'runs' | null;

/** Where "Unapproved extensions" is set. */
export const EXTENSION_MODE_HREF = complianceSectionHref('extensions');

/** Kinds whose changed content the Preloop hook compares under Block. */
const CONTENT_CHECKED = new Set(['skill', 'command', 'subagent']);

const UNCHECKED_LABEL: Record<string, string> = {
  plugin: 'plugin',
  hook: 'hook',
};

/**
 * What happens when a device runs a changed version of a pinned extension
 * under this mode. Runtime denial compares content only for skills,
 * commands and subagents; an MCP server is matched by name, and plugins
 * and hooks are not runtime-deny targets, so those still run under Block.
 *
 * Args:
 *   mode: The account's mode, see `ChangedContentMode`.
 *   kinds: The extension kinds in question; empty or omitted for any kind.
 */
export function changedContentConsequence(
  mode: ChangedContentMode,
  kinds: readonly string[] = []
): string {
  if (mode === 'block') {
    const unique = [...new Set(kinds)];
    const checked = unique.filter((kind) => CONTENT_CHECKED.has(kind));
    const refused =
      'a changed version is refused until someone reviews it, on agents with the Preloop hook installed.';
    if (unique.length && checked.length === unique.length)
      return `Unapproved extensions is set to Block: ${refused}`;
    if (unique.length === 1 && unique[0] === 'mcp_server')
      return 'Unapproved extensions is set to Block, but an MCP server is matched by name: a changed version still runs.';
    if (unique.length === 1 && UNCHECKED_LABEL[unique[0]])
      return `Unapproved extensions is set to Block, but Block does not check a changed ${UNCHECKED_LABEL[unique[0]]}: it still runs.`;
    return 'Unapproved extensions is set to Block: a changed skill, command or subagent is refused until someone reviews it, on agents with the Preloop hook installed. A changed plugin, hook or MCP server still runs.';
  }
  if (mode === 'warn')
    return 'Unapproved extensions is set to Warn: a changed version still runs. You are notified; it is not stopped.';
  if (mode === 'record')
    return 'Unapproved extensions is set to Record: a changed version still runs and is only listed.';
  if (mode === 'runs')
    return 'Runtime denial is off: a changed version still runs; it is not stopped.';
  return 'Whether a changed version runs depends on the Unapproved extensions setting.';
}

/**
 * Extension blocking in words, shared by Extensions and Compliance so the two
 * never disagree. Two mechanisms block: runtime denial (the Preloop hook) and
 * the managed settings delivered to devices. Blocking is Off only when both
 * are off.
 */
export const EXTENSION_BLOCKING_TEXT = {
  runtimeOn:
    'the Preloop hook refuses calls to unapproved skills, commands, subagents and MCP servers',
  overlayOff: 'Managed settings are not delivered to devices.',
  recordedOnly: 'Unapproved extensions are recorded, not blocked.',
} as const;

/** True when neither mechanism blocks an unapproved extension. */
export function extensionBlockingOff(
  runtimeDenial: boolean,
  deliverToDevices: boolean
): boolean {
  return !runtimeDenial && !deliverToDevices;
}

/** What the page knows about each setting; null where it could not read it. */
export interface PolicySnapshot {
  mode: ExtensionMode | null;
  onboardingRequired: boolean | null;
  runnerRequirement: RunnerPolicy['account']['requirement'] | null;
  runnerOverrides: number;
  budgetLimits: number | null;
  restrictedTools: number | null;
}

/**
 * True only when every setting was read and none is configured. A setting
 * the page could not read counts as unknown, so a failed read never offers
 * "Set up compliance" over an account that already has policies.
 */
export function noPoliciesConfigured(snapshot: PolicySnapshot): boolean {
  const known = [
    snapshot.mode,
    snapshot.onboardingRequired,
    snapshot.budgetLimits,
    snapshot.restrictedTools,
  ].every((value) => value !== null);
  return (
    known &&
    snapshot.mode === 'record' &&
    snapshot.onboardingRequired !== true &&
    (snapshot.runnerRequirement ?? 'optional') === 'optional' &&
    snapshot.runnerOverrides === 0 &&
    snapshot.budgetLimits === 0 &&
    snapshot.restrictedTools === 0
  );
}

export type DefaultKey = 'extension-mode' | 'onboarding';

export interface ComplianceDefault {
  key: DefaultKey;
  /** The extension mode this default applies, for `extension-mode`. */
  mode?: ExtensionMode;
  title: string;
  detail: string;
}

/** Default onboarding grace: a week to onboard a newly discovered agent. */
export const DEFAULT_ONBOARDING_DAYS = 7;

/**
 * The defaults "Set up compliance" offers. Each is listed before anything is
 * saved, and only the ones this edition and this person can apply appear.
 */
export function complianceDefaults(options: {
  fleet: boolean;
  canManageAgents: boolean;
  canManageFleet: boolean;
}): ComplianceDefault[] {
  const defaults: ComplianceDefault[] = [];
  if (options.fleet && options.canManageFleet)
    defaults.push({
      key: 'extension-mode',
      mode: 'warn',
      title: 'Warn on unapproved extensions',
      detail:
        'A device that loads an extension marked Unapproved opens a finding and notifies by attention. Nothing is stopped.',
    });
  else if (options.canManageAgents)
    defaults.push({
      key: 'extension-mode',
      mode: 'block',
      title: 'Block unapproved extensions',
      detail:
        'The Preloop approval hook denies calls to extensions you mark Unapproved. Extensions nobody has decided on keep working.',
    });
  if (options.fleet && options.canManageFleet)
    defaults.push({
      key: 'onboarding',
      title: `Require discovered agents to be onboarded within ${DEFAULT_ONBOARDING_DAYS} days`,
      detail:
        'An agent found on a device and not onboarded after a week opens a finding and notifies by attention.',
    });
  return defaults;
}
