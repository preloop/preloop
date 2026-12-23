/**
 * Resuming stopped areas, from the banner and from the Emergency page.
 *
 * Emergency compares example requests against today's rules before a resume
 * and says what it did not compare. Elsewhere nothing was compared, and the
 * confirmation says so: the comparison is evidence a person may skip, never
 * something they skip without being told.
 */
import { deactivateKillSwitch } from '../api';
import { confirmDialog } from '../components/confirm-dialog';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import type { KillSwitchScope, KillSwitchStatus } from '../types';
import { refreshKillSwitch, setKillSwitchStatus } from './kill-switch-store';

export const STOPPED_AREAS: Record<KillSwitchScope, string> = {
  gateway: 'Model gateway',
  tools: 'Tools',
  flows: 'Flow starts',
};

/** Whether the person signed in now may resume. The server decides again. */
export function canResumeAreas(): boolean {
  const session = currentConsoleSession();
  return (
    !!session?.enabled &&
    hasPermission(session.permissions, 'manage_kill_switch')
  );
}

export interface ResumeRequest {
  /** The status on screen when the person chose to resume. */
  reviewed: KillSwitchStatus;
  scopes: KillSwitchScope[];
  opener?: HTMLElement;
  /** The status on screen now, read again after the confirmation. */
  latest: () => KillSwitchStatus | null;
  onStart?: () => void;
  /** Written to the audit log and shown in the confirmation. */
  reason?: string;
  /** The button's own words, repeated as the title and the confirmation. */
  label?: string;
  /** What was not compared, in words. '' when everything was. */
  unchecked?: string;
  /** False when more than the areas themselves changed while confirming. */
  stillCurrent?: () => boolean;
}

/** Same areas, stopped by the same act as when the person reviewed them. */
function unchanged(
  scopes: KillSwitchScope[],
  before: KillSwitchStatus,
  now: KillSwitchStatus | null
): boolean {
  return scopes.every((scope) => {
    const was = before.scopes.find((row) => row.scope === scope);
    const is = now?.scopes.find((row) => row.scope === scope);
    return (
      !!was &&
      !!is &&
      was.operation_id === is.operation_id &&
      was.activated_at === is.activated_at
    );
  });
}

/** Whether two reads describe exactly the same stops. */
export function sameStops(
  before: KillSwitchStatus,
  now: KillSwitchStatus | null
): boolean {
  return (
    before.scopes.length === now?.scopes.length &&
    unchanged(
      before.scopes.map((row) => row.scope),
      before,
      now
    )
  );
}

/**
 * Confirm, resume and read the state back.
 *
 * @returns An error to show, '' when the areas resumed, or null when the
 *   person cancelled.
 */
export async function resumeAreas(
  request: ResumeRequest
): Promise<string | null> {
  const { reviewed, scopes, latest } = request;
  const session = currentConsoleSession();
  if (!session || !canResumeAreas() || !scopes.length) return null;
  const names = scopes.map((scope) => STOPPED_AREAS[scope]).join(', ');
  const account = reviewed.account_name || 'this account';
  const others = reviewed.scopes.length > scopes.length;
  const label =
    request.label ?? (others || scopes.length === 1 ? 'Resume' : 'Resume all');
  const reason = request.reason?.trim() || null;
  const confirmed = await confirmDialog({
    title: label,
    returnFocusOnCancel: request.opener,
    message: `Resume ${names} in ${account}?`,
    detail: [
      request.unchecked ??
        `Not checked: example requests were not compared, so what new work in ${names} will be allowed, held or blocked is not shown. Emergency stop compares them.`,
      `Current rules will apply. ${others ? 'Other stopped areas remain blocked. ' : ''}Interrupted work will not restart.`,
      reason && `Reason: ${reason}`,
    ]
      .filter(Boolean)
      .join('\n'),
    confirmLabel: label,
  });
  if (!confirmed) return null;
  if (
    currentConsoleSession()?.cache !== session.cache ||
    !canResumeAreas() ||
    !unchanged(scopes, reviewed, latest()) ||
    request.stillCurrent?.() === false
  )
    return 'The account or stop changed. Review it again.';
  request.onStart?.();
  try {
    const result = await deactivateKillSwitch({
      reason,
      scopes,
      expected_account_id: session.cache.scope.account,
      expected_activation: Object.fromEntries(
        reviewed.scopes
          .filter((row) => scopes.includes(row.scope) && row.activated_at)
          .map((row) => [row.scope, row.activated_at!])
      ),
    });
    if (session.cache.disposed) return null;
    setKillSwitchStatus(result);
    const now = await refreshKillSwitch({ force: true });
    return !now || now.scopes.some((row) => scopes.includes(row.scope))
      ? 'Could not verify every area. Check the latest status.'
      : '';
  } catch {
    if (session.cache.disposed) return null;
    await refreshKillSwitch({ force: true });
    return 'Could not confirm the change. Check the current status before trying again.';
  }
}
