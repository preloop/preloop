/**
 * A review of a roster CSV before it replaces the current roster.
 *
 * It applies the server's published CSV rules in the browser, so a person sees
 * what the file holds, what it would clear and what the server would refuse
 * before anything is sent. Nothing here reads, keeps or echoes the values in
 * the file: errors and duplicates are named by row number only.
 *
 * Which current machines a file would remove or add is not computed. The
 * roster stores each device reference as a fingerprint keyed per account, and
 * the browser has neither the key nor the references, so it cannot match the
 * file against the roster. Counts that follow from the totals alone are given
 * as lower bounds; everything else is said to be unknown.
 */

export const ROSTER_MAX_DEVICES = 5_000;
export const ROSTER_MAX_BYTES = 1_048_576;
export const ROSTER_PLATFORMS = [
  'darwin',
  'linux',
  'windows',
  'other',
  'unknown',
] as const;
const COLUMNS = new Set(['device_ref', 'platform', 'primary_user', 'groups']);
/** At most this many problems are listed; the rest are counted. */
const LISTED = 5;

export interface RosterReview {
  /** Machines in the file, or null when the file cannot be read as a roster. */
  proposed: number | null;
  /** Machines on the roster now. */
  current: number;
  /** The file holds only headers: replacing removes every current machine. */
  clears: boolean;
  /** Row numbers (as the server counts them) that repeat an earlier row. */
  duplicates: [first: number, repeat: number][];
  /** Problems the server would refuse the whole file for, without values. */
  problems: string[];
  /** Problems beyond those listed. */
  moreProblems: number;
  /** Machines the replacement removes at least, from the totals alone. */
  removesAtLeast: number;
  /** Machines the replacement adds at least, from the totals alone. */
  addsAtLeast: number;
  /** Machines per platform in the file. */
  platforms: Partial<Record<(typeof ROSTER_PLATFORMS)[number], number>>;
}

/**
 * Split CSV text into records as Python's strict reader does: quoted fields
 * may hold commas, quotes and line breaks; a stray quote is an error.
 *
 * @param text - The decoded file, without a byte order mark.
 * @returns The records, or null when the quoting is broken.
 */
export function csvRecords(text: string): string[][] | null {
  const records: string[][] = [];
  let record: string[] = [];
  let field = '';
  let quoted = false;
  let wasQuoted = false;
  let i = 0;
  const endRecord = (): void => {
    record.push(field);
    // A blank line is no record, as with csv.DictReader.
    if (!(record.length === 1 && record[0] === '' && !wasQuoted))
      records.push(record);
    record = [];
    field = '';
    wasQuoted = false;
  };
  while (i < text.length) {
    const c = text[i];
    if (quoted) {
      if (c === '"') {
        if (text[i + 1] === '"') {
          field += '"';
          i += 2;
          continue;
        }
        quoted = false;
        i++;
        const next = text[i];
        if (
          next !== undefined &&
          next !== ',' &&
          next !== '\n' &&
          next !== '\r'
        )
          return null;
        continue;
      }
      field += c;
      i++;
      continue;
    }
    if (c === '"' && field !== '') {
      // A quote inside an unquoted field is kept as text.
      field += c;
      i++;
    } else if (c === '"') {
      quoted = true;
      wasQuoted = true;
      i++;
    } else if (c === ',') {
      record.push(field);
      field = '';
      i++;
    } else if (c === '\r' || c === '\n') {
      endRecord();
      i += c === '\r' && text[i + 1] === '\n' ? 2 : 1;
    } else {
      field += c;
      i++;
    }
  }
  if (quoted) return null;
  if (field !== '' || record.length || wasQuoted) endRecord();
  return records;
}

/**
 * Review a roster CSV against the current roster size.
 *
 * @param bytes - The file's bytes.
 * @param current - Machines on the roster now.
 * @returns What the file would do, as far as the browser can tell.
 */
export function reviewRosterCsv(
  bytes: ArrayBuffer,
  current: number
): RosterReview {
  const review: RosterReview = {
    proposed: null,
    current,
    clears: false,
    duplicates: [],
    problems: [],
    moreProblems: 0,
    removesAtLeast: 0,
    addsAtLeast: 0,
    platforms: {},
  };
  const refuse = (problem: string): RosterReview => {
    review.problems.push(problem);
    return review;
  };
  if (bytes.byteLength > ROSTER_MAX_BYTES)
    return refuse('The file is larger than 1 MiB.');
  let text: string;
  try {
    text = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
  } catch {
    return refuse('The file is not UTF-8 text.');
  }
  if (text.startsWith('\ufeff')) text = text.slice(1);
  const records = csvRecords(text);
  if (!records) return refuse('The file has a broken quote.');
  const headers = records.shift() ?? [];
  if (
    !headers.includes('device_ref') ||
    !headers.includes('platform') ||
    headers.some((name) => !COLUMNS.has(name)) ||
    new Set(headers).size !== headers.length
  )
    return refuse(
      'The first line must name the columns device_ref and platform, and may add primary_user and groups, each once.'
    );
  if (records.length > ROSTER_MAX_DEVICES)
    return refuse(
      `The file lists ${records.length.toLocaleString()} machines; a roster holds at most ${ROSTER_MAX_DEVICES.toLocaleString()}.`
    );
  const column = (name: string): number => headers.indexOf(name);
  const seen = new Map<string, number>();
  const problem = (text: string): void => {
    if (review.problems.length < LISTED) review.problems.push(text);
    else review.moreProblems++;
  };
  records.forEach((record, index) => {
    // The server numbers rows from the header line, as line 1.
    const row = index + 2;
    if (record.length !== headers.length) {
      problem(`Row ${row} has ${record.length} fields, not ${headers.length}.`);
      return;
    }
    const value = (name: string): string =>
      column(name) < 0 ? '' : record[column(name)];
    const ref = value('device_ref');
    if (!ref.trim()) problem(`Row ${row} has no device_ref.`);
    else if (ref.length > 512)
      problem(`Row ${row} has a device_ref over 512 characters.`);
    const platform = value('platform');
    if (!(ROSTER_PLATFORMS as readonly string[]).includes(platform))
      problem(
        `Row ${row} has a platform other than ${ROSTER_PLATFORMS.join(', ')}.`
      );
    else
      review.platforms[platform as (typeof ROSTER_PLATFORMS)[number]] =
        (review.platforms[platform as (typeof ROSTER_PLATFORMS)[number]] ?? 0) +
        1;
    if (value('primary_user').length > 256)
      problem(`Row ${row} has a primary_user over 256 characters.`);
    const groups = value('groups');
    if (groups) {
      const labels = groups.split(';');
      if (labels.length > 100) problem(`Row ${row} has more than 100 groups.`);
      else if (labels.some((label) => !label.trim() || label.length > 256))
        problem(`Row ${row} has an empty group or one over 256 characters.`);
    }
    // The server keys the trimmed reference, so equal trimmed references are
    // the same machine there too.
    const key = ref.trim();
    if (!key) return;
    const first = seen.get(key);
    if (first !== undefined) review.duplicates.push([first, row]);
    else seen.set(key, row);
  });
  review.proposed = records.length;
  review.clears = records.length === 0;
  review.removesAtLeast = Math.max(0, current - records.length);
  review.addsAtLeast = Math.max(0, records.length - current);
  return review;
}

/** Whether the server would accept the file as far as the browser can tell. */
export const rosterReviewAccepts = (review: RosterReview): boolean =>
  review.proposed !== null &&
  !review.problems.length &&
  !review.duplicates.length;
