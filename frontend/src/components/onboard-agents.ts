/**
 * Onboard agents (new console, `/console/agents?dialog=onboard`).
 *
 * Source → Coverage → Review → Verify, then the discovery rail through the
 * first saved decision. Setup previews create nothing. Start discovery fixes
 * the rollout start so Verify compares authenticated reports received after
 * it; a copied block, command or issued key is never counted as a report.
 *
 * Only safe metadata lives in the address (source, step, rollout start,
 * organization, pending agent, the reviewed installation and its request
 * key). A one-time key lives in memory until the dialog closes and is never
 * cached, logged or put in history.
 */
import { selectArrowStyles } from '../styles/page-frame';
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import { getAgentManualSetup, type AgentManualSetupResponse } from '../api';
import { agentSetupHelp } from './agent-setup-help';
import type { ConsoleSession } from '../console-session';
import { pressConsoleLink } from '../console-transition';
import {
  DEVICE_COVERAGE_RESOURCES,
  ROSTER_SOURCE_LABEL,
  changePendingKey,
  readCounts,
  readDecisionReceipt,
  readDiscoverySetup,
  readPendingSetup,
  type DecisionReceipt,
  type DiscoverySetup,
  type PendingSetup,
  type ProgressCounts,
  type SetupDestination,
  type SetupSource,
} from '../discovery-progress-api';
import { isFingerprint } from '../discovery-devices-api';
import { hasPermission } from '../permissions';
import { Router } from '../router';
import {
  SectionRefused,
  invalidateDirectory,
  optionalSection,
} from '../views/authed/agent-collection';
import { substituteAgentKey, toToml } from './agent-manual-setup';
import { path as directoryPath, type Selection } from './extension-evidence';
import { DirectoryError, request, toolsStyles } from './tool-directory';
import './extension-bulk-review';

/** The address keys one decision receipt is bound to. */
function receiptBinding(q: URLSearchParams): string {
  return ['installation', 'decision', 'since']
    .map((k) => q.get(k) || '')
    .join('\n');
}

export const STEPS = ['Source', 'Coverage', 'Review', 'Verify'] as const;
/** The alert for each receipt problem; none once the receipt reads cleanly. */
const RECEIPT_ALERTS: Record<'scope' | 'denied' | 'failed' | '', string> = {
  scope:
    'This installation is outside the current scope. Choose another item to review.',
  denied: 'You cannot read this decision. Choose another item to review.',
  failed: 'The decision could not be confirmed yet. Check again.',
  '': '',
};
export const RAIL = [
  'Discover agents and devices',
  'Review loaded items',
  'Make the first decision',
] as const;

export const SOURCES: Record<SetupSource, [string, string]> = {
  organization: [
    'Claude organization',
    'Use managed settings and check which machines report.',
  ],
  cli: [
    'CLI on one machine',
    'Check settings first. Use the manual setup if they are locked.',
  ],
  mdm: [
    'Managed distribution',
    'Hand approved settings to the device administrator.',
  ],
};

const DESTINATIONS: [SetupDestination, string][] = [
  ['unknown', 'Not checked yet'],
  ['writable', 'The CLI can write local settings'],
  ['read_only', 'Settings are read-only, I can paste'],
  ['locked', 'Settings are locked by machine policy'],
  ['manual', 'I will paste the settings myself'],
];

export function defaultConnection(rows: OrgConnection[]): string {
  const enabled = rows.filter((row) => row.enabled);
  return enabled.length === 1 ? enabled[0].id : '';
}

interface OrgConnection {
  id: string;
  name: string;
  enabled: boolean;
}
interface Waiting extends Selection {
  name?: string | null;
  devices?: number;
}

const ON = html`<sl-badge class="chip" pill variant="success">On</sl-badge>`;
const OFF = html`<sl-badge class="chip" pill variant="neutral">Off</sl-badge>`;

/** Verify sentence: reports after the rollout start, never copies or keys. */
export function verifySentence(c: ProgressCounts): string {
  if (!c.reporting) return 'No machine has reported yet. Setup stays waiting.';
  if (c.expected == null)
    return `${c.reporting} machine${c.reporting === 1 ? '' : 's'} reported. Expected total unknown.`;
  return `${c.matched ?? 0} of ${c.expected} machines reported.`;
}

/** The address keeps safe metadata only. */
export const SAFE_PARAMS = [
  'dialog',
  'source',
  'step',
  'since',
  'connection',
  'agent',
  'installation',
  'decision',
] as const;

// The existing wizard links and the directory both use 'source'. Park
// the list filter separately until the wizard closes, including on reload.
export function onboardingAddress(address: string): URL {
  const url = new URL(address, location.origin);
  const q = url.searchParams;
  if (q.has('source')) q.set('listSource', q.get('source')!);
  q.delete('source');
  q.set('dialog', 'onboard');
  return url;
}

export function agentListAddress(address: string): URL {
  const url = new URL(address, location.origin);
  const q = url.searchParams;
  for (const k of SAFE_PARAMS) q.delete(k);
  if (q.has('listSource')) q.set('source', q.get('listSource')!);
  q.delete('listSource');
  return url;
}

@customElement('onboard-agents')
export class OnboardAgents extends LitElement {
  static styles = [
    ...toolsStyles,
    css`
      :host {
        display: contents;
      }
      sl-dialog {
        --width: 560px;
      }
      sl-dialog::part(body) {
        line-height: 1.5;
        overflow-wrap: anywhere;
      }
      small,
      .meta {
        display: block;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      h2 {
        margin: 0;
        font-size: var(--console-text-section);
        font-weight: 600;
      }
      h3 {
        margin: var(--sl-spacing-small) 0 0;
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      .source-option > span {
        display: grid;
        text-align: start;
      }
      p {
        margin: var(--sl-spacing-x-small) 0;
      }
      .source-option {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: flex-start;
        padding-block: var(--sl-spacing-small);
        border-bottom: 1px solid var(--console-hairline);
        cursor: pointer;
        min-height: var(--target);
      }
      .source-option input {
        margin-top: 0.3em;
        accent-color: var(--console-action);
      }
      .rail {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-small);
        padding: 0;
        margin: var(--sl-spacing-small) 0;
        list-style: none;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .rail li + li::before {
        content: '→ ';
      }
      .rail [aria-current='step'] {
        color: inherit;
        font-weight: 600;
      }
      .rail .done::after {
        content: ' ✓';
      }
      .receipt:focus-visible,
      h2:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }
      code,
      pre {
        font-family: var(--sl-font-mono);
        font-size: var(--console-text-meta);
        overflow-wrap: anywhere;
        white-space: pre-wrap;
      }
      pre {
        margin: var(--sl-spacing-x-small) 0;
        padding: var(--sl-spacing-small);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        max-height: 14rem;
        overflow: auto;
      }
      a {
        color: var(--console-link-color);
        display: inline-flex;
        align-items: center;
        min-height: var(--target);
      }
      a.pending,
      a:active {
        background: var(--sl-color-primary-100);
        color: var(--sl-color-primary-800);
      }
      select {
        color: inherit;
        font: inherit;
        background: var(--console-page);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        min-height: var(--target);
        max-width: 100%;
        padding-inline-start: 10px;
        ${selectArrowStyles}
      }
      label.field {
        display: grid;
        gap: var(--sl-spacing-2x-small);
        margin-block: var(--sl-spacing-small);
      }
      summary {
        cursor: pointer;
        min-height: var(--target);
        align-content: center;
      }
      [role='alert'] {
        color: var(--sl-color-warning-800);
      }
      sl-skeleton {
        display: block;
        height: 1.5em;
        margin-block: var(--sl-spacing-small);
      }
      .foot {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: center;
        width: 100%;
      }
      .grow {
        flex: 1;
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button {
          --sl-input-height-small: 44px;
          --sl-input-height-medium: 44px;
        }
        a,
        select,
        summary,
        .source-option {
          min-height: 44px;
        }
      }
    `,
  ];

  @property({ attribute: false }) session!: ConsoleSession;
  /** The current address. The dialog reads and writes only safe parameters. */
  @property() address = '';

  @state() private setup?: DiscoverySetup;
  @state() private counts?: ProgressCounts;
  @state() private orgs?: OrgConnection[];
  @state() private pending?: PendingSetup;
  @state() private manual?: AgentManualSetupResponse;
  @state() private waiting?: Waiting[];
  /**
   * The bound decision receipt: an object once confirmed, null when the
   * server confirmed it is still pending, undefined while unknown.
   */
  @state() private receipt?: DecisionReceipt | null;
  /** Why the bound receipt could not be confirmed, if it could not. */
  @state() private receiptProblem: 'scope' | 'denied' | 'failed' | '' = '';
  @state() private reviewing?: Selection;
  @state() private destination: SetupDestination = 'unknown';
  @state() private error = '';
  @state() private message = '';
  @state() private busy = false;
  @state() private denied = '';
  /**
   * Who refused: the permission gate on open (stays), the server for this
   * address (re-read when the address moves), or a session that is no
   * longer valid (stays, and nothing private is kept or read again).
   */
  private deniedBy: 'gate' | 'server' | '' = '';
  @state() private signedOut = false;
  /** The source whose setup read the server refused for this person. */
  @state() private refused: SetupSource | '' = '';
  @state() private copied = false;
  /** In memory only. Cleared on close, cancel, replace and disconnect. */
  private token = '';
  private read?: AbortController;
  /** The one receipt read in flight, bound to the address that asked. */
  private receiptRead?: AbortController;
  /** The control inside this dialog that held focus before this render. */
  private lastFocus?: Element;
  /** A rail Check again started from the keyboard or pointer in the rail. */
  private railFocus = false;
  /** The extension whose Review opened the review dialog. */
  private returnTo = '';

  private get params(): URLSearchParams {
    return new URL(this.address || location.href, location.origin).searchParams;
  }
  private get source(): SetupSource | '' {
    const s = this.params.get('source');
    return s === 'cli' || s === 'organization' || s === 'mdm' ? s : '';
  }
  private get step(): number {
    const n = Number(this.params.get('step') || 1);
    return n >= 1 && n <= 4 ? n : 1;
  }
  private get since(): string {
    const s = this.params.get('since') || '';
    return Number.isFinite(Date.parse(s)) ? s : '';
  }
  private can(permission: string): boolean {
    return (
      !!this.session?.enabled &&
      !this.session.cache.disposed &&
      hasPermission(this.session.permissions, permission)
    );
  }

  connectedCallback(): void {
    super.connectedCallback();
    if (!this.can('manage_own_agents')) {
      this.denied =
        'You cannot start discovery here. An account admin can review your access.';
      this.deniedBy = 'gate';
      return;
    }
    void this.refresh();
  }
  disconnectedCallback(): void {
    this.read?.abort();
    this.receiptRead?.abort();
    this.token = '';
    super.disconnectedCallback();
  }

  /** The control in this dialog that holds focus now, if the person put it there. */
  private ownFocus(): Element | undefined {
    const at = (this.renderRoot as ShadowRoot).activeElement;
    // The modal parks focus on its own panel when a control disappears;
    // that is not where the person is working.
    return at && at.localName !== 'sl-dialog' ? at : undefined;
  }
  /**
   * Nothing the person chose holds focus: the page body, or the dialog
   * panel the modal falls back to when the focused control is removed.
   */
  private focusLost(): boolean {
    const a = document.activeElement;
    if (!a || a === document.body) return true;
    const own = (this.renderRoot as ShadowRoot).activeElement;
    return own?.localName === 'sl-dialog';
  }
  /**
   * Keep focus where the person is working. Focus only moves when the
   * control that held it is gone and nothing else took it: never after the
   * person moved on.
   */
  protected updated(): void {
    const root = this.renderRoot as ShadowRoot;
    const receipt = root.querySelector<HTMLElement>('.receipt');
    // A held rail read answered while focus waited on the rail: hand it to
    // the next control there, if the new state offers one.
    if (
      this.railFocus &&
      receipt &&
      root.activeElement === receipt &&
      receipt.getAttribute('aria-busy') !== 'true'
    ) {
      this.railFocus = false;
      const next = receipt.querySelector<
        HTMLElement & { updateComplete?: Promise<unknown> }
      >('sl-button');
      // Wait for the button to render, then move only if nothing else did.
      void Promise.resolve(next?.updateComplete).then(() => {
        if (next?.isConnected && root.activeElement === receipt) next.focus();
      });
      return;
    }
    // The review dialog hands focus back to its Review button once, on close.
    const back =
      this.returnTo && !this.reviewing
        ? root.querySelector<HTMLElement>(
            `sl-button[data-review="${CSS.escape(this.returnTo)}"]`
          )
        : null;
    if (!this.reviewing) this.returnTo = '';
    if (!this.focusLost()) return;
    if (!back && (!this.lastFocus || this.lastFocus.isConnected)) return;
    const target =
      back ||
      (this.railFocus && receipt) ||
      root.querySelector<HTMLElement>('h2');
    void Promise.resolve(
      (target as { updateComplete?: Promise<unknown> } | null)?.updateComplete
    ).then(() => {
      if (target?.isConnected && this.focusLost()) target.focus();
    });
  }

  protected willUpdate(changed: Map<string, unknown>): void {
    // Where focus is before this render, so a removed control can hand it on.
    // Focus outside the dialog means the person moved on: nothing to keep.
    this.lastFocus = this.ownFocus();
    if (!this.lastFocus?.closest('.receipt')) this.railFocus = false;
    const before = changed.get('address') as string | undefined;
    if (before === undefined || !this.isConnected || this.signedOut) return;
    if (this.denied && this.deniedBy === 'gate') return;
    const was = new URL(before || location.href, location.origin).searchParams;
    // A receipt belongs to one installation, decision and window. Drop it
    // before the next render whenever any of them moves.
    if (receiptBinding(was) !== receiptBinding(this.params)) {
      this.receiptRead?.abort();
      this.receipt = undefined;
      this.receiptProblem = '';
      this.railFocus = false;
    }
    const keys = [
      'source',
      'step',
      'since',
      'connection',
      'agent',
      'installation',
      'decision',
    ];
    if (keys.some((k) => was.get(k) !== this.params.get(k))) {
      // A server refusal belonged to the earlier address; read this one.
      if (this.deniedBy === 'server') this.denied = this.deniedBy = '';
      void this.refresh();
    }
  }

  /**
   * The session is no longer valid (a 401 the token refresh could not
   * renew). Drop everything private this dialog holds, stop reading, and
   * offer sign-in. A refused scope is a 403 and is handled separately.
   */
  private endSession(): void {
    this.read?.abort();
    this.receiptRead?.abort();
    this.token = '';
    this.signedOut = true;
    this.denied = this.deniedBy = '';
    this.error = this.message = '';
    this.setup = this.counts = this.orgs = undefined;
    this.pending = this.manual = this.waiting = undefined;
    this.receipt = undefined;
    this.receiptProblem = '';
    this.reviewing = undefined;
    this.railFocus = false;
    this.session.cache.invalidate(...DEVICE_COVERAGE_RESOURCES);
  }

  /** Move within the dialog. Only safe parameters reach history. */
  private go(update: Record<string, string | null>): void {
    const url = new URL(this.address || location.href, location.origin);
    for (const [k, v] of Object.entries(update))
      if (v === null) url.searchParams.delete(k);
      else url.searchParams.set(k, v);
    this.error = this.message = '';
    Router.go(url.pathname + url.search + url.hash);
    void this.updateComplete.then(() =>
      this.renderRoot.querySelector<HTMLElement>('h2')?.focus()
    );
  }
  private close(): void {
    this.token = '';
    const url = agentListAddress(this.address || location.href);
    this.dispatchEvent(new CustomEvent('onboard-close'));
    Router.go(url.pathname + url.search + url.hash);
  }

  /** Recheck every read the current step needs. */
  async refresh(): Promise<void> {
    this.read?.abort();
    const { signal } = (this.read = new AbortController());
    this.error = '';
    const source = this.source;
    // Never show one source's setup, or an earlier refusal, under another.
    if (
      this.setup &&
      (this.setup.source !== source ||
        (source === 'organization' &&
          this.setup.organization?.id !==
            (this.params.get('connection') ||
              defaultConnection(this.orgs ?? []))))
    )
      this.setup = undefined;
    if (this.refused !== source) this.refused = '';
    const tasks: Promise<unknown>[] = [];
    const organizations =
      source === 'organization' && this.step >= 2 && !this.orgs
        ? request<OrgConnection[]>('/account/claude-org-connections', {
            signal,
          }).then((rows) => {
            if (!signal.aborted) this.orgs = rows;
          })
        : Promise.resolve();
    if (source && this.step >= 2)
      tasks.push(
        organizations
          .then(() => {
            signal.throwIfAborted();
            return readDiscoverySetup(
              source,
              this.destination,
              this.params.get('connection') ||
                defaultConnection(this.orgs ?? []),
              signal
            );
          })
          .then(
            (s) => {
              if (signal.aborted) return;
              this.setup = s;
              this.refused = '';
            },
            (e) => {
              // Managed distribution needs an admin; the CLI may still be open.
              // Only this exact refusal is recoverable. Signed-out, other
              // sources and other reads keep their own handling below.
              if (
                source === 'mdm' &&
                e instanceof DirectoryError &&
                e.status === 403
              ) {
                if (signal.aborted) return;
                this.setup = undefined;
                this.refused = 'mdm';
                return;
              }
              throw e;
            }
          )
      );
    const agent = this.params.get('agent');
    if (source === 'cli' && agent && this.step >= 2)
      tasks.push(this.readPending(agent, signal));
    if (this.step >= 2) tasks.push(this.readCounts(signal));
    if (this.step === 4) tasks.push(this.readRail(signal));
    try {
      await Promise.all(tasks);
    } catch (e) {
      if (signal.aborted) return;
      if (e instanceof DirectoryError && e.status === 401) {
        this.endSession();
        return;
      }
      if (e instanceof DirectoryError && e.status === 403) {
        if (source === 'organization')
          this.error =
            'An account admin manages the Claude organization. Use the CLI or ask an admin.';
        else {
          this.denied =
            'You cannot start discovery here. An account admin can review your access.';
          this.deniedBy = 'server';
        }
        return;
      }
      this.error =
        source === 'organization' &&
        e instanceof DirectoryError &&
        e.status === 404
          ? 'This Claude organization is no longer available. Choose another.'
          : 'Could not load available discovery sources. Your choices are kept.';
    }
  }
  private async readCounts(signal: AbortSignal): Promise<void> {
    const since = this.step === 4 ? this.since : '';
    const read = this.session.cache.read(
      { resource: 'devices.account', filters: { window: since || 'onboard' } },
      optionalSection((s) => readCounts(since, s)),
      signal
    );
    if (read.hit && !this.counts) this.counts = read.hit.value;
    try {
      this.counts = await read.refresh;
    } catch (e) {
      // A refused count or missing roster keeps the inventory path open.
      if (e instanceof SectionRefused) {
        this.counts = undefined;
        return;
      }
      if (e instanceof DirectoryError && e.status === 503) return;
      // Directory invalidation can cancel the shared count independently of setup.
      if (e instanceof DOMException && e.name === 'AbortError') return;
      throw e;
    }
  }
  private async readPending(agent: string, signal: AbortSignal): Promise<void> {
    const manual = await getAgentManualSetup(agent);
    if (signal.aborted) return;
    this.manual = manual;
    if (!manual.pending) {
      this.pending = undefined;
      return;
    }
    this.pending = await readPendingSetup(
      agent,
      manual.pending.enrollment_id,
      this.destination,
      signal
    );
  }
  private async readRail(signal: AbortSignal): Promise<void> {
    const q = new URLSearchParams({
      view: 'definitions',
      state: 'waiting',
      limit: '5',
    });
    const page = await request<{ items: Waiting[] }>(`${directoryPath}?${q}`, {
      signal,
    }).catch((e) => {
      if (e instanceof DirectoryError && e.status === 403) return { items: [] };
      throw e;
    });
    if (signal.aborted) return;
    this.waiting = page.items;
    await this.readReceipt(signal);
  }
  /**
   * Read the bound receipt again on request. Refusals and failures land in
   * the rail through readReceipt; a signed-out reply closes the dialog the
   * same way a refused load does, and only while the binding is unchanged.
   */
  private checkAgain(): void {
    const binding = receiptBinding(this.params);
    // Keep focus on the rail while it reads, if that is where it was.
    const receipt = this.renderRoot.querySelector('.receipt');
    const at = this.ownFocus();
    this.railFocus = !!receipt && !!at && receipt.contains(at);
    this.readReceipt().catch((e) => {
      if (binding !== receiptBinding(this.params)) return;
      if (e instanceof DirectoryError && e.status === 401) {
        this.endSession();
        return;
      }
      this.receiptProblem = 'failed';
    });
  }
  private async readReceipt(signal?: AbortSignal): Promise<void> {
    // One read at a time: a newer read, Check again or address change
    // supersedes an older one, and only a reply for this address lands.
    this.receiptRead?.abort();
    const own = (this.receiptRead = new AbortController());
    signal?.addEventListener('abort', () => own.abort(), { once: true });
    const binding = receiptBinding(this.params);
    const current = (): boolean =>
      !own.signal.aborted && binding === receiptBinding(this.params);
    const installation = this.params.get('installation');
    const key = this.params.get('decision');
    if (!installation || !key) {
      this.receipt = undefined;
      this.receiptProblem = '';
      return;
    }
    // Unknown until this read answers: never keep an earlier state.
    this.receipt = undefined;
    this.receiptProblem = '';
    try {
      const receipt = await readDecisionReceipt(
        installation,
        key,
        this.since,
        own.signal
      );
      if (current()) this.receipt = receipt;
    } catch (e) {
      if (!current()) return;
      if (e instanceof DOMException && e.name === 'AbortError') return;
      // A refused or failed read never leaves an earlier receipt behind,
      // and never reads as a saved decision waiting for its receipt.
      this.receipt = undefined;
      const status = e instanceof DirectoryError ? e.status : 0;
      if (status === 401) throw e;
      // The alert is drawn from this one field, so status, progress and
      // alert always change together and no other error is touched.
      this.receiptProblem =
        status === 404 ? 'scope' : status === 403 ? 'denied' : 'failed';
    }
  }

  private async changeDestination(next: SetupDestination): Promise<void> {
    this.destination = next;
    this.token = '';
    await this.refresh();
  }

  /** Issue, replace or cancel the pending application key. */
  private async changeKey(
    action: 'issue' | 'replace' | 'cancel'
  ): Promise<void> {
    const pending = this.pending;
    if (!pending || this.busy) return;
    if (action !== 'cancel' && !pending.can_issue) return;
    this.busy = true;
    this.token = '';
    try {
      const result = await changePendingKey(pending, action);
      if (action === 'cancel') {
        this.message = 'Pending key revoked. The setup stays waiting.';
      } else {
        this.token = result.token || '';
        this.message =
          action === 'replace'
            ? 'The earlier key was revoked. Store this key now. It is shown once.'
            : 'Store this key now. It is shown once.';
      }
      this.session.cache.invalidate(...DEVICE_COVERAGE_RESOURCES);
    } catch (e) {
      // A lost or duplicate reply: reread the preview, never retry blindly.
      this.error =
        e instanceof DirectoryError && e.status === 409
          ? 'This setup changed. Check it again before issuing a key.'
          : 'The key change could not be confirmed. Check the setup again.';
    } finally {
      this.busy = false;
      // Reread the preview so the next action binds to the current key.
      const agent = this.params.get('agent');
      if (agent)
        await this.readPending(agent, new AbortController().signal).catch(
          () => undefined
        );
    }
  }

  private start(): void {
    this.session.cache.invalidate(...DEVICE_COVERAGE_RESOURCES);
    this.go({ step: '4', since: new Date().toISOString() });
  }

  private async decided(
    e: CustomEvent<(Selection & { key?: string })[]>
  ): Promise<void> {
    const saved = e.detail[0];
    if (!saved?.key) return;
    invalidateDirectory(this.session);
    const q = new URLSearchParams({
      view: 'installations',
      agent_kind: saved.agent_kind,
      extension_kind: saved.extension_kind,
      extension_id: saved.extension_id,
      limit: '1',
    });
    try {
      const page = await request<{ items: { id: string }[] }>(
        `${directoryPath}?${q}`
      );
      const installation = page.items[0]?.id;
      if (installation)
        this.go({ installation, decision: saved.key, step: '4' });
    } catch {
      this.error = 'Decision saved. Its receipt could not be read yet.';
    }
  }

  private snippet(): string {
    const files = this.manual?.instructions?.files || [];
    const env = this.manual?.instructions?.env || {};
    const key = this.token || null;
    const parts = files.map((f) => {
      const merge = substituteAgentKey(f.merge, key);
      return `# ${f.path}\n${f.format === 'toml' ? toToml(merge) : JSON.stringify(merge, null, 2)}`;
    });
    const vars = Object.entries(substituteAgentKey(env, key)).map(
      ([k, v]) => `export ${k}='${String(v).replace(/'/g, `'\\''`)}'`
    );
    return [...parts, ...vars].join('\n\n');
  }

  private line(title: unknown, detail: unknown, end: unknown = nothing) {
    return html`<div class="line">
      <div>
        <div>${title}</div>
        <small>${detail}</small>
      </div>
      ${end}
    </div>`;
  }
  private skeleton(rows = 3) {
    return html`<div aria-busy="true">
      ${Array.from({ length: rows }, () => html`<sl-skeleton effect="none"></sl-skeleton>`)}
    </div>`;
  }
  private rail(done: number) {
    return html`<ol class="rail" aria-label="Discovery steps">
      ${RAIL.map(
        (r, i) =>
          html`<li
            class=${i < done ? 'done' : ''}
            aria-current=${i === done ? 'step' : 'false'}
          >
            ${r}
          </li>`
      )}
    </ol>`;
  }

  private renderSource() {
    const source = this.source;
    return html`<h3>See and govern the agents we already run</h3>
      <p>
        Needs the CLI on each machine or a Claude organization. Decide which
        skills, plugins, servers and hooks may load.
      </p>
      ${this.rail(0)}
      <div role="radiogroup" aria-label="Source">
        ${(Object.keys(SOURCES) as SetupSource[]).map(
          (s) =>
            html`<label class="source-option">
              <input
                type="radio"
                name="source"
                .checked=${source === s}
                @change=${() => this.go({ source: s })}
              />
              <span
                ><strong>${SOURCES[s][0]}</strong
                ><small>${SOURCES[s][1]}</small></span
              >
            </label>`
        )}
      </div>
      <small
        >Need the previous setup wizard?
        <a href="/console/agents?onboard=govern">Classic setup</a></small
      >`;
  }

  private renderExpected() {
    const c = this.counts;
    if (!c) return this.skeleton(1);
    const machines =
      c.expected == null
        ? `${c.reporting} machines reported · expected total unknown`
        : `${c.agents} expected agents · ${c.expected} machines`;
    const from = c.roster_source
      ? 'Expected machines from ' + ROSTER_SOURCE_LABEL[c.roster_source]
      : 'No expected machine list. Add a roster on Devices to compare.';
    return this.line(machines, from);
  }

  private renderCoverage() {
    const setup = this.setup;
    const source = this.source;
    const rows = setup
      ? html`${this.line(
          'Collect inventory',
          'Agent versions, installed extensions and reporting source',
          setup.inventory ? ON : OFF
        )}
        ${this.line(
          'Load reports',
          'Existing seat reports stay separate. They identify no machine.'
        )}
        ${this.line(
          'Extension text',
          'Only collected after a separate review.',
          OFF
        )}
        ${this.line('Model routing', 'Stays unchanged by discovery.')}`
      : this.skeleton(3);
    return html`${this.renderExpected()} ${rows}
    ${source === 'cli' ? this.renderCli() : nothing}
    ${source === 'organization' ? this.renderOrganization() : nothing}
    ${source === 'mdm' ? this.renderMdm() : nothing}`;
  }

  private renderCli() {
    const setup = this.setup;
    const command = setup?.command;
    return html`<h3>Run on the machine</h3>
      ${
        command
          ? html`<pre>${command}</pre>
              <sl-button
                size="small"
                @click=${async () => {
                  await navigator.clipboard
                    ?.writeText(command)
                    .catch(() => undefined);
                  this.copied = true;
                }}
                >${this.copied ? 'Copied' : 'Copy setup'}</sl-button
              >
              <small
                >A copied command is not a report. Setup stays waiting until the
                machine sends one.</small
              >`
          : this.skeleton(1)
      }
      <label class="field">
        <span>Can the CLI write local settings on this machine?</span>
        <select
          @change=${(e: Event) =>
            this.changeDestination(
              (e.target as HTMLSelectElement).value as SetupDestination
            )}
        >
          ${DESTINATIONS.map(
            ([v, t]) =>
              html`<option value=${v} .selected=${this.destination === v}>
                ${t}
              </option>`
          )}
        </select>
        <small
          >Check before issuing a key. The installer checks the file
          itself.</small
        >
      </label>
      ${
        this.destination === 'locked'
          ? html`<p role="status">
              Machine policy locks these settings. Hand approved settings to the
              device administrator.
              <a
                @pointerdown=${pressConsoleLink}
                href="/console/settings/account/claude-organization"
                >Managed settings</a
              >
            </p>`
          : nothing
      }
      ${
        this.destination === 'read_only' || this.destination === 'manual'
          ? html`<details open>
              <summary>Cannot write settings? Paste this.</summary>
              ${
                this.destination === 'read_only'
                  ? html`<p>
                      Paste the settings below into the destination yourself.
                      <sl-button
                        size="small"
                        @click=${() => this.changeDestination('manual')}
                        >I will paste them</sl-button
                      >
                    </p>`
                  : nothing
              }
              ${this.renderPending()}
            </details>`
          : this.params.get('agent')
            ? this.renderPending()
            : nothing
      }`;
  }

  private renderPending() {
    const agent = this.params.get('agent');
    if (!agent)
      return html`<p>
        Run <code>preloop agents onboard</code> on the machine. When it cannot
        write settings, its setup waits on the agent page. Open it from there to
        paste the settings here.
      </p>`;
    if (!this.manual) return this.skeleton(2);
    const p = this.pending;
    if (!p)
      return html`<p>${this.manual.display_name} has no pending setup.</p>`;
    const snippet = this.snippet();
    return html`${this.line(
        this.manual.display_name,
        'Pending setup · expires ' + new Date(p.expires_at).toLocaleString()
      )}
      ${
        p.credential_id
          ? this.line(
              'Key issued',
              this.token
                ? 'Shown once below. Store it now.'
                : 'Not shown again. If it was lost, replace it: the old key is revoked first.'
            )
          : nothing
      }
      ${
        snippet
          ? html`<pre aria-label="Settings to paste">${snippet}</pre>`
          : html`<p>This agent type has no manual settings yet.</p>`
      }
      <div class="foot">
        ${
          !p.credential_id
            ? html`<sl-button
                size="small"
                ?disabled=${!p.can_issue || this.busy}
                @click=${() => this.changeKey('issue')}
                >Issue key</sl-button
              >`
            : html`<sl-button
                size="small"
                ?disabled=${!p.can_issue || this.busy}
                @click=${() => this.changeKey('replace')}
                >Replace key</sl-button
              >`
        }
        ${
          p.credential_id
            ? html`<sl-button
                size="small"
                ?disabled=${this.busy}
                @click=${() => this.changeKey('cancel')}
                >Revoke pending key</sl-button
              >`
            : nothing
        }
      </div>
      ${
        !p.can_issue
          ? html`<small
              >Choose whether the CLI can write or you will paste before a key
              is issued.</small
            >`
          : nothing
      }`;
  }

  private renderOrganization() {
    const orgs = this.orgs;
    const id = this.params.get('connection') || defaultConnection(orgs ?? []);
    const org = this.setup?.organization;
    return html`<h3>Claude organization</h3>
      ${
        !orgs
          ? this.error
            ? nothing
            : this.skeleton(1)
          : orgs.length
            ? html`<label class="field"
                ><span>Organization</span>
                <select
                  @change=${(e: Event) =>
                    this.go({
                      connection: (e.target as HTMLSelectElement).value || null,
                    })}
                >
                  ${defaultConnection(orgs) && orgs.some((o) => o.id === id) ? nothing : html`<option value="">Choose an organization</option>`}
                  ${orgs.map(
                    (o) =>
                      html`<option value=${o.id} .selected=${o.id === id}>
                        ${o.name}
                      </option>`
                  )}
                </select></label
              >`
            : html`<p>
                No Claude organization is connected. Use the CLI, or connect one
                in Settings.
              </p>`
      }
      ${
        org
          ? html`${this.line('Discovery', org.discovery_enabled ? 'Reports installed agents and extensions' : 'Off in the organization settings', org.discovery_enabled ? ON : OFF)}
              ${this.line('Enrollment limit', org.max_devices == null ? 'No limit' : org.max_devices + ' machines')}
              ${this.line('Bootstrap', org.bootstrap_mode || 'Not set')}
              ${this.line('Opt-out', org.allow_device_opt_out ? 'People can opt a machine out' : 'Not allowed')}
              ${this.line('Telemetry details', org.telemetry_tool_details ? 'On in the organization settings' : 'Off', org.telemetry_tool_details ? ON : OFF)}
              <p>
                The signed settings block is set in Settings. A copied block is
                not evidence: setup stays waiting until machines report.
              </p>`
          : nothing
      }
      <a
        @pointerdown=${pressConsoleLink}
        href="/console/settings/account/claude-organization"
        >Open Claude organization</a
      >`;
  }

  private renderMdm() {
    return html`<h3>Managed distribution</h3>
      <p>
        Give the device administrator the approved settings and the reporting
        command. Preloop does not install software on machines.
      </p>
      <pre>preloop agents discover --report --no-extension-content</pre>
      <small
        >Machines count once their first authenticated report arrives.</small
      >
      <a
        @pointerdown=${pressConsoleLink}
        href="/console/settings/account/claude-organization"
        >Managed settings</a
      >`;
  }

  /** Managed distribution refused: explain, and offer the CLI in place. */
  private renderRefused() {
    return html`<div class="refused" role="alert">
        <p>
          Managed distribution needs an admin. You can start discovery with the
          CLI on one machine, or ask an admin to set up distribution.
        </p>
      </div>
      <sl-button
        size="small"
        @click=${() => this.go({ source: 'cli', step: '2' })}
        >Use the CLI on one machine</sl-button
      >`;
  }

  private renderReview() {
    const source = this.source;
    return html`<p>
        These machines will report installed agents and extensions. Model
        routing stays unchanged.
      </p>
      ${this.line('Source', source ? SOURCES[source][0] : 'Not chosen')}
      ${this.renderExpected()}
      ${this.line(
        'What this allows',
        'Inventory reports only. This step grants no tool access and collects no extension text.'
      )}
      ${this.line(
        'Verify',
        'Counts only authenticated reports received after you start.'
      )}`;
  }

  private renderVerify() {
    const c = this.counts;
    const receipt = this.receipt;
    const reported = !!c?.reporting;
    // Progress comes from confirmed replies only, never from the address.
    const decision = !!this.params.get('decision');
    const problem = decision ? this.receiptProblem : '';
    const done = receipt
      ? 3
      : decision && receipt === null
        ? 2
        : reported
          ? 1
          : 0;
    const busy = decision && receipt === undefined && !problem;
    return html`${
        c
          ? html`${this.line(
              html`<strong>${verifySentence(c)}</strong>`,
              'Since ' + new Date(this.since || c.window_start).toLocaleString()
            )}
            ${
              c.missing
                ? this.line(
                    `${c.missing} expected machine${c.missing === 1 ? '' : 's'} not reporting`,
                    'No report yet is a waiting state. Ask the owner or check again.',
                    c.missing_device && isFingerprint(c.missing_device)
                      ? html`<a
                          @pointerdown=${pressConsoleLink}
                          href=${'/console/devices/' + c.missing_device + '?tab=evidence'}
                          >Open device</a
                        >`
                      : nothing
                  )
                : nothing
            }
            ${
              c.locked
                ? this.line(
                    `${c.locked} machine${c.locked === 1 ? '' : 's'} with locked settings`,
                    'Reports arrive. Settings need managed distribution.'
                  )
                : nothing
            }
            ${
              c.unlinked
                ? this.line(
                    `${c.unlinked} fleet record${c.unlinked === 1 ? '' : 's'} without a fingerprint`,
                    'Reconcile them in Roster.'
                  )
                : nothing
            }
            ${this.line(
              `${c.agents} agents reported`,
              `${c.current} machines have current settings. Reports and settings checks are separate.`
            )}`
          : this.skeleton(3)
      }
      <h3>Next</h3>
      ${this.rail(done)}
      <div class="receipt" tabindex="-1" aria-busy=${busy ? 'true' : 'false'}>
        ${
          receipt
            ? this.line(
                html`<strong>First decision complete</strong>`,
                `${receipt.extension_id} · revision ${receipt.revision}${receipt.content_hash ? ' · SHA-256 …' + receipt.content_hash.slice(-4) : ''}. Delivery and use are checked separately.`,
                html`<a @pointerdown=${pressConsoleLink} href=${receipt.href}
                  >View receipt</a
                >`
              )
            : problem === 'failed'
              ? this.line(
                  'Decision not confirmed',
                  'Its state could not be read. Nothing is marked done.',
                  html`<sl-button size="small" @click=${() => this.checkAgain()}
                    >Check again</sl-button
                  >`
                )
              : busy
                ? this.skeleton(1)
                : decision && receipt === null
                  ? this.line(
                      'Decision saved',
                      'Waiting for its receipt.',
                      html`<sl-button
                        size="small"
                        @click=${() => this.checkAgain()}
                        >Check again</sl-button
                      >`
                    )
                  : !this.waiting
                    ? this.skeleton(2)
                    : this.waiting.length
                      ? this.waiting.map((w) =>
                          this.line(
                            w.name || w.extension_id,
                            `${w.extension_kind} · ${w.agent_kind}${w.devices ? ' · ' + w.devices + ' machines' : ''}`,
                            this.can('manage_agents')
                              ? html`<sl-button
                                  size="small"
                                  data-review=${w.extension_id}
                                  @click=${() => {
                                    this.returnTo = w.extension_id;
                                    this.reviewing = {
                                      agent_kind: w.agent_kind,
                                      extension_kind: w.extension_kind,
                                      extension_id: w.extension_id,
                                    };
                                  }}
                                  >Review</sl-button
                                >`
                              : nothing
                          )
                        )
                      : html`<p>
                          ${
                            reported
                              ? 'Nothing waits for a decision yet.'
                              : 'Loaded items appear after the first report.'
                          }
                        </p>`
        }
      </div>
      <p>
        <a
          @pointerdown=${pressConsoleLink}
          href=${'/console/devices' + (this.since ? '?since=' + encodeURIComponent(this.since) : '')}
          >Open Devices</a
        >
        to continue the rollout.
      </p>`;
  }

  render() {
    if (this.reviewing)
      return html`<extension-bulk-review
        .session=${this.session}
        .selection=${[this.reviewing]}
        @decisions-saved=${(e: CustomEvent<(Selection & { key?: string })[]>) =>
          void this.decided(e)}
        @review-close=${() => {
          this.reviewing = undefined;
        }}
      ></extension-bulk-review>`;
    const step = this.step;
    const source = this.source;
    const refused = !!this.refused && this.refused === source && step > 1;
    const blocked = this.signedOut || !!this.denied;
    const receiptAlert =
      !blocked && step === 4 && this.params.get('decision')
        ? RECEIPT_ALERTS[this.receiptProblem]
        : '';
    const body = this.signedOut
      ? html`<p role="alert">
          Your session has ended. Sign in again to continue; nothing was
          changed. <a href="/login">Sign in</a>
        </p>`
      : this.denied
        ? html`<p role="alert">${this.denied} <a href="/console">Home</a></p>`
        : refused
          ? this.renderRefused()
          : [
              () => this.renderSource(),
              () => this.renderCoverage(),
              () => this.renderReview(),
              () => this.renderVerify(),
            ][step - 1]();
    const primary =
      step === 4
        ? 'Review agents'
        : step === 3
          ? 'Start discovery'
          : 'Continue';
    return html`<sl-dialog
      open
      label="Onboard agents"
      @sl-request-close=${(e: Event) => {
        if (this.busy) e.preventDefault();
      }}
      @sl-after-hide=${(e: Event) => {
        if (e.target === e.currentTarget) this.close();
      }}
    >
      <div slot="label">
        <small>Step ${step} of 4 · ${STEPS[step - 1]}</small>
        <h2 tabindex="-1">Onboard agents</h2>
      </div>
      ${receiptAlert ? html`<p role="alert">${receiptAlert}</p>` : nothing}
      ${this.error && !blocked ? html`<p role="alert">${this.error} <sl-button size="small" @click=${this.refresh}>Retry</sl-button></p>` : nothing}
      ${this.message ? html`<p role="status">${this.message}</p>` : nothing}
      ${body}
      ${
        !blocked && !this.busy
          ? agentSetupHelp(
              `Help me onboard agents. I’m on step ${step} of 4, ${STEPS[step - 1]}${source ? ' (' + SOURCES[source][0] + ')' : ''}. What should I do here?`
            )
          : nothing
      }
      <div slot="footer" class="foot">
        ${
          step > 1 && step < 4 && !blocked
            ? html`<sl-button
                size="small"
                @click=${() => this.go({ step: String(step - 1) })}
                >Back</sl-button
              >`
            : nothing
        }
        ${
          step === 4 && !blocked
            ? html`<sl-button size="small" @click=${this.refresh}
                >Check again</sl-button
              >`
            : nothing
        }
        <span class="grow"></span>
        ${
          blocked
            ? html`<sl-button size="small" @click=${this.close}
                >Close</sl-button
              >`
            : html`<sl-button
                variant="primary"
                size="small"
                ?disabled=${
                  this.busy ||
                  refused ||
                  (step === 1 && !source) ||
                  (step === 2 && !this.setup)
                }
                @click=${() => {
                  if (step === 4) this.close();
                  else if (step === 3) this.start();
                  else this.go({ step: String(step + 1) });
                }}
                >${primary}</sl-button
              >`
        }
      </div>
    </sl-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'onboard-agents': OnboardAgents;
  }
}
