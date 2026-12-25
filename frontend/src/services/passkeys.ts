import { REST_API_PREFIX } from '../api-path';
/**
 * WebAuthn passkey ceremonies for the console.
 *
 * Registration (settings) and authentication (login page) against
 * /api/v1/auth/webauthn/. Keeps scope tight: single-device passkeys with
 * discoverable credentials.
 */

import { ApiError, fetchWithAuth } from '../api';

export interface PasskeySummary {
  id: string;
  name: string;
  created_at: string;
  last_used_at?: string | null;
}

export function passkeysSupported(): boolean {
  return (
    typeof window !== 'undefined' &&
    'PublicKeyCredential' in window &&
    typeof navigator.credentials?.create === 'function'
  );
}

function base64urlToBuffer(value: string): ArrayBuffer {
  const padded = value.replace(/-/g, '+').replace(/_/g, '/');
  const binary = atob(padded + '='.repeat((4 - (padded.length % 4)) % 4));
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes.buffer;
}

function bufferToBase64url(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  let binary = '';
  for (const byte of bytes) {
    binary += String.fromCharCode(byte);
  }
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=/g, '');
}

/* Convert the JSON options from the server into the binary shapes
 * navigator.credentials expects. */
function prepareCreationOptions(
  options: any
): PublicKeyCredentialCreationOptions {
  return {
    ...options,
    challenge: base64urlToBuffer(options.challenge),
    user: {
      ...options.user,
      id: base64urlToBuffer(options.user.id),
    },
    excludeCredentials: (options.excludeCredentials || []).map((c: any) => ({
      ...c,
      id: base64urlToBuffer(c.id),
    })),
  };
}

function prepareRequestOptions(
  options: any
): PublicKeyCredentialRequestOptions {
  return {
    ...options,
    challenge: base64urlToBuffer(options.challenge),
    allowCredentials: (options.allowCredentials || []).map((c: any) => ({
      ...c,
      id: base64urlToBuffer(c.id),
    })),
  };
}

function serializeAttestation(credential: PublicKeyCredential): any {
  const response = credential.response as AuthenticatorAttestationResponse;
  return {
    id: credential.id,
    rawId: bufferToBase64url(credential.rawId),
    type: credential.type,
    response: {
      clientDataJSON: bufferToBase64url(response.clientDataJSON),
      attestationObject: bufferToBase64url(response.attestationObject),
      transports:
        typeof response.getTransports === 'function'
          ? response.getTransports()
          : [],
    },
    clientExtensionResults: credential.getClientExtensionResults(),
  };
}

function serializeAssertion(credential: PublicKeyCredential): any {
  const response = credential.response as AuthenticatorAssertionResponse;
  return {
    id: credential.id,
    rawId: bufferToBase64url(credential.rawId),
    type: credential.type,
    response: {
      clientDataJSON: bufferToBase64url(response.clientDataJSON),
      authenticatorData: bufferToBase64url(response.authenticatorData),
      signature: bufferToBase64url(response.signature),
      userHandle: response.userHandle
        ? bufferToBase64url(response.userHandle)
        : null,
    },
    clientExtensionResults: credential.getClientExtensionResults(),
  };
}

/* Error bodies are either a string or {code, message}. */
/**
 * WebAuthn refuses an IP address as the relying party id with a SecurityError
 * ("invalid domain"). Say what to change instead of showing that text.
 */
function explainSecurityError(error: unknown): never {
  if (error instanceof DOMException && error.name === 'SecurityError')
    throw new Error(
      'Passkeys need the console to be opened at a domain name (for example localhost or the server name), not an IP address. Open it by name.'
    );
  throw error;
}

function detailMessage(detail: unknown, fallback: string): string {
  if (typeof detail === 'string') return detail;
  if (
    detail &&
    typeof detail === 'object' &&
    typeof (detail as { message?: unknown }).message === 'string'
  ) {
    return (detail as { message: string }).message;
  }
  return fallback;
}

/** Register a new passkey for the signed-in user (settings page). */
export async function registerPasskey(name?: string): Promise<PasskeySummary> {
  const optionsResponse = await fetchWithAuth(
    REST_API_PREFIX + '/auth/webauthn/register/options',
    { method: 'POST' }
  );
  if (!optionsResponse.ok) {
    throw new Error('Failed to start passkey registration');
  }
  const { options, challenge_token } = await optionsResponse.json();

  const credential = (await navigator.credentials
    .create({ publicKey: prepareCreationOptions(options) })
    .catch(explainSecurityError)) as PublicKeyCredential | null;
  if (!credential) {
    throw new Error('Passkey registration was cancelled');
  }

  const verifyResponse = await fetchWithAuth(
    REST_API_PREFIX + '/auth/webauthn/register/verify',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        credential: serializeAttestation(credential),
        challenge_token,
        name: name || null,
      }),
    }
  );
  if (!verifyResponse.ok) {
    const errorData = await verifyResponse.json().catch(() => ({}));
    throw new Error(
      detailMessage(errorData.detail, 'Failed to verify passkey registration')
    );
  }
  return verifyResponse.json();
}

/**
 * Sign in with a passkey (login page, unauthenticated). Returns the token
 * payload; the caller stores tokens and navigates.
 */
export async function signInWithPasskey(
  accountId?: string,
  stepUp = false,
  isCurrent?: () => boolean
): Promise<{
  access_token: string;
  refresh_token: string;
}> {
  const authorization: Record<string, string> = stepUp
    ? { Authorization: `Bearer ${localStorage.getItem('accessToken')}` }
    : {};
  const optionsResponse = await fetch(
    REST_API_PREFIX + '/auth/webauthn/authenticate/options',
    {
      method: 'POST',
      ...(accountId
        ? {
            headers: {
              'Content-Type': 'application/json',
              ...authorization,
            },
            body: JSON.stringify({
              account_id: accountId,
              ...(stepUp ? { step_up: true } : {}),
            }),
          }
        : {}),
    }
  );
  if (!optionsResponse.ok) {
    throw new Error('Failed to start passkey sign-in');
  }
  const { options, challenge_token } = await optionsResponse.json();
  if (isCurrent && !isCurrent()) throw new Error('Passkey session changed');

  const credential = (await navigator.credentials
    .get({ publicKey: prepareRequestOptions(options) })
    .catch(explainSecurityError)) as PublicKeyCredential | null;
  if (isCurrent && !isCurrent()) throw new Error('Passkey session changed');
  if (!credential) {
    throw new Error('Passkey sign-in was cancelled');
  }

  const verifyResponse = await fetch(
    REST_API_PREFIX + '/auth/webauthn/authenticate/verify',
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...authorization,
      },
      body: JSON.stringify({
        step_up: stepUp,
        credential: serializeAssertion(credential),
        challenge_token,
        ...(accountId ? { account_id: accountId } : {}),
      }),
    }
  );
  if (!verifyResponse.ok) {
    const errorData = await verifyResponse.json().catch(() => ({}));
    throw new Error(detailMessage(errorData.detail, 'Passkey sign-in failed'));
  }
  return verifyResponse.json();
}

/** List the signed-in user's passkeys. */
export async function listPasskeys(): Promise<PasskeySummary[]> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/auth/webauthn/credentials'
  );
  if (!response.ok) {
    throw new ApiError('Failed to fetch passkeys', response.status);
  }
  return response.json();
}

/** Remove a passkey by id. */
export async function deletePasskey(id: string): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/auth/webauthn/credentials/${id}`,
    { method: 'DELETE' }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      detailMessage(errorData.detail, 'Failed to delete passkey')
    );
  }
}

export interface PasskeyOnlyStatus {
  enabled: boolean;
  passkey_count: number;
}

/** Whether the signed-in user requires a passkey to sign in. */
export async function getPasskeyOnly(): Promise<PasskeyOnlyStatus> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/auth/webauthn/passkey-only'
  );
  if (!response.ok) {
    throw new ApiError(
      'Failed to load passkey sign-in setting',
      response.status
    );
  }
  return response.json();
}

/**
 * Turn passkey-only sign-in on or off. Enabling ends every other session
 * and returns a fresh token pair for this one, which is stored here the same
 * way a refresh stores it.
 */
export async function setPasskeyOnly(enabled: boolean): Promise<boolean> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/auth/webauthn/passkey-only',
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled }),
    }
  );
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(
      detailMessage(data.detail, 'Failed to change passkey sign-in setting')
    );
  }
  if (data.access_token && data.refresh_token) {
    localStorage.setItem('accessToken', data.access_token);
    localStorage.setItem('refreshToken', data.refresh_token);
    window.dispatchEvent(
      new CustomEvent('auth-change', { bubbles: true, composed: true })
    );
  }
  return data.enabled === true;
}
