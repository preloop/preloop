import type { CaseKind } from './work-case-api';

/** Chain labels painted before any data, per kind. */
export const CHAIN_LABELS: Record<CaseKind, string[]> = {
  approval: [
    'Asked by',
    'Rules evaluated',
    'Approval',
    'Calls',
    'Result',
    'Cost',
    'Record',
  ],
  run: [
    'Triggered by',
    'Flow',
    'Rules evaluated',
    'Approval',
    'Calls',
    'Result',
    'Cost',
    'Record',
  ],
  session: [],
};
