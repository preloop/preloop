import type { ToolWithRules } from '../components/tools-editor-component';

// Older tool summaries omit the schema and the profile. Never use an exposed
// prefix or a substring match to decide that an unrelated tool runs scripts.
const executorNames = new Set([
  'exec',
  'execute',
  'execute_code',
  'run_code',
  'run_script',
]);

/** Discover the script review UI only. The API resolves live coverage. */
export function isUpstreamExecutor(tool: ToolWithRules): boolean {
  if (tool.source !== 'mcp') return false;
  if (tool.inspection_profile !== undefined)
    return tool.inspection_profile !== null;
  if (tool.code_inspection) return true;
  if (
    !tool.free_form_code ||
    !executorNames.has(tool.upstream_name ?? tool.name)
  )
    return false;
  const properties = tool.schema?.properties;
  if (!properties) return true;
  const required = tool.schema?.required;
  return (
    Array.isArray(required) &&
    required.length === 1 &&
    ['code', 'script', 'source'].includes(required[0]) &&
    properties[required[0]]?.type === 'string'
  );
}
