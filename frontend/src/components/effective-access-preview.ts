import { approvalRouteLabel } from '../utils/approval-route-label';
import {
  LitElement,
  css,
  html,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { ApiError, fetchWithAuth, isTokenRefresh } from '../api';
import { hasPermission } from '../permissions';
import { currentConsoleSession } from '../console-session';
import {
  getConsolePreferences,
  isNewConsole,
  subscribeConsolePreferences,
} from '../utils/console-preferences';
import {
  blankValues,
  example,
  fieldLabel,
  INPUT_TYPES,
  missingMessage,
  missingRequired,
  sampleArguments,
  type ArgumentType,
  type SampleValue,
  type SampleSchema,
} from './preview-arguments';
import { REST_API_PREFIX } from '../api-path';
import type { SetInput } from '../services/tool-sets';
import consoleStyles from '../styles/console-styles.css?inline';

export { sampleArguments } from './preview-arguments';

export type PreviewSubjectKind =
  'member' | 'agent' | 'client' | 'invitee' | 'key';

export interface PlannedAccess {
  tool_set_id?: string | null;
  no_tools?: boolean;
  team_ids?: string[];
}

/** A member id, an agent id, or `<member id>:<client id>` for a client. */
export interface PreviewSubject {
  kind: PreviewSubjectKind;
  id: string;
}

export type PreviewOutcome =
  'allowed' | 'approval_required' | 'blocked' | 'indeterminate';

export interface PreviewStage {
  key: string;
  label: string;
  outcome: 'pass' | 'approval' | 'block' | 'unknown';
  detail: string;
}

export interface PreviewAssignment {
  source: 'member' | 'team' | 'agent' | 'client';
  label: string;
  tool_set_id: string;
  tool_set_name: string;
  inherited: boolean;
  proposed: boolean;
}

export interface EffectiveAccess {
  outcome: PreviewOutcome;
  scope: 'saved' | 'proposed';
  controlling: PreviewStage | null;
  stages: PreviewStage[];
  assignments: PreviewAssignment[];
  credential: {
    preloop?: string;
    upstream?: {
      mode: string;
      auth_type: string;
      credential_kind?: 'key' | 'oauth';
    };
  };
  approval_route: {
    workflow_id: string | null;
    workflow_name: string | null;
  } | null;
  unknowns: string[];
  rule?: {
    id: string;
    description: string | null;
    action: 'allow' | 'deny' | 'require_approval';
    priority: number;
  } | null;
  signin?: { server_id: string; server_name: string; pending: boolean }[];
  if_signed_in?: PreviewOutcome | null;
}

interface Choice {
  kind: string;
  id: string;
  name: string;
  detail: string;
}

interface Choices {
  subjects: Choice[];
  tools: Choice[];
}

export interface DraftCall {
  tool_id: string;
  arguments: Record<string, unknown>;
  schema_revision: string;
}

export type TestDraft = (
  call: DraftCall,
  signal: AbortSignal
) => Promise<{ preview: EffectiveAccess; before?: PreviewOutcome | null }>;

/** Reuse the current account's tool labels while checking for visibility changes. */
export function readPreviewChoices(
  signal?: AbortSignal,
  toolsOnly = false
): {
  hit?: { value: Choices };
  refresh: Promise<Choices>;
} {
  const read = async (abort?: AbortSignal): Promise<Choices> => {
    const response = await fetchWithAuth(
      `${REST_API_PREFIX}/effective-access/choices${toolsOnly ? '?tools_only=true' : ''}`,
      { signal: abort }
    );
    if (!response.ok)
      throw new ApiError('Could not load tools.', response.status);
    return response.json();
  };
  const cache = isNewConsole() && currentConsoleSession()?.cache;
  return cache
    ? cache.read(
        {
          resource: toolsOnly
            ? 'effective-access-tools'
            : 'effective-access-choices',
        },
        read,
        signal
      )
    : { refresh: read(signal) };
}

/** Only the evaluator can predict a hypothetical sign-in. */
export function afterSignIn(result: EffectiveAccess): EffectiveAccess | null {
  const outcome = result.if_signed_in;
  if (
    result.credential.upstream?.mode === 'service' ||
    !outcome ||
    !result.signin?.length ||
    result.controlling?.key !== 'credential'
  )
    return null;
  if (result.outcome === 'blocked' && result.signin.some((s) => s.pending))
    return null;
  const wanted = {
    blocked: 'block',
    indeterminate: 'unknown',
    approval_required: 'approval',
    allowed: null,
  }[outcome];
  return {
    ...result,
    outcome,
    controlling:
      result.stages.find(
        (s) => s.key !== 'credential' && s.outcome === wanted
      ) ?? null,
    credential: {
      ...result.credential,
      upstream: {
        mode: 'member',
        auth_type: result.credential.upstream?.auth_type ?? 'none',
      },
    },
    if_signed_in: null,
  };
}

/** The four outcome words, in the runtime's priority order. */
export const OUTCOME_WORD = {
  blocked: 'Refused',
  indeterminate: 'Cannot tell yet',
  approval_required: 'Held',
  allowed: 'Allowed',
} as const satisfies Record<PreviewOutcome, string>;

const STAGE_WORD: Record<PreviewStage['outcome'], string> = {
  pass: 'Lets it through',
  approval: 'Holds it for a decision',
  block: 'Refuses it',
  unknown: 'Cannot tell',
};

/** Use only the server's visible rule and the interactive member's own connection. */
export function previewActions(
  result: EffectiveAccess,
  subject: PreviewSubject | null
) {
  const session = currentConsoleSession();
  if (!session?.enabled) return nothing;
  const { effectivePerson } = session.cache.scope;
  const own =
    subject?.kind === 'member' &&
    subject.id === effectivePerson &&
    !getConsolePreferences().impersonating;
  const signIn =
    own &&
    result.controlling?.key === 'credential' &&
    result.if_signed_in !== 'blocked' &&
    result.signin?.find((s) => !s.pending);
  const rule = hasPermission(session.permissions, 'view_tools') && result.rule;
  if (!rule && !signIn) return nothing;
  return html`<div class="links">
    ${
      rule
        ? html`<details>
            <summary>See rule</summary>
            <span
              >${rule.description || 'Access rule'} ·
              ${{ allow: 'Allow', deny: 'Refuse', require_approval: 'Hold for approval' }[rule.action]}
              · Priority ${rule.priority}</span
            >
            ${hasPermission(session.permissions, 'manage_tools') ? html`<a href=${`/console/rules?rule=${encodeURIComponent(rule.id)}`} target="_blank" rel="noopener">Open in Rules</a>` : nothing}
          </details>`
        : nothing
    }
    ${signIn ? html`<a href=${`/console/tools?setup=mcp&setup_service=${encodeURIComponent(signIn.server_id)}`} target="_blank" rel="noopener">Sign in to ${signIn.server_name}</a>` : nothing}
  </div>`;
}

/** Preserve the original free-form editor in the classic grant wizard. */
function legacyArguments(
  values: readonly SampleValue[]
): Record<string, unknown> {
  const args: Record<string, unknown> = {};
  for (const { name, value } of values) {
    const key = name.trim();
    if (!key) continue;
    const text = value.trim();
    let parsed: unknown = value;
    if (/^(-?\d+(\.\d+)?|true|false|null)$/.test(text) || /^[[{]/.test(text)) {
      try {
        parsed = JSON.parse(text);
      } catch {
        parsed = value;
      }
    }
    args[key] = parsed;
  }
  return args;
}

/** `issue_refund` reads "Issue refund"; a server adds "on Payments". */
export function callPhrase(tool: string, server = ''): string {
  const words = tool.replace(/[_-]+/g, ' ').trim();
  const phrase = words.charAt(0).toUpperCase() + words.slice(1);
  return server ? `${phrase} on ${server}` : phrase;
}

// The existing wire mode covers personal and explicitly assigned members.
// Only a successful credential stage identifies the latter.
export function assignedMember(result: EffectiveAccess): boolean {
  const upstream = result.credential.upstream;
  return (
    upstream?.mode === 'member' &&
    result.stages.some(
      (stage) =>
        stage.key === 'credential' &&
        stage.outcome === 'pass' &&
        stage.detail === `Assigned member ${upstream.auth_type} connection`
    )
  );
}

/** Whose provider sign-in a call would use, in plain words. */
export function signInPhrase(result: EffectiveAccess): string {
  const upstream = result.credential.upstream;
  switch (upstream?.mode) {
    case 'member':
      return assignedMember(result)
        ? 'It uses the assigned member’s sign-in.'
        : 'It uses the caller’s own sign-in.';
    case 'owner':
      return 'It uses the owner’s sign-in through a legacy assignment.';
    case 'service':
      if (upstream.credential_kind === 'key')
        return upstream.auth_type === 'bearer'
          ? 'It uses a dedicated bearer token.'
          : 'It uses a dedicated API key.';
      if (upstream.credential_kind === 'oauth')
        return 'It uses a dedicated provider account.';
      return 'It uses a dedicated service connection.';
    case 'shared':
      return 'It uses the server’s shared connection.';
    case 'pending_signin':
      return 'It needs the caller to sign in first.';
    default:
      return upstream?.auth_type && upstream.auth_type !== 'none'
        ? 'No provider sign-in is set up yet.'
        : 'No provider sign-in is used.';
  }
}

/** The first deciding check, without internal stage names. */
export function decidingPhrase(preview: EffectiveAccess): string {
  const stage = preview.controlling;
  if (!stage) return '';
  if (stage.key === 'tool_set') {
    const [set, rest = ''] = stage.detail.split(': ');
    if (rest.startsWith('Outside selection')) return `Outside ${set}`;
    if (rest.startsWith('Read-only')) return `${set} is read-only`;
    if (rest.startsWith('Tool set disabled')) return `${set} is turned off`;
    return stage.outcome === 'block'
      ? `${set} refuses this tool`
      : `${set} holds this tool`;
  }
  return stage.detail.replace(/\.$/, '');
}

function sentence(text: string): string {
  const trimmed = text.trim();
  if (!trimmed) return '';
  return /[.!?]$/.test(trimmed) ? trimmed : `${trimmed}.`;
}

/** Who would be asked about a held call. Only a known workflow is named. */
export function reviewerPhrase(result: EffectiveAccess): string {
  if (result.outcome !== 'approval_required') return 'No one would be asked.';
  const name = result.approval_route?.workflow_name;
  return name
    ? `${approvalRouteLabel(name)} would be asked.`
    : 'The reviewer is not known yet.';
}

/**
 * One sentence per call, outcome first: what decides it, whose sign-in it
 * uses and who would be asked. The outcome word itself is the chip.
 */
export function outcomeSentence(result: EffectiveAccess): string {
  const deciding = decidingPhrase(result);
  switch (result.outcome) {
    case 'allowed':
      return [signInPhrase(result), reviewerPhrase(result)].join(' ');
    case 'approval_required':
      return [sentence(deciding), signInPhrase(result), reviewerPhrase(result)]
        .filter(Boolean)
        .join(' ');
    case 'blocked':
      return sentence(deciding) || 'A check refuses it before it runs.';
    default:
      return (
        sentence(deciding) ||
        sentence(result.unknowns[0] ?? '') ||
        'There is not enough to decide yet.'
      );
  }
}

/**
 * Test a call: predicts what the runtime would decide for one caller and one
 * tool, without calling the tool, saving anything or starting an approval.
 *
 * Hosts set `.subject` (and `.subjectName`) for the person, agent or client
 * the host grants access to; without it the block offers a "Who" picker.
 * With `.toolId` as well the result follows the host's draft and refreshes
 * whenever `subject`, `toolId`, `toolSetId`, `arguments`, `proposed` or
 * `assign` change. Without `.toolId` the person picks a tool and sample
 * values. Set `collapsed` to start as a single secondary "Test a call"
 * button so the host keeps its own primary.
 *
 * Any change to an input clears the previous result at once and ignores
 * replies to earlier requests, so an outdated answer is never shown.
 */
@customElement('effective-access-preview')
export class EffectiveAccessPreview extends LitElement {
  /** A held proposal can only be evaluated by its owner-bound server route. */
  @property({ attribute: false }) heldReview: {
    request_id: string;
    plan?: boolean;
    digest: string;
    revision: string;
  } | null = null;
  @property({ attribute: false }) subject: PreviewSubject | null = null;
  @property({ attribute: false }) invitee: PlannedAccess | null = null;
  /** A key review must never fall back to selecting another caller. */
  @property({ attribute: false }) fixedCaller = false;
  /** Display name of `subject`, used in the heading. */
  @property({ attribute: false }) subjectName = '';
  @property({ attribute: false }) toolSetId = '';
  @property({ attribute: false }) toolId = '';
  /** Display name of `toolId`, used in the sentence. */
  @property({ attribute: false }) toolName = '';
  @property({ attribute: false }) arguments: Record<string, unknown> = {};
  /** Unsaved settings for `toolSetId`; validated by the server like a save. */
  @property({ attribute: false }) keyBinding = false;
  /** The reviewed request owns the identity, scope and comparison. */
  @property({ attribute: false }) testDraft?: TestDraft;
  @property({ attribute: false }) proposed: SetInput | null = null;
  /** Preview the subject as directly assigned to `toolSetId`. */
  @property({ attribute: false }) assign = false;
  /** Start closed behind a secondary "Test a call" button. */
  @property({ type: Boolean, reflect: true }) collapsed = false;

  @state() private open = false;
  @state() private result: EffectiveAccess | null = null;
  @state() private error = '';
  /** Sample fields the last Test found missing; cleared on edit. */
  @state() private invalid: number[] = [];
  @state() private noAccess = false;
  @state() private loading = false;
  @state() private choices: Choices | null = null;
  @state() private pickedSubject = '';
  @state() private pickedTool = '';
  @state() private values: SampleValue[] = [];
  private lastRun: (() => void) | null = null;

  private request = 0;
  @state() private saved: EffectiveAccess | null = null;
  private beforeOutcome?: PreviewOutcome | null;
  @state() private schema: SampleSchema | null = null;
  @state() private schemaLoading = false;
  @state() private schemaFailed = false;
  private choiceRead?: AbortController;
  private schemaRead?: AbortController;
  private previewRead?: AbortController;
  private release?: () => void;
  private unsubscribe?: () => void;
  private inputKey = '';
  private changedDraft = false;
  private modern = false;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      .problem {
        margin: var(--sl-spacing-small) 0;
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
        border-left: 3px solid var(--sl-color-danger-600);
        background: color-mix(
          in srgb,
          var(--sl-color-danger-500) 10%,
          transparent
        );
        color: var(--sl-color-danger-800);
        border-radius: var(--sl-border-radius-small);
      }
      [aria-invalid='true'] {
        border-color: var(--sl-color-danger-600);
        box-shadow: 0 0 0 1px var(--sl-color-danger-600);
      }
      :host {
        display: block;
        overflow-wrap: anywhere;
        font-size: var(--console-text-body, 0.875rem);
      }
      :host,
      label,
      .field,
      .values,
      .fields,
      .value-row,
      .result,
      .headline > *,
      dd {
        min-width: 0;
      }
      form {
        display: grid;
        gap: 0.75rem;
        grid-template-columns: repeat(auto-fit, minmax(min(14rem, 100%), 1fr));
        align-items: start;
        margin-block-end: 0.75rem;
      }
      label,
      .field {
        display: grid;
        gap: 0.25rem;
        align-content: start;
        grid-template-columns: minmax(0, 1fr);
        color: var(--console-meta-color);
        font-size: var(--console-text-meta, 0.8125rem);
      }
      select,
      input {
        min-width: 0;
        min-height: 2.25rem;
        box-sizing: border-box;
        font: inherit;
        font-size: var(--console-text-body, 0.875rem);
        color: var(--sl-input-color);
        background: transparent;
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium, 4px);
        padding: 0.375rem 0.5rem;
      }
      form > label:only-of-type {
        grid-column: 1 / -1;
      }
      .values {
        grid-template-columns: minmax(0, 1fr);
        grid-column: 1 / -1;
        display: grid;
        gap: 0.5rem;
      }
      .value-row {
        display: grid;
        grid-template-columns: minmax(0, 1fr) minmax(0, 2fr) auto;
        gap: 0.5rem;
        align-items: center;
      }
      .fields {
        display: grid;
        gap: var(--sl-spacing-small);
        grid-template-columns: repeat(auto-fit, minmax(min(13rem, 100%), 1fr));
      }
      .typed {
        grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) auto;
        align-items: end;
      }
      .typed > input:first-child {
        grid-column: 1 / -1;
      }
      .loading {
        display: block;
        height: 2.25rem;
        border-radius: var(--sl-border-radius-medium);
        background: var(--console-hover-tint);
      }
      .actions {
        grid-column: 1 / -1;
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 0.5rem 1rem;
      }
      .meta,
      .scope {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta, 0.8125rem);
      }
      .result {
        display: grid;
        gap: 0.5rem;
        padding-block: 0.75rem;
        border-top: 1px solid var(--console-hairline);
      }
      .headline {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: 0.25rem 0.5rem;
        margin: 0;
      }
      .links {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        font-size: var(--console-text-meta);
      }
      .links a {
        color: var(--console-link-color);
      }
      .headline sl-badge {
        align-self: center;
      }
      details summary {
        cursor: pointer;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta, 0.8125rem);
      }
      dl {
        display: grid;
        grid-template-columns: minmax(0, max-content) minmax(0, 1fr);
        gap: 0.25rem 1rem;
        margin: 0.5rem 0 0;
      }
      dt {
        color: var(--console-meta-color);
      }
      dd {
        margin: 0;
      }
      ol,
      ul {
        margin: 0;
        padding-inline-start: 1.25rem;
      }
      @media (max-width: 767px) {
        dl {
          grid-template-columns: 1fr;
        }
        dd {
          margin-block-end: 0.25rem;
        }
        .value-row {
          grid-template-columns: 1fr;
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        .links a {
          display: flex;
          min-height: 44px;
          align-items: center;
        }
        details summary {
          box-sizing: border-box;
          min-height: 44px;
          padding-block: var(--sl-spacing-medium);
        }
        sl-button::part(base) {
          align-items: center;
        }
        select,
        input,
        sl-button::part(base) {
          min-height: 44px;
        }
      }
    `,
  ];

  /** Preselect a subject in the picker and open the block. */
  chooseSubject(subject: PreviewSubject): void {
    this.pickedSubject = `${subject.kind}|${subject.id}`;
    this.open = true;
    this.invalidate();
    void this.ensureChoices();
  }

  /** Preselect a tool, with its inputs, and leave who calls it open. */
  chooseTool(toolId: string): void {
    this.wantedTool = toolId;
    this.open = true;
    if (this.choices) this.takeWantedTool();
    else void this.ensureChoices();
  }

  private wantedTool = '';
  private takeWantedTool(): void {
    const id = this.wantedTool;
    this.wantedTool = '';
    if (!id) return;
    if (this.choices?.tools.some((tool) => tool.id === id))
      void this.selectTool(id);
    else this.error = 'This tool cannot be tested here. Choose another tool.';
  }

  /** Whether the host drives the whole call (subject and tool). */
  private get composed(): boolean {
    return !!this.subject && !!this.toolId;
  }

  private get expanded(): boolean {
    return !this.collapsed || this.open;
  }

  connectedCallback(): void {
    super.connectedCallback();
    this.modern = isNewConsole();
    this.release = currentConsoleSession()?.cache.onDispose(this.deny);
    window.addEventListener('auth-change', this.onAuth);
    this.unsubscribe = subscribeConsolePreferences(() => {
      if (this.modern !== isNewConsole()) this.deny();
    });
    if (!this.composed && this.expanded) void this.ensureChoices();
  }

  private onAuth = (event: Event): void => {
    if (!isTokenRefresh(event)) this.deny();
  };

  disconnectedCallback(): void {
    this.release?.();
    this.unsubscribe?.();
    window.removeEventListener('auth-change', this.onAuth);
    this.clear();
    super.disconnectedCallback();
  }

  private clear(): void {
    this.choiceRead?.abort();
    this.schemaRead?.abort();
    this.invalidate();
    this.choices = null;
    this.schema = null;
    this.schemaFailed = false;
    this.schemaLoading = false;
    this.pickedTool = this.pickedSubject = '';
    this.values = [];
  }

  private deny = (): void => {
    if (this.noAccess) return;
    this.clear();
    this.dispatchEvent(new CustomEvent('preview-denied'));
    this.noAccess = true;
  };

  protected willUpdate(changed: PropertyValues<this>): void {
    const key = JSON.stringify([
      this.subject,
      this.invitee,
      this.fixedCaller,
      this.heldReview,
      this.toolId,
      this.toolSetId,
      this.arguments,
      this.proposed,
      this.assign,
      this.keyBinding,
    ]);
    this.changedDraft = key !== this.inputKey;
    if (!this.changedDraft) return;
    this.inputKey = key;
    if (changed.has('toolId') && this.toolId) this.clear();
    else this.invalidate();
  }

  protected updated(changed: PropertyValues<this>): void {
    this.toggleAttribute('open', this.expanded);
    if (!this.expanded || this.noAccess) return;
    if (!this.composed && changed.get('toolId')) void this.ensureChoices();
    if (this.composed && this.changedDraft) this.testComposed();
  }

  /** Drop the shown result and any reply still on its way. */
  private invalidate(): void {
    this.previewRead?.abort();
    this.request++;
    this.saved = null;
    this.beforeOutcome = null;
    this.lastRun = null;
    this.result = null;
    this.loading = false;
    if (!this.noAccess) this.error = '';
  }

  private testComposed(): void {
    void this.run(this.subject!, this.toolId, this.arguments);
  }

  private async ensureChoices(): Promise<void> {
    if (this.choices || this.noAccess) return;
    this.choiceRead?.abort();
    const { signal } = (this.choiceRead = new AbortController());
    this.error = '';
    try {
      const { hit, refresh } = readPreviewChoices(
        signal,
        !!this.testDraft || this.keyBinding || this.subject?.kind === 'key'
      );
      if (hit) this.choices = hit.value;
      const choices = await refresh;
      if (signal.aborted) return;
      this.choices = choices;
      if (this.wantedTool) this.takeWantedTool();
      else if (
        this.pickedTool &&
        !choices.tools.some((t) => t.id === this.pickedTool)
      )
        void this.selectTool('');
      if (!this.subject && this.pickedSubject && !this.pickedSubjectValue()) {
        this.pickedSubject = '';
        this.invalidate();
      }
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof ApiError && [401, 403].includes(error.status))
        this.deny();
      else this.error = 'Could not load the tools to test.';
    }
  }

  private async selectTool(id: string): Promise<void> {
    this.schemaRead?.abort();
    this.invalidate();
    this.invalid = [];
    const tool = this.choices?.tools.find((t) => t.id === id);
    this.pickedTool = tool?.id ?? '';
    if (!this.modern) return;
    this.schema = null;
    this.schemaFailed = false;
    this.schemaLoading = !!tool;
    this.values = [];
    if (!tool) return;
    const { signal } = (this.schemaRead = new AbortController());
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/effective-access/schema?tool_id=${encodeURIComponent(tool.id)}`,
        { signal, cache: 'no-store' }
      );
      if (signal.aborted) return;
      if ([401, 403].includes(response.status)) return this.deny();
      if (!response.ok) throw new Error();
      const schema: SampleSchema = await response.json();
      if (signal.aborted) return;
      this.values = blankValues(schema);
      this.schema = schema;
    } catch {
      if (!signal.aborted) this.schemaFailed = true;
    } finally {
      if (!signal.aborted) this.schemaLoading = false;
    }
  }

  /** Compare the same call against saved and proposed scope, never an invented member. */
  private async run(
    subject: PreviewSubject | null,
    toolId: string,
    args: Record<string, unknown>
  ): Promise<void> {
    this.invalidate();
    if (
      this.noAccess ||
      (!subject && !this.testDraft) ||
      (subject?.kind === 'invitee' && !this.invitee)
    )
      return;
    const ticket = this.request;
    const { signal } = (this.previewRead = new AbortController());
    this.lastRun = () => void this.run(subject, toolId, args);
    this.loading = true;
    const compare =
      this.modern &&
      !this.composed &&
      !this.keyBinding &&
      subject?.kind !== 'invitee' &&
      (this.assign || !!this.proposed);
    const check = async (saved: boolean): Promise<EffectiveAccess> => {
      const held = this.heldReview;
      const response = await fetchWithAuth(
        held
          ? `${REST_API_PREFIX}/agent/${held.plan ? 'plans' : 'holds'}/${encodeURIComponent(held.request_id)}/preview`
          : `${REST_API_PREFIX}/effective-access/preview`,
        {
          method: 'POST',
          signal,
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(
            held
              ? {
                  digest: held.digest,
                  revision: held.revision,
                  tool_id: toolId,
                  arguments: args,
                  schema_revision: this.schema?.revision,
                }
              : {
                  subject,
                  ...(subject?.kind === 'invitee'
                    ? { invitee: this.invitee }
                    : {}),
                  tool_id: toolId,
                  arguments: args,
                  schema_revision: this.schema?.revision,
                  tool_set_id: saved ? null : this.toolSetId || null,
                  proposed: saved ? null : this.proposed,
                  assign: !saved && this.assign,
                  ...(!saved && this.keyBinding ? { key_binding: true } : {}),
                }
          ),
        }
      );
      if (!response.ok) throw new ApiError('Preview failed.', response.status);
      return response.json();
    };
    try {
      if (this.testDraft) {
        if (!this.schema) throw new Error();
        const row = await this.testDraft(
          {
            tool_id: toolId,
            arguments: args,
            schema_revision: this.schema.revision,
          },
          signal
        );
        if (ticket !== this.request) return;
        this.beforeOutcome = row.before;
        this.result = row.preview;
        return;
      }
      const [result, saved] = await Promise.all([
        check(false),
        compare ? check(true) : null,
      ]);
      if (ticket !== this.request) return;
      if (this.keyBinding && result.scope !== 'proposed') throw new Error();
      this.result = result;
      this.saved = result.scope === 'proposed' ? saved : null;
    } catch (error) {
      if (ticket !== this.request) return;
      const status = error instanceof ApiError ? error.status : 0;
      if ([401, 403].includes(status)) return this.deny();
      if (this.heldReview && [404, 409].includes(status)) {
        this.dispatchEvent(new CustomEvent('review-stale'));
        return;
      }
      if (status === 409 && this.schema) {
        void this.selectTool(toolId);
        this.error = 'Tool inputs changed. Review the fields and test again.';
      } else {
        this.error = 'Could not load a reliable preview.';
      }
    } finally {
      if (ticket === this.request) this.loading = false;
    }
  }

  private pickedSubjectValue(): PreviewSubject | null {
    if (this.subject || this.fixedCaller) return this.subject;
    const subject = this.choices?.subjects.find(
      (s) => `${s.kind}|${s.id}` === this.pickedSubject
    );
    return subject
      ? { kind: subject.kind as PreviewSubjectKind, id: subject.id }
      : null;
  }

  private submit(event: Event): void {
    event.preventDefault();
    if (this.composed) {
      this.testComposed();
      return;
    }
    const subject = this.pickedSubjectValue();
    if (this.loading || this.schemaLoading || this.schemaFailed) return;
    if (
      (!subject && !this.testDraft) ||
      !this.choices?.tools.some((t) => t.id === this.pickedTool)
    ) {
      this.invalidate();
      this.error =
        this.subject || this.testDraft
          ? 'Choose a tool to try a sample call.'
          : 'Choose who and which tool to test.';
      return;
    }
    this.invalidate();
    if (this.modern) {
      const missing = missingRequired(this.values, this.schema);
      if (missing.length) {
        this.invalid = missing;
        this.error = missingMessage(this.values, this.schema);
        void this.updateComplete.then(() =>
          this.renderRoot
            .querySelector<HTMLElement>(`#argument-${missing[0]}`)
            ?.focus()
        );
        return;
      }
    }
    try {
      const args = this.modern
        ? sampleArguments(this.values, this.schema)
        : legacyArguments(this.values);
      void this.run(subject, this.pickedTool, args);
    } catch (error) {
      this.error =
        error instanceof Error
          ? error.message
          : 'Supply the missing arguments.';
    }
  }

  /** Any edit makes the shown answer out of date. */
  private edit(apply: () => void): void {
    apply();
    this.invalidate();
  }

  private setValue(index: number, patch: Partial<SampleValue>): void {
    if (this.invalid.includes(index))
      this.invalid = this.invalid.filter((i) => i !== index);
    this.edit(() => {
      this.values = this.values.map((v, i) =>
        i === index ? { ...v, ...patch } : v
      );
    });
  }

  private async openBlock(): Promise<void> {
    this.open = true;
    if (this.composed) {
      this.testComposed();
      return;
    }
    const read = this.ensureChoices();
    await this.updateComplete;
    const loading = this.renderRoot.querySelector<HTMLElement>('.loading');
    if (this.modern)
      (loading ?? this.renderRoot.querySelector('select'))?.focus();
    await read;
    await this.updateComplete;
    if (
      loading &&
      this.isConnected &&
      this.modern &&
      !this.noAccess &&
      document.activeElement === document.body
    )
      this.renderRoot.querySelector('select')?.focus();
  }

  private toolLabel(id: string): string {
    if (this.toolName) return this.toolName;
    const tool = this.choices?.tools.find((t) => t.id === id);
    if (tool) return callPhrase(tool.name, tool.detail);
    const last = id.split('/').pop() ?? '';
    return last ? callPhrase(last) : 'This call';
  }

  private renderWho() {
    if (this.subject || this.fixedCaller || this.testDraft) return nothing;
    const groups: [string, string][] = [
      ['member', 'People'],
      ['agent', 'Agents'],
      ['client', 'Connected apps'],
    ];
    return html`<label
      >Who
      <select
        aria-label="Who"
        .value=${this.pickedSubject}
        @change=${(e: Event) =>
          this.edit(
            () => (this.pickedSubject = (e.target as HTMLSelectElement).value)
          )}
      >
        <option value="">Choose a person, agent or app</option>
        ${groups.map(
          ([kind, label]) =>
            html`<optgroup label=${label}>
              ${this.choices!.subjects.filter((s) => s.kind === kind).map(
                (s) =>
                  html`<option
                    value=${`${s.kind}|${s.id}`}
                    ?selected=${`${s.kind}|${s.id}` === this.pickedSubject}
                  >
                    ${s.name}
                  </option>`
              )}
            </optgroup>`
        )}
      </select>
    </label>`;
  }

  private renderValue(row: SampleValue, index: number) {
    const field = this.schema?.fields?.[index];
    const label = field ? fieldLabel(field) : `Value ${index + 1}`;
    const types = field?.types.length
      ? field.types
      : (Object.keys(INPUT_TYPES) as ArgumentType[]);
    const change = (e: Event): void =>
      this.setValue(index, { value: (e.target as HTMLInputElement).value });
    const selector =
      this.modern && types.length > 1
        ? html`<select
            aria-label=${`${label} type`}
            @change=${(e: Event) => {
              const type = (e.target as HTMLSelectElement)
                .value as ArgumentType;
              this.setValue(index, {
                type,
                value: type === 'null' ? 'null' : '',
              });
            }}
          >
            ${types.map((t) => html`<option value=${t} ?selected=${t === row.type}>${INPUT_TYPES[t]}</option>`)}
          </select>`
        : nothing;
    const input =
      row.type === 'boolean' || row.type === 'null'
        ? html`<select
            id=${`argument-${index}`}
            name=${field?.name ?? nothing}
            aria-label=${label}
            aria-required=${!!field?.required}
            aria-invalid=${this.invalid.includes(index) ? 'true' : 'false'}
            aria-describedby=${this.invalid.includes(index) && this.error ? 'preview-problem' : nothing}
            @change=${change}
          >
            <option value="" ?selected=${!row.value}>Choose a value</option>
            ${(row.type === 'boolean' ? ['true', 'false'] : ['null']).map(
              (v) =>
                html`<option value=${v} ?selected=${row.value === v}>
                  ${v}
                </option>`
            )}
          </select>`
        : html`<input
            id=${`argument-${index}`}
            name=${field?.name ?? nothing}
            aria-label=${label}
            aria-required=${!!field?.required}
            aria-invalid=${this.invalid.includes(index) ? 'true' : 'false'}
            aria-describedby=${this.invalid.includes(index) && this.error ? 'preview-problem' : nothing}
            inputmode=${row.type === 'integer' ? 'numeric' : row.type === 'number' ? 'decimal' : 'text'}
            placeholder=${field ? `e.g. ${example(field, row.type)}` : 'Value, e.g. 2400'}
            spellcheck="false"
            .value=${row.value}
            @input=${change}
          />`;
    if (field)
      return html`<div class="field">
        <label for=${`argument-${index}`}
          >${label}${field.required ? ' · required' : ''}</label
        >
        ${selector} ${input}
      </div>`;
    return html`<div class=${this.modern ? 'value-row typed' : 'value-row'}>
      <input
        aria-label=${`Value ${index + 1} name`}
        placeholder="Name, e.g. amount"
        spellcheck="false"
        .value=${row.name}
        @input=${(e: Event) => this.setValue(index, { name: (e.target as HTMLInputElement).value })}
      />
      ${selector} ${input}
      <sl-button
        size="small"
        variant="text"
        @click=${() => this.edit(() => (this.values = this.values.filter((_, j) => j !== index)))}
        >Remove</sl-button
      >
    </div>`;
  }

  private renderValues() {
    if (this.modern && !this.pickedTool) return nothing;
    if (this.schemaLoading)
      return html`<div
        class="values"
        aria-label="Loading inputs"
        aria-busy="true"
      >
        <span class="loading"></span>
      </div>`;
    if (this.schemaFailed)
      return html`<div class="values" role="alert">
        Could not check this tool’s inputs.
        <sl-button size="small" @click=${() => this.selectTool(this.pickedTool)}
          >Retry</sl-button
        >
      </div>`;
    if (this.schema?.requires_secret)
      return html`<div class="values" role="status">
        This tool needs a secret. Choose another tool to test.
      </div>`;
    const count = this.schema?.fields?.length ?? 0;
    return html`<div class="values" role="group" aria-label="Sample values">
      ${this.modern && !this.schema?.fields ? html`<span class="meta">The tool schema is unavailable. Supply the missing arguments.</span>` : nothing}
      ${
        count
          ? html`<div class="fields">
              ${this.values.slice(0, count).map((v, i) => this.renderValue(v, i))}
            </div>`
          : nothing
      }
      ${this.values.slice(count).map((v, i) => this.renderValue(v, i + count))}
      ${
        !this.schema || this.schema.additional
          ? html`<div>
              <sl-button
                size="small"
                variant="text"
                @click=${() => this.edit(() => (this.values = [...this.values, { name: '', value: '', type: 'string' }]))}
                >Add a sample value</sl-button
              >
              ${this.modern ? nothing : html`<span class="meta">Optional. Rules that look at amounts or other values need them.</span>`}
            </div>`
          : nothing
      }
      ${this.modern && (count || this.schema?.additional) ? html`<span class="meta">Use made-up values. Leave out secrets.</span>` : nothing}
    </div>`;
  }

  private renderForm() {
    if (!this.choices) {
      return this.error
        ? nothing
        : html`<div
            class="loading"
            tabindex="-1"
            aria-busy="true"
            aria-label="Loading tools"
          ></div>`;
    }
    return html`<form autocomplete="off" @submit=${this.submit}>
      ${this.renderWho()}
      <label
        >Tool
        <select
          aria-label="Tool"
          .value=${this.pickedTool}
          @change=${(e: Event) => this.selectTool((e.target as HTMLSelectElement).value)}
        >
          <option value="">Choose a tool</option>
          ${this.choices.tools.map(
            (t) =>
              html`<option value=${t.id} ?selected=${t.id === this.pickedTool}>
                ${t.detail ? `${t.detail} · ${t.name}` : t.name}
              </option>`
          )}
        </select>
      </label>
      ${this.renderValues()}
      <div class="actions">
        <sl-button
          type="submit"
          size="small"
          ?loading=${this.loading}
          ?disabled=${this.schemaLoading || this.schemaFailed || !!this.schema?.requires_secret}
          >Test a call</sl-button
        >
        ${
          this.values.length || this.result || this.error
            ? html`<sl-button
                size="small"
                variant="text"
                @click=${() => this.edit(() => (this.values = blankValues(this.schema)))}
                >Reset sample</sl-button
              >`
            : nothing
        }
        <span class="meta"
          >${this.modern ? 'No tool runs and no approval is sent.' : 'Nothing runs and nothing is saved.'}</span
        >
      </div>
    </form>`;
  }

  private renderOutcome(outcome: PreviewOutcome) {
    const label = OUTCOME_WORD[outcome];
    // Literal variants keep the console chip check able to verify each tone.
    // Allowed green, Held amber, Refused and Cannot tell yet neutral.
    switch (outcome) {
      case 'allowed':
        return html`<sl-badge
          class="chip"
          pill
          variant="success"
          data-outcome=${outcome}
          >${label}</sl-badge
        >`;
      case 'approval_required':
        return html`<sl-badge
          class="chip"
          pill
          variant="warning"
          data-outcome=${outcome}
          >${label}</sl-badge
        >`;
      default:
        return html`<sl-badge
          class="chip"
          pill
          variant="neutral"
          data-outcome=${outcome}
          >${label}</sl-badge
        >`;
    }
  }

  private renderDetail(
    result: EffectiveAccess,
    label = 'How this was decided'
  ) {
    const upstream = result.credential.upstream;
    return html`<details>
      <summary>${label}</summary>
      <dl>
        <dt>Tool set</dt>
        <dd>
          ${
            result.assignments.length
              ? result.assignments.map(
                  (a) =>
                    html`<div>
                      ${a.tool_set_name}
                      <span class="scope"
                        >${a.proposed ? 'proposed, ' : ''}${
                          a.inherited
                            ? `from ${a.source} ${a.label}`
                            : `given directly to this ${a.source}`
                        }</span
                      >
                    </div>`
                )
              : 'None given yet'
          }
        </dd>
        <dt>Preloop sign-in</dt>
        <dd>${result.credential.preloop ?? 'Not known'}</dd>
        <dt>Provider sign-in</dt>
        <dd>
          ${signInPhrase(result)}
          ${
            upstream && upstream.auth_type !== 'none'
              ? html`<span class="scope">${upstream.auth_type}</span>`
              : nothing
          }
        </dd>
        <dt>Checks in order</dt>
        <dd>
          <ol aria-label="Checks in runtime order">
            ${result.stages.map(
              (s) =>
                html`<li>
                  ${s.label}: ${STAGE_WORD[s.outcome]}
                  ${s.detail ? html`<span class="scope">${s.detail}</span>` : nothing}
                </li>`
            )}
          </ol>
        </dd>
        ${
          result.unknowns.length
            ? html`<dt>Not known here</dt>
                <dd>
                  <ul aria-label="Limits of this preview">
                    ${result.unknowns.map((u) => html`<li>${u}</li>`)}
                  </ul>
                </dd>`
            : nothing
        }
      </dl>
    </details>`;
  }

  private renderConditional(later: EffectiveAccess | null, who: string) {
    if (!later) return nothing;
    const detail = later.controlling?.detail;
    const reason =
      later.outcome === 'approval_required'
        ? [detail && sentence(detail), reviewerPhrase(later)]
            .filter(Boolean)
            .join(' ')
        : later.outcome === 'allowed'
          ? 'No reviewer.'
          : outcomeSentence(later);
    return html`<span class="headline">
      <strong>If ${who} signs in</strong>
      ${this.renderOutcome(later.outcome)}
      <span>${reason}</span>
    </span>`;
  }

  private renderResult(result: EffectiveAccess, toolId: string) {
    const later = this.modern ? afterSignIn(result) : null;
    const who =
      this.subjectName ||
      (this.subject?.kind === 'invitee' ? 'the invitee' : 'the caller');
    const saved = this.saved;
    const same =
      saved &&
      saved.outcome === result.outcome &&
      saved.if_signed_in === result.if_signed_in &&
      outcomeSentence(saved) === outcomeSentence(result) &&
      outcomeSentence(afterSignIn(saved) ?? saved) ===
        outcomeSentence(later ?? result);
    return html`<section
      class="result"
      aria-live="polite"
      aria-label="Test result"
    >
      ${
        saved && !same
          ? html`<p class="headline">
              ${this.renderOutcome(saved.outcome)}
              <strong>Saved</strong>
              <span>${outcomeSentence(saved)}</span>
              ${this.renderConditional(afterSignIn(saved), who)}
            </p>`
          : nothing
      }
      <p class="headline">
        ${this.beforeOutcome ? html`Now ${this.renderOutcome(this.beforeOutcome)} After recovery` : nothing}
        ${
          result.controlling?.key === 'requested_scope' &&
          result.outcome === 'blocked'
            ? html`<sl-badge class="chip" pill variant="neutral"
                >Outside request</sl-badge
              >`
            : this.renderOutcome(result.outcome)
        }
        <strong>${this.toolLabel(toolId)}</strong>
        ${saved ? html`<span class="scope">${same ? 'Saved and proposed' : 'Proposed'}</span>` : nothing}
        <span>${outcomeSentence(result)}</span>
      </p>
      ${this.renderConditional(later, who)}
      <span class="scope"
        >${
          result.scope === 'proposed' || this.subject?.kind === 'invitee'
            ? 'Proposed change, not saved.'
            : 'Saved access.'
        }
        ${this.modern && result.scope === 'saved' && this.proposed ? result.unknowns.find((u) => u.includes('not assigned')) : nothing}
        Nothing ran. The provider still decides its own access.</span
      >
      ${this.modern ? previewActions(result, this.pickedSubjectValue()) : nothing}
      ${saved ? this.renderDetail(saved, 'Saved checks') : nothing}
      ${this.renderDetail(result, saved ? 'Proposed checks' : 'How this was decided')}
    </section>`;
  }

  render() {
    if (this.noAccess) {
      return html`<p class="meta">
        You cannot test a call here. An account admin can review your access.
      </p>`;
    }
    if (!this.expanded) {
      return html`<sl-button size="small" @click=${this.openBlock}
        >${this.heldReview ? 'Try another call' : 'Test a call'}</sl-button
      >`;
    }
    const toolId = this.composed ? this.toolId : this.pickedTool;
    return html`
      ${this.composed ? nothing : this.renderForm()}
      ${
        this.error
          ? html`<p role="alert" class="problem" id="preview-problem">
              ${this.error}
              ${
                this.lastRun || (!this.composed && !this.choices)
                  ? html`<sl-button
                      size="small"
                      variant="text"
                      @click=${() => (this.lastRun ? this.lastRun() : this.ensureChoices())}
                      >Try again</sl-button
                    >`
                  : nothing
              }
            </p>`
          : nothing
      }
      ${
        this.loading
          ? html`<p role="status" class="meta">Checking this call…</p>`
          : nothing
      }
      ${this.result ? this.renderResult(this.result, toolId) : nothing}
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'effective-access-preview': EffectiveAccessPreview;
  }
}
