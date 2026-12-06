import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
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

test('the self-hosted landing still prerenders nothing', async () => {
  const config = brand({ hero: { title: 'Hero', eyebrow: 'Eyebrow' } });
  config.edition = 'selfhosted';
  assert.equal(await render('/', config, 'example', '/nonexistent'), '');
});
