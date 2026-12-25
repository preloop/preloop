const STORAGE_KEY = 'preloop.console.navigation';

/** Whether this browser hides the New console's navigation. Shown at first. */
export function navigationHidden(): boolean {
  try {
    return window.localStorage.getItem(STORAGE_KEY) === 'hidden';
  } catch {
    return false;
  }
}

/** Remember the choice in this browser. Without storage it lasts for the page. */
export function saveNavigationHidden(hidden: boolean): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, hidden ? 'hidden' : 'shown');
  } catch {
    // The shell keeps the choice until the page closes.
  }
}
