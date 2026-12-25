/**
 * Ensures a datetime string from the backend is treated as UTC.
 *
 * Backend datetime strings may not include timezone information.
 * This function ensures they are correctly parsed as UTC by:
 * 1. Checking if timezone info is already present
 * 2. Converting space-separated format to ISO format (YYYY-MM-DD HH:MM:SS -> YYYY-MM-DDTHH:MM:SS)
 * 3. Appending 'Z' to indicate UTC if no timezone info exists
 *
 * @param dateTimeString - Datetime string from backend (e.g., "2025-11-21 12:00:00" or "2025-11-21T12:00:00Z")
 * @returns Date object with correct UTC interpretation
 */
export function parseUTCDate(dateTimeString: string): Date {
  if (!dateTimeString) {
    return new Date();
  }

  let utcDateString = dateTimeString.trim();

  // Check if timezone info is already present
  const hasTimezone =
    utcDateString.endsWith('Z') ||
    utcDateString.includes('+') ||
    utcDateString.includes('-', 10); // Check for +/- after position 10 (after "YYYY-MM-DD")

  if (!hasTimezone) {
    // Replace space with 'T' for ISO format
    utcDateString = utcDateString.replace(' ', 'T');

    // Append 'Z' to indicate UTC
    utcDateString += 'Z';
  }

  return new Date(utcDateString);
}

/**
 * Epoch milliseconds for a backend timestamp, read as UTC when it carries no
 * offset. Returns null for an empty or unparseable value, so callers can tell
 * "no time" from "the epoch".
 *
 * @param value - Datetime string from the backend, with or without an offset
 * @returns Epoch milliseconds, or null
 */
export function parseUtc(value: string | null | undefined): number | null {
  if (!value || !value.trim()) return null;
  const parsed = parseUTCDate(value).getTime();
  return Number.isNaN(parsed) ? null : parsed;
}

/**
 * Formats a datetime string for display in the user's local timezone.
 *
 * @param dateTimeString - Datetime string from backend
 * @returns Formatted string in user's local timezone (e.g., "12:30:45 PM")
 */
export function formatLocalTime(dateTimeString: string): string {
  return parseUTCDate(dateTimeString).toLocaleTimeString();
}

/**
 * Formats a datetime string for display in the user's local timezone with date.
 *
 * @param dateTimeString - Datetime string from backend
 * @returns Formatted string in user's local timezone (e.g., "Nov 21, 2025, 12:30 PM")
 */
export function formatLocalDateTime(dateTimeString: string): string {
  return formatAbsoluteTime(dateTimeString);
}

/**
 * Formats a datetime string explicitly as UTC.
 *
 * @param dateTimeString - Datetime string from backend
 * @returns Formatted string as "YYYY-MM-DD HH:MM:SS UTC"
 */
export function formatUTCDateTime(dateTimeString: string): string {
  const date = parseUTCDate(dateTimeString);

  const year = date.getUTCFullYear();
  const month = String(date.getUTCMonth() + 1).padStart(2, '0');
  const day = String(date.getUTCDate()).padStart(2, '0');
  const hours = String(date.getUTCHours()).padStart(2, '0');
  const minutes = String(date.getUTCMinutes()).padStart(2, '0');
  const seconds = String(date.getUTCSeconds()).padStart(2, '0');

  return `${year}-${month}-${day} ${hours}:${minutes}:${seconds} UTC`;
}

export interface RelativeTimeOptions {
  /**
   * How long a timestamp stays relative. Past this many days the absolute
   * date is shown instead. The default is Infinity: DESIGN.md asks for
   * relative times however old they are, with the absolute value in `title`
   * (see formatAbsoluteTime). Pass a finite window only where a date reads
   * better than an age.
   */
  maxRelativeDays?: number;
  /** Append " ago". Off for phrasings that supply their own word ("pending 7w"). */
  withSuffix?: boolean;
}

/**
 * Calculates relative time from now (e.g., "2m ago", "3h ago", "5d ago",
 * "7w ago").
 *
 * @param dateTimeString - Datetime string from backend
 * @param now - Instant to measure against
 * @param options - Relative window and suffix, see RelativeTimeOptions
 * @returns Relative time string, or the local date past the relative window
 */
export function formatRelativeTime(
  dateTimeString: string,
  now: Date = new Date(),
  options: RelativeTimeOptions = {}
): string {
  const { maxRelativeDays = Infinity, withSuffix = true } = options;
  const date = parseUTCDate(dateTimeString);
  const diffMs = now.getTime() - date.getTime();
  const diffMins = Math.floor(diffMs / 60000);
  const diffHours = Math.floor(diffMs / 3600000);
  const diffDays = Math.floor(diffMs / 86400000);

  if (diffMins < 1) return 'just now';
  if (diffDays >= maxRelativeDays) return date.toLocaleDateString();

  const suffix = withSuffix ? ' ago' : '';
  if (diffMins < 60) return `${diffMins}m${suffix}`;
  if (diffHours < 24) return `${diffHours}h${suffix}`;
  if (diffDays < 30) return `${diffDays}d${suffix}`;

  const diffWeeks = Math.floor(diffDays / 7);
  if (diffWeeks < 52) return `${diffWeeks}w${suffix}`;
  return `${Math.max(1, Math.floor(diffDays / 365))}y${suffix}`;
}

/**
 * Calculates relative time until a future datetime (e.g., "in 2m", "in 3h").
 *
 * @param dateTimeString - Datetime string from backend
 * @returns Relative future time string
 */
export function formatFutureRelativeTime(
  dateTimeString: string,
  now: Date = new Date()
): string {
  const date = parseUTCDate(dateTimeString);
  const diffMs = date.getTime() - now.getTime();
  const diffMins = Math.ceil(diffMs / 60000);
  const diffHours = Math.ceil(diffMs / 3600000);
  const diffDays = Math.ceil(diffMs / 86400000);

  if (diffMins <= 0) return 'expired';
  if (diffMins < 60) return `in ${diffMins}m`;
  if (diffHours < 24) return `in ${diffHours}h`;
  if (diffDays < 30) return `in ${diffDays}d`;
  const diffWeeks = Math.floor(diffDays / 7);
  if (diffWeeks < 52) return `in ${diffWeeks}w`;
  return `in ${Math.max(1, Math.floor(diffDays / 365))}y`;
}

/**
 * Relative time for a value that may lie in the past or the future, such as
 * an API key's expiry: "3h ago" or "in 12w".
 *
 * @param dateTimeString - Datetime string from backend
 * @param now - Instant to measure against
 * @returns Relative time string
 */
export function formatRelativeOrFuture(
  dateTimeString: string,
  now: Date = new Date()
): string {
  const date = parseUTCDate(dateTimeString);
  return date.getTime() > now.getTime()
    ? formatFutureRelativeTime(dateTimeString, now)
    : formatRelativeTime(dateTimeString, now);
}

/**
 * The one absolute format the console shows, used in the `title` behind a
 * relative time and wherever an exact instant is the point (e.g.
 * "Oct 25, 2026, 12:24 PM").
 *
 * @param dateTimeString - Datetime string from backend
 * @returns Local date and time, or '' when missing or unparseable
 */
export function formatAbsoluteTime(
  dateTimeString: string | null | undefined
): string {
  const ms = parseUtc(dateTimeString);
  if (ms === null) return '';
  return new Date(ms).toLocaleString(undefined, {
    dateStyle: 'medium',
    timeStyle: 'short',
  });
}

/** A length of time in the largest unit that says it whole: "24 hours". */
export function durationWords(seconds: number): string {
  const [size, unit] =
    seconds >= 3600 && seconds % 3600 === 0
      ? [3600, 'hour']
      : seconds >= 60 && seconds % 60 === 0
        ? [60, 'minute']
        : [1, 'second'];
  const count = seconds / Number(size);
  return `${count.toLocaleString()} ${unit}${count === 1 ? '' : 's'}`;
}

/**
 * Formats the elapsed time between two instants, tolerating missing or
 * unusable data.
 *
 * Used for flow execution durations, where the end timestamp is absent while
 * the run is still going (in which case elapsed time is measured against
 * `now`) and can be inconsistent on legacy or clock-skewed rows. Callers get
 * an empty string rather than "NaN" or a negative duration so they can decide
 * on their own placeholder.
 *
 * @param startTimeString - Start datetime string from backend
 * @param endTimeString - End datetime string from backend; falls back to `now`
 * @param now - Instant to measure against when there is no end time
 * @returns Duration string (e.g., "2h 15m", "45m 30s", "25s") or '' if unknown
 */
export function formatDurationBetween(
  startTimeString: string | null | undefined,
  endTimeString?: string | null,
  now: Date = new Date()
): string {
  if (!startTimeString) return '';

  const start = parseUTCDate(startTimeString);
  if (isNaN(start.getTime())) return '';

  let endMs = now.getTime();
  if (endTimeString) {
    const end = parseUTCDate(endTimeString);
    if (!isNaN(end.getTime())) {
      endMs = end.getTime();
    }
  }

  const durationMs = endMs - start.getTime();
  if (isNaN(durationMs) || durationMs < 0) return '';

  const seconds = Math.floor(durationMs / 1000);
  const minutes = Math.floor(seconds / 60);
  const hours = Math.floor(minutes / 60);

  if (hours > 0) return `${hours}h ${minutes % 60}m`;
  if (minutes > 0) return `${minutes}m ${seconds % 60}s`;
  return `${seconds}s`;
}

/**
 * Calculates duration between two datetime strings.
 *
 * @param startTimeString - Start datetime string from backend
 * @param endTimeString - End datetime string from backend
 * @returns Duration string (e.g., "2h 15m", "45m 30s", "25s")
 */
export function calculateDuration(
  startTimeString: string,
  endTimeString: string
): string {
  return formatDurationBetween(startTimeString, endTimeString);
}
