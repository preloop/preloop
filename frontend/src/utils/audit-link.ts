import { validFilterDate } from './list-filter-url';

export function auditActor(value?: string | null): string {
  return value && /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(value)
    ? value.toLowerCase()
    : '';
}

export function validInstant(value?: string | null): string {
  if (
    !value ||
    !validFilterDate(value.slice(0, 10)) ||
    !/^\d{4}-\d{2}-\d{2}T/.test(value)
  )
    return '';
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? '' : parsed.toISOString();
}

/** Only pass the audit identifiers and a complete window from the source. */
export function auditHref({
  event,
  eventType,
  userId,
  since,
  until,
  occurredAt,
}: {
  event?: string;
  eventType?: string;
  userId?: string | null;
  since?: string;
  until?: string;
  occurredAt?: string;
}): string {
  const params = new URLSearchParams();
  if (event && /^[\w.:-]{1,128}$/.test(event)) params.set('event', event);
  if (eventType && /^[\w.:-]+$/.test(eventType))
    params.set('event_type', eventType);
  const actor = auditActor(userId);
  if (actor) params.set('user_id', actor);
  const start = validInstant(since);
  const end = validInstant(until);
  // A live feed can include an event outside the last histogram snapshot.
  const at = validInstant(occurredAt);
  if (
    start &&
    end &&
    start < end &&
    (occurredAt === undefined || (start <= at && at < end))
  ) {
    params.set('since', start);
    params.set('until', end);
  }
  return params.size ? `/console/audit?${params}` : '/console/audit';
}
