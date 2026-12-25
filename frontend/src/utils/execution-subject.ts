import { html, nothing, TemplateResult } from 'lit';

/**
 * The subject of a flow execution: what this run was about.
 *
 * "Refund Assistant, 3 minutes, failed" describes five runs of the same
 * flow identically. The trigger does not: one is a pull request, the next
 * an issue, the next a scheduled sweep. The server derives that line once,
 * at execution-creation time (`sync/event_normalizer.extract_trigger_subject`),
 * and stores it on the row, so every list can show it without parsing a
 * webhook payload.
 *
 * These helpers are the console's single reading of that field, including
 * what to show when it is missing: rows created before subjects existed
 * still say something better than a UUID.
 */

/** The shape every executions list has in common. */
export interface ExecutionSubjectSource {
  id?: string | null;
  trigger_subject?: string | null;
  trigger_subject_url?: string | null;
  /** Human-readable CI provider ("GitHub Actions") when CI dispatched the run. */
  trigger_subject_ci?: string | null;
  /** Link to the CI run, when the CI provenance block carries one. */
  trigger_subject_ci_url?: string | null;
  /** Only present on the detail endpoints; lists project the fields above. */
  trigger_event_details?: Record<string, unknown> | null;
}

/**
 * Where the server stores the subject inside the trigger snapshot.
 *
 * The list endpoint projects it into two columns (`trigger_subject`,
 * `trigger_subject_url`) to avoid loading the whole JSONB payload; the
 * detail endpoint returns the snapshot itself, subject included, and never
 * fills those two fields. Reading both keeps one renderer for both shapes.
 */
const SUBJECT_KEY = '_subject';

function storedSubject(
  details: Record<string, unknown> | null | undefined
): { text?: string; url?: string; ci?: string; ciUrl?: string } | null {
  if (!details || typeof details !== 'object') return null;
  const stored = (details as Record<string, unknown>)[SUBJECT_KEY];
  if (!stored || typeof stored !== 'object') return null;
  const { text, url, ci, ci_url } = stored as {
    text?: unknown;
    url?: unknown;
    ci?: unknown;
    ci_url?: unknown;
  };
  return {
    text: typeof text === 'string' ? text : undefined,
    url: typeof url === 'string' ? url : undefined,
    ci: typeof ci === 'string' ? ci : undefined,
    ciUrl: typeof ci_url === 'string' ? ci_url : undefined,
  };
}

/** A short, stable handle for a run with nothing else to show. */
export function shortExecutionId(id?: string | null): string {
  return (id || '').slice(0, 8);
}

function triggerDetailsFallback(
  details: Record<string, unknown> | null | undefined
): string | null {
  if (!details || typeof details !== 'object') return null;

  const who = details.triggered_by;
  const source = String(details.source || '').toLowerCase();

  if (details.test_mode || who || source === 'manual') {
    const name = typeof who === 'string' ? who.trim() : '';
    return name ? `Manual run by ${name}` : 'Manual run';
  }
  if (source === 'schedule') return 'Scheduled';
  if (source) return 'Webhook';
  return null;
}

/**
 * The line to print for an execution, or the short id when nothing is known.
 *
 * Order: the stored subject, then whatever the trigger snapshot can tell us
 * (who ran it, that a schedule ran it, that a webhook did), then the id.
 */
export function executionSubjectText(exec: ExecutionSubjectSource): string {
  const subject = subjectOf(exec);
  if (subject)
    return namesOnlyEvent(subject) && exec.id
      ? `${subject} · ${runReference(exec.id)}`
      : subject;
  return (
    triggerDetailsFallback(exec.trigger_event_details) ||
    shortExecutionId(exec.id)
  );
}

/**
 * A run by the end of its id: ids are ordered by time, so runs of one page can
 * share the whole beginning.
 */
function runReference(id: string): string {
  return `run …${id.slice(-8)}`;
}

/**
 * Whether a subject is only the name of an event ("Ci Failure"). Every run of
 * the flow has the same one, so it does not say which change this run is about.
 * How a run was started ("Manual Run", "Scheduled") is an answer of its own.
 */
function namesOnlyEvent(subject: string): boolean {
  return (
    /^[A-Z][A-Za-z]*( [A-Z][A-Za-z]*)+$/.test(subject) &&
    !/^(Manual|Scheduled|Chat) /.test(subject)
  );
}

/** The derived subject, from whichever shape the endpoint returned. */
function subjectOf(exec: ExecutionSubjectSource): string {
  const projected = (exec.trigger_subject || '').trim();
  if (projected) return projected;
  return (storedSubject(exec.trigger_event_details)?.text || '').trim();
}

/** The link to the thing the subject names, if the trigger carried one. */
export function executionSubjectUrl(
  exec: ExecutionSubjectSource
): string | null {
  return (
    exec.trigger_subject_url ||
    storedSubject(exec.trigger_event_details)?.url ||
    null
  );
}

/** The CI provider that dispatched the run ("GitHub Actions"), if any. */
export function executionSubjectCiText(exec: ExecutionSubjectSource): string {
  return (
    (exec.trigger_subject_ci || '').trim() ||
    (storedSubject(exec.trigger_event_details)?.ci || '').trim()
  );
}

/** The link to the CI run that dispatched this run, if one was recorded. */
export function executionSubjectCiUrl(
  exec: ExecutionSubjectSource
): string | null {
  return (
    exec.trigger_subject_ci_url ||
    storedSubject(exec.trigger_event_details)?.ciUrl ||
    null
  );
}

/** True when the text shown is a fallback rather than a real subject. */
export function isSubjectFallback(exec: ExecutionSubjectSource): boolean {
  return !subjectOf(exec);
}

/**
 * Render the subject, linked to the thing it names when we have a URL.
 *
 * The link leaves the console (a pull request, an issue, a compare view), so
 * it opens in a new tab and says so with a trailing icon rather than with
 * text. Clicks are stopped from bubbling: these lines sit inside rows that
 * are themselves clickable.
 */
export function renderExecutionSubject(
  exec: ExecutionSubjectSource,
  caseHref?: string
): TemplateResult {
  // A case link and the source or CI links must be independent tab stops.
  // Time-ordered IDs can share the entire short prefix on the same page.
  const hasCase = caseHref && isSafeSubjectUrl(caseHref);
  const label = executionSubjectText(exec);
  const text =
    hasCase &&
    exec.id &&
    exec.id.length > 8 &&
    isSubjectFallback(exec) &&
    label === shortExecutionId(exec.id)
      ? `Run …${exec.id.slice(-8)}`
      : label;
  const url = executionSubjectUrl(exec);
  const fallback = isSubjectFallback(exec);
  const className = `execution-subject${fallback ? ' is-fallback' : ''}`;
  const ci = executionSubjectCiText(exec);
  const ciUrl = executionSubjectCiUrl(exec);

  // Only http(s) and console-relative URLs become links. The URL is stored
  // from webhook payloads and from user-supplied test-run payloads, and Lit
  // does not strip `javascript:`; anything else renders as plain text.
  const main =
    url && isSafeSubjectUrl(url)
      ? // The icon sits outside the ellipsised text, or a long subject clips the
        // one mark that says the link leaves the console.
        html`<a
          class="execution-subject-link"
          href=${url}
          target="_blank"
          rel="noopener noreferrer"
          title=${text}
          @click=${(event: Event) => event.stopPropagation()}
          aria-label=${hasCase ? `Open source for ${text} in a new tab` : nothing}
          >${hasCase ? nothing : html`<span class="execution-subject-text">${text}</span>`}<sl-icon
            name="box-arrow-up-right"
            label="Opens in a new tab"
          ></sl-icon
        ></a>`
      : hasCase
        ? nothing
        : html`<span class="execution-subject-text" title=${text}
            >${text}</span
          >`;

  // "via GitHub Actions", linking to the CI run when a safe URL was recorded.
  const hint = ci
    ? ciUrl && isSafeSubjectUrl(ciUrl)
      ? html`<a
          class="execution-subject-ci-link"
          href=${ciUrl}
          target="_blank"
          rel="noopener noreferrer"
          title="Dispatched via ${ci}"
          @click=${(event: Event) => event.stopPropagation()}
          >via ${ci}</a
        >`
      : html`<span class="execution-subject-ci" title="Dispatched via ${ci}"
          >via ${ci}</span
        >`
    : nothing;

  const run = hasCase
    ? html`<a
        class="case-link execution-subject-link"
        href=${caseHref}
        title=${exec.id || text}
        ><span class="execution-subject-text">${text}</span></a
      >`
    : nothing;
  return html`<span class=${className}>${run}${main}${hint}</span>`;
}

/** Shared styling for the two shapes above, as a plain CSS string. */
export const executionSubjectCss = `
  .execution-subject {
    align-items: center;
    display: inline-flex;
    gap: 4px;
    max-width: 100%;
    min-width: 0;
  }
  /* The text is what gives way when the row is narrow; the icon never does. */
  .execution-subject-text {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .execution-subject.is-fallback {
    color: var(--console-meta-color);
  }
  a.execution-subject-link {
    color: var(--console-link-color);
    text-decoration: none;
    display: inline-flex;
    align-items: center;
    gap: 4px;
    min-width: 0;
  }
  a.execution-subject-link:hover .execution-subject-text,
  a.execution-subject-link:focus-visible .execution-subject-text {
    text-decoration: underline;
  }
  a.execution-subject-link sl-icon {
    flex-shrink: 0;
    font-size: 12px;
  }
  /* The CI provenance hint reads in the meta register: it answers "who
     dispatched this", not "what is this about". In a narrow cell it gives
     way first: it used to keep its full width and squeeze the subject to
     "p..", which is backwards. */
  .execution-subject-ci,
  a.execution-subject-ci-link {
    color: var(--console-meta-color);
    flex: 0 1000 auto;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  a.execution-subject-ci-link {
    text-decoration: none;
  }
  a.execution-subject-ci-link:hover,
  a.execution-subject-ci-link:focus-visible {
    text-decoration: underline;
  }
`;

/** True for `http:`, `https:`, and root-relative URLs; false for everything else. */
export function isSafeSubjectUrl(url: string): boolean {
  const value = url.trim();
  if (/[\\\s]/.test(value)) return false;
  if (/^\/(?!\/)/.test(value)) return true;
  if (!/^https?:\/\/[^/]/i.test(value)) return false;
  try {
    const target = new URL(value);
    return !target.username && !target.password && target.port !== '0';
  } catch {
    return false;
  }
}

/**
 * The handle a title needs from a subject: the request or issue number when
 * the subject names one ("#482"), otherwise its first part. Repository,
 * event and commit stay in the full subject under "Triggered by".
 */
export function shortSubject(subject: string): string {
  const first = subject.split(' · ')[0].trim();
  const reference = first.match(/(?:^|\s)([#!]\d+)$/);
  return reference ? reference[1] : first;
}

/**
 * The run case title: one sentence naming the flow, what happened and the
 * subject. "Posted" is said only with a provider receipt; a finished run
 * without one says it finished.
 */
export function executionCaseSentence(
  exec: ExecutionSubjectSource & { status?: string | null },
  flowName: string,
  { verified = false }: { verified?: boolean } = {}
): string {
  const full = subjectOf(exec);
  const subject = shortSubject(full);
  const name = flowName.trim() || 'This run';
  // A subject that is only the flow's name would say it twice.
  const on =
    namesOnlyEvent(full) && exec.id
      ? ` (${runReference(exec.id)})`
      : subject && subject.toLowerCase() !== name.toLowerCase()
        ? ` on ${subject}`
        : '';
  switch ((exec.status || '').toUpperCase()) {
    case 'PENDING':
    case 'STARTING':
    case 'INITIALIZING':
    case 'RUNNING':
      return `${name} is running${on}`;
    case 'WAITING_FOR_HUMAN':
    case 'PARKED':
      return `${name} is waiting${on}`;
    case 'FAILED':
    case 'TIMEOUT':
    case 'TIMED_OUT':
      return `${name} could not finish${on}`;
    case 'CANCELLED':
    case 'STOPPED':
      return `${name} was stopped${on}`;
    case 'SUCCEEDED':
      return verified
        ? `${name} posted a review${on}`
        : `${name} finished${on}`;
    default:
      return `${name}${on}`;
  }
}

/**
 * A subject already projected by the server (the grouped run reads send
 * `subject` and `subject_url`). The same rule applies: only http(s) and
 * console-relative URLs become links, external ones open in a new tab, and
 * the click never reaches the row around it.
 */
export function renderSubjectLink(
  subject: string | null | undefined,
  url: string | null | undefined,
  fallback = 'No subject'
): TemplateResult {
  const text = subject?.trim() || fallback;
  if (!url || !isSafeSubjectUrl(url))
    return html`<span class="execution-subject${subject ? '' : ' is-fallback'}"
      ><span class="execution-subject-text" title=${text}>${text}</span></span
    >`;
  const external = !url.trim().startsWith('/');
  return html`<span class="execution-subject"
    ><a
      class="execution-subject-link"
      href=${url}
      target=${external ? '_blank' : '_self'}
      rel=${external ? 'noopener noreferrer' : ''}
      title=${text}
      @click=${(event: Event) => event.stopPropagation()}
      ><span class="execution-subject-text">${text}</span>${
        external
          ? html`<sl-icon
              name="box-arrow-up-right"
              label="Opens in a new tab"
            ></sl-icon>`
          : nothing
      }</a
    ></span
  >`;
}
