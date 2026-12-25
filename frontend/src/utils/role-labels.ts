/**
 * The role labels the console shows, with one meaning each.
 *
 * The invite, the Roles page and the person page read their words from here,
 * so a label never means one thing in one place and another elsewhere
 * (#3356). Labels are projections of stored roles, never stored themselves.
 */
export type RoleLabelId =
  'admin' | 'member' | 'approver' | 'developer' | 'viewer';

export interface RoleLabel {
  id: RoleLabelId;
  name: string;
  meaning: string;
  /** How a person comes to hold it. */
  assignment: string;
}

export const ROLE_LABELS: readonly RoleLabel[] = [
  {
    id: 'admin',
    name: 'Admin',
    meaning: 'Manages people and rules. Billing depends on owner rights.',
    assignment: 'Owner or admin',
  },
  {
    id: 'developer',
    name: 'Developer',
    meaning:
      'Connects and manages their own agents and reports device inventory.',
    assignment: 'Own agents',
  },
  {
    id: 'member',
    name: 'Member',
    meaning:
      'Uses assigned tools and sees their own activity. Cannot change rules.',
    assignment: 'Assigned tools',
  },
  {
    id: 'approver',
    name: 'Approver',
    meaning: 'A Member who also decides on held calls routed to them.',
    assignment: 'Named route',
  },
  {
    id: 'viewer',
    name: 'Viewer',
    meaning: 'Can inspect tools, flows and agents without running them.',
    assignment: 'Read only',
  },
];

/** The label with this id. */
export function roleLabel(id: RoleLabelId): RoleLabel {
  return ROLE_LABELS.find((label) => label.id === id)!;
}
