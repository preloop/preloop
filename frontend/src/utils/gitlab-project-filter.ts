type Filters = Record<string, unknown>;

function hasOwn(value: Filters, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(value, key);
}

function isRecord(value: unknown): value is Filters {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

/** Tracker filters may be saved flat or under the legacy filter_conditions key. */
export function eventFilters(config: unknown): Record<string, unknown> {
  if (!isRecord(config)) return {};
  if (!isRecord(config.filter_conditions)) return config;
  // The matcher expands the wrapper in place. The last occurrence wins.
  return Object.fromEntries(
    Object.entries(config).flatMap(([key, value]) =>
      key === 'filter_conditions' && isRecord(value)
        ? Object.entries(value)
        : [[key, value]]
    )
  );
}

/**
 * The form edits flat fields, but a save replaces the entire config. Patch
 * only edited keys in their original location. Keep both copies and their
 * order until a deliberate edit replaces or clears a duplicate.
 */
export function updateEventFilters(
  original: Filters,
  edited: Filters,
  projectEdited: boolean
): Filters {
  if (!isRecord(original.filter_conditions)) return edited;
  const before = eventFilters(original);
  const result = { ...original };
  const nested = { ...original.filter_conditions };
  for (const key of new Set([...Object.keys(before), ...Object.keys(edited)])) {
    if (
      before[key] === edited[key] &&
      !(projectEdited && key === 'gitlab_project_id')
    )
      continue;
    if (!hasOwn(edited, key)) {
      delete result[key];
      delete nested[key];
    } else if (hasOwn(nested, key) && !hasOwn(result, key)) {
      nested[key] = edited[key];
    } else {
      result[key] = edited[key];
      delete nested[key];
    }
  }
  if (Object.keys(nested).length) result.filter_conditions = nested;
  else delete result.filter_conditions;
  return result;
}

function isProjectId(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0;
}

/** Only an empty field removes the filter. A partial list is invalid as a whole. */
export function parseGitLabProjectIds(
  text: string
): number | number[] | null | undefined {
  if (text === '') return undefined;
  const ids = [];
  for (const part of text.split(',')) {
    const digits = part.trim();
    if (!/^[1-9][0-9]*$/.test(digits)) return null;
    const id = Number(digits);
    if (!isProjectId(id)) return null;
    ids.push(id);
  }
  return ids.length === 1 ? ids[0] : ids;
}

/** Never coerce malformed saved values into apparently valid IDs. */
export function gitLabProjectIds(config: unknown): string | null {
  const value = eventFilters(config).gitlab_project_id;
  if (value === undefined) return '';
  if (isProjectId(value)) return String(value);
  return Array.isArray(value) && value.length && value.every(isProjectId)
    ? value.join(', ')
    : null;
}

/** Read both copies without treating either one as the intended scope. */
export function gitLabProjectConflict(config: unknown): string | undefined {
  if (!isRecord(config) || !isRecord(config.filter_conditions)) return;
  const { filter_conditions: nested, ...flat } = config;
  if (
    !hasOwn(flat, 'gitlab_project_id') ||
    !hasOwn(nested, 'gitlab_project_id')
  )
    return;
  const outer = gitLabProjectIds(flat);
  const inner = gitLabProjectIds(nested);
  if (outer !== null && outer === inner) return;
  return `Conflicting filters · top level ${outer ?? 'invalid'} · nested ${inner ?? 'invalid'}`;
}

export function gitLabProjectSummary(config: unknown): string {
  return (
    gitLabProjectConflict(config) ??
    gitLabProjectIds(config) ??
    'Invalid filter'
  );
}
