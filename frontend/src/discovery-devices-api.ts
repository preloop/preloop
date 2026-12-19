import { consoleHref } from './console-route-aliases';
/**
 * Devices that report discovery, and the people behind them.
 *
 * Core routes under `/agents/discovery-devices` (permission `view_agents`).
 * A device is named, best first, by an admin label, the hostname the device
 * reported, a runner's hostname, or the hostname recorded at onboarding. The
 * fingerprint is only a secondary identifier.
 */
import { REST_API_PREFIX } from './api-path';
import { fetchWithAuth } from './api';
import { osLabel } from './device-fleet-api';
import type { ExtensionKey } from './extension-inventory-api';

export interface DevicePerson {
  id: string;
  name: string;
  /** Null for viewers who may not see the user list. */
  email: string | null;
  /** Credited only through a Claude seat's unverified email claim. */
  claimed?: boolean;
}

export interface EnrolledAgent {
  id: string;
  name: string;
  /** The agent's `role` tag, when set. */
  role: string | null;
}

export interface DeviceAgent {
  agent_kind: string;
  version: string | null;
  onboarded: boolean;
  /** Managed agents onboarded on this device; absent from older servers. */
  enrolled?: EnrolledAgent[];
}

export type DeviceNameSource =
  | 'label'
  | 'reported_hostname'
  | 'runner_hostname'
  | 'runner_name'
  | 'enrollment_hostname';

export interface CodexManagedPolicy {
  sources: (
    | 'system_requirements'
    | 'system_config'
    | 'system_hooks'
    | 'legacy_managed_config'
    | 'mdm_requirements'
    | 'mdm_config'
  )[];
  blocks: (
    | 'mcp_servers.allowlist'
    | 'allow_managed_hooks_only'
    | 'features.hooks_off'
    | 'features.plugins_off'
    | 'marketplaces.restricted'
    | 'model_provider.enforced'
  )[];
  provider: 'preloop' | 'other' | 'none';
  cloud: 'not_inspected';
  incomplete?: boolean;
}

export interface DiscoveryDevice {
  fingerprint: string;
  name: string | null;
  name_source: DeviceNameSource | null;
  label: string | null;
  hostname: string | null;
  os: string | null;
  os_version: string | null;
  os_user: string | null;
  hardware_model: string | null;
  serial_number: string | null;
  cli_version: string | null;
  reported_at: string | null;
  people: DevicePerson[];
  agents: DeviceAgent[];
  codex_managed_policies?: CodexManagedPolicy[];
  extension_count: number;
  first_seen_at: string | null;
  last_seen_at: string | null;
  runner_ids: string[];
}

export interface DiscoveryDeviceList {
  items: DiscoveryDevice[];
  versions_visible: boolean;
  /** More devices exist than the list carries. */
  truncated?: boolean;
}

async function agentsRequest<T>(
  path: string,
  init?: RequestInit & { signal?: AbortSignal }
): Promise<T> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}/agents${path}`, {
    ...init,
    headers: init?.body
      ? { 'Content-Type': 'application/json', ...(init.headers ?? {}) }
      : init?.headers,
  });
  if (response.status === 404) throw new NotFoundError();
  if (!response.ok)
    throw new Error(
      response.status === 403
        ? 'You do not have permission to see this.'
        : 'This could not be loaded. Retry to refresh it.'
    );
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

/** The record does not exist, or the account never saw it. */
export class NotFoundError extends Error {
  constructor() {
    super('Not found');
  }
}

/** Fingerprints per request; 40 ids keep the URL near 3 KB. */
export const FINGERPRINT_BATCH = 40;

export function getDiscoveryDevices(
  options: {
    personId?: string;
    /** Only these devices; an empty list asks for nothing. */
    fingerprints?: string[];
    signal?: AbortSignal;
  } = {}
): Promise<DiscoveryDeviceList> {
  const wanted = options.fingerprints;
  if (wanted && wanted.length > FINGERPRINT_BATCH) {
    // Keep each request line well under proxy limits (~77 bytes per id).
    const batches: string[][] = [];
    for (let i = 0; i < wanted.length; i += FINGERPRINT_BATCH)
      batches.push(wanted.slice(i, i + FINGERPRINT_BATCH));
    return Promise.all(
      batches.map((fingerprints) =>
        getDiscoveryDevices({ ...options, fingerprints })
      )
    ).then((lists) => ({
      items: lists.flatMap((l) => l.items),
      versions_visible: lists.every((l) => l.versions_visible),
      truncated: lists.some((l) => l.truncated),
    }));
  }
  if (wanted && wanted.length === 0)
    return Promise.resolve({ items: [], versions_visible: false });
  const params = new URLSearchParams();
  if (options.personId) params.set('person_id', options.personId);
  for (const fp of options.fingerprints ?? []) params.append('fingerprint', fp);
  const query = params.size ? `?${params}` : '';
  return agentsRequest(`/discovery-devices${query}`, {
    signal: options.signal,
  });
}

export function getDiscoveryDevice(
  fingerprint: string,
  signal?: AbortSignal
): Promise<DiscoveryDevice> {
  return agentsRequest(
    `/discovery-devices/${encodeURIComponent(fingerprint)}`,
    { signal }
  );
}

export function deleteDiscoveryDevice(fingerprint: string): Promise<void> {
  return agentsRequest<void>(
    `/discovery-devices/${encodeURIComponent(fingerprint)}`,
    { method: 'DELETE' }
  );
}

export function setDeviceLabel(
  fingerprint: string,
  label: string | null
): Promise<DiscoveryDevice> {
  return agentsRequest(
    `/discovery-devices/${encodeURIComponent(fingerprint)}/label`,
    { method: 'PUT', body: JSON.stringify({ label }) }
  );
}

/**
 * How a device reads in a list: its name, else what is known about it
 * (owner, OS), never a bare hash when anything better exists.
 */
export function deviceName(
  device: Pick<DiscoveryDevice, 'name' | 'people' | 'os' | 'fingerprint'>
): string {
  if (device.name) return device.name;
  const owner = device.people[0]?.name;
  const os = device.os ? osLabel(device.os) : null;
  if (owner && os) return `${owner}'s ${os} device`;
  if (owner) return `${owner}'s device`;
  if (os) return `${os} device ${device.fingerprint.slice(0, 8)}`;
  return `Device ${device.fingerprint.slice(0, 8)}`;
}

/** Secondary line for a device: owner and OS, as lists show it. */
export function deviceContext(device: DiscoveryDevice): string {
  return [
    device.people.map((p) => p.name).join(', ') || null,
    device.os
      ? [osLabel(device.os), device.os_version].filter(Boolean).join(' ')
      : null,
  ]
    .filter(Boolean)
    .join(' · ');
}

/** Mirrors the server's label limit (DEVICE_LABEL_MAX_LENGTH). */
export const DEVICE_LABEL_MAX_LENGTH = 80;

/**
 * A discovery fingerprint, as opposed to a runner id that stands in for a
 * device only a runner saw; only fingerprints have a device page.
 */
export const isFingerprint = (key: string): boolean =>
  /^[0-9a-f]{64}$/.test(key);

export const deviceHref = (fingerprint: string): string =>
  consoleHref(
    `/console/settings/compliance/devices/${encodeURIComponent(fingerprint)}`
  );

export const personHref = (id: string): string =>
  consoleHref(`/console/settings/users/${encodeURIComponent(id)}`);

export const extensionHref = (
  key: Pick<ExtensionKey, 'agent_kind' | 'extension_kind' | 'extension_id'>
): string =>
  consoleHref(
    `/console/settings/compliance/extensions/${[
      key.agent_kind,
      key.extension_kind,
      key.extension_id,
    ]
      .map(encodeURIComponent)
      .join('/')}`
  );

/** Index a device list by fingerprint and its people by id. */
export function indexDirectory(devices: DiscoveryDevice[]): {
  devices: Map<string, DiscoveryDevice>;
  people: Map<string, DevicePerson>;
} {
  const byFp = new Map<string, DiscoveryDevice>();
  const people = new Map<string, DevicePerson>();
  for (const device of devices) {
    byFp.set(device.fingerprint, device);
    for (const person of device.people) {
      // Claimed on every device that names them, or not claimed at all.
      const held = people.get(person.id);
      people.set(
        person.id,
        held
          ? { ...person, claimed: !!held.claimed && !!person.claimed }
          : person
      );
    }
  }
  return { devices: byFp, people };
}
