/**
 * Remembers whether the user last used the keyboard or a pointer.
 *
 * The console moves focus to the page heading after every navigation so a
 * screen reader announces the new page. Chrome decides on its own whether a
 * script-driven focus draws a ring, and after a direct load or a history step
 * it draws one even though nobody pressed a key. The heading uses this to
 * show its ring only when the navigation came from the keyboard.
 */
export type InputModality = 'keyboard' | 'pointer';

let lastModality: InputModality = 'pointer';
let used = false;
let installed = false;

const NAVIGATION_KEYS = new Set([
  'Tab',
  'Enter',
  ' ',
  'ArrowUp',
  'ArrowDown',
  'ArrowLeft',
  'ArrowRight',
  'Home',
  'End',
  'PageUp',
  'PageDown',
  'Escape',
]);

/** Starts listening for input; safe to call more than once. */
export function trackInputModality(): void {
  if (installed || typeof document === 'undefined') return;
  installed = true;
  document.addEventListener(
    'keydown',
    (event: KeyboardEvent) => {
      used = true;
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (NAVIGATION_KEYS.has(event.key)) lastModality = 'keyboard';
    },
    true
  );
  document.addEventListener(
    'pointerdown',
    () => {
      used = true;
      lastModality = 'pointer';
    },
    true
  );
}

/** The kind of input the user used last; pointer until a key is pressed. */
export function lastInputModality(): InputModality {
  return lastModality;
}

/** Has the user done anything since the page loaded? */
export function hasUserInput(): boolean {
  return used;
}

/** Test hook: forget the recorded modality. */
export function resetInputModalityForTests(): void {
  used = false;
  lastModality = 'pointer';
}
