import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import { FlowRevisionConflictError, updateFlow } from '../api';
import type { Flow } from '../types';
import { consoleDialogStyles } from '../styles/console-dialog';
import {
  PROFILE_REQUIRED_CHECK,
  profileError,
  type VerificationCommand,
  type VerificationProfile,
  type VerificationRule,
} from '../utils/verification-profile';

function newCheck(): VerificationCommand {
  return {
    id: '',
    command: '',
    reason: '',
    scope: 'unknown',
    timeout_seconds: 900,
  };
}

/** A conditional write returns the next revision of this account's flow. */
export function matchesVerificationUpdate(flow: Flow, saved: Flow): boolean {
  return (
    !!flow.id &&
    saved?.id === flow.id &&
    saved.account_id === flow.account_id &&
    typeof flow.revision === 'number' &&
    Number.isInteger(flow.revision) &&
    flow.revision > 0 &&
    saved.revision === flow.revision + 1 &&
    saved.git_clone_config?.verification?.profile?.version === 'v1'
  );
}

/** Inspect and edit the checks in a saved flow's publication policy. */
@customElement('flow-verification-profile')
export class FlowVerificationProfile extends LitElement {
  @property({ attribute: false }) flow: Flow = {};
  /** Undefined pauses an open editor until the same reader is verified. */
  @property({ type: Boolean }) editable: boolean | undefined = false;
  /** Open the editor once, for a link from a run that needs checks. */
  @property({ type: Boolean }) openEditor = false;
  @property({ attribute: false }) checkAccess?: (
    flow: Flow
  ) => boolean | undefined;

  @state() private draft?: VerificationProfile;
  @state() private saving = false;
  @state() private saved = false;
  @state() private conflict = false;
  @state() private error = '';
  private revision?: number;
  /** The link is about the placeholder check, which is in the last section. */
  private showUnmatched = false;

  static styles = css`
    ${consoleDialogStyles}
    :host {
      display: block;
      font-size: var(--console-text-body);
      overflow-wrap: anywhere;
    }
    .row {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: var(--sl-spacing-small);
    }
    .fields {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(min(100%, 10rem), 1fr));
      gap: var(--sl-spacing-small);
    }
    section {
      margin-top: var(--sl-spacing-large);
      border-top: 1px solid var(--sl-color-neutral-200);
      padding-top: var(--sl-spacing-medium);
    }
    summary {
      cursor: pointer;
      font-weight: 600;
    }
    h4,
    p {
      margin: 0 0 var(--sl-spacing-small);
    }
    p,
    .meta {
      color: var(--console-meta-color);
    }
    .check,
    .rule {
      display: grid;
      gap: var(--sl-spacing-small);
      margin: var(--sl-spacing-small) 0;
      padding: var(--sl-spacing-medium);
      border: 1px solid var(--sl-color-neutral-200);
      border-radius: var(--sl-border-radius-medium);
    }
    .rule .check {
      background: var(--sl-color-neutral-50);
    }
    .check sl-button {
      justify-self: end;
    }
    pre,
    sl-textarea::part(textarea) {
      font-family: var(--console-font-mono);
      font-size: var(--console-text-meta);
    }
    pre {
      white-space: pre-wrap;
      margin: 0;
    }
    sl-dialog {
      --width: 48rem;
    }
    [role='alert'] {
      color: var(--sl-color-danger-700);
      text-align: left;
      margin-bottom: var(--sl-spacing-small);
    }
    [role='status'] {
      color: var(--sl-color-success-700);
    }
  `;

  private get canEdit(): boolean {
    return Boolean(
      this.editable &&
      !this.flow.is_preset &&
      this.flow.id &&
      Number.isInteger(this.flow.revision) &&
      (this.flow.revision ?? 0) > 0
    );
  }

  willUpdate(changed: Map<string, unknown>): void {
    const previous = changed.get('flow') as Flow | undefined;
    if (
      (changed.has('flow') &&
        (previous?.id !== this.flow.id ||
          previous?.account_id !== this.flow.account_id)) ||
      (this.editable !== undefined && !this.canEdit)
    ) {
      this.draft = undefined;
      this.saved = false;
    }
    if (this.draft && this.revision !== this.flow.revision)
      this.conflict = true;
  }

  updated(): void {
    if (!this.openEditor || this.draft || !this.canEdit) return;
    this.edit();
    // Edit checks the reader again and can refuse; then a later update retries.
    if (!this.draft) return;
    this.openEditor = false;
    this.showUnmatched = true;
    this.dispatchEvent(new CustomEvent('editor-opened'));
  }

  private edit(): void {
    const profile = this.flow.git_clone_config?.verification?.profile;
    if (!this.canEdit || !profile || this.saving || !this.currentAccess())
      return;
    this.revision = this.flow.revision;
    this.draft = structuredClone(profile);
    this.saved = false;
    this.error = '';
    this.conflict = false;
  }

  private currentAccess(): boolean {
    return (
      this.isConnected && (!this.checkAccess || !!this.checkAccess(this.flow))
    );
  }

  private get unchanged(): boolean {
    return (
      JSON.stringify(this.draft) ===
      JSON.stringify(this.flow.git_clone_config?.verification?.profile)
    );
  }

  private async save(): Promise<void> {
    const { id, git_clone_config: config } = this.flow;
    const profile = this.draft;
    if (
      !this.canEdit ||
      !id ||
      !config?.verification ||
      !profile ||
      this.saving ||
      this.conflict ||
      this.unchanged ||
      this.flow.revision !== this.revision ||
      !this.currentAccess()
    )
      return;
    this.error = profileError(profile);
    if (this.error) return;
    this.saving = true;
    try {
      // The API replaces git_clone_config whole. Keep all other settings
      // and use the revision from when the editor opened.
      const updated: Flow = await updateFlow(
        id,
        {
          git_clone_config: {
            ...config,
            verification: { ...config.verification, profile },
          },
        },
        { revision: this.revision, noReplay: true }
      );
      if (
        this.draft !== profile ||
        this.flow.id !== id ||
        this.conflict ||
        !this.currentAccess()
      )
        return;
      if (!matchesVerificationUpdate(this.flow, updated)) {
        this.conflict = true;
        return;
      }
      this.draft = undefined;
      this.saved = true;
      this.dispatchEvent(
        new CustomEvent('flow-updated', {
          detail: { flow: updated },
          bubbles: true,
          composed: true,
        })
      );
    } catch (error) {
      if (this.draft !== profile || !this.currentAccess()) return;
      if (error instanceof FlowRevisionConflictError) this.conflict = true;
      else
        this.error =
          error instanceof Error
            ? error.message
            : 'Could not save verification commands.';
    } finally {
      this.saving = false;
    }
  }

  private change(action: () => void): void {
    if (this.saving) return;
    action();
    this.error = '';
    this.requestUpdate();
  }

  private field(
    label: string,
    value: string,
    set: (text: string) => void,
    rows = 0
  ) {
    const input = (event: Event) =>
      this.change(() => set((event.target as HTMLInputElement).value));
    return rows
      ? html`<sl-textarea
          label=${label}
          .value=${value}
          rows=${rows}
          ?disabled=${this.saving}
          @sl-input=${input}
        ></sl-textarea>`
      : html`<sl-input
          size="small"
          label=${label}
          .value=${value}
          ?disabled=${this.saving}
          @sl-input=${input}
        ></sl-input>`;
  }

  private checks(commands: VerificationCommand[], editing: boolean) {
    return html`
      ${repeat(
        commands,
        (check) => check,
        (check, i) => html`
          <div class="check">
            ${
              editing
                ? html`
                    <div class="fields">
                      ${this.field('Check ID', check.id, (v) => (check.id = v))}
                      ${this.field('Scope', check.scope, (v) => (check.scope = v))}
                      <sl-input
                        label="Timeout (seconds)"
                        type="number"
                        size="small"
                        min="1"
                        max="3600"
                        .value=${check.timeout_seconds ? String(check.timeout_seconds) : ''}
                        ?disabled=${this.saving}
                        @sl-input=${(e: Event) => this.change(() => (check.timeout_seconds = Number((e.target as HTMLInputElement).value)))}
                      ></sl-input>
                    </div>
                    ${this.field('Command', check.command, (v) => (check.command = v), 2)}
                    ${this.field('Reason', check.reason, (v) => (check.reason = v))}
                    <sl-button
                      size="small"
                      variant="text"
                      ?disabled=${this.saving}
                      @click=${() => this.change(() => commands.splice(i, 1))}
                      >Remove check</sl-button
                    >
                  `
                : html`
                    <div class="row">
                      <strong>${check.id}</strong
                      ><span class="meta"
                        >${check.scope} · ${check.timeout_seconds} s</span
                      >
                    </div>
                    <pre>${check.command}</pre>
                    <span class="meta">${check.reason}</span>
                  `
            }
          </div>
        `
      )}
      ${editing ? html`<sl-button size="small" ?disabled=${this.saving} @click=${() => this.change(() => commands.push(newCheck()))}>Add check</sl-button>` : nothing}
    `;
  }

  private rule(
    rules: VerificationRule[],
    rule: VerificationRule,
    i: number,
    editing: boolean
  ) {
    return html`<div class="rule">
      ${
        editing
          ? html`
              <div class="row">
                ${this.field('Rule ID', rule.id, (v) => (rule.id = v))}
                <sl-button
                  size="small"
                  variant="text"
                  ?disabled=${this.saving}
                  @click=${() => this.change(() => rules.splice(i, 1))}
                  >Remove rule</sl-button
                >
              </div>
              ${this.field('Description', rule.description, (v) => (rule.description = v))}
              ${this.field('Path patterns (one per line)', rule.path_globs.join('\n'), (v) => (rule.path_globs = v.split('\n')), 2)}
            `
          : html`<strong>${rule.id}</strong>${rule.description}
              <pre>${rule.path_globs.join('\n')}</pre>`
      }
      ${!rule.commands.length ? html`<p>This rule covers matching files without adding any checks. They won’t trigger the fallback.</p>` : nothing}
      ${this.checks(rule.commands, editing)}
    </div>`;
  }

  private groups(profile: VerificationProfile, editing: boolean) {
    return html`
      <section>
        <h4>Always run</h4>
        <p>These checks apply to every change.</p>
        ${this.checks(profile.always, editing)}
      </section>
      <section>
        <h4>Path rules</h4>
        <p>
          Every matching rule contributes checks. Use patterns like
          <code>src/**</code> or <code>*.go</code>.
        </p>
        ${repeat(
          profile.rules,
          (rule) => rule,
          (rule, i) => this.rule(profile.rules, rule, i, editing)
        )}
        ${
          editing
            ? html`<sl-button
                size="small"
                ?disabled=${this.saving}
                @click=${() =>
                  this.change(() =>
                    profile.rules.push({
                      id: '',
                      description: '',
                      path_globs: [],
                      commands: [newCheck()],
                    })
                  )}
                >Add rule</sl-button
              >`
            : nothing
        }
      </section>
      <section data-unmatched>
        <h4>Unmatched paths</h4>
        <p>
          These checks run if any changed file has no matching rule, or if the
          diff is empty.
        </p>
        ${profile.unknown_default.some((c) => c.id === PROFILE_REQUIRED_CHECK) ? html`<p>The preset’s <code>repository-profile-required</code> command blocks publication. Add rules for your repository or replace this fallback with a test suite.</p>` : nothing}
        ${this.checks(profile.unknown_default, editing)}
      </section>
    `;
  }

  render() {
    const policy = this.flow.git_clone_config?.verification;
    const profile = policy?.profile;
    if (!policy || !profile || profile.version !== 'v1') return nothing;
    const draft = this.draft;
    return html`
      <div class="row">
        <strong>${profile.profile_id}</strong>
        ${this.canEdit ? html`<sl-button size="small" @click=${this.edit}>Edit commands</sl-button>` : nothing}
      </div>
      ${policy.docs_only && profile.unknown_default.some((c) => c.id === PROFILE_REQUIRED_CHECK) ? html`<p>Docs only for now. Other changes stay blocked until you replace the <code>${PROFILE_REQUIRED_CHECK}</code> check.</p>` : nothing}
      ${this.saved ? html`<span role="status">Verification commands saved.</span>` : nothing}
      <details>
        <summary>Verification commands</summary>
        <p>${profile.description}</p>
        ${this.groups(profile, false)}
      </details>
      ${this.canEdit || (draft && this.editable === undefined) ? this.editor(draft, policy.mode === 'off') : nothing}
    `;
  }

  private editor(draft: VerificationProfile | undefined, gateOff: boolean) {
    return html`<sl-dialog
      data-console-form
      label="Edit verification commands"
      .open=${!!draft}
      @sl-after-show=${() => {
        if (!this.showUnmatched) return;
        this.showUnmatched = false;
        this.renderRoot
          .querySelector('sl-dialog [data-unmatched]')
          ?.scrollIntoView({ block: 'start' });
      }}
      @sl-request-close=${(e: CustomEvent) => {
        if (this.saving || e.detail.source === 'overlay') e.preventDefault();
        else this.draft = undefined;
      }}
    >
      ${
        draft
          ? html`
              <p>
                These shell commands run in the repository checkout for future
                runs of this flow. Only use trusted commands. Keep secrets out
                of the profile.
              </p>
              ${gateOff ? html`<p>The gate is off. Saving these commands leaves it off.</p>` : nothing}
              <p>Profile <code>${draft.profile_id}</code></p>
              ${this.groups(draft, true)}
            `
          : nothing
      }
      <div slot="footer">
        ${
          this.conflict
            ? html`<div role="alert">
                This flow changed. Your draft is still here. Copy your edits and
                reload the page before saving.
              </div>`
            : this.error
              ? html`<div role="alert">${this.error}</div>`
              : nothing
        }
        <sl-button
          ?disabled=${this.saving}
          @click=${() => (this.draft = undefined)}
          >Cancel</sl-button
        >
        <sl-button
          variant="primary"
          ?loading=${this.saving}
          ?disabled=${!this.canEdit || this.conflict || this.saving || this.unchanged}
          @click=${this.save}
          >Save commands</sl-button
        >
      </div>
    </sl-dialog> `;
  }
}
