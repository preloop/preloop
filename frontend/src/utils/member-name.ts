/** Only the server knows about name collisions outside the current page. */
interface Member {
  display_name?: string | null;
  full_name?: string | null;
  username?: string | null;
  email?: string | null;
}

export function chosenUsername(value?: string | null): string {
  const name = value?.trim() || '';
  return /^(member|sso)-[a-f0-9]{32}$/i.test(name) ? '' : name;
}

/** The name to show for an agent's owner. Never match on it: use the owner id. */
export function ownerName(agent: {
  owner_display_name?: string | null;
  owner_username?: string | null;
  owner_email?: string | null;
}): string {
  return memberName({
    display_name: agent.owner_display_name,
    username: agent.owner_username,
    email: agent.owner_email,
  });
}

/** Prefer the authorized label. Older responses can contain generated aliases. */
export function memberName(member?: Member | null): string {
  return (
    member?.display_name?.trim() ||
    member?.full_name?.trim() ||
    chosenUsername(member?.username) ||
    member?.email?.trim() ||
    ''
  );
}

/** Refresh a recorded MCP caller only when the member is visible. */
export function oauthCaller(
  details: Record<string, unknown> | null | undefined,
  member?: string | null
): string | null {
  const name = details?.runtime_principal_name;
  if (
    details?.runtime_principal_type !== 'mcp_oauth' ||
    typeof name !== 'string' ||
    !name.trim()
  )
    return null;
  const client = name.split(', signed in as ', 1)[0];
  return member && client.trim() ? client + ', signed in as ' + member : name;
}
