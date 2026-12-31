import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createServer } from 'vite';

let server;
let render;

before(async () => {
  server = await createServer({
    configFile: false,
    server: { middlewareMode: true, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  ({ generateSlottedContentForRoute: render } = await server.ssrLoadModule(
    '/vite-plugin-brand.ts'
  ));
});

after(async () => {
  await server?.close();
});

const brand = (landing) => ({
  name: 'Example',
  domain: 'example.com',
  edition: 'saas',
  landing: {
    meta: {},
    hero: { title: 'Hero', lead: 'Lead' },
    features: [{ title: 'Feature One', text: 'Does things.' }],
    faqs: [],
    get_started: {},
    ...landing,
  },
});

const landingHtml = (landing) =>
  render('/', brand(landing), 'example', '/nonexistent');

test('the landing prerender carries no new markup when no knob is set', async () => {
  const html = await landingHtml({});
  for (const slot of [
    'hero-eyebrow',
    'hero-demo-link',
    'cta-install-help',
    'marquee-label',
    'proof-strip',
    'diagram-carousel',
    'final-cta',
  ]) {
    assert.ok(!html.includes(`slot="${slot}"`), slot);
  }
  assert.ok(!html.includes('data-bullets'));
  assert.ok(!html.includes('data-link-text'));
});

test('the landing prerender carries every new piece of text as crawlable markup', async () => {
  const html = await landingHtml({
    hero: {
      title: 'Do you know what your AI agents did <span class="gradient-product">last night?</span>',
      lead: 'Lead',
      eyebrow: 'The open-source AI agent control plane',
      demo_link: {
        before: 'or',
        text: 'watch Preloop in 100 seconds',
        url: 'https://www.youtube.com/watch?v=AK2OMIHdjow',
      },
      install_tabs: [
        {
          label: 'Install the CLI',
          command: 'curl -fsSL https://example.com/cli | sh',
          caption: 'Finds the agents on this machine.',
          caption_link: {
            text: 'What does this script do?',
            url: 'https://docs.example.com/install/',
          },
        },
      ],
    },
    marquee_label: 'works with',
    proof_strip: {
      text: 'We run Preloop on Preloop.',
      link_text: 'See recent pull requests',
      link_url: 'https://github.com/preloop/preloop/pulls?q=is%3Apr',
    },
    diagram_carousel: false,
    final_cta: { title: 'Final <title>', primary_label: 'Start free' },
    features: [
      {
        title: 'Put agents to work',
        text: 'A flow starts an agent.',
        bullets: ['First bullet', 'Second & last'],
        link: { text: 'Watch the loop', url: 'https://example.com/loop' },
      },
    ],
  });

  assert.match(
    html,
    /<p slot="hero-eyebrow">The open-source AI agent control plane<\/p>/
  );
  assert.match(html, /<span class="gradient-product">last night\?<\/span>/);
  assert.match(
    html,
    /slot="hero-demo-link"[^>]*>or <a href="https:\/\/www\.youtube\.com\/watch\?v=AK2OMIHdjow">watch Preloop in 100 seconds<\/a>/
  );
  assert.match(
    html,
    /<ul slot="cta-install-help"><li>Install the CLI: Finds the agents on this machine\. <a href="https:\/\/docs\.example\.com\/install\/">What does this script do\?<\/a><\/li><\/ul>/
  );
  assert.match(html, /<span slot="marquee-label">works with<\/span>/);
  assert.match(
    html,
    /slot="proof-strip"[^>]*>We run Preloop on Preloop\. <a href="https:\/\/github\.com\/preloop\/preloop\/pulls\?q=is%3Apr">See recent pull requests<\/a><\/p>/
  );
  assert.match(html, /<span slot="diagram-carousel" data-enabled="false">/);
  assert.match(html, /slot="final-cta"[^>]*><h2>Final &lt;title&gt;<\/h2>/);
  assert.match(html, /<ul><li>First bullet<\/li><li>Second &amp; last<\/li><\/ul>/);
  assert.match(
    html,
    /<p><a href="https:\/\/example\.com\/loop">Watch the loop<\/a><\/p>/
  );
  assert.match(html, /data-bullets="\[&quot;First bullet&quot;/);
});

test('every FAQ stays in the crawlable markup, with its topic when it has one', async () => {
  const html = await landingHtml({
    faqs: [
      { q: 'What is it?', a: 'A control plane.', group: 'Cost & budgets' },
      { q: 'Is it open source?', a: 'Yes.' },
    ],
  });
  assert.match(html, /slot="faq-0"[^>]*data-group="Cost &amp; budgets"/);
  assert.match(html, /<h3>What is it\?<\/h3>\s*<p>A control plane\.<\/p>/);
  assert.match(html, /<h3>Is it open source\?<\/h3>/);
  assert.equal(html.match(/data-group=/g).length, 1);
});

test('the self-hosted landing still prerenders nothing', async () => {
  const config = brand({ hero: { title: 'Hero', eyebrow: 'Eyebrow' } });
  config.edition = 'selfhosted';
  assert.equal(await render('/', config, 'example', '/nonexistent'), '');
});

test('the public MCP logo serves the instance brand as a square PNG', async () => {
  const { brandPlugin } = await server.ssrLoadModule('/vite-plugin-brand.ts');
  const dir = await mkdtemp(join(tmpdir(), 'public-brand-'));
  const configPath = join(dir, 'brands.yaml');
  try {
    for (const override of [undefined, '/assets/preloop-badge-black2.png']) {
      const branding = { mcp_client_logo: override };
      const brands = { example: { ...brand({}), branding } };
      await writeFile(configPath, JSON.stringify({ brands }));
      const site = await createServer({
        configFile: false,
        plugins: [
          brandPlugin('example', { configPath, outDir: dir, contentPath: dir }),
        ],
        server: { host: '127.0.0.1', port: 0, watch: null },
        optimizeDeps: { noDiscovery: true },
      });
      try {
        await site.listen();
        const url = new URL('/images/mcp-client.png', site.resolvedUrls.local[0]);
        const response = await fetch(url, { redirect: 'error' });
        assert.equal(response.status, 200);
        assert.equal(response.headers.get('content-type'), 'image/png');
        const png = Buffer.from(await response.arrayBuffer());
        const mark = override || '/images/favicon.png';
        assert.deepEqual(png, await readFile('public' + mark));
        assert.equal(png.subarray(0, 8).toString('hex'), '89504e470d0a1a0a');
        assert.ok(png.length < 100000);
        assert.equal(png.readUInt32BE(16), png.readUInt32BE(20));
        assert.ok(png.readUInt32BE(16) >= 256);
      } finally {
        await site.close();
      }
    }
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test('use cases ship as crawlable links and nested SaaS pages', async () => {
  const { discover_static_markdown_pages: discover } =
    await server.ssrLoadModule('/vite-plugin-brand.ts');
  const { get_route_from_filename, get_meta_for_route } =
    await server.ssrLoadModule('/src/brand-seo.ts');
  const dir = await mkdtemp(join(tmpdir(), 'use-cases-'));
  const entry = {
    href: '/use-cases/fintech',
    title: 'Review a refund',
    label: 'Payments & banking',
    description: 'Check the charge before issuing a refund.',
  };
  const config = { ...brand({}), use_cases: [entry] };
  try {
    await mkdir(join(dir, 'example', 'use-cases'), { recursive: true });
    await writeFile(join(dir, 'example/use-cases/fintech.md'), '# Refunds');
    assert.deepEqual(discover(dir, 'example', 'saas'), [
      { path: entry.href, src: '/content/use-cases/fintech.md' },
    ]);
    assert.deepEqual(discover(dir, 'example', 'selfhosted'), []);
    const html = await render('/', config, 'example', dir);
    assert.ok(html.includes('href="/use-cases/fintech">Payments &amp; banking'));
    assert.equal(get_route_from_filename('dist/use-cases/fintech.html'), entry.href);
    assert.equal(get_meta_for_route(entry.href, config).description, entry.description);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});
