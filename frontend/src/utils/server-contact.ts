/**
 * What a caller gets back when an MCP server does not answer. The gateway
 * writes the same words (dynamic_fastmcp.py), so the console never says less
 * than the agent was told.
 */
export function unreachableSentence(server: string, tool?: string): string {
  const which = server ? `The '${server}' MCP server` : 'The MCP server';
  return `${which} is temporarily unavailable, so ${
    tool ? `the '${tool}' tool` : 'the tool'
  } could not run. Please retry in a moment; if it keeps happening the server may be down.`;
}
