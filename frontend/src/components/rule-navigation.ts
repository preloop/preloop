import { html, nothing, type LitElement } from 'lit';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import type { CapabilitySet } from '../capabilities';
import { CONSOLE_ROUTE_ALIASES, consoleHref } from '../console-route-aliases';
import { focusConsoleHeading } from '../console-transition';
import { hasPermission, type UserPermissions } from '../permissions';
import { Router } from '../router';

/** Resolve bookmarks in place, keeping the query, fragment and Back entry. */
export function canonicalRulesAddress(): string {
  const path = location.pathname + location.search + location.hash;
  // Older pins store the Rules panel in the query, even on the new root.
  const target = new URL(consoleHref(path), location.origin);
  const tab = target.searchParams.get('tab');
  if (tab && target.pathname.startsWith('/console/rules')) {
    const panel = CONSOLE_ROUTE_ALIASES.find(
      (alias) => alias.legacy === 'policies' && alias.panel === tab
    );
    if (
      panel &&
      (target.pathname === '/console/rules' ||
        target.pathname === '/console/' + panel.path)
    ) {
      target.pathname = '/console/' + panel.path;
      target.searchParams.delete('tab');
    }
  }
  const href = target.pathname + target.search + target.hash;
  if (href !== path && href.startsWith('/console/rules'))
    history.replaceState(history.state, '', href);
  return location.href;
}

/** A reused host does not run the outlet transition on every tab change. */
export function focusRulesPage(host: LitElement): void {
  const root = host.renderRoot;
  const heading = root.querySelector<HTMLElement>('h1');
  if (heading && host.isConnected) focusConsoleHeading(heading);
  const tab = root.querySelector<HTMLElement>('nav [aria-current=page]');
  const nav = tab?.parentElement;
  if (tab && nav && nav.scrollWidth > nav.clientWidth) {
    const gap =
      tab.getBoundingClientRect().right - nav.getBoundingClientRect().right;
    nav.scrollLeft = Math.max(0, nav.scrollLeft + gap);
  }
}

/** Panel actions stay together before the shared secondary destinations. */
export function rulesMore(
  permissions: UserPermissions,
  capabilities: CapabilitySet | undefined,
  builtin: boolean,
  actions: unknown = nothing
): unknown {
  const can = (permission: string): boolean =>
    hasPermission(permissions, permission);
  if (!can('view_policies')) return nothing;
  return html`<sl-dropdown hoist placement="bottom-end">
    <sl-button slot="trigger" size="small" caret>More</sl-button>
    <sl-menu
      @sl-select=${(event: CustomEvent) => {
        const path = event.detail.item.value;
        if (path) Router.go(path);
      }}
    >
      ${actions}
      ${actions !== nothing ? html`<sl-divider></sl-divider>` : nothing}
      ${capabilities?.has('abac_rules') ? html`<sl-menu-item value="/console/rules/access-rules">Access rules</sl-menu-item>` : nothing}
      ${capabilities?.has('governance_review') ? html`<sl-menu-item value="/console/rules/governance">AI usage policy</sl-menu-item>` : nothing}
      <sl-menu-item value="/console/rules/tools-seen">Tools seen</sl-menu-item>
      <sl-menu-item value="/console/rules?defaults=1"
        >Policy defaults</sl-menu-item
      >
      <sl-menu-item value="/console/rules?editor=advanced"
        >Model rules and server coverage</sl-menu-item
      >
      ${can('manage_tools') ? html`<sl-menu-item value="/console/rules/edit?editor=advanced">Advanced conditions and past calls</sl-menu-item>` : nothing}
      ${can('manage_agents') ? html`<sl-menu-item value="/console/rules?discovery=1">New extensions need approval</sl-menu-item>` : nothing}
      ${builtin ? html`<sl-menu-item value="/console/rules/edit?builtin=preloop_agent">Preloop agent · Built-in rule</sl-menu-item>` : nothing}
    </sl-menu></sl-dropdown
  >`;
}
