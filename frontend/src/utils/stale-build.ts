/**
 * Recovery for a page that was opened before a deploy.
 *
 * The console's files carry a hash in their name. A deploy replaces them, so a
 * tab that is still open asks for a route module the server no longer has.
 * Asking again cannot help. A fresh document at the same address can.
 */

import { reloadConsoleRoute } from './console-preferences';

/** What became of a route module that failed to load. */
export type StaleBuildOutcome =
  /** A fresh document is on its way. Leave the page as it is. */
  | 'reloading'
  /** There is a newer build, but the tab holds words nobody has sent. */
  | 'unsaved'
  /** Not a deploy, or a fresh document has already been tried for it. */
  | 'failed';

const TRIED = 'preloop.stale_build_tried';

/** Browsers word a missing module differently and give it no error code. */
const MISSING =
  /dynamically imported module|importing a module script failed|unable to preload css|valid javascript mime type/i;

/** Seams for tests, which cannot let the runner's own page reload. */
export const staleBuildSeams = {
  ownEntry: (): string | null =>
    document
      .querySelector<HTMLScriptElement>(
        'script[type="module"][src*="/assets/"]'
      )
      ?.getAttribute('src') ?? null,
  reload: reloadConsoleRoute,
};

/** True when the browser could not get a module, rather than run it. */
export function isMissingModule(error: unknown): boolean {
  return error instanceof Error && MISSING.test(error.message);
}

/**
 * The entry script the server hands out now, or null when this document
 * already runs it, the server cannot be reached, or this is not a build.
 */
async function newerEntry(): Promise<string | null> {
  const own = staleBuildSeams.ownEntry();
  if (!own) return null;
  try {
    const response = await fetch('/index.html', {
      cache: 'no-store',
      signal: AbortSignal.timeout(10_000),
    });
    if (!response.ok) return null;
    const page = new DOMParser().parseFromString(
      await response.text(),
      'text/html'
    );
    const served = page
      .querySelector('script[type="module"][src*="/assets/"]')
      ?.getAttribute('src');
    return served && served !== own ? served : null;
  } catch {
    return null;
  }
}

/**
 * Walk the page through its shadow roots, without the children of the element
 * whose page is replaced. That element stays: the console's shell draws the
 * chat panel in its own shadow root, beside the page.
 */
function* elements(root: ParentNode, outlet?: Element): Generator<Element> {
  for (const child of root.children) {
    yield child;
    if (child.shadowRoot) yield* elements(child.shadowRoot, outlet);
    if (child !== outlet) yield* elements(child, outlet);
  }
}

/**
 * Whether a fresh document would lose something a person typed.
 *
 * The page being left has already been asked by the router. What is left is
 * what stays beside every page: the chat panel, and any form that guards the
 * browser's own reload.
 *
 * @param outlet The element whose children the navigation replaces.
 */
export function hasUnsavedInput(outlet?: Element): boolean {
  const ask = new Event('beforeunload', { cancelable: true });
  if (!window.dispatchEvent(ask)) return true;
  for (const element of elements(document.body, outlet)) {
    if (element instanceof HTMLTextAreaElement && element.value.trim())
      return true;
    // The chat panel keeps its draft while it is closed, and the words it
    // set aside only in memory.
    const { draft, setAside } = element as {
      draft?: unknown;
      setAside?: unknown;
    };
    if (typeof draft === 'string' && draft.trim()) return true;
    if (Array.isArray(setAside) && setAside.length) return true;
  }
  return false;
}

/**
 * Open the address in the address bar with the build the server has now.
 *
 * One fresh document per served build: if the tab still runs the old one
 * afterwards (two versions behind one address during a rollout, or a cache),
 * the person gets the choice instead of a loop.
 *
 * @param error What the import rejected with.
 * @param outlet The element whose children the navigation replaces.
 * @param isCurrent Whether this navigation still owns the page.
 */
export async function recoverStaleBuild(
  error: unknown,
  outlet?: Element,
  isCurrent: () => boolean = () => true
): Promise<StaleBuildOutcome> {
  if (!isMissingModule(error)) return 'failed';
  const served = await newerEntry();
  if (!served) return 'failed';
  // A newer navigation owns the page and will settle this for itself.
  if (!isCurrent()) return 'reloading';
  if (hasUnsavedInput(outlet)) return 'unsaved';
  try {
    if (sessionStorage.getItem(TRIED) === served) return 'failed';
    sessionStorage.setItem(TRIED, served);
  } catch {
    // Without storage a loop could not be noticed, so the person decides.
    return 'failed';
  }
  staleBuildSeams.reload();
  return 'reloading';
}
