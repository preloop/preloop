import { consoleHref } from '../console-route-aliases';
import { rememberIntent, type CallerIntent } from './caller-intent';
import { Router } from '../router';

type Parts = Record<string, HTMLElement>;
const reduced = (): boolean =>
  matchMedia('(prefers-reduced-motion: reduce)').matches;

/** Transition names are tree-scoped. Declare them on the document side of
 * ::part, temporarily forwarding the participants through nested Lit hosts.
 */
function exposeParts(parts: Parts): () => void {
  const sheet = new CSSStyleSheet();
  const exports = new Map<Element, string | null>();
  const cleanup: Array<() => void> = [];
  for (const [key, element] of Object.entries(parts)) {
    const name = 'rule-' + key;
    let root = element.getRootNode();
    if (!(root instanceof ShadowRoot)) {
      element.style.viewTransitionName = name;
      cleanup.push(() => (element.style.viewTransitionName = ''));
      continue;
    }
    element.part.add(name);
    cleanup.push(() => element.part.remove(name));
    while (root instanceof ShadowRoot) {
      const host = root.host;
      root = host.getRootNode();
      if (!(root instanceof ShadowRoot)) break;
      const previous = host.getAttribute('exportparts');
      if (!exports.has(host)) exports.set(host, previous);
      host.setAttribute('exportparts', previous ? previous + ',' + name : name);
    }
    const token = CSS.escape(name);
    sheet.insertRule(`::part(${token}){view-transition-name:${token}}`);
  }
  document.adoptedStyleSheets.push(sheet);
  return () => {
    for (const undo of cleanup) undo();
    for (const [host, value] of exports) {
      if (value === null) host.removeAttribute('exportparts');
      else host.setAttribute('exportparts', value);
    }
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter(
      (s) => s !== sheet
    );
  };
}

/** Name only this edit's participants. Several ladders can be open at once. */
export async function transitionRules(
  before: Parts,
  update: () => Promise<Parts>
): Promise<void> {
  if (reduced()) {
    await update();
    return;
  }
  if (
    document.startViewTransition &&
    !document.documentElement.classList.contains('changing-rule')
  ) {
    let cleanup = exposeParts(before);
    document.documentElement.classList.add('changing-rule');
    const transition = document.startViewTransition(async () => {
      const after = await update();
      cleanup();
      cleanup = exposeParts(after);
    });
    // A faster navigation can skip the snapshot while the update still runs.
    void transition.ready.catch(() => undefined);
    try {
      await transition.finished;
    } finally {
      cleanup();
      document.documentElement.classList.remove('changing-rule');
    }
    return;
  }

  const first = new Map(
    Object.entries(before).map(([key, element]) => [
      key,
      element.getBoundingClientRect(),
    ])
  );
  const after = await update();
  for (const [key, element] of Object.entries(after)) {
    const from = first.get(key);
    const to = element.getBoundingClientRect();
    if (!to.width || !to.height) continue;
    const transform = from
      ? `translate(${from.left - to.left}px,${from.top - to.top}px) scale(${Math.min(1, from.width / to.width)},${Math.min(1, from.height / to.height)})`
      : 'translateY(8px)';
    element.animate(
      [
        { transform, transformOrigin: 'top left', opacity: 0.6 },
        { transform: 'none', transformOrigin: 'top left', opacity: 1 },
      ],
      { duration: 210, easing: 'ease-out' }
    );
  }
}

/** The destination supplies its rendered surface after the router mounts it. */
export function openRuleEditor(
  origin: HTMLElement,
  tool?: { name: string; source: string; source_id: string | null },
  rule?: string,
  options: {
    server?: string;
    model?: string;
    back?: string;
    editor?: 'advanced' | 'proposal';
    operation?: 'delete';
    caller?: CallerIntent['caller'];
    intent?: CallerIntent;
  } = {}
): void {
  const params = new URLSearchParams({
    draft: crypto.randomUUID(),
    step: !options.caller && (tool || options.model) ? 'when' : 'scope',
    back: options.back || location.pathname + location.search + location.hash,
  });
  if (tool) {
    params.set('source', tool.source_id || tool.source);
    params.set('tool', tool.name);
  }
  if (options.caller) params.set('caller', options.caller);
  if (options.intent) rememberIntent(params.get('draft')!, options.intent);
  if (options.server) params.set('server', options.server);
  if (options.model) params.set('model', options.model);
  if (options.editor) params.set('editor', 'advanced');
  if (options.editor === 'proposal') params.set('intent', 'propose');
  if (rule) params.set('rule', rule);
  if (options.operation) params.set('operation', options.operation);
  void transitionRules(
    { page: origin },
    () =>
      new Promise<Parts>((resolve) => {
        const finish = (event?: Event): void => {
          window.clearTimeout(timer);
          window.removeEventListener('rule-page-mounted', finish);
          resolve(
            event ? { page: (event as CustomEvent<HTMLElement>).detail } : {}
          );
        };
        const timer = window.setTimeout(finish, 1000);
        window.addEventListener('rule-page-mounted', finish);
        if (!Router.go(consoleHref('/console/rule-editor?' + params))) finish();
      })
  );
}
