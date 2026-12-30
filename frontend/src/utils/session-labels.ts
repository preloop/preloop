import type { SessionRow } from '../session-reader-api';

export function sessionOwner(row: SessionRow): string | null {
  return row.owner_name ?? (row.control?.owner ? 'You' : null);
}

/** An acknowledged takeover takes precedence over ordinary ownership. */
export function sessionLabels(row: SessionRow): string {
  const person =
    row.controller_name ??
    (row.control?.controller === 'you'
      ? 'You'
      : row.control?.controller === 'other'
        ? null
        : sessionOwner(row));
  return [
    !row.same_controller_as_parent && person,
    !row.same_machine_as_parent && row.machine,
  ]
    .filter(Boolean)
    .join(' · ');
}
