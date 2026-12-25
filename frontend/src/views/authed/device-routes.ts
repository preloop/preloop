import type { ConsoleRouteShape } from '../../components/console-route-skeleton';
import { hasPermission } from '../../permissions';

/** Devices before its module loads, and the shape the page keeps. */
export function devicesShape(
  permissions: string[] | null,
  manageFleet = false
): ConsoleRouteShape {
  const manage = hasPermission(permissions, 'manage_agents');
  return {
    heading: 'Devices',
    state: 'Compare recent reports with the machines you expect.',
    action: manage
      ? { label: 'Onboard agents', href: '/console/agents?dialog=onboard' }
      : undefined,
    more: [
      ...(manage
        ? [{ label: 'Ask owners', href: '/console/devices?dialog=ask-owners' }]
        : []),
      ...(manageFleet
        ? [
            { label: 'Roster', href: '/console/devices?tab=roster' },
            {
              label: 'Coverage settings',
              href: '/console/devices?tab=settings',
            },
          ]
        : []),
      { label: 'Map', href: '/console/devices?view=canvas' },
      { label: 'Agents', href: '/console/agents' },
      { label: 'Extensions', href: '/console/agents/extensions' },
      ...(manage
        ? [
            {
              label: 'New extensions need approval',
              href: '/console/rules?discovery=1',
            },
          ]
        : []),
      { label: 'Runners', href: '/console/flows/runners' },
      { label: 'Classic device list', href: '/console/devices?classic=1' },
    ],
    filters: ['Search devices', 'All states', 'Group by source'],
    columns: [
      { label: 'Device', sort: 'label' },
      { label: 'Coverage', sort: 'state' },
      { label: 'Last report', sort: 'report', wrap: true },
      { label: 'Source', sort: 'channel', wrap: true },
      { label: 'People', wrap: true },
      { label: 'Agents', wrap: true },
      { label: 'Extensions', wrap: true },
      { label: 'Decision applied', wrap: true },
    ],
    noun: 'machines',
  };
}

export const DEVICE_TABS = [
  'agents',
  'extensions',
  'evidence',
  'findings',
] as const;
export type DeviceTab = (typeof DEVICE_TABS)[number];

export function deviceTab(search: string): DeviceTab {
  const tab = new URLSearchParams(search).get('tab');
  return (DEVICE_TABS as readonly string[]).includes(tab ?? '')
    ? (tab as DeviceTab)
    : 'agents';
}

/** One device before its module loads. */
export function deviceShape(path: string): ConsoleRouteShape {
  return {
    heading: 'Device',
    reader: true,
    tabs: [
      { label: 'Agents', href: path },
      { label: 'Extensions', href: path + '?tab=extensions' },
      { label: 'Evidence', href: path + '?tab=evidence' },
      { label: 'Findings', href: path + '?tab=findings' },
    ],
  };
}

/** Devices sections that keep today's fleet body inside the new frame. */
export type DevicesSection =
  'roster' | 'settings' | 'map' | 'last_seen' | 'fleet_device';

const SECTION_COPY: Record<DevicesSection, [string, string]> = {
  roster: ['Roster', 'The machines you expect, compared with what reports.'],
  settings: [
    'Coverage settings',
    'Which fleet rules run, their thresholds and where alerts go.',
  ],
  map: ['Map', 'People, machines, agents and providers seen recently.'],
  last_seen: [
    'Last seen',
    'Machines by their latest fleet signal, runner heartbeats included.',
  ],
  fleet_device: [
    'Device',
    'Who uses this machine, what runs on it, and what Preloop last heard from it.',
  ],
};

/**
 * The section of Devices a fleet address names, when it opens in the frame.
 *
 * @param search - The address query.
 * A fleet device (any key: a fingerprint, a runner or a host) and the list
 * sorted by last seen are sections too: they keep today's body and reads.
 *
 * @param search - The address query.
 * @returns The section, or null for the rebuilt device list or Classic.
 */
export function devicesSection(search: string): DevicesSection | null {
  const params = new URLSearchParams(search);
  if (params.get('classic') === '1') return null;
  if (params.get('device')) return 'fleet_device';
  const tab = params.get('tab');
  if (tab === 'roster' || tab === 'settings') return tab;
  if (tab && tab !== 'devices') return null;
  if (params.get('view') === 'canvas') return 'map';
  if (lastSeenList(params)) return 'last_seen';
  return null;
}

/**
 * Whether an address names the Last seen list: sorted by last seen, or
 * sorted by device with ``list=last_seen``. A bare ``sort=device`` is a
 * classic link and opens the rebuilt list sorted by name.
 *
 * @param params - The address query.
 * @returns True for the Last seen list.
 */
export function lastSeenList(params: URLSearchParams): boolean {
  const sort = params.get('sort');
  return (
    sort === 'last_seen' ||
    (sort === 'device' && params.get('list') === 'last_seen')
  );
}

/**
 * Roster, coverage settings or Map in the Devices frame: the same page menu
 * as the list, without the section shown, and no list toolbar.
 */
export function devicesSectionShape(
  section: DevicesSection,
  permissions: string[] | null,
  manageFleet = false,
  title?: string
): ConsoleRouteShape {
  const base = devicesShape(permissions, manageFleet);
  const [heading, state] = SECTION_COPY[section];
  return {
    heading: title ?? heading,
    state,
    action: base.action,
    more: base.more?.filter((link) => link.label !== heading),
    reader: true,
  };
}

/**
 * Where a classic fleet finding link opens in the new console.
 *
 * ``?device=fp:<fingerprint>&finding=<id>`` names one finding on a
 * discovered machine, so it opens that machine's Findings tab with the
 * finding selected. Other fleet keys have no device page and stay on the
 * fleet detail, as does an explicit ``classic=1``.
 *
 * @param search - The fleet address query.
 * @returns The device page address, or null to keep today's page.
 */
export function findingDeviceHref(search: string): string | null {
  const params = new URLSearchParams(search);
  const key = params.get('device') ?? '';
  const finding = params.get('finding') ?? '';
  const match = /^fp:([0-9a-f]{64})$/.exec(key);
  if (!match || !finding || params.get('classic') === '1') return null;
  return (
    `/console/devices/${match[1]}?tab=findings&finding=` +
    encodeURIComponent(finding)
  );
}

/** Coverage settings at the rule a finding came from. */
export const ruleSettingsHref = (rule: string): string =>
  '/console/devices?tab=settings#rule-' + encodeURIComponent(rule);
