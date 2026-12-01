import { expect } from '@open-wc/testing';

import {
  countTools,
  highlightParts,
  isUnreachableServerUrl,
  orderServers,
  searchRank,
  serverOrigins,
  sortTools,
  toolCountsAsEnabled,
} from './tools-organisation';

const tool = (name: string, extra: Record<string, unknown> = {}) =>
  ({
    name,
    description: '',
    source: 'mcp',
    source_id: 's1',
    is_enabled: false,
    is_supported: true,
    access_rules: [],
    ...extra,
  }) as any;

describe('tools-organisation', () => {
  describe('counts', () => {
    it('counts an unavailable tool as neither enabled nor available', () => {
      const unavailableOn = tool('a', {
        is_enabled: true,
        is_supported: false,
      });
      expect(toolCountsAsEnabled(unavailableOn)).to.equal(false);
      const counts = countTools([
        unavailableOn,
        tool('b', { is_enabled: true }),
        tool('c'),
      ]);
      expect(counts).to.deep.equal({ total: 3, enabled: 1, unavailable: 1 });
    });

    it('sums per-server counts to the page count', () => {
      const one = [tool('a', { is_enabled: true }), tool('b')];
      const two = [
        tool('c', { is_enabled: true }),
        tool('d', { is_enabled: true, is_supported: false }),
      ];
      const page = countTools([...one, ...two]);
      expect(countTools(one).enabled + countTools(two).enabled).to.equal(
        page.enabled
      );
    });
  });

  describe('sortTools', () => {
    const tools = [
      tool('zeta', { is_enabled: true }),
      tool('alpha'),
      tool('mu', {
        access_rules: [{ id: 'r', action: 'deny', is_enabled: true }],
      }),
      tool('beta', { is_enabled: true }),
    ];

    it('puts tools with rules first, then enabled, then by name', () => {
      expect(sortTools(tools, 'rules').map((t) => t.name)).to.deep.equal([
        'mu',
        'beta',
        'zeta',
        'alpha',
      ]);
    });

    it('sorts names in natural order', () => {
      const numbered = [tool('tool_10'), tool('tool_2'), tool('tool_1')];
      expect(sortTools(numbered, 'name').map((t) => t.name)).to.deep.equal([
        'tool_1',
        'tool_2',
        'tool_10',
      ]);
    });

    it('sorts by name only', () => {
      expect(sortTools(tools, 'name').map((t) => t.name)).to.deep.equal([
        'alpha',
        'beta',
        'mu',
        'zeta',
      ]);
    });

    it('sorts by recorded calls, unused tools by name after', () => {
      const usage = { alpha: 3, zeta: 9 };
      expect(sortTools(tools, 'used', usage).map((t) => t.name)).to.deep.equal([
        'zeta',
        'alpha',
        'beta',
        'mu',
      ]);
    });

    it('ranks name matches above description matches while searching', () => {
      const searchTools = [
        tool('stripe_api_read', { description: 'see stripe_api_write' }),
        tool('stripe_api_write'),
      ];
      const sorted = sortTools(searchTools, 'name', {}, 'api_write', 'stripe');
      expect(sorted.map((t) => t.name)).to.deep.equal([
        'stripe_api_write',
        'stripe_api_read',
      ]);
    });
  });

  describe('searchRank', () => {
    it('ranks prefix, substring, server and description matches', () => {
      const t = tool('stripe_api_read', { description: 'Read Stripe data' });
      expect(searchRank(t, 'stripe', 'Payments')).to.equal(0);
      expect(searchRank(t, 'api_r', 'Payments')).to.equal(1);
      expect(searchRank(t, 'paym', 'Payments')).to.equal(2);
      expect(searchRank(t, 'data', 'Payments')).to.equal(3);
      expect(searchRank(t, 'nothing', 'Payments')).to.equal(null);
      expect(searchRank(t, '', 'Payments')).to.equal(0);
    });
  });

  describe('highlightParts', () => {
    it('splits text around every case-insensitive match', () => {
      expect(highlightParts('Api_api', 'API')).to.deep.equal([
        { text: 'Api', match: true },
        { text: '_', match: false },
        { text: 'api', match: true },
      ]);
      expect(highlightParts('abc', '')).to.deep.equal([
        { text: 'abc', match: false },
      ]);
    });
  });

  describe('isUnreachableServerUrl', () => {
    for (const url of [
      'http://localhost:3000/mcp',
      'http://127.0.0.1/mcp',
      'http://[::1]:8080/mcp',
      'http://0.0.0.0/mcp',
      'https://your-server.example/mcp',
      'https://<host>/mcp',
      'https://${HOST}/mcp',
      'https://example.com/mcp',
      'not a url',
      '',
    ]) {
      it(`marks ${url || '(empty)'} unreachable`, () => {
        expect(isUnreachableServerUrl(url)).to.equal(true);
      });
    }
    it('keeps loopback reachable when Preloop itself runs locally', () => {
      expect(
        isUnreachableServerUrl('http://localhost:3000/mcp', 'localhost')
      ).to.equal(false);
      expect(
        isUnreachableServerUrl('http://127.0.0.1/mcp', '192.168.1.20')
      ).to.equal(false);
      expect(
        isUnreachableServerUrl('https://your-server.example/mcp', 'localhost')
      ).to.equal(true);
      expect(
        isUnreachableServerUrl('http://localhost:3000/mcp', 'app.example.net')
      ).to.equal(true);
    });

    it('keeps a public URL reachable', () => {
      expect(isUnreachableServerUrl('https://mcp.stripe.com')).to.equal(false);
    });
  });

  describe('server origins and order', () => {
    const servers = [
      {
        id: 'a',
        name: 'Alpha',
        url: 'https://a.test',
        created_at: '2026-01-01',
      },
      {
        id: 'b',
        name: 'Beta',
        url: 'https://b.test',
        created_at: '2026-03-01',
      },
      {
        id: 'c',
        name: 'Chroma',
        url: 'http://localhost/mcp',
        created_at: '2026-04-01',
      },
      {
        id: 'd',
        name: 'Docs',
        url: 'https://d.test',
        created_at: '2026-04-02',
      },
    ];
    const agents = [
      { display_name: 'Laptop agent', managed_mcp_servers: ['Chroma', 'Docs'] },
    ];

    it('attributes servers to the agent that imported them', () => {
      const origins = serverOrigins(servers, agents);
      expect(origins.get('a')).to.deep.equal({
        kind: 'own',
        unreachable: false,
      });
      expect(origins.get('c')).to.deep.equal({
        kind: 'imported',
        agent: 'Laptop agent',
        unreachable: true,
      });
      expect(origins.get('d')!.kind).to.equal('imported');
    });

    it('orders own (newest first), then imported, by name on ties', () => {
      const origins = serverOrigins(servers, agents);
      expect(orderServers(servers, origins).map((s) => s.id)).to.deep.equal([
        'b',
        'a',
        'd',
        'c',
      ]);
    });
  });
});
