import type {
  LitElement,
  ReactiveController,
  ReactiveControllerHost,
} from 'lit';
import { scrollPort, viewOf } from './windowed-rows';

/** Movement below this is a row settling into its height, not a reader. */
const SETTLE = 8;

export interface NearEndOptions {
  /** What follows the last row. Without it there is nothing to load. */
  marker: () => HTMLElement | null;
  /** Whether more may be loaded now. */
  ready: () => boolean;
  load: () => void;
}

/**
 * Loads the next page of a list as its reader nears the end.
 *
 * A page is asked for one screen early. After each one the reader has to move
 * on before the next, unless the end is on the screen: rows can be sorted in
 * above the reader and leave the end as near as it was, and that must not
 * load the whole list.
 */
export class NearEnd implements ReactiveController {
  /** The furthest the end has been from the screen since the last load. */
  private furthest = -Infinity;
  private frame = 0;
  private port: HTMLElement | null = null;
  private lifetime?: AbortController;

  constructor(
    private readonly host: ReactiveControllerHost & LitElement,
    private readonly options: NearEndOptions
  ) {
    host.addController(this);
  }

  hostConnected(): void {
    this.lifetime = new AbortController();
    const { signal } = this.lifetime;
    window.addEventListener('scroll', this.check, { passive: true, signal });
    window.addEventListener('resize', this.check, { passive: true, signal });
  }

  hostDisconnected(): void {
    this.lifetime?.abort();
    this.port?.removeEventListener('scroll', this.check);
    this.port = null;
    this.furthest = -Infinity;
    cancelAnimationFrame(this.frame);
    this.frame = 0;
  }

  /** Rows render after the host does, so look once they have. */
  hostUpdated(): void {
    this.frame ||= requestAnimationFrame(() => {
      this.frame = 0;
      this.check();
    });
  }

  private readonly check = (): void => {
    const marker = this.options.marker();
    if (!marker) {
      this.furthest = -Infinity;
      return;
    }
    if (!this.port?.isConnected) {
      this.port?.removeEventListener('scroll', this.check);
      this.port = scrollPort(this.host);
      this.port.addEventListener('scroll', this.check, { passive: true });
    }
    // A list that is not shown has no end to come near.
    if (!this.options.ready() || !marker.getClientRects().length) return;
    const view = viewOf(this.port);
    const screen = view.bottom - view.top;
    const distance = marker.getBoundingClientRect().top - view.bottom;
    if (
      distance < 0 ||
      (distance < screen && distance < this.furthest - SETTLE)
    ) {
      this.furthest = -Infinity;
      this.options.load();
    } else this.furthest = Math.max(this.furthest, distance);
  };
}
