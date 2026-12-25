import { css, html, LitElement, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { Router } from '../router';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import { consoleHref } from '../console-route-aliases';
import {
  PersonalNotices,
  markNoticesRead,
  noticeWords,
  personalNotices,
  type PersonalNotice,
} from '../utils/personal-notices';
import { formatRelativeTime } from '../utils/date';

/** The newest notices first; the rest wait behind one button. */
const FIRST = 5;

const ICONS: Record<PersonalNotice['type'], string> = {
  team_added: 'people',
  team_removed: 'people',
  policy_added: 'file-earmark-text',
  policy_removed: 'file-earmark-text',
  role_changed: 'person-badge',
  system: 'info-circle',
};

/**
 * Notices for this person, on the Inbox page. Nobody has to decide them, so
 * they stay out of the Inbox rows and out of its count.
 */
@customElement('personal-notices')
export class PersonalNoticesList extends LitElement {
  private readonly notices = new PersonalNotices(this);
  @state() private all = false;
  /** Read before this visit. A notice read now stays where it is. */
  private old = new Set<string>();

  static styles = css`
    :host {
      display: block;
    }
    section {
      margin-block: var(--sl-spacing-medium);
      padding: var(--sl-spacing-small) var(--sl-spacing-medium);
      background: var(--console-surface);
      border-radius: var(--sl-border-radius-large);
      box-shadow: var(--console-card-shadow);
    }
    .head {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0 var(--sl-spacing-small);
      min-height: 32px;
    }
    h2 {
      margin: 0;
      font-size: var(--console-text-body);
      font-weight: 600;
    }
    .meta {
      color: var(--console-meta-color);
      font-size: var(--console-text-meta);
    }
    ul {
      margin: 0;
      padding: 0;
      list-style: none;
    }
    li {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-small);
      padding-block: var(--sl-spacing-2x-small);
      border-top: 1px solid var(--console-hairline);
    }
    li > sl-icon {
      flex: none;
      color: var(--console-meta-color);
    }
    .text {
      flex: 1;
      min-width: 0;
      overflow-wrap: anywhere;
    }
    .unread .title {
      font-weight: 600;
    }
    a,
    button {
      color: var(--console-link-color);
    }
    button {
      min-height: 32px;
      padding: 0;
      border: 0;
      background: none;
      font: inherit;
      cursor: pointer;
    }
    .head button {
      margin-inline-start: auto;
    }
    li button {
      flex: none;
    }
    a:focus-visible,
    button:focus-visible,
    h2:focus-visible {
      outline: var(--sl-focus-ring);
      outline-offset: var(--sl-focus-ring-offset);
    }
    @media (max-width: 767px), (pointer: coarse) {
      .head,
      button {
        min-height: 44px;
      }
      a {
        display: inline-flex;
        align-items: center;
        min-height: 44px;
      }
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    this.old = new Set(
      personalNotices()
        .filter((notice) => notice.read)
        .map((notice) => notice.id)
    );
  }

  private readonly readAll = async (): Promise<void> => {
    markNoticesRead();
    // The button is gone once nothing is new.
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('h2')?.focus();
  };

  private async read(event: Event, notice: PersonalNotice): Promise<void> {
    const row = (event.currentTarget as HTMLElement).closest('li');
    markNoticesRead(notice.id);
    await this.updateComplete;
    // Keep the keyboard on the row whose button just went away.
    const next =
      row?.querySelector<HTMLElement>('a') ??
      this.renderRoot.querySelector<HTMLElement>('li button');
    (next ?? this.renderRoot.querySelector<HTMLElement>('h2'))?.focus();
  }

  render(): unknown {
    const every = personalNotices();
    if (!every.length) return nothing;
    const { unread } = this.notices;
    const fresh = every.filter((notice) => !this.old.has(notice.id));
    const shown = this.all ? every : fresh.slice(0, FIRST);
    const more = every.length - shown.length;
    return html`<section aria-labelledby="title">
      <div class="head">
        <h2 id="title" tabindex="-1">Your notices</h2>
        <span class="meta" role="status"
          >${unread ? noticeWords(unread) : 'All read'}</span
        >
        ${unread ? html`<button type="button" @click=${this.readAll}>Mark all as read</button>` : nothing}
      </div>
      <ul>
        ${shown.map((notice) => this.row(notice))}
      </ul>
      ${
        more
          ? html`<button type="button" @click=${() => (this.all = true)}>
              Show ${more} more
            </button>`
          : nothing
      }
    </section>`;
  }

  private row(notice: PersonalNotice): unknown {
    const href = notice.href && consoleHref(notice.href);
    return html`<li class=${notice.read ? '' : 'unread'}>
      <sl-icon
        name=${ICONS[notice.type] ?? 'bell'}
        aria-hidden="true"
      ></sl-icon>
      <div class="text">
        ${
          href
            ? html`<a
                class="title"
                href=${href}
                @click=${(event: MouseEvent) => {
                  markNoticesRead(notice.id);
                  if (event.metaKey || event.ctrlKey || event.shiftKey) return;
                  event.preventDefault();
                  Router.go(href);
                }}
                >${notice.title}</a
              >`
            : html`<span class="title">${notice.title}</span>`
        }
        <div class="meta">
          ${notice.message ? html`${notice.message} · ` : nothing}${formatRelativeTime(notice.created_at)}
        </div>
      </div>
      ${
        notice.read
          ? nothing
          : html`<button
              type="button"
              aria-label="Mark as read: ${notice.title}"
              @click=${(event: Event) => this.read(event, notice)}
            >
              Mark as read
            </button>`
      }
    </li>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'personal-notices': PersonalNoticesList;
  }
}
