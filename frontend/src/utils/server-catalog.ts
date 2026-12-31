import type { CatalogServer } from '../api';

/** The words a person reads for each catalogue category. */
export const CATALOG_CATEGORIES: Record<string, string> = {
  docs: 'Docs',
  code: 'Code',
  data: 'Data',
  planning: 'Planning',
  customers: 'Customers',
};

/** Hosts that give every customer a subdomain: the name is in front of them. */
const SHARED_HOSTS =
  /\.(vercel\.app|workers\.dev|run\.app|fly\.dev|onrender\.com|netlify\.app|herokuapp\.com|ngrok(-free)?\.app|azurewebsites\.net|up\.railway\.app)$/;
const GENERIC = new Set(['mcp', 'api', 'www', 'server']);

/**
 * A name for a server from the main part of its address: `deepwiki` for
 * `https://mcp.deepwiki.com/mcp`, where the first part would give every
 * server the name `mcp`.
 */
export function serverNameFrom(address: string): string {
  const host = URL.parse(address.trim())?.hostname.toLowerCase();
  if (!host) return '';
  if (host.startsWith('[') || /^[\d.]+$/.test(host)) return host;
  const parts = host.split('.');
  if (parts.length === 1) return host;
  const named = parts.find((part) => !GENERIC.has(part)) ?? parts[0];
  if (/\.(local|internal|lan)$/.test(host)) return named;
  if (SHARED_HOSTS.test(host))
    return host.replace(SHARED_HOSTS, '').split('.').pop()!;
  // example.co.uk: the last two parts are both a public suffix.
  const last = parts.length - 1;
  const country =
    parts.length > 2 && parts[last].length === 2 && parts[last - 1].length <= 3;
  return parts[last - (country ? 2 : 1)];
}

/** The same name as a tool prefix. */
export function prefixFrom(name: string): string {
  return name
    .toLowerCase()
    .replace(/[^a-z0-9_]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 32);
}

export function signInWords(authType: string): string {
  if (authType === 'oauth') return 'Provider sign-in';
  return authType === 'none' ? 'No sign-in' : 'API key or token';
}

/** What a search matches: name, purpose, who runs it, category and tools. */
export function matchesCatalog(entry: CatalogServer, search: string): boolean {
  if (!search.trim()) return true;
  const words = [
    entry.name,
    entry.description,
    entry.publisher,
    signInWords(entry.auth_type),
    entry.auth_type,
    entry.sample ? 'Sample' : '',
    entry.tools_as_of ? catalogDate(entry.tools_as_of) : '',
    entry.tools?.some((tool) => tool.access === 'read') ? 'Reads' : '',
    entry.tools?.some((tool) => tool.access === 'change') ? 'Can change' : '',
    CATALOG_CATEGORIES[entry.category ?? ''],
    ...(entry.tools ?? []).map((tool) => tool.name),
  ];
  return words.join(' ').toLowerCase().includes(search.trim().toLowerCase());
}

/** "24 Dec 2026" for a plain date, without a time zone moving the day. */
export function catalogDate(value: string): string {
  const [year, month, day] = value.split('-').map(Number);
  if (!year || !month || !day) return value;
  return new Intl.DateTimeFormat(undefined, {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    timeZone: 'UTC',
  }).format(new Date(Date.UTC(year, month - 1, day)));
}
