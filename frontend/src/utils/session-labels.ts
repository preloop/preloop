import type { SessionRow } from '../session-reader-api';

export function sessionOwner(row: SessionRow): string | null {
  return row.owner_name ?? (row.control?.owner ? 'You' : null);
}

/** Only a local session or a single-owner conversation implies control. */
export function sessionController(row: SessionRow): string | null {
  if (row.same_controller_as_parent) return null;
  if (row.controller_name) return row.controller_name;
  switch (row.control?.controller) {
    case 'you':
      return 'You';
    case 'other':
      return null;
    case 'local':
      return sessionOwner(row);
    default:
      return row.conversation_id ? sessionOwner(row) : null;
  }
}

export function sessionLabels(row: SessionRow): string {
  return [sessionController(row), !row.same_machine_as_parent && row.machine]
    .filter(Boolean)
    .join(' · ');
}
