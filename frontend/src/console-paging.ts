import {
  type ConsoleQuery,
  type SavedRead,
  aheadOfVisit,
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
  /**
   * The count, when the loaded pages already state it. The pager then waits
   * for the first page and asks for a count only if this returns nothing.
   */
  counted?(pages: readonly CursorPage<Row>[]): ConsoleCount | undefined;
  /** The page cannot wait for its rows to learn the count on a first read. */
  countFirst?: boolean;
  /**
   * The first page without its slow columns, in the same order. It only fills
   * the wait of a first visit: it is never cached, and the page replaces it.
   */
  preview?(limit: number, signal: AbortSignal): Promise<readonly Row[]>;
}

interface Block<Row> extends CursorPage<Row> {
  cursor: string | null;
  savedAt: number;
}

/** Read a list's first page into the cache before its page opens. */
export async function primePage<Row>(
  cache: ConsoleReadCache,
  query: Omit<ConsoleQuery, 'cursor'>,
  source: Pick<CursorSource<Row>, 'page'>
): Promise<void> {
  const first = { ...query, cursor: null };
  if (cache.disposed || cache.peek(first)) return;
  await cache.read(
    first,
    aheadOfVisit((signal) => source.page(null, CONSOLE_PAGE_SIZE, signal))
  ).refresh;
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
  /**
   * A row somebody is reading or writing about stays in its place when the
   * server no longer lists it. The page then says what became of it.
   */
  keep?(row: Row): boolean;
  /** Rows on screen that the server no longer lists. */
  private kept = new Map<string, Row>();
  count?: ConsoleCount;
  private loadingKind?: 'refresh' | 'append';
  private inflight?: Promise<void>;
  /** Bumped by every requested read, so a passive one never lands on top. */
  private passive = 0;
  private revalidating?: Promise<void>;
  pageFailed = false;
  pageTimedOut = false;
  countFailed = false;
  /** The rows on screen are a preview: their slow columns are not read yet. */
  partial = false;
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
    return this.blocks.length > 0 || this.partial;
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
    this.partial = false;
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
    this.rows = this.withKept(Array.from(byId.values()), byId);
    this.partial = false;
    this.changed();
  }

  /** Put each kept row back after the row it followed. */
  private withKept(rows: Row[], listed: ReadonlyMap<string, Row>): Row[] {
    const before = this.rows;
    const kept = new Map<string, Row>();
    before.forEach((row, index) => {
      if (listed.has(row.id) || !this.keep?.(row)) return;
      let at = 0;
      for (let i = index - 1; i >= 0 && !at; i--)
        at = rows.findIndex((other) => other.id === before[i].id) + 1;
      // A copy: the cached page still holds the row as the server sent it.
      const own = this.kept.get(row.id) ?? { ...row };
      kept.set(row.id, own);
      rows.splice(at, 0, own);
    });
    this.kept = kept;
    return rows;
  }

  /** Whether the server stopped listing a row that is still on screen. */
  isKept(id: string): boolean {
    return this.kept.has(id);
  }

  /** Say what became of a kept row. */
  settleKept(id: string, change: Partial<Row>): void {
    const row = this.kept.get(id);
    if (!row) return;
    const next = { ...row, ...change };
    this.kept.set(id, next);
    this.rows = this.rows.map((other) => (other.id === id ? next : other));
    this.changed();
  }

  /** Names first. A failure here is silent: the page itself reports it. */
  private async readPreview(generation: number): Promise<void> {
    const rows = await this.source.preview!(
      CONSOLE_PAGE_SIZE,
      this.lifetime.signal
    ).catch(() => undefined);
    if (!rows?.length || generation !== this.generation || this.blocks.length)
      return;
    this.rows = [...rows];
    this.partial = true;
    this.changed();
  }

  private get countKey(): Omit<ConsoleQuery, 'cursor'> {
    return { ...this.query, resource: this.query.resource + '.count' };
  }

  private loadCount(
    generation: number,
    known?: ConsoleCount,
    quiet = false
  ): Promise<void> {
    const count = this.cache.read(
      this.countKey,
      (signal) => (known ? Promise.resolve(known) : this.source.count(signal)),
      this.lifetime.signal
    );
    if (count.hit) {
      this.count = count.hit.value;
      this.countTime = count.hit.savedAt;
    }
    // A passive renewal keeps the confirmed total up until the next arrives.
    if (!quiet) this.countFailed = this.countConfirmed = false;
    return count.refresh.then(
      (value) => {
        if (generation !== this.generation) return;
        this.count = value;
        this.countConfirmed = true;
        this.countFailed = false;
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
    const { counted } = this.source;
    const first = !counted || !!this.source.countFirst;
    if (first) void this.loadCount(generation);
    else {
      const saved = this.cache.peek<ConsoleCount>(this.countKey);
      if (saved) {
        this.count = saved.value;
        this.countTime = saved.savedAt;
      }
      this.countFailed = this.countConfirmed = false;
    }
    if (!this.blocks.length) {
      let cursor: string | null = null;
      do {
        const hit: SavedRead<CursorPage<Row>> | undefined = this.cache.peek<
          CursorPage<Row>
        >({ ...this.query, cursor });
        if (!hit || this.blocks.some((b) => b.cursor === cursor)) break;
        this.blocks.push({ ...hit.value, cursor, savedAt: hit.savedAt });
        cursor = hit.value.nextCursor;
      } while (cursor != null);
      if (this.blocks.length || !this.partial) this.publish();
      if (!this.blocks.length && this.source.preview)
        void this.readPreview(generation);
    }
    // A fresh first page can mint a new snapshot cursor. On Back keep the
    // existing chain and revalidate its last page against the original snapshot.
    const run = this.load(
      keepSnapshot ? Math.max(0, this.blocks.length - 1) : 0,
      generation
    );
    if (counted && !first)
      void run.then(() => {
        if (generation !== this.generation || this.cache.disposed) return;
        void this.loadCount(
          generation,
          this.pageFailed ? undefined : counted.call(this.source, this.blocks)
        );
      });
    return run;
  }

  /**
   * Re-read the loaded pages because something changed elsewhere. This never
   * aborts or overlaps a read in flight and leaves the count alone. The rows
   * stay on screen until all of it has arrived. A read the person asks for
   * goes first: a new query or a refresh replaces this one, and after Load
   * more or Retry it runs again, because those keep the older rows.
   *
   * @param totals Also renew the count, without hiding the one on screen.
   */
  revalidate(totals = false): Promise<void> {
    if (this.cache.disposed || this.lifetime.signal.aborted)
      return Promise.resolve();
    if (this.revalidating) return this.revalidating;
    if (!this.loading && !this.blocks.length) return this.refresh();
    const run = this.rereadAfterLoad(totals).finally(() => {
      if (this.revalidating === run) this.revalidating = undefined;
    });
    this.revalidating = run;
    return run;
  }

  private rereadAfterLoad(totals: boolean): Promise<void> {
    return this.afterLoad(() => this.reread(totals));
  }

  /** Read passively once no requested read is under way, or again after it. */
  private async afterLoad(read: () => Promise<boolean>): Promise<void> {
    const { generation } = this;
    do {
      while (this.loading && generation === this.generation)
        await this.settled();
      if (generation !== this.generation || this.cache.disposed) return;
      // The first page failed. Only the person's Retry asks for it again.
      if (!this.blocks.length) return;
    } while (!(await read()));
  }

  /** @returns Whether nothing took its place meanwhile. */
  private async reread(totals: boolean): Promise<boolean> {
    const token = ++this.passive;
    const { generation } = this;
    const current = (): boolean =>
      token === this.passive && generation === this.generation;
    const blocks: Block<Row>[] = [];
    try {
      // Follow the new cursors: rows can have moved between the pages.
      let cursor: string | null = null;
      do {
        const page: CursorPage<Row> = await this.cache.read(
          { ...this.query, cursor },
          (signal) => this.source.page(cursor, CONSOLE_PAGE_SIZE, signal),
          this.lifetime.signal
        ).refresh;
        if (!current()) return false;
        if (
          blocks.some(
            (block) =>
              block.cursor === page.nextCursor && page.nextCursor !== null
          )
        )
          throw new Error('Repeated page cursor');
        blocks.push({ ...page, cursor, savedAt: Date.now() });
        cursor = page.nextCursor;
      } while (cursor !== null && blocks.length < this.blocks.length);
      this.blocks = blocks;
      this.pageFailed = this.pageTimedOut = false;
      const known = this.source.counted?.(blocks);
      // A source that can state its count says when it needs a new one.
      if (known || totals || this.source.counted)
        void this.loadCount(generation, known, true);
      this.publish();
    } catch (error) {
      if (!current()) return false;
      this.pageTimedOut = (error as { status?: number } | null)?.status === 504;
      this.pageFailed = true;
      this.failedStart = 0;
      this.changed();
    }
    return true;
  }

  /**
   * Update the loaded rows where they stand. For a list that is read and not
   * worked off: its rows keep their order while the server's order moves on.
   *
   * @returns How many rows the server lists before the last loaded one that
   *   are not loaded. Nothing when the pages could not be read.
   */
  async renew(): Promise<number | undefined> {
    let arrived: number | undefined;
    await this.afterLoad(async () => {
      const token = ++this.passive;
      const { generation } = this;
      const fresh = await this.readUntilFound().catch(() => undefined);
      if (token !== this.passive || generation !== this.generation)
        return false;
      if (fresh) arrived = this.updateInPlace(fresh);
      return true;
    });
    return arrived;
  }

  /** The server's pages from the top, until they held every loaded row. */
  private async readUntilFound(): Promise<Row[]> {
    const missing = new Set(this.rows.map((row) => row.id));
    const rows: Row[] = [];
    let cursor: string | null = null;
    // One page more than is loaded: new rows push the last ones down.
    for (let left = this.blocks.length; left >= 0 && missing.size; left--) {
      const page: CursorPage<Row> = await this.source.page(
        cursor,
        CONSOLE_PAGE_SIZE,
        this.lifetime.signal
      );
      rows.push(...page.items);
      for (const row of page.items) missing.delete(row.id);
      cursor = page.nextCursor;
      if (cursor === null) break;
    }
    return rows;
  }

  private updateInPlace(fresh: readonly Row[]): number {
    const byId = new Map(fresh.map((row) => [row.id, row]));
    const loaded = new Set(this.rows.map((row) => row.id));
    for (const row of this.blocks.flatMap((block) => block.items))
      Object.assign(row, byId.get(row.id));
    this.rows = [...this.rows];
    this.changed();
    let last = fresh.length;
    while (last > 0 && !loaded.has(fresh[last - 1].id)) last--;
    // Without any loaded row, everything read is new.
    return fresh
      .slice(0, last || fresh.length)
      .filter((row) => !loaded.has(row.id)).length;
  }

  /** Show a change a live message already describes. */
  patch(id: string, change: (row: Row) => void): boolean {
    const rows = this.blocks
      .flatMap((block) => block.items)
      .filter((row) => row.id === id);
    rows.forEach(change);
    if (rows.length) {
      // A new list for the table. The rows keep their identity.
      this.rows = [...this.rows];
      this.changed();
    }
    return rows.length > 0;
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
    this.passive++;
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
