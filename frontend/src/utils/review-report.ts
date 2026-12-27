import { html, nothing, type TemplateResult } from 'lit';
import { parseFindings, type FindingRow } from './evidence-report';
import { safeHttpUrl } from './linkify';

/** What a review run left in its result, without the model's own prose. */
export interface ReviewReport {
  /** The decision in words, or what is known when there is none. */
  verdict: string;
  /** Findings the run says it reported; null when it gave no number. */
  count: number | null;
  /** The findings stored with the result; empty when it kept only a count. */
  findings: FindingRow[];
}

const VERDICTS: Record<string, string> = {
  approve: 'Approved',
  request_changes: 'Changes requested',
  comment: 'Commented',
};

const record = (value: unknown): Record<string, unknown> | null =>
  value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;

/** How many findings a result claims, or null when it does not say. */
export function claimedFindings(result: unknown): number | null {
  const source = record(result);
  const count = source?.findings_count;
  if (typeof count === 'number' && Number.isInteger(count) && count >= 0)
    return count;
  const counts = record(record(source?.findings_summary)?.counts_by_severity);
  if (counts)
    return Object.values(counts)
      .map(Number)
      .filter((value) => Number.isFinite(value) && value > 0)
      .reduce((total, value) => total + value, 0);
  return Array.isArray(source?.findings) ? source.findings.length : null;
}

/**
 * Read a review result, or null when the run was not a review.
 *
 * Preloop's own record of the posted review wins over the run's claim.
 */
export function reviewReport(result: unknown): ReviewReport | null {
  const source = record(result);
  const posted = record(source?.review_publication);
  if (
    !source ||
    (!posted &&
      typeof source.review_posted !== 'boolean' &&
      typeof source.review_action !== 'string')
  )
    return null;
  const action = posted?.review_action ?? source.review_action;
  const decided = typeof action === 'string' ? VERDICTS[action] : undefined;
  // The run may name an action it never managed to post.
  const unposted =
    posted?.status === 'not_published' ||
    (!posted && source.review_posted === false);
  let verdict = decided ?? 'No verdict recorded';
  if (posted?.status === 'already_reviewed')
    verdict = 'This commit already had a review';
  else if (unposted)
    verdict = decided ? `${decided}, but not posted` : 'No review posted';
  return {
    verdict,
    count: claimedFindings(source),
    findings: parseFindings(source),
  };
}

const findingsText = (count: number): string =>
  count === 0
    ? 'no findings'
    : `${count} ${count === 1 ? 'finding' : 'findings'}`;

/**
 * The note that stands in for findings the run did not keep.
 *
 * `count` is the number it reported, `listed` how many are shown beside it.
 */
export function renderMissingFindings(
  count: number | null,
  subjectUrl: string | null,
  listed = 0
): TemplateResult {
  const url = subjectUrl ? safeHttpUrl(subjectUrl) : null;
  return html`<p data-testid="findings-not-stored">
    ${
      listed
        ? `The run reported ${findingsText(count ?? listed)}, and stored ${listed} here.`
        : `${count ? `The run reported ${findingsText(count)}. ` : ''}This run did not store its findings here.`
    }
    ${
      url
        ? html`<a href=${url} target="_blank" rel="noopener noreferrer"
            >Open the pull request</a
          >`
        : nothing
    }
  </p>`;
}

/** Verdict and findings of a review run. */
export function renderReviewReport(
  report: ReviewReport,
  subjectUrl: string | null
): TemplateResult {
  const { verdict, count, findings } = report;
  return html`<div data-testid="review-report">
    <strong>${verdict}</strong>${
      count === null ? nothing : html` · ${findingsText(count)}`
    }
    ${
      findings.length
        ? html`<ul>
            ${findings.map(
              (row) =>
                html`<li>
                  ${[row.severity, row.title, row.evidence, row.status]
                    .filter(Boolean)
                    .join(' · ')}
                </li>`
            )}
          </ul>`
        : nothing
    }
    ${
      count === 0 || (findings.length && findings.length >= (count ?? 0))
        ? nothing
        : renderMissingFindings(
            findings.length ? count : null,
            subjectUrl,
            findings.length
          )
    }
  </div>`;
}
