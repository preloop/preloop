/**
 * Local help search for Find. The index is generated from the published
 * documentation (scripts/build-docs-index.mjs) and loaded as a static module,
 * so typing never sends words to a server, a provider or the agent.
 */

export interface DocsPage {
  title: string;
  section: string;
  url: string;
  headings: string[];
  excerpt: string;
}

export interface DocsMatch {
  page: DocsPage;
  /** The heading that matched best, when it adds something to the title. */
  heading?: string;
  score: number;
}

export const DOCS_SITE = 'https://docs.preloop.ai/';
const MAX_MATCHES = 4;

const STOP = new Set(
  (
    'a an and are can do does for from get go how i in into is it me my of on ' +
    'or our please should the this to up use using we what when where which ' +
    'with you your want need help'
  ).split(' ')
);

/** Words that say what to do, not what about: they only break ties. */
const INTENT = new Set([
  'set',
  'setup',
  'configure',
  'install',
  'enable',
  'turn',
  'add',
  'create',
  'start',
  'connect',
  'make',
]);

/**
 * Phrases people type, mapped to the words the docs use. Applied to the
 * query before tokenizing, so "code review" also finds "pull request review".
 */
const PHRASES: readonly (readonly [RegExp, string])[] = [
  [/^connection setup$/gu, 'mcp client'],
  [/^your connections$/gu, 'upstream account provider sign-in'],
  [/^what you can call$/gu, 'tool sets'],
  [/\bset(?:ting)?[ -]?up\b/gu, 'setup'],
  [/\bsign[ -]?in\b|\blog[ -]?in\b/gu, 'login'],
  [
    /\bcode[ -]?reviews?\b|\bpr reviews?\b|\breview(?:ing)? (?:my |our )?(?:prs|pull requests?|merge requests?|mrs|code)\b/gu,
    'pull request review reviewer',
  ],
  [/\bmerge requests?\b|\bmrs?\b|\bprs?\b/gu, 'pull request'],
  [/\bapprov\w*\b/gu, 'approval'],
  [/\bspend\w*\b|\bbill\w*\b|\bcaps?\b/gu, 'cost budget'],
  [/\bllms?\b|\bai models?\b/gu, 'model provider'],
  [/\bkill switch\b|\bemergency stop\b/gu, 'kill switch'],
  [/\bsso\b|\bsingle sign on\b/gu, 'sso identity'],
  [/\bci\b|\bpipelines?\b/gu, 'ci github actions'],
  [/\bworkflows?\b|\bautomations?\b/gu, 'flow'],
  [/\binvit\w*\b/gu, 'invite people'],
  [/\bteammates?\b|\bcolleagues?\b|\bmembers?\b/gu, 'members users'],
  [/\bpermissions?\b|\brules?\b|\bguardrails?\b/gu, 'policy access rules'],
];

/** Light stemming so "reviews", "reviewing" and "reviewer" meet "review". */
export function stem(word: string): string {
  if (word.length <= 4) return word;
  return word.replace(/(?:ings?|ers?|ed|es|s)$/u, '');
}

export function terms(text: string): string[] {
  return text
    .toLowerCase()
    .split(/[^a-z0-9]+/u)
    .filter((word) => word && !STOP.has(word))
    .map(stem);
}

/** Query words: the typed words plus what the phrases map them to. */
export function queryTerms(query: string): string[] {
  let text = query.toLowerCase();
  for (const [pattern, words] of PHRASES)
    text = text.replace(pattern, (found) => `${found} ${words}`);
  return [...new Set(terms(text))];
}

function weigh(term: string, haystack: Set<string>, weight: number): number {
  return haystack.has(term) ? weight : 0;
}

interface Prepared {
  page: DocsPage;
  title: Set<string>;
  section: Set<string>;
  headings: { text: string; words: Set<string> }[];
  excerpt: Set<string>;
}

let prepared: Prepared[] | null = null;
let loading: Promise<Prepared[]> | null = null;

function prepare(pages: readonly DocsPage[]): Prepared[] {
  return pages.map((page) => ({
    page,
    title: new Set(terms(page.title)),
    section: new Set(terms(page.section)),
    headings: page.headings.map((text) => ({
      text,
      words: new Set(terms(text)),
    })),
    excerpt: new Set(terms(page.excerpt)),
  }));
}

/** Load the local index once. Never touches the network beyond the chunk. */
export function loadDocsIndex(): Promise<Prepared[]> {
  if (prepared) return Promise.resolve(prepared);
  loading ??= docsImport().then(
    ({ DOCS_PAGES }) => {
      prepared = prepare(DOCS_PAGES);
      return prepared;
    },
    (error: unknown) => {
      // Forget a failed import so Retry really loads the chunk again.
      loading = null;
      throw error;
    }
  );
  return loading;
}

type DocsModule = { DOCS_PAGES: readonly DocsPage[] };
let docsImport = (): Promise<DocsModule> => import('./generated/docs-index');

/** For tests: replace how the index chunk is imported (null restores it). */
export function setDocsImportForTest(
  load: (() => Promise<DocsModule>) | null
): void {
  docsImport = load ?? (() => import('./generated/docs-index'));
  prepared = null;
  loading = null;
}

/** Whether the local index has loaded, so "no docs match" can be said. */
export function docsIndexLoaded(): boolean {
  return prepared !== null;
}

/** For tests: replace the index with synthetic pages. */
export function setDocsIndexForTest(pages: readonly DocsPage[] | null): void {
  prepared = pages ? prepare(pages) : null;
  loading = null;
}

/** Ranked pages for the query, best first. Synchronous once loaded. */
export function searchDocs(query: string, limit = MAX_MATCHES): DocsMatch[] {
  if (!prepared) return [];
  const words = queryTerms(query.slice(0, 256));
  const topics = words.filter((word) => !INTENT.has(word));
  if (!topics.length) return [];
  const matches: DocsMatch[] = [];
  for (const entry of prepared) {
    let score = 0;
    let topicHits = 0;
    for (const word of topics) {
      const inTitle = weigh(word, entry.title, 6);
      const inSection = weigh(word, entry.section, 1);
      const inExcerpt = weigh(word, entry.excerpt, 1.5);
      const inHeading = entry.headings.some((h) => h.words.has(word)) ? 3 : 0;
      const hit = inTitle + inSection + inExcerpt + inHeading;
      if (hit) topicHits++;
      score += hit;
    }
    if (!topicHits) continue;
    // Pages that answer more of the question beat pages that repeat one word.
    score *= topicHits / topics.length;
    for (const word of words)
      if (INTENT.has(word))
        score += entry.headings.some((h) => h.words.has(word)) ? 1 : 0;
    let heading: string | undefined;
    let best = 0;
    for (const h of entry.headings) {
      const hits = words.filter((word) => h.words.has(word)).length;
      if (hits > best && hits >= 2) {
        best = hits;
        heading = h.text;
      }
    }
    matches.push({ page: entry.page, heading, score });
  }
  matches.sort((a, b) => b.score - a.score);
  const top = matches[0]?.score ?? 0;
  // Drop weak tails: a page far below the best match is noise.
  return matches.filter((m) => m.score >= Math.max(2, top / 3)).slice(0, limit);
}
