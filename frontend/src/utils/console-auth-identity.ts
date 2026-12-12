/** Compare login identity for UI retention only; the API authorizes every read. */
export function getConsoleAuthIdentity(): string | null {
  const token = localStorage.getItem('accessToken');
  if (!token) return null;
  try {
    const payload = JSON.parse(
      atob(token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/'))
    );
    if (typeof payload.sub === 'string')
      return JSON.stringify([payload.sub, payload.account_id ?? null]);
  } catch {
    // Opaque test or legacy credentials are retained only while unchanged.
  }
  return token;
}
