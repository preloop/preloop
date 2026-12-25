import type { ReactiveController, ReactiveControllerHost } from 'lit';

import { getFeatures } from '../api';
import { runsOnThisInstallation } from '../utils/run-location';

/** Renders the host again once the server's edition is known. */
export class RunLocation implements ReactiveController {
  constructor(private readonly host: ReactiveControllerHost) {
    host.addController(this);
  }

  /** True when runs stay on the customer's own server. */
  get installation(): boolean {
    return runsOnThisInstallation();
  }

  hostConnected(): void {
    const before = runsOnThisInstallation();
    void getFeatures().then(
      () => {
        if (runsOnThisInstallation() !== before) this.host.requestUpdate();
      },
      () => undefined
    );
  }
}
