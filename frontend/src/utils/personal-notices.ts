import type { ReactiveController, ReactiveControllerHost } from 'lit';

/** A notice for one person: a runner of theirs, their role, team or policy. */
export interface PersonalNotice {
  id: string;
  type:
    | 'team_added'
    | 'team_removed'
    | 'policy_added'
    | 'policy_removed'
    | 'role_changed'
    | 'system';
  title: string;
  message: string;
  created_at: string;
  read: boolean;
  /** Console route this notice is about, when it is about something. */
  href?: string;
  metadata?: Record<string, unknown>;
}

// The page header fills this list for the session. The server keeps no read
// state, so reading one lasts until the page is loaded again.
let notices: readonly PersonalNotice[] = [];
const listeners = new Set<() => void>();

export function personalNotices(): readonly PersonalNotice[] {
  return notices;
}

export function setPersonalNotices(next: readonly PersonalNotice[]): void {
  notices = next;
  for (const listener of [...listeners]) listener();
}

export function unreadNotices(): number {
  return notices.filter((notice) => !notice.read).length;
}

/** Mark one notice as read, or all of them. */
export function markNoticesRead(id?: string): void {
  if (!notices.some((n) => !n.read && (!id || n.id === id))) return;
  setPersonalNotices(
    notices.map((n) => (!id || n.id === id ? { ...n, read: true } : n))
  );
}

/** Redraws its element when a notice arrives or is read. */
export class PersonalNotices implements ReactiveController {
  constructor(private readonly host: ReactiveControllerHost) {
    host.addController(this);
  }
  private readonly changed = (): void => this.host.requestUpdate();
  hostConnected(): void {
    listeners.add(this.changed);
  }
  hostDisconnected(): void {
    listeners.delete(this.changed);
  }
  get unread(): number {
    return unreadNotices();
  }
}

export function noticeWords(count: number): string {
  return `${count} new ${count === 1 ? 'notice' : 'notices'}`;
}
