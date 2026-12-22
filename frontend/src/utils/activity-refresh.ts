/** The shortest gap between the starts of two passive reads. */
export const PASSIVE_FLOOR_MS = 30_000;
/** The same gap when somebody is waiting, such as a new approval. */
export const PROMPT_FLOOR_MS = 5_000;
const MAX_REST_MS = 120_000;

/**
 * Coalesce passive activity across the list's initial and explicit reads.
 *
 * Every page that re-reads because of a live message goes through this. A
 * message never aborts or overlaps a read in flight, a hidden tab waits, and
 * reads that take long rest for as long as they took. A person's own change
 * calls the read directly, which replaces whatever was queued here.
 */
export class ActivityRefresh {
  private timer?: number;
  private urgent = false;
  private rested = 0;
  private generation = 0;
  private pending = false;
  private busy = false;
  private started = 0;
  private totalled = 0;

  constructor(
    private readonly refresh: () => void,
    private readonly gap = (): number => PASSIVE_FLOOR_MS
  ) {}

  /** A new directory loads itself when it attaches. */
  markRead(): void {
    this.cancel();
    this.started = Date.now();
  }

  /**
   * Whether the read under way should also renew totals and statistics, which
   * cost more than rows. News somebody waits for reads rows often, but renews
   * totals no sooner than `PASSIVE_FLOOR_MS`; a later read then catches up.
   * Call this inside `run`, after `begin`.
   */
  totals(passive: boolean): boolean {
    if (passive && Date.now() - this.totalled < PASSIVE_FLOOR_MS) {
      this.request();
      return false;
    }
    this.totalled = Date.now();
    return true;
  }

  /** Hold passive reads back until this one settles. */
  async run<T>(read: () => Promise<T>): Promise<T> {
    const finish = this.begin();
    try {
      return await read();
    } finally {
      finish();
    }
  }

  /** An explicit read replaces queued activity, even during a scope change. */
  begin(): () => void {
    this.markRead();
    this.busy = true;
    const generation = this.generation;
    return () => {
      if (generation !== this.generation) return;
      this.busy = false;
      const now = Date.now();
      this.rested = now + Math.min(now - this.started, MAX_REST_MS);
      this.schedule();
    };
  }

  /**
   * Leave this scope: the page goes away or shows somebody else's data. The
   * next scope starts fresh, so nothing the old one cost delays its reads.
   */
  reset(): void {
    this.cancel();
    this.started = this.rested = this.totalled = 0;
  }

  /** Drop what is queued. The rest after a slow read of this scope stays. */
  private cancel(): void {
    this.generation++;
    this.pending = this.busy = false;
    this.urgent = false;
    window.clearTimeout(this.timer);
    this.timer = undefined;
    document.removeEventListener('visibilitychange', this.returned);
  }

  request = (): void => {
    this.pending = true;
    this.schedule();
  };

  /** Somebody is waiting for this news: use the shorter gap. */
  prompt = (): void => {
    this.pending = true;
    if (!this.urgent) {
      this.urgent = true;
      window.clearTimeout(this.timer);
      this.timer = undefined;
    }
    this.schedule();
  };

  /** Count the gap again for the tab as it is now, seen or not. */
  private returned = (): void => {
    window.clearTimeout(this.timer);
    this.timer = undefined;
    this.schedule();
  };

  private schedule = (): void => {
    if (!this.pending || this.busy || this.timer !== undefined) return;
    if (document.hidden) {
      document.addEventListener('visibilitychange', this.returned);
      // News somebody waits for still reaches a background tab, slowly.
      if (!this.urgent) return;
    } else document.removeEventListener('visibilitychange', this.returned);
    const gap = this.urgent && !document.hidden ? PROMPT_FLOOR_MS : this.gap();
    this.timer = window.setTimeout(
      () => {
        this.timer = undefined;
        if (document.hidden && !this.urgent) return this.schedule();
        document.removeEventListener('visibilitychange', this.returned);
        this.pending = false;
        this.urgent = false;
        this.refresh();
      },
      Math.max(250, Math.max(this.started + gap, this.rested) - Date.now())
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
