import {
  inspectionWarning,
  requestNote,
  maxScriptCharacters,
  scriptCharacterLimit,
} from '../utils/code-inspection';
import { LitElement, css, html, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { fetchWithAuth, isTokenRefresh } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { currentConsoleSession, type ConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import {
  decidingPhrase,
  reviewerPhrase,
  signInPhrase,
  type EffectiveAccess,
} from './effective-access-preview';

type Profile = 'cloudflare' | 'fetch' | 'unsupported';
const kinds = {
  member: 'Member',
  agent: 'Agent',
  client: 'Client',
  key: 'API key',
};
interface Caller {
  id: string;
  kind: keyof typeof kinds;
  name: string;
  detail?: string;
}

interface Inspection {
  preview: EffectiveAccess;
  profile: Profile;
  complete: boolean;
  reason: string;
  requests: { method: string; path: string; resolved: boolean }[];
  redacted: boolean;
}

const decisions = {
  approval_required: 'Needs approval',
  allowed: 'Allowed',
  blocked: 'Blocked',
  indeterminate: 'Cannot determine',
};
const policyDecisions = {
  pass: decisions.allowed,
  approval: decisions.approval_required,
  block: decisions.blocked,
  unknown: decisions.indeterminate,
};
const labels = ['Read', 'Write', 'Read + write', 'Delete', 'Unknown method'];

/** Examples are inert source strings. Only the server evaluates saved rules. */
function example(cloudflare: boolean, index: number): string {
  const request = (method: string) => {
    const verb = method === '?' ? 'options.method' : JSON.stringify(method);
    const path = method === 'GET' ? '/zones' : '/zones/example';
    return cloudflare
      ? `cloudflare.request({method: ${verb}, path: "${path}"})`
      : `fetch("${path}", {method: ${verb}})`;
  };
  if (index === 2) {
    return `async () => {\n  await ${request('GET')};\n  return ${request('PUT')};\n}`;
  }
  return `async (${index === 4 ? 'options' : ''}) => ${request(['GET', 'PUT', '', 'DELETE', '?'][index])}`;
}

/** Test one upstream script against the selected caller's current account policy. */
@customElement('code-protection-preview')
export class CodeProtectionPreview extends LitElement {
  @property() toolId = '';
  @property() toolName = '';
  @property() profile?: Profile;
  @property({ type: Boolean }) inspection = false;
  @property({ type: Boolean }) expanded = false;
  @property({ attribute: false }) session?: ConsoleSession;

  @state() private callers?: Caller[];
  @state() private caller?: Caller;
  @state() private source = '';
  @state() private result?: Inspection;
  @state() private busy = false;
  @state() private error = '';
  @state() private denied = false;
  @state() private refused = false;
  private active?: AbortController;
  private release?: () => void;

  static styles = css`
    :host {
      display: block;
      min-width: 0;
      max-width: 100%;
      color: var(--console-body-color);
      font-size: var(--console-text-body, 0.875rem);
      line-height: 1.5;
      overflow-wrap: anywhere;
      container-type: inline-size;
    }
    summary {
      cursor: pointer;
      color: var(--console-link-color);
      font-weight: 600;
      padding-block: 0.6rem;
    }
    p,
    ul {
      margin: 0.25rem 0 0.6rem;
    }
    p,
    small,
    dt,
    li {
      color: var(--console-help-color);
      font-size: var(--console-text-meta, 0.8125rem);
    }
    label {
      display: block;
      font-weight: 500;
      margin: 0.5rem 0;
    }
    select,
    textarea {
      box-sizing: border-box;
      width: 100%;
      min-width: 0;
      border: 1px solid var(--console-button-border);
      border-radius: var(--sl-border-radius-medium);
      padding: 0.5rem;
      background: var(--console-surface);
      color: inherit;
      font: inherit;
      font-weight: 400;
    }
    textarea,
    code {
      font: var(--console-text-meta, 0.8125rem)/1.55
        var(--console-font-mono, monospace);
    }
    textarea {
      field-sizing: content;
      max-height: 20rem;
      resize: vertical;
      min-height: 6rem;
      display: block;
    }
    .examples,
    .actions {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.375rem;
      margin: 0.5rem 0;
    }
    .actions small {
      flex: 1 1 11rem;
    }
    button {
      font: inherit;
      font-size: var(--console-text-meta, 0.8125rem);
      color: var(--console-link-color);
      cursor: pointer;
      border: 1px solid var(--console-button-border);
      background: transparent;
      border-radius: var(--sl-border-radius-medium);
      padding: 0.3rem 0.5rem;
    }
    button:hover {
      background: var(--console-hover-tint);
    }
    button[aria-pressed='true'] {
      background: var(--console-selected-tint);
      border-color: currentColor;
    }
    .decision {
      border-left: 3px solid var(--console-meta-color);
      padding-inline-start: 0.75rem;
      margin-block: 1rem;
    }
    .decision a {
      color: var(--console-link-color);
      text-underline-offset: 0.18em;
    }
    .allowed {
      border-color: var(--sl-color-success-600);
    }
    .blocked {
      border-color: var(--sl-color-danger-600);
    }
    .approval_required {
      border-color: var(--sl-color-warning-600);
    }
    [role='alert'] {
      color: var(--sl-color-danger-700);
    }
    dl {
      display: grid;
      grid-template-columns: minmax(0, auto) minmax(0, 1fr);
      gap: 0.5rem 0.75rem;
      margin: 0.75rem 0;
    }
    dd {
      margin: 0;
    }
    ul {
      padding-inline-start: 1.2rem;
    }
    .requests {
      padding: 0;
      list-style: none;
    }
    .requests li {
      border-top: 1px solid var(--console-hairline);
      padding: 0.45rem 0;
      color: inherit;
    }
    .requests b {
      display: inline-block;
      min-width: 4rem;
    }
    @container (max-width:23rem) {
      dl {
        grid-template-columns: 1fr;
        gap: 0;
      }
      dd {
        margin-bottom: 0.5rem;
      }
    }
    @media (pointer: coarse), (max-width: 767px) {
      button,
      summary,
      select,
      sl-button::part(base) {
        box-sizing: border-box;
        min-height: 44px;
      }
      textarea,
      select {
        font-size: 1rem;
      }
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener('auth-change', this.authChanged);
    this.requestUpdate();
  }

  disconnectedCallback(): void {
    this.release?.();
    this.release = undefined;
    this.clear();
    window.removeEventListener('auth-change', this.authChanged);
    super.disconnectedCallback();
  }

  private authChanged = (event: Event): void => {
    if (!isTokenRefresh(event)) this.deny();
  };

  private deny = (): void => {
    this.clear();
    this.denied = true;
  };

  private invalidate(): void {
    this.active?.abort();
    this.error = '';
    this.busy = false;
    this.result = undefined;
  }

  private clear(): void {
    this.invalidate();
    this.callers = undefined;
    this.caller = undefined;
    this.source = '';
  }

  private permitted(): boolean {
    const s = this.session ?? currentConsoleSession();
    return (
      !this.denied &&
      (!s ||
        (!s.cache.disposed && hasPermission(s.permissions, 'manage_account')))
    );
  }

  protected willUpdate(changed: PropertyValues<this>): void {
    const newSession =
      changed.has('session') &&
      changed.get('session')?.cache !== this.session?.cache;
    if (newSession || !this.release) {
      this.release?.();
      if (newSession) {
        this.denied = false;
        this.refused = false;
      }
      if (this.isConnected)
        this.release = (
          this.session ?? currentConsoleSession()
        )?.cache.onDispose(this.deny);
    }
    if (
      newSession ||
      changed.has('toolId') ||
      changed.has('toolName') ||
      changed.has('profile') ||
      changed.has('inspection') ||
      !this.expanded ||
      !this.permitted()
    )
      this.clear();
    if (
      this.isConnected &&
      this.expanded &&
      this.toolId &&
      this.permitted() &&
      !this.callers &&
      !this.busy &&
      !this.error
    )
      void this.load();
  }

  private async load(): Promise<void> {
    this.clear();
    this.busy = true;
    const { signal } = (this.active = new AbortController());
    try {
      const response = await fetchWithAuth(
        REST_API_PREFIX +
          '/effective-access/choices?include_keys=true&subjects_only=true',
        { signal, cache: 'no-store' }
      );
      if (signal.aborted || !this.permitted()) return;
      if (response.status === 403 || response.status === 401) {
        this.refused = response.status === 403;
        return this.deny();
      }
      if (!response.ok) throw new Error();
      const { subjects }: { subjects: Caller[] } = await response.json();
      if (signal.aborted || !this.permitted()) return;
      this.callers = subjects.filter((c) =>
        Object.prototype.hasOwnProperty.call(kinds, c.kind)
      );
    } catch {
      if (!signal.aborted) this.error = 'Could not load callers. Try again.';
    } finally {
      if (!signal.aborted) this.busy = false;
    }
  }

  private async test(): Promise<void> {
    if (
      this.busy ||
      !this.permitted() ||
      !this.caller ||
      !this.source.trim() ||
      this.tooLong
    )
      return;
    const { id, kind } = this.caller;
    this.invalidate();
    this.busy = true;
    const { signal } = (this.active = new AbortController());
    try {
      const response = await fetchWithAuth(
        REST_API_PREFIX + '/effective-access/inspect',
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            subject: { kind, id },
            tool_id: this.toolId,
            source: this.source,
          }),
          signal,
          cache: 'no-store',
          readOnly: true,
          noReplay: true,
        }
      );
      if (signal.aborted || !this.permitted()) return;
      if (response.status === 403 || response.status === 401) {
        this.refused = response.status === 403;
        return this.deny();
      }
      if (!response.ok) {
        this.error =
          response.status === 409
            ? 'The tool inputs changed. Refresh the server and review its settings.'
            : response.status === 404
              ? 'This caller or tool is unavailable. Reopen the preview to refresh.'
              : response.status === 422
                ? 'Check the script and remove any secrets before testing.'
                : 'Could not check the saved rules. Try again.';
        return;
      }
      const result: Inspection = await response.json();
      if (signal.aborted || !this.permitted()) return;
      if (
        result.preview.scope !== 'saved' ||
        !Object.prototype.hasOwnProperty.call(decisions, result.preview.outcome)
      )
        throw new Error();
      this.result = result;
    } catch {
      if (!signal.aborted)
        this.error = 'Could not check the saved rules. Try again.';
    } finally {
      if (!signal.aborted) this.busy = false;
    }
  }

  private get tooLong(): boolean {
    // Never truncate pasted source before a policy check.
    return (
      this.source.length > 2 * maxScriptCharacters ||
      (this.source.length > maxScriptCharacters &&
        Array.from(this.source).length > maxScriptCharacters)
    );
  }

  private edit(source: string): void {
    this.invalidate();
    this.source = source;
  }

  private reviewConnection() {
    const permissions = (this.session ?? currentConsoleSession())?.permissions;
    const [server, tool] = this.toolId.split('/');
    if (
      !server ||
      !tool ||
      !hasPermission(permissions, 'view_tools') ||
      !hasPermission(permissions, 'view_mcp_servers')
    )
      return html`<p>Ask an administrator to check the shared connection.</p>`;
    return html`<a
      href=${'/console/tools?server=' + encodeURIComponent(server)}
      target="_blank"
      rel="noopener noreferrer"
      >Review connection in Tools</a
    >`;
  }

  private outcome(result: Inspection) {
    const {
      preview: p,
      profile,
      complete,
      reason,
      requests,
      redacted,
    } = result;
    const policy = p.stages.find((stage) => stage.key === 'policy');
    const checkSharedConnection =
      p.controlling?.key === 'credential' &&
      p.controlling.outcome === 'unknown' &&
      p.credential.upstream?.mode === 'shared';
    const held = p.outcome === 'approval_required';
    const reasonText =
      decidingPhrase(p) ||
      p.unknowns[0] ||
      {
        allowed: 'Saved rules let the entire script through.',
        approval_required: 'Saved rules require a decision.',
        blocked: 'A check blocks the call before dispatch.',
        indeterminate: 'The available checks cannot determine the outcome.',
      }[p.outcome];
    return html`
      <div class="decision ${p.outcome}">
        <small>Overall result</small><br />
        <strong>${decisions[p.outcome]}</strong>
        <p>${reasonText}</p>
        ${checkSharedConnection ? this.reviewConnection() : nothing}
        ${held ? html`<p>The whole script waits, including any reads. ${p.approval_route?.workflow_id ? reviewerPhrase(p) : 'Approval route unconfirmed. Verify a route before granting access.'}</p>` : nothing}
      </div>
      <dl>
        ${
          policy
            ? html`<dt>Policy decision</dt>
                <dd><strong>${policyDecisions[policy.outcome]}</strong></dd>`
            : nothing
        }
        <dt>Caller</dt>
        <dd>${this.caller?.name}</dd>
        <dt>Provider identity</dt>
        <dd>${p.credential.upstream ? signInPhrase(p) : 'Not verified'}</dd>
        ${
          p.rule
            ? html`<dt>Matched rule</dt>
                <dd>
                  ${p.rule.description || 'Access rule'} · Priority
                  ${p.rule.priority}
                </dd>`
            : nothing
        }
        ${
          p.assignments.length
            ? html`<dt>Tool sets</dt>
                <dd>
                  ${p.assignments.map((a) => a.tool_set_name).join(', ')}
                </dd>`
            : nothing
        }
      </dl>
      ${
        profile === 'unsupported'
          ? html`<p>
              <b>Whole script only.</b> No request inspection was applied to
              this call. Require approval for every call or block execution if
              the tool cannot be inspected.
            </p>`
          : redacted
            ? html`<p>Inspection details are hidden by policy.</p>`
            : html`<strong>Detected in source</strong>
                <small>
                  ·
                  ${profile === 'cloudflare' ? 'Cloudflare' : 'JavaScript fetch'}</small
                >
                ${
                  requests.length
                    ? html`<ul class="requests">
                        ${requests.map((r) => html`<li><b>${r.method}</b> <code>${r.path}</code>${requestNote(r.method, r.path)} ${r.resolved ? nothing : html`<small>Unresolved</small>`}</li>`)}
                      </ul>`
                    : html`<p>No requests were identified.</p>`
                }
                ${!complete ? inspectionWarning(reason) : nothing}
                ${
                  !complete &&
                  (p.outcome === 'allowed' || policy?.outcome === 'pass')
                    ? html`<p>
                        These rules let unverified code through. Consider
                        requiring approval.
                      </p>`
                    : nothing
                }`
      }
      ${
        p.unknowns.some((u) => u !== reasonText)
          ? html`<ul>
              ${p.unknowns.filter((u) => u !== reasonText).map((u) => html`<li>${u}</li>`)}
            </ul>`
          : nothing
      }
    `;
  }

  render() {
    if (this.refused)
      return html`<p role="alert">
        This account cannot preview callers. Ask an account administrator to
        check access.
      </p>`;
    if (!this.toolId || !this.permitted()) return nothing;
    const cf = this.profile === 'cloudflare';
    return html`<details
      .open=${this.expanded}
      @toggle=${(event: Event) => {
        this.expanded = (event.target as HTMLDetailsElement).open;
      }}
    >
      <summary>Test as a caller</summary>
      ${
        this.expanded
          ? html`
              <p>
                Test the saved rules for
                <b
                  >${this.toolName || this.toolId.split('/').slice(1).join('/')}</b
                >. Unsaved edits are excluded. One decision covers the whole
                script. Preloop cannot stop individual requests inside the
                provider.
              </p>
              ${!this.result && (this.profile === 'unsupported' || (!this.profile && !this.inspection)) ? html`<p>Request inspection is unavailable. Check whether the whole call requires approval or is blocked.</p>` : !this.result ? html`<p>${cf ? 'Cloudflare request inspection' : this.profile === 'fetch' ? 'JavaScript fetch inspection' : 'Request inspection'} is active.</p>` : nothing}
              ${
                this.callers
                  ? this.callers.length
                    ? html`
                        <label
                          >Caller<select
                            aria-label="Caller"
                            @change=${(e: Event) => {
                              this.invalidate();
                              this.caller =
                                this.callers?.[
                                  +(e.target as HTMLSelectElement).value
                                ];
                            }}
                          >
                            <option value="-1" ?selected=${!this.caller}>
                              Choose a caller
                            </option>
                            ${this.callers.map((c, i) => html`<option value=${i} ?selected=${this.caller === c}>${kinds[c.kind]} · ${c.name}${c.detail ? ' · ' + c.detail : ''}</option>`)}
                          </select></label
                        >
                        <div
                          class="examples"
                          role="group"
                          aria-label="Replace script with an example"
                        >
                          ${labels.map((label, i) => html`<button type="button" aria-pressed=${this.source === example(cf, i)} @click=${() => this.edit(example(cf, i))}>${label}</button>`)}
                        </div>
                        <label
                          >JavaScript<textarea
                            rows="4"
                            autocomplete="off"
                            spellcheck="false"
                            autocapitalize="off"
                            aria-label="JavaScript"
                            placeholder="Choose an example or paste a script without secrets."
                            .value=${this.source}
                            @input=${(event: Event) => this.edit((event.target as HTMLTextAreaElement).value)}
                          ></textarea>
                        </label>
                        ${this.tooLong ? html`<p role="alert">Use at most ${scriptCharacterLimit} characters. The script has not been shortened.</p>` : nothing}
                        <div class="actions">
                          <sl-button
                            size="small"
                            variant="primary"
                            .loading=${this.busy}
                            ?disabled=${!this.caller || !this.source.trim() || this.tooLong || this.busy}
                            @click=${this.test}
                            >Test saved rules</sl-button
                          >
                          <small
                            >Preloop checks the source without running it,
                            contacting the provider or starting an
                            approval.</small
                          >
                        </div>
                      `
                    : html`<p>No callers are available.</p>`
                  : this.busy
                    ? html`<p role="status">Loading callers…</p>`
                    : nothing
              }
              ${
                this.error
                  ? html`<p role="alert">${this.error}</p>
                      ${this.callers ? nothing : html`<button type="button" @click=${this.load}>Retry</button>`}`
                  : nothing
              }
              <div role="status" aria-live="polite">
                ${this.result ? this.outcome(this.result) : nothing}
              </div>
            `
          : nothing
      }
    </details>`;
  }
}
