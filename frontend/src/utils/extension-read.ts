export function skillOrigin(origin: string): string {
  if (origin === 'kit') return 'a local kit';
  return origin === 'claude_shared' ? '.claude/shared' : origin + '/skills';
}

export function readAdvice(problem: string): string {
  switch (problem) {
    case 'outside_root':
      return 'Link outside allowed folders. Relink inside the home or project, for example in .agents/skills.';
    case 'other_device':
      return 'Link to another filesystem. Copy the extension onto this device.';
    case 'loop':
      return 'Too many links. Remove the loop or link directly.';
    case 'dangling':
      return 'Link target missing or inaccessible. Repair the link and check permissions.';
    case 'too_large':
      return 'Scan limits exceeded. Reduce file size, count or directory depth and report again.';
    case 'excluded':
      return 'Excluded on the device. Review the exclusion before reporting again.';
    case 'metadata_only':
      return 'Only MCP server metadata is collected. Review its settings locally.';
    case 'no_text':
      return 'No text stored. Check content collection settings and report again.';
    case 'builtin_plugin':
      return 'This plugin is built into the agent and has no files to check.';
    case 'ok':
      return 'No hash reported. Update the CLI and report again.';
    default:
      return 'The device could not read the files. Check links and permissions, update the CLI and report again.';
  }
}
