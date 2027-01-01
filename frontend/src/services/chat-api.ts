import { REST_API_PREFIX } from '../api-path';
import { ApiError, fetchWithAuth } from '../api';

export type ChatProvider = 'slack' | 'mattermost' | 'discord' | 'teams';

export interface ChatConnection {
  id: string;
  provider: ChatProvider;
  workspace_id: string;
  open_dm_url?: string | null;
  external_user_label?: string | null;
  slack_app_id?: string | null;
  name: string;
  enabled: boolean;
  default_flow_id?: string | null;
  linked: boolean;
  approval_notifications?: boolean;
  approval_delivery?: {
    last_delivered_at?: string;
    last_failed_at?: string;
    last_failure?: string;
    last_failure_status?: string;
    last_failure_destination?: string;
    last_cancelled_at?: string;
    last_cancellation?: string;
  };
  external_user_id: string | null;
  ingress_url: string;
  configured?: boolean;
  worker_ready?: boolean;
  worker_status?: string;
  callback_seen?: boolean;
  transport?: string;
}

export interface ChatConnectionCreate {
  provider: Exclude<ChatProvider, 'teams'>;
  workspace_id: string;
  name?: string;
  verification_secret: string;
  bot_token: string;
  bot_user_id: string;
  base_url: string;
}

export interface ChatLinkCode {
  code: string;
  expires_at: string;
  instruction: string;
}

export interface ChatDelivery {
  id: string;
  status: string;
  created_at: string;
  last_error: string | null;
  destination?: string | null;
  sent?: boolean;
  sent_at?: string | null;
  decision?: string | null;
  resolved_at?: string | null;
  updated_at?: string | null;
}

/** Older workers recorded a refusal without a provider-specific reason. */
export function deliveryFailureText(reason: string): string {
  return reason === 'Invalid request or provider refused operation'
    ? 'The chat service rejected the message. Check the destination and send a test approval.'
    : reason;
}

async function chatRequest<T>(
  path: string,
  method = 'GET',
  body?: unknown
): Promise<T> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}/chat${path}`, {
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
    const detail = await response.json().catch(() => null);
    throw new ApiError(
      typeof detail?.detail === 'string'
        ? detail.detail
        : `Chat connection request failed (${response.status})`,
      response.status
    );
  }
  return response.status === 204 ? (undefined as T) : response.json();
}

export const countLinkedChatConnections = () =>
  chatRequest<{ matched: number; total: number }>(
    '/connections?visibility=linked&count_only=true'
  );

export interface ApprovalContent {
  direct_messages: boolean;
  channels: boolean;
}

export const setApprovalContent = (
  destination: keyof ApprovalContent,
  enabled: boolean
) =>
  chatRequest<ApprovalContent>('/approval-content', 'PATCH', {
    destination,
    enabled,
  });

export const listChatConnections = () =>
  chatRequest<{
    connections: ChatConnection[];
    providers_connected?: ChatProvider[];
    can_manage: boolean;
    approval_content?: ApprovalContent | null;
  }>('/connections');

export function linkCommand(
  connection: ChatConnection,
  code: ChatLinkCode
): string {
  const prefix =
    connection.provider === 'discord'
      ? '/preloop message:/link'
      : connection.provider === 'mattermost' &&
          connection.transport !== 'direct_message'
        ? '/preloop /link'
        : 'link';
  return `${prefix} ${code.code}`;
}

export const setChatApprovalNotifications = (id: string, enabled: boolean) =>
  chatRequest<{ enabled: boolean; link?: ChatLinkCode }>(
    `/connections/${encodeURIComponent(id)}/approval-notifications`,
    'PUT',
    { enabled }
  );

export const sendTestChatApproval = (id: string) =>
  chatRequest<{ id: string }>(
    `/connections/${encodeURIComponent(id)}/test-approval`,
    'POST'
  );

export const createChatConnection = (body: ChatConnectionCreate) =>
  chatRequest<ChatConnection>('/connections', 'POST', body);

export const setChatConnectionEnabled = (id: string, enabled: boolean) =>
  chatRequest<ChatConnection>(
    `/connections/${encodeURIComponent(id)}`,
    'PATCH',
    { enabled }
  );

export const createChatLinkCode = (id: string) =>
  chatRequest<ChatLinkCode>(
    `/connections/${encodeURIComponent(id)}/link-code`,
    'POST'
  );

export const unlinkChatIdentity = (id: string) =>
  chatRequest<void>(
    `/connections/${encodeURIComponent(id)}/identity`,
    'DELETE'
  );

export const listChatDeliveries = (id: string, receiptId?: string) =>
  chatRequest<{ deliveries: ChatDelivery[] }>(
    `/connections/${encodeURIComponent(id)}/deliveries${receiptId ? `?delivery_id=${encodeURIComponent(receiptId)}` : ''}`
  );

export const setChatDefaultFlow = (
  id: string,
  default_flow_id: string | null
) =>
  chatRequest<ChatConnection>(
    `/connections/${encodeURIComponent(id)}`,
    'PATCH',
    { default_flow_id }
  );

export interface SlackPreview {
  slack_user_label: string | null;
  slack_user_id: string;
  workspace_name: string;
  workspace_id: string;
  expires_at: string;
  already_linked: 'this' | 'other' | null;
}
export const previewSlackLink = (
  id: string,
  slack_user_id: string,
  proof: string
) =>
  chatRequest<SlackPreview>(
    `/connections/${encodeURIComponent(id)}/slack-link/preview`,
    'POST',
    { proof, slack_user_id }
  );
export const confirmSlackLink = (
  id: string,
  slack_user_id: string,
  proof: string,
  approval_notifications = false
) =>
  chatRequest(`/connections/${encodeURIComponent(id)}/slack-link`, 'POST', {
    proof,
    approval_notifications,
    slack_user_id,
  });

export const testSlackDelivery = (
  id: string,
  channel: string,
  approval: boolean
) =>
  chatRequest<{ message: string; delivery_id?: string }>(
    `/setup/slack/${encodeURIComponent(id)}/test`,
    'POST',
    { channel_id: channel, approval }
  );

export const listSlackChannels = (
  id: string,
  cursor: string,
  selectedChannel = ''
) =>
  chatRequest<{
    channels: { id: string; name: string }[];
    next_cursor: string;
  }>(
    `/connections/${encodeURIComponent(id)}/slack-channels?${new URLSearchParams(
      {
        cursor,
        selected_channel: selectedChannel,
      }
    )}`
  );
