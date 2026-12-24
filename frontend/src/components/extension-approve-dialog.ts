import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/radio/radio.js';
import '@shoelace-style/shoelace/dist/components/radio-group/radio-group.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import { consoleDialogStyles } from '../styles/console-dialog';
import {
  getCurrentContents,
  type CurrentContent,
  type ExtensionContentScope,
  type ExtensionKey,
} from '../extension-inventory-api';
import { formatRelativeTime } from '../utils/date';
import {
  EXTENSION_MODE_HREF,
  changedContentConsequence,
  type ChangedContentMode,
} from '../compliance-settings';
import { loadExtensionMode } from '../extension-mode-api';

export interface ApproveDialogOptions {
  /** The extension's display name. */
  name: string;
  /** Hashes an Approve pins now; an empty list means none reported yet. */
  hashes: string[];
  /** The approval already holds pins, so offer to keep them. */
  hasPins?: boolean;
  /** Hide "Approve any version", for example on "Pin current content". */
  pinOnly?: boolean;
  title?: string;
  /** The extension's kind: Block compares changed content only for some. */
  kind?: string;
  /** Names the extension, so the list can say version and devices. */
  extension?: Pick<
    ExtensionKey,
    'agent_kind' | 'extension_kind' | 'extension_id'
  >;
}

export interface ApproveDialogResult {
  scope: ExtensionContentScope;
  note: string | null;
  keepExistingPins: boolean;
}

const short = (hash: string): string =>
  hash.replace(/^sha256:/, '').slice(0, 12);

/** "Version 1.4.0 · 3 devices · last reported 2 hours ago". */
export function contentFacts(content?: CurrentContent): string {
  if (!content) return '';
  const { versions, device_count: count, device } = content;
  return [
    versions.length ? `Version ${versions.join(', ')}` : 'No version reported',
    device
      ? `Device ${device}`
      : `${count} ${count === 1 ? 'device' : 'devices'}`,
    `last reported ${formatRelativeTime(content.last_seen_at)}`,
  ].join(' · ');
}

/**
 * Asks how to approve an extension: pin the content devices report now
 * (the default), or, for a trusted source, any version with an optional reason.
 */
@customElement('extension-approve-dialog')
export class ExtensionApproveDialog extends LitElement {
  @state() options: ApproveDialogOptions | null = null;
  @state() private isOpen = false;
  @state() scope: ExtensionContentScope = 'exact';
  @state() reason = '';
  @state() keep = false;
  /** The account's mode; undefined while it loads. */
  @state() mode: ChangedContentMode | undefined = undefined;
  @property({ attribute: false }) modeLoader = loadExtensionMode;
  @property({ attribute: false }) contentLoader = getCurrentContents;
  /** Known facts by hash. The hashes alone stay usable without them. */
  @state() private contents: ReadonlyMap<string, CurrentContent> = new Map();
  private resolver: ((result: ApproveDialogResult | null) => void) | null =
    null;

  static styles = [
    consoleDialogStyles,
    css`
      :host {
        display: contents;
      }
      ul {
        margin: var(--sl-spacing-x-small) 0;
        padding-left: var(--sl-spacing-large);
      }
      a {
        color: var(--console-link-color, var(--sl-color-primary-600));
      }
      code {
        font-size: var(--console-text-meta, 13px);
      }
      .meta {
        color: var(--console-meta-color, var(--sl-color-neutral-600));
        font-size: var(--console-text-meta, 13px);
      }
      sl-radio-group,
      sl-textarea,
      sl-checkbox {
        display: block;
        margin-top: var(--sl-spacing-small);
      }
    `,
  ];

  ask(options: ApproveDialogOptions): Promise<ApproveDialogResult | null> {
    this.settle(null);
    this.options = options;
    this.scope = 'exact';
    this.reason = '';
    this.keep = false;
    this.isOpen = true;
    this.mode = undefined;
    const loading = this.modeLoader().catch(() => null);
    void loading.then((mode) => {
      if (this.options === options) this.mode = mode;
    });
    this.contents = new Map();
    if (options.extension && options.hashes.length)
      void this.contentLoader(options.extension)
        .then((rows) => {
          if (this.options === options)
            this.contents = new Map(rows.map((row) => [row.content_hash, row]));
        })
        .catch(() => undefined);
    return new Promise((resolve) => {
      this.resolver = resolve;
    });
  }

  private settle(result: ApproveDialogResult | null): void {
    const resolver = this.resolver;
    this.resolver = null;
    resolver?.(result);
  }

  confirm(): void {
    this.isOpen = false;
    this.settle({
      scope: this.scope,
      note: this.scope === 'any' ? this.reason.trim() || null : null,
      keepExistingPins: this.scope === 'exact' && this.keep,
    });
  }

  cancel(): void {
    this.isOpen = false;
    this.settle(null);
  }

  private pinList() {
    const hashes = this.options?.hashes ?? [];
    if (!hashes.length)
      return html`<p class="meta">
          No device has reported this content yet. The first content any device
          reports is not approved.
        </p>
        ${this.consequence()}`;
    return html`<p>
        Pins
        ${hashes.length === 1 ? 'the content' : `${hashes.length} versions`}
        devices report now:
      </p>
      <ul class="hashes">
        ${hashes.map((hash) => {
          const facts = contentFacts(this.contents.get(hash));
          return html`<li>
            ${facts ? html`${facts}<br />` : nothing}<code
              class="meta"
              title=${hash}
              >${short(hash)}</code
            >
          </li>`;
        })}
      </ul>
      ${hashes.length > 1 ? html`<p class="meta">All of them are pinned. To pin only one, open the extension and approve that content there.</p>` : nothing}
      ${this.consequence()}`;
  }

  /** What a changed version does under the account's mode, and where to set it. */
  private consequence() {
    if (this.mode === undefined) return nothing;
    return html`<p class="meta consequence" data-testid="changed-consequence">
      ${changedContentConsequence(
        this.mode,
        this.options?.kind ? [this.options.kind] : []
      )}
      <a href=${EXTENSION_MODE_HREF} @click=${() => this.cancel()}
        >Change setting</a
      >
    </p>`;
  }

  render() {
    const options = this.options;
    if (!options) return nothing;
    return html`<sl-dialog
      label=${options.title ?? `Approve ${options.name}`}
      ?open=${this.isOpen}
      @sl-after-hide=${(event: Event) => {
        if (event.target !== event.currentTarget) return;
        if (this.isOpen) {
          this.isOpen = false;
          this.settle(null);
        }
      }}
    >
      ${
        options.pinOnly
          ? this.pinList()
          : html`<sl-radio-group
              label="What to approve"
              .value=${this.scope}
              @sl-change=${(event: Event) => {
                this.scope = (event.target as HTMLInputElement)
                  .value as ExtensionContentScope;
              }}
            >
              <sl-radio value="exact">Approve this content</sl-radio>
              <sl-radio value="any">Approve any version</sl-radio>
            </sl-radio-group>`
      }
      ${options.pinOnly ? nothing : this.scope === 'exact' ? this.pinList() : nothing}
      ${
        this.scope === 'exact' && options.hasPins
          ? html`<sl-checkbox
              class="keep"
              .checked=${this.keep}
              @sl-change=${(event: Event) => {
                this.keep = (event.target as HTMLInputElement).checked;
              }}
              >Keep previously approved versions too</sl-checkbox
            >`
          : nothing
      }
      ${
        this.scope === 'any'
          ? html`<p class="meta">
                For a trusted source: any content under this name runs,
                including changes nobody reviewed.
              </p>
              <sl-textarea
                class="reason"
                label="Reason (optional)"
                maxlength="512"
                rows="2"
                .value=${this.reason}
                @sl-input=${(event: Event) => {
                  this.reason = (event.target as HTMLTextAreaElement).value;
                }}
              ></sl-textarea>`
          : nothing
      }
      <sl-button slot="footer" @click=${() => this.cancel()}>Cancel</sl-button>
      <sl-button
        slot="footer"
        variant="primary"
        data-testid="approve-dialog-confirm"
        @click=${() => this.confirm()}
        >${this.scope === 'any' ? 'Approve any version' : 'Approve'}</sl-button
      >
    </sl-dialog>`;
  }
}

let singleton: ExtensionApproveDialog | null = null;

/** Ask how to approve; resolves null when cancelled. */
export function approveDialog(
  options: ApproveDialogOptions
): Promise<ApproveDialogResult | null> {
  if (!singleton?.isConnected) {
    singleton = document.createElement(
      'extension-approve-dialog'
    ) as ExtensionApproveDialog;
    document.body.append(singleton);
  }
  return singleton.ask(options);
}

declare global {
  interface HTMLElementTagNameMap {
    'extension-approve-dialog': ExtensionApproveDialog;
  }
}
