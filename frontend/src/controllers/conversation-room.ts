import type { ReactiveController, ReactiveControllerHost } from 'lit';

/** Less than this is not a readable conversation. The page scrolls instead. */
const LEAST_PX = 160;
/** Enough of a held request to show what it is and its buttons. */
const REQUEST_PX = 200;

export interface ConversationParts {
  /** Holds the conversation and everything under it, down to the box. */
  reader: HTMLElement;
  /** The conversation. It takes its height from `--session-room`. */
  conversation: HTMLElement & {
    /** Left out by a view that opens at its start, newest first. */
    readonly following?: boolean;
    readonly box: HTMLElement | null;
  };
  /** The message box, which sticks to the end of the page area. */
  dock: HTMLElement;
  /** A request that waits for this person, between the two. */
  request?: () => HTMLElement | null | undefined;
}

function scrollPort(element: Element): HTMLElement {
  for (let node: Node | null = element; node;) {
    if (
      node instanceof HTMLElement &&
      /auto|scroll/.test(getComputedStyle(node).overflowY)
    )
      return node;
    node =
      (node instanceof Element && node.assignedSlot) ||
      (node.parentNode instanceof ShadowRoot
        ? node.parentNode.host
        : node.parentNode);
  }
  return document.documentElement;
}

/**
 * Gives a conversation the height that is left above its message box.
 *
 * The box sticks to the end of the page area and can grow: a longer draft, an
 * attachment, a notice. The header above and a held request below take their
 * part too. So the height is measured, and measured again when any of them
 * changes. Where too little is left, the conversation keeps a readable height
 * and the page scrolls to its end while the reader follows it.
 */
export class ConversationRoom implements ReactiveController {
  private parts: ConversationParts | null = null;
  private port: HTMLElement | null = null;
  private observer?: ResizeObserver;
  private frame = 0;
  /** The person looks at the newest end, so a change must not hide it. */
  private atEnd = true;
  private top = 0;
  /** Where the conversation starts on the screen. */
  private start = 0;
  private request: HTMLElement | null = null;

  constructor(
    private readonly host: ReactiveControllerHost,
    private readonly find: () => ConversationParts | null
  ) {
    this.host.addController(this);
  }

  hostConnected(): void {
    window.visualViewport?.addEventListener('resize', this.schedule);
    window.visualViewport?.addEventListener('scroll', this.schedule);
  }

  hostDisconnected(): void {
    window.visualViewport?.removeEventListener('resize', this.schedule);
    window.visualViewport?.removeEventListener('scroll', this.schedule);
    this.release();
  }

  hostUpdated(): void {
    const parts = this.find();
    if (
      parts?.conversation !== this.parts?.conversation ||
      parts?.dock !== this.parts?.dock
    ) {
      this.release();
      if (parts) {
        this.port = scrollPort(parts.reader);
        this.port.addEventListener('scroll', this.onScroll, { passive: true });
        this.observer = new ResizeObserver(this.schedule);
        for (const part of [this.port, parts.reader, parts.dock])
          this.observer.observe(part);
        // The header is not ours. Whatever it does moves the reader's host.
        const frame = parts.reader.assignedSlot?.getRootNode();
        if (frame instanceof ShadowRoot) this.observer.observe(frame.host);
      }
    }
    this.parts = parts;
    if (parts) this.schedule();
  }

  private release(): void {
    // The next view in the same reader may have no box under it.
    for (const name of ['room', 'dock', 'keyboard'])
      this.parts?.reader.style.removeProperty(`--session-${name}`);
    cancelAnimationFrame(this.frame);
    this.frame = 0;
    this.observer?.disconnect();
    this.observer = undefined;
    this.port?.removeEventListener('scroll', this.onScroll);
    this.port = this.parts = this.request = null;
    this.atEnd = true;
    this.top = 0;
  }

  /** Setting a height inside a resize callback would resize what it observes. */
  private readonly schedule = (): void => {
    this.frame ||= requestAnimationFrame(() => {
      this.frame = 0;
      this.measure();
    });
  };

  private readonly onScroll = (): void => {
    const { top, start } = this;
    this.locate();
    // Late layout can hide the end as well. Only scrolling up means leaving.
    // A header that folds lowers the position too, but then the browser does
    // it to hold the text where it is.
    if (this.hidden() <= 1) this.atEnd = true;
    else if (this.top < top && this.start > start + 0.5) this.atEnd = false;
  };

  private locate(): void {
    this.top = this.port?.scrollTop ?? 0;
    this.start = this.parts?.conversation.box?.getBoundingClientRect().top ?? 0;
  }

  /** Pixels of the newest end that are below the top of the box. */
  private hidden(): number {
    const box = this.parts?.conversation.box;
    if (!box || !this.parts) return 0;
    const request = this.parts.request?.()?.getBoundingClientRect();
    const end = request?.height
      ? request.top + Math.min(request.height, REQUEST_PX)
      : box.getBoundingClientRect().bottom;
    return end - this.parts.dock.getBoundingClientRect().top;
  }

  /** How much of the page area an on-screen keyboard lies over. */
  private keyboard(bottom: number): number {
    const view = window.visualViewport;
    if (!view || view.scale > 1.01) return 0;
    return Math.max(0, bottom - view.offsetTop - view.height);
  }

  private measure(): void {
    const { parts, port } = this;
    const box = parts?.conversation.box;
    if (!parts || !port || !box || !parts.dock.offsetHeight) return;
    const page = port === document.documentElement;
    const area = port.getBoundingClientRect();
    const top = page ? 0 : area.top + port.clientTop;
    const height = port.clientHeight;
    const keyboard = this.keyboard(top + height);
    const start = box.getBoundingClientRect().top;
    // The box is the last thing in the reader, so this is independent of
    // where it sticks now. The reader ends with the space for the keyboard.
    const below =
      parts.reader.getBoundingClientRect().bottom -
      parseFloat(getComputedStyle(parts.reader).paddingBottom) -
      box.getBoundingClientRect().bottom;
    const room = Math.floor(
      height -
        parseFloat(getComputedStyle(port).paddingBottom) -
        keyboard -
        (start - top + port.scrollTop) -
        below
    );
    const { style } = parts.reader;
    style.setProperty('--session-room', Math.max(LEAST_PX, room) + 'px');
    style.setProperty('--session-dock', parts.dock.offsetHeight + 'px');
    style.setProperty('--session-keyboard', Math.ceil(keyboard) + 'px');

    const request = parts.request?.() ?? null;
    if (request && request !== this.request) this.atEnd = true;
    this.request = request;
    if (this.atEnd && parts.conversation.following) {
      const hidden = this.hidden();
      if (hidden > 1) port.scrollTop += Math.ceil(hidden);
    }
    this.locate();
  }
}
