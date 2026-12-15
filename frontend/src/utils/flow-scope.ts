/** Retry empty tracker sync results without overlapping requests or polling forever. */
export class FlowScope<T> {
  private timer?: number;
  private generation = 0;
  private resume?: () => void;
  private key?: string;

  constructor(
    private publish: (
      rows: T[],
      state: 'loading' | 'ready' | 'empty' | 'failed'
    ) => void
  ) {}

  stop(): void {
    this.generation++;
    this.key = undefined;
    window.clearTimeout(this.timer);
    if (this.resume)
      document.removeEventListener('visibilitychange', this.resume);
    this.resume = undefined;
  }

  async load(
    key: string | undefined,
    fetchRows: (key: string) => Promise<T[]>
  ): Promise<void> {
    if (key === this.key) return;
    this.stop();
    this.key = key;
    this.publish([], key ? 'loading' : 'ready');
    if (!key) return;
    const generation = this.generation;
    const delays = [2000, 4000, 8000, 16000];
    const retry = () => {
      if (generation !== this.generation || document.hidden) return;
      document.removeEventListener('visibilitychange', retry);
      this.resume = undefined;
      void attempt();
    };
    const attempt = async (): Promise<void> => {
      try {
        const rows = await fetchRows(key);
        if (generation !== this.generation) return;
        const delay = delays.shift();
        if (rows.length || !delay) {
          this.publish(rows, rows.length ? 'ready' : 'empty');
          return;
        }
        this.timer = window.setTimeout(() => {
          if (document.hidden) {
            this.resume = retry;
            document.addEventListener('visibilitychange', retry);
          } else retry();
        }, delay);
      } catch {
        if (generation === this.generation) this.publish([], 'failed');
      }
    };
    await attempt();
  }
}
