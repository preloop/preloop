import { expect } from '@open-wc/testing';
import {
  catalogDate,
  matchesCatalog,
  prefixFrom,
  serverNameFrom,
} from './server-catalog';
import type { CatalogServer } from '../api';

describe('server catalogue words', () => {
  it('names a server after the main part of its address', () => {
    for (const [address, name] of [
      ['https://mcp.deepwiki.com/mcp', 'deepwiki'],
      ['https://api.githubcopilot.com/mcp/', 'githubcopilot'],
      ['https://docs.mcp.example.com/sse', 'example'],
      ['https://mcp.example.co.uk/mcp', 'example'],
      ['https://mcp.linear.app/mcp', 'linear'],
      ['https://tickets.fly.dev/mcp', 'tickets'],
      ['http://mcp.grafana.ops.svc.cluster.local/mcp', 'grafana'],
      ['http://localhost:8001/mcp', 'localhost'],
      ['http://10.0.0.4/mcp', '10.0.0.4'],
      ['not an address', ''],
    ])
      expect(serverNameFrom(address), address).to.equal(name);
  });

  it('makes a prefix the server accepts', () => {
    expect(prefixFrom('10.0.0.4')).to.equal('10_0_0_4');
    expect(prefixFrom('My Server')).to.equal('my_server');
    expect(prefixFrom('用户')).to.equal('');
  });

  it('searches names, publishers, categories and tools', () => {
    const entry = {
      name: 'DeepWiki',
      description: 'Questions about repositories',
      publisher: 'Cognition',
      category: 'docs',
      auth_type: 'none',
      sample: true,
      tools_as_of: '2026-12-24',
      tools: [{ name: 'ask_question', access: 'read' }],
    } as CatalogServer;
    for (const search of [
      'deep',
      'cognition',
      'DOCS',
      'ask_q',
      ' ',
      'no sign-in',
      'sample',
      'reads',
      '2026',
      'repositories',
    ])
      expect(matchesCatalog(entry, search), search).to.equal(true);
    expect(matchesCatalog(entry, 'refund')).to.equal(false);
  });

  it('keeps the day of a plain date in every time zone', () => {
    expect(catalogDate('2026-12-24')).to.contain('24').and.contain('2026');
    expect(catalogDate('soon')).to.equal('soon');
  });
});
