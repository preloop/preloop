import { css } from 'lit';
import { MOTION } from './motion-tokens';
import {
  hasUserInput,
  lastInputModality,
  trackInputModality,
} from './utils/input-modality';

trackInputModality();

/** Keep the screen reader announcement on a direct load or pointer visit.
 * Restore the native focus style on blur, including for a reused heading. */
export function focusConsoleHeading(heading: HTMLElement): void {
  heading.tabIndex = -1;
  heading.focus({ preventScroll: true });
  if (
    !heading.matches(':focus') ||
    lastInputModality() === 'keyboard' ||
    heading.style.outline === 'none'
  )
    return;
  const outline = heading.style.outline;
  heading.style.outline = 'none';
  heading.addEventListener(
    'blur',
    () => {
      heading.style.outline = outline;
    },
    { once: true }
  );
}

const motion = '(prefers-reduced-motion: reduce)';
const navigation = MOTION;
const active = new WeakMap<HTMLElement, () => void>();

/** Import in drawers and panels. Scope document rules to the lifetime of a swap. */
export const consolePanelMotion = css`
  :host {
    --console-panel-duration: var(--console-motion-duration, 180ms);
  }
  [data-console-panel] {
    transition: transform var(--console-panel-duration) ease-out;
  }
  @media (prefers-reduced-motion: reduce) {
    [data-console-panel] {
      transition: none;
    }
    :host {
      --console-panel-duration: 0ms;
    }
  }
`;

/** For a native dialog: it fades in, and out before it leaves the top layer. */
export const consoleDialogMotion = css`
  dialog,
  dialog::backdrop {
    opacity: 0;
    transition-property: opacity, display, overlay;
    transition-duration: var(--console-motion-duration, 180ms);
    transition-timing-function: var(--console-motion-easing, ease-out);
    transition-behavior: allow-discrete;
  }
  dialog[open],
  dialog[open]::backdrop {
    opacity: 1;
  }
  @starting-style {
    dialog[open],
    dialog[open]::backdrop {
      opacity: 0;
    }
  }
`;

const outletMotion = css`
  :root {
    view-transition-name: none;
  }
  ::view-transition-group(root),
  ::view-transition-old(root),
  ::view-transition-new(root) {
    animation: none;
  }
  ::view-transition-group(console-content) {
    animation: none;
  }
  ::view-transition-new(console-content) {
    animation: console-enter 180ms ease-out both;
  }
  ::view-transition-old(console-content) {
    animation: console-leave 180ms ease-out both;
  }
  @keyframes console-enter {
    from {
      opacity: 0;
      transform: translateY(8px);
    }
  }
  @keyframes console-leave {
    to {
      opacity: 0;
    }
  }
  @media (prefers-reduced-motion: reduce) {
    ::view-transition-old(console-content),
    ::view-transition-new(console-content) {
      animation: none;
    }
  }
`;

/**
 * Swap the one child of a dedicated outlet on navigation only. Pass a ready
 * heading or skeleton, never a promise. A Back navigation can supply row focus.
 */
export function navigateConsoleOutlet(
  outlet: HTMLElement,
  next: HTMLElement,
  focus: () => void = () => {
    const heading =
      (next.shadowRoot ?? next).querySelector<HTMLElement>('h1') ??
      (next.matches('h1') ? next : null);
    if (heading) focusConsoleHeading(heading);
  }
): () => void {
  active.get(outlet)?.();
  const old = outlet.firstElementChild as HTMLElement | null;
  const preference = window.matchMedia(motion);
  let mounted = false;
  let cancelled = false;
  const mount = (): void => {
    if (mounted || cancelled) return;
    mounted = true;
    outlet.replaceChildren(next);
    queueMicrotask(() => {
      if (next.isConnected) focus();
    });
  };
  if (old === next) return () => {};
  if (preference.matches || !old) {
    mount();
    return () => {};
  }
  old.inert = true;
  const cleanup: Array<() => void> = [
    () => {
      old.inert = false;
    },
  ];
  const finish = (): void => {
    if (active.get(outlet) !== cancel) return;
    active.delete(outlet);
    preference.removeEventListener('change', finish);
    mount();
    for (const release of cleanup) release();
  };
  const cancel = (): void => {
    cancelled = true;
    finish();
  };
  active.set(outlet, cancel);
  preference.addEventListener('change', finish);

  if (typeof document.startViewTransition === 'function') {
    const style = document.createElement('style');
    style.textContent = outletMotion.cssText;
    document.head.append(style);
    // The logical outlet may be the slot host. Name only its page children.
    const oldName = old.style.viewTransitionName;
    const nextName = next.style.viewTransitionName;
    old.style.viewTransitionName = next.style.viewTransitionName =
      'console-content';
    cleanup.push(() => {
      old.style.viewTransitionName = oldName;
      next.style.viewTransitionName = nextName;
      style.remove();
    });
    try {
      const transition = document.startViewTransition(mount);
      cleanup.push(() => transition.skipTransition());
      // An interrupted or hidden document can reject ready before the capture.
      void transition.ready.catch(() => undefined);
      void transition.finished.then(finish, finish);
    } catch {
      finish();
    }
  } else if (typeof next.animate === 'function') {
    // Keep the original node inert until the cross-fade ends. Cloning a Lit
    // element would connect a second subscriber and repeat the page reads.
    const rect = old.getBoundingClientRect();
    const oldStyle = old.style.cssText;
    Object.assign(old.style, {
      position: 'fixed',
      top: rect.top + 'px',
      left: rect.left + 'px',
      width: rect.width + 'px',
      height: rect.height + 'px',
      margin: '0',
      boxSizing: 'border-box',
      pointerEvents: 'none',
    });
    outlet.append(next);
    mounted = true;
    queueMicrotask(() => {
      if (next.isConnected) focus();
    });
    const leaving = old.animate([{ opacity: 1 }, { opacity: 0 }], navigation);
    const entering = next.animate([{ opacity: 0 }, { opacity: 1 }], navigation);
    cleanup.push(() => {
      leaving.cancel();
      entering.cancel();
      old.remove();
      old.style.cssText = oldStyle;
    });
    void Promise.all([leaving.finished, entering.finished]).then(
      finish,
      finish
    );
  } else finish();
  return cancel;
}

/** Keep a tap visible while the destination module is loading. */
export function pressConsoleLink(event: PointerEvent): void {
  if (event.button || event.ctrlKey || event.metaKey || event.shiftKey) return;
  const link = event.currentTarget as HTMLElement;
  link.classList.add('pending');
  const release = () => link.classList.remove('pending');
  link.addEventListener('pointercancel', release, { once: true });
  window.setTimeout(() => {
    link.removeEventListener('pointercancel', release);
    release();
  }, 250);
}

/** The entrance now running. A page and its host never fade on top of it. */
let entrance: { page: HTMLElement; finish: () => void } | undefined;

function holds(outer: Node, inner: Node): boolean {
  let node: Node | null = inner;
  while (node && node !== outer)
    node = node.parentNode ?? (node as ShadowRoot).host ?? null;
  return !!node;
}

/**
 * Continue the outlet's entrance if the route module replaced a placeholder.
 * One page change is one fade, and a first load has none.
 */
export function enterConsolePage(
  page: HTMLElement,
  start?: number
): () => void {
  const preference = window.matchMedia(motion);
  if (preference.matches || !page.animate || !hasUserInput()) return () => {};
  if (entrance && holds(entrance.page, page)) return () => {};
  const now = document.timeline.currentTime;
  if (
    start !== undefined &&
    typeof now === 'number' &&
    now - start >= navigation.duration
  )
    return () => {};
  if (entrance && holds(page, entrance.page)) entrance.finish();
  const animation = page.animate(
    [
      { opacity: 0, transform: 'translateY(8px)' },
      { opacity: 1, transform: 'none' },
    ],
    navigation
  );
  // Restarting at opacity zero hides a heading the user could already see.
  if (start !== undefined) animation.startTime = start;
  const finish = (): void => {
    preference.removeEventListener('change', finish);
    animation.cancel();
    if (entrance?.finish === finish) entrance = undefined;
  };
  entrance = { page, finish };
  preference.addEventListener('change', finish);
  void animation.finished.then(finish, finish);
  return finish;
}
