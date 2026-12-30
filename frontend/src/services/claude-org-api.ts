import { REST_API_PREFIX } from '../api-path';
import {
  extractErrorMessage,
  fetchWithAuth,
  reviewedWriteCurrent,
} from '../api';

export type BlockSection =
  'tools' | 'routing' | 'discovery' | 'overlay' | 'telemetry' | 'local_setup';
type BootstrapMode = 'auto' | 'offer' | 'off';
type HookFailMode = 'open' | 'closed';
export type DeviceAction = 'verify' | 'reject' | 'offboard';
export type KeyAction = 'rotate' | 'revoke';

export interface ClaudeOrgConnection {
  id: string;
  name: string;
  claude_organization_uuid: string;
  api_key_id: string | null;
  allowed_email_domains: string[];
  enabled: boolean;
  created_at: string;
  updated_at: string;
  failure_count: number;
  last_error: string | null;
  last_error_at: string | null;
  /** HTTP status of the latest failure, as the seat received it. */
  last_error_status_code?: number | null;
  /** Upstream error type or Preloop's refusal reason. */
  last_error_type?: string | null;
  /** True for a rate limit, overload or dropped connection. */
  last_error_transient?: boolean | null;
  /** Seats that have routed through the gateway; absent on older servers. */
  block_sections?: BlockSection[];
  discovery_enabled?: boolean;
  bootstrap_mode?: BootstrapMode;
  hook_fail_mode?: HookFailMode;
  allow_device_opt_out?: boolean;
  /** Telemetry section asks Claude Code for tool details; absent on older servers. */
  telemetry_tool_details?: boolean;
  seat_count?: number;
  last_seat_at?: string | null;
  /** Seats whose plugins directory is read-only (last 7 days). */
  plugin_read_only_seats?: number;
  /** Seats where a session started before the plugin was installed. */
  plugin_not_installed_seats?: number;
  plugin_missing_last_at?: string | null;
  auto_invite?: boolean;
  invite_claimed?: boolean;
  seat_invitation_domains?: string[] | null;
  seat_invitation_role_id?: string | null;
}

/** A Claude seat the gateway has seen through a connection. */
export interface ClaudeOrgSeat {
  email: string | null;
  linked_user_id: string | null;
  identity_state?: 'claimed' | 'verified';
  has_claimed_devices?: boolean;
  first_seen_at: string;
  last_seen_at: string;
}

export interface ClaudeOrgManagedSettings {
  tool_governance_settings: Record<string, unknown>;
  managed_settings: Record<string, unknown>;
  hooks_block: Record<string, unknown>;
  notes: string[];
  composed_settings?: Record<string, unknown>;
  revision?: string;
  block_copied_revision?: string | null;
  enrollment_key_created_at?: string | null;
  review_items_as_of?: string;
  initial_bootstrap_mode?: BootstrapMode;
  sections?: {
    id: BlockSection;
    enabled: boolean;
    keys: string[];
    review_items: string[];
  }[];
  warnings?: string[];
  seats_on_revision?: { current: number; older: number; unknown: number };
}

export interface ClaudeOrgConnectionCreate {
  name: string;
  claude_organization_uuid: string;
  allowed_email_domains?: string[];
  /** Confirm connecting an organization another account has connected. */
  transfer?: boolean;
}

export interface ClaudeOrgConnectionUpdate {
  auto_invite?: boolean;
  invite_claimed?: boolean;
  seat_invitation_domains?: string[] | null;
  seat_invitation_role_id?: string | null;
  name?: string;
  allowed_email_domains?: string[];
  enabled?: boolean;
  block_sections?: BlockSection[];
  block_copied_revision?: string;
  discovery_enabled?: boolean;
  bootstrap_mode?: BootstrapMode;
  hook_fail_mode?: HookFailMode;
  allow_device_opt_out?: boolean;
  telemetry_tool_details?: boolean;
}

export interface ClaudeOrgDevice {
  id: string;
  seat_email: string | null;
  identity_state: 'claimed' | 'verified' | 'rejected';
  verified_via: 'gateway' | 'admin' | null;
  member_user_id: string | null;
  os: string | null;
  arch: string | null;
  workstation_fingerprint: string | null;
  device_label: string | null;
  bootstrap_state: string;
  bootstrap_reason: string | null;
  plugin_version: string | null;
  cli_version: string | null;
  policy_revision: string | null;
  /** The latest report came from a plugin with no writable data directory. */
  stateless?: boolean;
  last_report_at: string | null;
}

export interface ClaudeOrgDevicePage {
  items: ClaudeOrgDevice[];
  total: number;
  offset: number;
  limit: number;
  bootstrap_counts: Record<string, number>;
  capacity?: {
    active: number;
    limit: number;
    unidentified: number;
    unidentified_limit: number;
  };
}

/** A refused request, with the HTTP status so the view can tell 403 apart. */
export class ClaudeOrgApiError extends Error {
  readonly status: number;
  /** The refusal's machine-readable case, when the server sent one. */
  readonly code: string | null;
  constructor(message: string, status: number, code: string | null = null) {
    super(message);
    this.name = 'ClaudeOrgApiError';
    this.status = status;
    this.code = code;
  }
}

/** 409 code: the organization is connected in another Preloop account. */
export const CONNECTED_ELSEWHERE = 'connected_in_another_account';

const BASE = REST_API_PREFIX + '/account/claude-org-connections';

async function request<T>(
  path: string,
  method = 'GET',
  body?: unknown,
  seat?: { email: string; current: () => boolean }
): Promise<T> {
  const response = await fetchWithAuth(BASE + path, {
    method,
    cache: 'no-store',
    ...(body === undefined
      ? {}
      : {
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }),
  });
  if (!response.ok) {
    let message = 'The request could not be completed.';
    let code: string | null = null;
    let confirmation: unknown;
    try {
      const data = await response.json();
      message = extractErrorMessage(data, message);
      confirmation = data?.detail?.confirmation;
      if (typeof data?.detail?.code === 'string') code = data.detail.code;
    } catch {
      // Keep the generic message when the body is not JSON.
    }
    if (
      seat &&
      response.status === 402 &&
      code === 'seat_confirmation_required' &&
      typeof confirmation === 'string' &&
      seat.current()
    ) {
      const { confirmSeat } = await import('../components/seat-confirmation');
      if (
        (await confirmSeat(seat.email, message, seat.current)) &&
        seat.current()
      )
        return request(path, method, {
          email: seat.email,
          seat_confirmation: confirmation,
        });
      throw new ClaudeOrgApiError(
        'Invitation cancelled. No charge was added.',
        409
      );
    }
    throw new ClaudeOrgApiError(message, response.status, code);
  }
  return response.status === 204 ? (undefined as T) : response.json();
}

const id = encodeURIComponent;

export const claudeOrgApi = {
  list: (): Promise<ClaudeOrgConnection[]> => request(''),
  create: (body: ClaudeOrgConnectionCreate): Promise<ClaudeOrgConnection> =>
    request('', 'POST', body),
  update: (
    connectionId: string,
    body: ClaudeOrgConnectionUpdate
  ): Promise<ClaudeOrgConnection> =>
    request(`/${id(connectionId)}`, 'PATCH', body),
  remove: (connectionId: string): Promise<void> =>
    request(`/${id(connectionId)}`, 'DELETE'),
  managedSettings: (connectionId: string): Promise<ClaudeOrgManagedSettings> =>
    request(`/${id(connectionId)}/managed-settings`),
  pendingSeatInvitations: (
    connectionId: string
  ): Promise<{ id: string; email: string }[]> =>
    request(`/${id(connectionId)}/seat-invitations`),
  inviteSeat: (
    connectionId: string,
    email: string
  ): Promise<import('../types').InvitationEmailDelivery> =>
    request(
      `/${id(connectionId)}/seat-invitations`,
      'POST',
      { email },
      { email, current: reviewedWriteCurrent() }
    ),
  devices: (connectionId: string, offset = 0): Promise<ClaudeOrgDevicePage> =>
    request(`/${id(connectionId)}/devices?limit=25&offset=${offset}`),
  deviceAction: (
    connectionId: string,
    deviceId: string,
    action: DeviceAction
  ): Promise<unknown> =>
    request(`/${id(connectionId)}/devices/${id(deviceId)}/${action}`, 'POST'),
  offboardAll: (connectionId: string): Promise<unknown> =>
    request(`/${id(connectionId)}/devices/offboard-all`, 'POST'),
  keyAction: (connectionId: string, action: KeyAction): Promise<unknown> =>
    request(`/${id(connectionId)}/enrollment-key/${action}`, 'POST'),
  seats: (connectionId: string): Promise<ClaudeOrgSeat[]> =>
    request(`/${id(connectionId)}/seats`),
};

const UUID_PATTERN =
  /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;

/**
 * The Claude organization UUID in whatever the admin pasted: the bare UUID,
 * a claude.ai admin URL, or a Claude Code `/status` line. Lowercased, or
 * null when the text holds no UUID.
 */
export function parseClaudeOrgId(value: string): string | null {
  const match = value.match(UUID_PATTERN);
  return match ? match[0].toLowerCase() : null;
}

/** Splits "example.com, Example.org" into ["example.com", "example.org"]. */
export function parseDomains(value: string): string[] {
  return value
    .split(',')
    .map((part) => part.trim().toLowerCase())
    .filter(Boolean);
}
