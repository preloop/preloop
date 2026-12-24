import {
  approvalRouteTabs,
  consolePanel,
  legacyConsolePath,
} from '../console-route-aliases';
import {
  navigationFoot,
  navigationTree,
  navOwner,
  type NavAccess,
  type NavEntry,
  type NavLink,
} from './console-navigation';

/** Page chrome for the existing routed view. Detail pages keep their own titles. */
export interface ConsolePage {
  title?: string;
  tabs: NavLink[];
  current?: string;
  sections?: NavLink[];
  more?: NavLink[];
  section?: string;
}

function link(label: string, path: string): NavLink {
  return { label, href: '/console/' + path };
}

/** Resolve the same permitted links as the sidebar, before any sidebar folding. */
export function consolePage(
  pathname: string,
  search: string,
  access: NavAccess,
  tree: readonly NavEntry[] = navigationTree(access),
  foot?: readonly NavEntry[]
): ConsolePage {
  const owner = navOwner(pathname, search);
  const legacy = legacyConsolePath(pathname).slice('/console/'.length);
  const params = new URLSearchParams(search);
  const panel = consolePanel(pathname, params);
  const links = tree.find((entry) => entry.id === owner)?.links ?? [];
  const page: ConsolePage = { tabs: [] };
  const allowed = (id: string): boolean =>
    tree.some((entry) => entry.id === id);
  switch (owner) {
    case 'home':
      if (legacy === '') page.title = 'Home';
      if (legacy === 'delivery') page.title = 'What counts as delivery?';
      break;
    case 'inbox':
      if (legacy === 'attention') page.title = 'Inbox';
      if (legacy === 'tools' && panel === 'workflows') {
        page.title = page.current = 'Approval routes';
        if (links.some((item) => item.href === '/console/inbox/approvals'))
          page.tabs = approvalRouteTabs;
      }
      break;
    case 'sessions':
      if (legacy === 'sessions' || legacy === 'runtime-sessions')
        page.title = 'Sessions';
      break;
    case 'agents': {
      if (legacy.startsWith('agents/')) break;
      const ci = links.find((item) => item.href.endsWith('/ci'));
      const clients = link('Connections', 'agents/connections');
      if (allowed('agents')) {
        page.tabs.push(link('Agents', 'agents'));
        if (allowed('tools')) page.tabs.push(clients);
        else if (ci) page.tabs.push({ ...ci, label: 'Connections' });
        page.tabs.push(link('Extensions', 'agents/extensions'));
      }
      const connections =
        legacy === 'tools' || legacy === 'settings/ci-identities';
      const extension = legacy.startsWith('settings/compliance/extensions/');
      page.current = connections
        ? 'Connections'
        : extension || panel === 'extensions'
          ? 'Extensions'
          : 'Agents';
      if (!extension) page.title = page.current;
      // One name for the CI page: its title, its section link and Find.
      if (legacy === 'settings/ci-identities') page.title = 'CI identities';
      if (connections && ci && allowed('tools')) {
        page.sections = [link('Agent connections', 'agents/connections'), ci];
        page.section = legacy === 'tools' ? 'Agent connections' : ci.label;
      }
      break;
    }
    case 'people': {
      const members = links.find((item) => item.label === 'Members');
      const invitations = links.find((item) => item.label === 'Invitations');
      if (members || invitations)
        page.tabs.push({ ...(members ?? invitations)!, label: 'Members' });
      const teams = links.find((item) => item.label === 'Teams');
      if (teams) page.tabs.push(teams);
      const roles = links.find((item) => item.label === 'Roles');
      if (roles) page.tabs.push(roles);
      page.tabs.push(...links.filter((item) => item.label === 'Access'));
      page.current =
        legacy === 'settings/teams'
          ? 'Teams'
          : legacy === 'settings/access-grants'
            ? 'Access'
            : legacy === 'settings/roles'
              ? 'Roles'
              : 'Members';
      if (page.current === 'Roles') page.title = 'Roles';
      if (legacy === 'settings/users') page.title = 'People';
      if (page.current === 'Access') page.title = 'Access';
      if (page.current === 'Members' && members && invitations) {
        page.sections = [{ ...members, label: 'All members' }, invitations];
        page.section =
          legacy === 'settings/invitations' ? invitations.label : 'All members';
      }
      break;
    }
    case 'devices':
      if (legacy === 'settings/device-fleet' && !params.has('device'))
        page.title = 'Devices';
      break;
    case 'tools':
      page.tabs = [
        link('Servers', 'tools'),
        link('Tool sets', 'tools/tool-sets'),
        link('Native tools', 'tools/native'),
      ];
      page.current =
        panel === 'native'
          ? 'Native tools'
          : panel === 'tool-sets'
            ? 'Tool sets'
            : 'Servers';
      if (page.current !== 'Servers') page.title = page.current;
      break;
    case 'rules': {
      if (legacy === 'rule-editor') break;
      if (allowed('rules'))
        page.tabs.push(
          link('Rules', 'rules'),
          link('Sensitive data', 'rules/sensitive-data'),
          link('Policy file', 'rules/policy-file')
        );
      page.current =
        panel === 'sensitive-data'
          ? 'Sensitive data'
          : panel === 'files'
            ? 'Policy file'
            : 'Rules';
      page.title = page.current;
      if (allowed('rules')) {
        const more: NavLink[] = [];
        if (access.capability('abac_rules'))
          more.push(link('Access rules', 'rules/access-rules'));
        if (access.capability('governance_review'))
          more.push(link('AI usage rules', 'rules/governance'));
        more.push(link('Tools seen', 'rules/tools-seen'));
        page.more = more;
        if (page.current === 'Rules') {
          const selected = more.find((item) => item.href.endsWith('/' + panel));
          page.section = selected?.label ?? 'All rules';
          if (selected) page.sections = [link('All rules', 'rules'), selected];
        }
      }
      break;
    }
    case 'flows': {
      if (legacy.startsWith('flows/') && legacy !== 'flows/proposals') break;
      for (const label of ['Flows', 'Proposals', 'Trackers', 'Runners']) {
        const item = links.find((item) => item.label === label);
        if (item) page.tabs.push(item);
      }
      page.current =
        legacy === 'flows/proposals'
          ? 'Proposals'
          : legacy === 'settings/runners'
            ? 'Runners'
            : /^(issues|trackers)/.test(legacy)
              ? 'Trackers'
              : 'Flows';
      if (legacy === 'flows/proposals') page.title = 'Proposals';
      if (legacy === 'settings/flows') page.title = 'Flow settings';
      if (page.current === 'Trackers') {
        const base = 'flows/trackers/issues';
        page.sections = [
          link('All trackers', 'flows/trackers'),
          link('Similar issues', base),
          link('Compliance', base + '/compliance'),
          link('Dependencies', base + '/dependencies'),
        ];
        page.section =
          legacy === 'issues'
            ? 'Similar issues'
            : legacy === 'issues/compliance'
              ? 'Compliance'
              : legacy === 'issues/dependencies'
                ? 'Dependencies'
                : 'All trackers';
      }
      break;
    }
    case 'runs':
      if (legacy === 'flows/executions') page.title = 'Runs';
      break;
    case 'audit':
      page.tabs = links;
      page.current =
        legacy === 'audit'
          ? 'Events'
          : legacy === 'artifacts'
            ? 'Artifacts'
            : 'Records';
      if (legacy === 'audit') page.title = 'Audit log';
      break;
    case 'spend':
      if (allowed('spend'))
        page.tabs = [
          link('Spend', 'spend'),
          link('Budgets', 'spend/budgets'),
          link('Pricing', 'spend/pricing'),
          link('Gateway traffic', 'spend/gateway'),
        ];
      page.current =
        legacy === 'cost/gateway'
          ? 'Gateway traffic'
          : panel === 'budgets'
            ? 'Budgets'
            : panel === 'pricing'
              ? 'Pricing'
              : 'Spend';
      if (['Budgets', 'Pricing'].includes(page.current))
        page.title = page.current;
      if (page.current === 'Spend' && allowed('spend')) {
        page.sections = [
          link('Overview', 'spend'),
          link('Breakdowns', 'spend/breakdowns'),
          link('Imports and reconciliation', 'spend/imports'),
        ];
        page.section =
          page.sections.find((item) => item.href.endsWith('/' + panel))
            ?.label ?? 'Overview';
        if (page.section !== 'Overview') page.title = page.section;
      }
      break;
    case 'reports':
      page.tabs = links;
      page.current = legacy.startsWith('delivery-reports')
        ? 'Delivery'
        : legacy.startsWith('governance')
          ? 'Weekly review'
          : 'Compliance';
      if (legacy === 'delivery-reports') page.title = 'Delivery';
      break;
    case 'settings': {
      const settings = (foot ?? navigationFoot(access)).find(
        (entry) => entry.id === 'settings'
      );
      if (!settings) break;
      for (const name of ['Account', 'Integrations', 'Personal']) {
        const prefix = '/console/settings/' + name.toLowerCase();
        const sections = settings.links.filter(
          (item) => item.href === prefix || item.href.startsWith(prefix + '/')
        );
        if (!sections.length) continue;
        page.tabs.push({
          label: name,
          href: name === 'Account' ? sections[0]!.href : prefix,
        });
        if (name !== 'Account' && pathname.replace(/\/$/, '') === prefix) {
          page.title = page.current = name;
          page.sections = sections;
          continue;
        }
        const active = sections.find((item) => {
          const section = legacyConsolePath(item.href).slice(
            '/console/'.length
          );
          return legacy === section || legacy.startsWith(section + '/');
        });
        if (!active) continue;
        page.current = name;
        page.sections = sections;
        page.section = active.label;
        if (name === 'Account' && access.can(['manage_account'])) {
          sections.push(link('Single sign-on', 'settings/account?tab=sso'));
          if (legacy === 'settings/account' && panel === 'sso')
            page.title = page.section = 'Single sign-on';
        }
        if (legacy === 'settings/subaccounts') page.title = 'Sub-accounts';
      }
      // A page whose own link is hidden (Plan without billing) still sits
      // under one tab: the one its address is filed under.
      if (!page.current) {
        const filed =
          legacy === 'settings/plan'
            ? '/console/settings/account/plan'
            : pathname;
        page.current = page.tabs.find((tab) =>
          filed.startsWith('/console/settings/' + tab.label.toLowerCase() + '/')
        )?.label;
      }
      break;
    }
    case 'emergency':
      page.title = 'Emergency stop';
  }
  return page;
}
