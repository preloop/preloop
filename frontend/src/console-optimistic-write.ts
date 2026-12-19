import { type ConsoleReadCache, readStatus } from './console-read-cache';

interface Write<Result> {
  key: string;
  invalidate: string[];
  /** Display pending intent and return a rollback for exactly this change. */
  pending: () => () => void;
  send: () => Promise<Result>;
  commit: (receipt: Result) => void;
  verify: () => Promise<Result>;
  refused: (error: unknown, verified?: Result) => void;
  focus?: () => void;
}

/** One pending send per decision. Unknown results must be read before retry. */
export class ConsoleWrites {
  private readonly pending = new Set<string>();
  private readonly unknown = new Set<string>();

  constructor(private readonly cache: ConsoleReadCache) {}

  busy(key: string): boolean {
    return this.pending.has(key) || this.unknown.has(key);
  }

  /** Call after a fresh server read establishes the actual state. */
  verified(key: string): void {
    this.unknown.delete(key);
  }

  async run<Result>(write: Write<Result>): Promise<void> {
    const { key } = write;
    if (this.cache.disposed || this.busy(key)) return;
    this.pending.add(key);
    try {
      const rollback = write.pending();
      let receipt: Result;
      try {
        receipt = await write.send();
      } catch (error) {
        if (this.cache.disposed) return;
        rollback();
        const status = readStatus(error);
        const refused =
          status &&
          status >= 400 &&
          status < 500 &&
          ![408, 409, 412].includes(status);
        let verified: Result | undefined;
        if (!refused) {
          this.cache.invalidate(...write.invalidate);
          this.unknown.add(key);
          try {
            const actual = await write.verify();
            if (this.cache.disposed) return;
            this.verified(key);
            verified = actual;
          } catch {
            // Keep the action blocked until a subsequent successful read.
          }
        }
        if (!this.cache.disposed) {
          if (verified !== undefined) write.commit(verified);
          write.refused(error, verified);
          write.focus?.();
        }
        return;
      }
      if (this.cache.disposed) return;
      this.cache.invalidate(...write.invalidate);
      write.commit(receipt);
    } finally {
      this.pending.delete(key);
    }
  }
}
