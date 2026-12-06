import { fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';

export type OverlayPlatform = 'darwin' | 'linux' | 'windows';
export interface EnforcementOptions {
  block_unapproved_plugins: boolean;
  restrict_marketplaces: boolean;
  managed_hooks_only: boolean;
  block_user_project_skills: boolean;
  disable_skill_shell: boolean;
  disable_sideload_flags: boolean;
  block_unapproved_mcp_servers?: boolean;
  deliver_to_devices?: boolean;
  deny_unapproved_at_runtime?: boolean;
}
export interface Marketplace {
  name: string;
  state: 'allowed' | 'blocked';
  register: boolean;
  source: { source: string; [key: string]: unknown };
}
export interface EnforcementPolicy {
  revision: number;
  options: EnforcementOptions;
  marketplaces: Marketplace[];
  updated_at?: string | null;
}
export interface RenderedOverlay {
  settings_json: string;
  policy_revision_hash: string;
  keys: string[];
  omitted: Array<{ key: string; subject: string | null; reason: string }>;
  inputs: {
    policy_revision: number;
    approvals_updated_at: string | null;
    approval_count: number;
  };
  platform: OverlayPlatform;
  target_path: string;
  minimum_claude_code_version: string;
  vendor_console_status: 'unverified_for_preloop_routed_agents';
}
export interface OverlayRegistration {
  manifest: { app_id: string; platform: string; policy_revision_hash: string };
  registered_at: string;
}
const base = `${REST_API_PREFIX}/agents/extension-policy/claude_code`;
async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetchWithAuth(url, init);
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const detail =
      typeof body.detail === 'string'
        ? body.detail
        : Array.isArray(body.detail)
          ? body.detail.map((d: { msg: string }) => d.msg).join('; ')
          : `Request failed (${response.status})`;
    throw new Error(detail);
  }
  return response.json() as Promise<T>;
}
export const getEnforcementPolicy = (): Promise<EnforcementPolicy> =>
  request(base);
export const saveEnforcementPolicy = (
  policy: EnforcementPolicy
): Promise<EnforcementPolicy> =>
  request(base, {
    method: 'PUT',
    headers: {
      'Content-Type': 'application/json',
      'If-Match': String(policy.revision),
    },
    body: JSON.stringify({
      marketplaces: policy.marketplaces,
      options: policy.options,
    }),
  });
export const renderEnforcementPolicy = (
  platform: OverlayPlatform
): Promise<RenderedOverlay> =>
  request(`${base}/managed-settings?platform=${platform}`);
export async function getOverlayRegistrations(): Promise<
  OverlayRegistration[]
> {
  return (
    await request<{ bundles: OverlayRegistration[] }>(
      `${REST_API_PREFIX}/agents/managed-config/bundles`
    )
  ).bundles;
}
export interface DeviceDelivery {
  workstation_fingerprint: string;
  platform: OverlayPlatform;
  state: 'delivered' | 'not_delivered' | 'removed';
  policy_revision_hash: string | null;
  reason: string | null;
  target_path: string | null;
  reported_at: string;
  current: boolean;
}
export interface DeliverySummary {
  enabled: boolean;
  devices: DeviceDelivery[];
  delivered_current: number;
  not_delivered: number;
  stale: number;
  organization_source_unverified?: number;
  governed_devices: number;
}
export interface ExtensionEnforcementStatus {
  agent_kind: string;
  extension_kind: string;
  extension_id: string;
  approval_state: string;
  status: 'blocked' | 'runtime_denied' | 'will_block' | 'cannot_block' | 'n_a';
  mechanism: string | null;
  blocked_devices: number;
  total_devices: number;
  reason: string;
}
export const getDeliverySummary = (): Promise<DeliverySummary> =>
  request(`${base}/deliveries`);
export interface ExtensionIdentity {
  agent_kind: string;
  extension_kind: string;
  extension_id: string;
}
/** One request for a whole page of identities. */
export const getExtensionEnforcementStatuses = (
  identities: ExtensionIdentity[]
): Promise<ExtensionEnforcementStatus[]> =>
  request(`${REST_API_PREFIX}/agents/extension-policy/status`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(identities),
  });
