/**
 * The console's router. See `./router.ts` for the implementation and for what
 * of `@vaadin/router`'s surface it deliberately keeps.
 */
export {
  Router,
  LOCATION_CHANGED,
  LEGACY_LOCATION_CHANGED,
  flattenRoutes,
  normalizePath,
  compilePath,
} from './router';
export type {
  Route,
  RouteAction,
  RouterCommands,
  RouterLocation,
  RedirectResult,
  PreventResult,
  LoadingRenderer,
  LoadingSlot,
} from './router';

import { Router } from './router';

/** The one router the app runs on. `lit-app` gives it its outlet and routes. */
export const router = new Router();

/** Warm only the permitted route's module. Never run its navigation action. */
export function warmDestination(href: string): void {
  // Match with the query too: a route may pick its page by search params.
  const url = new URL(href, window.location.origin);
  const routes = router.match(url.pathname, url.search)?.chain;
  const page = routes?.[routes.length - 1];
  if (!page?.load || page.component === 'not-found-view') return;
  void page.load().catch(() => {
    // The foreground navigation owns the error surface and retry.
  });
}
