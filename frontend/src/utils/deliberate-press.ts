/**
 * A decision takes one deliberate press.
 *
 * A key that is held down repeats, and each repeat presses whatever has focus
 * by then. The second half of a double click lands on whatever stands there
 * by then. Neither is a decision about what the person sees now.
 */

const PRESSABLE = 'button, sl-button, sl-menu-item, a, summary';

const pressed = (event: Event): boolean =>
  event
    .composedPath()
    .some((node) => node instanceof Element && node.matches(PRESSABLE));

/** Drop the repeats of a held Enter or Space on any control below. */
export function ignoreHeldKeys(target: EventTarget): void {
  target.addEventListener(
    'keydown',
    (event) => {
      const { repeat, key } = event as KeyboardEvent;
      if (repeat && (key === 'Enter' || key === ' ') && pressed(event)) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
    },
    { capture: true }
  );
}

/** Also drop the later clicks of a double click. For decision controls. */
export function deliberatePressesOnly(target: EventTarget): void {
  ignoreHeldKeys(target);
  target.addEventListener(
    'click',
    (event) => {
      if ((event as MouseEvent).detail > 1 && pressed(event)) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
    },
    { capture: true }
  );
}

/** A pause this long ends a run of typing. */
const TYPING_PAUSE_MS = 1500;

/**
 * Tells text that is still being typed from a shortcut. When a field goes
 * away, the rest of the sentence arrives at the page: it stays text until the
 * person pauses.
 *
 * @param isField Whether a key press goes into a field.
 * @returns Whether this key press belongs to a text. Call it for every press.
 */
export function typingRun(
  isField: (event: KeyboardEvent) => boolean
): (event: KeyboardEvent) => boolean {
  let last = -Infinity;
  return (event) => {
    const now = performance.now();
    const typing = isField(event) || now - last < TYPING_PAUSE_MS;
    // Leaving the field on purpose ends the text.
    if (event.key === 'Tab' || event.key === 'Escape') last = -Infinity;
    else if (typing) last = now;
    return typing;
  };
}
