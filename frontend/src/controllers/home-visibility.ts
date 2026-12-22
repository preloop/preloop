import type { ReactiveController, ReactiveControllerHost } from 'lit';

/** Delay Home's initial reads and child mounts in a background tab.
 * Once visible, leave ordinary realtime and navigation lifecycles intact.
 */
export class HomeVisibility implements ReactiveController {
  waiting = true;
  constructor(
    private host: ReactiveControllerHost,
    private start: () => void
  ) {
    host.addController(this);
  }

  hostConnected(): void {
    this.waiting = true;
    if (document.hidden)
      document.addEventListener('visibilitychange', this.resume);
    else this.resume();
  }

  private resume = (): void => {
    if (document.hidden || !this.waiting) return;
    document.removeEventListener('visibilitychange', this.resume);
    this.waiting = false;
    this.start();
    this.host.requestUpdate();
  };

  hostDisconnected(): void {
    document.removeEventListener('visibilitychange', this.resume);
    this.waiting = true;
  }
}
