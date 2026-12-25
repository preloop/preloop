import { expect } from '@open-wc/testing';
import { FIND_INTENTS, findGroups, type FindResult } from './console-launchers';

const page = (href: string, label: string): FindResult => ({
  kind: 'page',
  id: href,
  label,
  detail: 'Page',
  icon: 'circle',
  href,
  aliases: FIND_INTENTS[href],
});

describe('Find offers console pages for questions (#3357)', () => {
  const pages = [
    page('/console/start', 'Start'),
    page('/console/flows', 'Flows'),
    page('/console/spend', 'Spend'),
  ];
  for (const [query, href] of [
    ['review pull requests', '/console/start'],
    ['what can preloop do', '/console/start'],
    ['cost per pull request', '/console/spend'],
  ] as const)
    it(`offers ${href} for “${query}”`, () => {
      const hrefs = findGroups(query, pages, []).flatMap((g) =>
        g.results.map((r) => r.href)
      );
      expect(hrefs).to.include(href);
    });
});
