/** Only owner-scoped reads belong on a personal access link. */
export function personalAccessRequest(
  params: URLSearchParams
): { ask: string } | { status: string } | null {
  const request = params.get('request');
  const ask =
    params.get('ask') ||
    (request?.startsWith('approval:') ? request.slice(9) : '');
  if (ask) return { ask };
  const status = params.get('status');
  return status ? { status } : null;
}
