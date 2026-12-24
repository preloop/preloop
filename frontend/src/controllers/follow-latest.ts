import type { ReactiveController, ReactiveControllerHost } from 'lit';

/** This close to the newest end counts as having reached it. */
const REACHED_PX = 24;
/** A key or a touch explains a scroll that starts this soon after it. */
const GESTURE_MS = 400;
/** Moving the pointer this far with the button held is selecting text. */
const SELECT_PX = 4;

const EDITABLE = 'input, textarea, select, [contenteditable]';
const TOGGLES = 'summary, [aria-expanded]';
const PRESSABLE = `button, a[href], sl-button, sl-icon-button, ${EDITABLE}, ${TOGGLES}`;

export interface FollowLatestOptions {
  /** The scrolling box, looked up again after every render. */
  container: () => HTMLElement | null | undefined;
  /**
   * Where the newest item is. Defaults to the end. Arrivals at the start
   * never move a box that shows its start, so there nothing needs pinning and
   * every move away was asked for.
   */
  edge?: 'end' | 'start';
  /** False while newer items exist that the box does not hold yet. */
  canResume?: () => boolean;
  /** Runs just before following ends, to freeze what the box shows. */
  onPause?: () => void;
  /** Runs when following starts again, by the reader's scroll or a button. */
  onResume?: () => void;
  /** Identifies the newest item, so `newSince` can count later arrivals. */
  newest?: () => string | undefined;
}

/**
 * Keeps a live log at its newest item until the person looks elsewhere.
 *
 * Only a person ends following: wheel, touch, keys, a scrollbar drag, a text
 * selection, or opening an item that does not fit. A scroll position alone
 * never does. A large arrival, late layout, a resize or a replaced box all
 * leave the position far from the end for a moment, and that looks exactly
 * like somebody scrolling away. Those are answered by going back to the end
 * before the next paint. Scrolling back to the end, or `resume()`, follows
 * again.
 *
 * Wrap the items of a long list in one `data-follow-content` element so a
 * single element is observed for growth; otherwise every child is.
 */
export class FollowLatest implements ReactiveController {
  private isFollowing = true;
  private isAway = false;
  private mark?: string;
  private box: HTMLElement | null = null;
  private observed = new Set<Element>();
  private observer?: ResizeObserver;
  private top = 0;
  private height = 0;
  private gap = 0;
  private pinNext = true;
  private resizing = false;
  private pressed: { x: number; y: number; text: boolean } | null = null;
  private touchY: number | null = null;
  private gestureAt = -Infinity;
  private toggledAt = -Infinity;

  constructor(
    private readonly host: ReactiveControllerHost,
    private readonly options: FollowLatestOptions
  ) {
    host.addController(this);
  }

  get following(): boolean {
    return this.isFollowing;
  }

  /** True while the newest item is out of view because following is paused. */
  get away(): boolean {
    return !this.isFollowing && this.isAway;
  }

  /** Stop following and leave the box exactly where it is. */
  pause(): void {
    if (!this.isFollowing) return;
    this.options.onPause?.();
    this.mark = this.options.newest?.();
    this.isFollowing = false;
    if (this.box) this.box.style.removeProperty('overflow-anchor');
    this.measure();
    this.render();
  }

  /** Go to the newest item and follow. Never animated: it must not lag. */
  resume(): void {
    const paused = !this.isFollowing;
    this.isFollowing = true;
    this.mark = undefined;
    this.pinNext = true;
    this.toggledAt = -Infinity;
    if (paused) this.options.onResume?.();
    this.pin();
    this.host.requestUpdate();
  }

  toggle(): void {
    if (this.isFollowing) this.pause();
    else this.resume();
  }

  /** Items that arrived after following was paused. */
  newSince<T>(items: readonly T[], key: (item: T) => string): number {
    if (this.isFollowing || this.mark === undefined) return 0;
    for (let i = items.length - 1; i >= 0; i--)
      if (key(items[i]) === this.mark) return items.length - 1 - i;
    return 0;
  }

  /** Run a scroll made by the page, which never changes the follow state. */
  move(scroll: () => void): void {
    scroll();
    this.measure();
  }

  hostConnected(): void {
    window.addEventListener('pointerup', this.release, true);
    window.addEventListener('mouseup', this.release, true);
    window.addEventListener('pointercancel', this.release, true);
    window.addEventListener('blur', this.release);
    this.bind();
  }

  hostDisconnected(): void {
    window.removeEventListener('pointerup', this.release, true);
    window.removeEventListener('mouseup', this.release, true);
    window.removeEventListener('pointercancel', this.release, true);
    window.removeEventListener('blur', this.release);
    this.unbind();
  }

  hostUpdated(): void {
    this.bind();
    if (this.pinNext && this.isFollowing && this.box) {
      this.pinNext = false;
      this.pin();
    }
  }

  private bind(): void {
    const box = this.options.container() ?? null;
    if (box !== this.box) {
      this.unbind();
      this.box = box;
      if (box) {
        const passive = { passive: true };
        box.addEventListener('scroll', this.onScroll, passive);
        box.addEventListener('wheel', this.onWheel, passive);
        box.addEventListener('touchstart', this.onTouch, passive);
        box.addEventListener('touchmove', this.onTouch, passive);
        box.addEventListener('keydown', this.onKey);
        box.addEventListener('pointerdown', this.onPress);
        // A press on the scrollbar itself only fires mousedown in Chromium.
        box.addEventListener('mousedown', this.onPress);
        box.addEventListener('pointermove', this.onDrag, passive);
        box.addEventListener('click', this.onClick, true);
        // A replaced box starts at the top. Put a paused reader back.
        if (!this.isFollowing && this.top && !box.scrollTop)
          box.scrollTop = this.top;
        this.observer = new ResizeObserver(this.onResize);
        this.observer.observe(box);
      }
    }
    if (!box) return;
    const content = box.querySelector(':scope > [data-follow-content]');
    const wanted = new Set<Element>(content ? [content] : box.children);
    for (const element of this.observed)
      if (!wanted.has(element)) {
        this.observer?.unobserve(element);
        this.observed.delete(element);
      }
    for (const element of wanted)
      if (!this.observed.has(element)) {
        this.observer?.observe(element);
        this.observed.add(element);
      }
  }

  private unbind(): void {
    const box = this.box;
    this.observer?.disconnect();
    this.observer = undefined;
    this.observed.clear();
    this.box = null;
    this.pressed = null;
    this.touchY = null;
    if (!box) return;
    box.removeEventListener('scroll', this.onScroll);
    box.removeEventListener('wheel', this.onWheel);
    box.removeEventListener('touchstart', this.onTouch);
    box.removeEventListener('touchmove', this.onTouch);
    box.removeEventListener('keydown', this.onKey);
    box.removeEventListener('pointerdown', this.onPress);
    box.removeEventListener('mousedown', this.onPress);
    box.removeEventListener('pointermove', this.onDrag);
    box.removeEventListener('click', this.onClick, true);
  }

  /** Rendering inside a resize callback could resize what is observed. */
  private render(): void {
    if (this.resizing) requestAnimationFrame(() => this.host.requestUpdate());
    else this.host.requestUpdate();
  }

  private get atStart(): boolean {
    return this.options.edge === 'start';
  }

  private distance(box: HTMLElement): number {
    return this.atStart
      ? box.scrollTop
      : box.scrollHeight - box.scrollTop - box.clientHeight;
  }

  private measure(): void {
    const box = this.box;
    if (!box) return;
    this.top = box.scrollTop;
    this.height = box.scrollHeight;
    this.gap = this.distance(box);
    const away = this.gap > REACHED_PX;
    if (away !== this.isAway) {
      this.isAway = away;
      if (!this.isFollowing) this.render();
    }
  }

  private pin(): void {
    const box = this.box;
    if (!box) return;
    // The browser would hold an older row in place against us.
    box.style.setProperty('overflow-anchor', 'none');
    box.scrollTop = this.atStart ? 0 : box.scrollHeight;
    this.measure();
  }

  private readonly onResize = (): void => {
    this.resizing = true;
    this.resized();
    this.resizing = false;
  };

  private resized(): void {
    const box = this.box;
    // A hidden tab panel has no size; it is measured again when shown.
    if (!box || !box.clientHeight) return;
    if (!this.isFollowing) {
      this.measure();
      return;
    }
    if (this.atStart) return;
    if (
      performance.now() - this.toggledAt < GESTURE_MS &&
      this.distance(box) > REACHED_PX
    ) {
      // They opened something to read. Do not pull it away.
      this.pause();
      return;
    }
    this.pin();
  }

  private readonly onScroll = (): void => {
    const box = this.box;
    if (!box) return;
    const moved = box.scrollTop - this.top;
    const shrank = box.scrollHeight < this.height;
    const before = this.gap;
    const gap = this.distance(box);
    const awayward = this.atStart ? moved > 0 : moved < 0;
    if (this.isFollowing) {
      if (gap <= 1) this.measure();
      else if (awayward && !shrank && (this.atStart || this.byPerson()))
        this.pause();
      else if (performance.now() - this.toggledAt >= GESTURE_MS) this.pin();
      return;
    }
    this.measure();
    if (
      moved &&
      !awayward &&
      gap <= REACHED_PX &&
      gap < before &&
      (this.options.canResume?.() ?? true)
    )
      this.resume();
  };

  private byPerson(): boolean {
    return (
      this.pressed !== null || performance.now() - this.gestureAt < GESTURE_MS
    );
  }

  /** Is there anything older to scroll to? Without it a gesture is a no-op. */
  private canLeave(): boolean {
    const box = this.box;
    if (!box) return false;
    return this.atStart
      ? box.scrollHeight - box.scrollTop - box.clientHeight > 1
      : box.scrollTop > 0;
  }

  private leave(): void {
    if (this.isFollowing && this.canLeave()) this.pause();
  }

  private readonly onWheel = (event: WheelEvent): void => {
    if (event.ctrlKey || !event.deltaY) return;
    if (this.atStart ? event.deltaY < 0 : event.deltaY > 0) return;
    // A code block inside the log may take the wheel for itself.
    for (const node of event.composedPath()) {
      if (node === this.box) break;
      if (!(node instanceof HTMLElement)) continue;
      if (node.scrollHeight <= node.clientHeight + 1) continue;
      const room = this.atStart
        ? node.scrollHeight - node.scrollTop - node.clientHeight > 1
        : node.scrollTop > 0;
      if (room && /auto|scroll/.test(getComputedStyle(node).overflowY)) return;
    }
    this.leave();
  };

  private readonly onTouch = (event: TouchEvent): void => {
    const y = event.touches[0]?.clientY;
    if (y === undefined) return;
    if (event.type === 'touchmove' && this.touchY !== null) {
      this.gestureAt = performance.now();
      const pulled = this.atStart ? this.touchY - y : y - this.touchY;
      if (pulled > SELECT_PX) this.leave();
    } else this.touchY = y;
  };

  private readonly onKey = (event: KeyboardEvent): void => {
    const target = event.composedPath()[0];
    if (target instanceof Element && target.closest(EDITABLE)) return;
    // Tab may bring an older item into view; the scroll that follows tells.
    this.gestureAt = performance.now();
    if (event.defaultPrevented || event.altKey) return;
    const older = this.atStart
      ? ['PageDown', 'End', 'ArrowDown']
      : ['PageUp', 'Home', 'ArrowUp'];
    const onButton = target instanceof Element && target.closest(PRESSABLE);
    if (
      older.includes(event.key) ||
      (event.key === ' ' && !onButton && event.shiftKey !== this.atStart)
    )
      this.leave();
  };

  private readonly onPress = (event: MouseEvent): void => {
    if (event.button > 1) return;
    if ((event as PointerEvent).pointerType === 'touch') return;
    const target = event.composedPath()[0];
    const text =
      event.button === 0 &&
      target !== this.box &&
      target instanceof Element &&
      !target.closest(PRESSABLE);
    this.pressed = { x: event.clientX, y: event.clientY, text };
    // A double or triple click selects a word or a line.
    if (text && event.detail > 1) this.leave();
  };

  private readonly onDrag = (event: PointerEvent): void => {
    if (!this.pressed?.text || !(event.buttons & 1)) return;
    const { x, y } = this.pressed;
    if (Math.hypot(event.clientX - x, event.clientY - y) > SELECT_PX)
      this.leave();
  };

  private readonly onClick = (event: Event): void => {
    const toggles = event
      .composedPath()
      .some((node) => node instanceof Element && node.matches(TOGGLES));
    if (toggles) this.toggledAt = performance.now();
  };

  private readonly release = (): void => {
    if (!this.pressed) return;
    this.pressed = null;
    this.gestureAt = performance.now();
  };
}

/** "12 new lines, jump to latest", or just the way back when nothing is new. */
export function jumpToLatestLabel(count: number, noun: string): string {
  if (!count) return 'Jump to latest';
  const plural = noun.endsWith('y') ? noun.slice(0, -1) + 'ies' : noun + 's';
  return `${count} new ${count === 1 ? noun : plural}, jump to latest`;
}
