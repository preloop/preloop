/**
 * The verdict on a goal: whether Preloop serves it, and what comes next.
 *
 * Every word is the server's. It checked the agent's evidence, recorded the
 * searches itself and chose the offers from a fixed table. The console turns
 * a destination id into a route and an issue number into a link, and drops
 * the whole card when any part is not one it knows.
 */
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { loadDocsIndex, DOCS_SITE } from '../console-docs-search';
import {
  destinationFor,
  type Destination,
} from '../services/console-destinations';
import {
  checkChosen,
  checkFields,
  withChosen,
  type AgentSuggestion,
} from './agent-suggestion';
import '@shoelace-style/shoelace/dist/components/button/button.js';

export interface VerdictAction {
  destination: Destination;
  label: string;
  fields: Record<string, string>;
  /** Ids of the objects the fields name. */
  chosen: Record<string, string>;
}

export interface AgentVerdict {
  id: string;
  served: 'fully' | 'partly' | 'not_found';
  scope: 'in' | 'edge' | 'out';
  headline: string;
  sentences: string[];
  checked: { query: string; sources: string[]; found: number }[];
  pages: VerdictAction[];
  actions: VerdictAction[];
  issues: { number: number; title: string }[];
  canPropose: boolean;
  /** Something is missing and no list of public issues is loaded here. */
  openTracker: boolean;
}

const TRACKER = 'https://github.com/preloop/preloop/issues';

const SOURCES: Readonly<Record<string, string>> = {
  capabilities: 'what Preloop does',
  documentation: 'the documentation',
  operations: 'what the console and API can do',
};

function words(value: unknown, max: number): string | null {
  return typeof value === 'string' && value.trim() && value.length <= max
    ? value.trim()
    : null;
}

function list<T>(
  raw: unknown,
  max: number,
  check: (item: Record<string, unknown>) => T | null
): T[] | null {
  if (!Array.isArray(raw) || raw.length > max) return null;
  const result = raw.map((item) =>
    item && typeof item === 'object'
      ? check(item as Record<string, unknown>)
      : null
  );
  return result.every((item) => item !== null) ? (result as T[]) : null;
}

function action(item: Record<string, unknown>): VerdictAction | null {
  const spec = destinationFor(item.destination);
  const label = words(item.label, 300);
  const fields = spec && checkFields(spec, item.fields ?? {});
  const chosen = spec && fields && checkChosen(spec, fields, item.chosen);
  return spec && label && fields && chosen
    ? { destination: item.destination as Destination, label, fields, chosen }
    : null;
}

/** The card, if every part is one the console supports. Else nothing. */
export function checkVerdict(raw: unknown): AgentVerdict | null {
  if (!raw || typeof raw !== 'object') return null;
  const item = raw as Record<string, unknown>;
  const id = words(item.id, 36);
  const headline = words(item.headline, 200);
  const sentences = Array.isArray(item.sentences)
    ? item.sentences.map((sentence) => words(sentence, 1000))
    : [null];
  const checked = list(item.checked, 20, (row) => {
    const query = words(row.query, 300);
    return query &&
      Array.isArray(row.sources) &&
      row.sources.every((source) => source in SOURCES) &&
      Number.isInteger(row.found)
      ? {
          query,
          sources: row.sources as string[],
          found: row.found as number,
        }
      : null;
  });
  const pages = list(item.pages, 5, action);
  const actions = list(item.actions, 6, action);
  const issues = list(item.issues, 5, (row) => {
    const title = words(row.title, 300);
    return title && Number.isInteger(row.number) && (row.number as number) > 0
      ? { number: row.number as number, title }
      : null;
  });
  if (
    !id ||
    !headline ||
    sentences.includes(null) ||
    !checked ||
    !pages ||
    !actions ||
    !issues ||
    !['fully', 'partly', 'not_found'].includes(item.served as string) ||
    !['in', 'edge', 'out'].includes(item.scope as string)
  )
    return null;
  return {
    id,
    served: item.served as AgentVerdict['served'],
    scope: item.scope as AgentVerdict['scope'],
    headline,
    sentences: sentences as string[],
    checked,
    pages,
    actions,
    issues,
    canPropose: item.can_propose === true,
    openTracker: item.open_tracker === true,
  };
}

/** What the shell opens for an offer on the card. */
export function verdictSuggestion(
  verdict: AgentVerdict,
  index: number,
  revision: string
): AgentSuggestion | null {
  const offer = verdict.actions[index];
  return offer
    ? {
        id: `${verdict.id}:${index}`,
        destination: offer.destination,
        draft: offer.fields,
        ...withChosen(offer.chosen),
        revision,
      }
    : null;
}

/** The address of a documentation page, from the console's own index. */
export async function docsAddress(page: string | undefined): Promise<string> {
  if (!page) return DOCS_SITE;
  const wanted = page.replace(/(?:^|\/)index$/u, '');
  const address = DOCS_SITE + (wanted ? `${wanted}/` : '');
  const known = (await loadDocsIndex()).some(
    (entry) => entry.page.url === address
  );
  return known ? address : DOCS_SITE;
}

@customElement('agent-verdict')
export class AgentVerdictCard extends LitElement {
  @property({ attribute: false }) verdict!: AgentVerdict;
  /** Offers of this card being checked or opened, by position. */
  @property({ attribute: false }) opening: Record<string, string> = {};
  @state() private addresses: Record<string, string> = {};

  static styles = css`
    :host {
      display: block;
      margin-top: var(--sl-spacing-x-small);
      padding: var(--sl-spacing-small);
      border: 1px solid var(--console-hairline);
      border-radius: var(--sl-border-radius-medium);
      font-size: var(--console-text-body);
      overflow-wrap: anywhere;
    }
    h3 {
      margin: 0;
      font-size: var(--console-text-card-title);
      font-weight: 600;
    }
    p {
      margin: var(--sl-spacing-2x-small) 0 0;
    }
    a {
      color: var(--console-link-color);
      text-decoration: none;
    }
    a:hover {
      text-decoration: underline;
    }
    ul {
      margin: 0;
      padding: 0;
      list-style: none;
    }
    .meta,
    details,
    ul {
      font-size: var(--console-text-meta);
    }
    .meta,
    details {
      color: var(--console-meta-color, var(--sl-color-neutral-600));
    }
    .rows {
      margin-top: var(--sl-spacing-x-small);
      border-top: 1px solid var(--console-hairline);
    }
    .rows li {
      padding: var(--sl-spacing-2x-small) 0;
    }
    summary {
      cursor: pointer;
      padding: var(--sl-spacing-2x-small) 0;
    }
    details li {
      padding: 2px 0;
    }
    .offers:not([hidden]) {
      display: flex;
      flex-wrap: wrap;
      gap: var(--sl-spacing-x-small);
      margin-top: var(--sl-spacing-small);
    }
    @media (max-width: 767px), (pointer: coarse) {
      sl-button {
        --sl-input-height-small: 44px;
      }
      summary,
      .rows a {
        display: flex;
        align-items: center;
        min-height: 44px;
      }
    }
  `;

  protected willUpdate(): void {
    for (const page of [...this.verdict.pages, ...this.verdict.actions]) {
      const id = page.fields.page ?? '';
      if (page.destination !== 'page.documentation' || id in this.addresses)
        continue;
      this.addresses = { ...this.addresses, [id]: DOCS_SITE };
      void docsAddress(id).then(
        (address) => (this.addresses = { ...this.addresses, [id]: address }),
        () => undefined
      );
    }
  }

  private documentation(offer: VerdictAction): unknown {
    return html`<a
      href=${this.addresses[offer.fields.page ?? ''] ?? DOCS_SITE}
      target="_blank"
      rel="noopener noreferrer"
      >${offer.label}</a
    >`;
  }

  render(): unknown {
    const v = this.verdict;
    const links = [
      ...v.pages,
      ...v.actions.filter((a) => a.destination === 'page.documentation'),
    ];
    const sources = [...new Set(v.checked.flatMap((row) => row.sources))];
    return html`<div data-served=${v.served}>
      <h3>${v.headline}</h3>
      ${v.sentences.map((sentence) => html`<p>${sentence}</p>`)}
      ${
        v.issues.length
          ? html`<ul class="rows" aria-label="Open public issues">
              ${v.issues.map(
                (issue) =>
                  html`<li>
                    <a
                      href=${`${TRACKER}/${issue.number}`}
                      target="_blank"
                      rel="noopener noreferrer"
                      >#${issue.number} ${issue.title}</a
                    >
                  </li>`
              )}
            </ul>`
          : nothing
      }
      ${
        v.openTracker
          ? html`<ul class="rows" aria-label="Public issues">
              <li>
                <a href=${TRACKER} target="_blank" rel="noopener noreferrer"
                  >Open the public issue tracker</a
                >
              </li>
            </ul>`
          : nothing
      }
      ${
        links.length
          ? html`<ul class="rows" aria-label="Documentation">
              ${links.map((page) => html`<li>${this.documentation(page)}</li>`)}
            </ul>`
          : nothing
      }
      ${
        v.checked.length
          ? html`<details>
              <summary>
                Checked ${sources.map((source) => SOURCES[source]).join(', ')}
              </summary>
              <ul>
                ${v.checked.map(
                  (row) =>
                    html`<li>
                      “${row.query}” ·
                      ${row.found === 1 ? '1 result' : `${row.found} results`}
                    </li>`
                )}
              </ul>
            </details>`
          : nothing
      }
      <div
        class="offers"
        ?hidden=${links.length - v.pages.length === v.actions.length}
      >
        ${v.actions.map((offer, index) => {
          if (offer.destination === 'page.documentation') return nothing;
          const status = this.opening[`${v.id}:${index}`];
          return html`<sl-button
            size="small"
            data-testid="agent-verdict-open"
            ?loading=${status === 'checking'}
            @click=${() => {
              if (status !== 'checking')
                this.dispatchEvent(
                  new CustomEvent('verdict-open', {
                    detail: index,
                    bubbles: true,
                    composed: true,
                  })
                );
            }}
            >${offer.label}</sl-button
          >`;
        })}
      </div>
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'agent-verdict': AgentVerdictCard;
  }
}
