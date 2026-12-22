/** Compare login identity for UI retention only; the API authorizes every read. */
export function getConsoleAuthIdentity(
  token: string | null = localStorage.getItem('accessToken')
): string | null {
  return identity(token, false);
}

/** Retained reader data also belongs to one login and delegation. */
export function getConsoleReaderIdentity(): string | null {
  return identity(localStorage.getItem('accessToken'), true);
}

/** Whether this login acts as somebody else. */
export function isDelegatedLogin(): boolean {
  try {
    const part = localStorage.getItem('accessToken')!.split('.')[1];
    return !!JSON.parse(atob(part.replace(/-/g, '+').replace(/_/g, '/')))
      .impersonated_by;
  } catch {
    // An opaque credential cannot say. The server's answer still will.
    return false;
  }
}

function identity(token: string | null, reader: boolean): string | null {
  if (!token) return null;
  try {
    const payload = JSON.parse(
      atob(token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/'))
    );
    if (typeof payload.sub === 'string') {
      const membership = [payload.sub, payload.account_id ?? null];
      if (reader)
        membership.push(
          payload.sid,
          payload.login_session_id,
          payload.impersonated_by
        );
      return JSON.stringify(membership);
    }
  } catch {
    // Opaque test or legacy credentials are retained only while unchanged.
  }
  return token;
}
