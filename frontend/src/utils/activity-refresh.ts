/** Coalesce passive activity across the list's initial and explicit reads. */
export class ActivityRefresh {
  private timer?: number;
  private generation = 0;
  private pending = false;
  private busy = false;
  private started = 0;

  constructor(private readonly refresh: () => void) {}

  /** A new directory loads itself when it attaches. */
  markRead(): void {
    this.reset();
    this.started = Date.now();
  }

  /** An explicit read replaces queued activity, even during a scope change. */
  begin(): () => void {
    this.markRead();
    this.busy = true;
    const generation = this.generation;
    return () => {
      if (generation !== this.generation) return;
      this.busy = false;
      this.schedule();
    };
  }

  reset(): void {
    this.generation++;
    this.pending = this.busy = false;
    window.clearTimeout(this.timer);
    this.timer = undefined;
    document.removeEventListener('visibilitychange', this.schedule);
  }

  request = (): void => {
    this.pending = true;
    this.schedule();
  };

  private schedule = (): void => {
    if (!this.pending || this.busy || this.timer !== undefined) return;
    if (document.hidden) {
      document.addEventListener('visibilitychange', this.schedule);
      return;
    }
    document.removeEventListener('visibilitychange', this.schedule);
    this.timer = window.setTimeout(
      () => {
        this.timer = undefined;
        if (document.hidden) return this.schedule();
        this.pending = false;
        this.refresh();
      },
      Math.max(250, this.started + 30_000 - Date.now())
    );
  };
}

/** Gateway traffic also publishes these two last-seen notifications.
 * Keep lifecycle, control, approval and unknown events on the fast path.
 */
export function isAgentActivity(message: any): boolean {
  const data = message?.payload;
  if (!data || data.ended_at || data.activity_type || data.lifecycle_state)
    return false;
  if (message.type === 'runtime_session_updated')
    return !!(
      data.last_request_at ||
      (data.tool_name && data.last_activity_at)
    );
  return (
    message.type === 'managed_agent_updated' &&
    !!data.agent_id &&
    !!data.last_seen_at &&
    !('owner_user_id' in data)
  );
}
