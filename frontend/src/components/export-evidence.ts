import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { consolePanelMotion, consoleDialogMotion } from '../console-transition';
import { currentConsoleSession } from '../console-session';
import { listSigningKeys, type SigningKey } from '../records-api';
import { downloadBlob } from '../utils/records-format';
import {
  recordRead,
  recordStyles,
  type Retention,
  type Selection,
} from '../views/authed/record-list';
import { daysInWords, removableFrom } from '../utils/records-format';
import consoleStyles from '../styles/console-styles.css?inline';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';

interface Review {
  digest: string;
  sample?: {
    id: string;
    action: string;
    actor?: string;
    agent?: string;
    decision?: string;
    decider?: string;
    resource_id?: string;
  }[];
  full_period: boolean;
  download_seconds: number;
  manifest: {
    account_id: string;
    counts: Record<string, number>;
    redactions: string[];
    omissions: { member: string; reason: string }[];
    retention: Record<string, Retention>;
  };
}
interface Job {
  job_id: string;
  expires_at: string;
  digest: string;
  key_id: string;
}
interface FileChoice {
  id: string;
  name?: string | null;
  runtime_session_id: string;
  availability: string;
}
const base = '/retention/evidence';
const schema = 'preloop.audit.evidence/v1';

export async function digest(bytes: ArrayBuffer): Promise<string> {
  const hash = await crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(hash), (n) =>
    n.toString(16).padStart(2, '0')
  ).join('');
}

function decode(value: string): Uint8Array<ArrayBuffer> {
  return Uint8Array.from(atob(value), (c) => c.charCodeAt(0));
}

/** Read the server's bounded USTAR format. Never extract names to disk. */
export async function verifyEvidence(
  archive: ArrayBuffer,
  expected: string | null,
  job: Job,
  account: string,
  keys: SigningKey[]
): Promise<void> {
  const invalid = new Error('Invalid archive. Nothing was saved.');
  if (!expected || (await digest(archive)) !== expected) throw invalid;
  const stream = new Blob([archive])
    .stream()
    .pipeThrough(new DecompressionStream('gzip'));
  const bytes = new Uint8Array(await new Response(stream).arrayBuffer());
  const decoder = new TextDecoder();
  const members = new Map<string, ArrayBuffer>();
  let offset = 0;
  while (offset + 512 <= bytes.length && bytes[offset]) {
    const field = (start: number, length: number): string =>
      decoder
        .decode(bytes.subarray(offset + start, offset + start + length))
        .split('\0')[0];
    const name = field(0, 100),
      size = parseInt(field(124, 12), 8);
    if (
      members.has(name) ||
      !Number.isSafeInteger(size) ||
      size < 0 ||
      field(156, 1) !== '0' ||
      field(345, 155) ||
      offset + 512 + size > bytes.length
    )
      throw invalid;
    offset += 512;
    members.set(name, bytes.slice(offset, offset + size).buffer);
    offset += Math.ceil(size / 512) * 512;
  }
  if (bytes.subarray(offset).some((n) => n !== 0)) throw invalid;
  const raw = members.get('manifest.json'),
    signature = members.get('signature.json');
  if (!signature) throw Error('Unsigned archive. Nothing was saved.');
  if (!raw || (await digest(raw)) !== job.digest) throw invalid;
  const manifest = JSON.parse(decoder.decode(raw)),
    proof = JSON.parse(decoder.decode(signature));
  if (
    manifest.account_id !== account ||
    manifest.job_id !== job.job_id ||
    manifest.schema !== schema ||
    proof.payload_type !== schema ||
    proof.digest !== job.digest ||
    proof.key_id !== job.key_id
  )
    throw invalid;
  members.delete('manifest.json');
  members.delete('signature.json');
  for (const item of manifest.members) {
    const content = members.get(item.name);
    if (
      !content ||
      content.byteLength !== item.size_bytes ||
      (await digest(content)) !== item.sha256
    )
      throw invalid;
    members.delete(item.name);
  }
  const key = keys.find((k) => k.key_id === proof.key_id);
  if (!key || members.size) throw invalid;
  const trusted = await crypto.subtle.importKey(
    'raw',
    decode(key.public_key),
    'Ed25519',
    false,
    ['verify']
  );
  const signed = new TextEncoder().encode(
    ['preloop.signature/v1', schema, job.digest, proof.signed_at].join('\n')
  );
  if (
    !(await crypto.subtle.verify(
      'Ed25519',
      trusted,
      decode(proof.signature),
      signed
    ))
  )
    throw invalid;
}

export function localInput(instant: string): string {
  const time = new Date(instant);
  return new Date(time.getTime() - time.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 19);
}

@customElement('export-evidence')
export class ExportEvidence extends LitElement {
  @state() private active = false;
  @state() private review?: Review;
  @state() private error = '';
  @state() private busy = false;
  @state() private success = '';
  @state() private files = false;
  @state() private session = '';
  @state() private choices: FileChoice[] = [];
  @state() private fileId = '';
  @state() private period = false;
  @state() private start = '';
  @state() private end = '';
  @state() private full = false;
  @state() private fileCursor: string | null = null;
  private filters: Selection = {};
  private request?: AbortController;
  private job?: Job;
  private detach?: () => void;
  private get dialog(): HTMLDialogElement {
    return this.renderRoot.querySelector('dialog')!;
  }

  async open(
    filters: Selection,
    file?: FileChoice,
    session = ''
  ): Promise<void> {
    this.active = true;
    this.filters = { ...filters };
    this.period = false;
    this.full = false;
    this.success = '';
    this.fileCursor = null;
    this.session = file?.runtime_session_id || session;
    this.files = !!file;
    this.fileId = file?.id || '';
    this.choices = file ? [file] : [];
    this.start = String(filters.start);
    this.end = String(filters.end);
    this.detach?.();
    this.detach = currentConsoleSession()?.cache.onDispose(() => this.close());
    await this.updateComplete;
    if (!this.active || !this.isConnected) return;
    this.dialog.showModal();
    await this.preview();
  }

  private selection(): unknown {
    return {
      scope: this.period ? 'period' : 'matching',
      events: {
        ...(this.period ? {} : this.filters),
        start: this.start,
        end: this.end,
      },
      include_files: this.files,
      runtime_session_id: this.files && this.session ? this.session : null,
      file_ids: this.files && this.fileId ? [this.fileId] : [],
    };
  }

  private close(): void {
    this.active = false;
    this.request?.abort();
    this.detach?.();
    this.filters = {};
    this.review = undefined;
    this.session = '';
    this.choices = [];
    this.fileId = '';
    this.error = '';
    this.success = '';
    this.busy = false;
    if (this.job) {
      void fetchWithAuth(REST_API_PREFIX + base + '/jobs/' + this.job.job_id, {
        method: 'DELETE',
      }).catch(() => undefined);
      this.job = undefined;
    }
    this.renderRoot.querySelector('dialog')?.close();
  }
  disconnectedCallback(): void {
    this.close();
    super.disconnectedCallback();
  }

  private async preview(): Promise<void> {
    this.request?.abort();
    const request = (this.request = new AbortController());
    this.review = undefined;
    this.error = '';
    this.busy = false;
    if (
      !this.start ||
      !this.end ||
      Date.parse(this.start) >= Date.parse(this.end)
    ) {
      this.error = 'Choose an end after start.';
      return;
    }
    if (
      this.period &&
      Date.parse(this.end) - Date.parse(this.start) > 366 * 86400000
    ) {
      this.error = 'Choose at most 366 days.';
      return;
    }
    if (this.files && !this.period && !this.fileId) {
      this.error = 'Select a session and a file.';
      return;
    }
    try {
      const review = await recordRead<Review>(
        base + '/preview',
        request.signal,
        this.selection()
      );
      if (!request.signal.aborted) {
        this.review = review;
        this.full = review.full_period;
      }
    } catch (e) {
      if (!request.signal.aborted) this.fail(e);
    }
  }
  private fail(e: unknown): void {
    const status = (e as { status: number }).status;
    this.error =
      status === 413
        ? 'Choose a smaller period or remove files.'
        : status === 403
          ? 'You cannot download this selection.'
          : e instanceof Error
            ? e.message
            : 'Could not load Export evidence.';
    this.review = undefined;
  }

  private async loadFiles(cursor?: string): Promise<void> {
    this.fileCursor = null;
    this.fileId = '';
    this.choices = [];
    this.review = undefined;
    this.request?.abort();
    if (!this.session) {
      await this.preview();
      return;
    }
    const request = (this.request = new AbortController());
    try {
      const page = await recordRead<{
        items: FileChoice[];
        nextCursor: string | null;
      }>(
        '/artifacts/records/page?limit=50' +
          (cursor ? '&cursor=' + encodeURIComponent(cursor) : ''),
        request.signal,
        {
          runtime_session_id: this.session,
          start: this.start,
          end: this.end,
          availability: 'available',
        }
      );
      if (request.signal.aborted) return;
      this.choices = page.items;
      this.fileCursor = page.nextCursor;
      await this.preview();
    } catch (e) {
      if (!request.signal.aborted) this.fail(e);
    }
  }

  private async confirm(): Promise<void> {
    if (!this.review || this.busy) return;
    this.busy = true;
    const request = (this.request = new AbortController());
    const review = this.review;
    try {
      const job = await recordRead<Job>(base + '/jobs', request.signal, {
        selection: this.selection(),
        digest: review.digest,
      });
      if (request.signal.aborted) return;
      this.job = job;
      const response = await fetchWithAuth(
        REST_API_PREFIX + base + '/jobs/' + job.job_id + '/download',
        { method: 'POST', signal: request.signal }
      );
      if (!response.ok)
        throw Object.assign(
          Error(
            response.status === 410
              ? 'This download expired.'
              : 'Review the change again.'
          ),
          { status: response.status }
        );
      this.job = undefined;
      const bytes = await response.arrayBuffer();
      await verifyEvidence(
        bytes,
        response.headers.get('X-Preloop-Archive-Sha256'),
        job,
        review.manifest.account_id,
        (await listSigningKeys()).keys
      );
      if (request.signal.aborted) return;
      downloadBlob(
        new Blob([bytes], { type: 'application/gzip' }),
        'evidence.tar.gz'
      );
      this.success =
        'Verified archive and signature. The single-use download is closed.';
      currentConsoleSession()?.cache.invalidate(
        'audit.events',
        'audit.events.count',
        'home'
      );
    } catch (e) {
      if (!request.signal.aborted) this.fail(e);
    } finally {
      if (!request.signal.aborted) this.busy = false;
    }
  }
  private switchScope(period: boolean): void {
    this.period = period;
    this.fileCursor = null;
    this.files = false;
    this.fileId = '';
    this.choices = [];
    this.start = String(this.filters.start);
    this.end = String(this.filters.end);
    if (period) {
      this.start = this.start.slice(0, 10) + 'T00:00:00Z';
      this.end = new Date(
        Math.ceil(Date.parse(this.end) / 86400000) * 86400000
      ).toISOString();
    }
    void this.preview();
  }

  private time(which: 'start' | 'end'): unknown {
    const instant = this[which];
    return html`<label
      >${which === 'start' ? 'Start, inclusive' : 'End, exclusive'}<input
        type=${this.period ? 'date' : 'datetime-local'}
        step="1"
        .value=${!instant ? '' : this.period ? instant.slice(0, 10) : localInput(instant)}
        @change=${(e: Event) => {
          const value = (e.target as HTMLInputElement).value;
          this[which] = value
            ? new Date(value + (this.period ? 'T00:00:00Z' : '')).toISOString()
            : '';
          void this.preview();
        }}
    /></label>`;
  }

  render(): unknown {
    if (!this.active) return nothing;
    const m = this.review?.manifest;
    const empty = m && !Object.values(m.counts).some(Boolean);
    return html`<dialog
      class="records-page"
      data-console-panel
      aria-labelledby="heading"
      @cancel=${this.close}
    >
      <header>
        <h2 id="heading">Export evidence</h2>
        <button aria-label="Close" @click=${this.close}>
          <sl-icon name="x-lg"></sl-icon>
        </button>
      </header>
      <main>
        ${
          this.success
            ? html`<p role="status">${this.success}</p>`
            : html`<fieldset ?disabled=${this.busy}>
                <p>Download only the listed evidence to this device.</p>
                <div class="record-fields">
                  <label
                    >Scope<select
                      .value=${this.period ? 'period' : 'matching'}
                      @change=${(e: Event) => this.switchScope((e.target as HTMLSelectElement).value === 'period')}
                    >
                      <option value="matching">Matching events only</option>
                      ${this.full ? html`<option value="period">Full period</option>` : nothing}
                    </select></label
                  >
                  <label
                    >Time zone<strong
                      >${this.period ? 'UTC' : Intl.DateTimeFormat().resolvedOptions().timeZone}</strong
                    ></label
                  >
                  ${this.time('start')}${this.time('end')}
                </div>
                <div class="meta">${this.start} to ${this.end} · UTC</div>
                ${
                  this.period
                    ? html`<p>
                        All events, decisions, receipts and holds for these UTC
                        dates. A session limits files only.
                      </p>`
                    : html`<div class="meta">
                        ${Object.entries(this.filters)
                          .filter(
                            ([k, v]) =>
                              !['start', 'end', 'order'].includes(k) && !!v
                          )
                          .map(([k, v]) => k.replace(/_/g, ' ') + ' · ' + v)
                          .join(' · ')}
                      </div>`
                }
                ${
                  m && !empty
                    ? html`<section>
                        <strong
                          >${Object.entries(m.counts)
                            .map(([key, n]) => n + ' ' + key)
                            .join(' · ')}</strong
                        >
                        <details>
                          <summary>Account and matching records</summary>
                          ${this.review?.sample?.map((row) => html`<p>${[row.agent || row.actor, row.action.replace(/[_.]/g, ' '), row.resource_id, row.decision, row.decider].filter(Boolean).join(' · ')}<br /><span class="meta">${row.id}</span></p>`)}
                          <div>Account · ${m.account_id}</div>
                          <div>Redactions</div>
                          ${m.redactions.join(' · ')}
                        </details>
                        ${Object.entries(m.retention).map(([name, value]) => html`<div>${name} · ${value.days < 0 ? 'No scheduled removal' : daysInWords(value.days)}${value.eligible_at ? ' · ' + removableFrom(value.eligible_at) : ''}${value.held ? ' · ' + value.held + ' held' : ''}${!value.purge_enabled || value.dry_run ? ' · No scheduled removal' : ''}</div>`)}
                        ${m.omissions.map((item) => html`<div class="meta">${item.member} · ${item.reason}</div>`)}
                      </section>`
                    : empty
                      ? html`<p>
                          No visible records match this period. Change dates.
                        </p>`
                      : nothing
                }
                <label class="check"
                  ><input
                    type="checkbox"
                    .checked=${this.files}
                    @change=${(e: Event) => {
                      this.files = (e.target as HTMLInputElement).checked;
                      if (this.files && this.session && !this.fileId)
                        void this.loadFiles();
                      else void this.preview();
                    }}
                  />Include session files</label
                >
                ${
                  this.files
                    ? html`<div class="record-fields">
                        <label
                          >Session ID<input
                            .value=${this.session}
                            @change=${(e: Event) => {
                              this.session = (
                                e.target as HTMLInputElement
                              ).value;
                              void this.loadFiles();
                            }}
                        /></label>
                        <label
                          >File<select
                            @change=${(e: Event) => {
                              this.fileId = (
                                e.target as HTMLSelectElement
                              ).value;
                              void this.preview();
                            }}
                          >
                            <option value="">
                              ${this.period ? 'All visible files' : 'Choose a file'}
                            </option>
                            ${this.choices.map((f) => html`<option value=${f.id} ?selected=${this.fileId === f.id}>${f.name || f.id}</option>`)}
                          </select></label
                        >
                        ${this.fileCursor ? html`<button @click=${() => this.loadFiles(this.fileCursor!)}>Next files</button>` : nothing}
                        ${this.session ? html`<button @click=${() => this.loadFiles()}>First files</button>` : nothing}
                      </div>`
                    : nothing
                }
                <p>
                  Downloads stay on your device until you delete them. Exporting
                  leaves source retention unchanged.
                </p>
                <div class="meta">
                  Signed archive · SHA-256 manifest ·
                  ${this.review ? this.review.download_seconds / 60 + ' min to download' : 'Single use'}
                </div>
              </fieldset>`
        }
        ${this.error ? html`<p role="alert">${this.error} <button @click=${this.preview}>Retry</button></p>` : !m ? html`<p role="status">Checking selection…</p>` : nothing}
      </main>
      <footer>
        ${this.success ? html`<button @click=${this.close}>Close</button>` : html`<button @click=${this.close}>Cancel</button><sl-button size="small" variant="primary" ?disabled=${!m || empty || this.busy} @click=${this.confirm}>${this.busy ? 'Verifying…' : 'Export evidence'}</sl-button>`}
      </footer>
    </dialog>`;
  }

  static styles = [
    unsafeCSS(consoleStyles),
    recordStyles,
    consolePanelMotion,
    consoleDialogMotion,
    css`
      dialog {
        color: inherit;
        background: var(--console-surface-raised);
        border: none;
        box-shadow: var(--sl-shadow-large);
        width: min(37rem, 95vw);
        max-height: 90dvh;
        padding: 0;
        border-radius: var(--sl-border-radius-large);
      }
      dialog[open] {
        display: flex;
        flex-direction: column;
      }
      dialog::backdrop {
        background: var(--sl-overlay-background-color);
      }
      main {
        overflow: auto;
        padding: var(--sl-spacing-medium) var(--sl-spacing-large);
      }
      fieldset {
        margin: 0;
        padding: 0;
        border: none;
        min-width: 0;
      }
      p {
        margin: 0 0 var(--sl-spacing-small);
      }
      header,
      footer {
        display: flex;
        align-items: center;
        justify-content: space-between;
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        border-bottom: 1px solid var(--console-hairline);
      }
      footer {
        justify-content: flex-end;
        gap: var(--sl-spacing-x-small);
        border-top: 1px solid var(--console-hairline);
      }
      section {
        padding-block: var(--sl-spacing-small);
        border-top: 1px solid var(--console-hairline);
        margin-top: var(--sl-spacing-medium);
      }
      .records-page .check {
        display: flex;
        align-items: center;
        min-height: 44px;
        gap: var(--sl-spacing-x-small);
        color: inherit;
        font-size: inherit;
      }
      .records-page .check input {
        width: var(--sl-spacing-medium);
        min-width: 0;
      }
      .records-page summary {
        border: none;
        padding: 0;
        color: var(--console-link-color);
      }
      label strong {
        display: block;
        line-height: var(--hit);
      }
      @media (min-width: 1200px) {
        dialog {
          left: var(--console-main-offset, 232px);
        }
      }
      @media (max-width: 767px) {
        dialog {
          inset: 0;
          width: 100%;
          height: 100dvh;
          max-height: none;
          max-width: none;
          border-radius: 0;
        }
        main {
          flex: 1;
          padding: var(--sl-spacing-medium);
        }
        footer {
          padding-bottom: max(
            env(safe-area-inset-bottom),
            var(--sl-spacing-medium)
          );
        }
        .record-fields {
          grid-template-columns: 1fr;
        }
        sl-button::part(base) {
          min-height: 44px;
        }
      }
      @media (prefers-reduced-motion: no-preference) {
        dialog[open] {
          animation: enter var(--console-panel-duration) ease-out;
        }
        @keyframes enter {
          from {
            opacity: 0;
            transform: translateY(8px);
          }
        }
      }
    `,
  ];
}
