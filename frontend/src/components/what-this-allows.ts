import {
  LitElement,
  css,
  html,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import type { SetInput } from '../services/tool-sets';
import consoleStyles from '../styles/console-styles.css?inline';
import {
  afterSignIn,
  callPhrase,
  decidingPhrase,
  OUTCOME_WORD,
  previewActions,
} from './effective-access-preview';
import { currentConsoleSession } from '../console-session';
import type {
  EffectiveAccess,
  PreviewOutcome,
} from './effective-access-preview';

/**
 * Who the block speaks about. `invitee` is a person who has not joined yet;
 * their planned access goes in `WhatThisAllows.invitee` and nothing about
 * them is stored.
 */
export interface AllowsSubject {
  kind: 'member' | 'agent' | 'client' | 'invitee' | 'key';
  id: string;
}

/** Planned access of an invitee, as the invitation will carry it. */
export interface PlannedAccess {
  tool_set_id?: string | null;
  no_tools?: boolean;
  team_ids?: string[];
}

export type AccessPreview = EffectiveAccess;

export interface AccessSample {
  label?: string;
  tool_id: string;
  tool_name: string;
  server_name: string;
  reason: 'recent' | 'rule' | 'read' | 'write' | 'outside' | 'custom';
  read_only: boolean;
  preview: AccessPreview;
}

/** The four words on screen, in the runtime's priority order. */
export type AllowsOutcome = 'Allowed' | 'Held' | 'Refused' | 'Cannot tell yet';

const LABEL = OUTCOME_WORD;

/** Allowed green, Held amber, Refused and Cannot tell yet neutral. */
const VARIANT: Record<AllowsOutcome, 'success' | 'warning' | 'neutral'> = {
  Allowed: 'success',
  Held: 'warning',
  Refused: 'neutral',
  'Cannot tell yet': 'neutral',
};

export function outcomeLabel(outcome: PreviewOutcome): AllowsOutcome {
  return LABEL[outcome];
}

export function outcomeVariant(outcome: PreviewOutcome): string {
  return VARIANT[LABEL[outcome]];
}

export const actionPhrase = callPhrase;

function possessive(name: string): string {
  return name.endsWith('s') ? `${name}’` : `${name}’s`;
}

/** Whose credentials a call would use, in plain words. */
export function identityPhrase(
  preview: AccessPreview,
  name: string,
  server: string
): string {
  const upstream = preview.credential?.upstream;
  switch (upstream?.mode) {
    case 'member':
      return `${possessive(name)} own sign-in`;
    case 'pending_signin':
      return `${possessive(name)} own sign-in once connected`;
    case 'owner':
      return 'The agent owner’s sign-in';
    case 'service':
      if (upstream.credential_kind === 'key')
        return upstream.auth_type === 'bearer'
          ? 'A dedicated bearer token'
          : 'A dedicated API key';
      if (upstream.credential_kind === 'oauth')
        return 'A dedicated provider account';
      return 'A dedicated service connection';
    case 'shared':
      return `The shared ${server} connection`;
    default:
      return upstream?.auth_type && upstream.auth_type !== 'none'
        ? `No ${server} sign-in yet`
        : 'No sign-in is used';
  }
}

export { decidingPhrase } from './effective-access-preview';

/** Who decides a held call. Only a known workflow is named; never a guess. */
export function reviewerPhrase(preview: AccessPreview): string {
  if (preview.outcome !== 'approval_required') return 'No reviewer';
  const name = preview.approval_route?.workflow_name;
  return name ? `Asks ${name}` : 'Reviewer not known yet';
}

/** One sentence: action, identity, deciding check and reviewer. */
export function sampleSentence(
  sample: AccessSample,
  name: string,
  outcome: PreviewOutcome = sample.preview.outcome
): { action: string; rest: string } {
  const preview =
    outcome !== sample.preview.outcome || dependsOnSignIn(sample)
      ? (afterSignIn(sample.preview) ?? sample.preview)
      : sample.preview;
  const action =
    (sample.label || actionPhrase(sample.tool_name, sample.server_name)) + '.';
  if (sample.label && preview.credential.upstream?.auth_type === 'tracker') {
    const policy = preview.stages.find((stage) => stage.key === 'policy');
    const details = [decidingPhrase(preview)];
    if (
      policy?.detail &&
      !['Access rule', 'No tool configuration found'].includes(policy.detail) &&
      policy.detail !== preview.controlling?.detail
    )
      details.push(policy.detail);
    if (preview.approval_route)
      details.push(
        preview.approval_route.workflow_name
          ? 'Asks ' + preview.approval_route.workflow_name
          : 'Reviewer not known yet'
      );
    return {
      action,
      rest: details
        .filter(Boolean)
        .map((text) => text.replace(/\.$/, '') + '.')
        .join(' '),
    };
  }
  const parts: string[] = [];
  if (outcome === 'blocked') {
    parts.push(decidingPhrase(preview) || 'Refused before it runs');
    parts.push(
      preview.controlling?.key === 'credential'
        ? ''
        : identityPhrase(preview, name, sample.server_name) ===
            'No sign-in is used'
          ? 'No sign-in is used'
          : ''
    );
  } else if (outcome === 'indeterminate') {
    parts.push(decidingPhrase(preview) || 'Not enough to decide');
  } else {
    parts.push(identityPhrase(preview, name, sample.server_name));
    const deciding = decidingPhrase(preview);
    if (outcome === 'approval_required') {
      if (deciding) parts.push(deciding);
      parts.push(reviewerPhrase(preview));
    }
  }
  return {
    action,
    rest: parts
      .filter(Boolean)
      .map((p) => p.replace(/\.$/, '') + '.')
      .join(' '),
  };
}

/** Group a sample under "If … signs in" only when sign-in is the open question. */
export function dependsOnSignIn(sample: AccessSample): boolean {
  const p = sample.preview;
  return Boolean(
    p.signin?.some((s) => s.pending) &&
    p.outcome === 'indeterminate' &&
    afterSignIn(p)
  );
}

export type AllowsScope = 'saved' | 'proposed';

export interface AllowsState {
  loading: boolean;
  error: string;
  samples: AccessSample[];
  /** True once a preview for the current inputs has arrived. */
  fresh: boolean;
}

const API = REST_API_PREFIX + '/effective-access';

/**
 * What this allows: example calls and what Preloop would decide for each,
 * without running them, saving anything or asking anyone.
 *
 * Inputs (all properties):
 * - `subject` (required): `{kind, id}`; kind `member`, `agent`, `client`
 *   (`<member id>:<client id>`) or `invitee` (id is ignored).
 * - `invitee`: planned access for an invitee (`tool_set_id`, `no_tools`,
 *   `team_ids`).
 * - `subjectName`: how sentences name the subject ("Jane"). Defaults to
 *   "They" / "This agent".
 * - `toolSetId`, `proposed`, `assign`: an unsaved change to one set, as in
 *   `effective-access-preview`. Any of these, or an invitee, marks the block
 *   Proposed; otherwise it is Saved.
 * - `samples`: precomputed samples; skips the samples read.
 * - `allowCustom` (default true): show Test a call (secondary).
 * - `heading` (default "What this allows").
 *
 * Emits `what-this-allows-state` (`AllowsState`) after every change so a host
 * can keep its primary action until a fresh preview has arrived. The block
 * never has a primary action of its own.
 */
@customElement('what-this-allows')
export class WhatThisAllows extends LitElement {
  @property({ attribute: false }) subject: AllowsSubject | null = null;
  @property({ attribute: false }) invitee: PlannedAccess | null = null;
  @property() subjectName = '';
  @property({ attribute: false }) toolSetId = '';
  @property({ attribute: false }) keyBinding = false;
  @property({ attribute: false }) proposed: SetInput | null = null;
  @property({ type: Boolean }) assign = false;
  @property({ attribute: false }) samples: AccessSample[] | null = null;
  @property({ type: Boolean, attribute: 'allow-custom' }) allowCustom = true;
  @property() heading = 'What this allows';

  @state() private loaded: AccessSample[] = [];
  @state() private loading = false;
  @state() private error = '';
  @state() private denied = false;
  @state() private fresh = false;
  @state() private testing = false;
  @state() private tools: { id: string; name: string; detail: string }[] = [];
  @state() private customTool = '';
  @state() private customArgs = '{}';
  @state() private customError = '';
  @state() private custom: AccessSample | null = null;
  private request = 0;
  private refreshRead?: AbortController;
  private release?: () => void;

  connectedCallback(): void {
    super.connectedCallback();
    this.release = currentConsoleSession()?.cache.onDispose(this.deny);
  }

  private deny = (): void => {
    if (this.denied) return;
    this.request++;
    this.refreshRead?.abort();
    this.denied = true;
    this.loaded = [];
    this.loading = this.fresh = false;
    this.error = '';
    this.emit();
  };

  disconnectedCallback(): void {
    this.request++;
    this.refreshRead?.abort();
    this.release?.();
    super.disconnectedCallback();
  }

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        font-size: var(--console-text-body);
        overflow-wrap: anywhere;
      }
      :host([review]) .row {
        flex-direction: row;
        align-items: baseline;
        gap: var(--sl-spacing-x-small);
      }
      :host([review]) .row span {
        font-weight: 400;
      }
      :host([review]) .row b {
        font-weight: 600;
      }
      header {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
        padding-block: var(--sl-spacing-small);
        border-bottom: 1px solid var(--console-hairline);
      }
      h3 {
        margin: 0;
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      header h3 {
        margin-inline-end: auto;
      }
      .scope {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      ul {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      li {
        border-bottom: 1px solid var(--console-hairline);
      }
      .row {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: baseline;
        padding-block: var(--sl-spacing-small);
        min-height: 1.5rem;
      }
      details > summary {
        list-style: none;
        cursor: pointer;
      }
      details > summary::-webkit-details-marker {
        display: none;
      }
      details > summary:focus-visible {
        outline: var(--sl-focus-ring);
      }
      sl-badge {
        flex: none;
      }
      b {
        font-weight: 600;
      }
      .more {
        margin: 0 0 var(--sl-spacing-small);
        padding-inline-start: var(--sl-spacing-small);
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        display: grid;
        gap: var(--sl-spacing-3x-small);
      }
      .group {
        padding-block: var(--sl-spacing-x-small) 0;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .placeholder {
        height: 1.25rem;
        border-radius: var(--sl-border-radius-small);
        background: var(--console-hover-tint);
        margin-block: var(--sl-spacing-small);
      }
      .empty,
      .error {
        padding-block: var(--sl-spacing-small);
        color: var(--console-help-color);
      }
      .links a {
        color: var(--console-link-color);
      }
      .actions {
        padding-block: var(--sl-spacing-small) 0;
      }
      form {
        display: grid;
        gap: var(--sl-spacing-x-small);
        padding-block: var(--sl-spacing-small);
      }
      label {
        display: grid;
        gap: var(--sl-spacing-3x-small);
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      select,
      textarea {
        font: inherit;
        color: inherit;
        background: var(--console-surface);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-x-small);
        min-height: 2.25rem;
      }
      textarea {
        font-family: var(--console-font-mono);
        min-height: 4rem;
      }
      @media (max-width: 767px) {
        .row {
          flex-direction: column;
          gap: var(--sl-spacing-2x-small);
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        .links a {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
        }
        sl-button::part(base) {
          align-items: center;
        }
        details > summary,
        sl-button::part(base) {
          box-sizing: border-box;
          min-height: 44px;
        }
      }
    `,
  ];

  get scope(): AllowsScope {
    if (this.invitee || this.keyBinding) return 'proposed';
    if (this.loaded.length) return this.loaded[0].preview.scope;
    return this.proposed || this.assign ? 'proposed' : 'saved';
  }

  private get name(): string {
    if (this.subjectName) return this.subjectName;
    if (this.subject?.kind === 'invitee') return 'the invitee';
    return this.subject?.kind === 'agent' ? 'this agent' : 'the caller';
  }

  private inputKey = '';

  protected willUpdate(changed: PropertyValues): void {
    const inputs = [
      'subject',
      'invitee',
      'toolSetId',
      'proposed',
      'assign',
      'keyBinding',
      'samples',
    ];
    if (!inputs.some((key) => changed.has(key))) return;
    // Hosts often pass fresh objects on every render; refresh only when
    // the inputs differ by value, so a host re-render never loops.
    const key = JSON.stringify([
      this.subject,
      this.invitee,
      this.toolSetId,
      this.proposed,
      this.assign,
      this.keyBinding,
      this.samples,
    ]);
    if (key === this.inputKey) return;
    this.inputKey = key;
    this.custom = null;
    void this.refresh();
  }

  private body(): Record<string, unknown> | null {
    if (!this.subject || (this.subject.kind === 'invitee' && !this.invitee))
      return null;
    const body: Record<string, unknown> = { subject: this.subject };
    if (this.subject.kind === 'invitee') body.invitee = this.invitee;
    if (this.toolSetId) body.tool_set_id = this.toolSetId;
    if (this.proposed) body.proposed = this.proposed;
    if (this.assign) body.assign = true;
    if (this.keyBinding) body.key_binding = true;
    return body;
  }

  /** Re-read the samples. Stale responses are ignored. */
  async refresh(): Promise<void> {
    if (this.denied) return;
    const request = ++this.request;
    this.refreshRead?.abort();
    this.loaded = [];
    this.loading = false;
    this.fresh = false;
    this.error = '';
    if (this.samples) {
      this.loaded = this.samples;
      this.fresh = true;
      this.emit();
      return;
    }
    const body = this.body();
    if (!body) {
      this.loaded = [];
      this.emit();
      return;
    }
    this.loading = true;
    this.emit();
    try {
      this.refreshRead = new AbortController();
      const response = await fetchWithAuth(`${API}/samples`, {
        signal: this.refreshRead.signal,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (request !== this.request) return;
      if (response.status === 403) {
        this.denied = true;
        this.loaded = [];
      } else if (!response.ok) {
        const detail = await response.json().catch(() => null);
        throw new Error(
          typeof detail?.detail === 'string' ? detail.detail : ''
        );
      } else {
        const data = await response.json();
        if (request !== this.request) return;
        if (
          this.keyBinding &&
          (!Array.isArray(data.samples) ||
            data.samples.some(
              (row: AccessSample) => row.preview?.scope !== 'proposed'
            ))
        )
          throw new Error('Could not verify the proposed key limits.');
        this.loaded = data.samples ?? [];
        this.fresh = true;
        this.savedAt = new Date();
      }
    } catch (error) {
      if (request !== this.request) return;
      // Keep the last dated result; a fresh preview is required to continue.
      this.error =
        (error as Error).message || 'Could not load a reliable preview.';
    } finally {
      if (request === this.request) {
        this.loading = false;
        this.emit();
      }
    }
  }

  private emit(): void {
    this.dispatchEvent(
      new CustomEvent<AllowsState>('what-this-allows-state', {
        detail: {
          loading: this.loading,
          error: this.error,
          samples: this.loaded,
          fresh: this.fresh && !this.error,
        },
        bubbles: true,
        composed: true,
      })
    );
  }

  private async openTest(): Promise<void> {
    this.testing = !this.testing;
    if (!this.testing || this.tools.length) return;
    try {
      const response = await fetchWithAuth(`${API}/choices`);
      if (!response.ok) throw new Error();
      const choices = await response.json();
      this.tools = choices.tools ?? [];
      this.customTool = this.tools[0]?.id ?? '';
    } catch {
      this.customError = 'Could not load the tools you can test.';
    }
  }

  private async runTest(event: Event): Promise<void> {
    event.preventDefault();
    const body = this.body();
    if (!body || !this.customTool) return;
    let args: unknown;
    try {
      args = JSON.parse(this.customArgs || '{}');
      if (!args || typeof args !== 'object' || Array.isArray(args))
        throw new Error();
    } catch {
      this.customError = 'Enter the arguments as a JSON object.';
      return;
    }
    this.customError = '';
    const request = this.request;
    const response = await fetchWithAuth(`${API}/preview`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ...body,
        tool_id: this.customTool,
        arguments: args,
      }),
    }).catch(() => null);
    if (request !== this.request) return;
    if (!response?.ok) {
      const detail = await response?.json().catch(() => null);
      this.customError =
        typeof detail?.detail === 'string'
          ? detail.detail
          : 'Supply the missing arguments and try again.';
      return;
    }
    const tool = this.tools.find((t) => t.id === this.customTool);
    this.custom = {
      tool_id: this.customTool,
      tool_name: tool?.name ?? this.customTool,
      server_name: tool?.detail ?? '',
      reason: 'custom',
      read_only: false,
      preview: await response.json(),
    };
  }

  private renderSample(
    sample: AccessSample,
    outcome: PreviewOutcome = sample.preview.outcome
  ) {
    const { action, rest } = sampleSentence(sample, this.name, outcome);
    const p = sample.preview;
    const later = !dependsOnSignIn(sample) ? afterSignIn(p) : null;
    const remaining = p.stages.filter(
      (s) => s.key !== p.controlling?.key && s.outcome !== 'pass'
    );
    const inherited = p.assignments.filter((a) => a.inherited);
    return html`<li data-tool=${sample.tool_id}>
      <details>
        <summary class="row">
          <sl-badge class="chip" pill variant=${outcomeVariant(outcome)}
            >${outcomeLabel(outcome)}</sl-badge
          >
          <span
            ><b>${action}</b> ${rest}
            ${later ? html`<br />If ${this.name} signs in, ${outcomeLabel(later.outcome)}. ${sampleSentence({ ...sample, preview: later }, this.name).rest}` : nothing}
          </span>
        </summary>
        <div class="more">
          <span>${reviewerPhrase({ ...p, outcome })}.</span>
          ${sample.label ? html`<span>${identityPhrase(p, this.name, sample.server_name)}.</span>` : nothing}
          ${inherited.map(
            (a) =>
              html`<span>Inherited from ${a.label}: ${a.tool_set_name}.</span>`
          )}
          ${remaining.map((s) => html`<span>${s.label}: ${s.detail}.</span>`)}
          ${previewActions(p, this.subject)}
          ${p.unknowns.map((u) => html`<span>${u}</span>`)}
        </div>
      </details>
    </li>`;
  }

  private renderRows() {
    const all = this.custom ? [this.custom, ...this.loaded] : this.loaded;
    const now = all.filter((s) => !dependsOnSignIn(s));
    const later = all.filter(dependsOnSignIn);
    const servers = [
      ...new Set(
        later.flatMap((s) =>
          (s.preview.signin ?? [])
            .filter((x) => x.pending)
            .map((x) => x.server_name)
        )
      ),
    ];
    return html`<ul>
      ${
        servers.length
          ? html`<li>
              <div class="row">
                <sl-badge class="chip" pill variant="neutral"
                  >Cannot tell yet</sl-badge
                >
                <span
                  ><b>Before sign-in.</b> ${this.name} needs to connect
                  ${listPhrase(servers)}. Each provider still decides its own
                  access.</span
                >
              </div>
            </li>`
          : nothing
      }
      ${repeat(
        now,
        (s) => s.tool_id + s.reason,
        (s) => this.renderSample(s)
      )}
      ${
        later.length
          ? html`<li class="group" role="presentation">
                If ${this.name} signs in
              </li>
              ${repeat(
                later,
                (s) => s.tool_id + s.reason,
                (s) => this.renderSample(s, s.preview.if_signed_in!)
              )}`
          : nothing
      }
    </ul>`;
  }

  private renderBody() {
    if (this.denied)
      return html`<p class="empty">
        You cannot test a call here. An account admin can review your access.
      </p>`;
    if (this.loading && !this.loaded.length)
      return html`<div aria-busy="true" aria-label="Loading preview">
        ${[0, 1, 2].map(() => html`<div class="placeholder"></div>`)}
      </div>`;
    if (!this.loaded.length && !this.error && !this.allowCustom && this.samples)
      return nothing;
    if (!this.loaded.length && !this.error)
      return html`<p class="empty">
        ${
          this.fresh && this.subject
            ? 'No example calls: this account has no discovered tools yet. Connect an MCP server to see what this caller may call.'
            : 'Choose a tool to try a sample call.'
        }
      </p>`;
    return this.renderRows();
  }

  render() {
    return html`<section aria-label=${this.heading}>
      <header>
        <h3>${this.heading}</h3>
        ${
          this.subject && !this.samples && this.fresh
            ? html`<sl-button
                size="small"
                variant="text"
                @click=${() => this.refresh()}
                >Refresh</sl-button
              >`
            : nothing
        }
        <span class="scope"
          >${this.scope === 'proposed' ? 'Proposed change, not saved' : 'Uses the saved settings'}</span
        >
      </header>
      ${this.loaded.some((sample) => sample.preview.credential.upstream?.auth_type === 'tracker') ? html`<span class="scope">${this.subjectName || 'This flow'} uses the shared tracker sign-in.</span>` : nothing}
      ${
        this.error
          ? html`<p class="error" role="alert">
              Could not load a reliable preview.
              ${this.savedAt ? `Showing the result from ${this.savedAt.toLocaleTimeString()}.` : ''}
              <sl-button size="small" @click=${() => this.refresh()}
                >Retry</sl-button
              >
            </p>`
          : nothing
      }
      ${
        this.scope === 'saved' && this.proposed && this.loaded.length
          ? html`<p class="scope">
              The proposed tool set is not assigned to this caller.
            </p>`
          : nothing
      }
      ${this.renderBody()}
      ${
        this.allowCustom && !this.denied
          ? html`<div class="actions">
              <effective-access-preview
                collapsed
                @preview-denied=${this.deny}
                .subject=${this.subject}
                .subjectName=${this.name}
                .invitee=${this.invitee}
                .toolSetId=${this.toolSetId}
                .proposed=${this.proposed}
                .assign=${this.assign}
                .keyBinding=${this.keyBinding}
              ></effective-access-preview>
            </div>`
          : nothing
      }
    </section>`;
  }
}

export function listPhrase(items: string[]): string {
  if (items.length < 2) return items[0] ?? '';
  return `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}`;
}

declare global {
  interface HTMLElementTagNameMap {
    'what-this-allows': WhatThisAllows;
  }
}
