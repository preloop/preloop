/**
 * The console's one motion for things that open, close and switch in place.
 *
 * - `disclose(open, () => html`…`)` replaces `open ? html`…` : nothing`.
 * - Every `<details>`, custom tab row and Shoelace dialog, drawer, menu and
 *   details follows from `installConsoleMotion()`, which the shell calls once.
 *
 * Motion only answers a person: a trusted click or key just before the
 * change. A first load, a live update or a script changes in one frame, and
 * so does everything with reduced motion, in Classic, above
 * `MOTION_NODE_LIMIT`, or where the browser cannot animate to `auto`.
 * Page changes are separate, in `console-transition.ts`.
 */
import { noChange, nothing, type ChildPart } from 'lit';
import { AsyncDirective } from 'lit/async-directive.js';
import {
  directive,
  PartType,
  type DirectiveResult,
  type PartInfo,
} from 'lit/directive.js';
import {
  getAnimation,
  setAnimation,
} from '@shoelace-style/shoelace/dist/utilities/animation-registry.js';
import { MOTION } from './motion-tokens';
import { isNewConsole } from './utils/console-preferences';

/**
 * Above this many elements a toggle is instant, so it never drops frames.
 * Counted over the list or table around a row, which moves along with it.
 * Measured on a runs table at 4x CPU throttle: no long frame at 1,200
 * elements, two of 33 ms at 2,100, one of 133 ms at 18,600.
 */
export const MOTION_NODE_LIMIT = 2000;

/** A change this soon after a press or key is its answer. */
const ACTING_MS = 1000;

const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
const animatesToAuto =
  typeof CSS !== 'undefined' &&
  CSS.supports('interpolate-size', 'allow-keywords');

let actedAt = -Infinity;

const timing = `${MOTION.duration}ms ${MOTION.easing}`;
const collapsed = `
  block-size: 0 !important;
  min-block-size: 0 !important;
  margin-block: 0 !important;
  padding-block: 0 !important;
  border-block-width: 0 !important;
  opacity: 0 !important;
`;

const sheet = new CSSStyleSheet();
sheet.replaceSync(`
  [data-disclose] {
    interpolate-size: allow-keywords;
    overflow: clip !important;
    transition: block-size ${timing}, min-block-size ${timing},
      margin-block ${timing}, padding-block ${timing},
      border-block-width ${timing}, opacity ${timing},
      display ${timing} allow-discrete !important;
  }
  [data-disclose='closing'] { ${collapsed} }
  @starting-style { [data-disclose='opening'] { ${collapsed} } }

  [data-disclose-cell] {
    transition: padding-block ${timing}, border-block-width ${timing} !important;
  }
  [data-disclose-cell='closing'] {
    padding-block: 0 !important;
    border-block-width: 0 !important;
  }
  @starting-style {
    [data-disclose-cell='opening'] {
      padding-block: 0 !important;
      border-block-width: 0 !important;
    }
  }

  details[data-motion] { interpolate-size: allow-keywords; }
  details[data-motion]::details-content {
    overflow: clip;
    block-size: 0;
    opacity: 0;
  }
  details[data-motion][open]::details-content {
    block-size: auto;
    opacity: 1;
  }
  details[data-motion='run']::details-content {
    transition: block-size ${timing}, opacity ${timing},
      content-visibility ${timing} allow-discrete;
  }

  [data-tab-line] { position: relative; }
  [data-tab-line]::after {
    content: '';
    position: absolute;
    inset-inline: 0;
    bottom: calc(-1 * var(--tab-line-width));
    height: var(--tab-line-width);
    background: var(--tab-line-color);
    transform-origin: left;
    pointer-events: none;
  }
`);

/** Styles reach a shadow root the first time something in it moves. */
function adopt(node: Node): void {
  const root = node.getRootNode();
  if (!(root instanceof ShadowRoot || root instanceof Document)) return;
  if (!root.adoptedStyleSheets.includes(sheet))
    root.adoptedStyleSheets = [...root.adoptedStyleSheets, sheet];
}

/** May this change move: is it the answer to a person, in New? */
export function motionAllowed(): boolean {
  return (
    animatesToAuto &&
    !reduced.matches &&
    performance.now() - actedAt < ACTING_MS &&
    isNewConsole()
  );
}

/**
 * Resolves once `element` has its final height: at once when nothing moves.
 * Wait for it before scrolling something just opened into view.
 */
export async function motionSettled(element: HTMLElement): Promise<void> {
  if (element.dataset.disclose === undefined) return;
  await Promise.allSettled(element.getAnimations().map((a) => a.finished));
}

/** A scripted click ends the claim: what it changes answers nobody. */
const noteAction = (event: Event): void => {
  actedAt = event.isTrusted ? performance.now() : -Infinity;
};

/** Counts nested shadow trees too, and stops as soon as it is too many. */
export function tooMany(elements: readonly Element[]): boolean {
  let left = MOTION_NODE_LIMIT;
  const count = (element: Element): void => {
    const inside = element.getElementsByTagName('*');
    left -= 1 + inside.length;
    if (left < 0) return;
    for (const node of [element, ...inside])
      for (const child of node.shadowRoot?.children ?? [])
        if (left >= 0) count(child);
  };
  for (const element of elements) if (left >= 0) count(element);
  return left < 0;
}

const LIST = 'table, ul, ol, [role=table], [role=grid], [role=list]';

/** A row moves everything below it, so its list or table counts as a whole. */
function tooManyAround(element: Element): boolean {
  return tooMany([element.closest(LIST) ?? element]);
}

// ---------------------------------------------------------------------------
// disclose()

type Phase = 'opening' | 'closing';

/**
 * What to collapse for a set of siblings, or nothing when they cannot be:
 * table rows ignore a height, so the boxes inside their cells move instead.
 */
function movable(siblings: readonly HTMLElement[]): {
  boxes: HTMLElement[];
  cells: HTMLElement[];
} | null {
  const boxes: HTMLElement[] = [];
  const cells: HTMLElement[] = [];
  for (const element of siblings) {
    if (!(element instanceof HTMLTableRowElement)) {
      boxes.push(element);
      continue;
    }
    for (const cell of element.cells) {
      for (const node of cell.childNodes)
        if (node.nodeType === Node.TEXT_NODE && node.textContent!.trim())
          return null;
      cells.push(cell);
      boxes.push(...(cell.children as HTMLCollectionOf<HTMLElement>));
    }
  }
  return boxes.length ? { boxes, cells } : null;
}

class DiscloseDirective extends AsyncDirective {
  private part?: ChildPart;
  private wasOpen = false;
  private rendered = false;
  private timer?: number;
  private moving: HTMLElement[] = [];

  constructor(info: PartInfo) {
    super(info);
    if (info.type !== PartType.CHILD)
      throw new Error('disclose() renders content, not an attribute');
  }

  render(open: unknown, content: (open: never) => unknown): unknown {
    return open ? content(open as never) : nothing;
  }

  override update(
    part: ChildPart,
    [open, render]: [unknown, (open: never) => unknown]
  ): unknown {
    this.part = part;
    const content = (): unknown => render(open as never);
    const was = this.wasOpen;
    const first = !this.rendered;
    this.wasOpen = !!open;
    this.rendered = true;
    if (open) {
      if (was || first) return content();
      const returning = this.moving.length > 0;
      if (returning) {
        // Reopened on its way out: the same nodes turn back from where
        // they are.
        this.setValue(content());
        this.mark('opening');
      } else if (motionAllowed()) {
        this.setValue(content());
        this.start('opening');
      } else return content();
      return noChange;
    }
    if (this.moving.length && !was) return noChange;
    if (was && motionAllowed() && this.start('closing')) return noChange;
    this.settle();
    return nothing;
  }

  protected override disconnected(): void {
    const closing = !this.wasOpen && this.moving.length > 0;
    this.settle();
    if (closing) this.setValue(nothing);
  }

  private get siblings(): HTMLElement[] {
    const found: HTMLElement[] = [];
    const end = this.part?.endNode ?? null;
    for (
      let node = this.part?.startNode?.nextSibling ?? null;
      node && node !== end;
      node = node.nextSibling
    )
      if (node instanceof HTMLElement) found.push(node);
    return found;
  }

  private start(phase: Phase): boolean {
    const siblings = this.siblings;
    if (!siblings.length || tooMany(siblings) || tooManyAround(siblings[0]))
      return false;
    const targets = movable(siblings);
    if (!targets) return false;
    adopt(siblings[0]);
    // Only a block has a height to give up; the rest would just linger.
    if (
      phase === 'closing' &&
      /^(contents|inline$|none)/.test(
        getComputedStyle(targets.boxes[0]).display
      )
    )
      return false;
    this.moving = [...targets.boxes, ...targets.cells];
    for (const cell of targets.cells) cell.dataset.discloseCell = phase;
    this.mark(phase);
    return true;
  }

  private mark(phase: Phase): void {
    for (const element of this.moving) {
      if (element.dataset.discloseCell !== undefined)
        element.dataset.discloseCell = phase;
      else element.dataset.disclose = phase;
    }
    // What is leaving takes no more input; what is below it already does.
    for (const element of this.siblings) element.inert = phase === 'closing';
    window.clearTimeout(this.timer);
    this.timer = window.setTimeout(() => {
      const gone = !this.wasOpen;
      this.settle();
      if (gone && this.isConnected) this.setValue(nothing);
    }, MOTION.duration);
  }

  private settle(): void {
    window.clearTimeout(this.timer);
    for (const element of this.moving) {
      delete element.dataset.disclose;
      delete element.dataset.discloseCell;
    }
    if (this.moving.length)
      for (const element of this.siblings) element.inert = false;
    this.moving = [];
  }
}

const discloseDirective = directive(DiscloseDirective);

/**
 * Render `content` while `open`, opening and closing with the shared motion.
 * The content is built only when open and leaves the page once closed. It
 * receives the open value, so an item that is there or not can be the switch.
 */
export function disclose<T>(
  open: T,
  content: (open: NonNullable<T>) => unknown
): DirectiveResult {
  return discloseDirective(open, content as (open: never) => unknown);
}

// ---------------------------------------------------------------------------
// A panel that stays in the page and is shown or hidden by its own styles

const panels = new WeakMap<HTMLElement, number>();

/** What an open panel looks like from outside, apart from its height. */
const HELD = [
  'display',
  'width',
  'flex',
  'flex-wrap',
  'order',
  'gap',
  'grid-template-columns',
];

/** `aria-controls` names the panel; `aria-expanded` says where it is going. */
function movePanel(toggle: HTMLElement): void {
  const id = toggle.getAttribute('aria-controls');
  const root = toggle.getRootNode() as ShadowRoot | Document;
  const panel = id ? root.getElementById(id) : null;
  if (!panel || panel instanceof HTMLTableRowElement || tooManyAround(panel))
    return;
  const opening = toggle.getAttribute('aria-expanded') !== 'true';
  adopt(panel);
  if (opening) panel.dataset.disclose = 'opening';
  // Its own styles may hide it at once, so it keeps its shape on the way out.
  else {
    const now = getComputedStyle(panel);
    for (const name of HELD)
      panel.style.setProperty(name, now.getPropertyValue(name), 'important');
    // The height it leaves from, even if some of its content goes first.
    panel.style.blockSize = now.blockSize;
    requestAnimationFrame(() => {
      void panel.offsetHeight;
      if (panel.isConnected && toggle.getAttribute('aria-expanded') !== 'true')
        panel.dataset.disclose = 'closing';
      else release(panel);
    });
  }
  window.clearTimeout(panels.get(panel));
  panels.set(
    panel,
    window.setTimeout(() => {
      delete panel.dataset.disclose;
      release(panel);
      panels.delete(panel);
    }, MOTION.duration + 50)
  );
}

function release(panel: HTMLElement): void {
  for (const name of [...HELD, 'block-size']) panel.style.removeProperty(name);
}

// ---------------------------------------------------------------------------
// <details>

const running = new WeakMap<HTMLDetailsElement, number>();

function moveDetails(details: HTMLDetailsElement): void {
  if (tooManyAround(details)) return;
  adopt(details);
  if (details.dataset.motion !== 'run') {
    // The state to leave from has to be computed once before it changes.
    details.dataset.motion = 'ready';
    void getComputedStyle(details, '::details-content').blockSize;
    details.dataset.motion = 'run';
  }
  window.clearTimeout(running.get(details));
  running.set(
    details,
    window.setTimeout(() => {
      delete details.dataset.motion;
      running.delete(details);
    }, MOTION.duration + 50)
  );
}

// ---------------------------------------------------------------------------
// Tabs

const TAB = '[role="tab"], nav [aria-current]';
const SELECTED =
  '[role="tab"][aria-selected="true"], [aria-current="page"], [aria-current="true"]';

function moveTabs(tab: HTMLElement): void {
  const list =
    tab.closest<HTMLElement>('[role="tablist"]') ??
    tab.closest<HTMLElement>('nav');
  const before = list?.querySelector<HTMLElement>(SELECTED);
  if (!list || !before) return;
  const from = before.getBoundingClientRect();
  requestAnimationFrame(() => {
    const after = list.querySelector<HTMLElement>(SELECTED);
    // A page change replaces the row and brings its own transition.
    if (!list.isConnected || !after || after === before) return;
    const style = getComputedStyle(after);
    const width = parseFloat(style.borderBottomWidth);
    if (width >= 1 && style.borderBottomStyle !== 'none') {
      const to = after.getBoundingClientRect();
      if (to.width && Math.abs(from.top - to.top) < 2) {
        adopt(after);
        after.dataset.tabLine = '';
        after.style.setProperty('--tab-line-width', width + 'px');
        after.style.setProperty('--tab-line-color', style.borderBottomColor);
        const line = after.animate(
          [
            {
              transform: `translateX(${from.left - to.left}px) scaleX(${from.width / to.width})`,
            },
            { transform: 'none' },
          ],
          { ...MOTION, pseudoElement: '::after' }
        );
        const own = after.animate(
          [
            { borderBottomColor: 'transparent' },
            { borderBottomColor: 'transparent' },
          ],
          MOTION
        );
        const done = (): void => {
          own.cancel();
          delete after.dataset.tabLine;
          after.style.removeProperty('--tab-line-width');
          after.style.removeProperty('--tab-line-color');
        };
        line.finished.then(done, done);
      }
    }
    fadePanel(after);
  });
}

function fadePanel(tab: HTMLElement): void {
  const root = tab.getRootNode() as ShadowRoot | Document;
  const id = tab.getAttribute('aria-controls');
  const panel =
    (id && root.getElementById(id)) || root.querySelector('[data-tab-panel]');
  if (panel && !tooMany([panel]))
    panel.animate([{ opacity: 0 }, { opacity: 1 }], MOTION);
}

// ---------------------------------------------------------------------------
// Shoelace

const SHOELACE: Record<string, (el: HTMLElement) => string[]> = {
  'sl-alert': () => ['alert.show', 'alert.hide'],
  'sl-details': () => ['details.show', 'details.hide'],
  'sl-dropdown': () => ['dropdown.show', 'dropdown.hide'],
  'sl-dialog': () => [
    'dialog.show',
    'dialog.hide',
    'dialog.overlay.show',
    'dialog.overlay.hide',
  ],
  'sl-drawer': (el) => {
    const placement = el.getAttribute('placement') ?? 'end';
    const side = placement[0].toUpperCase() + placement.slice(1);
    return [
      'drawer.show' + side,
      'drawer.hide' + side,
      'drawer.overlay.show',
      'drawer.overlay.hide',
    ];
  },
};

/** Runs on the event Shoelace sends just before it reads its animation. */
function timeShoelace(event: Event): void {
  const element = event.composedPath()[0];
  if (!(element instanceof HTMLElement) || !isNewConsole()) return;
  const names = SHOELACE[element.localName]?.(element);
  if (!names) return;
  const still =
    reduced.matches ||
    tooMany([element]) ||
    (element.localName === 'sl-details' && !motionAllowed());
  for (const name of names) {
    const { keyframes } = getAnimation(element, name, {
      dir: document.documentElement.dir || 'ltr',
    });
    setAnimation(element, name, {
      keyframes,
      options: { ...MOTION, duration: still ? 0 : MOTION.duration },
    });
  }
}

// ---------------------------------------------------------------------------

let installed = false;

/** Safe to call more than once. */
export function installConsoleMotion(): void {
  if (installed) return;
  installed = true;
  for (const type of ['pointerdown', 'click', 'keydown'])
    document.addEventListener(type, noteAction, {
      capture: true,
      passive: true,
    });
  document.addEventListener(
    'click',
    (event) => {
      if (!event.isTrusted || !motionAllowed()) return;
      for (const node of event.composedPath()) {
        if (!(node instanceof HTMLElement)) continue;
        const root = node.getRootNode();
        // Shoelace moves its own parts, see timeShoelace().
        if (root instanceof ShadowRoot && root.host.localName.startsWith('sl-'))
          continue;
        if (node.localName === 'summary') {
          if (node.parentElement instanceof HTMLDetailsElement)
            moveDetails(node.parentElement);
          return;
        }
        if (node.matches('[aria-expanded][aria-controls]')) {
          movePanel(node);
          return;
        }
        if (node.matches(TAB)) {
          moveTabs(node);
          return;
        }
      }
    },
    true
  );
  document.addEventListener(
    'keydown',
    (event) => {
      if (!event.isTrusted || !/^(Arrow|Home|End)/.test(event.key)) return;
      const tab = event.composedPath()[0];
      if (tab instanceof HTMLElement && tab.matches(TAB) && motionAllowed())
        moveTabs(tab);
    },
    true
  );
  document.addEventListener('sl-show', timeShoelace, true);
  document.addEventListener('sl-hide', timeShoelace, true);
}
