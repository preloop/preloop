import './notification-policy';
import './approval-readiness';
import './repository-context-preview';
import './flow-choice-list';
import { canBindRepository } from './jira-repository-binding';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import type { FlowChoiceList } from './flow-choice-list';
import { hasPermission } from '../permissions';
import type { FlowChoice } from '../flow-creation-api';
import { FlowScope } from '../utils/flow-scope';
import '../table/table-pagination';
import {
  LitElement,
  html,
  css,
  unsafeCSS,
  nothing,
  type TemplateResult,
} from 'lit';
import './answer-window';
import { customElement, property, state } from 'lit/decorators.js';
import { ref } from 'lit/directives/ref.js';
import type SlTextarea from '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import {
  getTrackers,
  getAIModels,
  getToolsSummaryPage,
  type ToolSummary,
  getMCPServers,
  getAccountAgents,
  getAccountOrganization,
  getRunners,
  getFlowHarnessOptions,
  getAllFlowSummaries,
  getFlow,
  uniqueFlowsById,
  listOrganizations,
  listProjects,
  getFlowPresetSummaries,
  getFlowPreset,
  previewFlowSchedule,
  getFlowRepositoryProject,
  getUserProfile,
  updateRunnerConsent,
  type HarnessOption,
  type RunnerRecord,
  type FlowExecutionMatchOp,
  type FlowExecutionTriggerConfig,
  type FlowExecutionTriggerStatus,
} from '../api';
import { LIMIT_FIELDS } from '../utils/run-limit';
import type {
  Flow,
  GitCloneConfig,
  GitCloneRepository,
  Project,
  Organization,
} from '../types';
import { defaultFlowNotifications } from '../types';
import { getAgentControlState } from '../utils/agent-control';
import {
  eventFilters,
  gitLabProjectConflict,
  gitLabProjectIds,
  parseGitLabProjectIds,
  updateEventFilters,
} from '../utils/gitlab-project-filter';
import {
  DELEGATION_TOOL_NAME,
  callableFlowsErrorEntry,
  callableFlowsFingerprint,
  findCallableEntry,
  isDelegationToolEnabled,
  parseCallableFlows,
  serialiseCallableFlows,
  validateCallableFlows,
  type CallableFlowEntry,
} from '../utils/callable-flows';
import {
  getTrackerEventOptions,
  trackerHasIssuePriority,
  trackerHasMilestones,
} from '../constants/tracker-event-types';
import {
  triggerIsAboutIssue,
  type FlowTriggerType,
} from '../utils/flow-trigger-subject';
import {
  CHAIN_MATCH_OPS,
  CHAIN_STATUSES,
  CHAIN_TRIGGER_EVENT_TYPE,
  CHAIN_TRIGGER_SOURCE,
  chainErrorField,
  formatMatchValue,
  isOrderingOp,
  parseMatchValue,
  type ChainErrorField,
} from '../utils/flow-chain-trigger';
import { RunLocation } from '../controllers/run-location';
import {
  resolveAccountPoolLabel,
  runnerSelectionKind,
} from '../utils/runner-pool';
import {
  hostExecRunnerBlockers,
  hostExecRunnerChoices,
  selectedHostExecChoice,
  type HostExecRunnerChoice,
} from '../utils/host-exec-runners';
import {
  FLOW_CONSENT_LABEL,
  FLOW_CONSENT_OPTIONS,
  FLOW_CONSENT_OWNER_ONLY,
  type FlowExecutionConsent,
} from '../utils/owner-consent';
import './owner-consent-control';
import consoleStyles from '../styles/console-styles.css?inline';
import { consoleDialogStyles } from '../styles/console-dialog';
import './add-tracker-modal';
import { confirmDialog } from './confirm-dialog';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import './add-ai-model-modal';
import './preloop-runner-pool-select';
import './schedule-config-editor';
import { defaultScheduleConfig } from './schedule-config-editor';
import './preloop-flow-preset-picker';
import { BLANK_PRESET_ID, presetSlug } from './preloop-flow-preset-picker';
import './flow-precheck-editor';
import { precheckDraftError, type FlowPrecheck } from '../utils/flow-precheck';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/radio-group/radio-group.js';
import '@shoelace-style/shoelace/dist/components/radio/radio.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';

/** A ceiling in a text field: unset is blank, not the string "null". */
function ceilingValue(value: number | null | undefined): string {
  return value === null || value === undefined ? '' : String(value);
}

/** Matches the API `timeout_seconds` constraint `ge=60, le=86400`. */
export const FLOW_TIMEOUT_MIN_SECONDS = 60;
export const FLOW_TIMEOUT_MAX_SECONDS = 86400;

const SCHEDULE_NEVER_FIRES =
  'This schedule never fires. Choose a day and time that exist.';
const PROJECT_ID_ERROR =
  'Enter positive whole numbers up to 9007199254740991, separated by commas. Fill in every ID or clear the field.';
const PROJECT_TRACKER_ERROR =
  'Choose an available GitLab tracker to use GitLab project IDs.';
const PROJECT_CONFLICT_ERROR =
  'Enter the IDs to keep or clear the field to remove both filters.';

/** Matches the API `approval_window_seconds` constraint `ge=300, le=2592000`. */
export const APPROVAL_WINDOW_MIN_SECONDS = 300;
export const APPROVAL_WINDOW_MAX_SECONDS = 2592000;

/**
 * Characters the reviewer prompt keeps.
 *
 * The preset injects `{{flow.review_instructions|truncate(16384)}}`. 16,384
 * characters is the 16 KiB cap operators are warned about. The API still
 * accepts up to 32,768 characters; the rest is stored and then dropped.
 */
export const REVIEW_INSTRUCTIONS_PROMPT_CAP = 16384;

/** Catalog slug of the Pull Request Reviewer preset. */
export const REVIEWER_PRESET_SLUG = 'pull-request-reviewer';

/** Guide section for the flow-wide `agent_config.reasoning_effort`. */
export const FLOW_REASONING_EFFORT_DOCS_URL =
  'https://docs.preloop.ai/guide/flows/model-routing#reasoning-effort-for-the-whole-flow';

/** Docs for `.preloop/review-policy.md`, the same markdown this field stores. */
export const REVIEW_POLICY_DOCS_URL =
  'https://docs.preloop.ai/guide/flows/pull-request-review#repository-review-policy';

/** True when the prompt template names the flow review-instructions placeholder. */
export function promptReferencesReviewInstructions(
  template: string | null | undefined
): boolean {
  return (
    typeof template === 'string' &&
    template.includes('flow.review_instructions')
  );
}

/**
 * Value to persist. Blank and whitespace become null so an update clears
 * a saved policy. The API strips the same way.
 */
export function reviewInstructionsForSave(
  value: string | null | undefined
): string | null {
  if (typeof value !== 'string') return null;
  const text = value.trim();
  return text.length > 0 ? text : null;
}

/** True when the stored text is longer than the reviewer prompt keeps. */
export function reviewInstructionsOverPromptCap(
  value: string | null | undefined
): boolean {
  const stored = reviewInstructionsForSave(value);
  return stored !== null && stored.length > REVIEW_INSTRUCTIONS_PROMPT_CAP;
}

/**
 * Whether the flow form should offer Review instructions.
 *
 * Shown for the Pull Request Reviewer preset, and for any prompt that
 * references `flow.review_instructions`. `presetSlugValue` is the catalog
 * slug already resolved from the flow or from its source preset.
 */
export function showsReviewInstructionsField(
  flow: {
    slug?: string | null;
    prompt_template?: string | null;
  },
  presetSlugValue: string | null
): boolean {
  if (promptReferencesReviewInstructions(flow.prompt_template)) return true;
  const slug = (
    typeof flow.slug === 'string' && flow.slug.trim()
      ? flow.slug
      : presetSlugValue || ''
  )
    .trim()
    .toLowerCase();
  return slug === REVIEWER_PRESET_SLUG;
}

/** Help for the flow-level source branch: blank follows the trigger. */
export const SOURCE_BRANCH_HELP =
  "Leave blank to use the branch from the trigger: for a pull or merge request, its source branch. With no trigger branch, the repository's default branch is used, whatever it is named. A value pins every run to that branch, whatever the trigger's branch is.";

/** What the Git workspace switch promises when it is off. */
export const GIT_CLONE_OFF_HELP =
  'Off: the agent runs without a checkout of the trigger repository.';

/** Help for a repository's branch: blank falls back to the flow, then the trigger. */
export const REPOSITORY_BRANCH_HELP =
  "Leave blank to use the flow source branch, or the trigger's branch when that is blank too. A value pins every run of this repository to that branch.";

/**
 * Branches a flow pins for its checkout: the flow source branch and any
 * repository branch, trimmed, without blanks or repeats.
 */
export function pinnedCheckoutBranches(
  gitCloneConfig:
    | {
        source_branch?: string | null;
        repositories?: Array<{ branch?: string | null }> | null;
      }
    | null
    | undefined
): string[] {
  if (!gitCloneConfig) return [];
  const values = [
    gitCloneConfig.source_branch,
    ...(gitCloneConfig.repositories || []).map((repo) => repo?.branch),
  ];
  const pinned: string[] = [];
  for (const value of values) {
    const branch = typeof value === 'string' ? value.trim() : '';
    if (branch && !pinned.includes(branch)) pinned.push(branch);
  }
  return pinned;
}

/**
 * Approval windows are set in hours and days, not seconds.
 *
 * A compliance decision (a CVE waiver, a production change) is measured in
 * working days, and asking an operator to type 259200 is asking them to make
 * an arithmetic mistake in a governance setting.
 */
export const APPROVAL_WINDOW_UNITS: Array<{
  value: 'minutes' | 'hours' | 'days';
  label: string;
  seconds: number;
}> = [
  { value: 'minutes', label: 'minutes', seconds: 60 },
  { value: 'hours', label: 'hours', seconds: 3600 },
  { value: 'days', label: 'days', seconds: 86400 },
];

/** Split a window into the largest whole unit that represents it exactly. */
export function splitApprovalWindow(seconds: number | null | undefined): {
  amount: number | null;
  unit: 'minutes' | 'hours' | 'days';
} {
  const total = Number(seconds);
  if (!Number.isFinite(total) || total <= 0) {
    return { amount: null, unit: 'hours' };
  }
  if (total % 86400 === 0) return { amount: total / 86400, unit: 'days' };
  if (total % 3600 === 0) return { amount: total / 3600, unit: 'hours' };
  return { amount: Math.round(total / 60), unit: 'minutes' };
}

type HostExecAgentType =
  | 'cursor'
  | 'copilot'
  | 'devin'
  | 'claude_code'
  | 'codex'
  | 'opencode'
  | 'deepseek';
const HOST_EXEC_LABELS: Record<HostExecAgentType, string> = {
  cursor: 'Cursor',
  copilot: 'Copilot CLI',
  devin: 'Devin CLI',
  claude_code: 'Claude Code',
  codex: 'Codex',
  opencode: 'OpenCode',
  deepseek: 'DeepSeek CLI (dsh)',
};

/** Said wherever a Cursor flow's spend could be mistaken for metered. */
const CURSOR_METERING_NOTE =
  "Cursor runs go to Cursor directly, on the runner user's Cursor plan. They are not gateway metered, so this flow's token and spend limits do not apply to them.";

/** Agent config key holding each host CLI's per-flow model alias. */
const HOST_EXEC_MODEL_KEYS: Record<HostExecAgentType, string> = {
  cursor: 'cursor_model',
  copilot: 'copilot_model',
  devin: 'devin_model',
  claude_code: 'claude_code_model',
  codex: 'codex_model',
  opencode: 'opencode_model',
  deepseek: 'deepseek_model',
};

/** Runner capability a host profile advertises for each host CLI. */
const HOST_EXEC_HARNESSES: Record<HostExecAgentType, string> = {
  cursor: 'cursor_cli',
  copilot: 'copilot_cli',
  devin: 'devin_cli',
  claude_code: 'claude_code',
  codex: 'codex_cli',
  opencode: 'opencode',
  deepseek: 'deepseek',
};

/** agent_config keys of harness routing (#1481), dropped when unused. */
const HARNESS_ROUTING_KEYS = [
  'harness',
  'runner_id',
  'harness_fallback',
  'harness_queue_timeout_seconds',
  'fallback_model_identifier',
  'offline_policy',
] as const;

const FEEDBACK_LIMITS = {
  max_turns: {
    label: 'Maximum repair turns',
    default: 5,
    min: 1,
    max: 100,
    step: 1,
  },
  max_cost: {
    label: 'Cumulative cost limit (USD)',
    default: 100,
    min: 0.01,
    max: 1000000,
    step: 0.01,
  },
  max_age_hours: {
    label: 'Follow-up lifetime (hours)',
    default: 168,
    min: 1,
    max: 8760,
    step: 1,
  },
  debounce_seconds: {
    label: 'Feedback debounce (seconds)',
    default: 30,
    min: 0,
    max: 3600,
    step: 1,
  },
} as const;

/**
 * The trigger service accepts filters at the top of ``trigger_config`` and,
 * for older flows, nested under ``filter_conditions`` (nested keys win). The
 * form edits the flat shape, so a nested filter is lifted to the top on load
 * and saved back flat, which the trigger service reads the same way (#2601).
 */
export function flattenFilterConditions(flow: any): void {
  const config = flow?.trigger_config;
  const nested = config?.filter_conditions;
  if (!config || typeof config !== 'object') return;
  if (!nested || typeof nested !== 'object' || Array.isArray(nested)) return;
  const { filter_conditions: _nested, ...flat } = config;
  flow.trigger_config = { ...flat, ...nested };
}

export interface CreationEditor {
  name: string;
  preset?: FlowChoice & Record<string, unknown>;
  restored?: string;
  permissions: string[] | null;
  params: URLSearchParams;
}

@customElement('preloop-flow-form')
export class PreloopFlowForm extends LitElement {
  /** Words where runs go once the server's edition is known. */
  private readonly runLocation = new RunLocation(this);

  static styles = [
    unsafeCSS(consoleStyles),
    consoleDialogStyles,
    css`
      sl-details {
        margin: var(--sl-spacing-medium) 0;
      }
      sl-details[data-chat-trigger] {
        margin-top: 0;
      }
      .form-actions {
        position: sticky;
        bottom: 0;
        z-index: 2;
        display: flex;
        gap: var(--sl-spacing-medium);
        justify-content: flex-end;
        padding: var(--sl-spacing-medium);
        background: var(--sl-color-neutral-0);
        border-top: 1px solid var(--sl-color-neutral-200);
      }

      :host {
        display: block;
      }

      :host([guided]) [hidden] {
        display: none !important;
      }
      :host([guided]) sl-card::part(base),
      :host([guided]) sl-details::part(base) {
        border: 0;
        background: var(--console-surface);
        box-shadow: none;
        border-radius: var(--sl-border-radius-large);
        gap: 0;
      }
      :host([guided]) sl-card::part(header) {
        border-bottom: 1px solid var(--console-hairline);
      }
      :host([guided])
        :is(
          sl-card,
          sl-details,
          sl-select,
          sl-textarea,
          sl-input,
          .form-grid > *
        ) {
        min-width: 0;
        max-width: 100%;
        overflow-wrap: anywhere;
      }
      :host([guided]) .projects {
        grid-column: 1/-1;
      }
      :host([guided]) sl-radio {
        margin-block: var(--sl-spacing-x-small);
      }
      :host([guided]) form {
        gap: var(--sl-spacing-medium);
      }
      :host([guided]) sl-radio-group sl-radio {
        display: inline-block;
        width: calc(100% / 3);
        min-width: min(100%, 15rem);
        vertical-align: top;
      }
      @media (max-width: 767px) {
        :host([guided]) sl-radio-group sl-radio {
          width: 100%;
          margin: 0;
        }
      }
      :host([guided]) sl-radio small {
        display: block;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        margin-top: var(--sl-spacing-2x-small);
      }
      :host([guided]) .card-header-title {
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      :host([guided]) .more-options sl-details::part(base) {
        border-top: 1px solid var(--console-hairline);
        border-radius: 0;
      }
      :host([guided]) .more-options sl-details::part(content) {
        padding-inline: 0;
      }
      :host([guided]) .more-options sl-card::part(body) {
        padding-inline: 0;
      }
      :host([guided]) .more-options sl-card::part(header) {
        display: none;
      }
      :host([guided]) sl-details::part(summary) {
        overflow-wrap: anywhere;
      }
      :host([guided]) flow-choice-list {
        display: block;
        margin-block: var(--sl-spacing-small);
      }
      :host([guided]) .prompt {
        margin-top: var(--sl-spacing-medium);
      }
      :host([guided]) .form-grid {
        grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
      }
      @media (max-width: 1199px) {
        :host([guided]) .form-grid {
          grid-template-columns: minmax(0, 1fr);
        }
      }
      :host([guided]) .loading {
        padding: var(--sl-spacing-large);
        background: var(--console-surface);
      }
      :host([guided]) .loading sl-skeleton {
        height: var(--sl-input-height-medium);
      }
      @media (max-width: 767px), (pointer: coarse) {
        :host([guided]) {
          --sl-input-height-medium: 44px;
          --sl-input-height-small: 44px;
        }
        :host([guided]) :is(sl-radio, sl-checkbox, sl-switch)::part(base) {
          min-height: 44px;
          align-items: center;
        }
        :host([guided]) .form-grid,
        :host([guided]) .chain-trigger-match-row {
          grid-template-columns: minmax(0, 1fr);
        }
      }
      .form-grid {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: var(--sl-spacing-large);
      }

      @media (max-width: 768px) {
        .form-grid {
          grid-template-columns: 1fr;
        }
      }

      /* Amount and unit are one setting, so they sit on one line. */
      .approval-window-field,
      answer-window {
        grid-column: 1 / -1;
      }

      .approval-window-field {
        display: grid;
        grid-template-columns: minmax(0, 2fr) minmax(125px, 1fr);
        gap: var(--sl-spacing-small);
        align-items: end;
      }

      .approval-window-help {
        grid-column: 1 / -1;
        margin: calc(-1 * var(--sl-spacing-small)) 0 0;
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
      }

      sl-card {
        width: 100%;
        margin-bottom: var(--sl-spacing-large);
      }

      sl-card::part(base) {
        gap: var(--sl-spacing-large);
      }

      form {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-large);
      }

      /* The form gap separates top-level groups. Only nested cards and
         disclosures need their own vertical margins. */
      form > sl-card,
      form > sl-details {
        margin-block: 0;
      }

      sl-input,
      sl-textarea,
      sl-select {
        margin-bottom: var(--sl-spacing-medium);
      }

      sl-input:last-child,
      sl-textarea:last-child,
      sl-select:last-child {
        margin-bottom: 0;
      }

      sl-textarea.prompt {
        max-height: 50rem;
        overflow: auto;
      }

      sl-textarea.prompt::part(textarea) {
        height: var(--prompt-resized-height);
      }

      .gitlab-projects {
        display: block;
        margin-top: var(--sl-spacing-medium);
        overflow-wrap: anywhere;
      }
      .gitlab-projects::part(form-control-help-text) {
        color: var(--console-meta-color);
        line-height: var(--sl-line-height-dense);
      }
      .gitlab-projects::part(textarea) {
        field-sizing: content;
        min-height: var(--sl-input-height-medium);
        overflow-wrap: anywhere;
      }
      .gitlab-projects [role='alert'] {
        color: var(--sl-color-danger-700);
        display: block;
        font-weight: 600;
      }
      @media (max-width: 767px), (pointer: coarse) {
        .gitlab-projects::part(textarea) {
          min-height: 44px;
        }
      }

      .card-header-title {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        font-weight: 600;
        font-size: var(--sl-font-size-large);
      }

      .notifications-help {
        margin: 0 0 var(--sl-spacing-medium) 0;
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
      }

      /* Help line under a checkbox that gates a section below it. Shoelace
         gives sl-input a help-text slot but not sl-checkbox, so this matches
         the same register: small, meta ink, indented under the label. */
      .checkbox-help {
        margin: var(--sl-spacing-2x-small) 0 var(--sl-spacing-medium)
          calc(var(--sl-toggle-size-medium) + var(--sl-spacing-small));
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
      }

      .routing-help {
        margin: 0 0 var(--sl-spacing-medium) 0;
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
      }

      .routing-rules {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-medium);
        margin-bottom: var(--sl-spacing-medium);
      }

      .routing-rule {
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-medium);
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
      }

      [data-fallback-editor] {
        margin-bottom: var(--sl-spacing-medium);
      }

      .fallback-row {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-small);
        margin-bottom: var(--sl-spacing-small);
      }

      .fallback-row sl-select {
        flex: 1 1 12rem;
        min-width: 0;
      }

      .routing-rule-header {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
      }

      .routing-rule-actions {
        display: flex;
        gap: var(--sl-spacing-2x-small);
      }

      .custom-image-help {
        margin: 0 0 var(--sl-spacing-medium) 0;
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
      }

      .callable-flows {
        margin-top: var(--sl-spacing-large);
        border-top: 1px solid var(--sl-color-neutral-200);
        padding-top: var(--sl-spacing-medium);
      }

      .callable-flows h5 {
        font-weight: 600;
        color: var(--sl-color-neutral-700);
        font-size: var(--console-text-body);
        margin: 0 0 0.5rem 0;
      }

      .chain-trigger {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
        margin-bottom: var(--sl-spacing-medium);
      }

      .chain-trigger-intro,
      .chain-trigger-help {
        margin: 0;
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
      }

      .chain-trigger-error {
        margin: 0;
        color: var(--sl-color-danger-600);
        font-size: var(--sl-font-size-small);
      }

      .chain-trigger-label {
        font-size: var(--sl-input-label-font-size-medium);
        color: var(--sl-input-label-color);
      }

      .chain-trigger-statuses {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: var(--sl-spacing-large);
      }

      .chain-trigger-match {
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        margin: 0;
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
      }

      .chain-trigger-match[disabled] {
        opacity: 0.7;
      }

      .chain-trigger-match-row {
        display: grid;
        grid-template-columns: 2fr 1.5fr 2fr;
        gap: var(--sl-spacing-small);
      }

      .chain-trigger .field-invalid::part(base) {
        border-color: var(--sl-color-danger-500);
      }

      .callable-flows-help,
      .callable-flows-empty {
        margin: 0 0 var(--sl-spacing-medium) 0;
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
      }

      .callable-flow-row {
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        margin-bottom: var(--sl-spacing-small);
      }

      /* The row the server refused, so the message is not just a sentence
         above a list the operator then has to search. */
      .callable-flow-row.rejected {
        border-color: var(--sl-color-danger-500);
      }

      .callable-flow-ceilings {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: var(--sl-spacing-small);
        margin-top: var(--sl-spacing-small);
      }

      .callable-flow-ceilings sl-input {
        margin-bottom: 0;
      }

      .callable-flow-note {
        margin: var(--sl-spacing-2x-small) 0 0 0;
        color: var(--sl-color-danger-600);
        font-size: var(--sl-font-size-small);
      }
    `,
  ];

  /** The wizard owns navigation. The same editor owns every draft field. */
  @property({ attribute: false }) creation?: CreationEditor;
  @state() private chatSelected = false;
  private trackersRequested = false;
  private async requestCreationTrackers(): Promise<void> {
    this.trackersRequested = true;
    try {
      this.trackers = await getTrackers();
    } catch {
      this.referenceListsFailed = ['trackers'];
    }
  }
  private lastDraft = '';
  private can(right: string): boolean {
    return !this.creation || hasPermission(this.creation.permissions, right);
  }

  private publishDraft(): void {
    if (!this.creation || this._loadingReferenceData || !this.isConnected)
      return;
    const value = this.formFingerprint();
    if (value === this.lastDraft) return;
    this.lastDraft = value;
    this.dispatchEvent(new CustomEvent('creation-draft', { detail: value }));
  }

  /** Validate through the existing form, including its Shoelace controls. */
  public submitCreation(): void {
    if (this.creation && !this._loadingReferenceData)
      this.renderRoot.querySelector('form')?.requestSubmit();
  }

  private formSnapshot: string | null = null;
  private oauthStarting = false;
  private restoredSnapshot: string | null = null;
  private unloadRegistered = false;

  private formFingerprint(): string {
    return JSON.stringify({
      flow: this.draftFlow,
      gitLabDraft: this.invalidProjectIds,
      removedProjectFilter: this.removedProjectFilter || undefined,
      ...(this.creation
        ? {
            chatSelected: this.chatSelected,
            precheckTouched: this.precheckTouched,
          }
        : {}),
      triggerType: this.triggerType,
      executionPath: this.flowExecutionPath,
      targetAgentId: this.targetAgentId,
      routing: this.routingRules,
      labels: this.labelRules,
      customImage: this._customImageValue,
      approvalAmount: this._approvalWindowAmount,
      approvalUnit: this._approvalWindowUnit,
      resultSchema: this._resultSchemaText,
      callableFlows: this.callableFlows,
    });
  }

  get isDirty(): boolean {
    return (
      !this.oauthStarting &&
      this.formSnapshot !== null &&
      this.formSnapshot !== this.formFingerprint()
    );
  }

  markSaved(snapshot = this.formFingerprint()): void {
    this.formSnapshot = snapshot;
    this.syncUnloadGuard();
  }

  // The dialog host and pending replies can outlive the mounted draft.
  private formLifetime = new AbortController();

  async confirmLeave(): Promise<boolean> {
    if (!this.isDirty) return true;
    const { signal } = this.formLifetime;
    const confirmed = await confirmDialog({
      signal,
      title: 'Discard unsaved changes?',
      message: 'Your flow has unsaved changes.',
      detail: 'Leave without saving these changes?',
      confirmLabel: 'Discard changes',
      variant: 'danger',
    });
    if (signal.aborted) return false;
    if (confirmed) this.markSaved();
    return confirmed;
  }

  private beforeUnload = (event: BeforeUnloadEvent): void => {
    if (!this.isDirty) return;
    event.preventDefault();
    event.returnValue = '';
  };

  private syncUnloadGuard(): void {
    const dirty = !this.creation && this.isConnected && this.isDirty;
    if (dirty === this.unloadRegistered) return;
    if (dirty) window.addEventListener('beforeunload', this.beforeUnload);
    else window.removeEventListener('beforeunload', this.beforeUnload);
    this.unloadRegistered = dirty;
  }

  protected updated(): void {
    this.publishDraft();
    if (
      this.creation &&
      !this._loadingReferenceData &&
      !this.trackersRequested &&
      this.can('view_trackers') &&
      (this.triggerType === 'tracker' || this.flow.git_clone_config?.enabled)
    )
      void this.requestCreationTrackers();
    if (
      this.flow.git_clone_config?.enabled &&
      !this.creation &&
      !this.repositoryProjectsRequested
    ) {
      void this.loadRepositoryProjects();
    }
    this.syncUnloadGuard();
  }

  private promptHeight = '';
  private promptTextarea?: SlTextarea;
  private promptResizeObserver?: ResizeObserver;
  private promptResizeListeners?: AbortController;

  /** Shoelace clears inline height on value/change; keep the manual size in CSS. */
  private bindPromptResize = (element?: Element): void => {
    this.promptResizeObserver?.disconnect();
    this.promptResizeListeners?.abort();
    const control = element as SlTextarea | undefined;
    this.promptTextarea = control;
    if (!control) return;
    if (this.promptHeight) {
      control.style.setProperty('--prompt-resized-height', this.promptHeight);
    }
    void control.updateComplete.then(() => {
      if (this.promptTextarea !== control || !control.isConnected) return;
      const textarea = control.shadowRoot?.querySelector('textarea');
      if (!textarea) return;
      const remember = (): void => {
        // Only the resize handle sets this: do not freeze the default rows
        // or capture the zero size of a temporarily hidden editor.
        if (!textarea.style.height) return;
        this.promptHeight = textarea.style.height;
        control.style.setProperty('--prompt-resized-height', this.promptHeight);
      };
      this.promptResizeObserver = new ResizeObserver(remember);
      this.promptResizeObserver.observe(textarea);
      this.promptResizeListeners = new AbortController();
      for (const type of ['input', 'change']) {
        textarea.addEventListener(type, remember, {
          capture: true,
          signal: this.promptResizeListeners.signal,
        });
      }
    });
  };

  private openEnclosingSections(field: HTMLElement): void {
    for (
      let ancestor = field.parentElement;
      ancestor;
      ancestor = ancestor.parentElement
    ) {
      if (ancestor.tagName === 'SL-DETAILS')
        (ancestor as HTMLElement & { open: boolean }).open = true;
    }
  }

  private async openInvalidField(event: Event): Promise<void> {
    const field = event.target as HTMLElement;
    this.openEnclosingSections(field);
    await this.updateComplete;
    field.focus?.({ preventScroll: true });
  }

  private draftChanged(): void {
    this.requestUpdate();
  }

  @property({ attribute: false }) loadFlows = getAllFlowSummaries;

  /**
   * The account's agents when the host page has already read them (the
   * page reads the same list first). Null means the form asks itself.
   */
  @property({ attribute: false }) prefetchedAgents: any[] | null = null;

  @property({ type: Object })
  flow: any = {};

  /**
   * The primary button's words. Empty keeps "Save changes" / "Create flow";
   * a host with a review step after the fields passes "Continue".
   */
  @property() submitLabel = '';

  /** The Pre-check section was edited, so the save carries `precheck`. */
  @state()
  private precheckTouched = false;

  @state()
  private triggerType: FlowTriggerType = 'webhook';

  // The "Flow result" trigger (#1417) as edited. The upstream is a flow id
  // when picked from the list, or a name when typed (the list was cut off).
  @state()
  private chainUpstreamId = '';

  @state()
  private chainUpstreamName = '';

  @state()
  private chainOnStatus: FlowExecutionTriggerStatus[] = ['succeeded'];

  @state()
  private chainMatchPath = '';

  @state()
  private chainMatchOp: FlowExecutionMatchOp = 'eq';

  @state()
  private chainMatchValue = '';

  private loadedChainFlowId?: string;

  // Whether an upstream flow enforces a result schema, by flow id. The flow
  // summaries do not carry the schema, so the full flow is read once.
  @state()
  private upstreamSchemaById: Record<string, boolean | 'loading' | 'unknown'> =
    {};

  // A refusal found before sending, shown on the chained-trigger field.
  private chainClientError: { field: ChainErrorField; message: string } | null =
    null;

  // The approval window as typed. Undefined means "not touched on this form",
  // in which case the saved seconds are split back into an amount and a unit.
  @state()
  private _approvalWindowAmount?: number | null;

  @state()
  private _approvalWindowUnit?: 'minutes' | 'hours' | 'days';

  // The result schema as typed (#868). Undefined means "not touched on this
  // form": the saved schema is shown and is not resent on save.
  @state()
  private _resultSchemaText?: string;

  @state()
  private flowExecutionPath: 'ephemeral' | 'persistent' = 'ephemeral';

  @state()
  private targetAgentId = '';

  @state()
  private trackers: any[] = [];

  @state()
  private models: any[] = [];

  @state()
  private toolRows: ToolSummary[] = [];

  @state()
  private mcpServers: any[] = [];

  // The account's other flows, the candidates for the delegation allowlist.
  @state()
  private accountFlows: any[] = [];

  // True only after getAllFlowSummaries returned every page. The "not in this
  // account" badge is a claim about the whole account, so it stays off
  // while the list failed or stopped at the page cap.
  @state()
  private accountFlowsComplete = false;

  @state()
  private accountFlowsLoadError = false;

  @state()
  private longRunningAgents: any[] = [];

  @state()
  private organizations: any[] = [];

  @state()
  private projects: any[] = [];

  @state()
  private _loadingReferenceData = true;

  @state()
  private isSaving = false;

  @state()
  private formError: string | null = null;

  /**
   * Set by the parent when a save was refused because the flow changed
   * after it was loaded: the error then offers to reload the latest version.
   * The form keeps what the user typed until they choose to reload.
   */
  @state()
  private revisionConflict = false;

  /** Reference lists ("trackers", "models") that failed to load. */
  @state()
  private referenceListsFailed: string[] = [];

  @state()
  private retryingReferenceLists = false;

  @state()
  private routingRules: Array<{
    id: string;
    anyLabels: string;
    allLabels: string;
    ai_model_id: string;
    agent_type: string;
  }> = [];

  // The short label-to-model shape (agent_config.model_by_label). Held apart
  // from routingRules because it is stored apart: one label, one model, one
  // effort, which is what most flows actually want.
  @state()
  private labelRules: Array<{
    label: string;
    ai_model_id: string;
    reasoning_effort: string;
  }> = [];

  // The custom container image as typed. Undefined means "not touched on this
  // form", in which case the saved value is read back from agent_config. This
  // keeps a typed draft when the runner selection temporarily hides the
  // editor, instead of dropping it on the next unrelated save.
  @state()
  private _customImageValue?: string;

  @state()
  private customEventType = '';

  @state() private orgStatus = 'ready';
  @state() private projectStatus = 'ready';
  @state() private catalogFailed = false;
  @state() private failedPreset = '';
  @state() private loadingPreset = false;
  private presetGeneration = 0;
  private readonly orgScope = new FlowScope<Organization>((rows, status) => {
    this.organizations = rows;
    this.orgStatus = status;
  });
  private readonly projectScope = new FlowScope<Project>((rows, status) => {
    this.projects = rows;
    this.projectStatus = status;
  });

  @state()
  private presets: any[] = [];

  @state()
  private sourcePresetId: string | null = null;

  @state()
  private pickerSelectedId = '';

  @state()
  private persistentPresetNotice = '';

  @state()
  private pickerCollapsed = false;

  @state() private toolSearch = '';
  /** The page on screen. It moves once that page has arrived. */
  @state() private toolPage = 0;
  /** Tools matching the search, or null when the server did not count. */
  @state() private toolTotal: number | null = 0;
  @state() private toolsLoading = false;
  @state() private toolsFailed = false;
  private readonly toolPageSize = 10;
  /** The page last asked for, which is the one a retry repeats. */
  private toolPageWanted = 0;
  private toolRead?: AbortController;
  private toolSearchTimer?: number;

  @state()
  private replaceEditsOpen = false;

  private pendingPresetId: string | null = null;

  private presetSnapshot: {
    prompt_template: string;
    tools: string;
    trigger: string;
    callable_flows: string;
  } | null = null;

  @state()
  private isAddingTracker = false;

  @state()
  private filtersExpanded = false;

  /** Keep partial input out of the numeric config, including across draft restore. */
  @state() private gitLabDraft?: string;
  @state() private removedProjectFilter = false;
  private originalFilters?: Record<string, unknown>;

  private get hasGitLabProjects(): boolean {
    return (
      !!this.gitLabDraft || gitLabProjectIds(this.flow.trigger_config) !== ''
    );
  }

  private get preserveFilterLayout(): boolean {
    return (
      this.newEditor || this.gitLabDraft !== undefined || this.hasGitLabProjects
    );
  }

  /** A missing tracker has no editable conditions. Leave them on the server. */
  private get missingProjectTracker(): boolean {
    return (
      this.triggerType === 'tracker' &&
      this.hasGitLabProjects &&
      !this.trackers.some(
        (tracker) => tracker.id === this.flow.trigger_event_source
      )
    );
  }

  /** Adding a connection must not retarget an existing project limit. */
  private get keepTracker(): boolean {
    return (
      this.hasGitLabProjects ||
      this.gitLabDraft !== undefined ||
      (this.reviewChanges && !!this.flow.trigger_event_source)
    );
  }

  /** Preserve the same nested conditions in tab storage, review and save. */
  private get draftFlow(): Flow {
    if (
      !this.originalFilters ||
      !this.flow.trigger_config ||
      !this.preserveFilterLayout
    )
      return this.flow;
    return {
      ...this.flow,
      trigger_config: updateEventFilters(
        this.originalFilters,
        this.flow.trigger_config,
        this.gitLabDraft !== undefined && this.invalidProjectIds === undefined
      ),
    };
  }

  private get invalidProjectIds(): string | undefined {
    return this.gitLabDraft !== undefined &&
      parseGitLabProjectIds(this.gitLabDraft) === null
      ? this.gitLabDraft
      : undefined;
  }

  /** Only the New creation wizard and reviewed editor set these properties. */
  private get newEditor(): boolean {
    return Boolean(this.creation || this.reviewChanges);
  }

  @state()
  private runners: RunnerRecord[] = [];

  /** Signed-in user, to decide who may change a runner's consent. */
  @state()
  private currentUserId: string | null = null;

  @state()
  private runnerConsentSaving = false;

  @state()
  private runnerConsentError = '';

  /** Harness inventory choices (GET /api/v1/flows/harness-options). */
  @state()
  private harnessOptions: HarnessOption[] = [];

  @state()
  private accountDefaultRunnerPool: string | null = null;

  @state()
  private hostedMinutesLeft: number | null = null;

  @state()
  private isAddingAIModel = false;

  /**
   * The trigger as it was saved, keyed by flow id, so submit can tell a
   * trigger the user edited from one they never touched.
   */
  private savedTrigger?: {
    approvalWindow?: number | null;
    flowId: string;
    fingerprint: string;
    schedule: string;
  };
  /** Submit was pressed and the schedule is being checked. */
  private checkingSchedule = false;

  private triggerFingerprint(): string {
    return JSON.stringify([
      this.flow?.trigger_event_source ?? null,
      this.flow?.trigger_event_types ?? null,
    ]);
  }

  /**
   * True when this is an existing flow whose tracker and events are exactly
   * what was saved. The API accepts such a flow (an empty events list is
   * valid in FlowUpdate), so changing an unrelated field must not be blocked
   * by a trigger rule the user never touched.
   */
  private triggerUnchangedSinceLoad(): boolean {
    const flowId = this.flow?.id;
    const saved = this.savedTrigger;
    return Boolean(
      flowId &&
      saved &&
      saved.flowId === flowId &&
      saved.fingerprint === this.triggerFingerprint()
    );
  }

  /**
   * True for a new or changed schedule that has no run time at all. A check
   * that fails is not proof. The save refuses such a schedule as well.
   */
  private async scheduleNeverFires(): Promise<boolean> {
    const schedule = this.flow.schedule_config || defaultScheduleConfig();
    if (
      this.flow.id &&
      this.savedTrigger?.flowId === this.flow.id &&
      this.savedTrigger?.schedule === JSON.stringify(schedule)
    )
      return false;
    this.checkingSchedule = true;
    try {
      const preview = await previewFlowSchedule(schedule);
      return preview?.next_run_times?.length === 0;
    } catch {
      return false;
    } finally {
      this.checkingSchedule = false;
    }
  }

  private savedWithNoEvents(): boolean {
    return (
      this.triggerType === 'tracker' &&
      !this.flow?.trigger_event_types?.length &&
      this.triggerUnchangedSinceLoad()
    );
  }

  willUpdate(changedProperties: Map<string | number | symbol, unknown>) {
    if (changedProperties.has('flow')) {
      if (this.flow?.trigger_config?.filter_conditions) {
        this.originalFilters = this.flow.trigger_config;
        // Classic normally saves flat filters. Keep the matcher's key order
        // and the original locations when a GitLab limit is involved.
        if (this.preserveFilterLayout)
          this.flow.trigger_config = eventFilters(this.originalFilters);
        else flattenFilterConditions(this.flow);
      }
      const flowId = this.flow?.id;
      if (flowId && this.savedTrigger?.flowId !== flowId) {
        this.savedTrigger = {
          approvalWindow: this.flow.approval_window_seconds,
          flowId,
          fingerprint: this.triggerFingerprint(),
          schedule: JSON.stringify(this.flow?.schedule_config ?? null),
        };
      }
      if (!this._loadingReferenceData) void this.syncTriggerStateFromFlow();
    }
  }

  private handleGithubOauthStarting = () => {
    if (this.creation) {
      this.publishDraft();
      return;
    }
    this.oauthStarting = true;
    this.syncUnloadGuard();
    sessionStorage.setItem(
      'preloop_flow_form_state',
      JSON.stringify({
        flow: this.draftFlow,
        // A clear is an edit too. If access changes during the redirect,
        // do not mistake a pending change for a read-only saved value.
        gitLabDraft: this.gitLabDraft,
        removedProjectFilter: this.removedProjectFilter || undefined,
        routingRules: this.routingRules,
        labelRules: this.labelRules,
        triggerType: this.triggerType,
        flowExecutionPath: this.flowExecutionPath,
        targetAgentId: this.targetAgentId,
        customImage: this._customImageValue,
        approvalWindowAmount: this._approvalWindowAmount,
        approvalWindowUnit: this._approvalWindowUnit,
        formSnapshot: this.formSnapshot,
      })
    );
  };

  private handleGithubOauthFailed = () => {
    if (this.creation) return;
    this.oauthStarting = false;
    this.syncUnloadGuard();
    sessionStorage.removeItem('preloop_flow_form_state');
  };

  async connectedCallback() {
    super.connectedCallback();
    if (this.formLifetime.signal.aborted)
      this.formLifetime = new AbortController();
    this.addEventListener(
      'github-oauth-starting',
      this.handleGithubOauthStarting
    );
    this.addEventListener('github-oauth-failed', this.handleGithubOauthFailed);
    await this.loadReferenceData();
    if (this.isConnected) await this.openLinkedSetting();
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this.formLifetime.abort();
    window.clearTimeout(this.toolSearchTimer);
    this.toolRead?.abort();
    window.removeEventListener('beforeunload', this.beforeUnload);
    this.unloadRegistered = false;
    this.removeEventListener(
      'github-oauth-failed',
      this.handleGithubOauthFailed
    );
    this.removeEventListener(
      'github-oauth-starting',
      this.handleGithubOauthStarting
    );
    this.orgScope.stop();
    this.projectScope.stop();
    this.presetGeneration++;
  }

  private async loadCatalog(): Promise<void> {
    this.catalogFailed = false;
    try {
      this.presets = await getFlowPresetSummaries();
    } catch {
      this.catalogFailed = true;
    }
  }

  /**
   * Read one page of the tool picker. Only the newest read may answer, so a
   * slow reply to an earlier search or page never replaces a later one.
   */
  private async loadTools(page: number): Promise<void> {
    if (!this.can('view_tools')) return;
    window.clearTimeout(this.toolSearchTimer);
    this.toolRead?.abort();
    const { signal } = (this.toolRead = new AbortController());
    this.toolPageWanted = page;
    this.toolsLoading = true;
    try {
      const { items, total } = await getToolsSummaryPage({
        limit: this.toolPageSize,
        offset: page * this.toolPageSize,
        search: this.toolSearch.trim(),
        sources: ['builtin', 'mcp'],
        signal,
      });
      if (signal.aborted) return;
      if (!items.length && page > 0) {
        // Tools were removed since the last page was read.
        const last = total ? Math.ceil(total / this.toolPageSize) - 1 : 0;
        return await this.loadTools(Math.min(last, page - 1));
      }
      this.toolRows = items;
      this.toolTotal = total;
      this.toolPage = page;
      this.toolsFailed = false;
    } catch (error) {
      if (signal.aborted) return;
      console.error('Failed to load tools for the flow form:', error);
      this.toolsFailed = true;
    } finally {
      if (!signal.aborted) this.toolsLoading = false;
    }
  }

  /** What follows the tool rows: an error, a short note or the pager. */
  private renderToolListStatus() {
    if (this.toolsFailed) {
      return html`<sl-alert variant="warning" open data-tools-load-error>
        <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
        Tools could not be loaded. Tools you already selected are kept.
        <sl-button
          variant="text"
          size="small"
          ?loading=${this.toolsLoading}
          @click=${() => this.loadTools(this.toolPageWanted)}
          >Try again</sl-button
        >
      </sl-alert>`;
    }
    if (!this.toolRows.length) {
      const note = this.toolsLoading
        ? 'Loading tools…'
        : this.toolSearch.trim()
          ? 'No tools match this search.'
          : '';
      return note
        ? html`<p role="status" data-tools-note>${note}</p>`
        : nothing;
    }
    return html`<table-pagination
      noun="tools"
      .total=${this.toolTotal}
      .pageSize=${this.toolPageSize}
      .pageSizes=${[this.toolPageSize]}
      .pageIndex=${this.toolPage}
      .pageRows=${this.toolRows.length}
      ?has-next=${this.toolRows.length === this.toolPageSize}
      ?loading=${this.toolsLoading}
      @page-change=${(e: CustomEvent<{ pageIndex: number }>) =>
        void this.loadTools(e.detail.pageIndex)}
    ></table-pagination>`;
  }

  /** Wait for a pause in typing before asking the server. */
  private searchTools(value: string): void {
    this.toolSearch = value;
    if (!this.can('view_tools')) return;
    this.toolRead?.abort();
    this.toolsLoading = true;
    window.clearTimeout(this.toolSearchTimer);
    this.toolSearchTimer = window.setTimeout(() => void this.loadTools(0), 250);
  }

  async loadReferenceData() {
    const { signal } = this.formLifetime;
    this._loadingReferenceData = true;

    // Restore saved state if returning from OAuth
    const savedStateStr = this.creation
      ? this.creation.restored
      : sessionStorage.getItem('preloop_flow_form_state');
    let restoredFromOAuth = false;
    let restoredRoutingRules = false;
    let restoredLabelRules = false;
    if (savedStateStr) {
      if (!this.creation) sessionStorage.removeItem('preloop_flow_form_state');
      try {
        const saved = JSON.parse(savedStateStr);
        if (saved && saved.flow) {
          this.flow = saved.flow;
          if (typeof saved.gitLabDraft === 'string')
            this.gitLabDraft = saved.gitLabDraft;
          this.removedProjectFilter = saved.removedProjectFilter === true;
          if (this.creation) {
            this.chatSelected = saved.chatSelected === true;
            this.precheckTouched = saved.precheckTouched === true;
            this._resultSchemaText = saved.resultSchema;
            saved.routingRules = saved.routing;
            saved.labelRules = saved.labels;
            saved.flowExecutionPath = saved.executionPath;
            saved.approvalWindowAmount = saved.approvalAmount;
            saved.approvalWindowUnit = saved.approvalUnit;
          }
          if (Array.isArray(saved.routingRules)) {
            this.routingRules = saved.routingRules;
            restoredRoutingRules = true;
          }
          if (Array.isArray(saved.labelRules)) {
            this.labelRules = saved.labelRules;
            restoredLabelRules = true;
          }
          this.restoredSnapshot =
            typeof saved.formSnapshot === 'string' ? saved.formSnapshot : null;
          this.triggerType = saved.triggerType || 'webhook';
          this.flowExecutionPath = saved.flowExecutionPath || 'ephemeral';
          this.targetAgentId = saved.targetAgentId || '';
          if (typeof saved.customImage === 'string') {
            this._customImageValue = saved.customImage;
          }
          if (
            saved.approvalWindowAmount === null ||
            typeof saved.approvalWindowAmount === 'number'
          ) {
            this._approvalWindowAmount = saved.approvalWindowAmount;
          }
          if (
            saved.approvalWindowUnit === 'minutes' ||
            saved.approvalWindowUnit === 'hours' ||
            saved.approvalWindowUnit === 'days'
          ) {
            this._approvalWindowUnit = saved.approvalWindowUnit;
          }
          restoredFromOAuth = true;
        }
      } catch (e) {
        console.error('Failed to restore saved flow form state:', e);
      }
    }

    // Trackers and models feed the selects a flow cannot be saved without,
    // so a failure there is shown (with a retry) instead of an empty list.
    const failedLists: string[] = [];
    const remember =
      (list: string) =>
      (error: unknown): [] => {
        console.error(`Failed to load ${list} for the flow form:`, error);
        failedLists.push(list);
        return [];
      };

    try {
      const [
        trackers,
        models,
        servers,
        agentsRes,
        runners,
        account,
        flowsResult,
        harnessOptions,
        profile,
      ] = await Promise.all([
        (!this.creation || this.creation.params.has('trackerId')) &&
        this.can('view_trackers')
          ? getTrackers().catch(remember('trackers'))
          : [],
        this.creation ? [] : getAIModels().catch(remember('models')),
        this.can('view_mcp_servers') ? getMCPServers().catch(() => []) : [],
        // The flow page has usually just read this list to decide what to
        // render; take its answer rather than ask again.
        !this.can('view_agents')
          ? { items: [] }
          : this.prefetchedAgents
            ? Promise.resolve({ items: this.prefetchedAgents })
            : getAccountAgents({ limit: 100 }).catch(() => ({ items: [] })),
        getRunners().catch(() => []),
        getAccountOrganization().catch(() => null),
        this.creation
          ? { ok: true as const, flows: [], truncated: true }
          : this.loadFlows()
              .then((result) => ({ ok: true as const, ...result }))
              .catch((error: unknown) => {
                console.error(
                  'Failed to load account flows for the callable picker:',
                  error
                );
                return { ok: false as const };
              }),
        getFlowHarnessOptions().catch(() => [] as HarnessOption[]),
        getUserProfile().catch(() => null),
        !this.creation && (!this.flow.id || this.flow.source_preset_id)
          ? this.loadCatalog()
          : undefined,
        this.loadTools(0),
      ]);

      if (signal.aborted) return;
      if (flowsResult.ok) {
        this.accountFlows = flowsResult.flows;
        this.accountFlowsComplete = !flowsResult.truncated;
        this.accountFlowsLoadError = false;
      } else {
        this.accountFlows = [];
        this.accountFlowsComplete = false;
        this.accountFlowsLoadError = true;
      }
      this.trackers = trackers;
      this.trackersRequested = Boolean(this.creation?.params.has('trackerId'));
      this.models = models;
      this.referenceListsFailed = failedLists;
      this.mcpServers = servers;
      this.longRunningAgents = agentsRes.items || [];
      if (!this.isConnected) return;
      this.runners = runners;
      this.harnessOptions = harnessOptions;
      this.currentUserId = profile?.id ?? null;
      this.accountDefaultRunnerPool = account?.default_runner_pool ?? null;
      this.hostedMinutesLeft = account?.hosted_minutes_remaining ?? null;

      if (
        !this.creation &&
        restoredFromOAuth &&
        !this.keepTracker &&
        this.triggerType === 'tracker' &&
        this.trackers.length > 0
      ) {
        const newestTracker = this.trackers[this.trackers.length - 1];
        this.flow.trigger_event_source = newestTracker.id;
      }

      // Check if preset_id URL parameter is present
      const urlParams =
        this.creation?.params ?? new URLSearchParams(window.location.search);
      const presetId = this.creation ? null : urlParams.get('preset_id');
      if (this.creation) {
        const preset = this.creation.preset;
        this.presets = preset ? [preset] : [];
        this.sourcePresetId = preset?.id ?? null;
        this.pickerSelectedId = this.sourcePresetId ?? BLANK_PRESET_ID;
        if (!restoredFromOAuth) {
          if (preset) await this.selectPreset(structuredClone(preset));
          else this.selectBlankFlow();
        }
        this.flow.name = this.creation.name;
        const returned = urlParams.get('trackerId');
        if (
          returned &&
          this.triggerType === 'tracker' &&
          this.trackers.some((t) => t.id === returned)
        ) {
          if (returned !== this.flow.trigger_event_source) {
            if (this.flow.trigger_event_source) {
              this.clearEventFilters();
              this.flow.trigger_event_types = undefined;
            }
            delete this.flow.trigger_organization_id;
            delete this.flow.trigger_project_ids;
          }
          this.flow.trigger_event_source = returned;
          const project = urlParams.get('project');
          if (project && this.can('view_projects')) {
            const chosen = await getFlowRepositoryProject(project).catch(
              () => null
            );
            if (chosen?.organization_id) {
              this.flow.trigger_organization_id = chosen.organization_id;
              this.flow.trigger_project_ids = [chosen.id];
            }
          }
        }
      }
      if (this.creation && !this.can('view_ai_models'))
        delete this.flow.ai_model_id;
      this.capturePresetSnapshot();
      if (presetId && !this.flow.id && !restoredFromOAuth) {
        await this.applyPresetSelection(presetId);
      }

      // Check if agent_id URL parameter is present
      const urlAgentId =
        this.creation && restoredFromOAuth ? null : urlParams.get('agent_id');
      const urlAgent = urlAgentId
        ? this.longRunningAgents.find((a) => a.id === urlAgentId)
        : undefined;
      if (
        (!(this.creation && restoredFromOAuth) &&
          urlParams.get('agent_type') === 'cursor') ||
        (urlAgent &&
          urlAgent.agent_kind === 'cursor' &&
          !getAgentControlState(urlAgent).enabled)
      ) {
        // Cursor reaches a flow through a runner, never as an existing
        // agent, so a link from the Cursor agent or runner lands here.
        this.flowExecutionPath = 'ephemeral';
        this.selectAgentType('cursor', urlParams.get('runner_pool'));
      } else if (urlAgentId) {
        this.targetAgentId = urlAgentId;
        this.flowExecutionPath = 'persistent';
      }

      // Initialize flow fields if empty
      if (!this.flow.allowed_mcp_servers) {
        this.flow.allowed_mcp_servers = ['preloop-mcp'];
      }
      if (!this.flow.allowed_mcp_tools) {
        this.flow.allowed_mcp_tools = [];
      }
      if (!this.flow.git_clone_config) {
        this.flow.git_clone_config = { enabled: false };
      }
      if (!this.flow.notifications) {
        this.flow.notifications = defaultFlowNotifications();
      }

      // Determine initial execution path and target agent
      if (this.flow && this.flow.agent_config) {
        const cfg =
          typeof this.flow.agent_config === 'string'
            ? JSON.parse(this.flow.agent_config)
            : this.flow.agent_config;
        if (cfg && cfg.execution_path === 'persistent') {
          this.flowExecutionPath = 'persistent';
          this.targetAgentId = cfg.target_agent_id || '';
        }
        if (!restoredRoutingRules) this.syncRoutingRulesFromConfig(cfg);
        if (!restoredLabelRules) this.syncLabelRulesFromConfig(cfg);
      }

      // Determine trigger type and load tracker scope data
      await this.syncTriggerStateFromFlow();

      if (this.flowExecutionPath === 'persistent') {
        if (!this.targetAgentId && this.longRunningAgents.length > 0) {
          const enabledAgents = this.persistentControlAgents();
          const onlineAgents = enabledAgents.filter(
            (a) => getAgentControlState(a).online
          );
          const pick = onlineAgents[0] || enabledAgents[0];
          if (pick) {
            this.targetAgentId = pick.id;
          }
        }
        this.updateModelSelectionForAgent();
      }
    } catch (e) {
      if (this.creation)
        this.formError = 'Could not load choices. Go back and try again.';
      else console.error('Failed to load reference data for flow form:', e);
    } finally {
      if (!signal.aborted) {
        this._loadingReferenceData = false;
        await this.updateComplete;
        if (!signal.aborted) {
          this.markSaved(this.restoredSnapshot ?? this.formFingerprint());
          this.restoredSnapshot = null;
          this.requestUpdate();
        }
      }
    }
  }

  /**
   * Fetches the trackers and models again after they failed to load. Only
   * those two lists: re-running the whole reference load would re-apply a
   * preset over what the user already typed.
   */
  private async retryReferenceLists(): Promise<void> {
    if (this.retryingReferenceLists) return;
    this.retryingReferenceLists = true;
    const failed: string[] = [];
    try {
      const [trackers, models] = await Promise.all([
        getTrackers().catch(() => {
          failed.push('trackers');
          return null;
        }),
        this.creation
          ? null
          : getAIModels().catch(() => {
              failed.push('models');
              return null;
            }),
      ]);
      if (trackers) this.trackers = trackers;
      if (models) this.models = models;
      this.referenceListsFailed = failed;
    } finally {
      this.retryingReferenceLists = false;
    }
  }

  private renderReferenceListsWarning() {
    if (this.referenceListsFailed.length === 0) return nothing;
    const lists = this.referenceListsFailed.includes('trackers')
      ? this.referenceListsFailed.includes('models')
        ? 'Trackers and models'
        : 'Trackers'
      : 'Models';
    return html`
      <sl-alert variant="warning" open data-reference-lists-warning>
        <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
        ${lists} could not be loaded, so their lists below may be empty.
        <sl-button
          variant="text"
          size="small"
          ?loading=${this.retryingReferenceLists}
          @click=${() => this.retryReferenceLists()}
          >Try again</sl-button
        >
      </sl-alert>
    `;
  }

  /** Read the "Flow result" trigger fields from the stored block. */
  private loadChainDraftFromFlow() {
    const block = (this.flow?.trigger_config as any)?.flow_execution as
      FlowExecutionTriggerConfig | undefined;
    this.chainUpstreamId = block?.upstream_flow_id || '';
    this.chainUpstreamName = block?.upstream_flow || '';
    this.chainOnStatus = Array.isArray(block?.on_status)
      ? [...block.on_status]
      : ['succeeded'];
    this.chainMatchPath = block?.match?.path || '';
    this.chainMatchOp = block?.match?.op || 'eq';
    this.chainMatchValue = block?.match
      ? formatMatchValue(block.match.value)
      : '';
  }

  /** The account's flows this flow may follow: not itself, not presets. */
  private get chainUpstreamCandidates(): any[] {
    return uniqueFlowsById(this.accountFlows).filter((candidate: any) => {
      if (typeof candidate?.name !== 'string' || !candidate.name.trim())
        return false;
      if (candidate.is_preset === true) return false;
      return !(this.flow?.id && candidate.id === this.flow.id);
    });
  }

  /** A text input replaces the list when the list is not the whole account. */
  private get chainUpstreamByName(): boolean {
    return !this.accountFlowsComplete || this.accountFlowsLoadError;
  }

  /** The id of the selected upstream flow, when it can be known here. */
  private chainSelectedUpstreamId(): string {
    if (this.chainUpstreamId) return this.chainUpstreamId;
    const typed = this.chainUpstreamName.trim().toLowerCase();
    if (!typed) return '';
    const found = this.chainUpstreamCandidates.find(
      (candidate: any) =>
        candidate.id === this.chainUpstreamName.trim() ||
        candidate.name.trim().toLowerCase() === typed
    );
    return found?.id || '';
  }

  /**
   * Whether the selected upstream enforces a result schema: true, false, or
   * 'unknown' (nothing selected, a typed name not in the list, or the read
   * failed). Starts the read of the upstream flow when it is not cached.
   */
  private chainUpstreamSchema(): boolean | 'loading' | 'unknown' {
    const id = this.chainSelectedUpstreamId();
    if (!id) return 'unknown';
    const row = this.accountFlows.find((candidate: any) => candidate.id === id);
    if (row && 'result_schema' in row) {
      return Boolean(row.result_schema) && row.validate_result !== false;
    }
    const cached = this.upstreamSchemaById[id];
    if (cached !== undefined) return cached;
    this.upstreamSchemaById = { ...this.upstreamSchemaById, [id]: 'loading' };
    void getFlow(id)
      .then((upstream: any) => {
        this.upstreamSchemaById = {
          ...this.upstreamSchemaById,
          [id]:
            Boolean(upstream?.result_schema) &&
            upstream?.validate_result !== false,
        };
      })
      .catch(() => {
        this.upstreamSchemaById = {
          ...this.upstreamSchemaById,
          [id]: 'unknown',
        };
      });
    return 'loading';
  }

  /** The block to send, built from the fields; `match` only when allowed. */
  private composedChainConfig(): FlowExecutionTriggerConfig {
    const block: FlowExecutionTriggerConfig = {
      on_status: [...this.chainOnStatus],
    };
    if (this.chainUpstreamId) {
      block.upstream_flow_id = this.chainUpstreamId;
    } else if (this.chainUpstreamName.trim()) {
      block.upstream_flow = this.chainUpstreamName.trim();
    }
    const path = this.chainMatchPath.trim();
    if (path && this.chainUpstreamSchema() !== false) {
      const parsed = parseMatchValue(this.chainMatchOp, this.chainMatchValue);
      if ('value' in parsed) {
        block.match = { path, op: this.chainMatchOp, value: parsed.value };
      }
    }
    return block;
  }

  /** Keep `trigger_config.flow_execution` in step with the fields. */
  private writeChainConfig() {
    const current = this.flow.trigger_config;
    const rest =
      current && typeof current === 'object' && !Array.isArray(current)
        ? current
        : {};
    this.flow.trigger_config = {
      ...rest,
      flow_execution: this.composedChainConfig(),
    };
    this.requestUpdate();
  }

  /** The first problem with the "Flow result" fields, before sending. */
  private chainTriggerError(): {
    field: ChainErrorField;
    message: string;
  } | null {
    if (!this.chainUpstreamId && !this.chainUpstreamName.trim()) {
      return {
        field: 'upstream',
        message: 'Choose the upstream flow whose result starts this flow.',
      };
    }
    if (this.chainOnStatus.length === 0) {
      return {
        field: 'on_status',
        message: 'Choose at least one result: Succeeded, Failed, or both.',
      };
    }
    if (this.chainUpstreamSchema() === false) return null;
    const path = this.chainMatchPath.trim();
    if (!path) {
      return this.chainMatchValue.trim()
        ? { field: 'match', message: 'Name the result field to compare.' }
        : null;
    }
    const parsed = parseMatchValue(this.chainMatchOp, this.chainMatchValue);
    return 'error' in parsed ? { field: 'match', message: parsed.error } : null;
  }

  /** The error to show on one chained-trigger field, client or server. */
  private chainFieldError(field: ChainErrorField): string | null {
    if (this.chainClientError?.field === field && this.formError) {
      return this.chainClientError.message;
    }
    return chainErrorField(this.formError) === field ? this.formError : null;
  }

  private setChainField(update: () => void) {
    update();
    this.chainClientError = null;
    this.writeChainConfig();
  }

  private async syncTriggerStateFromFlow() {
    const source = this.flow?.trigger_event_source;
    if (source !== CHAIN_TRIGGER_SOURCE) this.loadedChainFlowId = undefined;
    if (
      (this.creation || this.reviewChanges) &&
      (source === 'manual' || source === 'chat')
    ) {
      this.triggerType = source;
    } else if (source === 'webhook') {
      this.triggerType = 'webhook';
    } else if (source === 'schedule') {
      this.triggerType = 'schedule';
    } else if (source === CHAIN_TRIGGER_SOURCE) {
      // Checked before the tracker fallback: any other source is a tracker.
      this.triggerType = 'flow';
      const flowId = this.flow?.id || '';
      if (this.loadedChainFlowId !== flowId) {
        this.loadChainDraftFromFlow();
        this.loadedChainFlowId = flowId;
      }
    } else if (source) {
      this.triggerType = 'tracker';
    } else if (this.flow?.webhook_secret_set) {
      // A tracker flow can carry webhook_config for its other settings
      // (supersede_on_update); only a secret makes it a webhook flow.
      this.triggerType = 'webhook';
    }

    const tracker =
      this.triggerType === 'tracker' && this.can('view_organizations')
        ? source
        : undefined;
    await Promise.all([
      this.loadOrganizations(tracker),
      this.loadProjects(
        tracker ? this.flow.trigger_organization_id : undefined
      ),
    ]);
  }

  private loadOrganizations(tracker?: string) {
    return this.orgScope.load(tracker, async (id) =>
      (await listOrganizations()).filter((org) => org.tracker_id === id)
    );
  }

  private loadProjects(org?: string) {
    if (this.creation) return Promise.resolve();
    return this.projectScope.load(org, async (organizationId) =>
      (await listProjects({ organizationId })).filter(
        (row) => row.organization_id === organizationId
      )
    );
  }

  private renderScopeStatus(kind: 'Organizations' | 'Projects') {
    const orgs = kind === 'Organizations';
    const status = orgs ? this.orgStatus : this.projectStatus;
    if (status === 'ready') return nothing;
    if (status === 'loading')
      return html`<small role="status"
        >Waiting for ${kind.toLowerCase()} to sync…</small
      >`;
    return html`<div role="status">
      ${status === 'failed' ? kind + ' could not be loaded.' : 'No ' + kind.toLowerCase() + ' found.'}
      <sl-button
        size="small"
        variant="text"
        @click=${() => {
          (orgs ? this.orgScope : this.projectScope).stop();
          void this.syncTriggerStateFromFlow();
        }}
        >Try again</sl-button
      >
    </div>`;
  }

  private updateModelSelectionForAgent() {
    if (this.flowExecutionPath === 'persistent' && this.targetAgentId) {
      const agent = this.longRunningAgents.find(
        (a) => a.id === this.targetAgentId
      );
      if (agent) {
        const configuredModelIds =
          agent.configured_models?.map((m: any) => m.ai_model_id) || [];
        if (
          this.flow.ai_model_id &&
          !configuredModelIds.includes(this.flow.ai_model_id)
        ) {
          this.flow.ai_model_id =
            configuredModelIds.length > 0 ? configuredModelIds[0] : '';
        }
      } else {
        this.flow.ai_model_id = '';
      }
    }
  }

  /** The approval window as the operator typed it: an amount and a unit. */
  private get approvalWindowAmount(): number | null {
    if (this._approvalWindowAmount !== undefined) {
      return this._approvalWindowAmount;
    }
    return splitApprovalWindow(
      this.flow.approval_window_seconds as number | null | undefined
    ).amount;
  }

  private get approvalWindowUnit(): 'minutes' | 'hours' | 'days' {
    if (this._approvalWindowUnit !== undefined) {
      return this._approvalWindowUnit;
    }
    return splitApprovalWindow(
      this.flow.approval_window_seconds as number | null | undefined
    ).unit;
  }

  private validApprovalWindow(seconds: number | null): boolean {
    return (
      seconds === null ||
      (Number.isInteger(seconds) &&
        seconds <= APPROVAL_WINDOW_MAX_SECONDS &&
        (seconds >= APPROVAL_WINDOW_MIN_SECONDS ||
          (this.savedTrigger?.flowId === this.flow.id &&
            seconds === this.savedTrigger?.approvalWindow)))
    );
  }

  /** Seconds to send, or null to clear the override and use the default. */
  private composedApprovalWindowSeconds(): number | null {
    // The minutes display may round a value saved in seconds.
    if (
      this._approvalWindowAmount === undefined &&
      this._approvalWindowUnit === undefined
    ) {
      return this.flow.approval_window_seconds ?? null;
    }
    const amount = this.approvalWindowAmount;
    if (amount == null || !Number.isFinite(amount) || amount <= 0) return null;
    const unit = APPROVAL_WINDOW_UNITS.find(
      (candidate) => candidate.value === this.approvalWindowUnit
    );
    return Math.round(amount * (unit?.seconds ?? 3600));
  }

  private handleApprovalWindowAmountChange = (e: Event) => {
    const target = e.target as HTMLInputElement;
    const raw = target.value;
    this._approvalWindowAmount = raw === '' ? null : Number(raw);
    this.flow = {
      ...this.flow,
      approval_window_seconds: this.composedApprovalWindowSeconds(),
    };
    this.requestUpdate();
  };

  private handleApprovalWindowUnitChange = (e: Event) => {
    const target = e.target as HTMLInputElement;
    this._approvalWindowUnit = target.value as 'minutes' | 'hours' | 'days';
    this.flow = {
      ...this.flow,
      approval_window_seconds: this.composedApprovalWindowSeconds(),
    };
    this.requestUpdate();
  };

  private handleInputChange(field: keyof Flow, e: Event) {
    const target = e.target as HTMLInputElement | HTMLTextAreaElement;
    let value: string | number | null = target.value;
    if (target.type === 'number') {
      value = value === '' ? null : Number(value);
    }
    this.flow = { ...this.flow, [field]: value };
    this.requestUpdate();
  }

  /**
   * Drop event filters that no longer apply to the selected trigger.
   *
   * Filter keys are tracker- and event-type specific and the filters UI only
   * renders for tracker triggers, so a key left behind by a trigger or tracker
   * change would keep being enforced (webhook submits fail with 422, tracker
   * events are skipped) with no way for the user to see or clear it. Explicit
   * null rather than undefined so the backend's exclude_unset update path
   * clears a previously-saved trigger_config instead of keeping it.
   */
  private clearEventFilters() {
    if (this.hasGitLabProjects) this.removedProjectFilter = true;
    this.flow.trigger_config = null;
    this.originalFilters = undefined;
    if (
      this.formError === PROJECT_ID_ERROR ||
      this.formError === PROJECT_CONFLICT_ERROR ||
      this.formError === PROJECT_TRACKER_ERROR
    )
      this.formError = null;
    this.gitLabDraft = undefined;
    this.filtersExpanded = false;
  }

  private handleTriggerTypeChange(newType: FlowTriggerType) {
    if (newType === this.triggerType) return;
    // The server refuses trigger_config.flow_execution under other sources.
    this.clearEventFilters();
    this.triggerType = newType;
    if (newType === 'manual' || newType === 'chat') {
      this.flow.trigger_event_source = newType;
      this.flow.trigger_event_types =
        newType === 'chat' ? ['chat_question'] : [];
      delete this.flow.trigger_organization_id;
      delete this.flow.trigger_project_ids;
    } else if (newType === 'flow') {
      this.flow.trigger_event_source = CHAIN_TRIGGER_SOURCE;
      this.flow.trigger_event_types = [CHAIN_TRIGGER_EVENT_TYPE];
      this.flow.trigger_organization_id = undefined;
      this.flow.trigger_project_ids = undefined;
      this.loadChainDraftFromFlow();
      this.writeChainConfig();
    } else if (newType === 'webhook') {
      this.flow.trigger_event_source = 'webhook';
      this.flow.trigger_event_types = ['webhook'];
      this.flow.trigger_organization_id = undefined;
      this.flow.trigger_project_ids = undefined;
    } else if (newType === 'schedule') {
      this.flow.trigger_event_source = 'schedule';
      this.flow.trigger_event_types = ['schedule'];
      this.flow.trigger_organization_id = undefined;
      this.flow.trigger_project_ids = undefined;
      if (!this.flow.schedule_config) {
        this.flow.schedule_config = defaultScheduleConfig();
      }
    } else {
      this.flow.trigger_event_source = undefined;
      this.flow.trigger_event_types = undefined;
    }
    void this.syncTriggerStateFromFlow();
    this.requestUpdate();
  }

  private async handleTrackerChange(e: any) {
    const trackerId = e.target.value;
    const previous = this.flow.trigger_event_source;
    if (trackerId === previous) return;
    // A tracker's first assignment completes the preset's filter. A change
    // of connection invalidates filters bound to the previous tracker.
    const completingPreset =
      !previous && (this.creation || this.hasGitLabProjects);
    if (!completingPreset) this.clearEventFilters();
    this.flow.trigger_event_source = trackerId;
    if (!completingPreset) this.flow.trigger_event_types = undefined;
    else {
      const eligible = new Set(
        getTrackerEventOptions(
          this.trackers.find((t) => t.id === trackerId)?.tracker_type
        ).map((e) => e.value)
      );
      this.flow.trigger_event_types = (
        this.flow.trigger_event_types || []
      ).filter((value: string) => eligible.has(value));
    }
    this.flow.trigger_organization_id = undefined;
    this.flow.trigger_project_ids = undefined;

    await this.syncTriggerStateFromFlow();
    this.requestUpdate();
  }

  private async handleOrganizationChange(e: any) {
    const orgId = e.target.value;
    this.flow.trigger_organization_id = orgId;
    this.flow.trigger_project_ids = undefined;

    await this.loadProjects(orgId);
    this.requestUpdate();
  }

  private getEventOptions() {
    const tracker = this.trackers.find(
      (t) => t.id === this.flow.trigger_event_source
    );
    if (!tracker) return [];
    if (this.creation) return getTrackerEventOptions(tracker.tracker_type);
    const known = getTrackerEventOptions(tracker.tracker_type);
    // A saved event the tracker's list does not offer still gets an option:
    // without one the select hides it and the next change drops it silently.
    const unknown = this.unknownSavedEvents().map((value) => ({
      name: `${value} (not sent by this tracker)`,
      value,
    }));
    return [...known, ...unknown];
  }

  /** Saved trigger events the selected tracker's event list does not offer. */
  private unknownSavedEvents(): string[] {
    const tracker = this.trackers.find(
      (t) => t.id === this.flow.trigger_event_source
    );
    if (!tracker) return [];
    const known = new Set(
      getTrackerEventOptions(tracker.tracker_type).map((ev) => ev.value)
    );
    return (this.flow.trigger_event_types || []).filter(
      (value: string) => !known.has(value)
    );
  }

  /** Help text under the Events select: a missing or mismatched event. */
  private eventsHelpText(): string {
    if (this.savedWithNoEvents()) {
      return 'This flow was saved with no events, so tracker events do not start it. Choose events to have it run on them.';
    }
    const unknown = this.unknownSavedEvents();
    if (unknown.length) {
      const tracker = this.trackers.find(
        (t) => t.id === this.flow.trigger_event_source
      );
      const name = tracker?.name || 'This tracker';
      return `${name} does not send ${unknown.join(', ')}, so ${
        unknown.length === 1 ? 'that event' : 'those events'
      } will never start this flow. Remove ${
        unknown.length === 1 ? 'it' : 'them'
      } or pick a matching event.`;
    }
    return '';
  }

  private isToolSelected(serverName: string, toolName: string): boolean {
    if (!this.flow.allowed_mcp_tools) return false;
    return this.flow.allowed_mcp_tools.some(
      (t: any) => t.server_name === serverName && t.tool_name === toolName
    );
  }

  private handleToolToggle(
    serverName: string,
    toolName: string,
    checked: boolean
  ) {
    if (!this.flow.allowed_mcp_tools) {
      this.flow.allowed_mcp_tools = [];
    }

    if (checked) {
      this.flow.allowed_mcp_tools.push({
        server_name: serverName,
        tool_name: toolName,
      });
    } else {
      this.flow.allowed_mcp_tools = this.flow.allowed_mcp_tools.filter(
        (t: any) => !(t.server_name === serverName && t.tool_name === toolName)
      );
    }
    this.requestUpdate();
  }

  /**
   * True when this flow may delegate at all.
   *
   * The allowlist is spent by the delegation tool and by nothing else, so the
   * section that edits it only appears once that tool is on the flow's tool
   * allowlist. A flow that cannot call another flow gets the form it had.
   */
  private get delegationToolEnabled(): boolean {
    return isDelegationToolEnabled(this.flow?.allowed_mcp_tools);
  }

  /** The allowlist as editable rows. Unset and empty are the same list. */
  private get callableFlows(): CallableFlowEntry[] {
    return parseCallableFlows(this.flow?.callable_flows);
  }

  private setCallableFlows(entries: CallableFlowEntry[]) {
    this.flow.callable_flows = serialiseCallableFlows(entries);
    this.requestUpdate();
  }

  /**
   * Select or clear one flow in the allowlist.
   *
   * A row is the only way to add an entry, so the same flow cannot be listed
   * twice: selecting an already selected flow is a no-op. `allow_self` is set
   * here rather than offered as a third control, because the only entry that
   * can carry it is the row for the flow being edited.
   */
  private handleCallableFlowToggle(name: string, checked: boolean) {
    const entries = this.callableFlows;
    const existing = findCallableEntry(entries, name);
    if (checked) {
      if (existing) return;
      const isSelf =
        (this.flow?.name || '').trim().toLowerCase() ===
        name.trim().toLowerCase();
      entries.push({
        flow: name,
        max_children: null,
        max_usd_per_child: null,
        ...(isSelf ? { allow_self: true } : {}),
      });
    } else if (existing) {
      const key = name.trim().toLowerCase();
      this.setCallableFlows(
        entries.filter((entry) => entry.flow.trim().toLowerCase() !== key)
      );
      return;
    }
    this.setCallableFlows(entries);
  }

  /**
   * Set one ceiling on one entry. A blank field means no ceiling.
   *
   * The typed value is kept as typed, including a zero the server would
   * refuse, so the operator sees their own input with the reason next to it
   * on save rather than a silently corrected number.
   */
  private handleCallableCeilingChange(
    name: string,
    field: 'max_children' | 'max_usd_per_child',
    raw: string
  ) {
    const entries = this.callableFlows;
    const entry = findCallableEntry(entries, name);
    if (!entry) return;
    const trimmed = (raw || '').trim();
    if (!trimmed) {
      entry[field] = null;
    } else {
      const parsed = Number(trimmed);
      entry[field] = Number.isFinite(parsed) ? parsed : null;
    }
    this.setCallableFlows(entries);
  }

  private repositoryProjectsRequested = false;
  @state() private repositoryProjects: Project[] = [];
  @state() private repositoryOrganizations: Organization[] = [];
  @state() private repositoryProjectsFailed = false;

  /** Load checkout choices only when the Git workspace is enabled. */
  private async loadRepositoryProjects(): Promise<void> {
    this.repositoryProjectsRequested = true;
    this.repositoryProjectsFailed = false;
    try {
      const [projects, organizations] = await Promise.all([
        listProjects(),
        listOrganizations(),
      ]);
      this.repositoryProjects = projects;
      this.repositoryOrganizations = organizations;
    } catch {
      this.repositoryProjectsFailed = true;
    }
  }

  private get repositoryTrackers(): Array<{
    id: string;
    name: string;
    tracker_type: string;
  }> {
    return this.trackers.filter(
      (tracker) => tracker.hosts_repositories === true
    );
  }

  private addGitRepository(): void {
    const config = this.flow.git_clone_config!;
    const repositories = config.repositories || [];
    const paths = new Set(
      repositories.map((repo: GitCloneRepository) => repo.clone_path)
    );
    let clonePath = '/workspace';
    for (let suffix = 2; paths.has(clonePath); suffix++) {
      clonePath = `/workspace-${suffix}`;
    }
    const triggerTracker = this.repositoryTrackers.find(
      (tracker) => tracker.id === this.flow.trigger_event_source
    );
    config.repositories = [
      ...repositories,
      {
        tracker_id: triggerTracker?.id || this.repositoryTrackers[0]?.id || '',
        clone_path: clonePath,
      },
    ];
    this.requestUpdate();
  }

  private async removeGitRepository(
    repository: GitCloneRepository
  ): Promise<void> {
    const { signal } = this.formLifetime;
    const confirmed = await confirmDialog({
      signal,
      title: 'Remove repository',
      message: `Remove the checkout at ${repository.clone_path}?`,
      detail: 'The change takes effect when you save the flow.',
      confirmLabel: 'Remove repository',
      variant: 'danger',
    });
    if (!confirmed || signal.aborted) return;
    const config = this.flow.git_clone_config!;
    config.repositories = config.repositories?.filter(
      (repo: GitCloneRepository) => repo !== repository
    );
    this.requestUpdate();
  }

  /** The executors use the first repository as the default working directory. */
  private makeDefaultRepository(repository: GitCloneRepository): void {
    const config = this.flow.git_clone_config!;
    config.repositories = [
      repository,
      ...(config.repositories || []).filter(
        (repo: GitCloneRepository) => repo !== repository
      ),
    ];
    this.requestUpdate();
  }

  private renderGitRepositories(): TemplateResult {
    const repositories: GitCloneRepository[] =
      this.flow.git_clone_config?.repositories || [];
    return html`
      <div data-repository-editor>
        <h4>Repositories</h4>
        <p class="checkbox-help">
          Each repository is cloned into its own path. The first repository is
          the default working directory. With no entries, cloning uses Jira
          repository bindings or the trigger project.
        </p>
        ${
          this.repositoryProjectsFailed
            ? html`
                <sl-alert variant="warning" open>
                  Repository projects could not be loaded. You can still enter a
                  repository URL.
                  <sl-button
                    size="small"
                    @click=${() => this.loadRepositoryProjects()}
                    >Try again</sl-button
                  >
                </sl-alert>
              `
            : nothing
        }
        ${repositories.map((repo, index) => {
          const projects = this.repositoryProjects.filter(
            (project) =>
              project.tracker_id === repo.tracker_id ||
              this.repositoryOrganizations.some(
                (org) =>
                  org.id === project.organization_id &&
                  org.tracker_id === repo.tracker_id
              )
          );
          const trackerMissing =
            repo.tracker_id &&
            !this.repositoryTrackers.some(
              (tracker) => tracker.id === repo.tracker_id
            );
          return html`
            <section
              data-repository=${index}
              aria-label=${`Repository ${index + 1}`}
              style="border-top: 1px solid var(--console-hairline); padding-block: var(--sl-spacing-medium);"
            >
              <div
                style="display: flex; align-items: center; gap: var(--sl-spacing-small); margin-bottom: var(--sl-spacing-medium);"
              >
                <strong>Repository ${index + 1}</strong>
                ${
                  index === 0
                    ? html`<sl-badge data-default-repository variant="neutral"
                        >Default</sl-badge
                      >`
                    : html`<sl-button
                        data-make-default-repository
                        size="small"
                        @click=${() => this.makeDefaultRepository(repo)}
                        >Make default</sl-button
                      >`
                }
              </div>
              <div class="form-grid">
                <sl-select
                  label="Tracker"
                  data-repository-field="tracker_id"
                  .value=${repo.tracker_id}
                  @sl-change=${(event: Event) => {
                    repo.tracker_id = (event.target as HTMLSelectElement).value;
                    repo.project_id = undefined;
                    this.requestUpdate();
                  }}
                >
                  ${trackerMissing ? html`<sl-option value=${repo.tracker_id}>Saved tracker (${repo.tracker_id})</sl-option>` : nothing}
                  ${this.repositoryTrackers.map((tracker) => html`<sl-option value=${tracker.id}>${tracker.name}</sl-option>`)}
                </sl-select>
                ${
                  this.creation
                    ? repo.tracker_id &&
                      this.can('view_projects') &&
                      this.can('view_organizations')
                      ? html` <div>
                          <strong>Project (optional)</strong
                          ><flow-choice-list
                            kind="project"
                            .tracker=${repo.tracker_id}
                            .selected=${repo.project_id ? [repo.project_id] : []}
                            @choice=${(event: CustomEvent<FlowChoice>) => {
                              repo.project_id =
                                repo.project_id === event.detail.id
                                  ? undefined
                                  : event.detail.id;
                              this.requestUpdate();
                            }}
                          ></flow-choice-list>
                        </div>`
                      : nothing
                    : html`<sl-select
                        label="Project (optional)"
                        data-repository-field="project_id"
                        .value=${repo.project_id || ''}
                        clearable
                        @sl-change=${(event: Event) => {
                          repo.project_id =
                            (event.target as HTMLSelectElement).value ||
                            undefined;
                          this.requestUpdate();
                        }}
                      >
                        ${
                          repo.project_id &&
                          !projects.some(
                            (project) => project.id === repo.project_id
                          )
                            ? html`<sl-option value=${repo.project_id}
                                >Saved project (${repo.project_id})</sl-option
                              >`
                            : nothing
                        }
                        ${projects.map((project) => html`<sl-option value=${project.id}>${project.name}</sl-option>`)}
                      </sl-select>`
                }
                <sl-input
                  label="Repository URL (optional)"
                  data-repository-field="repository_url"
                  placeholder="https://example.com/team/repository.git"
                  help-text="Leave blank to resolve from the selected project or trigger."
                  .value=${repo.repository_url || ''}
                  @sl-input=${(event: Event) => {
                    repo.repository_url =
                      (event.target as HTMLInputElement).value || undefined;
                    this.requestUpdate();
                  }}
                ></sl-input>
                <sl-input
                  label="Clone path"
                  data-repository-field="clone_path"
                  .value=${repo.clone_path}
                  help-text="Absolute path or relative to /workspace/. Use a distinct path for each repository."
                  @sl-input=${(event: Event) => {
                    repo.clone_path = (event.target as HTMLInputElement).value;
                    this.requestUpdate();
                  }}
                ></sl-input>
                <sl-input
                  label="Branch (optional)"
                  data-repository-field="branch"
                  .value=${repo.branch || ''}
                  help-text=${REPOSITORY_BRANCH_HELP}
                  @sl-input=${(event: Event) => {
                    repo.branch =
                      (event.target as HTMLInputElement).value || undefined;
                    this.requestUpdate();
                  }}
                ></sl-input>
              </div>
              ${
                this.flow.id &&
                repo.project_id &&
                !repo.repository_url &&
                new URLSearchParams(location.search).get(
                  'repository-context'
                ) === 'preview'
                  ? html`<repository-context-preview
                      .flowId=${this.flow.id}
                      .primaryId=${repo.project_id}
                      .projects=${this.repositoryProjects}
                    ></repository-context-preview>`
                  : nothing
              }
              <sl-button
                data-remove-repository
                variant="danger"
                outline
                size="small"
                style="margin-top: var(--sl-spacing-large);"
                @click=${() => this.removeGitRepository(repo)}
                >Remove repository</sl-button
              >
            </section>
          `;
        })}
        <sl-button
          data-add-repository
          ?disabled=${this.repositoryTrackers.length === 0}
          @click=${() => this.addGitRepository()}
        >
          <sl-icon slot="prefix" name="plus-lg"></sl-icon>Add repository
        </sl-button>
        ${this.repositoryTrackers.length === 0 ? html`<p class="checkbox-help">Connect a tracker that hosts Git repositories to add repositories.</p>` : nothing}
      </div>
    `;
  }

  /** Explicit repositories imply cloning to legacy executors, even if disabled. */
  private composedGitCloneConfig(): GitCloneConfig {
    let config = this.flow.git_clone_config || { enabled: false };
    if (config.enabled && !(config.source_branch || '').trim()) {
      // Blank means "follow the trigger's branch" (#2211). Send an explicit
      // null: an absent key takes the server's `main` default and pins it.
      config = { ...config, source_branch: null };
    }
    return !config.enabled && config.repositories?.length
      ? { ...config, repositories: [] }
      : config;
  }

  private handleGitCloneToggle(checked: boolean) {
    this.flow.git_clone_config = {
      ...this.flow.git_clone_config,
      enabled: checked,
    };
    this.requestUpdate();
  }

  private handleSuccessCommentToggle(checked: boolean) {
    const current = this.flow.notifications || defaultFlowNotifications();
    this.flow.notifications = {
      ...current,
      on_success: {
        ...(current.on_success || {}),
        comment_on_trigger_issue: checked,
      },
    };
    this.requestUpdate();
  }

  /**
   * True when this flow opens a pull or merge request itself on commit.
   *
   * Gates the PR-dependent sections. An unchecked "create a pull or merge
   * request" with a stale `create_pull_request: true` underneath (git cloning
   * turned off after the fact) does not count: nothing would be pushed.
   */
  private get opensPullRequest(): boolean {
    const git = this.flow?.git_clone_config;
    return Boolean(git?.enabled && git?.create_pull_request);
  }

  /** True when the configured trigger names an issue to comment on. */
  private get triggerIsIssue(): boolean {
    return triggerIsAboutIssue(
      this.triggerType,
      this.flow?.trigger_event_types
    );
  }

  /**
   * True when "comment on the triggering issue when a PR is opened" applies:
   * the flow has to open the PR and the run has to have an issue behind it.
   */
  private get showsIssueCommentOption(): boolean {
    return this.opensPullRequest && this.triggerIsIssue;
  }

  /**
   * Notifications as submitted.
   *
   * `on_failure.alert_after_consecutive_failures` is consumed by the backend
   * but has no control on this form, so a stored value is carried forward
   * verbatim: an unrelated save must not silently reset the threshold to the
   * default. The other, ignored `on_failure` keys are still dropped. `on_success`
   * is submitted exactly as stored, including while its section is hidden: the
   * form never turns a hidden option on, and it must not turn one off either,
   * because a flow can also open its pull request through the MCP
   * `create_pull_request` tool, which records the same `pr_url` the comment is
   * built from. Hiding a control is a visibility decision; silently rewriting
   * saved behaviour on the next unrelated save is not.
   */
  private composedNotifications(): Record<string, unknown> {
    const saved = this.flow.notifications || defaultFlowNotifications();
    const notifications: Record<string, unknown> = {
      on_success: {
        comment_on_trigger_issue:
          saved.on_success?.comment_on_trigger_issue === true,
      },
    };
    if (saved.notification_policy)
      notifications.notification_policy = saved.notification_policy;
    const threshold = saved.on_failure?.alert_after_consecutive_failures;
    if (typeof threshold === 'number' && Number.isFinite(threshold)) {
      notifications.on_failure = {
        alert_after_consecutive_failures: threshold,
      };
    }
    return notifications;
  }

  /**
   * Reports a validation error and moves the reader to the field behind it.
   *
   * The banner sits at the end of a long form, so on its own it is easy to
   * miss: focusing and scrolling to the first invalid field shows what to
   * fix, and the banner's `role="alert"` announces why.
   */
  /** The saved result schema as editable text. */
  private get resultSchemaText(): string {
    if (this._resultSchemaText !== undefined) return this._resultSchemaText;
    const saved = this.flow.result_schema;
    return saved ? JSON.stringify(saved, null, 2) : '';
  }

  /** The typed result schema: parsed, or a readable reason it is not JSON. */
  private parsedResultSchema(): {
    touched: boolean;
    value: Record<string, unknown> | null;
    error?: string;
  } {
    if (this._resultSchemaText === undefined) {
      return { touched: false, value: null };
    }
    const text = this._resultSchemaText.trim();
    if (!text) return { touched: true, value: null };
    let parsed: unknown;
    try {
      parsed = JSON.parse(text);
    } catch (e) {
      const reason = e instanceof Error ? e.message : String(e);
      return {
        touched: true,
        value: null,
        error: `Result schema is not valid JSON: ${reason}`,
      };
    }
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return {
        touched: true,
        value: null,
        error: 'Result schema must be a JSON object (a JSON Schema).',
      };
    }
    return { touched: true, value: parsed as Record<string, unknown> };
  }

  private async failField(selector: string, message: string): Promise<void> {
    this.formError = message;
    await this.showField(selector);
  }

  /** A link to one limit opens the form there: ?setting=max_iterations. */
  private async openLinkedSetting(): Promise<void> {
    const setting = new URLSearchParams(location.search).get('setting') ?? '';
    if (!this.flow?.id || !(setting in LIMIT_FIELDS)) return;
    await this.showField(`[data-field="${setting}"], [name="${setting}"]`);
  }

  private async showField(selector: string): Promise<void> {
    await this.updateComplete;
    const field = this.renderRoot.querySelector<HTMLElement>(selector);
    if (!field) {
      return;
    }
    this.openEnclosingSections(field);
    await this.updateComplete;
    field.scrollIntoView?.({ block: 'center', behavior: 'smooth' });
    field.focus?.({ preventScroll: true });
  }

  /** Keep defaults and inactive controls out of an existing flow's reviewed edit. */
  private reviewedFields(
    payload: Record<string, unknown>,
    snapshot: string
  ): Record<string, unknown> {
    if (!this.formSnapshot || !this.flow.id || !this.reviewChanges)
      return payload;
    const before = JSON.parse(this.formSnapshot);
    const after = JSON.parse(snapshot);
    const changed = (key: string) =>
      JSON.stringify(before.flow[key]) !== JSON.stringify(after.flow[key]);
    const control = (key: string) =>
      JSON.stringify(before[key]) !== JSON.stringify(after[key]);
    const runtime =
      changed('agent_type') ||
      [
        'executionPath',
        'targetAgentId',
        'routing',
        'labels',
        'customImage',
      ].some(control);
    // Saving agent_config replaces the whole object. A dispatch-only edit
    // must not normalize untouched runtime defaults such as a queue fallback.
    if (!runtime && changed('agent_config')) {
      const previous = this.parseAgentConfig(before.flow.agent_config);
      const current = this.parseAgentConfig(after.flow.agent_config);
      if (
        current.dispatch &&
        JSON.stringify({ ...previous, dispatch: current.dispatch }) ===
          JSON.stringify(current)
      ) {
        payload.agent_config = current;
      }
    }
    const trigger = control('triggerType') || changed('trigger_event_source');
    return Object.fromEntries(
      Object.entries(payload).filter(([key]) => {
        if (changed(key)) return true;
        switch (key) {
          case 'agent_config':
          case 'ai_model_id':
          case 'runner_pool':
            return runtime;
          case 'approval_window_seconds':
            return control('approvalAmount') || control('approvalUnit');
          case 'result_schema':
            return control('resultSchema');
          case 'callable_flows':
            return control('callableFlows');
          case 'schedule_config':
          case 'trigger_event_types':
          case 'trigger_config':
          case 'trigger_event_source':
            return trigger;
          default:
            return false;
        }
      })
    );
  }

  @property({ type: Boolean }) reviewChanges = false;

  private async handleFormSubmit(e: Event) {
    e.preventDefault();
    // A second click while the parent is still saving must not create a
    // second flow.
    if (this.isSaving || this.loadingPreset || this.checkingSchedule) {
      return;
    }
    this.formError = null;
    this.chainClientError = null;
    this.revisionConflict = false;

    if (this.creation && !this.flow.prompt_template?.trim()) {
      await this.failField('.prompt', 'Enter a prompt for the agent.');
      return;
    }
    if (
      this.creation &&
      this.triggerType === 'tracker' &&
      this.flow.trigger_event_source &&
      !this.flow.trigger_project_ids?.length
    ) {
      await this.failField(
        'flow-choice-list[kind=project], [data-field=tracker]',
        'Choose the repository or project that can start this flow.'
      );
      return;
    }
    if (!this.flow.name) {
      await this.failField('[data-field="name"]', 'Flow name is required.');
      return;
    }

    // A tracker trigger with no tracker or no events would be saved as a
    // flow that never fires, so it is refused here instead of being sent
    // with webhook values filled in. The events rule is the console's, not
    // the API's (FlowUpdate accepts an empty list), so it only applies to a
    // new flow or to a trigger the user changed in this form; the events
    // field carries no `required` attribute because native constraint
    // validation would block every save of an untouched, empty trigger.
    if (this.triggerType === 'tracker') {
      if (!this.flow.trigger_event_source) {
        await this.failField(
          '[data-field="tracker"]',
          'Choose a tracker for this trigger.'
        );
        return;
      }
      const error = this.gitLabFilterError();
      if (error) {
        await this.failField(
          this.gitLabTracker
            ? '[data-field=gitlab_project_id]'
            : '[data-field=tracker]',
          error
        );
        return;
      }
      if (
        !this.flow.trigger_event_types?.length &&
        !this.triggerUnchangedSinceLoad()
      ) {
        await this.failField(
          '[data-field="events"]',
          'Choose at least one event that triggers this flow.'
        );
        return;
      }
    }

    const maxBudget = this.flow.max_budget ?? null;
    if (
      maxBudget !== null &&
      (!Number.isFinite(maxBudget) || maxBudget <= 0 || maxBudget > 1_000_000)
    ) {
      await this.failField(
        '[data-field="max_budget"]',
        'Spend limit per run must be more than $0 (up to $1,000,000), or blank for no limit.'
      );
      return;
    }
    const maxIterations = this.flow.max_iterations ?? null;
    if (
      maxIterations !== null &&
      (!Number.isInteger(maxIterations) ||
        maxIterations < 1 ||
        maxIterations > 1_000_000)
    ) {
      await this.failField(
        '[data-field="max_iterations"]',
        'Maximum model calls per run must be a whole number of at least 1, or blank for no limit.'
      );
      return;
    }
    const maxTokens = this.flow.max_total_tokens ?? null;
    if (
      maxTokens !== null &&
      (!Number.isInteger(maxTokens) ||
        maxTokens < 1 ||
        maxTokens > 2_000_000_000)
    ) {
      await this.failField(
        '[data-field="max_total_tokens"]',
        'Maximum tokens per run must be a whole number of at least 1, or blank for no limit.'
      );
      return;
    }
    const timeoutSeconds = this.flow.timeout_seconds ?? null;
    if (
      timeoutSeconds !== null &&
      (!Number.isInteger(timeoutSeconds) ||
        timeoutSeconds < FLOW_TIMEOUT_MIN_SECONDS ||
        timeoutSeconds > FLOW_TIMEOUT_MAX_SECONDS)
    ) {
      await this.failField(
        'sl-input[name="timeout_seconds"]',
        `Execution timeout must be a whole number between ${FLOW_TIMEOUT_MIN_SECONDS} and ${FLOW_TIMEOUT_MAX_SECONDS} seconds, or blank for the deployment default.`
      );
      return;
    }

    const resultSchema = this.parsedResultSchema();
    if (resultSchema.error) {
      await this.failField('[data-field="result_schema"]', resultSchema.error);
      return;
    }

    const approvalWindowSeconds = this.composedApprovalWindowSeconds();
    if (!this.validApprovalWindow(approvalWindowSeconds)) {
      await this.failField(
        'sl-input[name="approval_window_amount"]',
        'Approval window must be between 5 minutes and 30 days, or blank for ' +
          'the route or account setting.'
      );
      return;
    }

    if (this.precheckTouched && this.flow.precheck) {
      const precheckError = precheckDraftError(this.flow.precheck);
      if (precheckError) {
        await this.failField(
          '[data-precheck] flow-precheck-editor',
          precheckError
        );
        return;
      }
    }

    if (this.delegationToolEnabled) {
      const callableFlowsError = validateCallableFlows(
        this.callableFlows,
        this.flow.name
      );
      if (callableFlowsError) {
        await this.failField('[data-callable-flows]', callableFlowsError);
        return;
      }
    }

    if (this.triggerType === 'schedule' && (await this.scheduleNeverFires())) {
      await this.failField('schedule-config-editor', SCHEDULE_NEVER_FIRES);
      return;
    }

    if (this.triggerType === 'flow') {
      const chainError = this.chainTriggerError();
      if (chainError) {
        this.chainClientError = chainError;
        const selector = {
          upstream: '[data-field="upstream_flow"]',
          on_status: '[data-field="on_status"]',
          match: '[data-field="match_value"]',
        }[chainError.field];
        await this.failField(selector, chainError.message);
        return;
      }
      this.writeChainConfig();
    }

    // Only a webhook or schedule trigger has a fixed source to fall back to.
    // A tracker trigger was validated above and is never sent as a webhook;
    // a flow-result trigger always carries its own source.
    const fallbackSource =
      this.triggerType === 'webhook' || this.triggerType === 'schedule'
        ? this.triggerType
        : undefined;

    this.isSaving = true;
    try {
      const payload: any = {
        name: this.flow.name,
        chat_alias: this.flow.chat_alias || null,
        description: this.flow.description || '',
        prompt_template: this.flow.prompt_template || '',
        agent_type: this.flow.agent_type || 'codex',
        agent_config: this.composedAgentConfig(),
        allowed_mcp_servers: this.flow.allowed_mcp_servers || ['preloop-mcp'],
        allowed_mcp_tools: this.flow.allowed_mcp_tools || [],
        ai_model_id:
          this.flow.ai_model_id === null || this.harnessRoutedHostedType()
            ? null
            : this.flow.ai_model_id || undefined,
        trigger_event_source: this.flow.trigger_event_source || fallbackSource,
        trigger_event_types:
          this.flow.trigger_event_types ||
          (fallbackSource ? [fallbackSource] : undefined),
        trigger_organization_id:
          this.flow.trigger_organization_id ||
          (this.reviewChanges ? null : undefined),
        trigger_project_ids:
          this.flow.trigger_project_ids ||
          (this.reviewChanges ? null : undefined),
        // Explicit null (not undefined) so the backend's exclude_unset update
        // path clears a previously-saved schedule_config when the trigger is
        // changed away from Schedule.
        schedule_config:
          this.triggerType === 'schedule'
            ? this.flow.schedule_config || defaultScheduleConfig()
            : null,
        git_clone_config: this.composedGitCloneConfig(),
        notifications: this.composedNotifications(),
        // Explicit null clears a saved override and restores the deployment default.
        timeout_seconds: timeoutSeconds,
        approval_window_seconds: approvalWindowSeconds,
        // Per-run limits, stored as agent_config.limits and enforced by the
        // gateway. Sent only when this form holds the field: blank (null)
        // clears the limit, and a fixture that never loaded it leaves the
        // stored value alone.
        ...('max_iterations' in this.flow
          ? { max_iterations: this.flow.max_iterations ?? null }
          : {}),
        ...('max_total_tokens' in this.flow
          ? { max_total_tokens: this.flow.max_total_tokens ?? null }
          : {}),
        ...('max_budget' in this.flow
          ? { max_budget: this.flow.max_budget ?? null }
          : {}),
        // Sent only when this form edited it; blank clears the schema. The
        // server checks it is a valid JSON Schema and within the size bound.
        ...(resultSchema.touched ? { result_schema: resultSchema.value } : {}),
        ...('validate_result' in this.flow
          ? { validate_result: this.flow.validate_result !== false }
          : {}),
        is_enabled: this.flow.is_enabled ?? true,
        runner_pool: this.normalizedFlowRunnerPool(),
        // Sent only when this form has the field. An unrelated fixture that
        // never loaded it leaves the stored value alone. Blank clears it.
        ...('review_instructions' in this.flow
          ? {
              review_instructions: reviewInstructionsForSave(
                this.flow.review_instructions
              ),
            }
          : {}),
        // Sent only once filters exist on the form. An explicit null (set by
        // clearEventFilters) is forwarded so the backend clears saved filters.
        ...(this.flow.trigger_config !== undefined &&
        !this.missingProjectTracker
          ? { trigger_config: this.draftFlow.trigger_config }
          : {}),
        ...(this.flow.webhook_config !== undefined
          ? {
              webhook_config: this.supportedWebhookConfig(
                this.flow.webhook_config
              ),
            }
          : {}),
        // The delegation allowlist is sent only when this form edits it: the
        // section is hidden while the delegation tool is off, and an update
        // that does not mention the field leaves the stored list alone. That
        // is what keeps an unrelated save off the list, including the save
        // that would otherwise resend an entry the account no longer has and
        // be refused for a field the operator never touched. A new flow is
        // always sent one, because there is nothing behind it to preserve.
        // Sent only once the Pre-check section was edited, so a flow
        // without one saves exactly as before. Removing it sends null.
        ...(this.precheckTouched
          ? { precheck: this.flow.precheck ?? null }
          : {}),
        ...(this.delegationToolEnabled &&
        (!this.flow.id || this.hasCallableFlowEdits())
          ? { callable_flows: serialiseCallableFlows(this.callableFlows) }
          : {}),
      };

      if (!this.flow.id && this.sourcePresetId) {
        payload.source_preset_id = this.sourcePresetId;
        payload.prompt_customized = false;
        payload.tools_customized = false;
        payload.preset_update_available = false;
      }

      if (this.creation) {
        // Creation has nothing to clear. Omit inactive fields so a preset
        // cannot silently grant access when its trigger or runner changes.
        if (this.triggerType !== 'schedule') delete payload.schedule_config;
        if (this.triggerType !== 'webhook') delete payload.webhook_config;
        if (this.triggerType !== 'tracker') {
          delete payload.trigger_organization_id;
          delete payload.trigger_project_ids;
          if (this.triggerType !== 'flow') delete payload.trigger_config;
        }
        if (!this.chatSelected && this.triggerType !== 'chat')
          delete payload.chat_alias;
        if (!this.showsIssueCommentOption) delete payload.notifications;
        if (!this.showsReviewInstructions()) delete payload.review_instructions;
        if (this.isNativeHostExecFlow() || this.harnessRoutedHostedType())
          delete payload.ai_model_id;
        if (!this.customImageContext().visible) {
          delete payload.agent_config.image;
          delete payload.agent_config.docker_image;
        }
        if (!this.opensPullRequest) delete payload.agent_config.feedback;
        if (!['opencode', 'deepseek'].includes(payload.agent_type))
          delete payload.agent_config.interactive;
        if (this.triggerType !== 'chat') {
          delete payload.agent_config.chat_agent_relay;
          delete payload.agent_config.chat_account_assistant;
        }
        if (
          !this.flow.git_clone_config?.enabled &&
          !this.flow.git_clone_config?.review_publication &&
          !this.flow.git_clone_config?.platform_review
        )
          delete payload.git_clone_config;
        if (this.flow.result_schema && !resultSchema.touched)
          payload.result_schema = this.flow.result_schema;
        if (this.flow.precheck && !this.precheckTouched)
          payload.precheck = this.flow.precheck;
      }

      // The parent saves asynchronously. It hands that save back through
      // `waitUntil`, so the button stays busy (and a second click is
      // ignored) until the request settles, not just until this event is
      // dispatched. A listener that never calls it ends the busy state here.
      const pending: Promise<unknown>[] = [];
      const submittedSnapshot = this.formFingerprint();
      const { signal } = this.formLifetime;
      this.dispatchEvent(
        new CustomEvent('flow-submit', {
          bubbles: true,
          composed: true,
          detail: {
            flow: this.reviewedFields(payload, submittedSnapshot),
            markSaved: () => {
              if (!signal.aborted) this.markSaved(submittedSnapshot);
            },
            waitUntil: (work: Promise<unknown>) => {
              pending.push(Promise.resolve(work));
            },
          },
        })
      );
      if (pending.length > 0) {
        const outcomes = await Promise.allSettled(pending);
        // Continue only previews a draft. The review host calls markSaved
        // after the conditional save, so Back still compares to the original.
        if (
          !signal.aborted &&
          !this.newEditor &&
          !this.formError &&
          outcomes.every(
            (result) => result.status === 'fulfilled' && result.value !== false
          )
        )
          this.markSaved(submittedSnapshot);
      }
    } catch (e) {
      this.formError =
        e instanceof Error ? e.message : 'Failed to configure flow.';
    } finally {
      this.isSaving = false;
    }
  }

  private parseAgentConfig(raw: unknown): Record<string, unknown> {
    if (!raw) {
      return {};
    }
    if (typeof raw === 'string') {
      try {
        const parsed = JSON.parse(raw);
        return parsed && typeof parsed === 'object' ? parsed : {};
      } catch {
        return {};
      }
    }
    return typeof raw === 'object'
      ? { ...(raw as Record<string, unknown>) }
      : {};
  }

  private splitLabelList(value: string): string[] {
    return value
      .split(',')
      .map((label) => label.trim())
      .filter((label) => label.length > 0);
  }

  private syncRoutingRulesFromConfig(config: unknown) {
    const cfg =
      config && typeof config === 'object'
        ? (config as Record<string, unknown>)
        : {};
    const routing = cfg.model_routing as
      { rules?: Array<Record<string, unknown>> } | undefined;
    const rules = Array.isArray(routing?.rules) ? routing.rules : [];
    this.routingRules = rules.map((rule, index) => {
      const labels =
        rule.labels && typeof rule.labels === 'object'
          ? (rule.labels as { any?: string[]; all?: string[] })
          : {};
      return {
        id:
          typeof rule.id === 'string' && rule.id
            ? rule.id
            : `rule-${index + 1}`,
        anyLabels: Array.isArray(labels.any) ? labels.any.join(', ') : '',
        allLabels: Array.isArray(labels.all) ? labels.all.join(', ') : '',
        ai_model_id:
          typeof rule.ai_model_id === 'string' ? rule.ai_model_id : '',
        agent_type:
          typeof rule.agent_type === 'string' && rule.agent_type
            ? rule.agent_type
            : this.flow.agent_type || 'codex',
      };
    });
  }

  private syncLabelRulesFromConfig(config: unknown) {
    const cfg =
      config && typeof config === 'object'
        ? (config as Record<string, unknown>)
        : {};
    const stored = cfg.model_by_label;
    const rules = Array.isArray(stored) ? stored : [];
    this.labelRules = rules
      .filter((rule): rule is Record<string, unknown> =>
        Boolean(rule && typeof rule === 'object')
      )
      .map((rule) => ({
        label: typeof rule.label === 'string' ? rule.label : '',
        ai_model_id:
          typeof rule.ai_model_id === 'string' ? rule.ai_model_id : '',
        reasoning_effort:
          typeof rule.reasoning_effort === 'string'
            ? rule.reasoning_effort
            : '',
      }));
  }

  private normalizedLabelRules() {
    const seen = new Set<string>();
    return this.labelRules.map((rule, index) => {
      const label = rule.label.trim();
      if (!label) {
        throw new Error(
          `Label rule ${index + 1} needs a label. Complete it or remove it before saving.`
        );
      }
      if (!rule.ai_model_id && !rule.reasoning_effort) {
        throw new Error(
          `Label rule "${label}" changes nothing. Pick a model, an effort, or remove the rule.`
        );
      }
      if (seen.has(label)) {
        throw new Error(
          `Label "${label}" appears twice. Only the first rule would ever apply.`
        );
      }
      seen.add(label);
      const normalized: Record<string, string> = { label };
      if (rule.ai_model_id) {
        normalized.ai_model_id = rule.ai_model_id;
      }
      if (rule.reasoning_effort) {
        normalized.reasoning_effort = rule.reasoning_effort;
      }
      return normalized;
    });
  }

  private addLabelRule() {
    this.labelRules = [
      ...this.labelRules,
      { label: '', ai_model_id: '', reasoning_effort: '' },
    ];
  }

  private removeLabelRule(index: number) {
    this.labelRules = this.labelRules.filter((_, i) => i !== index);
  }

  private moveLabelRule(index: number, delta: number) {
    const target = index + delta;
    if (target < 0 || target >= this.labelRules.length) {
      return;
    }
    const rules = [...this.labelRules];
    const [moved] = rules.splice(index, 1);
    rules.splice(target, 0, moved);
    this.labelRules = rules;
  }

  private updateLabelRule(
    index: number,
    field: 'label' | 'ai_model_id' | 'reasoning_effort',
    value: string
  ) {
    this.labelRules = this.labelRules.map((rule, i) =>
      i === index ? { ...rule, [field]: value } : rule
    );
  }

  private renderModelByLabelEditor(
    selectableModels: Array<{ id: string; name: string }>
  ) {
    return html`
      <div data-label-routing-editor>
        <h5
          style="font-weight: 600; font-size: var(--console-text-body); color: var(--sl-color-neutral-700); margin: var(--sl-spacing-medium) 0 var(--sl-spacing-x-small) 0;"
        >
          Model by label
        </h5>
        <p class="routing-help">
          The short form: one label, one model, one reasoning effort. The first
          rule whose label is on the issue wins, and a rule that sets only an
          effort keeps this flow's model and asks it to think harder. Routing
          rules above are evaluated first.
        </p>
        <div class="routing-rules">
          ${this.labelRules.map(
            (rule, index) => html`
              <div class="routing-rule" data-label-rule=${index}>
                <div class="routing-rule-header">
                  <sl-input
                    label="Label"
                    size="small"
                    placeholder="e.g. complexity:high"
                    .value=${rule.label}
                    @sl-input=${(e: Event) =>
                      this.updateLabelRule(
                        index,
                        'label',
                        (e.target as HTMLInputElement).value
                      )}
                    help-text="Matched against the issue's current labels"
                  ></sl-input>
                  <div class="routing-rule-actions">
                    <sl-button
                      size="small"
                      variant="text"
                      ?disabled=${index === 0}
                      @click=${() => this.moveLabelRule(index, -1)}
                    >
                      Up
                    </sl-button>
                    <sl-button
                      size="small"
                      variant="text"
                      ?disabled=${index === this.labelRules.length - 1}
                      @click=${() => this.moveLabelRule(index, 1)}
                    >
                      Down
                    </sl-button>
                    <sl-button
                      size="small"
                      variant="text"
                      @click=${() => this.removeLabelRule(index)}
                    >
                      Remove
                    </sl-button>
                  </div>
                </div>
                ${
                  this.creation
                    ? this.can('view_ai_models')
                      ? html` <div>
                          <strong>Model</strong>
                          <flow-choice-list
                            kind="model"
                            .selected=${rule.ai_model_id ? [rule.ai_model_id] : []}
                            .allowed=${this.flowExecutionPath === 'persistent' ? this.selectedPersistentTarget()?.configured_models?.map((row: { ai_model_id: string }) => row.ai_model_id) : undefined}
                            @choice=${(event: CustomEvent<FlowChoice>) => this.updateLabelRule(index, 'ai_model_id', event.detail.id === rule.ai_model_id ? '' : event.detail.id)}
                          ></flow-choice-list>
                          <small>This flow's model</small>
                        </div>`
                      : nothing
                    : html`<sl-select
                        label="Model"
                        placeholder="This flow's model"
                        .value=${rule.ai_model_id || ''}
                        @sl-change=${(e: Event) =>
                          this.updateLabelRule(
                            index,
                            'ai_model_id',
                            (e.target as HTMLSelectElement).value
                          )}
                      >
                        <sl-option value="">This flow's model</sl-option>
                        ${selectableModels.map(
                          (m) =>
                            html`<sl-option .value=${m.id}
                              >${m.name}</sl-option
                            >`
                        )}
                      </sl-select>`
                }
                <sl-select
                  label="Reasoning effort"
                  .value=${rule.reasoning_effort || ''}
                  @sl-change=${(e: Event) =>
                    this.updateLabelRule(
                      index,
                      'reasoning_effort',
                      (e.target as HTMLSelectElement).value
                    )}
                >
                  <sl-option value="">Model default</sl-option>
                  <sl-option value="low">Low</sl-option>
                  <sl-option value="medium">Medium</sl-option>
                  <sl-option value="high">High</sl-option>
                </sl-select>
              </div>
            `
          )}
        </div>
        <sl-button
          size="small"
          data-add-label-rule
          @click=${() => this.addLabelRule()}
        >
          Add label rule
        </sl-button>
      </div>
    `;
  }

  private normalizedRoutingRules() {
    return this.routingRules.map((rule, index) => {
      const anyLabels = this.splitLabelList(rule.anyLabels);
      const allLabels = this.splitLabelList(rule.allLabels);
      if (
        !rule.ai_model_id ||
        !rule.agent_type ||
        (!anyLabels.length && !allLabels.length)
      ) {
        throw new Error(
          `Routing rule ${index + 1} needs a model, harness, and at least one label. Complete it or remove it before saving.`
        );
      }
      const labels: { any?: string[]; all?: string[] } = {};
      if (anyLabels.length) {
        labels.any = anyLabels;
      }
      if (allLabels.length) {
        labels.all = allLabels;
      }
      return {
        id: rule.id,
        labels,
        ai_model_id: rule.ai_model_id,
        agent_type: rule.agent_type,
      };
    });
  }

  private feedbackConfig(): Record<string, unknown> {
    const feedback = this.parseAgentConfig(this.flow.agent_config).feedback;
    return feedback && typeof feedback === 'object' && !Array.isArray(feedback)
      ? { ...(feedback as Record<string, unknown>) }
      : {};
  }

  private updateFeedback(field: string, value: unknown) {
    const config = this.parseAgentConfig(this.flow.agent_config);
    const feedback = this.feedbackConfig();
    if (field === 'enabled' && value === true) {
      for (const [key, limit] of Object.entries(FEEDBACK_LIMITS)) {
        if (!(key in feedback)) feedback[key] = limit.default;
      }
      // A missing list is a new opt-in. A saved empty list means every bot
      // stays ignored, including after the toggle is switched off and on.
      if (!('trusted_reviewer_ids' in feedback)) {
        feedback.trusted_reviewer_ids = ['preloop'];
      }
    }
    this.flow = {
      ...this.flow,
      agent_config: { ...config, feedback: { ...feedback, [field]: value } },
    };
  }

  private validatedFeedback(): Record<string, unknown> {
    const feedback = this.feedbackConfig();
    if (feedback.enabled !== true) return feedback;
    for (const [key, limit] of Object.entries(FEEDBACK_LIMITS)) {
      if (!(key in feedback)) continue;
      const raw = feedback[key];
      const value =
        typeof raw === 'number' || (typeof raw === 'string' && raw.trim())
          ? Number(raw)
          : NaN;
      if (
        !Number.isFinite(value) ||
        value < limit.min ||
        value > limit.max ||
        (limit.step === 1 && !Number.isInteger(value))
      ) {
        throw new Error(
          `Follow-up: ${limit.label} must be ${limit.step === 1 ? 'a whole number' : 'a number'} between ${limit.min} and ${limit.max}.`
        );
      }
      feedback[key] = value;
    }
    for (const key of ['trusted_reviewer_ids', 'implementer_actor_ids']) {
      if (!(key in feedback)) continue;
      const raw = feedback[key];
      const ids =
        typeof raw === 'string'
          ? raw
              .split(',')
              .map((id) => id.trim())
              .filter(Boolean)
          : raw;
      const numeric = (id: unknown) =>
        (typeof id === 'string' && /^[1-9][0-9]*$/.test(id)) ||
        (typeof id === 'number' && Number.isSafeInteger(id) && id > 0);
      const login = (id: unknown) =>
        typeof id === 'string' &&
        /^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,37}[A-Za-z0-9])?(?:\[bot\])?$/.test(
          id
        );
      // Bitbucket reviewer identities: a user UUID (braces optional) or an
      // Atlassian account ID such as 712020:<uuid>. Legacy 24-hex account IDs
      // pass the username rule. Resource identifiers (ari:cloud:...) are
      // rejected: Bitbucket never reports them as an actor's account_id, so
      // a trusted-reviewer entry in that form could never match.
      const bitbucketActor = (id: unknown) =>
        typeof id === 'string' &&
        (/^\{?[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\}?$/.test(
          id
        ) ||
          /^[0-9]+:[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$/.test(
            id
          ));
      const valid =
        key === 'trusted_reviewer_ids'
          ? (id: unknown) => numeric(id) || login(id) || bitbucketActor(id)
          : numeric;
      if (!Array.isArray(ids) || ids.some((id) => !valid(id))) {
        throw new Error(
          key === 'trusted_reviewer_ids'
            ? 'Follow-up: enter reviewer usernames or app slugs such as preloop, numeric actor IDs, or Bitbucket account IDs / user UUIDs.'
            : 'Follow-up: enter comma-separated numeric provider actor IDs, not usernames.'
        );
      }
      feedback[key] = ids;
    }
    return feedback;
  }

  private renderFeedbackControls() {
    const feedback = this.feedbackConfig();
    const enabled = feedback.enabled === true;
    return html`
      <sl-details
        data-advanced="feedback"
        summary=${`Advanced feedback: ${enabled ? 'review and CI follow-up enabled' : 'off'}`}
        .open=${enabled}
      >
        <sl-card data-feedback-editor>
          <div slot="header" class="card-header-title">
            <sl-icon name="arrow-repeat"></sl-icon> PR review and CI follow-up
          </div>
          <p class="notifications-help">
            Repair review findings and failing CI on pull or merge requests
            published by this flow. Each repair starts a new execution and
            continues the previous agent conversation when its saved checkpoint
            is compatible. Otherwise it starts fresh from the issue and PR
            context and reports that choice. Merge remains manual.
          </p>
          <sl-checkbox
            data-feedback="enabled"
            .checked=${enabled}
            @sl-change=${(e: Event) => this.updateFeedback('enabled', (e.target as HTMLInputElement).checked)}
            >Continue implementation after PR review or CI failure</sl-checkbox
          >
          ${
            enabled
              ? html`
                  <p
                    class="notifications-help"
                    style="margin-top: var(--sl-spacing-medium);"
                  >
                    Limits apply across the PR's repair turns. The cost limit is
                    cumulative estimated USD; each execution also keeps its own
                    budget. Pending CI waits for results without keeping the
                    agent running. Enabling applies to future runs. Existing PRs
                    require explicit adoption from the execution that published
                    them.
                  </p>
                  <div class="form-grid">
                    ${[
                      [
                        'trusted_reviewer_ids',
                        'Trusted reviewers',
                        'Usernames or app slugs, for example preloop. On GitHub, preloop matches reviews posted by the preloop[bot] App; a staging app is preloop-staging. On Bitbucket, use the reviewer username, account ID or user UUID (approvals and change requests count as reviews). Numeric actor IDs still work. Unlisted bots are ignored.',
                      ],
                      [
                        'implementer_actor_ids',
                        'Implementer actor IDs',
                        'Comma-separated numeric user IDs used by the implementing agent. Their own comments are ignored to prevent feedback loops.',
                      ],
                    ].map(
                      ([key, label, help]) => html`
                        <sl-input
                          data-feedback=${key}
                          label=${label}
                          help-text=${help}
                          .value=${Array.isArray(feedback[key]) ? (feedback[key] as unknown[]).join(', ') : String(feedback[key] ?? '')}
                          @sl-input=${(e: Event) => this.updateFeedback(key, (e.target as HTMLInputElement).value)}
                        ></sl-input>
                      `
                    )}
                    ${Object.entries(FEEDBACK_LIMITS).map(
                      ([key, limit]) => html`
                        <sl-input
                          data-feedback=${key}
                          type="number"
                          label=${limit.label}
                          min=${limit.min}
                          max=${limit.max}
                          step=${limit.step}
                          required
                          help-text=${key === 'debounce_seconds' ? 'Collect nearby feedback into one repair turn before starting work.' : `${limit.min}–${limit.max}.`}
                          .value=${String(feedback[key] ?? limit.default)}
                          @sl-input=${(e: Event) => this.updateFeedback(key, (e.target as HTMLInputElement).value)}
                        ></sl-input>
                      `
                    )}
                  </div>
                `
              : nothing
          }
        </sl-card>
      </sl-details>
    `;
  }

  private persistentControlAgents(): any[] {
    return this.longRunningAgents.filter(
      (a) => getAgentControlState(a).enabled
    );
  }

  private selectedPersistentTarget(): any | undefined {
    return this.longRunningAgents.find((a) => a.id === this.targetAgentId);
  }

  private selectedPersistentTargetIsOffline(): boolean {
    const agent = this.selectedPersistentTarget();
    if (!agent) return false;
    return !getAgentControlState(agent).online;
  }

  private buildAgentConfig(): Record<string, unknown> {
    const config = this.parseAgentConfig(this.flow.agent_config);
    if (this.longRunningAgents.length > 0) {
      config.execution_path = this.flowExecutionPath;
      config.target_agent_id =
        this.flowExecutionPath === 'persistent'
          ? this.targetAgentId
          : undefined;
    }
    // Only the visible editor validates and normalizes. With the section
    // hidden (the flow does not open a PR itself) the saved feedback config is
    // passed through byte for byte, so an old flow cannot be blocked at save
    // time by a limit nobody can see or edit on this form.
    if (config.feedback !== undefined && this.opensPullRequest) {
      config.feedback = this.validatedFeedback();
    }
    const fallbacks = this.fallbackModels();
    if (fallbacks.some((id) => !id)) {
      throw new Error(
        'Choose a model for each fallback or remove the empty row.'
      );
    }
    const rules = this.normalizedRoutingRules();
    if (rules.length > 0) {
      config.model_routing = { version: 1, rules };
    } else {
      delete config.model_routing;
    }
    const labelRules = this.normalizedLabelRules();
    if (labelRules.length > 0) {
      config.model_by_label = labelRules;
    } else {
      delete config.model_by_label;
    }
    return config;
  }

  private addRoutingRule() {
    this.routingRules = [
      ...this.routingRules,
      {
        id: `rule-${Date.now().toString(36)}`,
        anyLabels: '',
        allLabels: '',
        ai_model_id: this.flow.ai_model_id || '',
        agent_type: this.flow.agent_type || 'codex',
      },
    ];
  }

  private removeRoutingRule(index: number) {
    this.routingRules = this.routingRules.filter((_, i) => i !== index);
  }

  private moveRoutingRule(index: number, delta: number) {
    const target = index + delta;
    if (target < 0 || target >= this.routingRules.length) {
      return;
    }
    const rules = [...this.routingRules];
    const [moved] = rules.splice(index, 1);
    rules.splice(target, 0, moved);
    this.routingRules = rules;
  }

  private updateRoutingRule(
    index: number,
    field: 'id' | 'anyLabels' | 'allLabels' | 'ai_model_id' | 'agent_type',
    value: string
  ) {
    this.routingRules = this.routingRules.map((rule, i) =>
      i === index ? { ...rule, [field]: value } : rule
    );
  }

  private fallbackModels(): string[] {
    const saved = this.harnessRoutingConfig().model_fallbacks as
      { models?: string[] } | undefined;
    return Array.isArray(saved?.models) ? saved.models : [];
  }

  private renderFallbackModels(
    models: Array<{
      id: string;
      name: string;
      is_built_in?: boolean;
      meta_data?: { gateway?: { enabled?: boolean } };
    }>
  ) {
    const ids = this.fallbackModels();
    const config = this.harnessRoutingConfig();
    const pinned =
      this.flowExecutionPath === 'persistent' ||
      config.require_zdr ||
      this.hostExecProfileName();
    if (!ids.length && (pinned || !this.flow.ai_model_id)) return nothing;
    const available = models.filter(
      (model) =>
        !model.is_built_in &&
        model.meta_data?.gateway?.enabled !== false &&
        model.id !== this.flow.ai_model_id &&
        !this.routingRules.some((rule) => rule.ai_model_id === model.id) &&
        !this.labelRules.some((rule) => rule.ai_model_id === model.id)
    );
    const save = (next: string[]) =>
      this.setHarnessRoutingKey(
        'model_fallbacks',
        next.length ? { version: 1, models: next } : undefined
      );
    const move = (from: number, to: number) => {
      const next = [...ids];
      [next[from], next[to]] = [next[to], next[from]];
      save(next);
    };
    return html`
      <div data-fallback-editor>
        <strong>Fallback models</strong>
        <p class="routing-help">
          Try up to three account models in order if the provider fails or runs
          out of quota. The run stays on the model that answers.
        </p>
        ${ids.map(
          (id, i) =>
            html` <div class="fallback-row">
              <span>${i + 1}</span>
              <sl-select
                data-fallback-picker
                size="small"
                aria-label=${`Fallback model ${i + 1}`}
                placeholder="Select an AI model"
                .value=${id}
                @sl-change=${(event: Event) =>
                  save(
                    ids.map((value, j) =>
                      i === j
                        ? (event.target as HTMLSelectElement).value
                        : value
                    )
                  )}
              >
                ${
                  id && !available.some((model) => model.id === id)
                    ? html`<sl-option .value=${id} disabled
                        >Unavailable model</sl-option
                      >`
                    : nothing
                }
                ${available
                  .filter((model) => model.id === id || !ids.includes(model.id))
                  .map(
                    (model) =>
                      html`<sl-option .value=${model.id}
                        >${model.name}</sl-option
                      >`
                  )}
              </sl-select>
              <div class="routing-rule-actions">
                <sl-button
                  size="small"
                  variant="text"
                  ?disabled=${i === 0}
                  @click=${() => move(i, i - 1)}
                  >Up</sl-button
                >
                <sl-button
                  size="small"
                  variant="text"
                  data-fallback-down
                  ?disabled=${i === ids.length - 1}
                  @click=${() => move(i, i + 1)}
                  >Down</sl-button
                >
                <sl-button
                  size="small"
                  variant="text"
                  data-fallback-remove
                  @click=${() => save(ids.filter((_, j) => i !== j))}
                  >Remove</sl-button
                >
              </div>
            </div>`
        )}
        <sl-button
          size="small"
          data-fallback-add
          ?disabled=${pinned || ids.length >= 3 || ids.includes('') || !available.some((m) => !ids.includes(m.id))}
          @click=${() => save([...ids, ''])}
          >Add fallback model</sl-button
        >
      </div>
    `;
  }

  private renderModelRoutingEditor(
    selectableModels: Array<{ id: string; name: string }>
  ) {
    return html`
      <div data-routing-editor>
        <h5
          style="font-weight: 600; font-size: var(--console-text-body); color: var(--sl-color-neutral-700); margin: var(--sl-spacing-medium) 0 var(--sl-spacing-x-small) 0;"
        >
          Model routing rules
        </h5>
        <p class="routing-help">
          First matching rule selects the model and harness for that execution
          from the issue's current labels. If none match, this flow's selected
          model and harness above are used. Rules do not swap the model
          mid-conversation.
        </p>
        <div class="routing-rules">
          ${this.routingRules.map(
            (rule, index) => html`
              <div class="routing-rule" data-routing-rule=${rule.id}>
                <div class="routing-rule-header">
                  <sl-input
                    label="Rule id"
                    size="small"
                    .value=${rule.id}
                    @sl-input=${(e: Event) =>
                      this.updateRoutingRule(
                        index,
                        'id',
                        (e.target as HTMLInputElement).value
                      )}
                    help-text="Stable id recorded on the execution"
                  ></sl-input>
                  <div class="routing-rule-actions">
                    <sl-button
                      size="small"
                      variant="text"
                      ?disabled=${index === 0}
                      @click=${() => this.moveRoutingRule(index, -1)}
                    >
                      Up
                    </sl-button>
                    <sl-button
                      size="small"
                      variant="text"
                      ?disabled=${index === this.routingRules.length - 1}
                      @click=${() => this.moveRoutingRule(index, 1)}
                    >
                      Down
                    </sl-button>
                    <sl-button
                      size="small"
                      variant="text"
                      @click=${() => this.removeRoutingRule(index)}
                    >
                      Remove
                    </sl-button>
                  </div>
                </div>
                <sl-input
                  label="Match any of these labels"
                  placeholder="e.g. documentation, docs"
                  .value=${rule.anyLabels}
                  @sl-input=${(e: Event) =>
                    this.updateRoutingRule(
                      index,
                      'anyLabels',
                      (e.target as HTMLInputElement).value
                    )}
                  help-text="Comma-separated. Matches if at least one label is present."
                ></sl-input>
                <sl-input
                  label="Match all of these labels"
                  placeholder="e.g. bug, backend"
                  .value=${rule.allLabels}
                  @sl-input=${(e: Event) =>
                    this.updateRoutingRule(
                      index,
                      'allLabels',
                      (e.target as HTMLInputElement).value
                    )}
                  help-text="Comma-separated. Matches only if every label is present."
                ></sl-input>
                <sl-select
                  label="Harness"
                  .value=${rule.agent_type || 'codex'}
                  @sl-change=${(e: Event) =>
                    this.updateRoutingRule(
                      index,
                      'agent_type',
                      (e.target as HTMLSelectElement).value
                    )}
                >
                  <sl-option value="codex">Codex CLI</sl-option>
                  <sl-option value="gemini">Gemini CLI</sl-option>
                  <sl-option value="opencode">OpenCode</sl-option>
                  <sl-option value="pi">Pi</sl-option>
                  <sl-option value="deepseek">DeepSeek Harness</sl-option>
                </sl-select>
                ${
                  this.creation
                    ? this.can('view_ai_models')
                      ? html` <div>
                          <strong>Model</strong>
                          <flow-choice-list
                            kind="model"
                            .selected=${rule.ai_model_id ? [rule.ai_model_id] : []}
                            .allowed=${this.flowExecutionPath === 'persistent' ? this.selectedPersistentTarget()?.configured_models?.map((row: { ai_model_id: string }) => row.ai_model_id) : undefined}
                            @choice=${(event: CustomEvent<FlowChoice>) => this.updateRoutingRule(index, 'ai_model_id', event.detail.id === rule.ai_model_id ? '' : event.detail.id)}
                          ></flow-choice-list>
                          <small>Select AI model</small>
                        </div>`
                      : nothing
                    : html`<sl-select
                        label="Model"
                        placeholder="Select AI model"
                        .value=${rule.ai_model_id || ''}
                        @sl-change=${(e: Event) =>
                          this.updateRoutingRule(
                            index,
                            'ai_model_id',
                            (e.target as HTMLSelectElement).value
                          )}
                      >
                        ${selectableModels.map(
                          (m) =>
                            html`<sl-option .value=${m.id}
                              >${m.name}</sl-option
                            >`
                        )}
                      </sl-select>`
                }
              </div>
            `
          )}
        </div>
        <sl-button
          size="small"
          data-add-routing-rule
          @click=${() => this.addRoutingRule()}
        >
          Add rule
        </sl-button>
      </div>
    `;
  }

  private normalizedFlowRunnerPool(): string | null {
    const selected = (this.flow.runner_pool || '').trim();
    return selected || null;
  }

  private handleRunnerPoolChange(event: CustomEvent<{ value: string | null }>) {
    this.flow.runner_pool = event.detail.value;
    this.requestUpdate();
  }

  private composedAgentConfig(): Record<string, unknown> {
    const base = this.buildAgentConfig();
    const profile = String(base.host_exec_profile || '').trim();
    const hostType = this.hostExecAgentType();
    if (hostType) {
      if (profile) {
        base.host_exec_profile = profile;
      } else {
        delete base.host_exec_profile;
      }
      const key = HOST_EXEC_MODEL_KEYS[hostType];
      const raw = base[key];
      const model = typeof raw === 'string' ? raw.trim() : '';
      if (model && !/^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$/.test(model)) {
        throw new Error(
          hostType === 'cursor'
            ? 'Cursor model must be a Cursor model id, or blank for Auto.'
            : `${HOST_EXEC_LABELS[hostType]} model must be an alias from the runner profile model_map, or blank for the CLI default.`
        );
      }
      if (model) {
        base[key] = model;
      } else {
        delete base[key];
      }
      // A model alias for the other host CLI never applies to this flow.
      for (const other of Object.values(HOST_EXEC_MODEL_KEYS)) {
        if (other !== key) {
          delete base[other];
        }
      }
      this.composeHarnessRouting(base, hostType);
    } else {
      delete base.host_exec_profile;
      for (const key of Object.values(HOST_EXEC_MODEL_KEYS)) {
        delete base[key];
      }
      for (const key of HARNESS_ROUTING_KEYS) {
        delete base[key];
      }
    }
    this.applyCustomImageOverride(base);
    return base;
  }

  /**
   * Keep only valid harness routing keys (#1481) for this host CLI.
   *
   * The harness must match the agent type; the queue timeout is stored in
   * seconds; a server fallback needs its gateway model.
   */
  private composeHarnessRouting(
    base: Record<string, unknown>,
    hostType: HostExecAgentType
  ) {
    if (base.harness !== HOST_EXEC_HARNESSES[hostType]) {
      for (const key of HARNESS_ROUTING_KEYS) {
        delete base[key];
      }
      return;
    }
    const runnerId = String(base.runner_id || '').trim();
    if (runnerId) {
      base.runner_id = runnerId;
    } else {
      delete base.runner_id;
    }
    // Offline policy (#1508) applies to a pinned runner only; fail is the
    // server default, so only reroute is stored.
    if (runnerId && base.offline_policy === 'reroute') {
      base.offline_policy = 'reroute';
    } else {
      delete base.offline_policy;
    }
    const fallback = String(base.harness_fallback || 'queue');
    if (fallback === 'queue') {
      delete base.harness_fallback;
    } else {
      base.harness_fallback = fallback;
    }
    const fallbackModel = String(base.fallback_model_identifier || '').trim();
    if (fallback === 'fallback_server') {
      if (!fallbackModel) {
        throw new Error(
          'Fall back to the server pool needs a fallback gateway model.'
        );
      }
      base.fallback_model_identifier = fallbackModel;
    } else {
      delete base.fallback_model_identifier;
    }
    const timeout = Number(base.harness_queue_timeout_seconds);
    if (
      base.harness_queue_timeout_seconds === undefined ||
      base.harness_queue_timeout_seconds === null ||
      base.harness_queue_timeout_seconds === ''
    ) {
      delete base.harness_queue_timeout_seconds;
    } else if (!Number.isInteger(timeout) || timeout < 60 || timeout > 86400) {
      throw new Error('Queue timeout must be between 1 and 1440 minutes.');
    } else {
      base.harness_queue_timeout_seconds = timeout;
    }
  }

  private harnessRoutingConfig(): Record<string, unknown> {
    return this.parseAgentConfig(this.flow.agent_config);
  }

  private setHarnessRoutingKey(key: string, value: unknown) {
    const next = this.harnessRoutingConfig();
    if (value === undefined || value === null || value === '') {
      delete next[key];
    } else {
      next[key] = value;
    }
    this.flow = { ...this.flow, agent_config: next };
    this.requestUpdate();
  }

  /** Show the operator's policy only for flows with a dispatch block. */
  private renderTriageDispatch(): TemplateResult | typeof nothing {
    const config = this.parseAgentConfig(this.flow.agent_config);
    const raw = config.dispatch;
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return nothing;
    const dispatch = raw as Record<string, unknown>;
    const label = dispatch.label === undefined ? 'agent-ready' : dispatch.label;
    // Match TriageDispatch defaults only when the whole policy is omitted.
    const policy =
      dispatch.policy === undefined
        ? {
            readiness: ['readiness:ready'],
            risk: ['risk:low'],
            complexity: ['complexity:low', 'complexity:medium'],
          }
        : dispatch.policy;
    if (
      typeof label !== 'string' ||
      !label ||
      !policy ||
      typeof policy !== 'object' ||
      Array.isArray(policy)
    )
      return nothing;
    const requirements: string[] = [];
    for (const [scheme, labels] of Object.entries(policy)) {
      if (
        !['readiness', 'risk', 'complexity'].includes(scheme) ||
        !Array.isArray(labels) ||
        !labels.every((item) => typeof item === 'string')
      )
        return nothing;
      requirements.push(
        labels.length ? labels.join(' or ') : `${scheme} (no labels allowed)`
      );
    }
    return html`
      <div>
        <sl-switch
          data-field="triage-dispatch"
          .checked=${dispatch.enabled === true}
          @sl-change=${(event: Event) => {
            this.flow = {
              ...this.flow,
              agent_config: {
                ...config,
                dispatch: {
                  ...dispatch,
                  enabled: (event.currentTarget as HTMLInputElement).checked,
                },
              },
            };
          }}
          >Apply <code>${label}</code> after triage</sl-switch
        >
        <p class="notifications-help">
          ${
            requirements.length
              ? html`Verified triage must match every condition
                (${requirements.join(' · ')}).`
              : 'Every verified triage qualifies.'
          }
          To start Automated Issue Implementation, enable that flow for the same
          project. Choose Issue Labeled and set the Labels filter to
          <code>${label}</code>.
        </p>
      </div>
    `;
  }

  private renderSessionSummarySetting() {
    const config = this.parseAgentConfig(this.flow.agent_config);
    const strict = config.require_zdr === true;
    return html`
      <sl-switch
        data-field="disable-session-summaries"
        .checked=${strict || config.disable_session_summaries === true}
        .disabled=${strict}
        @sl-change=${(event: Event) => {
          if (!strict) {
            this.flow = {
              ...this.flow,
              agent_config: {
                ...config,
                disable_session_summaries: (event.target as HTMLInputElement)
                  .checked,
              },
            };
          }
        }}
        >Disable automatic gateway session summaries</sl-switch
      >
      <p class="notifications-help">
        Prevents the gateway from sending session context to the account's
        default model for summaries. Strict reviews always disable summaries.
        This setting leaves the review model, logging and evidence unchanged.
      </p>
    `;
  }

  private renderReviewPrivacy() {
    const config = this.parseAgentConfig(this.flow.agent_config);
    const enabled = config.require_zdr === true;
    if (
      !enabled &&
      (this.flow.agent_type !== 'codex' ||
        this.flowExecutionPath !== 'ephemeral' ||
        !(this.isReviewerFlow() || config.native_result === true))
    ) {
      return nothing;
    }
    return html`
      <sl-switch
        data-field="require-zdr"
        .checked=${enabled}
        @sl-change=${(event: Event) => {
          const checked = (event.target as HTMLInputElement).checked;
          const next: Record<string, unknown> = {
            ...config,
            require_zdr: checked,
          };
          delete next.approve_zdr_route;
          if (checked) next.native_result = true;
          this.flow = {
            ...this.flow,
            ...(checked ? { runner_pool: 'server' } : {}),
            agent_config: next,
          };
        }}
        >Require zero data retention for review model requests</sl-switch
      >
      <p class="notifications-help">
        Enabling this selects hosted Codex and native results. Choose an
        account-owned OpenRouter model on the Preloop gateway with a provider
        allowlist, zero data retention, data collection denied and fallbacks
        off. Reviews stop if the approved route changes. AI summaries are
        disabled.
      </p>
      ${
        enabled
          ? html`
              <p class="notifications-help">
                Verify the OpenRouter account uses ZDR-only endpoints, excludes
                Safety Retention and disallows training. Preloop cannot verify
                these account settings. Strict reviews omit gateway previews and
                request and response bodies from gateway events. Preloop still
                stores review output, execution logs and tool evidence, which
                can contain code.
              </p>
              ${
                config.zdr_route
                  ? html`
                      <sl-checkbox
                        data-field="approve-zdr-route"
                        .checked=${config.approve_zdr_route === true}
                        @sl-change=${(event: Event) =>
                          this.setHarnessRoutingKey(
                            'approve_zdr_route',
                            (event.target as HTMLInputElement).checked
                          )}
                        >I reviewed and approve the selected model, credential
                        and provider settings for future reviews.</sl-checkbox
                      >
                    `
                  : nothing
              }
            `
          : nothing
      }
    `;
  }

  private flowReasoningEffortValue(): string {
    const raw = this.parseAgentConfig(this.flow.agent_config).reasoning_effort;
    return typeof raw === 'string' ? raw : '';
  }

  /**
   * The flow-wide effort (agent_config.reasoning_effort). "Model default"
   * removes the key; an untouched select leaves a stored value as it is.
   */
  private renderFlowReasoningEffortField() {
    return html`<sl-select
      label="Reasoning effort"
      data-flow-reasoning-effort
      .value=${this.flowReasoningEffortValue()}
      @sl-change=${(e: Event) =>
        this.setHarnessRoutingKey(
          'reasoning_effort',
          (e.target as HTMLSelectElement).value
        )}
    >
      <sl-option value="">Model default</sl-option>
      <sl-option value="low">Low</sl-option>
      <sl-option value="medium">Medium</sl-option>
      <sl-option value="high">High</sl-option>
      <div slot="help-text">
        Used when no label rule sets an effort. Whether the provider receives it
        depends on the provider:
        <a
          href=${FLOW_REASONING_EFFORT_DOCS_URL}
          target="_blank"
          rel="noopener noreferrer"
          >reasoning effort</a
        >.
      </div>
    </sl-select>`;
  }

  /** Harness + model picker fed by the runners' harness inventory. */
  private renderHarnessPicker() {
    const hostType = this.harnessPickerType();
    if (!hostType) {
      return nothing;
    }
    const harness = HOST_EXEC_HARNESSES[hostType];
    const config = this.harnessRoutingConfig();
    const routed = config.harness === harness;
    const option = this.harnessOptions.find((item) => item.harness === harness);
    const label = option?.display_name || HOST_EXEC_LABELS[hostType];
    const modelKey = HOST_EXEC_MODEL_KEYS[hostType];
    const model = typeof config[modelKey] === 'string' ? config[modelKey] : '';
    const fallback = String(config.harness_fallback || 'queue');
    const timeoutSeconds = Number(config.harness_queue_timeout_seconds);
    const timeoutMinutes = Number.isFinite(timeoutSeconds)
      ? Math.round(timeoutSeconds / 60)
      : '';
    return html`
      <div data-harness-picker class="harness-picker">
        <sl-switch
          data-harness-route
          .checked=${routed}
          @sl-change=${(event: Event) =>
            this.setHarnessRoutingKey(
              'harness',
              (event.target as HTMLInputElement).checked ? harness : null
            )}
          >Route by harness: run on any eligible runner with ${label}</sl-switch
        >
        ${
          routed
            ? html`
                <p class="notifications-help" data-harness-summary>
                  ${
                    option
                      ? `${option.runners_online} of ${option.runners_total} runners you may use are online and signed in to ${label}.`
                      : `No runner you may use reports ${label} yet.`
                  }
                  ${
                    option?.billing === 'seat' || !option
                      ? html`<br /><span data-harness-billing
                            >Billing: Seat (not metered by gateway).</span
                          >`
                      : nothing
                  }
                </p>
                ${
                  this.hostExecProfileName()
                    ? html`<p
                        class="notifications-help"
                        data-harness-profile-wins
                      >
                        A host execution profile is set, so this flow keeps
                        routing by that profile name.
                      </p>`
                    : nothing
                }
                <sl-select
                  label="Harness model"
                  data-harness-model
                  placeholder="Harness default"
                  clearable
                  .value=${model}
                  @sl-change=${(event: Event) =>
                    this.setHarnessRoutingKey(
                      modelKey,
                      (event.target as HTMLSelectElement).value
                    )}
                >
                  ${(option?.models || []).map(
                    (item) =>
                      html`<sl-option .value=${item.id}
                        >${item.id} (${item.runners_online} online)</sl-option
                      >`
                  )}
                </sl-select>
                <sl-select
                  label="Runner"
                  data-harness-runner
                  placeholder="Any eligible runner"
                  clearable
                  .value=${String(config.runner_id || '')}
                  @sl-change=${(event: Event) =>
                    this.setHarnessRoutingKey(
                      'runner_id',
                      (event.target as HTMLSelectElement).value
                    )}
                >
                  ${(option?.runners || []).map(
                    (runner) =>
                      html`<sl-option .value=${runner.id}
                        >${runner.name}${runner.shared_with_me ? ` · Shared with me · ${runner.owner_name || 'Runner owner'}` : ''}
                        (${
                          runner.eligible
                            ? 'ready'
                            : runner.reason || 'unavailable'
                        })</sl-option
                      >`
                  )}
                </sl-select>
                ${
                  config.runner_id
                    ? html`<sl-select
                        label="When this runner is asleep or offline"
                        data-offline-policy
                        help-text="Reroute only moves the run to another runner you may use with the same harness, model and billing. If none can take it, the run fails, unless you chose to fall back to the server pool below."
                        .value=${
                          config.offline_policy === 'reroute'
                            ? 'reroute'
                            : 'fail'
                        }
                        @sl-change=${(event: Event) => {
                          const value = (event.target as HTMLSelectElement)
                            .value;
                          this.setHarnessRoutingKey(
                            'offline_policy',
                            value === 'reroute' ? 'reroute' : null
                          );
                        }}
                      >
                        <sl-option value="fail">Fail the run at once</sl-option>
                        <sl-option value="reroute"
                          >Reroute to another runner you may use</sl-option
                        >
                      </sl-select>`
                    : nothing
                }
                <sl-select
                  label="When no runner is eligible"
                  data-harness-fallback
                  .value=${fallback}
                  @sl-change=${(event: Event) => {
                    const value = (event.target as HTMLSelectElement).value;
                    this.setHarnessRoutingKey(
                      'harness_fallback',
                      value === 'queue' ? null : value
                    );
                  }}
                >
                  <sl-option value="queue">Wait in the queue</sl-option>
                  <sl-option value="fallback_server"
                    >Fall back to the server pool</sl-option
                  >
                  <sl-option value="fail">Fail the run</sl-option>
                </sl-select>
                ${
                  fallback === 'queue'
                    ? html`<sl-input
                        type="number"
                        label="Queue timeout (minutes)"
                        data-harness-queue-timeout
                        min="1"
                        max="1440"
                        step="1"
                        placeholder="30"
                        .value=${String(timeoutMinutes)}
                        @sl-input=${(event: Event) => {
                          const raw = (event.target as HTMLInputElement).value;
                          this.setHarnessRoutingKey(
                            'harness_queue_timeout_seconds',
                            // Whole minutes: a fractional entry would
                            // fail the integer-seconds check on save.
                            raw === '' ? null : Math.round(Number(raw)) * 60
                          );
                        }}
                      ></sl-input>`
                    : nothing
                }
                ${
                  fallback === 'fallback_server'
                    ? html`<sl-input
                        label="Fallback gateway model"
                        data-harness-fallback-model
                        help-text="Model id or identifier the hosted Codex harness uses when no runner is eligible. That run is metered by the gateway."
                        .value=${String(config.fallback_model_identifier || '')}
                        @sl-input=${(event: Event) =>
                          this.setHarnessRoutingKey(
                            'fallback_model_identifier',
                            (event.target as HTMLInputElement).value
                          )}
                      ></sl-input>`
                    : nothing
                }
              `
            : nothing
        }
      </div>
    `;
  }

  /** The host CLI this flow runs as, or null for container harnesses. */
  private hostExecAgentType(): HostExecAgentType | null {
    const kind = (this.flow.agent_type || '') as HostExecAgentType;
    if (
      ['codex', 'opencode', 'deepseek'].includes(kind) &&
      !this.hostExecProfileName() &&
      !this.routesByHarness(kind)
    ) {
      return null;
    }
    return Object.prototype.hasOwnProperty.call(HOST_EXEC_MODEL_KEYS, kind)
      ? kind
      : null;
  }

  /**
   * Codex and OpenCode also run hosted; they are host runs only when the
   * flow routes by their harness (or pins a profile).
   */
  private routesByHarness(kind: HostExecAgentType): boolean {
    return (
      ['codex', 'opencode'].includes(kind) &&
      this.flow?.agent_config?.harness === HOST_EXEC_HARNESSES[kind]
    );
  }

  /**
   * True for a Codex / OpenCode flow routed by harness without a pinned
   * profile. Its model comes from the harness model key, so the hosted
   * catalog model is dropped: the runner's model_map does not list it.
   */
  private harnessRoutedHostedType(): boolean {
    const kind = (this.flow.agent_type || '') as HostExecAgentType;
    return this.routesByHarness(kind) && !this.hostExecProfileName();
  }

  /**
   * Host type for the harness picker: a host run, or a Codex / OpenCode
   * flow when some runner offers that harness.
   */
  private harnessPickerType(): HostExecAgentType | null {
    const hostType = this.hostExecAgentType();
    if (hostType) {
      return hostType === 'deepseek' ? null : hostType;
    }
    const kind = (this.flow.agent_type || '') as HostExecAgentType;
    if (
      ['codex', 'opencode'].includes(kind) &&
      this.harnessOptions.some(
        (item) => item.harness === HOST_EXEC_HARNESSES[kind]
      )
    ) {
      return kind;
    }
    return null;
  }

  private hostExecProfileName(): string {
    const raw = this.flow?.agent_config?.host_exec_profile;
    return typeof raw === 'string' ? raw.trim() : '';
  }

  private advertisedHostExecProfiles(harness?: string): string[] {
    const names = new Set<string>();
    for (const runner of this.runners) {
      const advertised = runner.capabilities?.host_exec_profiles || [];
      for (const item of advertised) {
        const name = (item?.name || '').trim();
        const caps: string[] = Array.isArray(item?.capabilities)
          ? item.capabilities
          : [];
        if (name && (!harness || caps.includes(harness))) {
          names.add(name);
        }
      }
    }
    return [...names].sort();
  }

  private handleCursorModelInput(event: Event) {
    const value = (event.target as HTMLInputElement).value;
    this.flow = {
      ...this.flow,
      agent_config: {
        ...(this.flow.agent_config || {}),
        cursor_model: value,
      },
    };
  }

  private cursorModelValue(): string {
    const raw = this.parseAgentConfig(this.flow.agent_config).cursor_model;
    return typeof raw === 'string' ? raw : '';
  }

  private handleCopilotModelInput(event: Event) {
    const value = (event.target as HTMLInputElement).value;
    this.flow = {
      ...this.flow,
      agent_config: {
        ...(this.flow.agent_config || {}),
        copilot_model: value,
      },
    };
  }

  private copilotModelValue(): string {
    const raw = this.parseAgentConfig(this.flow.agent_config).copilot_model;
    return typeof raw === 'string' ? raw : '';
  }

  private handleHostExecProfileInput(event: Event) {
    const value = (event.target as HTMLInputElement).value;
    this.flow = {
      ...this.flow,
      agent_config: {
        ...(this.flow.agent_config || {}),
        host_exec_profile: value,
      },
    };
    this.requestUpdate();
  }

  private renderDevinHostExecFields() {
    return html`
      <p class="notifications-help">
        Devin runs locally using the runner user's Cognition login. Native tools
        require Preloop approval hooks. Model calls use Cognition and are not
        metered by the Preloop gateway.
      </p>
      <sl-input
        label="Devin model"
        data-devin-model
        placeholder="Devin default"
        help-text="Optional Devin model id mapped in the runner profile model_map."
        .value=${String(this.parseAgentConfig(this.flow.agent_config).devin_model || '')}
        @sl-input=${(event: Event) => this.setHarnessRoutingKey('devin_model', (event.target as HTMLInputElement).value)}
      ></sl-input>
      ${this.renderHostExecCloneNotice('Devin')}
    `;
  }

  private renderClaudeHostExecFields() {
    return html`
      <p class="notifications-help">
        Claude Code runs as the claude command on the private runner, using that
        machine's Claude Code login. Native tools require the Preloop approval
        hook. Model spend goes to that login and is not metered by the Preloop
        gateway unless Claude Code is onboarded to it.
      </p>
      <sl-input
        label="Claude Code model"
        data-claude-code-model
        placeholder="Claude Code default"
        help-text="Optional model alias such as opus, sonnet or haiku, mapped in the runner profile model_map. Blank uses the Claude Code default."
        .value=${String(this.parseAgentConfig(this.flow.agent_config).claude_code_model || '')}
        @sl-input=${(event: Event) => this.setHarnessRoutingKey('claude_code_model', (event.target as HTMLInputElement).value)}
      ></sl-input>
      ${this.renderHostExecCloneNotice('Claude Code')}
    `;
  }

  private renderCopilotHostExecFields() {
    return html`
      <p class="notifications-help">
        Copilot runs as the copilot command on the private runner, using that
        machine's GitHub Copilot login and seat. Model spend is billed to that
        seat as premium requests and is not metered by the Preloop gateway.
        Preloop's model catalog is not the seat's model list, so it is hidden
        here.
      </p>
      <sl-input
        label="Copilot model"
        data-copilot-model
        placeholder="Copilot default"
        help-text="Optional model alias. The runner passes the mapped model as --model only when the profile model_map lists this alias. Blank uses the Copilot default."
        .value=${this.copilotModelValue()}
        @sl-input=${this.handleCopilotModelInput}
      ></sl-input>
      ${this.renderHostExecCloneNotice('Copilot')}
    `;
  }

  /**
   * Explain what a host profile does with this flow's checkout settings.
   *
   * A host runner clones the flow's repositories only when its local
   * profile sets allow_checkout. A Copilot profile that also sets
   * allow_publish pushes one repository and the control plane opens the
   * pull request (#1069); Cursor never publishes, so that flow is refused.
   */
  private renderHostExecCloneNotice(label: string) {
    const clone = this.flow.git_clone_config;
    if (!clone?.enabled) {
      return nothing;
    }
    if (clone.create_pull_request && label === 'Copilot') {
      return html`<sl-alert
        variant="primary"
        open
        data-host-exec-clone-notice="publish"
      >
        <sl-icon slot="icon" name="info-circle"></sl-icon>
        This flow publishes a pull request. A Copilot runner takes it only when
        its host profile sets <code>allow_checkout</code> and
        <code>allow_publish</code>, and the flow clones exactly one repository.
        Saving fails while no runner in the pool advertises publication.
      </sl-alert>`;
    }
    if (clone.create_pull_request) {
      return html`<sl-alert
        variant="warning"
        open
        data-host-exec-clone-notice="refused"
      >
        <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
        Host execution cannot open a pull request. This flow publishes one, so a
        ${label} runner will refuse the run.
      </sl-alert>`;
    }
    return html`<sl-alert
      variant="primary"
      open
      data-host-exec-clone-notice="checkout"
    >
      <sl-icon slot="icon" name="info-circle"></sl-icon>
      The ${label} runner clones this flow's repositories into the execution
      directory only when its host profile sets <code>allow_checkout</code>.
      Without it the run fails with <code>host_checkout_not_allowed</code>.
    </sl-alert>`;
  }

  /** Runners that can run this flow on their signed-in Cursor CLI. */
  private cursorRunnerChoices(): HostExecRunnerChoice[] {
    return hostExecRunnerChoices(this.runners, HOST_EXEC_HARNESSES.cursor);
  }

  /**
   * Change the agent runtime. Choosing Cursor also targets a runner that
   * advertises it, with that runner's Cursor profile, so nobody has to know
   * the profile name; leaving Cursor drops the profile it set.
   */
  private selectAgentType(kind: string, preferredPool?: string | null) {
    const previous = this.flow.agent_type;
    this.flow.agent_type = kind;
    if (kind === 'cursor') {
      const choices = this.cursorRunnerChoices();
      const pick =
        selectedHostExecChoice(choices, preferredPool) ||
        selectedHostExecChoice(choices, this.flow.runner_pool) ||
        choices[0];
      if (pick) {
        this.applyCursorRunner(pick);
      } else if (previous !== 'cursor') {
        const config = { ...this.parseAgentConfig(this.flow.agent_config) };
        delete config.host_exec_profile;
        this.flow = { ...this.flow, agent_config: config };
      }
    } else if (previous === 'cursor') {
      // A Cursor profile must not route another runtime, even if the runner
      // disappeared or the operator selected a non-default profile.
      const config = { ...this.parseAgentConfig(this.flow.agent_config) };
      delete config.host_exec_profile;
      this.flow = { ...this.flow, agent_config: config };
    }
    this.requestUpdate();
  }

  private applyCursorRunner(choice: HostExecRunnerChoice) {
    const config = { ...this.parseAgentConfig(this.flow.agent_config) };
    const current = this.hostExecProfileName();
    const keepsCurrent =
      current !== '' &&
      (choice.runner.capabilities?.host_exec_profiles || []).some(
        (item) =>
          (item?.name || '').trim() === current &&
          (item?.capabilities || []).includes(HOST_EXEC_HARNESSES.cursor)
      );
    config.host_exec_profile = keepsCurrent ? current : choice.profile;
    if (config.harness === HOST_EXEC_HARNESSES.cursor && config.runner_id) {
      config.runner_id = choice.runner.id;
    }
    this.flow = {
      ...this.flow,
      runner_pool: choice.token,
      agent_config: config,
    };
    this.requestUpdate();
  }

  private async setRunnerConsent(
    runner: RunnerRecord,
    value: FlowExecutionConsent
  ) {
    this.runnerConsentSaving = true;
    this.runnerConsentError = '';
    try {
      const updated = await updateRunnerConsent(runner.id, value);
      this.runners = this.runners.map((item) =>
        item.id === runner.id ? { ...item, ...updated } : item
      );
    } catch (error) {
      this.runnerConsentError =
        error instanceof Error ? error.message : String(error);
    } finally {
      this.runnerConsentSaving = false;
    }
  }

  /** Which runner a Cursor flow runs on, and whether it will start there. */
  private renderCursorRunnerPanel() {
    const choices = this.cursorRunnerChoices();
    if (choices.length === 0) {
      const blockers = hostExecRunnerBlockers(
        this.runners,
        HOST_EXEC_HARNESSES.cursor
      );
      return html`<sl-alert variant="primary" open data-cursor-runner="none">
        <sl-icon slot="icon" name="info-circle"></sl-icon>
        ${
          blockers.length > 0
            ? blockers.map(
                (blocker) =>
                  html`<div data-cursor-blocker=${blocker.reason}>
                    <strong>${blocker.runner.name}</strong>:
                    ${
                      blocker.reason === 'signed_out'
                        ? html`the Cursor CLI is signed out. Run
                            <code>cursor-agent login</code> on that machine.`
                        : blocker.reason === 'login_unknown'
                          ? 'the Cursor CLI login could not be verified. Run cursor-agent status on that machine, sign in if needed, then refresh the runner inventory.'
                          : blocker.reason === 'disabled'
                            ? 'Cursor is disabled on this runner. Enable it in the runner harness settings.'
                            : 'the Cursor CLI was found but the runner offers no Cursor profile yet. Update the Preloop CLI there and restart the runner.'
                    }
                  </div>`
              )
            : html`No runner you can use reports a signed-in Cursor CLI yet.
                Install the Cursor CLI on a machine that runs a Preloop runner
                and sign in with <code>cursor-agent login</code>; the runner
                reports it within a minute.`
        }
        <div><a href="/console/runners">Open Runners</a></div>
      </sl-alert>`;
    }
    const selected = selectedHostExecChoice(choices, this.flow.runner_pool);
    return html`<div data-cursor-runner="choices">
      ${
        choices.length > 1 || !selected
          ? html`<sl-select
              label="Cursor runner"
              data-cursor-runner-select
              placeholder="Choose the runner with your Cursor"
              .value=${selected?.token || ''}
              @sl-change=${(event: Event) => {
                const token = (event.target as HTMLSelectElement).value;
                const choice = choices.find((item) => item.token === token);
                if (choice) this.applyCursorRunner(choice);
              }}
            >
              ${choices.map(
                (choice) =>
                  html`<sl-option .value=${choice.token}
                    >${choice.runner.name}
                    (${choice.online ? 'online' : 'offline'})</sl-option
                  >`
              )}
            </sl-select>`
          : html`<p class="notifications-help" data-cursor-runner-selected>
              Runs on <strong>${selected.runner.name}</strong>
              (${selected.online ? 'online' : 'offline'}) with the Cursor login
              and files of that machine's runner user.
            </p>`
      }
      ${
        !selected
          ? html`<p class="notifications-help" data-cursor-runner-unset>
              This flow's runner selection has no runner with Cursor. Choose one
              above.
            </p>`
          : nothing
      }
      ${
        selected && !selected.online
          ? html`<p class="notifications-help" data-cursor-runner-offline>
              ${selected.runner.name} is offline. Reconnect this runner before
              starting a run here.
            </p>`
          : nothing
      }
      ${selected ? this.renderRunnerConsent(selected.runner) : nothing}
      <p class="notifications-help" data-cursor-metering>
        ${CURSOR_METERING_NOTE}
      </p>
    </div>`;
  }

  private renderRunnerConsent(runner: RunnerRecord) {
    const consent = runner.flow_execution_consent ?? 'ask_me';
    const owner =
      this.currentUserId != null &&
      runner.registered_by_user_id === this.currentUserId;
    const who = owner ? 'you get' : 'the runner owner gets';
    const summary =
      consent === 'never'
        ? `${runner.name} is set to never run flows, so this flow will not start there.`
        : consent === 'always'
          ? `Runs start on ${runner.name} without asking.`
          : `Each run waits for approval: ${who} an approval request before it starts on ${runner.name}.`;
    return html`<div data-cursor-consent=${consent}>
      ${
        consent === 'never'
          ? html`<sl-alert variant="warning" open>
              <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
              ${summary}
            </sl-alert>`
          : html`<p class="notifications-help">${summary}</p>`
      }
      <div class="notifications-help">${FLOW_CONSENT_LABEL}</div>
      <owner-consent-control
        label=${FLOW_CONSENT_LABEL}
        value=${consent}
        .options=${FLOW_CONSENT_OPTIONS}
        ?editable=${owner}
        ?saving=${this.runnerConsentSaving}
        ownerOnly=${owner ? '' : FLOW_CONSENT_OWNER_ONLY}
        error=${this.runnerConsentError}
        @consent-change=${(
          event: CustomEvent<{ value: FlowExecutionConsent }>
        ) => void this.setRunnerConsent(runner, event.detail.value)}
      ></owner-consent-control>
    </div>`;
  }

  /** Existing agent lists Agent Control agents only; say where Cursor went. */
  private renderPersistentHostExecNote() {
    const choices = this.cursorRunnerChoices();
    return html`<p class="notifications-help" data-persistent-cursor-note>
      Cursor is not listed here: Existing agent runs a flow on an agent
      connected through Agent Control, and Cursor runs through a runner on your
      machine instead.
      ${
        choices.length > 0
          ? html`<sl-button
              size="small"
              variant="text"
              data-use-cursor-runner
              @click=${() => {
                this.applyExecutionPath('ephemeral');
                this.selectAgentType('cursor');
              }}
              >Use Cursor on my runner</sl-button
            >`
          : html`To use it, sign in to the Cursor CLI on a machine with a
              <a href="/console/runners">runner</a>, then choose On-demand.`
      }
    </p>`;
  }

  private renderHostExecProfileField() {
    const kind = (this.flow.agent_type || '') as HostExecAgentType;
    const hostType =
      this.hostExecAgentType() ||
      (['codex', 'opencode', 'deepseek'].includes(kind) ? kind : null);
    if (!hostType) {
      return nothing;
    }
    const advertised = this.advertisedHostExecProfiles(
      HOST_EXEC_HARNESSES[hostType]
    );
    const login = HOST_EXEC_LABELS[hostType];
    return html`
      <sl-input
        label="Host execution profile"
        help-text="Named profile on a private runner. Runs as the runner user with its local ${login} login and filesystem access."
        placeholder=${advertised[0] || hostType}
        .value=${this.hostExecProfileName()}
        @sl-input=${this.handleHostExecProfileInput}
      ></sl-input>
    `;
  }

  private renderRunnerPoolField() {
    return html`
      <preloop-runner-pool-select
        label="Runner pool"
        .helpText=${'Where the next run executes. Leave the account default unless this flow needs a particular machine.'}
        context="flow"
        .value=${this.normalizedFlowRunnerPool()}
        .runners=${this.runners}
        .accountPool=${this.accountDefaultRunnerPool}
        .hostedMinutesLeft=${this.hostedMinutesLeft}
        @pool-change=${this.handleRunnerPoolChange}
      ></preloop-runner-pool-select>
    `;
  }

  /**
   * Applicability of the private custom image editor.
   *
   * A custom image only reaches a Docker container launch: hosted runs,
   * persistent agents, and native host-exec profiles ignore it. Auto is not
   * a promise of private execution because it falls back to hosted, so only
   * an explicit private runner or a private account default qualifies.
   */
  private customImageContext(): {
    visible: boolean;
    inherited: boolean;
    reason: string;
  } {
    if (this.flowExecutionPath === 'persistent') {
      return {
        visible: false,
        inherited: false,
        reason:
          'Persistent agents keep their own environment, so a container image does not apply.',
      };
    }
    if (this.isNativeHostExecFlow()) {
      return {
        visible: false,
        inherited: false,
        reason:
          'Host execution profiles run directly on the runner host, so a container image does not apply.',
      };
    }
    const flowPool = (this.flow.runner_pool || '').trim();
    const inherited = flowPool === '';
    const effective = inherited
      ? (this.accountDefaultRunnerPool || '').trim()
      : flowPool;
    const kind = runnerSelectionKind(effective);
    if (kind === 'private') {
      return { visible: true, inherited, reason: '' };
    }
    if (kind === 'hosted') {
      return {
        visible: false,
        inherited: false,
        reason: `${this.runLocation.installation ? 'Runs on this installation' : 'Preloop hosted runs'} use the harness default image. Select a private runner to set a custom image.`,
      };
    }
    const auto = resolveAccountPoolLabel(null);
    const place = this.runLocation.installation
      ? 'this installation'
      : 'Preloop hosted';
    return {
      visible: false,
      inherited: false,
      reason: inherited
        ? `The account default is ${auto}, which can fall back to ${place}. Select a private runner to set a custom image.`
        : `${auto} can fall back to ${place}. Select a private runner to set a custom image.`,
    };
  }

  /** True when the flow launches on the runner host instead of in a container. */
  private isNativeHostExecFlow(): boolean {
    return (
      this.hostExecAgentType() !== null &&
      (this.hostExecProfileName() !== '' ||
        this.harnessRoutingConfig().harness ===
          HOST_EXEC_HARNESSES[this.hostExecAgentType() as HostExecAgentType])
    );
  }

  /** First nonblank saved image, matching the runner's image precedence. */
  private savedCustomImage(): string {
    const config = this.parseAgentConfig(this.flow.agent_config);
    for (const key of ['image', 'docker_image'] as const) {
      const value = config[key];
      if (typeof value === 'string' && value.trim() !== '') {
        return value.trim();
      }
    }
    return '';
  }

  private get customImageValue(): string {
    return this._customImageValue !== undefined
      ? this._customImageValue
      : this.savedCustomImage();
  }

  private handleCustomImageInput = (event: Event) => {
    this._customImageValue = (event.target as HTMLInputElement).value;
    this.requestUpdate();
  };

  /**
   * Round-trip the custom image keys only while the editor is applicable and
   * visible. A hidden editor (persistent, native, hosted, or Auto runner)
   * leaves whatever the API stored untouched instead of silently clearing an
   * override the form cannot show.
   */
  private applyCustomImageOverride(config: Record<string, unknown>) {
    if (!this.customImageContext().visible) {
      return;
    }
    const value = this.customImageValue.trim();
    if (value !== '') {
      config.image = value;
      delete config.docker_image;
    } else {
      delete config.image;
      delete config.docker_image;
    }
  }

  private renderCustomImageField() {
    const context = this.customImageContext();
    if (!context.visible) {
      const saved = this.savedCustomImage();
      return html`
        <p class="custom-image-help" data-custom-image-unavailable>
          ${context.reason}${saved !== '' ? ` Saved image ${saved} is kept.` : ''}
        </p>
      `;
    }
    const inheritedHelp = context.inherited
      ? ` Account default: ${resolveAccountPoolLabel(this.accountDefaultRunnerPool, this.runners)}.`
      : '';
    return html`
      <sl-input
        label="Custom container image"
        placeholder="registry.example.com/team/image:tag"
        help-text=${`Runs this flow in a specific image on the private runner.${inheritedHelp} Leave blank to use the harness default.`}
        .value=${this.customImageValue}
        @sl-input=${this.handleCustomImageInput}
      ></sl-input>
    `;
  }

  private async handleCancel() {
    if (!(await this.confirmLeave())) return;
    this.dispatchEvent(
      new CustomEvent('flow-cancel', {
        bubbles: true,
        composed: true,
      })
    );
  }

  private closeAddTrackerDialog() {
    this.isAddingTracker = false;
  }

  private openAddTrackerDialog() {
    this.isAddingTracker = true;
  }

  private async handleTrackerAdded(event: CustomEvent) {
    if (!event.detail?.hasWarnings) {
      this.isAddingTracker = false;
    }
    this.trackers = await getTrackers().catch(() => []);

    if (
      this.triggerType === 'tracker' &&
      this.trackers.length > 0 &&
      !this.keepTracker
    ) {
      const newestTracker = this.trackers[this.trackers.length - 1];
      await this.handleTrackerChange({ target: { value: newestTracker.id } });
    }
    this.requestUpdate();
  }

  private openAddAIModelDialog() {
    this.isAddingAIModel = true;
  }

  private closeAIModelDialog() {
    this.isAddingAIModel = false;
  }

  private async handleAIModelCreated(event: CustomEvent) {
    const newModel = event.detail.model;
    this.isAddingAIModel = false;
    if (this.creation)
      void this.renderRoot
        .querySelector<FlowChoiceList>('flow-choice-list[kind=model]')
        ?.load();
    else this.models = await getAIModels().catch(() => []);
    if (newModel && newModel.id) {
      this.flow.ai_model_id = newModel.id;
    }
    this.requestUpdate();
  }

  private mapPresetTools(
    tools: unknown
  ): Array<{ server_name: string; tool_name: string }> {
    if (!Array.isArray(tools)) {
      return [];
    }
    return tools.map((tool) => {
      if (tool && typeof tool === 'object') {
        const rec = tool as {
          name?: string;
          tool_name?: string;
          server_name?: string;
        };
        return {
          ...(this.creation && 'server_id' in rec
            ? { server_id: rec.server_id }
            : {}),
          server_name: rec.server_name || 'preloop-mcp',
          tool_name: rec.tool_name || rec.name || '',
        };
      }
      return { server_name: 'preloop-mcp', tool_name: String(tool) };
    });
  }

  /** Keep only editable webhook settings; secrets belong to the server. */
  private supportedWebhookConfig(
    config: unknown
  ): Record<string, unknown> | null | undefined {
    if (config === null || config === undefined) return config;
    if (typeof config !== 'object' || Array.isArray(config)) return undefined;
    const source = config as Record<string, unknown>;
    const supported: Record<string, unknown> = {};
    for (const key of [
      'supersede_on_update',
      'dedupe_path',
      'azure_review_label',
      'azure_review_comment_enabled',
      // Signature and mapping keys are configured through the API (#1415).
      // Carry them through a console save, which replaces the object whole.
      // signing_secret is never sent: the server keeps it when omitted.
      'signature_header',
      'signature_algorithm',
      'signature_scheme',
      'replay_window_seconds',
      'delivery_id_path',
      'inputs',
      'pass_payload',
    ]) {
      if (key in source) supported[key] = source[key];
    }
    return supported;
  }

  private capturePresetSnapshot() {
    this.presetSnapshot = {
      prompt_template: this.flow.prompt_template || '',
      tools: JSON.stringify(this.flow.allowed_mcp_tools || []),
      trigger: JSON.stringify(this.flow.trigger_event_types || []),
      callable_flows: callableFlowsFingerprint(this.callableFlows),
    };
  }

  private hasPresetEdits(): boolean {
    if (this.hasGitLabProjects) return true;
    if (!this.presetSnapshot) {
      return false;
    }
    return (
      (this.flow.prompt_template || '') !==
        this.presetSnapshot.prompt_template ||
      JSON.stringify(this.flow.allowed_mcp_tools || []) !==
        this.presetSnapshot.tools ||
      JSON.stringify(this.flow.trigger_event_types || []) !==
        this.presetSnapshot.trigger ||
      (this.delegationToolEnabled && this.hasCallableFlowEdits())
    );
  }

  /**
   * True when the allowlist differs from the one this form was opened with.
   *
   * Selecting a flow, clearing one and editing a ceiling all count, which is
   * what keeps the field inside the form's existing dirty tracking and out of
   * the payload when nothing about it changed.
   */
  /**
   * The Pre-check section (#2541), under the trigger it gates. Collapsed
   * and stating "Off" for a flow without one; open when one is stored, so
   * an operator sees the gate before wondering why a tick did not run.
   *
   * Offered on schedule flows, which is where a pre-check earns its keep
   * (the spec's console section). A pre-check already stored on another
   * trigger (`applies_to: [event]`, saved through the API or CLI) is still
   * shown, so it can be read and removed here.
   */
  private renderPrecheckSection() {
    const precheck = this.flow.precheck as FlowPrecheck | null | undefined;
    if (this.triggerType !== 'schedule' && !precheck) return nothing;
    const count = precheck?.checks?.length || 0;
    const summary = precheck
      ? `Pre-check: ${count} ${count === 1 ? 'check' : 'checks'}, run when ${precheck.run_if === 'all' ? 'every check' : 'any check'} matches`
      : 'Pre-check: off';
    return html`<sl-details
      data-precheck
      summary=${summary}
      .open=${Boolean(this.flow.id && precheck)}
    >
      <flow-precheck-editor
        flow-id=${this.flow.id || ''}
        .value=${precheck ?? null}
        @precheck-change=${(
          event: CustomEvent<{ value: FlowPrecheck | null }>
        ) => {
          this.precheckTouched = true;
          this.flow = { ...this.flow, precheck: event.detail.value };
        }}
      ></flow-precheck-editor>
    </sl-details>`;
  }

  private hasCallableFlowEdits(): boolean {
    if (!this.presetSnapshot) return false;
    return (
      callableFlowsFingerprint(this.callableFlows) !==
      this.presetSnapshot.callable_flows
    );
  }

  private handlePickerSelect(event: CustomEvent<{ presetId: string }>) {
    this.requestPreset(event.detail?.presetId);
  }

  private async retryPreset(): Promise<void> {
    const id = this.failedPreset;
    if (this.catalogFailed || !this.presets.some((row) => row.id === id)) {
      await this.loadCatalog();
    }
    if (!this.catalogFailed && id && id === this.failedPreset)
      this.requestPreset(id);
  }

  private requestPreset(presetId: string): void {
    if (!presetId) {
      return;
    }
    if (presetId === this.pickerSelectedId) {
      this.presetGeneration++;
      this.loadingPreset = false;
      this.failedPreset = '';
      this.pickerCollapsed = true;
      return;
    }
    if (this.hasPresetEdits()) {
      this.presetGeneration++;
      this.loadingPreset = false;
      this.pendingPresetId = presetId;
      this.replaceEditsOpen = true;
      return;
    }
    void this.applyPresetSelection(presetId);
  }

  private handlePickerChangeRequest() {
    this.pickerCollapsed = false;
  }

  private keepEditing() {
    this.replaceEditsOpen = false;
    this.pendingPresetId = null;
  }

  private confirmSwitchPreset() {
    const presetId = this.pendingPresetId;
    this.replaceEditsOpen = false;
    this.pendingPresetId = null;
    if (presetId) {
      void this.applyPresetSelection(presetId);
    }
  }

  private applyExecutionPath(path: 'ephemeral' | 'persistent') {
    this.flowExecutionPath = path;
    if (path !== 'persistent') {
      this.persistentPresetNotice = '';
    } else {
      if (!this.targetAgentId && this.longRunningAgents.length > 0) {
        const enabledAgents = this.persistentControlAgents();
        const onlineAgents = enabledAgents.filter(
          (agent) => getAgentControlState(agent).online
        );
        const pick = onlineAgents[0] || enabledAgents[0];
        if (pick) {
          this.targetAgentId = pick.id;
        }
      }
      this.updateModelSelectionForAgent();
      this.clearUnsupportedPersistentPreset();
    }
    this.requestUpdate();
  }

  private clearUnsupportedPersistentPreset() {
    if (!this.pickerSelectedId || this.pickerSelectedId === BLANK_PRESET_ID) {
      this.persistentPresetNotice = '';
      return;
    }
    const preset = this.presets.find(
      (item) => item.id === this.pickerSelectedId
    );
    if (!preset || preset.supports_persistent === true) {
      this.persistentPresetNotice = '';
      return;
    }
    this.pickerSelectedId = '';
    this.sourcePresetId = null;
    this.persistentPresetNotice =
      'This preset does not support persistent execution. It expects an ephemeral checkout. Pick another preset.';
  }

  private async applyPresetSelection(presetId: string) {
    const generation = ++this.presetGeneration;
    this.failedPreset = '';
    this.loadingPreset = false;
    if (presetId === BLANK_PRESET_ID) {
      this.selectBlankFlow();
      await this.syncTriggerStateFromFlow();
    } else {
      const summary = this.presets.find((item) => item.id === presetId);
      if (!summary) {
        this.failedPreset = presetId;
        return;
      }
      const before = this.formFingerprint();
      this.loadingPreset = true;
      try {
        // A legacy server returns full rows, including prompt_template.
        const preset =
          'prompt_template' in summary
            ? summary
            : await getFlowPreset(presetId);
        if (generation !== this.presetGeneration) return;
        if (before !== this.formFingerprint()) {
          this.pendingPresetId = presetId;
          this.replaceEditsOpen = true;
          return;
        }
        await this.selectPreset(preset);
      } catch {
        if (generation === this.presetGeneration) this.failedPreset = presetId;
        return;
      } finally {
        if (generation === this.presetGeneration) this.loadingPreset = false;
      }
    }
    await this.updateComplete;
    if (generation !== this.presetGeneration) return;
    this.markSaved();
    this.pickerSelectedId = presetId;
    this.pickerCollapsed = true;
  }

  private selectBlankFlow() {
    this.resetProjectFilter();
    this.sourcePresetId = null;
    this._customImageValue = undefined;
    this.flow = {
      allowed_mcp_servers: ['preloop-mcp'],
      allowed_mcp_tools: [],
      git_clone_config: { enabled: false },
      notifications: defaultFlowNotifications(),
      is_enabled: !this.creation,
      ...(this.creation
        ? {
            trigger_event_source: 'manual',
            trigger_event_types: [],
            agent_type: 'codex',
          }
        : {}),
    };
    this.triggerType = this.creation ? 'manual' : 'webhook';
    this.routingRules = [];
    this.labelRules = [];
    this.capturePresetSnapshot();
  }

  private resetProjectFilter(): void {
    this.gitLabDraft = undefined;
    this.originalFilters = undefined;
    this.removedProjectFilter = false;
  }

  private async selectPreset(preset: any) {
    this._customImageValue = undefined;
    this.resetProjectFilter();
    const servers = Array.isArray(preset.allowed_mcp_servers)
      ? [...preset.allowed_mcp_servers]
      : [];
    if (!servers.includes('preloop-mcp')) {
      servers.push('preloop-mcp');
    }

    const triggerEventTypes = Array.isArray(preset.trigger_event_types)
      ? [...preset.trigger_event_types]
      : undefined;
    const scheduled =
      preset.trigger_event_source === 'schedule' ||
      Boolean(preset.schedule_config) ||
      triggerEventTypes?.includes('schedule');
    const webhook =
      preset.trigger_event_source === 'webhook' ||
      !triggerEventTypes?.some((type) => type !== 'webhook');
    const chained = preset.trigger_event_source === CHAIN_TRIGGER_SOURCE;
    this.triggerType = chained
      ? 'flow'
      : scheduled
        ? 'schedule'
        : webhook
          ? 'webhook'
          : 'tracker';
    this.flow = {
      name: preset.name,
      description: preset.description,
      icon: preset.icon,
      prompt_template: preset.prompt_template,
      trigger_event_types: triggerEventTypes,
      trigger_event_source: chained
        ? CHAIN_TRIGGER_SOURCE
        : scheduled
          ? 'schedule'
          : undefined,
      schedule_config: scheduled
        ? structuredClone(preset.schedule_config ?? defaultScheduleConfig())
        : undefined,
      trigger_config: preset.trigger_config ?? undefined,
      webhook_config: this.supportedWebhookConfig(preset.webhook_config),
      allowed_mcp_servers: servers,
      allowed_mcp_tools: this.mapPresetTools(preset.allowed_mcp_tools),
      agent_type: preset.agent_type,
      agent_config: preset.agent_config,
      git_clone_config: preset.git_clone_config,
      timeout_seconds: preset.timeout_seconds,
      max_iterations: preset.max_iterations,
      max_total_tokens: preset.max_total_tokens,
      max_budget: preset.max_budget,
      custom_commands: preset.custom_commands,
      is_enabled: false,
    };
    if (this.creation) {
      delete this.flow.custom_commands;
      for (const field of [
        'runner_pool',
        'result_schema',
        'validate_result',
        'notifications',
        'review_instructions',
        'callable_flows',
        'approval_window_seconds',
        'precheck',
        'ai_model_id',
        'chat_alias',
      ]) {
        if (preset[field] != null)
          this.flow[field] = structuredClone(preset[field]);
      }
      this.flow.is_enabled = preset.is_enabled === true;
      this.chatSelected = Boolean(preset.chat_alias);
      if (['manual', 'chat'].includes(preset.trigger_event_source)) {
        this.triggerType = preset.trigger_event_source;
        this.flow.trigger_event_source = this.triggerType;
        if (this.triggerType === 'chat')
          this.flow.chat_alias ||=
            preset.slug === 'ask-agent' ? 'agent' : 'preloop';
      } else if (this.triggerType === 'webhook')
        this.flow.trigger_event_source = 'webhook';
      if (preset.agent_config?.execution_path === 'persistent')
        this.flowExecutionPath = 'persistent';
    }
    this.syncRoutingRulesFromConfig(preset.agent_config);
    this.syncLabelRulesFromConfig(preset.agent_config);
    this.sourcePresetId = preset.id;
    const generation = this.presetGeneration;
    if (!this.creation) await this._autoPopulatePresetFields();
    if (generation !== this.presetGeneration || !this.isConnected) return;
    await this.syncTriggerStateFromFlow();
    await this.updateComplete;
    this.capturePresetSnapshot();
    this.markSaved();
  }

  private async _autoPopulatePresetFields() {
    // Numeric IDs are local to a GitLab instance. A limited preset needs an
    // explicit connection instead of whichever tracker was added last.
    if (
      this.triggerType === 'tracker' &&
      this.trackers.length > 0 &&
      !this.hasGitLabProjects &&
      !this.flow.trigger_event_source
    ) {
      const events = this.flow.trigger_event_types ?? [];
      const tracker = [...this.trackers].reverse().find((candidate) => {
        if (this.newEditor) return true;
        const supported = new Set(
          getTrackerEventOptions(candidate.tracker_type).map(
            (event) => event.value
          )
        );
        return events.every((event: string) => supported.has(event));
      });
      if (tracker) {
        this.flow.trigger_event_source = tracker.id;

        const generation = this.presetGeneration;
        await this.loadOrganizations(tracker.id);
        if (generation !== this.presetGeneration || !this.isConnected) return;
        if (this.flow.trigger_event_source !== tracker.id) return;
        const org = this.organizations[0];
        if (org && !this.flow.trigger_organization_id) {
          this.flow.trigger_organization_id = org.id;
          await this.loadProjects(org.id);
          if (generation !== this.presetGeneration || !this.isConnected) return;
          if (
            this.projects.length &&
            this.flow.trigger_organization_id === org.id
          ) {
            this.flow.trigger_project_ids = this.projects.map(
              (project) => project.id
            );
          }
        }
      }
    }

    if (!this.flow.ai_model_id && !this.hostExecAgentType()) {
      let selectableModels = this.models.filter(
        (m) => !m.is_shared && m.model_kind !== 'stt' && m.model_kind !== 'tts'
      );
      if (this.flowExecutionPath === 'persistent' && this.targetAgentId) {
        const agent = this.longRunningAgents.find(
          (a) => a.id === this.targetAgentId
        );
        if (agent) {
          const configuredModelIds =
            agent.configured_models?.map((m: any) => m.ai_model_id) || [];
          selectableModels = selectableModels.filter((m) =>
            configuredModelIds.includes(m.id)
          );
        }
      }
      if (selectableModels.length > 0) {
        this.flow.ai_model_id =
          selectableModels[selectableModels.length - 1].id;
      }
    }

    this.requestUpdate();
  }

  private renderSharedModelBindingNotice() {
    const sharedIds = new Set(
      this.models.filter((model) => model.is_shared).map((model) => model.id)
    );
    const boundIds = [
      this.flow.ai_model_id,
      ...this.routingRules.map((rule) => rule.ai_model_id),
      ...this.labelRules.map((rule) => rule.ai_model_id),
    ];
    if (!boundIds.some((id) => sharedIds.has(id))) return nothing;
    return html`<sl-alert variant="warning" open data-shared-binding-warning>
      Replace shared models with account or built-in models, or remove their
      bindings before saving or running this flow.
      <sl-button
        size="small"
        data-clear-shared-bindings
        @click=${() => {
          if (sharedIds.has(this.flow.ai_model_id))
            this.flow.ai_model_id = null;
          this.routingRules = this.routingRules.filter(
            (rule) => !sharedIds.has(rule.ai_model_id)
          );
          this.labelRules = this.labelRules.filter(
            (rule) => !sharedIds.has(rule.ai_model_id)
          );
          this.requestUpdate();
        }}
        >Remove shared model bindings</sl-button
      >
    </sl-alert>`;
  }

  /**
   * The "Flow result" trigger (#1417): which flow, which outcomes, and an
   * optional condition on one field of its result.
   */
  private renderChainTrigger() {
    const byName = this.chainUpstreamByName;
    const candidates = this.chainUpstreamCandidates;
    const schema = this.chainUpstreamSchema();
    const conditionDisabled = schema === false;
    const upstreamError = this.chainFieldError('upstream');
    const statusError = this.chainFieldError('on_status');
    const matchError = this.chainFieldError('match');
    const storedMissing =
      this.chainUpstreamId &&
      !candidates.some(
        (candidate: any) => candidate.id === this.chainUpstreamId
      );
    const selectedName =
      candidates.find((candidate: any) => candidate.id === this.chainUpstreamId)
        ?.name || '';
    const schemaHelp =
      schema === true
        ? 'This flow enforces a result schema, so its result fields can be compared below.'
        : schema === false
          ? 'This flow has no enforced result schema (a schema with Validate result on), so the result condition is not available.'
          : schema === 'loading'
            ? 'Checking whether this flow has a result schema...'
            : this.chainUpstreamId || this.chainUpstreamName.trim()
              ? 'Whether this flow has a result schema is checked when you save.'
              : 'Choose the flow whose finished runs start this one.';

    return html`
      <div class="chain-trigger" data-chain-trigger>
        <p class="chain-trigger-intro">
          This flow starts each time the upstream flow finishes with a chosen
          result. Its own pre-check does not run on a chained start; the result
          condition below is the gate.
        </p>
        ${
          this.creation && this.can('view_flows')
            ? html` <flow-choice-list
                kind="flow"
                .selected=${[this.chainUpstreamId]}
                @choice=${(event: CustomEvent<FlowChoice>) =>
                  this.setChainField(() => {
                    this.accountFlows = [event.detail];
                    this.chainUpstreamId = event.detail.id;
                    this.chainUpstreamName = '';
                  })}
              ></flow-choice-list>`
            : nothing
        }
        ${
          byName
            ? html`<sl-input
                label="Upstream flow"
                data-field="upstream_flow"
                required
                placeholder="Flow name"
                class=${upstreamError ? 'field-invalid' : ''}
                help-text=${this.creation ? 'Select a flow above or enter its exact name.' : "The account's flow list is incomplete, so type the flow's name."}
                .value=${this.chainUpstreamName || selectedName || this.chainUpstreamId}
                @sl-input=${(e: Event) =>
                  this.setChainField(() => {
                    this.chainUpstreamName = (
                      e.target as HTMLInputElement
                    ).value;
                    this.chainUpstreamId = '';
                  })}
              ></sl-input>`
            : html`<sl-select
                label="Upstream flow"
                data-field="upstream_flow"
                required
                placeholder="Select a flow"
                class=${upstreamError ? 'field-invalid' : ''}
                .value=${this.chainUpstreamId}
                @sl-change=${(e: Event) =>
                  this.setChainField(() => {
                    this.chainUpstreamId = (
                      e.target as HTMLSelectElement
                    ).value;
                    this.chainUpstreamName = '';
                  })}
              >
                ${candidates.map(
                  (candidate: any) =>
                    html`<sl-option .value=${candidate.id}
                      >${candidate.name.trim()}</sl-option
                    >`
                )}
                ${
                  storedMissing
                    ? html`<sl-option .value=${this.chainUpstreamId}
                        >Flow not in this account
                        (${this.chainUpstreamId})</sl-option
                      >`
                    : nothing
                }
              </sl-select>`
        }
        <p class="chain-trigger-help" data-upstream-schema-help>
          ${schemaHelp}
        </p>
        ${
          upstreamError
            ? html`<p class="chain-trigger-error" data-chain-error="upstream">
                ${upstreamError}
              </p>`
            : nothing
        }

        <div
          class="chain-trigger-statuses"
          data-field="on_status"
          role="group"
          aria-labelledby="chain-on-status-label"
          tabindex="-1"
        >
          <span id="chain-on-status-label" class="chain-trigger-label"
            >Run when it</span
          >
          ${CHAIN_STATUSES.map(
            (status) =>
              html`<sl-checkbox
                data-chain-status=${status.value}
                .checked=${this.chainOnStatus.includes(status.value)}
                @sl-change=${(e: any) =>
                  this.setChainField(() => {
                    const others = this.chainOnStatus.filter(
                      (value) => value !== status.value
                    );
                    this.chainOnStatus = e.target.checked
                      ? CHAIN_STATUSES.map((s) => s.value).filter(
                          (value) =>
                            value === status.value || others.includes(value)
                        )
                      : others;
                  })}
                >${status.label}</sl-checkbox
              >`
          )}
        </div>
        ${
          statusError
            ? html`<p class="chain-trigger-error" data-chain-error="on_status">
                ${statusError}
              </p>`
            : nothing
        }

        <fieldset
          class="chain-trigger-match"
          data-chain-match
          ?disabled=${conditionDisabled}
        >
          <legend class="chain-trigger-label">
            Only when a result field matches (optional)
          </legend>
          <div class="chain-trigger-match-row">
            <sl-input
              data-field="match_path"
              label="Result field"
              placeholder="verdict"
              ?disabled=${conditionDisabled}
              .value=${this.chainMatchPath}
              @sl-input=${(e: Event) =>
                this.setChainField(() => {
                  this.chainMatchPath = (e.target as HTMLInputElement).value;
                })}
            ></sl-input>
            <sl-select
              data-field="match_op"
              label="Comparison"
              ?disabled=${conditionDisabled}
              .value=${this.chainMatchOp}
              @sl-change=${(e: Event) =>
                this.setChainField(() => {
                  this.chainMatchOp = (e.target as HTMLSelectElement)
                    .value as FlowExecutionMatchOp;
                })}
            >
              ${CHAIN_MATCH_OPS.map(
                (op) =>
                  html`<sl-option .value=${op.value}>${op.label}</sl-option>`
              )}
            </sl-select>
            <sl-input
              data-field="match_value"
              label="Value"
              class=${matchError ? 'field-invalid' : ''}
              placeholder=${
                this.chainMatchOp === 'in'
                  ? 'approve, merge'
                  : isOrderingOp(this.chainMatchOp)
                    ? '0.8'
                    : 'approve'
              }
              ?disabled=${conditionDisabled}
              .value=${this.chainMatchValue}
              @sl-input=${(e: Event) =>
                this.setChainField(() => {
                  this.chainMatchValue = (e.target as HTMLInputElement).value;
                })}
            ></sl-input>
          </div>
          <p class="chain-trigger-help" data-chain-match-help>
            ${
              conditionDisabled
                ? 'Unavailable: the upstream flow has no enforced result schema. Add a result schema with Validate result on to that flow to compare its fields. A condition entered earlier is not saved.'
                : this.chainMatchOp === 'in'
                  ? 'Separate values with commas. true, false and numbers are read as such.'
                  : isOrderingOp(this.chainMatchOp)
                    ? 'This comparison needs a number.'
                    : 'true, false and numbers are read as such; anything else is text. Leave Result field blank to start on every matching run.'
            }
          </p>
          ${
            matchError
              ? html`<p class="chain-trigger-error" data-chain-error="match">
                  ${matchError}
                </p>`
              : nothing
          }
        </fieldset>
      </div>
    `;
  }

  /** One picker row: the flow, and its two ceilings once it is selected. */
  private renderCallableFlowRow(
    name: string,
    options: { isSelf?: boolean; unknown?: boolean; rejected?: string | null }
  ) {
    const entry = findCallableEntry(this.callableFlows, name);
    const selected = Boolean(entry);
    const isRejected =
      Boolean(options.rejected) &&
      (options.rejected || '').trim().toLowerCase() ===
        name.trim().toLowerCase();
    return html`
      <div
        class="callable-flow-row ${isRejected ? 'rejected' : ''}"
        data-callable-flow=${name}
      >
        <sl-checkbox
          .checked=${selected}
          data-callable-flow-toggle=${name}
          @sl-change=${(e: any) =>
            this.handleCallableFlowToggle(name, e.target.checked)}
        >
          ${name}
          ${
            options.isSelf
              ? html`<sl-badge variant="warning" size="small"
                  >this flow</sl-badge
                >`
              : nothing
          }
          ${
            options.unknown
              ? html`<sl-badge variant="danger" size="small"
                  >not in this account</sl-badge
                >`
              : nothing
          }
        </sl-checkbox>
        ${
          selected
            ? html`
                <div class="callable-flow-ceilings">
                  <sl-input
                    type="number"
                    min="1"
                    step="1"
                    label="Maximum children"
                    placeholder="No limit"
                    data-callable-max-children=${name}
                    .value=${ceilingValue(entry?.max_children)}
                    @sl-input=${(e: any) =>
                      this.handleCallableCeilingChange(
                        name,
                        'max_children',
                        e.target.value
                      )}
                  ></sl-input>
                  <sl-input
                    type="number"
                    min="0"
                    step="0.01"
                    label="Maximum USD per child"
                    placeholder="No limit"
                    data-callable-max-usd=${name}
                    .value=${ceilingValue(entry?.max_usd_per_child)}
                    @sl-input=${(e: any) =>
                      this.handleCallableCeilingChange(
                        name,
                        'max_usd_per_child',
                        e.target.value
                      )}
                  ></sl-input>
                </div>
              `
            : nothing
        }
        ${
          isRejected
            ? html`<p class="callable-flow-note">
                The server refused this entry: ${this.formError}
              </p>`
            : nothing
        }
      </div>
    `;
  }

  /**
   * The delegation allowlist section: the flows this flow may call.
   *
   * Rendered only while the delegation tool is enabled. Entries are stored by
   * name, which is how the API resolves a reference inside the account, so an
   * entry naming a flow this account no longer has still gets a row: it can
   * be cleared here instead of sitting invisible in the saved list.
   */
  private renderCallableFlows() {
    const selfName = (this.flow?.name || '').trim();
    const selfKey = selfName.toLowerCase();
    const others = uniqueFlowsById(
      this.creation ? [] : this.accountFlows
    ).filter((candidate: any) => {
      const name =
        typeof candidate?.name === 'string' ? candidate.name.trim() : '';
      if (!name) return false;
      if (candidate.is_preset === true) return false;
      if (this.flow?.id && candidate.id === this.flow.id) return false;
      return name.toLowerCase() !== selfKey;
    });
    const known = new Set(
      others.map((candidate: any) => candidate.name.trim().toLowerCase())
    );
    const orphans = this.callableFlows.filter((entry) => {
      const key = entry.flow.trim().toLowerCase();
      return !known.has(key) && key !== selfKey;
    });
    const rejected = callableFlowsErrorEntry(this.formError);

    return html`
      <div
        class="callable-flows"
        data-callable-flows
        role="group"
        aria-labelledby="callable-flows-heading"
        tabindex="-1"
      >
        <h5 id="callable-flows-heading">Flows this flow may call</h5>
        <p class="callable-flows-help">
          Delegation is refused unless the flow is listed here. Leave a ceiling
          blank for no limit; the server is the authority on both.
        </p>
        ${
          this.accountFlowsLoadError
            ? html`<p
                class="callable-flows-help"
                data-callable-flows-load-error
              >
                The account's flows could not be loaded. Saved entries stay
                listed; they are not marked as missing.
              </p>`
            : nothing
        }
        ${
          !this.creation &&
          !this.accountFlowsLoadError &&
          !this.accountFlowsComplete
            ? html`<p
                class="callable-flows-help"
                data-callable-flows-incomplete
              >
                This list may be incomplete. An entry is marked missing only
                when the full account list has loaded.
              </p>`
            : nothing
        }
        ${
          this.creation
            ? this.can('view_flows')
              ? html` <flow-choice-list
                  kind="flow"
                  .selected=${this.callableFlows.map((entry) => entry.flow)}
                  @choice=${(event: CustomEvent<FlowChoice>) => {
                    const name = event.detail.name.trim();
                    if (name.toLowerCase() !== selfKey)
                      this.handleCallableFlowToggle(
                        name,
                        !findCallableEntry(this.callableFlows, name)
                      );
                  }}
                ></flow-choice-list>`
              : nothing
            : others.length > 0
              ? others.map((candidate: any) =>
                  this.renderCallableFlowRow(candidate.name.trim(), {
                    rejected,
                  })
                )
              : this.accountFlowsLoadError
                ? nothing
                : html`<p
                    class="callable-flows-empty"
                    data-callable-flows-empty
                  >
                    This account has no other flows yet, so there is nothing for
                    this flow to call. Create a second flow and it appears here.
                  </p>`
        }
        ${orphans.map((entry) =>
          this.renderCallableFlowRow(entry.flow, {
            unknown: this.accountFlowsComplete && !this.accountFlowsLoadError,
            rejected,
          })
        )}
        ${
          selfName
            ? this.renderCallableFlowRow(selfName, { isSelf: true, rejected })
            : nothing
        }
      </div>
    `;
  }

  /**
   * The host's own name for a change request, used in filter copy.
   *
   * GitLab calls it a merge request; GitHub and Bitbucket call it a pull
   * request. Unknown hosts fall back to the neutral "pull request".
   */
  private changeRequestNoun(trackerType?: string): string {
    return trackerType === 'gitlab' ? 'merge request' : 'pull request';
  }

  private get gitLabTracker(): boolean {
    const tracker = this.trackers.find(
      (t) => t.id === this.flow.trigger_event_source
    );
    return (
      tracker?.tracker_type?.toLowerCase() === 'gitlab' &&
      tracker.is_active !== false &&
      tracker.is_valid !== false
    );
  }

  private gitLabFilterError(
    saved = gitLabProjectIds(this.flow.trigger_config)
  ): string | null {
    if (!this.gitLabTracker) {
      if (this.gitLabDraft !== undefined || (!this.flow.id && saved !== ''))
        return PROJECT_TRACKER_ERROR;
      return null;
    }
    if (saved === null || this.invalidProjectIds !== undefined)
      return PROJECT_ID_ERROR;
    if (!this.flow.id && gitLabProjectConflict(this.draftFlow.trigger_config))
      return PROJECT_CONFLICT_ERROR;
    return null;
  }

  private changeGitLabProjects(text: string): void {
    this.gitLabDraft = text;
    const ids = parseGitLabProjectIds(text);
    if (ids === null) return;
    const config = { ...this.flow.trigger_config };
    if (ids === undefined) delete config.gitlab_project_id;
    else {
      config.gitlab_project_id = ids;
      this.removedProjectFilter = false;
    }
    if (Object.keys(config).length) this.flow.trigger_config = config;
    else if (!this.flow.id) delete this.flow.trigger_config;
    else this.flow.trigger_config = null;
    if (
      this.formError === PROJECT_ID_ERROR ||
      this.formError === PROJECT_CONFLICT_ERROR
    )
      this.formError = null;
  }

  /** Matching requires #3303 on the serving build. There is no per-filter feature flag. */
  /**
   * A Jira project has no code repository. A flow that clones without naming
   * one works on the repository bound to the project, so ask for it here.
   */
  private renderJiraRepositories(): TemplateResult | typeof nothing {
    const tracker = this.trackers.find(
      (row) => row.id === this.flow.trigger_event_source
    );
    const clone = this.flow.git_clone_config;
    const projects: string[] = this.flow.trigger_project_ids || [];
    if (
      tracker?.tracker_type?.toLowerCase() !== 'jira' ||
      !clone?.enabled ||
      clone.repositories?.length ||
      clone.repository_bindings?.length ||
      !projects.length ||
      !canBindRepository()
    )
      return nothing;
    return html`<section data-jira-repositories>
      <h4>Code repository</h4>
      <p class="checkbox-help" style="margin-left: 0">
        This flow works on the repository bound to each Jira project. Saving a
        choice changes it for every flow on that project.
      </p>
      ${projects.map((id) => html`<jira-repository-binding project-id=${id}></jira-repository-binding>`)}
    </section>`;
  }

  private renderGitLabProjects(): TemplateResult | typeof nothing {
    const saved = gitLabProjectIds(this.flow.trigger_config);
    const conflict = gitLabProjectConflict(this.draftFlow.trigger_config);
    if (!this.gitLabTracker) {
      if (saved === '' && this.gitLabDraft === undefined) return nothing;
      const value = this.gitLabDraft ?? conflict ?? saved ?? 'Invalid filter';
      return html`<p class="gitlab-projects" role="status">
        GitLab project IDs · ${value || 'Pending removal'}.
        ${this.gitLabFilterError(saved) ?? 'The GitLab tracker is unavailable. The filter will stay in place unless you change the trigger source.'}
      </p>`;
    }
    const error = this.gitLabFilterError(saved);
    return html`<sl-textarea
      class="gitlab-projects"
      data-field="gitlab_project_id"
      label="GitLab project IDs (optional)"
      rows="1"
      resize="vertical"
      spellcheck="false"
      aria-invalid=${error ? 'true' : 'false'}
      placeholder="123, 456"
      .value=${this.gitLabDraft ?? saved ?? 'Invalid saved filter'}
      @sl-input=${(event: Event) => this.changeGitLabProjects((event.target as SlTextarea).value)}
    >
      <span slot="help-text">
        ${conflict ? html`<span role="alert">${conflict}. ${PROJECT_CONFLICT_ERROR}</span>` : nothing}
        ${error && error !== PROJECT_CONFLICT_ERROR ? html`<span role="alert">${error}</span>` : nothing}
        Copy numeric IDs from GitLab and separate them with commas. Preloop
        UUIDs belong in the project selection. On supported servers, only events
        from these projects match. Direct runs are unchanged.
      </span>
    </sl-textarea>`;
  }

  private filterLabels(value: unknown): string {
    if (Array.isArray(value)) return value.join(', ');
    return (this.newEditor || this.gitLabTracker) && typeof value === 'string'
      ? value
      : '';
  }

  private renderEventFilters() {
    const tracker = this.trackers.find(
      (t: any) => t.id === this.flow.trigger_event_source
    );
    if (!tracker) return nothing;

    // Check if any filters are defined. trigger_config stays absent until a
    // filter is actually set: the input handlers below create it lazily, so
    // render never mutates it.
    const hasFilters = Object.keys(this.flow.trigger_config ?? {}).some(
      (key) => key !== 'gitlab_project_id'
    );

    // Show filters if expanded or if any filter is already defined
    const showFilters = this.filtersExpanded || hasFilters;

    // Determine if this is a PR/MR event
    const eventTypes: string[] = this.flow.trigger_event_types || [];
    const isMREvent = eventTypes.some(
      (et: string) =>
        et?.includes('merge_request') || et?.includes('pull_request')
    );

    return html`
      <div style="margin-top: 1.5rem;">
        <div
          style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 0.75rem;"
        >
          <label style="font-weight: 500;">
            Event filters (optional)
            <span style="font-weight: 400; color: var(--sl-color-neutral-600);">
              - Only trigger when conditions match
            </span>
          </label>
          ${
            !showFilters
              ? html`
                  <sl-button
                    size="small"
                    @click=${() => (this.filtersExpanded = true)}
                  >
                    <sl-icon slot="prefix" name="plus-circle"></sl-icon>
                    Add filters
                  </sl-button>
                `
              : html`
                  <sl-button
                    size="small"
                    variant="text"
                    @click=${() => (this.filtersExpanded = false)}
                  >
                    <sl-icon slot="prefix" name="dash-circle"></sl-icon>
                    Hide filters
                  </sl-button>
                `
          }
        </div>

        ${
          showFilters
            ? html`
                <div class="form-grid">
                  <!-- Author/Creator filter -->
                  <sl-input
                    label="Created by (username)"
                    placeholder="e.g. octocat, admin@example.com"
                    .value=${this.flow.trigger_config?.author || ''}
                    @sl-input=${(e: any) => {
                      if (!this.flow.trigger_config)
                        this.flow.trigger_config = {};
                      const value = e.target.value.trim();
                      if (value) {
                        this.flow.trigger_config.author = value;
                      } else {
                        delete this.flow.trigger_config.author;
                      }
                      this.requestUpdate();
                    }}
                    help-text="Filter by who created the issue or pull request"
                  ></sl-input>

                  <!-- Assignee filter -->
                  <sl-input
                    label="Assigned to (username)"
                    placeholder="e.g. john_doe"
                    .value=${this.flow.trigger_config?.assignee || ''}
                    @sl-input=${(e: any) => {
                      if (!this.flow.trigger_config)
                        this.flow.trigger_config = {};
                      const value = e.target.value.trim();
                      if (value) {
                        this.flow.trigger_config.assignee = value;
                      } else {
                        delete this.flow.trigger_config.assignee;
                      }
                      this.requestUpdate();
                    }}
                    help-text="Filter by assignee (matches if any assignee matches)"
                  ></sl-input>

                  <!-- Reviewer filter (PR/MR only) -->
                  ${
                    isMREvent
                      ? html`
                          <sl-input
                            label="${
                              tracker.tracker_type === 'github'
                                ? 'Requested reviewer (username)'
                                : 'Reviewer (username)'
                            }"
                            help-text="${
                              tracker.tracker_type === 'bitbucket'
                                ? 'Bitbucket username (nickname) of a reviewer added to the pull request. Approve and request changes are reviewer actions on the pull request, not separate reviews.'
                                : 'Matches if any reviewer matches'
                            }"
                            placeholder="e.g. jane_smith"
                            .value=${this.flow.trigger_config?.reviewer || ''}
                            @sl-input=${(e: any) => {
                              if (!this.flow.trigger_config)
                                this.flow.trigger_config = {};
                              const value = e.target.value.trim();
                              if (value) {
                                this.flow.trigger_config.reviewer = value;
                              } else {
                                delete this.flow.trigger_config.reviewer;
                              }
                              this.requestUpdate();
                            }}
                          ></sl-input>
                        `
                      : nothing
                  }

                  <!-- Labels filter -->
                  <sl-input
                    label="Labels (comma-separated)"
                    placeholder="e.g. bug, critical, backend"
                    .value=${this.filterLabels(this.flow.trigger_config?.labels)}
                    @sl-input=${(e: any) => {
                      if (!this.flow.trigger_config)
                        this.flow.trigger_config = {};
                      const value = e.target.value.trim();
                      if (value) {
                        this.flow.trigger_config.labels = value
                          .split(',')
                          .map((l: string) => l.trim())
                          .filter((l: string) => l.length > 0);
                      } else {
                        delete this.flow.trigger_config.labels;
                      }
                      this.requestUpdate();
                    }}
                    help-text="Filter by labels (triggers if any label matches)"
                  ></sl-input>

                  <!-- All-of labels filter (route by tag, e.g. complexity) -->
                  <sl-input
                    label="Issue must also carry all of these labels"
                    placeholder="e.g. complexity:low"
                    .value=${this.filterLabels(this.flow.trigger_config?.labels_all)}
                    @sl-input=${(e: any) => {
                      if (!this.flow.trigger_config)
                        this.flow.trigger_config = {};
                      const value = e.target.value.trim();
                      if (value) {
                        this.flow.trigger_config.labels_all = value
                          .split(',')
                          .map((l: string) => l.trim())
                          .filter((l: string) => l.length > 0);
                      } else {
                        delete this.flow.trigger_config.labels_all;
                      }
                      this.requestUpdate();
                    }}
                    help-text="Comma-separated. Every label must be on the issue (checked after the change), in addition to the filter above"
                  ></sl-input>

                  <!-- Milestone filter (GitHub/GitLab only) -->
                  ${
                    trackerHasMilestones(tracker.tracker_type)
                      ? html`
                          <sl-input
                            label="Milestone"
                            placeholder="e.g. v1.0, sprint 10"
                            .value=${this.flow.trigger_config?.milestone || ''}
                            @sl-input=${(e: any) => {
                              if (!this.flow.trigger_config)
                                this.flow.trigger_config = {};
                              const value = e.target.value.trim();
                              if (value) {
                                this.flow.trigger_config.milestone = value;
                              } else {
                                delete this.flow.trigger_config.milestone;
                              }
                              this.requestUpdate();
                            }}
                            help-text="Filter by milestone name"
                          ></sl-input>
                        `
                      : nothing
                  }

                  <!-- Priority filter (Jira, Azure Boards) -->
                  ${
                    trackerHasIssuePriority(tracker.tracker_type)
                      ? html`
                          <sl-select
                            label="Priority"
                            .value=${this.flow.trigger_config?.priority || ''}
                            @sl-change=${(e: any) => {
                              if (!this.flow.trigger_config)
                                this.flow.trigger_config = {};
                              const value = e.target.value;
                              if (value) {
                                this.flow.trigger_config.priority = value;
                              } else {
                                delete this.flow.trigger_config.priority;
                              }
                              this.requestUpdate();
                            }}
                            clearable
                          >
                            <sl-option value="">Any priority</sl-option>
                            <sl-option value="Highest">Highest</sl-option>
                            <sl-option value="High">High</sl-option>
                            <sl-option value="Medium">Medium</sl-option>
                            <sl-option value="Low">Low</sl-option>
                            <sl-option value="Lowest">Lowest</sl-option>
                          </sl-select>

                          <sl-input
                            label="Issue type"
                            placeholder="e.g. task, bug, story"
                            .value=${this.flow.trigger_config?.issue_type || ''}
                            @sl-input=${(e: any) => {
                              if (!this.flow.trigger_config)
                                this.flow.trigger_config = {};
                              const value = e.target.value.trim();
                              if (value) {
                                this.flow.trigger_config.issue_type = value;
                              } else {
                                delete this.flow.trigger_config.issue_type;
                              }
                              this.requestUpdate();
                            }}
                            help-text="Filter by Jira issue type"
                          ></sl-input>

                          <sl-input
                            label="Moved to status"
                            placeholder="e.g. Ready for Dev"
                            .value=${this.flow.trigger_config?.status_to || ''}
                            @sl-input=${(e: any) => {
                              if (!this.flow.trigger_config)
                                this.flow.trigger_config = {};
                              const value = e.target.value.trim();
                              if (value) {
                                this.flow.trigger_config.status_to = value;
                              } else {
                                delete this.flow.trigger_config.status_to;
                              }
                              this.requestUpdate();
                            }}
                            help-text="Jira status name the issue moved to. Use with the Issue Status Changed event."
                          ></sl-input>
                        `
                      : nothing
                  }
                  ${
                    isMREvent && tracker.tracker_type === 'azure_devops'
                      ? html`
                          <sl-input
                            label="Review request label"
                            .value=${this.flow.webhook_config?.azure_review_label ?? (this.flow.webhook_config?.azure_review_label === null ? '' : 'preloop-review')}
                            help-text="Requests a review of the current head. Labels are checked periodically. Leave empty to disable."
                            @sl-input=${(e: any) => {
                              this.flow.webhook_config = {
                                ...this.flow.webhook_config,
                                azure_review_label:
                                  e.target.value.trim() || null,
                              };
                              this.requestUpdate();
                            }}
                          ></sl-input>
                          <sl-checkbox
                            ?checked=${this.flow.webhook_config?.azure_review_comment_enabled !== false}
                            @sl-change=${(e: any) => {
                              this.flow.webhook_config = {
                                ...this.flow.webhook_config,
                                azure_review_comment_enabled: e.target.checked,
                              };
                              this.requestUpdate();
                            }}
                            >Allow /preloop review comments to request a
                            review</sl-checkbox
                          >
                          <p class="help-text">
                            Requires the Pull request commented on service hook.
                            Requests during a run become one pending follow-up.
                          </p>
                        `
                      : nothing
                  }

                  <!-- Merge Request / Pull Request State Filters -->
                  ${
                    isMREvent && tracker.tracker_type !== 'jira'
                      ? html`
                          <sl-checkbox
                            ?checked=${this.flow.trigger_config?.merged === true}
                            @sl-change=${(e: any) => {
                              if (!this.flow.trigger_config)
                                this.flow.trigger_config = {};
                              if (e.target.checked) {
                                this.flow.trigger_config.merged = true;
                              } else {
                                delete this.flow.trigger_config.merged;
                              }
                              this.requestUpdate();
                            }}
                          >
                            Only when the
                            ${this.changeRequestNoun(tracker.tracker_type)} is
                            merged
                          </sl-checkbox>

                          <sl-checkbox
                            ?checked=${this.flow.trigger_config?.draft === false}
                            @sl-change=${(e: any) => {
                              if (!this.flow.trigger_config)
                                this.flow.trigger_config = {};
                              if (e.target.checked) {
                                this.flow.trigger_config.draft = false;
                              } else {
                                delete this.flow.trigger_config.draft;
                              }
                              this.requestUpdate();
                            }}
                          >
                            Only when marked as ready (not draft)
                          </sl-checkbox>

                          ${
                            tracker.tracker_type === 'gitlab'
                              ? html`
                                  <sl-checkbox
                                    ?checked=${
                                      this.flow.trigger_config
                                        ?.detailed_merge_status === 'approved'
                                    }
                                    @sl-change=${(e: any) => {
                                      if (!this.flow.trigger_config)
                                        this.flow.trigger_config = {};
                                      if (e.target.checked) {
                                        this.flow.trigger_config.detailed_merge_status =
                                          'approved';
                                      } else {
                                        delete this.flow.trigger_config
                                          .detailed_merge_status;
                                      }
                                      this.requestUpdate();
                                    }}
                                  >
                                    Only when approved
                                  </sl-checkbox>

                                  <sl-select
                                    label="Merge status"
                                    .value=${this.flow.trigger_config?.state || ''}
                                    @sl-change=${(e: any) => {
                                      if (!this.flow.trigger_config)
                                        this.flow.trigger_config = {};
                                      const value = e.target.value;
                                      if (value) {
                                        this.flow.trigger_config.state = value;
                                      } else {
                                        delete this.flow.trigger_config.state;
                                      }
                                      this.requestUpdate();
                                    }}
                                    clearable
                                    help-text="Filter by merge request state"
                                  >
                                    <sl-option value="">Any state</sl-option>
                                    <sl-option value="opened">Opened</sl-option>
                                    <sl-option value="closed">Closed</sl-option>
                                    <sl-option value="merged">Merged</sl-option>
                                  </sl-select>
                                `
                              : tracker.tracker_type === 'github'
                                ? html`
                                    <sl-select
                                      label="Pull request state"
                                      .value=${this.flow.trigger_config?.state || ''}
                                      @sl-change=${(e: any) => {
                                        if (!this.flow.trigger_config)
                                          this.flow.trigger_config = {};
                                        const value = e.target.value;
                                        if (value) {
                                          this.flow.trigger_config.state =
                                            value;
                                        } else {
                                          delete this.flow.trigger_config.state;
                                        }
                                        this.requestUpdate();
                                      }}
                                      clearable
                                      help-text="Filter by pull request state"
                                    >
                                      <sl-option value="">Any state</sl-option>
                                      <sl-option value="open">Open</sl-option>
                                      <sl-option value="closed"
                                        >Closed</sl-option
                                      >
                                    </sl-select>

                                    <sl-select
                                      label="Mergeable state"
                                      .value=${
                                        this.flow.trigger_config
                                          ?.mergeable_state || ''
                                      }
                                      @sl-change=${(e: any) => {
                                        if (!this.flow.trigger_config)
                                          this.flow.trigger_config = {};
                                        const value = e.target.value;
                                        if (value) {
                                          this.flow.trigger_config.mergeable_state =
                                            value;
                                        } else {
                                          delete this.flow.trigger_config
                                            .mergeable_state;
                                        }
                                        this.requestUpdate();
                                      }}
                                      clearable
                                      help-text="Filter by whether the pull request can be merged"
                                    >
                                      <sl-option value="">Any</sl-option>
                                      <sl-option value="clean"
                                        >Clean (can merge)</sl-option
                                      >
                                      <sl-option value="unstable"
                                        >Unstable (tests failing)</sl-option
                                      >
                                      <sl-option value="dirty"
                                        >Dirty (merge conflict)</sl-option
                                      >
                                      <sl-option value="blocked"
                                        >Blocked</sl-option
                                      >
                                    </sl-select>
                                  `
                                : tracker.tracker_type === 'bitbucket'
                                  ? html`
                                      <sl-select
                                        label="Pull request state"
                                        .value=${this.flow.trigger_config?.state || ''}
                                        @sl-change=${(e: any) => {
                                          if (!this.flow.trigger_config)
                                            this.flow.trigger_config = {};
                                          const value = e.target.value;
                                          if (value) {
                                            this.flow.trigger_config.state =
                                              value;
                                          } else {
                                            delete this.flow.trigger_config
                                              .state;
                                          }
                                          this.requestUpdate();
                                        }}
                                        clearable
                                        help-text="Filter by Bitbucket pull request state (declined and superseded are the closed states)"
                                      >
                                        <sl-option value=""
                                          >Any state</sl-option
                                        >
                                        <sl-option value="open">Open</sl-option>
                                        <sl-option value="merged"
                                          >Merged</sl-option
                                        >
                                        <sl-option value="declined"
                                          >Declined</sl-option
                                        >
                                        <sl-option value="superseded"
                                          >Superseded</sl-option
                                        >
                                      </sl-select>
                                    `
                                  : nothing
                          }
                        `
                      : nothing
                  }
                </div>

                <sl-alert variant="primary" open style="margin-top: 1rem;">
                  <sl-icon slot="icon" name="info-circle"></sl-icon>
                  <strong>How filters work:</strong> Leave empty to match all
                  events. When multiple filters are set, ALL conditions must
                  match for the flow to trigger.
                </sl-alert>
              `
            : nothing
        }
      </div>
    `;
  }

  /**
   * Catalog slug for the preset this form is editing, when one can be named.
   *
   * An account flow has no slug of its own. The source preset does, either
   * as `slug` or, when the API omits it, as the slug derived from its name.
   * A preset just chosen on this form wins over the saved source, because
   * that choice replaced the prompt.
   */
  private resolvedPresetSlug(): string | null {
    const direct = this.flow.slug;
    if (typeof direct === 'string' && direct.trim()) {
      return direct.trim().toLowerCase();
    }
    const sourceId =
      this.sourcePresetId ||
      (typeof this.flow.source_preset_id === 'string'
        ? this.flow.source_preset_id
        : '');
    if (!sourceId) return null;
    const preset = this.presets.find((item) => item && item.id === sourceId);
    return preset ? presetSlug(preset) : null;
  }

  private showsReviewInstructions(): boolean {
    return showsReviewInstructionsField(this.flow, this.resolvedPresetSlug());
  }

  /** A pull request reviewer flow: the reviewer preset, or a gated review. */
  private isReviewerFlow(): boolean {
    if (this.resolvedPresetSlug() === REVIEWER_PRESET_SLUG) return true;
    return this.flow.git_clone_config?.review_publication?.required === true;
  }

  private renderDeliveryUpgrade() {
    const config = this.flow.git_clone_config ?? { enabled: false };
    if (
      !this.isReviewerFlow() ||
      config.platform_review ||
      config.publication_mode === 'read_only'
    )
      return nothing;
    if (config.review_publication?.required) {
      return html`<sl-checkbox
          data-preserve-review-status
          .checked=${config.review_publication.preserve_success_on_retry === true}
          @sl-change=${(event: Event) => {
            this.flow.git_clone_config = {
              ...config,
              review_publication: {
                ...config.review_publication,
                required: true,
                preserve_success_on_retry: (event.target as HTMLInputElement)
                  .checked,
              },
            };
            this.requestUpdate();
          }}
          >Keep a successful GitHub check while retrying the same PR commit
        </sl-checkbox>
        <p class="notifications-help">
          If only the review receipt is missing, the retry still fails in
          Preloop. Other failures update GitHub.
        </p>`;
    }
    return html`<sl-alert open variant="warning" data-delivery-upgrade>
      This flow can succeed even when the code host receives no review.
      <sl-button
        size="small"
        type="button"
        @click=${() => {
          this.flow.git_clone_config = {
            ...config,
            review_publication: { required: true },
          };
          this.requestUpdate();
        }}
        >Require review delivery on save</sl-button
      >
    </sl-alert>`;
  }

  /**
   * Warn a reviewer flow that a pinned branch replaces the PR/MR branch.
   *
   * A reviewer must check out the change it reviews. A pinned branch makes
   * every run start from that branch instead of the pull or merge request's
   * source branch, so the agent reviews the wrong code.
   */
  private renderPinnedBranchWarning() {
    if (!this.isReviewerFlow()) return nothing;
    const pinned = pinnedCheckoutBranches(this.flow.git_clone_config);
    if (pinned.length === 0) return nothing;
    const names = pinned.map(
      (branch, index) => html`${index ? ', ' : ''}<code>${branch}</code>`
    );
    return html`<sl-alert
      variant="warning"
      open
      data-pinned-branch-warning
      style="grid-column: 1 / -1;"
    >
      <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
      This reviewer flow pins ${names}. When the trigger carries no head commit,
      runs start from that branch instead of the pull or merge request's source
      branch, so the review can see the wrong code. Clear the branch fields to
      review each change.
    </sl-alert>`;
  }

  private clearReviewInstructions(): void {
    this.flow = { ...this.flow, review_instructions: null };
    this.requestUpdate();
  }

  private renderReviewInstructionsField() {
    if (!this.showsReviewInstructions()) return nothing;
    const value =
      typeof this.flow.review_instructions === 'string'
        ? this.flow.review_instructions
        : '';
    const capKib = REVIEW_INSTRUCTIONS_PROMPT_CAP / 1024;
    const capLabel = REVIEW_INSTRUCTIONS_PROMPT_CAP.toLocaleString('en-US');
    const helpText = `Blocking policy for the reviewer. The prompt keeps the first ${capKib} KiB (${capLabel} characters). Leave blank when the repository file is enough.`;
    const capWarning = `The reviewer prompt keeps the first ${capKib} KiB. Text after ${capLabel} characters is dropped when the review runs.`;
    return html`
      <div data-review-instructions>
        <sl-textarea
          label="Review instructions"
          data-review-instructions-input
          rows="6"
          .value=${value}
          help-text=${helpText}
          @sl-input=${(e: Event) =>
            this.handleInputChange('review_instructions', e)}
        ></sl-textarea>
        <p class="notifications-help">
          Same markdown as
          <a
            href=${REVIEW_POLICY_DOCS_URL}
            target="_blank"
            rel="noopener noreferrer"
            data-review-instructions-docs
            >.preloop/review-policy.md</a
          >. Stored on the flow, so a preset update does not wipe it.
        </p>
        ${
          reviewInstructionsOverPromptCap(value)
            ? html`<sl-alert
                variant="warning"
                open
                data-review-instructions-cap
              >
                <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
                ${capWarning}
              </sl-alert>`
            : nothing
        }
        <sl-button
          type="button"
          size="small"
          variant="text"
          data-review-instructions-clear
          @click=${this.clearReviewInstructions}
        >
          Clear
        </sl-button>
      </div>
    `;
  }

  private setInteractiveSetting(key: string, value: boolean | number): void {
    this.flow = {
      ...this.flow,
      agent_config: {
        ...this.flow.agent_config,
        interactive: { ...this.flow.agent_config?.interactive, [key]: value },
      },
    };
  }

  render() {
    if (this._loadingReferenceData) {
      if (this.creation)
        return html`<div aria-busy="true" class="loading">
          ${['Event', 'Agent and model', 'Prompt'].map(
            (label) =>
              html`<p>${label}</p>
                <sl-skeleton></sl-skeleton>`
          )}
        </div>`;
      return html`
        <div
          style="display: flex; flex-direction: column; align-items: center; justify-content: center; padding: var(--sl-spacing-3x-large); gap: var(--sl-spacing-medium);"
        >
          <sl-spinner style="font-size: 2.5rem;"></sl-spinner>
          <div style="color: var(--sl-color-neutral-600);">
            Loading flow reference models, tools, and trackers…
          </div>
        </div>
      `;
    }

    const scopedProjects = this.projects.filter(
      (project) => project.organization_id === this.flow.trigger_organization_id
    );
    const hasProjectSelection = Boolean(this.flow.trigger_project_ids?.length);
    let projectScopeHelp = '';
    if (this.flow.trigger_organization_id) {
      if (scopedProjects.length === 0) {
        projectScopeHelp =
          'No projects are available to select. Check the tracker’s scope and sync status.';
      } else {
        projectScopeHelp = hasProjectSelection
          ? 'To narrow the scope, remove projects or clear the selection and pick specific projects. A blank selection includes all projects in this organization.'
          : 'Pick specific projects, or leave the selection blank to include all projects in this organization.';
      }
    }

    let selectableModels = this.models.filter(
      (m) => !m.is_shared && m.model_kind !== 'stt' && m.model_kind !== 'tts'
    );
    if (this.flowExecutionPath === 'persistent' && this.targetAgentId) {
      const agent = this.longRunningAgents.find(
        (a) => a.id === this.targetAgentId
      );
      if (agent) {
        const configuredModelIds =
          agent.configured_models?.map((m: any) => m.ai_model_id) || [];
        selectableModels = selectableModels.filter((m) =>
          configuredModelIds.includes(m.id)
        );
      }
    }
    // Rows of an earlier search would not match the text after a failure.
    const toolRows = this.toolsFailed ? [] : this.toolRows;
    const builtinTools = toolRows.filter((tool) => tool.source === 'builtin');
    const mcpTools = toolRows.filter((tool) => tool.source === 'mcp');

    const chatOptions = html`
      <sl-details
        .open=${this.triggerType === 'chat'}
        summary="Conversations and chat (optional)"
        data-chat-trigger
        data-interactive-settings
      >
        <sl-switch
          data-field="interactive"
          .checked=${this.flow.agent_config?.interactive?.enabled === true}
          ?disabled=${!['opencode', 'deepseek'].includes(this.flow.agent_type)}
          @sl-change=${(event: Event) => this.setInteractiveSetting('enabled', (event.target as HTMLInputElement).checked)}
          >Interactive conversations</sl-switch
        >
        <p>
          ${['opencode', 'deepseek'].includes(this.flow.agent_type) ? 'Start a conversation from this flow. Its hosted container waits for follow-up messages.' : 'Interactive conversations require hosted OpenCode or DeepSeek Harness. Pi and other harnesses are not supported.'}
        </p>
        <sl-input
          type="number"
          min="1"
          label="Maximum turns per conversation"
          data-field="interactive-max-turns"
          .value=${String(this.flow.agent_config?.interactive?.max_turns ?? 30)}
          ?disabled=${!this.flow.agent_config?.interactive?.enabled}
          @sl-input=${(event: Event) => this.setInteractiveSetting('max_turns', Number((event.target as HTMLInputElement).value))}
        ></sl-input>
        <sl-input
          type="number"
          min="1"
          label="Idle timeout (seconds)"
          data-field="interactive-idle-timeout"
          help-text="The container stays running while it waits. Messages after it stops resume the saved session."
          .value=${String(this.flow.agent_config?.interactive?.idle_timeout_seconds ?? 600)}
          ?disabled=${!this.flow.agent_config?.interactive?.enabled}
          @sl-input=${(event: Event) => this.setInteractiveSetting('idle_timeout_seconds', Number((event.target as HTMLInputElement).value))}
        ></sl-input>

        ${
          this.creation && this.triggerType !== 'chat'
            ? html`<sl-switch
                .checked=${this.chatSelected}
                @sl-change=${(e: Event) => {
                  this.chatSelected = (e.target as HTMLInputElement).checked;
                }}
                >Let people start this flow from chat</sl-switch
              >`
            : nothing
        }
        ${
          !this.creation || this.chatSelected || this.triggerType === 'chat'
            ? html` <sl-input
                data-field="chat_alias"
                label=${this.creation ? 'Chat alias' : 'Chat flow alias (optional)'}
                ?required=${!!this.creation}
                help-text=${this.creation ? 'Choose a unique alias using lowercase letters, digits and hyphens. People can ask ALIAS TEXT.' : 'Opt in to ask ALIAS TEXT. Leave blank to disable chat. Use lowercase letters, digits, and hyphens; unique in your account.'}
                .value=${this.flow.chat_alias || ''}
                pattern="[a-z0-9-]+"
                maxlength="40"
                @sl-input=${(e: Event) => {
                  this.flow = {
                    ...this.flow,
                    chat_alias: (e.target as HTMLInputElement).value || null,
                  };
                }}
              ></sl-input>`
            : nothing
        }
      </sl-details>
    `;
    const runtimeOptions = html`
      <sl-details
        data-advanced="runtime"
        summary=${`${this.creation ? 'Profile and image' : 'Advanced runtime'}: ${this.normalizedFlowRunnerPool() || 'account default runner'}${this.customImageValue ? ', custom image' : ''}${this.hostExecProfileName() ? ', host profile' : ''}`}
        .open=${Boolean(this.flow.runner_pool || this.customImageValue || this.hostExecProfileName())}
      >
        ${this.creation ? nothing : this.renderRunnerPoolField()}
        ${this.renderHostExecProfileField()} ${this.renderCustomImageField()}
      </sl-details>
    `;
    return html`
      ${
        this.isAddingTracker
          ? html`<add-tracker-modal
              @tracker-added=${this.handleTrackerAdded}
              @close-modal=${this.closeAddTrackerDialog}
            ></add-tracker-modal>`
          : ''
      }
      <add-ai-model-modal
        ?open=${this.isAddingAIModel}
        @model-created=${this.handleAIModelCreated}
        @close-modal=${this.closeAIModelDialog}
      ></add-ai-model-modal>

      ${
        this.replaceEditsOpen
          ? html`
              <sl-dialog
                label="Replace your edits?"
                open
                @sl-request-close=${this.keepEditing}
              >
                <p>
                  Switching presets replaces the prompt, tools and trigger you
                  changed.
                  ${this.hasGitLabProjects ? 'This also replaces the GitLab project ID filter.' : nothing}
                </p>
                <sl-button
                  slot="footer"
                  variant="default"
                  type="button"
                  autofocus
                  @click=${this.keepEditing}
                >
                  Keep editing
                </sl-button>
                <sl-button
                  slot="footer"
                  variant="primary"
                  type="button"
                  @click=${this.confirmSwitchPreset}
                >
                  Switch preset
                </sl-button>
              </sl-dialog>
            `
          : nothing
      }

      <form
        @submit=${this.handleFormSubmit}
        @sl-input=${this.draftChanged}
        @sl-change=${this.draftChanged}
        @sl-invalid=${this.openInvalidField}
      >
        ${this.renderReferenceListsWarning()}
        ${
          this.catalogFailed || this.failedPreset
            ? html`<sl-alert open variant="warning">
                ${this.catalogFailed ? 'Could not load presets.' : 'Could not load this preset.'}
                <sl-button
                  size="small"
                  variant="text"
                  @click=${this.retryPreset}
                  >Try again</sl-button
                >
              </sl-alert>`
            : nothing
        }
        ${
          !this.creation &&
          this.sourcePresetId &&
          this.flow.is_enabled === false
            ? html`<sl-alert
                variant="primary"
                open
                data-testid="preset-disabled-notice"
                >This flow will be saved paused. Review its trigger and AI
                configuration, then choose Resume on the flow page when
                ready.</sl-alert
              >`
            : nothing
        }
        ${
          !this.creation && !this.flow.id
            ? html`
                ${this.loadingPreset ? html`<p role="status">Loading preset…</p>` : nothing}
                <preloop-flow-preset-picker
                  .presets=${this.presets}
                  .pageSize=${5}
                  .selectedId=${this.pickerSelectedId}
                  ?collapsed=${this.pickerCollapsed}
                  ?persistent=${this.flowExecutionPath === 'persistent'}
                  @preset-select=${this.handlePickerSelect}
                  @preset-change-request=${this.handlePickerChangeRequest}
                ></preloop-flow-preset-picker>
                ${
                  this.persistentPresetNotice
                    ? html`<p class="persistent-preset-notice">
                        ${this.persistentPresetNotice}
                      </p>`
                    : nothing
                }
              `
            : nothing
        }
        ${
          this.creation
            ? nothing
            : html`
                <sl-card class="info">
                  <div slot="header" class="card-header-title">
                    <sl-icon name="info-circle"></sl-icon> Flow information
                  </div>
                  <sl-input
                    label="Flow name"
                    data-field="name"
                    .value=${this.flow.name || ''}
                    @sl-input=${(e: Event) => this.handleInputChange('name', e)}
                    required
                    placeholder="e.g. PR Code Reviewer"
                  ></sl-input>
                  <sl-textarea
                    label="Description"
                    .value=${this.flow.description || ''}
                    @sl-input=${(e: Event) => this.handleInputChange('description', e)}
                    placeholder="Describe the purpose of this flow..."
                  ></sl-textarea>
                </sl-card>
              `
        }
        <sl-card>
          <div slot="header" class="card-header-title">
            <sl-icon name="calendar-event"></sl-icon>
            ${this.creation ? 'What starts the flow' : 'Trigger configuration'}
          </div>

          ${!this.creation || this.triggerType === 'chat' ? chatOptions : nothing}
          <div style="margin-bottom: var(--sl-spacing-large);">
            <sl-radio-group
              data-agent-field=${this.creation ? 'trigger' : nothing}
              label="Trigger type"
              value=${this.triggerType}
              @sl-change=${(e: any) =>
                this.handleTriggerTypeChange(e.target.value)}
              style="display: flex; gap: var(--sl-spacing-large);"
            >
              ${
                this.creation
                  ? html`${[
                      ['manual', 'Manual', 'Run on demand.'],
                      [
                        'tracker',
                        'Tracker event',
                        'React to a change in a repository.',
                      ],
                      [
                        'schedule',
                        'Schedule',
                        'Run on a timer in a time zone.',
                      ],
                      ['webhook', 'Webhook', 'Receive an authenticated call.'],
                      ['flow', 'Flow result', 'Follow another flow’s run.'],
                      ['chat', 'Chat', 'Answer a question sent to an alias.'],
                    ].map(
                      ([value, label, help]) =>
                        html`<sl-radio
                          value=${value}
                          ?disabled=${(value === 'tracker' && !['view_trackers', 'view_organizations', 'view_projects'].every((right) => this.can(right))) || (value === 'flow' && !this.can('view_flows'))}
                          >${label}<small>${help}</small></sl-radio
                        >`
                    )}`
                  : html` ${this.triggerType === 'manual' ? html`<sl-radio value="manual">Manual</sl-radio>` : nothing}
                      <sl-radio value="webhook">Webhook</sl-radio>
                      <sl-radio value="tracker">Tracker event</sl-radio>
                      <sl-radio value="schedule">Schedule</sl-radio>
                      <sl-radio value="flow">Flow result</sl-radio>
                      ${this.triggerType === 'chat' ? html`<sl-radio value="chat">Chat</sl-radio>` : nothing}`
              }
            </sl-radio-group>
          </div>

          ${
            this.triggerType === 'manual'
              ? html`<p>
                  Run on demand from the flow page. No connection is required.
                </p>`
              : this.triggerType === 'chat'
                ? html`<p>
                    Start when someone asks the alias in a connected chat.
                  </p>`
                : this.triggerType === 'webhook'
                  ? html`
                      <div>
                        <p
                          style="color: var(--sl-color-neutral-600); margin-bottom: var(--sl-spacing-medium);"
                        >
                          This flow will be triggered by an external POST HTTP
                          webhook call. Webhook endpoint URLs will be generated
                          after creation.
                        </p>
                      </div>
                    `
                  : this.triggerType === 'schedule'
                    ? html`
                        <div>
                          <p
                            style="color: var(--sl-color-neutral-600); margin-bottom: var(--sl-spacing-medium);"
                          >
                            This flow runs automatically on the schedule below.
                            Pausing the flow suspends the schedule.
                          </p>
                          <schedule-config-editor
                            .value=${this.flow.schedule_config}
                            .problem=${this.formError === SCHEDULE_NEVER_FIRES ? SCHEDULE_NEVER_FIRES : ''}
                            @schedule-change=${(e: CustomEvent) => {
                              if (this.formError === SCHEDULE_NEVER_FIRES)
                                this.formError = null;
                              this.flow.schedule_config = e.detail.value;
                            }}
                          ></schedule-config-editor>
                        </div>
                      `
                    : this.triggerType === 'flow'
                      ? this.renderChainTrigger()
                      : html`
                          <div class="form-grid">
                            <div
                              style="display: flex; flex-direction: column; gap: var(--sl-spacing-2x-small);"
                            >
                              <sl-select
                                label="Tracker"
                                data-field="tracker"
                                data-agent-field=${this.creation ? 'tracker' : nothing}
                                ?required=${!(this.reviewChanges || this.missingProjectTracker) || !this.triggerUnchangedSinceLoad()}
                                placeholder="Select a tracker"
                                .value=${this.flow.trigger_event_source || ''}
                                @sl-change=${this.handleTrackerChange}
                                style="margin-bottom: 0;"
                              >
                                ${this.trackers.map(
                                  (t) =>
                                    html`<sl-option
                                      data-agent-name=${t.name}
                                      .value=${t.id}
                                      ?disabled=${!!this.creation && (t.is_valid === false || t.is_active === false)}
                                      >${t.name}
                                      (${t.tracker_type})${this.creation ? (t.is_valid === false || t.is_active === false ? ' · Check connection' : ' · Connected') : ''}</sl-option
                                    >`
                                )}
                              </sl-select>
                              ${
                                this.creation
                                  ? this.can('create_trackers')
                                    ? html`<sl-button
                                        size="small"
                                        @click=${() => this.dispatchEvent(new CustomEvent('connect-tracker'))}
                                        >Connect a tracker</sl-button
                                      >`
                                    : nothing
                                  : html` <sl-button
                                      size="small"
                                      variant="text"
                                      @click=${this.openAddTrackerDialog}
                                      style="align-self: flex-start; margin-top: -0.25rem; height: auto; padding: 0;"
                                    >
                                      <sl-icon
                                        slot="prefix"
                                        name="plus-lg"
                                      ></sl-icon>
                                      Add new tracker
                                    </sl-button>`
                              }
                            </div>

                            <sl-select
                              label="Organization"
                              placeholder="Select an organization"
                              .value=${this.flow.trigger_organization_id || ''}
                              @sl-change=${this.handleOrganizationChange}
                              ?disabled=${
                                this.orgStatus === 'loading' ||
                                !this.flow.trigger_event_source
                              }
                            >
                              ${this.organizations.map(
                                (org) =>
                                  html`<sl-option .value=${org.id}
                                    >${org.name}</sl-option
                                  >`
                              )}
                            </sl-select>

                            ${this.renderScopeStatus('Organizations')}
                            ${
                              this.creation
                                ? this.flow.trigger_organization_id
                                  ? html`<div class="projects">
                                      <strong
                                        >Repositories ·
                                        ${this.flow.trigger_project_ids?.length || 0}
                                        selected</strong
                                      >
                                      <flow-choice-list
                                        kind="project"
                                        data-agent-field="repository"
                                        tabindex="-1"
                                        .tracker=${this.flow.trigger_event_source}
                                        .organization=${this.flow.trigger_organization_id}
                                        .selected=${this.flow.trigger_project_ids || []}
                                        @choice=${(
                                          e: CustomEvent<FlowChoice>
                                        ) => {
                                          const ids = new Set<string>(
                                            this.flow.trigger_project_ids || []
                                          );
                                          if (ids.has(e.detail.id))
                                            ids.delete(e.detail.id);
                                          else ids.add(e.detail.id);
                                          this.flow = {
                                            ...this.flow,
                                            trigger_project_ids: [...ids],
                                          };
                                        }}
                                      ></flow-choice-list>
                                    </div>`
                                  : nothing
                                : html` <sl-select
                                      label="Projects (optional)"
                                      help-text=${projectScopeHelp}
                                      placeholder=${
                                        this.flow.trigger_organization_id &&
                                        scopedProjects.length === 0
                                          ? 'No projects available'
                                          : 'All projects'
                                      }
                                      multiple
                                      clearable
                                      .value=${this.flow.trigger_project_ids || []}
                                      @sl-change=${(e: any) => {
                                        this.flow.trigger_project_ids =
                                          e.target.value;
                                      }}
                                      ?disabled=${
                                        !this.flow.trigger_organization_id ||
                                        (scopedProjects.length === 0 &&
                                          !hasProjectSelection)
                                      }
                                    >
                                      ${scopedProjects.map(
                                        (project) =>
                                          html`<sl-option .value=${project.id}
                                            >${project.name || project.identifier || project.key}</sl-option
                                          >`
                                      )}
                                    </sl-select>

                                    ${this.renderScopeStatus('Projects')}`
                            }
                            <sl-select
                              label="Events"
                              data-field="events"
                              help-text=${this.eventsHelpText()}
                              placeholder="Select the events that trigger this flow"
                              multiple
                              .value=${this.flow.trigger_event_types || []}
                              @sl-change=${(e: any) => {
                                this.flow.trigger_event_types = e.target.value;
                                // The issue comment section is gated on these event
                                // types. `flow` is mutated in place, so without this
                                // the section only appears after some unrelated
                                // update happens to re-render the form.
                                this.requestUpdate();
                              }}
                            >
                              ${this.getEventOptions().map(
                                (ev) =>
                                  html`<sl-option .value=${ev.value}
                                    >${ev.name}</sl-option
                                  >`
                              )}
                            </sl-select>
                          </div>
                          ${this.renderJiraRepositories()}
                          ${this.renderGitLabProjects()}
                          ${this.flow.trigger_event_source ? this.renderEventFilters() : nothing}
                        `
          }
          ${
            this.removedProjectFilter
              ? html`<p role="status">
                  Changing the source cleared the previous event filters,
                  including GitLab project IDs. Check which events can now start
                  this flow.
                </p>`
              : nothing
          }
          ${this.renderPrecheckSection()}
        </sl-card>

        <sl-card>
          <div slot="header" class="card-header-title">
            <sl-icon name="robot"></sl-icon>
            ${this.creation ? 'Agent, model and runner' : 'AI agent and model configuration'}
          </div>

          ${
            this.longRunningAgents.length > 0
              ? html`
                  <div style="margin-bottom: var(--sl-spacing-large);">
                    <sl-radio-group
                      label="Execution mode"
                      value=${this.flowExecutionPath}
                      @sl-change=${(e: Event) => {
                        const target = e.target as HTMLInputElement | null;
                        const value = target?.value;
                        if (value === 'ephemeral' || value === 'persistent') {
                          this.applyExecutionPath(value);
                        }
                      }}
                      style="display: flex; gap: var(--sl-spacing-large);"
                    >
                      <sl-radio value="ephemeral"
                        >On-demand (new sandbox per run)</sl-radio
                      >
                      <sl-radio value="persistent"
                        >Existing agent (a long-running agent you
                        connected)</sl-radio
                      >
                    </sl-radio-group>
                  </div>
                `
              : nothing
          }
          ${
            this.flowExecutionPath === 'persistent' &&
            this.longRunningAgents.length > 0
              ? html`
                  <sl-select
                    label="Target long-running agent"
                    .value=${this.targetAgentId}
                    @sl-change=${(e: any) => {
                      this.targetAgentId = e.target.value;
                      this.updateModelSelectionForAgent();
                      this.requestUpdate();
                    }}
                    required
                  >
                    ${this.persistentControlAgents().map((a) => {
                      const state = getAgentControlState(a);
                      return html`<sl-option
                        .value=${a.id}
                        ?disabled=${!state.online}
                        >${a.display_name || a.name} (${a.agent_kind || 'ssh'})
                        — ${state.label}</sl-option
                      >`;
                    })}
                  </sl-select>
                  ${
                    this.selectedPersistentTargetIsOffline()
                      ? html`
                          <sl-alert
                            variant="warning"
                            open
                            style="margin-top: var(--sl-spacing-medium);"
                            data-testid="persistent-target-offline"
                          >
                            <sl-icon
                              slot="icon"
                              name="exclamation-triangle"
                            ></sl-icon>
                            This agent is not connected to Agent Control; the
                            flow will fail at start until it reconnects.
                          </sl-alert>
                        `
                      : nothing
                  }
                  ${this.renderPersistentHostExecNote()}
                `
              : html`
                  <sl-select
                    label="Agent runtime"
                    help-text=${this.creation ? 'Runs the prompt using the selected model and permitted tools. Private profiles use the sign-in on your runner.' : nothing}
                    .value=${this.flow.agent_type || 'codex'}
                    @sl-change=${(e: any) =>
                      this.selectAgentType(e.target.value)}
                  >
                    <sl-option value="codex">Codex CLI</sl-option>
                    <sl-option value="gemini">Gemini CLI</sl-option>
                    <sl-option value="opencode">OpenCode</sl-option>
                    <sl-option value="pi">Pi</sl-option>
                    <sl-option value="deepseek">DeepSeek Harness</sl-option>
                    <sl-option value="cursor" data-cursor-option
                      >${
                        this.cursorRunnerChoices().length > 0
                          ? 'Cursor on my runner'
                          : 'Cursor on my runner (no runner reports Cursor yet)'
                      }</sl-option
                    >
                    <sl-option value="devin"
                      >Devin CLI (private runner host profile)</sl-option
                    >
                    <sl-option value="copilot"
                      >Copilot CLI (private runner host profile)</sl-option
                    >
                    <sl-option value="claude_code"
                      >Claude Code (private runner host profile)</sl-option
                    >
                  </sl-select>
                `
          }
          ${this.renderSharedModelBindingNotice()}
          ${
            this.flow.agent_type === 'cursor' &&
            this.flowExecutionPath === 'ephemeral'
              ? html`
                  <p class="notifications-help">
                    Cursor runs as cursor-agent on the private runner, using
                    that machine's Cursor login. Preloop's model catalog is not
                    Cursor's catalog, so it is hidden here. Leave Cursor model
                    blank and cursor-agent uses Auto, Cursor's own selector. To
                    pin a model, enter its Cursor model id and map that same id
                    in the runner profile model_map.
                  </p>
                  <sl-input
                    label="Cursor model"
                    data-cursor-model
                    placeholder="Auto"
                    help-text="Optional Cursor model id. The runner passes it as --model only when the profile model_map lists it. Blank uses Auto."
                    .value=${this.cursorModelValue()}
                    @sl-input=${this.handleCursorModelInput}
                  ></sl-input>
                  ${this.renderCursorRunnerPanel()}
                  ${this.renderHostExecCloneNotice('Cursor')}
                `
              : this.flow.agent_type === 'devin'
                ? this.renderDevinHostExecFields()
                : this.flow.agent_type === 'copilot'
                  ? this.renderCopilotHostExecFields()
                  : this.flow.agent_type === 'claude_code'
                    ? this.renderClaudeHostExecFields()
                    : html`
                        <div
                          style="display: flex; flex-direction: column; gap: var(--sl-spacing-2x-small); margin-bottom: var(--sl-spacing-medium);"
                        >
                          ${
                            this.creation
                              ? this.can('view_ai_models')
                                ? html`
                                    <strong>Model</strong>
                                    <flow-choice-list
                                      kind="model"
                                      .selected=${this.flow.ai_model_id ? [this.flow.ai_model_id] : []}
                                      .allowed=${this.flowExecutionPath === 'persistent' ? this.selectedPersistentTarget()?.configured_models?.map((row: { ai_model_id: string }) => row.ai_model_id) : undefined}
                                      @choices-loaded=${(
                                        e: CustomEvent<{
                                          rows: FlowChoice[];
                                          search: string;
                                        }>
                                      ) => {
                                        this.models = Array.from(
                                          new Map(
                                            [
                                              ...this.models,
                                              ...e.detail.rows,
                                            ].map((m) => [m.id, m])
                                          ).values()
                                        );
                                        if (
                                          !this.creation?.restored &&
                                          !e.detail.search &&
                                          this.flow.ai_model_id === undefined &&
                                          this.flowExecutionPath !==
                                            'persistent'
                                        ) {
                                          const model = e.detail.rows.find(
                                            (m) => m.is_default
                                          );
                                          if (model)
                                            this.flow = {
                                              ...this.flow,
                                              ai_model_id: model.id,
                                            };
                                        }
                                      }}
                                      @choice=${(
                                        e: CustomEvent<FlowChoice>
                                      ) => {
                                        this.flow = {
                                          ...this.flow,
                                          ai_model_id:
                                            this.flow.ai_model_id ===
                                            e.detail.id
                                              ? null
                                              : e.detail.id,
                                        };
                                      }}
                                    ></flow-choice-list>
                                    <small
                                      >Choose the account default or another
                                      model. Select it again to clear it.</small
                                    >
                                  `
                                : html`<p>
                                    Ask an admin for model access or use a
                                    compatible private runner.
                                  </p>`
                              : html` <sl-select
                                  label="AI model"
                                  placeholder="Select an AI model"
                                  help-text="Choose an account model or a built-in model. Shared models cannot be bound to flows."
                                  .value=${this.flow.ai_model_id || ''}
                                  @sl-change=${(e: any) => {
                                    this.flow.ai_model_id = e.target.value;
                                    this.requestUpdate();
                                  }}
                                  style="margin-bottom: 0;"
                                >
                                  ${selectableModels.map(
                                    (m) =>
                                      html`<sl-option .value=${m.id}
                                        >${m.name}</sl-option
                                      >`
                                  )}
                                </sl-select>`
                          }
                          <sl-button
                            ?hidden=${!this.can('create_ai_models')}
                            size="small"
                            variant="text"
                            @click=${this.openAddAIModelDialog}
                            style="align-self: flex-start; margin-top: -0.25rem; height: auto; padding: 0;"
                          >
                            <sl-icon slot="prefix" name="plus-lg"></sl-icon> Add
                            AI model
                          </sl-button>
                        </div>
                        ${this.renderFallbackModels(selectableModels)}
                        ${this.renderFlowReasoningEffortField()}
                        <sl-details
                          data-advanced="routing"
                          summary=${`Advanced model routing: ${this.routingRules.length} routing rules, ${this.labelRules.length} label rules`}
                          .open=${this.routingRules.length > 0 || this.labelRules.length > 0}
                        >
                          ${this.renderModelRoutingEditor(selectableModels)}
                          ${this.renderModelByLabelEditor(selectableModels)}
                        </sl-details>
                      `
          }
          ${this.renderSessionSummarySetting()} ${this.renderReviewPrivacy()}
          ${this.renderHarnessPicker()}
          ${this.creation ? this.renderRunnerPoolField() : runtimeOptions}
          <sl-textarea
            class="prompt"
            ${ref(this.bindPromptResize)}
            label=${this.creation ? 'Prompt' : 'Prompt template'}
            data-agent-field=${this.creation ? 'prompt' : nothing}
            ?data-agent-default=${
              (this.flow.prompt_template || '') ===
              (this.creation?.preset?.prompt_template || '')
            }
            rows="6"
            placeholder="System instruction that directs the agent's goal..."
            .value=${this.flow.prompt_template || ''}
            @sl-input=${(e: Event) =>
              this.handleInputChange('prompt_template', e)}
          ></sl-textarea>
          ${this.renderTriageDispatch()} ${this.renderReviewInstructionsField()}
          ${this.renderDeliveryUpgrade()}
        </sl-card>

        <sl-details
          data-advanced="tools"
          summary=${`${this.creation ? 'Tools' : 'Allowed MCP tools'}: ${(this.flow.allowed_mcp_tools || []).length} selected`}
        >
          <sl-card>
            <div slot="header" class="card-header-title">
              <sl-icon name="tools"></sl-icon> Allowed MCP tools
            </div>
            ${
              this.flow.agent_type === 'cursor' ||
              this.flow.agent_type === 'copilot' ||
              this.flow.agent_type === 'devin' ||
              this.flow.agent_type === 'claude_code'
                ? html`<p data-host-exec-mcp-note>
                    The runner adds these tools to the
                    ${HOST_EXEC_LABELS[this.hostExecAgentType() as HostExecAgentType]}
                    CLI as the <code>preloop-flow</code> MCP server, with a
                    token scoped to this execution. The runner user's own MCP
                    servers stay available.
                  </p>`
                : nothing
            }

            <sl-input
              label="Search allowed tools"
              clearable
              maxlength="200"
              .value=${this.toolSearch}
              @sl-input=${(e: Event) =>
                this.searchTools((e.target as HTMLInputElement).value)}
              @sl-clear=${() => this.searchTools('')}
            ></sl-input>
            <div
              style="display: flex; flex-direction: column; gap: var(--sl-spacing-medium);"
            >
              ${
                builtinTools.length > 0
                  ? html`
                      <div>
                        <h5
                          style="font-weight: 600; color: var(--sl-color-neutral-700); font-size: var(--console-text-body); margin: 0 0 0.5rem 0;"
                        >
                          Built-in tools
                        </h5>
                        <div
                          style="display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: var(--sl-spacing-medium);"
                        >
                          ${builtinTools.map(
                            (t) => html`
                              <div>
                                <sl-checkbox
                                  data-builtin-tool=${t.name}
                                  .checked=${this.isToolSelected(
                                    'preloop-mcp',
                                    t.name
                                  )}
                                  @sl-change=${(e: any) =>
                                    this.handleToolToggle(
                                      'preloop-mcp',
                                      t.name,
                                      e.target.checked
                                    )}
                                  ?disabled=${t.is_supported === false}
                                >
                                  ${t.name}
                                </sl-checkbox>
                                ${
                                  t.name === DELEGATION_TOOL_NAME
                                    ? html`<p
                                        class="checkbox-help"
                                        data-delegation-tool-help
                                      >
                                        Lets this flow run another flow. It may
                                        call only the flows listed below, and an
                                        empty list means it may call nothing.
                                      </p>`
                                    : nothing
                                }
                              </div>
                            `
                          )}
                        </div>
                      </div>
                    `
                  : nothing
              }
              ${
                mcpTools.length > 0
                  ? html`
                      <div style="margin-top: var(--sl-spacing-medium);">
                        <h5
                          style="font-weight: 600; color: var(--sl-color-neutral-700); font-size: var(--console-text-body); margin: 0 0 0.5rem 0;"
                        >
                          MCP server tools
                        </h5>
                        <div
                          style="display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: var(--sl-spacing-medium);"
                        >
                          ${mcpTools.map(
                            (t) => html`
                              <sl-checkbox
                                .checked=${this.isToolSelected(
                                  'preloop-mcp',
                                  t.name
                                )}
                                @sl-change=${(e: any) =>
                                  this.handleToolToggle(
                                    'preloop-mcp',
                                    t.name,
                                    e.target.checked
                                  )}
                                ?disabled=${t.is_supported === false}
                              >
                                ${t.name}
                                <sl-badge variant="neutral" size="small"
                                  >${t.source_name || 'external'}</sl-badge
                                >
                              </sl-checkbox>
                            `
                          )}
                        </div>
                      </div>
                    `
                  : nothing
              }
              ${this.renderToolListStatus()}
              ${this.delegationToolEnabled ? this.renderCallableFlows() : nothing}
            </div>
          </sl-card>
        </sl-details>
        ${
          this.creation
            ? html`
                <sl-details summary="More options" class="more-options">
                  <sl-textarea
                    label="Description"
                    .value=${this.flow.description || ''}
                    @sl-input=${(e: Event) => this.handleInputChange('description', e)}
                    placeholder="Describe the purpose of this flow..."
                  ></sl-textarea>

                  ${this.triggerType === 'chat' ? nothing : chatOptions}
                  ${runtimeOptions} ${this.renderExtraOptions()}
                </sl-details>
              `
            : this.renderExtraOptions()
        }
        ${
          this.formError
            ? html`
                <sl-alert variant="danger" open role="alert" data-form-error>
                  <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                  <strong>Error:</strong> ${this.formError}
                  ${
                    this.revisionConflict
                      ? html`<div style="margin-top: var(--sl-spacing-small);">
                          <sl-button
                            size="small"
                            data-reload-latest
                            @click=${() =>
                              this.dispatchEvent(
                                new CustomEvent('flow-reload', {
                                  bubbles: true,
                                  composed: true,
                                })
                              )}
                          >
                            Reload latest version
                          </sl-button>
                        </div>`
                      : nothing
                  }
                </sl-alert>
              `
            : nothing
        }
        ${
          this.creation
            ? nothing
            : html`<div class="form-actions">
                <sl-button
                  variant="default"
                  @click=${this.handleCancel}
                  ?disabled=${this.isSaving}
                >
                  Cancel
                </sl-button>
                <sl-button
                  type="submit"
                  variant="primary"
                  ?disabled=${this.loadingPreset}
                  ?loading=${this.isSaving}
                >
                  ${
                    this.submitLabel ||
                    (this.flow.id ? 'Save changes' : 'Create flow')
                  }
                </sl-button>
              </div>`
        }
      </form>
    `;
  }
  private renderExtraOptions(): TemplateResult {
    return html`
      <sl-details
        data-advanced="git"
        summary=${`Advanced Git workspace: ${this.flow.git_clone_config?.enabled ? 'cloning enabled' : 'off'}`}
        .open=${Boolean(this.flow.git_clone_config?.enabled)}
      >
        <sl-card>
          <div slot="header" class="card-header-title">
            <sl-icon name="git"></sl-icon> Git clone configuration
          </div>
          <sl-checkbox
            data-git-clone-enabled
            .checked=${this.flow.git_clone_config?.enabled || false}
            @sl-change=${(e: any) =>
              this.handleGitCloneToggle(e.target.checked)}
            style="margin-bottom: var(--sl-spacing-medium);"
          >
            Enable git workspace cloning
          </sl-checkbox>
          ${
            this.flow.git_clone_config?.enabled
              ? nothing
              : html`<p class="checkbox-help" data-git-clone-off-help>
                  ${GIT_CLONE_OFF_HELP}
                </p>`
          }
          ${
            !this.flow.git_clone_config?.enabled &&
            this.flow.git_clone_config?.repositories?.length
              ? html`<p class="checkbox-help" data-disabled-repositories-help>
                  Saving with cloning disabled clears the saved repository list.
                  Re-enable before saving to keep these entries.
                </p>`
              : nothing
          }
          ${
            this.flow.git_clone_config?.enabled
              ? html`
                  ${this.renderGitRepositories()}
                  <div
                    class="form-grid"
                    style="margin-top: var(--sl-spacing-medium);"
                  >
                    <sl-input
                      label="Git author name"
                      placeholder="Preloop"
                      .value=${this.flow.git_clone_config?.git_user_name || ''}
                      @sl-input=${(e: any) => {
                        this.flow.git_clone_config = {
                          ...this.flow.git_clone_config,
                          git_user_name: e.target.value,
                        };
                      }}
                    ></sl-input>

                    <sl-input
                      label="Git author email"
                      placeholder="git@preloop.ai"
                      .value=${this.flow.git_clone_config?.git_user_email || ''}
                      @sl-input=${(e: any) => {
                        this.flow.git_clone_config = {
                          ...this.flow.git_clone_config,
                          git_user_email: e.target.value,
                        };
                      }}
                    ></sl-input>

                    <sl-input
                      label="Source branch (optional)"
                      data-git="source_branch"
                      .value=${this.flow.git_clone_config?.source_branch || ''}
                      help-text=${SOURCE_BRANCH_HELP}
                      @sl-input=${(e: any) => {
                        this.flow.git_clone_config = {
                          ...this.flow.git_clone_config,
                          source_branch: e.target.value,
                        };
                        this.requestUpdate();
                      }}
                    ></sl-input>
                    ${this.renderPinnedBranchWarning()}

                    <div style="grid-column: 1 / -1;">
                      <sl-checkbox
                        data-git="create_pull_request"
                        .checked=${
                          this.flow.git_clone_config?.create_pull_request ||
                          false
                        }
                        @sl-change=${(e: any) => {
                          this.flow.git_clone_config = {
                            ...this.flow.git_clone_config,
                            create_pull_request: e.target.checked,
                          };
                          this.requestUpdate();
                        }}
                      >
                        Create a pull or merge request on commit
                      </sl-checkbox>
                      <p class="checkbox-help" data-pr-options-hint>
                        Enables PR review and CI follow-up, and the issue
                        comment when an issue event triggers this flow.
                      </p>
                    </div>
                  </div>
                `
              : nothing
          }
        </sl-card>
      </sl-details>

      ${this.opensPullRequest ? this.renderFeedbackControls() : nothing}
      ${
        this.showsIssueCommentOption
          ? html`
              <sl-details
                data-advanced="notifications"
                summary=${`Advanced notifications: ${this.flow.notifications?.on_success?.comment_on_trigger_issue ? 'issue comment enabled' : 'off'}`}
                .open=${Boolean(this.flow.notifications?.on_success?.comment_on_trigger_issue)}
              >
                <sl-card data-notifications-card>
                  <div slot="header" class="card-header-title">
                    <sl-icon name="bell"></sl-icon> Notifications
                  </div>
                  <p class="notifications-help">
                    Tell someone when this flow opens a pull request. The
                    comment goes on the issue that triggered the run. Failed
                    executions always appear on Overview.
                  </p>
                  <sl-checkbox
                    data-notification="on_success_comment"
                    .checked=${
                      this.flow.notifications?.on_success
                        ?.comment_on_trigger_issue || false
                    }
                    @sl-change=${(e: any) =>
                      this.handleSuccessCommentToggle(e.target.checked)}
                  >
                    Comment on the triggering issue when a pull request is
                    opened
                  </sl-checkbox>
                </sl-card>
              </sl-details>
            `
          : nothing
      }

      <sl-details
        data-advanced="limits"
        summary=${`Advanced limits: ${this.flow.max_budget == null ? 'no spend limit' : '$' + this.flow.max_budget + ' per run'}, ${this.flow.max_iterations == null ? 'no model-call limit' : this.flow.max_iterations + ' model calls'}${this.flow.max_total_tokens == null ? '' : ', ' + this.flow.max_total_tokens.toLocaleString('en-US') + ' tokens'}`}
        .open=${Boolean(this.flow.timeout_seconds != null || this.flow.approval_window_seconds != null || this.flow.max_budget != null || this.flow.max_iterations != null || this.flow.max_total_tokens != null)}
      >
        <sl-card>
          <div slot="header" class="card-header-title">
            <sl-icon name="shield"></sl-icon> Execution limits and safety
          </div>
          <div class="form-grid">
            <sl-input
              type="number"
              name="timeout_seconds"
              label="Execution timeout (seconds)"
              min=${FLOW_TIMEOUT_MIN_SECONDS}
              max=${FLOW_TIMEOUT_MAX_SECONDS}
              step="1"
              placeholder="Deployment default"
              help-text=${`Maximum duration of one execution: ${FLOW_TIMEOUT_MIN_SECONDS}–${FLOW_TIMEOUT_MAX_SECONDS} seconds (1 minute–24 hours). Leave blank to use the deployment default.`}
              .value=${this.flow.timeout_seconds == null ? '' : String(this.flow.timeout_seconds)}
              @sl-input=${(e: Event) => this.handleInputChange('timeout_seconds', e)}
            ></sl-input>

            <!-- The approval window is the other half of the timeout: how
                 long a human has to answer a question this flow asks. While
                 the question is outstanding the run is parked, so this time
                 does not spend the execution timeout above. -->
            <div class="approval-window-field">
              <sl-input
                type="number"
                name="approval_window_amount"
                label="Approval window"
                min="1"
                step="1"
                placeholder="Inherit"
                .value=${
                  this.approvalWindowAmount == null
                    ? ''
                    : String(this.approvalWindowAmount)
                }
                @sl-input=${this.handleApprovalWindowAmountChange}
              ></sl-input>
              <sl-select
                name="approval_window_unit"
                label="Unit"
                .value=${this.approvalWindowUnit}
                @sl-change=${this.handleApprovalWindowUnitChange}
              >
                ${APPROVAL_WINDOW_UNITS.map(
                  (unit) =>
                    html`<sl-option value=${unit.value}
                      >${unit.label}</sl-option
                    >`
                )}
              </sl-select>
            </div>
            <notification-policy
              scope="flow"
              .value=${this.flow.notifications?.notification_policy ?? null}
              @policy-change=${(e: CustomEvent) => {
                this.flow = {
                  ...this.flow,
                  notifications: {
                    ...this.flow.notifications,
                    notification_policy: e.detail,
                  },
                };
              }}
            ></notification-policy>
            <approval-readiness compact></approval-readiness>
            <p class="approval-window-help">
              Choose 5 minutes to 30 days. The execution timeout is paused while
              the run is parked. Leave blank to use each request's route, then
              the account setting.
            </p>
            <answer-window
              scope="flow"
              .seconds=${this.composedApprovalWindowSeconds()}
            ></answer-window>

            <sl-input
              type="number"
              label="Spend limit per run (USD)"
              data-field="max_budget"
              min="0.01"
              step="0.01"
              placeholder="No limit"
              help-text="The run stops when its estimated model spend reaches this amount. Leave blank for no limit."
              .value=${this.flow.max_budget == null ? '' : String(this.flow.max_budget)}
              @sl-input=${(e: Event) => this.handleInputChange('max_budget', e)}
            ></sl-input>
            ${
              this.flow.agent_type === 'cursor'
                ? html`<p class="notifications-help" data-cursor-limits-note>
                    ${CURSOR_METERING_NOTE}
                  </p>`
                : nothing
            }

            <sl-input
              type="number"
              label="Maximum model calls per run"
              data-field="max_iterations"
              min="1"
              step="1"
              placeholder="No limit"
              help-text="The run stops after this many model requests (agent iterations). Leave blank for no limit."
              .value=${
                this.flow.max_iterations == null
                  ? ''
                  : String(this.flow.max_iterations)
              }
              @sl-input=${(e: Event) =>
                this.handleInputChange('max_iterations', e)}
            ></sl-input>

            <sl-input
              type="number"
              label="Maximum tokens per run"
              data-field="max_total_tokens"
              min="1"
              step="1"
              placeholder="No limit"
              help-text="The run stops when its input and output tokens reach this number. Cached input counts. Leave blank for no limit."
              .value=${
                this.flow.max_total_tokens == null
                  ? ''
                  : String(this.flow.max_total_tokens)
              }
              @sl-input=${(e: Event) =>
                this.handleInputChange('max_total_tokens', e)}
            ></sl-input>
          </div>
        </sl-card>
      </sl-details>

      <sl-details
        data-advanced="result-schema"
        summary=${`Result schema: ${this.resultSchemaText.trim() ? (this.flow.validate_result === false ? 'set, not checked' : 'checked at capture') : 'none'}`}
        .open=${Boolean(this.resultSchemaText.trim())}
      >
        <sl-card>
          <div slot="header" class="card-header-title">
            <sl-icon name="braces"></sl-icon> Result schema
          </div>
          <p class="notifications-help">
            Optional JSON Schema (draft 2020-12, up to 64 KiB) for the
            result.json the agent writes. When it is checked, a run whose result
            does not match ends Failed with the category "result schema invalid"
            and the errors are listed on the execution. The result is still
            stored. Leave blank for no check.
          </p>
          <sl-textarea
            data-field="result_schema"
            label="Schema (JSON)"
            rows="8"
            resize="auto"
            placeholder='{"type": "object", "required": ["status", "verdict"]}'
            .value=${this.resultSchemaText}
            @sl-input=${(e: Event) => {
              this._resultSchemaText = (e.target as HTMLTextAreaElement).value;
            }}
          ></sl-textarea>
          <sl-checkbox
            data-field="validate_result"
            .checked=${this.flow.validate_result !== false}
            ?disabled=${!this.resultSchemaText.trim()}
            @sl-change=${(e: Event) => {
              this.flow = {
                ...this.flow,
                validate_result: (e.target as HTMLInputElement).checked,
              };
            }}
          >
            Validate result
          </sl-checkbox>
        </sl-card>
      </sl-details>
    `;
  }
}
