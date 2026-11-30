export type Theme = 'light' | 'dark' | 'system';

export const DEFAULT_THEME: Theme = 'system';

/**
 * Put `theme` on the document: the Shoelace theme class and `color-scheme`.
 *
 * `color-scheme` tells the browser the page draws its own light and dark
 * themes. Without it Chromium's forced dark mode (and extensions built on
 * it) darkens the page a second time, and dark-on-dark parts such as the
 * logo and field borders disappear.
 *
 * @param theme The stored preference.
 * @param root The element to mark, the document root by default.
 * @returns True when the dark theme is in force.
 */
export function applyTheme(
  theme: Theme,
  root: HTMLElement = document.documentElement
): boolean {
  const dark =
    theme === 'system'
      ? window.matchMedia('(prefers-color-scheme: dark)').matches
      : theme === 'dark';
  root.classList.toggle('sl-theme-dark', dark);
  root.classList.toggle('sl-theme-light', !dark);
  root.style.colorScheme = dark ? 'dark' : 'light';
  return dark;
}
