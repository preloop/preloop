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
      { label: 'Source', sort: 'channel' },
      { label: 'People' },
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
