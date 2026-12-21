import {
  type ConsoleQuery,
  type SavedRead,
  ConsoleReadCache,
} from './console-read-cache';

export const CONSOLE_PAGE_SIZE = 50;

export interface CursorPage<Row> {
  items: readonly Row[];
  nextCursor: string | null;
}

export interface ConsoleCount {
  matched: number;
  total: number;
  /** The server stopped counting at `matched`; more rows match. */
  matched_more?: boolean;
  /** The server stopped counting at `total`; the window holds more. */
  total_more?: boolean;
}

/** "1,234 results", "45 of 1,234 results" or "More than 10,000 results". */
export function countLabel(count: ConsoleCount): string {
  const n = (value: number, more?: boolean) =>
    (more ? 'more than ' : '') + value.toLocaleString();
  const text =
    count.matched === count.total && !!count.matched_more === !!count.total_more
      ? n(count.total, count.total_more) + ' results'
      : n(count.matched, count.matched_more) +
        ' of ' +
        n(count.total, count.total_more) +
        ' results';
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** Bind both reads to the same authorized predicate and stable server order. */
export interface CursorSource<Row> {
  page(
    cursor: string | null,
    limit: number,
    signal: AbortSignal
  ): Promise<CursorPage<Row>>;
  count(signal: AbortSignal): Promise<ConsoleCount>;
}

interface Block<Row> extends CursorPage<Row> {
  cursor: string | null;
  savedAt: number;
}

/** A page chain and a separately settling count for one query. */
export class ConsolePager<Row extends { id: string }> {
  private blocks: Block<Row>[] = [];
  private generation = 0;
  private readonly lifetime = new AbortController();
  private failedStart = 0;
  private countTime?: number;
  private readonly unsubscribe: () => void;
  rows: Row[] = [];
  count?: ConsoleCount;
  private loadingKind?: 'refresh' | 'append';
  private inflight?: Promise<void>;
  pageFailed = false;
  pageTimedOut = false;
  countFailed = false;
  /** A cached total may describe the list before current authorization arrives. */
  countConfirmed = false;

  constructor(
    private readonly cache: ConsoleReadCache,
    private readonly query: Omit<ConsoleQuery, 'cursor'>,
    private readonly source: CursorSource<Row>,
    private readonly changed: () => void
  ) {
    this.unsubscribe = cache.disposed
      ? () => {}
      : cache.onDispose(() => this.reset());
  }

  /** Keep response metadata available even for a page with no rows. */
  get pages(): readonly CursorPage<Row>[] {
    return this.blocks;
  }

  get ready(): boolean {
    return this.blocks.length > 0;
  }
  get loading(): boolean {
    return this.loadingKind !== undefined;
  }
  /** Revalidating a cached cursor does not add a page. */
  get loadingMore(): boolean {
    return this.loadingKind === 'append';
  }
  get hasMore(): boolean {
    return this.blocks[this.blocks.length - 1]?.nextCursor != null;
  }
  get staleSince(): number | undefined {
    return this.pageFailed
      ? this.blocks[0]?.savedAt
      : this.countFailed
        ? this.countTime
        : undefined;
  }

  private reset(): void {
    this.generation++;
    this.lifetime.abort();
    this.blocks = [];
    this.rows = [];
    this.count = undefined;
    this.countConfirmed = false;
    this.loadingKind = undefined;
    this.changed();
  }

  disconnect(): void {
    this.unsubscribe();
    this.reset();
  }

  private publish(): void {
    const byId = new Map<string, Row>();
    for (const block of this.blocks) {
      for (const row of block.items)
        if (!byId.has(row.id)) byId.set(row.id, row);
    }
    this.rows = Array.from(byId.values());
    this.changed();
  }

  private loadCount(generation: number): Promise<void> {
    const countKey = {
      ...this.query,
      resource: this.query.resource + '.count',
    };
    const count = this.cache.read(
      countKey,
      (signal) => this.source.count(signal),
      this.lifetime.signal
    );
    if (count.hit) {
      this.count = count.hit.value;
      this.countTime = count.hit.savedAt;
    }
    this.countFailed = false;
    this.countConfirmed = false;
    return count.refresh.then(
      (value) => {
        if (generation !== this.generation) return;
        this.count = value;
        this.countConfirmed = true;
        this.countTime = Date.now();
        this.changed();
      },
      () => {
        if (generation !== this.generation) return;
        this.countFailed = true;
        this.changed();
      }
    );
  }

  /** Reuse the complete cached chain on Back, including the reader's page. */
  refresh(keepSnapshot = false): Promise<void> {
    if (this.cache.disposed || this.lifetime.signal.aborted)
      return Promise.resolve();
    const generation = ++this.generation;
    void this.loadCount(generation);
    if (!this.ready) {
      let cursor: string | null = null;
      do {
        const hit: SavedRead<CursorPage<Row>> | undefined = this.cache.peek<
          CursorPage<Row>
        >({ ...this.query, cursor });
        if (!hit || this.blocks.some((b) => b.cursor === cursor)) break;
        this.blocks.push({ ...hit.value, cursor, savedAt: hit.savedAt });
        cursor = hit.value.nextCursor;
      } while (cursor != null);
      this.publish();
    }
    // A fresh first page can mint a new snapshot cursor. On Back keep the
    // existing chain and revalidate its last page against the original snapshot.
    return this.load(
      keepSnapshot ? Math.max(0, this.blocks.length - 1) : 0,
      generation
    );
  }

  retry(): Promise<void> {
    if (this.cache.disposed || this.lifetime.signal.aborted)
      return Promise.resolve();
    const count = this.countFailed && this.loadCount(this.generation);
    if (this.pageFailed && !this.loading)
      return this.load(this.failedStart, this.generation);
    return count || Promise.resolve();
  }

  loadMore(): Promise<void> {
    if (this.loading || !this.hasMore || this.cache.disposed)
      return Promise.resolve();
    return this.load(this.blocks.length, this.generation);
  }

  /** Resolves when the page read in flight, if any, has settled. */
  settled(): Promise<void> {
    return this.inflight ?? Promise.resolve();
  }

  private load(start: number, generation: number): Promise<void> {
    const run = this.read(start, generation).finally(() => {
      if (this.inflight === run) this.inflight = undefined;
    });
    this.inflight = run;
    return run;
  }

  /** A changed continuation invalidates its suffix, even if it is still cached. */
  private async read(start: number, generation: number): Promise<void> {
    this.loadingKind =
      start > 0 && start === this.blocks.length ? 'append' : 'refresh';
    this.pageFailed = false;
    this.pageTimedOut = false;
    this.changed();
    try {
      const length = Math.max(this.blocks.length, start + 1);
      const blocks = this.blocks.slice(0, start);
      const seen = new Set(blocks.map((block) => block.cursor));
      for (let index = start; index < length; index++) {
        const cursor = index === 0 ? null : this.blocks[index - 1].nextCursor;
        if (index && blocks[index - 1].nextCursor !== cursor) break;
        const page = await this.cache.read(
          { ...this.query, cursor },
          (signal) => this.source.page(cursor, CONSOLE_PAGE_SIZE, signal),
          this.lifetime.signal
        ).refresh;
        if (generation !== this.generation) return;
        seen.add(cursor);
        if (page.nextCursor !== null && seen.has(page.nextCursor)) {
          throw new Error('Repeated page cursor');
        }
        blocks.push({ ...page, cursor, savedAt: Date.now() });
      }
      this.blocks = blocks;
      this.publish();
    } catch (error) {
      if (generation === this.generation) {
        this.pageTimedOut =
          (error as { status?: number } | null)?.status === 504;
        this.pageFailed = true;
        this.failedStart = start;
      }
    } finally {
      if (generation === this.generation) {
        this.loadingKind = undefined;
        this.changed();
      }
    }
  }
}
