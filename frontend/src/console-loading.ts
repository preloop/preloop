/**
 * The router's loading renderer for the authenticated console. A person on
 * the new frame gets the page's own static skeleton (through the outlet
 * transition) where the route declares one; every other route and every
 * public page keeps today's route-loading.
 */
import { routeLoadingRenderer } from './components/route-loading';
import { consoleLoadingRenderer } from './components/console-route-skeleton';
import { legacyConsolePath } from './console-route-aliases';
import { currentConsoleSession } from './console-session';
import { Router, type LoadingRenderer, type LoadingSlot } from './router';
import { flowsRoute } from './views/authed/flows-route';

function opted(slot: LoadingSlot): LoadingRenderer | null {
  const session = currentConsoleSession();
  const path = slot.pathname;
  if (!session?.enabled || !path || slot.atOutlet) return null;
  if (legacyConsolePath(path) !== '/console/flows') return null;
  return consoleLoadingRenderer(
    () => flowsRoute({ permissions: session.permissions }),
    () => Router.go(path)
  );
}

export const consoleRouteLoadingRenderer: LoadingRenderer = {
  pending(slot) {
    return (opted(slot) ?? routeLoadingRenderer).pending(slot);
  },
  failed(slot, error) {
    (opted(slot) ?? routeLoadingRenderer).failed(slot, error);
  },
};
