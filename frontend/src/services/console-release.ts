import { tabPoll } from './tab-poll';

const ENTRY = /\/assets\/main-[\w-]+\.js$/;

/** The address of the built console script a document loads, if it has one. */
export function entryScript(page: Document): string | undefined {
  for (const script of page.querySelectorAll('script[type="module"][src]')) {
    const src = script.getAttribute('src') ?? '';
    if (ENTRY.test(src)) return src;
  }
  return undefined;
}

/** The script the server hands to a tab opened now. */
export async function currentRelease(): Promise<string | undefined> {
  const response = await fetch('/console', {
    cache: 'no-store',
    credentials: 'same-origin',
    headers: { Accept: 'text/html' },
  });
  if (!response.ok) return undefined;
  const page = new DOMParser().parseFromString(
    await response.text(),
    'text/html'
  );
  return entryScript(page);
}

/** One tab asks. The others on this browser reuse its answer. */
export function pollRelease(): Promise<string | undefined> {
  return tabPoll('release', currentRelease);
}
