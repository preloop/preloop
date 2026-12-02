import { shellQuote } from './shell';

export const MCP_SETUP_CLIENTS = {
  'claude-code': 'Claude Code',
  'codex-cli': 'Codex CLI',
  cursor: 'Cursor',
  'gemini-cli': 'Gemini CLI',
  vscode: 'VS Code',
  'claude-connector': 'Claude Desktop / Claude web',
} as const;
export type McpSetupClientId = keyof typeof MCP_SETUP_CLIENTS;
export type McpSetupClient = (typeof MCP_SETUP_CLIENTS)[McpSetupClientId];
export type ClaudeMcpScope = 'project' | 'user';

export const MCP_SIGN_IN_ATTRIBUTION =
  'Preloop attributes tool calls to the MCP client and the Preloop user who signs in.';
export const MCP_SIGN_IN_CREDENTIALS =
  'Setup uses no Preloop API key or client secret. Your client manages the OAuth tokens.';

export function cursorMcpInstallUrl(config: {
  url: string;
  headers?: { Authorization: string };
}): string {
  return (
    'cursor://anysphere.cursor-deeplink/mcp/install?name=preloop&config=' +
    encodeURIComponent(btoa(JSON.stringify(config)))
  );
}

export function mcpSignInSetup(
  client: McpSetupClient,
  origin: string,
  scope: ClaudeMcpScope = 'project'
): { code: string; instructions: string } {
  const url = origin + '/mcp/v1';
  switch (client) {
    case 'Claude Code':
      return {
        code: `claude mcp add --transport http --scope ${scope} preloop ${shellQuote(url)}`,
        instructions:
          (scope === 'project'
            ? 'Run this in your project. In “New MCP server found”, select an option that uses the server. The default leaves it disabled. '
            : 'Run this to add Preloop for your user across projects. ') +
          'In Claude Code, open /mcp, select preloop, then choose Authenticate.',
      };
    case 'Codex CLI':
      return {
        code: `codex mcp add preloop --url ${shellQuote(url)}\ncodex mcp login preloop`,
        instructions:
          'Run these commands and sign in to Preloop in your browser.',
      };
    case 'Cursor':
      return {
        code: `cursor --open-url ${shellQuote(cursorMcpInstallUrl({ url }))}`,
        instructions:
          'Install the server in Cursor, then select Connect to sign in.',
      };
    case 'Gemini CLI':
      return {
        code: `gemini mcp add --transport http --scope user preloop ${shellQuote(url)}`,
        instructions: 'In Gemini CLI, run /mcp auth preloop to sign in.',
      };
    case 'VS Code':
      return {
        code: `code --add-mcp ${shellQuote(JSON.stringify({ name: 'preloop', type: 'http', url }))}`,
        instructions:
          'In VS Code, run MCP: List Servers, select preloop, and start the server. Trust it and sign in when prompted.',
      };
    case 'Claude Desktop / Claude web':
      return {
        code: url,
        instructions:
          'Your Preloop URL must be reachable over public HTTPS. In Customize → Connectors, add a Custom → Web connector named Preloop with this URL. Choose Sign in now and Register automatically, then connect.',
      };
  }
}
