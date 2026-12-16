/** Test-only calculations for the local Chromium timing run. All times in ms. */
export type Mode = 'cold' | 'pointer' | 'focus';

export interface Sample {
  paint?: number;
  content?: number;
  feedback?: number;
  sections: Record<string, number>;
  longest: number;
  shift: number;
  rows: number;
  issues: string[];
}

export function assess(samples: Sample[], expected: number, mode: Mode) {
  const issues = new Set(samples.flatMap((s) => s.issues));
  if (samples.length !== expected || !expected)
    issues.add('missing navigation');
  for (const s of samples) {
    if (!Number.isFinite(s.paint) || s.paint! > 100)
      issues.add('paint missing or over 100 ms');
    if (!Number.isFinite(s.content)) issues.add('missing useful content');
    if (mode === 'cold' && (!Number.isFinite(s.feedback) || s.feedback! > 50))
      issues.add('tap feedback missing or over 50 ms');
    if (s.longest > 200) issues.add('task over 200 ms');
    if (s.shift > 0) issues.add('layout shift');
    if (s.rows > 100) issues.add('more than two live pages');
  }
  const times = samples
    .flatMap((s) => (s.content === undefined ? [] : [s.content]))
    .sort((a, b) => a - b);
  const p95 = times[Math.ceil(times.length * 0.95) - 1];
  if (p95 > (mode === 'cold' ? 1000 : 400)) issues.add('useful content p95');
  return { p95, issues: [...issues] };
}

// Keep only timing metadata. Trace args can include URLs and page text.
export interface Tick {
  name: string;
  ts: number;
  ph: string;
  id?: string;
  pid: number;
}

export function presentation(
  ticks: Tick[],
  label: string,
  inputDelay: number
): number | undefined {
  const start = ticks.find((t) => t.name === 'console-input');
  const mark = ticks.find((t) => t.name === label);
  if (!start || !mark || mark.ts < start.ts) return;
  const frames = ticks.filter(
    (t) => t.pid === mark.pid && t.name === 'AnimationFrame::Render'
  );
  const render = frames.find(
    (t) =>
      t.ph === 'b' &&
      t.ts <= mark.ts &&
      frames.some(
        (end) => end.id === t.id && end.ph === 'e' && end.ts >= mark.ts
      )
  );
  if (!render?.id) return;
  const shown = ticks.find(
    (t) =>
      t.pid === mark.pid &&
      t.id === render.id &&
      t.name === 'AnimationFrame::Presentation' &&
      t.ts >= mark.ts
  );
  if (shown) return (shown.ts - start.ts) / 1000 + inputDelay;
}

export interface Destination {
  leaf: string;
  useful: string;
  list?: string;
  sections?: Record<string, string>;
  inline?: boolean;
}

export interface Observation {
  delay: number;
  shift: number;
  longest: number;
  rows: number;
  issues: string[];
  ready: boolean;
  returning?: boolean;
}

declare global {
  interface Window {
    consoleObservation: Observation;
    finishConsoleObservation: () => void;
  }
}

/** Serialized into Chromium before the real input, with no app imports. */
export function observe({
  target,
  destination,
  keyboard,
}: {
  target: Element;
  destination: Destination;
  keyboard: boolean;
}) {
  const shell =
    target.closest('console-shell') ??
    document
      .querySelector('lit-app')
      ?.shadowRoot?.querySelector('console-shell') ??
    document.querySelector('console-shell');
  if (!shell) throw Error('missing shell');
  const navigation = () =>
    Array.from(
      shell.shadowRoot
        ?.querySelector('console-navigation')
        ?.shadowRoot?.querySelectorAll<HTMLAnchorElement>(
          '.static nav a[data-entry]'
        ) ??
        shell.shadowRoot?.querySelectorAll<HTMLAnchorElement>('nav a[href]') ??
        [],
      (link) => link.pathname
    );
  const before = navigation();
  const state: Observation = (window.consoleObservation = {
    delay: 0,
    shift: 0,
    longest: 0,
    rows: 0,
    issues: [],
    ready: false,
  });
  const visible = (el: Element) => {
    const rect = el.getBoundingClientRect();
    return (
      rect.width > 0 &&
      rect.height > 0 &&
      rect.bottom > 0 &&
      rect.right > 0 &&
      rect.top < innerHeight &&
      rect.left < innerWidth &&
      el.checkVisibility({ opacityProperty: true, visibilityProperty: true })
    );
  };
  // Descend only into known rendering components, avoiding a walk through
  // thousands of icons and controls on each frame of an unbounded legacy list.
  function find(root: Element, selector: string): Element[] {
    const scope = root.shadowRoot ?? root;
    const matches = Array.from(scope.querySelectorAll(selector));
    for (const child of scope.querySelectorAll(
      'view-header,data-table,tools-editor-component,preloop-session-observer,session-list-panel,console-skeleton,tool-list-item,console-route-skeleton,console-windowed-list,agent-inventory,connections-view,ci-directory,server-inventory,tool-directory-list,inspect-tool,tool-sets-panel,tool-set-directory,sessions-collection,session-table,work-case,inbox-needs-you,console-runs-page,flow-windowed-list,console-flow-groups,plan-rows,plan-card,dashboard-view,budget-policy-editor,budgets-view'
    )) {
      if (child.shadowRoot) matches.push(...find(child, selector));
    }
    return matches;
  }
  const marked = new Set<string>();
  function mark(name: string) {
    if (marked.has(name)) return;
    performance.mark('console-' + name);
    marked.add(name);
  }
  let raf = 0;
  let start = Infinity;
  function collect(entries: PerformanceEntry[]) {
    for (const entry of entries) {
      if (entry.startTime < start) continue;
      if (entry.entryType === 'longtask')
        state.longest = Math.max(state.longest, entry.duration);
      // Include recent-input shifts as these are exactly the fills being tested.
      if (entry.entryType === 'layout-shift' && !state.returning)
        state.shift += (entry as PerformanceEntry & { value: number }).value;
    }
  }
  const observer = new PerformanceObserver((list) =>
    collect(list.getEntries())
  );
  for (const type of ['longtask', 'layout-shift']) {
    if (!PerformanceObserver.supportedEntryTypes.includes(type))
      throw Error('missing ' + type);
    observer.observe({ type });
  }
  const pressed = (element: Element) => {
    const css = getComputedStyle(element);
    return [
      css.color,
      css.backgroundColor,
      css.boxShadow,
      css.transform,
      css.opacity,
    ].join();
  };
  // Activating a link in the phone drawer removes the entire panel. The
  // disappearance of the visible panel is feedback even without a pressed frame.
  const panel = target.closest('[data-console-panel]');
  const drawer = panel && visible(panel) ? panel : null;
  const initial = pressed(target);
  const expanded = target.getAttribute('aria-expanded');
  function frame() {
    raf = requestAnimationFrame(frame);
    if (state.returning) return;
    if (drawer && !drawer.isConnected) mark('feedback');
    if (
      !marked.has('feedback') &&
      visible(target) &&
      (pressed(target) !== initial ||
        target.getAttribute('aria-expanded') !== expanded ||
        target.matches(
          '[aria-busy=true],[aria-pressed=true],[aria-current=page],.pending'
        ))
    )
      mark('feedback');
    const leaf = shell!.querySelector(destination.leaf);
    // The router fills the light-DOM outlet while importing a page. The
    // shell's identity gate uses the same shape in its own shadow root.
    const skeleton =
      shell!.querySelector(':scope > console-route-skeleton') ??
      shell!.shadowRoot?.querySelector(
        'console-skeleton,console-route-skeleton,[data-route-skeleton]'
      );
    if (!leaf && !skeleton) return;
    if (
      !marked.has('paint') &&
      skeleton &&
      visible(skeleton) &&
      find(skeleton, 'h1,[data-skeleton-heading]').some(visible) &&
      find(skeleton, '[data-skeleton-row],.skeleton-row').some(visible) &&
      (!destination.list ||
        find(skeleton, '[data-skeleton-count],.skeleton-count').some(visible))
    )
      mark('paint');
    if (!leaf) return;
    const fact =
      !state.ready &&
      find(leaf, destination.useful).some(
        (el) =>
          visible(el) &&
          !el.closest('[aria-busy=true], [inert], [data-skeleton]') &&
          Boolean(el.textContent?.trim() || el.shadowRoot?.textContent?.trim())
      );
    const title =
      !state.ready &&
      find(leaf, 'h1,[role=heading]').some(
        (el) => visible(el) && el.textContent?.trim()
      );
    if (
      title &&
      !destination.inline &&
      !marked.has('paint') &&
      find(
        leaf,
        '.tools-placeholder sl-skeleton,.session-list-preview .session-preview-row,[data-skeleton-row]'
      ).some(visible) &&
      (find(leaf, '[slot="count"],.tool-count,[data-skeleton-count]').some(
        visible
      ) ||
        (!destination.list &&
          find(leaf, '[data-skeleton-facts]').some(visible)))
    )
      mark('paint');
    if (fact && (title || destination.inline)) {
      mark('paint');
      mark('content');
      state.ready = true;
    }

    for (const [name, selector] of Object.entries(destination.sections ?? {})) {
      if (
        !marked.has(name) &&
        find(leaf, selector).some((el) => {
          const scope = el.shadowRoot ?? el;
          return (
            visible(el) &&
            !scope.querySelector('sl-skeleton,[aria-busy=true],sl-spinner') &&
            !!scope.textContent?.trim()
          );
        })
      )
        mark(name);
    }
    if (destination.list)
      state.rows = Math.max(state.rows, find(leaf, destination.list).length);
  }
  document.addEventListener(
    keyboard ? 'keydown' : 'pointerdown',
    (event) => {
      start = event.timeStamp;
      state.delay = performance.mark('console-input').startTime - start;
      raf = requestAnimationFrame(frame);
    },
    { once: true, capture: true }
  );
  window.finishConsoleObservation = () => {
    cancelAnimationFrame(raf);
    collect(observer.takeRecords());
    observer.disconnect();
    if (!shell.isConnected) state.issues.push('remounted shell');
    const after = navigation();
    // Newly revealed entries can appear between existing destinations.
    const retained = before.filter((path) => after.includes(path));
    if (
      retained.join() !== after.filter((path) => before.includes(path)).join()
    )
      state.issues.push('existing navigation reordered');
    if (!marked.has('content')) state.issues.push('missing first visible fact');
  };
}

/** The flows API returns a count header with an empty body at limit zero. */
export function readSize(resource: string, url: URL, total?: string): string {
  const size =
    url.searchParams.get('limit') ??
    url.searchParams.get('page_size') ??
    'unbounded';
  if (
    /^flows(\/summary)?$/.test(resource) &&
    size === '0' &&
    total &&
    /^\d+$/.test(total)
  )
    return 'count';
  return size;
}
