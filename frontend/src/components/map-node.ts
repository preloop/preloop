import { withoutGeneratedHandle } from '../utils/approval-identity';
/**
 * Node details: the drawer shared by the graph and its table. Title is the
 * resource name, then one state sentence, scoped facts, labelled neighbours
 * and recent cases. A gate shows the full held request before Open case.
 * Open page is the one primary. Focus stays inside; Escape or Close returns
 * focus to the originating node or row (the host restores it).
 */
import { visibleLine, visibleText } from '../utils/visible-text';
import { consoleDialogMotion } from '../console-transition';
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';
import {
  EVIDENCE_WORDS,
  fetchNode,
  KIND_TITLES,
  connectionWords,
  mapName,
  MapReadError,
  SIGN_IN_WORDS,
  type MapEdge,
  type MapKind,
  type MapNode,
  type MapNodeDetails,
  type MapWindow,
} from '../console-map-api';
import consoleStyles from '../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../styles/reduced-motion';

/** Plain text for one argument value; nothing is interpreted as markup. */
export function argumentText(value: unknown): string {
  if (value === null || value === undefined) return 'None';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean')
    return String(value);
  return JSON.stringify(value);
}

/** The relation words for a neighbour: relationship, sign-in and evidence. */
export function relationWords(edge: MapEdge | undefined): string {
  if (!edge) return 'Cannot tell yet';
  const parts = [edge.relationship];
  if (edge.sign_in !== 'unknown') parts.push(SIGN_IN_WORDS[edge.sign_in]);
  parts.push(EVIDENCE_WORDS[edge.evidence]);
  return parts.join(' · ');
}

type Load = 'loading' | 'ready' | 'error' | 'gone';

@customElement('map-node')
export class MapNodeDrawer extends LitElement {
  /** Selected node id; empty closes the drawer. */
  @property() node = '';
  /** Known projection from the map, painted before the read returns. */
  @property({ attribute: false }) known?: MapNode;
  @property() scope = '';
  @property() window: MapWindow = '30d';
  @state() private details?: MapNodeDetails;
  @state() private load: Load = 'loading';
  @state() private kind: MapKind | '' = '';
  @state() private extra: MapNode[] = [];
  @state() private extraRelations: MapEdge[] = [];
  @state() private cursor: string | null = null;
  @query('.sheet') private sheet?: HTMLElement;
  private abort?: AbortController;

  static styles = [
    unsafeCSS(consoleStyles),
    reducedMotionStyles,
    consoleDialogMotion,
    css`
      dialog {
        position: fixed;
        inset: 0;
        margin: 0;
        padding: 0;
        border: 0;
        width: 100%;
        height: 100%;
        max-width: none;
        max-height: none;
        background: transparent;
        color: inherit;
      }
      dialog::backdrop {
        background: rgb(0 0 0 / 0.45);
      }
      .sheet {
        position: absolute;
        top: 0;
        right: 0;
        bottom: 0;
        width: min(410px, 100vw);
        display: flex;
        flex-direction: column;
        background: var(--console-surface-raised, var(--console-surface));
        border-left: 1px solid var(--console-hairline);
        animation: slide var(--console-motion-duration)
          var(--console-motion-easing);
      }
      @keyframes slide {
        from {
          transform: translateX(24px);
          opacity: 0;
        }
      }
      @media (prefers-reduced-motion: reduce) {
        .sheet {
          animation: none;
        }
      }
      @media (max-width: 767px) {
        .sheet {
          width: 100vw;
          border-left: 0;
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        .sheet :is(.close, select, .link) {
          min-width: 44px;
          min-height: 44px;
        }
      }
      header {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-medium) var(--sl-spacing-large);
        border-bottom: 1px solid var(--console-hairline);
      }
      h2 {
        flex: 1;
        margin: 0;
        max-height: 25dvh;
        overflow: auto;
        font-size: var(--console-text-body, 1rem);
        font-weight: 600;
        overflow-wrap: anywhere;
      }
      h2:focus {
        outline: none;
      }
      .close {
        min-width: 32px;
        min-height: 32px;
        display: inline-grid;
        place-items: center;
        background: none;
        border: 1px solid transparent;
        border-radius: 4px;
        color: inherit;
        cursor: pointer;
      }
      .body {
        flex: 1;
        overflow: auto;
        overflow-wrap: anywhere;
        overscroll-behavior: contain;
        padding: var(--sl-spacing-medium) var(--sl-spacing-large);
      }
      .chip {
        display: inline-block;
        padding: 1px 8px;
        border-radius: 999px;
        background: var(--sl-color-neutral-200);
        font-size: var(--console-text-meta);
        margin-right: var(--sl-spacing-x-small);
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        overflow-wrap: anywhere;
      }
      .sentence {
        margin: var(--sl-spacing-small) 0 var(--sl-spacing-medium);
      }
      dl {
        margin: 0 0 var(--sl-spacing-medium);
      }
      dt {
        margin-top: var(--sl-spacing-small);
      }
      dd {
        margin: 2px 0 0;
        padding-bottom: var(--sl-spacing-x-small);
        border-bottom: 1px solid var(--console-hairline);
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        overflow-wrap: anywhere;
      }
      dd .line {
        display: block;
      }
      h3 {
        margin: var(--sl-spacing-medium) 0 var(--sl-spacing-x-small);
        font-size: var(--console-text-body, 1rem);
        font-weight: 600;
      }
      .neighbours {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      .neighbours button {
        display: block;
        width: 100%;
        text-align: left;
        min-height: 44px;
        padding: var(--sl-spacing-x-small) 0;
        background: none;
        border: 0;
        border-radius: 4px;
        color: inherit;
        font: inherit;
        cursor: pointer;
        overflow-wrap: anywhere;
      }
      .neighbours button:hover {
        background: var(--sl-color-neutral-50);
      }
      select {
        font: inherit;
        color: inherit;
        background: var(--console-surface);
        border: 1px solid var(--console-hairline);
        border-radius: 4px;
        padding: 2px 6px;
      }
      a {
        color: var(--console-link-color);
      }
      .link {
        background: none;
        border: 0;
        padding: 0;
        font: inherit;
        color: var(--console-link-color);
        cursor: pointer;
      }
      .slot {
        display: block;
        height: 0.9em;
        margin: var(--sl-spacing-small) 0;
        background: var(--sl-color-neutral-100);
        border-radius: var(--sl-border-radius-medium);
      }
      footer {
        display: flex;
        justify-content: flex-end;
        padding: var(--sl-spacing-small) var(--sl-spacing-large);
        border-top: 1px solid var(--console-hairline);
      }
      .primary {
        display: inline-flex;
        align-items: center;
        min-height: 36px;
        padding: 0 14px;
        border-radius: 4px;
        background: var(--sl-color-primary-600);
        color: var(--sl-color-neutral-0);
        text-decoration: none;
        font-weight: 600;
      }
      @media (max-width: 767px) {
        footer .primary {
          flex: 1;
          justify-content: center;
          min-height: 44px;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.addEventListener('keydown', this.onKey);
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.removeEventListener('keydown', this.onKey);
    this.abort?.abort();
  }

  protected willUpdate(changed: Map<string, unknown>): void {
    if (changed.has('node') || changed.has('scope') || changed.has('window')) {
      this.kind = '';
      this.extra = [];
      this.extraRelations = [];
      this.details = undefined;
      this.load = 'loading';
    }
  }

  protected updated(changed: Map<string, unknown>): void {
    if (
      this.node &&
      (changed.has('node') || changed.has('scope') || changed.has('window'))
    ) {
      const dialog = this.renderRoot.querySelector('dialog');
      if (this.isConnected && dialog && !dialog.open) dialog.showModal();
      void this.read();
      void this.updateComplete.then(() =>
        this.renderRoot.querySelector<HTMLElement>('h2')?.focus()
      );
    }
  }

  /** Read details on open; permission-sensitive facts are never cached. */
  async read(cursor?: string): Promise<void> {
    this.abort?.abort();
    const abort = (this.abort = new AbortController());
    if (!cursor) {
      this.load = 'loading';
      this.details = undefined;
      this.extra = [];
      this.extraRelations = [];
    }
    try {
      const details = await fetchNode(
        this.node,
        this.scope,
        { kind: this.kind, cursor, window: this.window },
        abort.signal
      );
      if (abort.signal.aborted) return;
      if (cursor) {
        if (details.revision !== this.details?.revision) return this.read();
        this.extra = [...this.extra, ...details.neighbours];
        this.extraRelations = [...this.extraRelations, ...details.relations];
      } else this.details = details;
      this.cursor = details.next_cursor;
      this.load = 'ready';
    } catch (error) {
      if (abort.signal.aborted) return;
      this.load =
        error instanceof MapReadError && [401, 403, 404].includes(error.status)
          ? 'gone'
          : 'error';
    }
  }

  private onKey = (event: KeyboardEvent): void => {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      this.close();
      return;
    }
    if (event.key !== 'Tab' || !this.sheet) return;
    const focusable = [
      ...this.renderRoot.querySelectorAll<HTMLElement>(
        'h2, button, a[href], select'
      ),
    ].filter((el) => !el.hasAttribute('disabled'));
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    const active = (this.renderRoot as ShadowRoot).activeElement ?? null;
    if (event.shiftKey && (active === first || active === null)) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && active === last) {
      event.preventDefault();
      first.focus();
    }
  };

  close(): void {
    this.abort?.abort();
    this.dispatchEvent(
      new CustomEvent('node-close', { bubbles: true, composed: true })
    );
  }

  private select(id: string): void {
    this.dispatchEvent(
      new CustomEvent<string>('node-select', {
        detail: id,
        bubbles: true,
        composed: true,
      })
    );
  }

  private sentence(node: MapNode): string {
    if (node.kind === 'expected')
      return 'This device is expected but has not reported.';
    if (node.kind === 'discovered')
      return 'Discovered on a device and not yet governed.';
    if (node.state === 'Held') return 'A call is waiting at this rule.';
    return connectionWords(node);
  }

  /** One line per argument, complete and wrapped, never truncated. */
  private renderArguments(args: Record<string, unknown>): unknown {
    const entries = Object.entries(withoutGeneratedHandle(args));
    if (!entries.length) return 'None';
    return entries.map(
      ([key, value]) =>
        html`<span class="line"
          >${visibleText(`${key}: ${argumentText(value)}`)}</span
        >`
    );
  }

  private renderHeld(details: MapNodeDetails): unknown {
    return details.held.map(
      (held) =>
        html`<dl aria-label="Held request">
          <dt>Asked by</dt>
          <dd>${visibleLine(held.asked_by)}</dd>
          <dt>Tool</dt>
          <dd>
            ${visibleLine(`${held.tool}${held.server ? ` · ${held.server}` : ''}`)}
          </dd>
          <dt>Arguments</dt>
          <dd>${this.renderArguments(held.arguments)}</dd>
          <dt>Rule</dt>
          <dd>
            <span class="line">${held.rule ?? 'Cannot tell yet'}</span>${
              held.compared
                ? html`<span class="line"
                    >${visibleText(argumentText(held.compared))}</span
                  >`
                : nothing
            }
          </dd>
          ${
            held.deadline
              ? html`<dt>Decide by</dt>
                  <dd>${new Date(held.deadline).toLocaleString()}</dd>`
              : nothing
          }
          <dd><a href=${held.href}>Open case</a></dd>
        </dl>`
    );
  }

  private renderNeighbours(details: MapNodeDetails): unknown {
    const neighbours = [...details.neighbours, ...this.extra];
    const relations = [...details.relations, ...this.extraRelations];
    const relation = (id: string): MapEdge | undefined =>
      relations.find(
        (edge) =>
          (edge.source === id && edge.target === details.node.id) ||
          (edge.target === id && edge.source === details.node.id)
      );
    const kinds = [...new Set(neighbours.map((n) => n.kind))];
    return html`<h3>Neighbours · ${details.neighbour_count}</h3>
      ${
        kinds.length > 1 || this.kind
          ? html`<label class="meta"
              >Kind
              <select
                @change=${(e: Event) => {
                  this.kind = (e.target as HTMLSelectElement).value as MapKind;
                  this.extra = [];
                  void this.read();
                }}
              >
                <option value="" ?selected=${!this.kind}>All</option>
                ${kinds.map(
                  (k) =>
                    html`<option value=${k} ?selected=${this.kind === k}>
                      ${KIND_TITLES[k]}
                    </option>`
                )}
              </select></label
            >`
          : nothing
      }
      ${
        neighbours.length
          ? html`<ul class="neighbours">
              ${neighbours.map(
                (n) =>
                  html`<li>
                    <button
                      type="button"
                      @click=${() => this.select(n.id)}
                      aria-label="${mapName(n)}, ${relationWords(relation(n.id))}"
                    >
                      ${mapName(n)}
                      <div class="meta">
                        ${relationWords(relation(n.id))} · ${n.state}
                      </div>
                    </button>
                  </li>`
              )}
            </ul>`
          : html`<p class="meta">
              ${
                this.kind
                  ? 'No links for this kind.'
                  : 'No links observed in this period.'
              }
            </p>`
      }
      ${
        this.cursor
          ? html`<button
              class="link"
              type="button"
              @click=${() => void this.read(this.cursor ?? undefined)}
            >
              Show more neighbours
            </button>`
          : nothing
      }`;
  }

  private renderBody(): unknown {
    const node = this.details?.node ?? this.known;
    if (this.load === 'gone')
      return html`<p role="status">
        Access changed or this was removed.
        <button class="link" type="button" @click=${() => this.close()}>
          Clear selection
        </button>
      </p>`;
    if (this.load === 'error')
      return html`<p role="alert">
        Could not read this node.
        <button class="link" type="button" @click=${() => void this.read()}>
          Retry
        </button>
      </p>`;
    const details = this.details;
    return html`${
      node
        ? html`<div>
              <span class="chip">${node.state}</span
              ><span class="meta">${KIND_TITLES[node.kind]}</span>
            </div>
            <p class="sentence">${this.sentence(node)}</p>
            ${
              node.sign_in === 'unknown'
                ? html`<p class="meta">Unverified sign-in. Cannot tell yet.</p>`
                : nothing
            }`
        : nothing
    }
    ${
      details
        ? html`${this.renderHeld(details)} ${this.renderNeighbours(details)}
          ${
            details.cases.length
              ? html`<h3>Recent cases</h3>
                  ${details.cases.map(
                    (c) => html`<p><a href=${c.href}>${c.title}</a></p>`
                  )}`
              : nothing
          }`
        : html`<div aria-busy="true" aria-label="Loading details">
            <span class="slot"></span><span class="slot"></span
            ><span class="slot"></span>
          </div>`
    }`;
  }

  render(): unknown {
    if (!this.node) return nothing;
    const node =
      this.load === 'gone' ? undefined : (this.details?.node ?? this.known);
    const href = node?.href;
    return html`<dialog
      aria-labelledby="title"
      @cancel=${(event: Event) => {
        event.preventDefault();
        this.close();
      }}
      @click=${(event: Event) => {
        if (event.target === event.currentTarget) this.close();
      }}
    >
      <section class="sheet">
        <header>
          <h2 id="title" tabindex="-1" autofocus>
            ${node ? mapName(node) : 'Node details'}
          </h2>
          <button
            class="close"
            type="button"
            aria-label="Close"
            @click=${() => this.close()}
          >
            <sl-icon name="x-lg" aria-hidden="true"></sl-icon>
          </button>
        </header>
        <div class="body">${this.renderBody()}</div>
        ${
          href && this.load !== 'gone'
            ? html`<footer>
                <a class="primary" href=${href}>Open page</a>
              </footer>`
            : nothing
        }
      </section>
    </dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'map-node': MapNodeDrawer;
  }
}
