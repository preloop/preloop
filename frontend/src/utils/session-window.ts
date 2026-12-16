/** Ordinary session links never inherit a collection's search text. */
export function sessionHref(
  id: string,
  turn?: string | null,
  popup = false
): string {
  const params = new URLSearchParams();
  if (popup) params.set('window', '1');
  params.set('mode', 'live');
  if (turn) params.set('turn', turn);
  return '/console/sessions/' + encodeURIComponent(id) + '?' + params;
}

const windows = new Map<string, Window>();

function stillShowing(popup: Window, id: string): boolean {
  try {
    const url = new URL(popup.location.href);
    if (url.href === 'about:blank') return true;
    if (url.origin !== location.origin) return false;
    if (url.pathname === '/console/sessions/' + encodeURIComponent(id))
      return true;
    if (
      url.pathname === '/console/sessions' ||
      url.pathname === '/console/runtime-sessions'
    )
      return url.searchParams.get('sessionId') === id;
    return (
      id.startsWith('thread-') &&
      url.pathname === '/console/flow-conversations/' + id.slice(7) + '/talk'
    );
  } catch {
    // The person may have navigated the window to a different origin.
    return false;
  }
}

/** Called synchronously on the link gesture. Leave modified links to the browser. */
export function openSessionWindow(
  event: MouseEvent,
  account: string,
  id: string
): void {
  if (
    event.defaultPrevented ||
    event.button ||
    event.metaKey ||
    event.ctrlKey ||
    event.shiftKey ||
    event.altKey ||
    matchMedia('(max-width: 767px)').matches
  )
    return;
  const name = 'preloop-session-' + account + '-' + id;
  for (const [key, ref] of windows) if (ref.closed) windows.delete(key);
  let popup = windows.get(name);
  if (popup && !stillShowing(popup, id)) {
    windows.delete(name);
    popup = undefined;
  }
  if (!popup) {
    const href = sessionHref(id, null, true);
    const width = Math.min(screen.availWidth || 640, 640);
    const height = Math.min(screen.availHeight || 800, 800);
    popup =
      window.open(href, name, `popup,width=${width},height=${height}`) ??
      window.open(href, '_blank') ??
      undefined;
    if (!popup) return; // The ordinary link is still usable in this tab.
    windows.set(name, popup);
  }
  event.preventDefault();
  popup.focus();
}
