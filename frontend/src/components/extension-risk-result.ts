import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import type { InboxRow } from '../console-inbox-item';
import {
  getRiskResult,
  type RiskEntry,
  type RiskFinding,
  type RiskResult,
} from '../extension-risk-api';
import consoleStyles from '../styles/console-styles.css?inline';
import { formatLocalDateTime } from '../utils/date';
import { checkOf, checkLine } from '../utils/extension-risk';
import { evidenceOf } from '../utils/extension-step';
import { visibleText } from '../utils/visible-text';
import { skeletonStroke } from './console-route-skeleton';
import { WITHHELD_FILE_TEXT } from './extension-content';

/** Findings on show before the rest is asked for. */
const SHOWN = 5;

/** Why a part was not checked. The server names the reason, not the words. */
const REASONS: Record<string, string> = {
  ...WITHHELD_FILE_TEXT,
  withheld: 'The device sent no text.',
  unverified: 'The stored text could not be matched with this exact version.',
  too_long: 'Too long to check.',
  missing: 'Its text is not stored.',
};

/**
 * What the risk check found in one version: a sentence, the quoted lines and
 * what it could not read.
 *
 * The quotes come from the extension and are shown as plain text with every
 * hidden character written out. Each load is an audited read, so it happens
 * only in an open row.
 */
@customElement('extension-risk-result')
export class ExtensionRiskResult extends LitElement {
  @property({ attribute: false }) row?: InboxRow;
  @property({ attribute: false }) entry?: RiskEntry;
  private get evidence() {
    return this.entry ?? (this.row && evidenceOf(this.row));
  }
  private get check() {
    return this.entry?.check ?? (this.row && checkOf(this.row));
  }
  /** Reads one result. Tests replace it. */
  @property({ attribute: false }) loader = getRiskResult;
  @state() private result?: RiskResult;
  @state() private failed = false;
  @state() private all = false;
  private shown = '';
  private token = 0;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        min-width: 0;
        overflow-wrap: anywhere;
      }
      p {
        margin: 0 0 var(--sl-spacing-x-small);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .sentence {
        font-size: var(--console-text-body);
        color: var(--sl-color-neutral-900);
      }
      ul {
        list-style: none;
        margin: 0 0 var(--sl-spacing-x-small);
        padding: 0;
      }
      li {
        border-top: 1px solid var(--console-hairline);
        padding-block: var(--sl-spacing-x-small);
        font-size: var(--console-text-meta);
      }
      li small {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      pre {
        margin: var(--sl-spacing-2x-small) 0 0;
        font-family: var(--sl-font-mono);
        font-size: var(--console-text-meta);
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
      button {
        font: inherit;
        font-size: var(--console-text-meta);
        background: none;
        border: 0;
        padding: 0;
        color: var(--console-link-color);
        cursor: pointer;
      }
      button:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }
      @media (max-width: 767px), (pointer: coarse) {
        button {
          min-height: 44px;
        }
      }
    `,
  ];

  protected willUpdate(): void {
    const e = this.evidence;
    const check = this.check;
    const key = [
      e?.extension_kind,
      e?.content_hash,
      e?.baseline_hash,
      check?.status,
      check?.checked_at,
    ].join();
    if (key === this.shown) return;
    this.shown = key;
    void this.load();
  }

  private async load(): Promise<void> {
    const token = ++this.token;
    this.result = undefined;
    this.failed = false;
    this.all = false;
    const e = this.evidence;
    if (!e?.content_hash || this.check?.status !== 'done') return;
    try {
      const result = await this.loader(
        e.extension_kind,
        e.content_hash!,
        e.baseline_hash
      );
      if (token === this.token) this.result = result;
    } catch {
      if (token === this.token) this.failed = true;
    }
  }

  private finding(one: RiskFinding): unknown {
    return html`<li>
      It ${one.label}${one.why ? `: ${visibleText(one.why)}` : ''}
      <small
        >· ${visibleText(one.file)}, line
        ${one.line.toLocaleString()}${one.by === 'code' ? ' · found by a fixed rule, not the model' : ''}</small
      >
      <pre>${visibleText(one.quote)}</pre>
    </li>`;
  }

  /** What was not read, why, and what a person can do about it. */
  private gaps(result: RiskResult): unknown {
    const said = [
      ...result.unread.map(
        ({ name, reason }) =>
          `${name ? `${visibleText(name)}: ` : ''}${REASONS[reason] ?? REASONS.missing}`
      ),
      result.redacted && 'The device removed secrets from the text.',
    ].filter(Boolean);
    if (!said.length && result.coverage === 'full') return nothing;
    return html`<p data-gaps>
      Not checked: ${said.join(' ') || 'A part of its text.'} Look at that part
      where the extension comes from before you approve it.
    </p>`;
  }

  render(): unknown {
    const { result } = this;
    const line = checkLine(this.check);
    if (!line) return nothing;
    // The row above says the result. This says what is behind it.
    if (line.tone === 'open') return nothing;
    if (line.tone === 'own')
      return html`<p>
        ${line.text}. The whole command is one Preloop writes, so no model
        checks it.
      </p>`;
    if (this.check?.status === 'failed')
      return html`<p>
        ${line.text}. You can still read it below and decide yourself.
      </p>`;
    if (this.failed)
      return html`<p role="alert">
        Could not load what the check found.
        <button type="button" @click=${() => void this.load()}>Retry</button>
      </p>`;
    if (!result)
      return html`<div
        aria-busy="true"
        aria-label="Loading what the check found"
      >
        ${skeletonStroke()}
      </div>`;
    const findings = this.all
      ? result.findings
      : result.findings.slice(0, SHOWN);
    const left = result.findings.length - findings.length;
    return html`${result.summary ? html`<p class="sentence">${visibleText(result.summary)}</p>` : nothing}
      ${
        findings.length
          ? html`<ul>
              ${findings.map((one) => this.finding(one))}
            </ul>`
          : nothing
      }
      ${
        left
          ? html`<button type="button" @click=${() => (this.all = true)}>
              Show ${left.toLocaleString()} more
            </button>`
          : nothing
      }
      ${this.gaps(result)}
      ${
        result.baseline_missing
          ? html`<p>
              The version approved before is not stored, so the whole text was
              checked, not the difference.
            </p>`
          : nothing
      }
      <p>
        Checked by
        ${result.model_name ?? 'a model'}${result.checked_at ? ` on ${formatLocalDateTime(result.checked_at)}` : ''}.
        A model can miss a risk. You decide.
      </p>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'extension-risk-result': ExtensionRiskResult;
  }
}
