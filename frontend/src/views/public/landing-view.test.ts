import { html, fixture, expect } from '@open-wc/testing';
import { cliInstallCommand } from '../../utils/cli-install';
import sinon from 'sinon';
import { setViewport } from '@web/test-runner-commands';
import './landing-view';
import {
  LandingView,
  parseHeroVideoUrl,
  buildHeroVideoEmbedUrl,
  groupFaqs,
} from './landing-view';

const BRAND_CONFIG: any = {
  name: 'Test Brand',
  domain: 'test.example.com',
  edition: 'saas',
  company: { legal_name: 'Test Co', address: '123 Test', city: 'Test' },
  branding: {
    logo_light: '/logo.svg',
    logo_dark: '/logo-dark.svg',
    favicon: '/favicon.ico',
    primary_color: '#000',
    gradient_product: '',
    gradient_ai: '',
  },
  social: { twitter: '', linkedin: '', instagram: '' },
};

const tick = (ms = 150) => new Promise((r) => setTimeout(r, ms));

const JSON_CONTENT = {
  hero: {
    title: 'JSON Hero Title',
    lead: 'JSON hero lead copy.',
    cta_primary: 'Get Started',
  },
  features: [{ title: 'Feature One', text: 'Does things.' }],
  faqs: [{ q: 'Question?', a: 'Answer.' }],
};

function stubFetch(content: unknown = JSON_CONTENT) {
  return sinon
    .stub(window, 'fetch')
    .callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/landing-content.json')) {
        return new Response(JSON.stringify(content), { status: 200 });
      }
      if (url.includes('/api/v1/features')) {
        return new Response(JSON.stringify({ features: {} }), { status: 200 });
      }
      return new Response('{}', { status: 200 });
    });
}

describe('LandingView', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    (window as any).BRAND_CONFIG = BRAND_CONFIG;
  });

  afterEach(() => {
    fetchStub.restore();
    delete (window as any).BRAND_CONFIG;
  });

  it('links workflow previews without loading video on the homepage', async () => {
    fetchStub = stubFetch();
    (window as any).BRAND_CONFIG = {
      ...BRAND_CONFIG,
      use_cases: [
        { href: '/use-cases', label: 'All use cases' },
        {
          href: '/use-cases/fintech',
          label: 'Fintech',
          title: 'Review a refund',
          preview: '/assets/refund.webp',
        },
        { href: '/use-cases/testing', label: 'Testing', title: 'Run tests' },
      ],
    };
    const el = await fixture<LandingView>(html`<landing-view></landing-view>`);
    await el.updateComplete;
    const grid = el.shadowRoot!.querySelector('.case-grid')!;
    expect(grid.querySelectorAll('a')).to.have.length(2);
    expect(grid.querySelectorAll('img')).to.have.length(1);
    const preview = grid.querySelector('img')!;
    expect(preview.getAttribute('src')).to.equal('/assets/refund.webp');
    expect(preview.closest('a')?.getAttribute('href')).to.equal(
      '/use-cases/fintech'
    );
    expect(preview.loading).to.equal('lazy');
    expect(grid.querySelector('video')).not.to.exist;
  });

  it('keeps slotted hero marketing copy in the light DOM (crawlable)', async () => {
    fetchStub = stubFetch();
    const el = (await fixture(html`
      <landing-view>
        <h1 slot="hero-title">Govern Every AI Agent</h1>
        <p slot="hero-lead">The MCP governance layer for teams.</p>
      </landing-view>
    `)) as LandingView;
    await tick();
    await el.updateComplete;

    // Slotted content remains in the light DOM where crawlers can read it.
    const lightTitle = el.querySelector('[slot="hero-title"]');
    expect(lightTitle, 'hero title in light DOM').to.exist;
    expect(lightTitle?.textContent).to.contain('Govern Every AI Agent');
    // And the component projects it into its rendered hero.
    expect((el as any)._heroTitle).to.contain('Govern Every AI Agent');
  });

  it('renders the default get-started marketing section', async () => {
    fetchStub = stubFetch();
    const el = (await fixture(
      html`<landing-view></landing-view>`
    )) as LandingView;
    await tick();
    await el.updateComplete;
    expect(el.shadowRoot?.querySelector('#get-started')).to.exist;
    expect(el.shadowRoot?.textContent).to.contain(
      'Turbocharge your AI Workflow with MCP'
    );
  });

  it('loads hero and feature content from JSON on client navigation', async () => {
    fetchStub = stubFetch();
    const el = (await fixture(
      html`<landing-view></landing-view>`
    )) as LandingView;
    await tick();
    await el.updateComplete;
    expect((el as any)._heroTitle).to.equal('JSON Hero Title');
    expect((el as any)._featureSlides.length).to.equal(1);
    expect(
      fetchStub
        .getCalls()
        .some((c) => String(c.args[0]).includes('/landing-content.json'))
    ).to.be.true;
  });

  it('replays carousel SVGs from cache instead of re-downloading them', async () => {
    fetchStub = stubFetch();
    const el = (await fixture(
      html`<landing-view></landing-view>`
    )) as LandingView;
    await tick();
    await el.updateComplete;
    for (const img of el.shadowRoot!.querySelectorAll('img')) {
      const src = img.getAttribute('src') || '';
      expect(src, src).to.not.match(/[?&]t=/);
    }
    (el as any)._handleSvgSlideChange(
      new CustomEvent('sl-slide-change', { detail: { index: 1 } })
    );
    await el.updateComplete;
    expect((el as any)._svgPlays[1]).to.equal(1);
    window.clearInterval((el as any)._animTimer);
  });

  it('handles empty content without rendering feature cards', async () => {
    fetchStub = stubFetch({ hero: {}, features: [], faqs: [] });
    const el = (await fixture(
      html`<landing-view></landing-view>`
    )) as LandingView;
    await tick();
    await el.updateComplete;
    expect((el as any)._featureSlides.length).to.equal(0);
    expect((el as any)._faqs.length).to.equal(0);
  });
});

describe('LandingView FAQ topics', () => {
  let fetchStub: sinon.SinonStub | undefined;
  const FAQS = [
    { q: 'What is it?', a: 'A <b>control plane</b>.', group: 'Basics' },
    { q: 'What does it cost?', a: 'Nothing.', group: 'Spend' },
    { q: 'Is it open source?', a: 'Yes.', group: 'Basics' },
  ];

  beforeEach(() => {
    (window as any).BRAND_CONFIG = BRAND_CONFIG;
  });

  afterEach(() => {
    fetchStub?.restore();
    fetchStub = undefined;
    delete (window as any).BRAND_CONFIG;
  });

  async function mount(content: unknown): Promise<ShadowRoot> {
    fetchStub = stubFetch(content);
    const el = await fixture<LandingView>(html`<landing-view></landing-view>`);
    await tick();
    await el.updateComplete;
    return el.shadowRoot!;
  }

  const visibleQuestions = (root: ShadowRoot) =>
    [...root.querySelectorAll<HTMLElement>('.faq-question')]
      .filter((question) => question.offsetHeight > 0)
      .map((question) => question.textContent!.trim());

  it('groups by topic in order of first use, and needs two topics', () => {
    expect(
      groupFaqs(FAQS).map((group) => [group.title, group.faqs.length])
    ).to.deep.equal([
      ['Basics', 2],
      ['Spend', 1],
    ]);
    expect(groupFaqs([{ q: 'Q', a: 'A' }])).to.deep.equal([]);
    expect(
      groupFaqs([...FAQS, { q: 'Q', a: 'A' }]).map((group) => group.title)
    ).to.deep.equal(['Basics', 'Spend', 'More']);
  });

  it('keeps one flat list when no question names a topic', async () => {
    const root = await mount(JSON_CONTENT);
    expect(root.querySelector('.faq-tabs')).to.not.exist;
    expect(visibleQuestions(root)).to.deep.equal(['Question?']);
  });

  it('shows one topic at a time and switches by click and by keyboard', async () => {
    const root = await mount({ ...JSON_CONTENT, faqs: FAQS });
    const tabs = [...root.querySelectorAll<HTMLElement>('.faq-tab')];
    expect(visibleQuestions(root)).to.deep.equal([
      'What is it?',
      'Is it open source?',
    ]);

    tabs[1].click();
    await tick(20);
    expect(visibleQuestions(root)).to.deep.equal(['What does it cost?']);
    expect(tabs[1].getAttribute('aria-selected')).to.equal('true');
    expect(tabs[0].tabIndex).to.equal(-1);

    tabs[1].dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown' }));
    await tick(20);
    expect(root.activeElement).to.equal(tabs[0]);
    expect(visibleQuestions(root)).to.have.length(2);

    let current = 0;
    for (const [key, expected] of [
      ['ArrowUp', 1],
      ['ArrowRight', 0],
      ['ArrowLeft', 1],
      ['Home', 0],
      ['End', 1],
    ] as const) {
      tabs[current].dispatchEvent(new KeyboardEvent('keydown', { key }));
      await tick(20);
      expect(root.activeElement, key).to.equal(tabs[expected]);
      current = expected;
    }
  });

  it('reopens an answer clicked again while it is closing', async () => {
    const root = await mount({ ...JSON_CONTENT, faqs: FAQS });
    const item = root.querySelector<HTMLDetailsElement>('.faq-item')!;
    const question = item.querySelector<HTMLElement>('.faq-question')!;
    const answer = item.querySelector<HTMLElement>('.faq-answer')!;
    const settle = async () => {
      await tick(50);
      answer.dispatchEvent(new Event('transitionend'));
    };

    question.click();
    await settle();
    expect(item.open).to.equal(true);

    question.click();
    question.click();
    await settle();
    expect(item.open).to.equal(true);
    expect(answer.style.height).to.equal('auto');

    question.click();
    await settle();
    expect(item.open).to.equal(false);
  });

  it('lists every configured setup step with its own copy button', async () => {
    const root = await mount({
      ...JSON_CONTENT,
      get_started: {
        mcp_setup_title: 'Install, log in, discover',
        cli_setup: [
          {
            step: '1. Install',
            command: 'curl -fsSL https://preloop.ai/install/cli | sh',
          },
          { step: '2. Log in', command: 'preloop login' },
          {
            step: 'Windows',
            command: 'irm https://preloop.ai/install/cli.ps1 | iex',
          },
        ],
      },
    });
    const card = root.querySelector('ide-setup-tabs')!;
    await (card as any).updateComplete;
    const setup = card.shadowRoot!;
    expect(setup.querySelector('h4')!.textContent!.trim()).to.equal(
      'Install, log in, discover'
    );
    const commands = [...setup.querySelectorAll('code')].map(
      (code) => code.textContent
    );
    // Off preloop.ai the installer carries this instance's URL (D23).
    expect(commands).to.deep.equal([
      cliInstallCommand(),
      'preloop login',
      'irm https://preloop.ai/install/cli.ps1 | iex',
    ]);
    expect(commands[0]).to.contain('PRELOOP_URL=');
    expect(setup.querySelectorAll('.copy-btn')).to.have.length(3);
    // One config needs no tabs.
    expect(setup.querySelector('[role="tablist"]')).to.not.exist;
  });

  it('reads topics from the prerendered slots', async () => {
    fetchStub = stubFetch();
    const el = await fixture<LandingView>(html`
      <landing-view>
        <h1 slot="hero-title">Hero</h1>
        <div slot="faq-0" data-q="One?" data-a="1" data-group="First"></div>
        <div slot="faq-1" data-q="Two?" data-a="2" data-group="Second"></div>
      </landing-view>
    `);
    await tick();
    await el.updateComplete;
    expect(
      [...el.shadowRoot!.querySelectorAll('.faq-tab')].map((tab) =>
        tab.textContent!.trim()
      )
    ).to.deep.equal(['First', 'Second']);
  });

  it('keeps the marquee label outside the scrolling tracks', async () => {
    const root = await mount(JSON_CONTENT);
    const labels = root.querySelectorAll('.agent-marquee-label');
    expect(labels).to.have.length(1);
    expect(labels[0].closest('.agent-marquee-content')).to.equal(null);
  });
});

describe('parseHeroVideoUrl', () => {
  it('parses a watch URL with a playlist into video + list ids', () => {
    expect(
      parseHeroVideoUrl(
        'https://www.youtube.com/watch?v=Y_geb2Or8zM&list=PLr2Jp0c-Qn2hoYL3aRZGUtBjTCVygWIXt'
      )
    ).to.deep.equal({
      videoId: 'Y_geb2Or8zM',
      listId: 'PLr2Jp0c-Qn2hoYL3aRZGUtBjTCVygWIXt',
    });
  });

  it('parses a watch URL without a playlist into a video-only target', () => {
    expect(
      parseHeroVideoUrl('https://www.youtube.com/watch?v=Y_geb2Or8zM')
    ).to.deep.equal({ videoId: 'Y_geb2Or8zM', listId: null });
  });

  it('parses a bare playlist URL into a list-only target', () => {
    expect(
      parseHeroVideoUrl('https://www.youtube.com/playlist?list=PLabc123_-')
    ).to.deep.equal({ videoId: null, listId: 'PLabc123_-' });
  });

  it('parses youtu.be short links', () => {
    expect(
      parseHeroVideoUrl('https://youtu.be/Y_geb2Or8zM?list=PLabc123')
    ).to.deep.equal({ videoId: 'Y_geb2Or8zM', listId: 'PLabc123' });
  });

  it('parses existing embed URLs, including the videoseries form', () => {
    expect(
      parseHeroVideoUrl('https://www.youtube-nocookie.com/embed/Y_geb2Or8zM')
    ).to.deep.equal({ videoId: 'Y_geb2Or8zM', listId: null });
    expect(
      parseHeroVideoUrl(
        'https://www.youtube.com/embed/videoseries?list=PLabc123'
      )
    ).to.deep.equal({ videoId: null, listId: 'PLabc123' });
  });

  it('rejects empty, malformed, non-YouTube, and id-less URLs', () => {
    expect(parseHeroVideoUrl('')).to.be.null;
    expect(parseHeroVideoUrl('not a url')).to.be.null;
    expect(parseHeroVideoUrl('https://vimeo.com/12345')).to.be.null;
    expect(parseHeroVideoUrl('https://www.youtube.com/watch')).to.be.null;
  });
});

describe('buildHeroVideoEmbedUrl', () => {
  it('builds a nocookie video+list embed with autoplay', () => {
    expect(
      buildHeroVideoEmbedUrl({ videoId: 'Y_geb2Or8zM', listId: 'PLabc123' })
    ).to.equal(
      'https://www.youtube-nocookie.com/embed/Y_geb2Or8zM?list=PLabc123&autoplay=1'
    );
  });

  it('builds a videoseries embed for list-only targets', () => {
    expect(
      buildHeroVideoEmbedUrl({ videoId: null, listId: 'PLabc123' })
    ).to.equal(
      'https://www.youtube-nocookie.com/embed/videoseries?list=PLabc123&autoplay=1'
    );
  });

  it('builds a plain video embed for video-only targets', () => {
    expect(
      buildHeroVideoEmbedUrl({ videoId: 'Y_geb2Or8zM', listId: null })
    ).to.equal('https://www.youtube-nocookie.com/embed/Y_geb2Or8zM?autoplay=1');
  });

  it('returns null for a null target', () => {
    expect(buildHeroVideoEmbedUrl(null)).to.be.null;
  });
});

describe('LandingView hero video', () => {
  let fetchStub: sinon.SinonStub;

  const HERO_WITH_VIDEO = {
    hero: {
      title: 'Hero',
      lead: 'Lead',
      image: '/assets/screenshots/quickstart/dark/agent_bubble.png',
      image_alt: 'Product screenshot',
      video_playlist_url:
        'https://www.youtube.com/watch?v=Y_geb2Or8zM&list=PLr2Jp0c-Qn2hoYL3aRZGUtBjTCVygWIXt',
    },
    features: [],
    faqs: [],
  };

  beforeEach(() => {
    (window as any).BRAND_CONFIG = BRAND_CONFIG;
  });

  afterEach(() => {
    fetchStub.restore();
    delete (window as any).BRAND_CONFIG;
  });

  describe('desktop hero geometry', () => {
    let originalViewport: { width: number; height: number };

    beforeEach(async () => {
      originalViewport = {
        width: window.innerWidth,
        height: window.innerHeight,
      };
    });

    afterEach(async () => {
      await setViewport(originalViewport);
    });

    for (const [width, height, minGap, maxGap] of [
      [1440, 900, 64, 80],
      [1920, 1080, 126, 130],
    ]) {
      for (const [label, eyebrow] of [
        ['absent', ''],
        ['single-line', 'The open-source AI agent control plane'],
        ['wrapped', 'The open-source AI agent control plane '.repeat(2)],
      ]) {
        it(`aligns the video at ${width}×${height} when the eyebrow is ${label}`, async () => {
          await setViewport({ width, height });
          fetchStub = stubFetch({
            ...HERO_WITH_VIDEO,
            hero: { ...HERO_WITH_VIDEO.hero, eyebrow },
          });
          const el = await fixture<LandingView>(
            html`<landing-view></landing-view>`
          );
          await tick();
          await el.updateComplete;
          const root = el.shadowRoot!;
          const title = root.querySelector('h1')!;
          const visual = root.querySelector('.hero-visual--video')!;
          const eyebrowElement = root.querySelector('.hero-eyebrow');
          if (eyebrowElement) {
            const lines =
              eyebrowElement.getBoundingClientRect().height /
              parseFloat(getComputedStyle(eyebrowElement).lineHeight);
            expect(lines).to.be.closeTo(label === 'wrapped' ? 2 : 1, 0.1);
          } else {
            expect(label).to.equal('absent');
          }
          const capTop =
            title.getBoundingClientRect().top +
            0.12 * parseFloat(getComputedStyle(title).fontSize);
          expect(visual.getBoundingClientRect().top).to.be.closeTo(capTop, 1);

          const header = root.querySelector('app-header')!;
          const firstContent = eyebrowElement ?? title;
          expect(
            firstContent.getBoundingClientRect().top -
              header.getBoundingClientRect().bottom
          ).to.be.within(minGap, maxGap);

          const marquee = root.querySelector('.agent-marquee-track')!;
          expect(marquee.getBoundingClientRect().bottom).to.be.at.most(
            height - 12
          );
        });
      }
    }
  });

  it('renders no play button when the knob is absent (default hero)', async () => {
    fetchStub = stubFetch({
      hero: { title: 'Hero', image: '/img.png', image_alt: 'alt' },
      features: [],
      faqs: [],
    });
    const el = (await fixture(
      html`<landing-view></landing-view>`
    )) as LandingView;
    await tick();
    await el.updateComplete;

    expect(el.shadowRoot?.querySelector('.hero-visual img')).to.exist;
    expect(el.shadowRoot?.querySelector('.hero-video-play')).to.not.exist;
    expect(el.shadowRoot?.querySelector('iframe')).to.not.exist;
  });

  it('renders no play button for an unparseable knob value', async () => {
    fetchStub = stubFetch({
      hero: {
        title: 'Hero',
        image: '/img.png',
        video_playlist_url: 'not a url',
      },
      features: [],
      faqs: [],
    });
    const el = (await fixture(
      html`<landing-view></landing-view>`
    )) as LandingView;
    await tick();
    await el.updateComplete;

    expect(el.shadowRoot?.querySelector('.hero-video-play')).to.not.exist;
  });

  it('renders the play button over the screenshot with no YouTube URL before click', async () => {
    fetchStub = stubFetch(HERO_WITH_VIDEO);
    const el = (await fixture(
      html`<landing-view></landing-view>`
    )) as LandingView;
    await tick();
    await el.updateComplete;

    const playBtn = el.shadowRoot?.querySelector(
      '.hero-video-play'
    ) as HTMLButtonElement;
    expect(playBtn).to.exist;
    expect(playBtn.getAttribute('aria-label')).to.contain('Play');
    // Poster is still the real product screenshot.
    const img = el.shadowRoot?.querySelector(
      '.hero-visual--video img'
    ) as HTMLImageElement;
    expect(img).to.exist;
    expect(img.getAttribute('src')).to.equal(
      HERO_WITH_VIDEO.hero.image.replace('.png', '-800.webp')
    );
    expect(img.srcset).to.contain(`${HERO_WITH_VIDEO.hero.image} 3200w`);
    // Click-to-load: nothing in the shadow DOM references YouTube yet.
    expect(el.shadowRoot?.querySelector('iframe')).to.not.exist;
    expect(el.shadowRoot?.innerHTML).to.not.contain('youtube');
  });

  it('shows the whole poster screenshot instead of cropping it to 16:9', async () => {
    fetchStub = stubFetch(HERO_WITH_VIDEO);
    const el = (await fixture(
      html`<landing-view></landing-view>`
    )) as LandingView;
    await tick();
    await el.updateComplete;

    const wrapper = el.shadowRoot?.querySelector(
      '.hero-visual--video'
    ) as HTMLElement;
    const img = wrapper.querySelector('img') as HTMLImageElement;
    // The bundled poster is 3200x1900. A 16:9 box with object-fit: cover
    // clipped the console header and the canvas legend. With the image box
    // at the poster's own ratio, object-fit has nothing left to crop.
    const box = wrapper.getBoundingClientRect();
    expect(box.height).to.be.greaterThan(0);
    expect(box.width / box.height).to.be.closeTo(3200 / 1900, 0.02);
    const shot = img.getBoundingClientRect();
    expect(shot.width / shot.height).to.be.closeTo(3200 / 1900, 0.02);

    // Playing must not move the layout: the iframe covers the same box.
    (
      el.shadowRoot?.querySelector('.hero-video-play') as HTMLButtonElement
    ).click();
    await el.updateComplete;
    const playing = wrapper.getBoundingClientRect();
    expect(playing.height).to.be.closeTo(box.height, 0.5);
    const frame = el.shadowRoot
      ?.querySelector('iframe.hero-video-frame')
      ?.getBoundingClientRect() as DOMRect;
    expect(frame.height).to.be.closeTo(box.height, 1);
  });

  it('swaps in the nocookie iframe on click and restores the image on close', async () => {
    fetchStub = stubFetch(HERO_WITH_VIDEO);
    const el = (await fixture(
      html`<landing-view></landing-view>`
    )) as LandingView;
    await tick();
    await el.updateComplete;

    const playBtn = el.shadowRoot?.querySelector(
      '.hero-video-play'
    ) as HTMLButtonElement;
    playBtn.click();
    await el.updateComplete;

    const iframe = el.shadowRoot?.querySelector(
      'iframe.hero-video-frame'
    ) as HTMLIFrameElement;
    expect(iframe).to.exist;
    expect(iframe.getAttribute('src')).to.equal(
      'https://www.youtube-nocookie.com/embed/Y_geb2Or8zM?list=PLr2Jp0c-Qn2hoYL3aRZGUtBjTCVygWIXt&autoplay=1'
    );
    expect(el.shadowRoot?.querySelector('.hero-video-play')).to.not.exist;

    const closeBtn = el.shadowRoot?.querySelector(
      '.hero-video-close'
    ) as HTMLButtonElement;
    expect(closeBtn).to.exist;
    closeBtn.click();
    await el.updateComplete;

    expect(el.shadowRoot?.querySelector('iframe')).to.not.exist;
    expect(el.shadowRoot?.querySelector('.hero-video-play')).to.exist;
    expect(el.shadowRoot?.querySelector('.hero-visual--video img')).to.exist;
  });

  it('reads the knob from the SSR hero-video slot', async () => {
    fetchStub = stubFetch();
    const el = (await fixture(html`
      <landing-view>
        <div
          slot="hero-image"
          data-src="/img.png"
          data-alt="Product screenshot"
        ></div>
        <div
          slot="hero-video"
          data-url="https://www.youtube.com/watch?v=Y_geb2Or8zM&list=PLabc123"
        ></div>
      </landing-view>
    `)) as LandingView;
    await tick();
    await el.updateComplete;

    expect(el.shadowRoot?.querySelector('.hero-video-play')).to.exist;
    expect(el.shadowRoot?.querySelector('iframe')).to.not.exist;
  });
});

describe('LandingView hero CTA row and footer disclaimer', () => {
  let fetchStub: sinon.SinonStub;

  const HERO_WITH_INSTALL_AND_LEGAL = {
    hero: {
      title: 'Hero',
      lead: 'Lead',
      install_command: 'curl -fsSL https://example.com/install | sh',
      install_caption: 'macOS, Windows or Linux.',
      cta_secondary: 'Book a Demo',
      cta_secondary_url: '/request-demo',
      trust_tags: ['Apache-2.0', 'Self-hostable'],
      image: '/img.png',
      image_alt: 'Product screenshot',
    },
    features: [],
    faqs: [{ q: 'Question?', a: 'Answer.' }],
    legal_disclaimer:
      'Preloop is not a law firm and does not provide legal advice.',
  };

  beforeEach(() => {
    (window as any).BRAND_CONFIG = BRAND_CONFIG;
  });

  afterEach(() => {
    fetchStub.restore();
    delete (window as any).BRAND_CONFIG;
  });

  describe('hero demo row layout', () => {
    let originalViewport: { width: number; height: number };

    beforeEach(() => {
      originalViewport = {
        width: window.innerWidth,
        height: window.innerHeight,
      };
    });

    afterEach(async () => {
      await setViewport(originalViewport);
    });

    async function renderDemo(width: number, overrides = {}) {
      await setViewport({ width, height: 900 });
      fetchStub = stubFetch({
        ...HERO_WITH_INSTALL_AND_LEGAL,
        hero: {
          ...HERO_WITH_INSTALL_AND_LEGAL.hero,
          video_playlist_url: 'https://www.youtube.com/watch?v=AK2OMIHdjow',
          demo_link: {
            before: 'or',
            text: 'watch Preloop in 100 seconds',
            url: '/watch',
          },
          ...overrides,
        },
      });
      const el = await fixture<LandingView>(
        html`<landing-view></landing-view>`
      );
      await tick();
      await el.updateComplete;
      return el.shadowRoot!;
    }

    for (const width of [1151, 1200, 1280, 1366, 1440, 1920]) {
      it(`centers the demo actions on one line beneath the video at ${width}px`, async () => {
        const root = await renderDemo(width);
        const row = root.querySelector('.hero-secondary-cta')!;
        const video = root.querySelector('.hero-visual')!;
        expect(row.parentElement === video.parentElement, 'shared media column')
          .to.be.true;
        const rowBox = row.getBoundingClientRect();
        const videoBox = video.getBoundingClientRect();
        expect(rowBox.top - videoBox.bottom).to.be.closeTo(28, 1);
        expect(rowBox.left).to.be.closeTo(videoBox.left, 1);
        expect(rowBox.right).to.be.closeTo(videoBox.right, 1);

        const label = row.querySelector('.hero-secondary-text')!;
        const button = row.querySelector('sl-button')!;
        const link = row.querySelector('.hero-demo-link')!;
        expect(label.getBoundingClientRect().width > 0).to.equal(width >= 1280);
        const visible = width >= 1280 ? [label, button, link] : [button, link];
        const boxes = visible.map((piece) => piece.getBoundingClientRect());
        for (const box of boxes) {
          expect((box.top + box.bottom) / 2).to.be.closeTo(
            (rowBox.top + rowBox.bottom) / 2,
            1
          );
        }
        expect(boxes[0].left - rowBox.left).to.be.closeTo(
          rowBox.right - boxes[boxes.length - 1].right,
          1
        );
        for (const text of visible.filter((piece) => piece !== button)) {
          const range = document.createRange();
          range.selectNodeContents(text);
          const rects = Array.from(range.getClientRects());
          expect(
            Math.max(...rects.map((rect) => rect.top)) -
              Math.min(...rects.map((rect) => rect.top))
          ).to.be.at.most(1);
        }
        expect(button.getAttribute('data-track')).to.equal('cta_demo_hero');
        expect(button.getAttribute('href')).to.equal('/request-demo');
        expect(link.querySelector('a')?.getAttribute('href')).to.equal(
          '/watch'
        );
        const actions = [
          root.querySelector('.hero-install-copy')!,
          video.querySelector('button')!,
          button,
          link.querySelector('a')!,
        ];
        for (const [index, action] of actions.slice(1).entries()) {
          expect(
            actions[index].compareDocumentPosition(action) &
              Node.DOCUMENT_POSITION_FOLLOWING
          ).to.equal(Node.DOCUMENT_POSITION_FOLLOWING);
        }
      });
    }

    for (const width of [1024, 390]) {
      it(`keeps the stacked demo row below the trust tags at ${width}px`, async () => {
        const root = await renderDemo(width);
        const boxes = [
          '.hero-visual',
          '.hero-install',
          '.hero-trust-tags',
          '.hero-secondary-cta',
        ].map((selector) =>
          root.querySelector(selector)!.getBoundingClientRect()
        );
        if (width > 768) {
          expect(boxes[1].top).to.be.greaterThan(boxes[0].bottom);
        } else {
          // Phones: the actions come first, the screenshot closes the hero.
          expect(boxes[0].top).to.be.greaterThan(boxes[3].bottom);
        }
        expect(boxes[2].top).to.be.greaterThan(boxes[1].bottom);
        expect(boxes[3].top - boxes[2].bottom).to.be.closeTo(24, 1);
      });
    }

    it('keeps the standalone demo row for a hero without a visual', async () => {
      const root = await renderDemo(1440, { image: '' });
      expect(root.querySelector('.hero-inner')!.nextElementSibling).to.equal(
        root.querySelector('.hero-secondary-cta')
      );
    });

    it('leaves no row or space below the video when the brand omits the demo CTA', async () => {
      const root = await renderDemo(1440, { cta_secondary: '' });
      const video = root.querySelector('.hero-visual')!;
      expect(root.querySelector('.hero-secondary-cta')).to.not.exist;
      expect(video.parentElement!.getBoundingClientRect().bottom).to.be.closeTo(
        video.getBoundingClientRect().bottom,
        1
      );
    });
  });

  for (const width of [1440, 390]) {
    it(`shows every install tab's whole one-liner at ${width} wide`, async () => {
      const { setViewport } = await import('@web/test-runner-commands');
      await setViewport({ width, height: 900 });
      try {
        // The real commands: the longest is 46 characters beside Copy.
        const tabs = [
          {
            label: 'Install the CLI',
            command: 'curl -fsSL https://preloop.ai/install/cli | sh',
          },
          {
            label: 'Windows',
            command: 'irm https://preloop.ai/install/cli.ps1 | iex',
            prompt: 'PS>',
          },
          {
            label: 'Self-host the stack',
            command: 'curl -fsSL https://preloop.ai/install/oss | sh',
          },
        ];
        fetchStub = stubFetch({
          ...HERO_WITH_INSTALL_AND_LEGAL,
          hero: { ...HERO_WITH_INSTALL_AND_LEGAL.hero, install_tabs: tabs },
        });
        const el = (await fixture(
          html`<landing-view></landing-view>`
        )) as LandingView;
        await tick();
        await el.updateComplete;

        const buttons = Array.from(
          el.shadowRoot?.querySelectorAll('.hero-install-tab') || []
        ) as HTMLButtonElement[];
        expect(buttons.length).to.equal(3);
        const widget = el.shadowRoot?.querySelector(
          '.hero-install'
        ) as HTMLElement;
        for (const button of buttons) {
          // Every tab label sits inside the widget, none pushed off its edge.
          const box = button.getBoundingClientRect();
          const outer = widget.getBoundingClientRect();
          expect(box.right).to.be.at.most(outer.right + 0.5);
          expect(box.left).to.be.at.least(outer.left - 0.5);
        }
        // One line of tabs, and arrow keys move between them.
        expect(
          new Set(buttons.map((button) => button.offsetTop)).size
        ).to.equal(1);
        buttons[0].dispatchEvent(
          new KeyboardEvent('keydown', { key: 'ArrowLeft' })
        );
        await tick(20);
        expect(el.shadowRoot!.activeElement).to.equal(buttons[2]);
        expect(buttons[2].getAttribute('aria-selected')).to.equal('true');

        for (const [index, tab] of tabs.entries()) {
          buttons[index].click();
          await el.updateComplete;
          const cmd = el.shadowRoot?.querySelector(
            '.hero-install-cmd'
          ) as HTMLElement;
          expect(cmd.textContent?.trim()).to.equal(tab.command);
          expect(
            cmd.scrollWidth,
            `the end of "${tab.command}" is not scrolled out of view`
          ).to.be.at.most(cmd.clientWidth);
          // Not clipped by the row either: the command ends inside it.
          const row = el.shadowRoot?.querySelector(
            '.hero-install-row'
          ) as HTMLElement;
          expect(cmd.getBoundingClientRect().right).to.be.at.most(
            row.getBoundingClientRect().right + 0.5
          );
          expect(
            el.shadowRoot?.querySelector('.hero-install-prompt')?.textContent
          ).to.equal(tab.prompt || '$');
        }
      } finally {
        await setViewport({ width: 800, height: 600 });
      }
    });
  }

  it('gives every trust tag its own leading marker so a wrapped row has no dangling dot', async () => {
    fetchStub = stubFetch(HERO_WITH_INSTALL_AND_LEGAL);
    const el = (await fixture(
      html`<landing-view></landing-view>`
    )) as LandingView;
    await tick();
    await el.updateComplete;

    const tags = Array.from(
      el.shadowRoot?.querySelectorAll('.hero-trust-tag') || []
    );
    expect(tags.length).to.equal(2);
    for (const tag of tags) {
      expect(getComputedStyle(tag, '::before').content).to.not.equal('none');
      // No trailing separator: that is what dangled at the end of a row.
      expect(getComputedStyle(tag, '::after').content).to.equal('none');
    }
  });

  it('keeps the disclaimer out of the FAQ and renders it in the footer', async () => {
    fetchStub = stubFetch(HERO_WITH_INSTALL_AND_LEGAL);
    const el = (await fixture(
      html`<landing-view></landing-view>`
    )) as LandingView;
    await tick();
    await el.updateComplete;

    const faq = el.shadowRoot?.querySelector('.faq-section');
    expect(faq).to.exist;
    expect(faq?.nextElementSibling?.classList.contains('legal-disclaimer')).to
      .be.false;
    expect(el.shadowRoot?.querySelector('main .legal-disclaimer')).to.not.exist;
    expect(el.shadowRoot?.querySelector('.faq-section + p.legal-disclaimer')).to
      .not.exist;

    const footer = el.shadowRoot?.querySelector('app-footer');
    expect(footer).to.exist;
    await (footer as HTMLElement & { updateComplete: Promise<unknown> })
      .updateComplete;
    const disclaimer = footer?.shadowRoot?.querySelector('.legal-disclaimer');
    expect(disclaimer, 'disclaimer present in the footer').to.exist;
    expect((disclaimer?.textContent || '').trim()).to.equal(
      HERO_WITH_INSTALL_AND_LEGAL.legal_disclaimer
    );
  });
});

describe('LandingView responsive screenshots', () => {
  const original = '/assets/screenshots/quickstart/dark/agent_bubble.png';
  const feature = '/assets/screenshots/quickstart/dark/cost_page.png';
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    (window as any).BRAND_CONFIG = BRAND_CONFIG;
  });

  afterEach(() => {
    fetchStub.restore();
    delete (window as any).BRAND_CONFIG;
  });

  for (const source of ['JSON', 'slotted HTML']) {
    it(`uses responsive previews and original lightbox links from ${source}`, async () => {
      fetchStub = stubFetch({
        hero: { title: 'Hero', image: original, image_alt: 'Active agents' },
        features: [
          { title: 'Costs', text: 'Track spending.', placeholderImg: feature },
        ],
        faqs: [],
      });
      const el = (await fixture(
        source === 'JSON'
          ? html`<landing-view></landing-view>`
          : html`
              <landing-view>
                <h1 slot="hero-title">Hero</h1>
                <div
                  slot="hero-image"
                  data-src=${original}
                  data-alt="Active agents"
                ></div>
                <div
                  slot="feature-0"
                  data-title="Costs"
                  data-text="Track spending."
                  data-img=${feature}
                ></div>
              </landing-view>
            `
      )) as LandingView;
      await tick();
      await el.updateComplete;
      const hero =
        el.shadowRoot!.querySelector<HTMLImageElement>('.hero-visual img')!;
      const preview = el.shadowRoot!.querySelector<HTMLImageElement>(
        '.feature-stacked-image'
      )!;
      expect(hero.getAttribute('src')).to.equal(
        original.replace('.png', '-800.webp')
      );
      expect(hero.srcset).to.contain('1600.webp 1600w');
      expect(hero.srcset).to.contain(`${original} 3200w`);
      expect(hero.sizes).to.contain('1150px');
      expect(hero.loading).to.equal('eager');
      expect(preview.loading).to.equal('lazy');
      expect(preview.srcset).to.contain('cost_page-800.webp 800w');
      const link = hero.closest('a')!;
      expect(link.getAttribute('href')).to.equal(original);
      expect(link.hasAttribute('aria-hidden')).to.be.false;
      expect(preview.closest('a')!.getAttribute('href')).to.equal(feature);
      // Enter on an anchor dispatches a click, opening the same full-size lightbox.
      link.click();
      await el.updateComplete;
      expect(
        el.shadowRoot!.querySelector('.lightbox-image')?.getAttribute('src')
      ).to.equal(original);
      // Modified clicks keep the browser's native new-tab behavior.
      const modifiedClick = new MouseEvent('click', {
        ctrlKey: true,
        cancelable: true,
      });
      let intercepted = true;
      link.addEventListener(
        'click',
        (event) => {
          intercepted = event.defaultPrevented;
          event.preventDefault(); // Keep the test page in place after checking the handler.
        },
        { once: true }
      );
      link.dispatchEvent(modifiedClick);
      expect(intercepted).to.be.false;
    });
  }

  it('says a feature screenshot opens larger, and lets the reader zoom and fit it', async () => {
    fetchStub = stubFetch({
      hero: { title: 'Hero' },
      features: [
        { title: 'Audit', text: 'Screenshot', placeholderImg: feature },
      ],
    });
    const el = await fixture<LandingView>(html`<landing-view></landing-view>`);
    await tick();
    await el.updateComplete;
    const link = el.shadowRoot!.querySelector<HTMLAnchorElement>(
      '.feature-stacked-image-wrapper'
    )!;
    // The affordance is drawn inside the link and named for assistive tech.
    const hint = link.querySelector('.feature-enlarge-hint')!;
    expect(hint.textContent?.trim()).to.equal('Enlarge');
    expect(hint.getAttribute('aria-hidden')).to.equal('true');
    expect(link.getAttribute('aria-label')).to.equal(
      'Enlarge the screenshot: Audit'
    );
    expect(getComputedStyle(link).position).to.equal('relative');

    link.click();
    await el.updateComplete;
    // The dialog has to be a registered element that really opens: as an
    // unknown tag it left the picture in the page flow, under the footer.
    const dialog = el.shadowRoot!.querySelector<
      HTMLElement & { open: boolean; updateComplete: Promise<unknown> }
    >('sl-dialog.lightbox-dialog')!;
    expect(customElements.get('sl-dialog'), 'sl-dialog is registered').to.exist;
    await dialog.updateComplete;
    expect(dialog.open).to.equal(true);
    // The dialog is named after the screenshot it shows, for screen readers
    // and as the visible title.
    expect(dialog.getAttribute('label')).to.equal('Screenshot: Audit');
    const panel = dialog.shadowRoot!.querySelector('[part="panel"]')!;
    const titleId = panel.getAttribute('aria-labelledby')!;
    expect(
      dialog.shadowRoot!.getElementById(titleId)?.textContent?.trim()
    ).to.equal('Screenshot: Audit');
    expect(
      el.shadowRoot!.querySelector('.lightbox-image')?.getAttribute('alt')
    ).to.equal('Audit, enlarged');
    expect(
      getComputedStyle(dialog.shadowRoot!.querySelector('[part="base"]')!)
        .position
    ).to.equal('fixed');
    const zoom =
      el.shadowRoot!.querySelector<HTMLButtonElement>('.lightbox-zoom')!;
    expect(zoom.getAttribute('aria-pressed')).to.equal('false');
    expect(zoom.getAttribute('aria-label')).to.equal('Zoom the screenshot');
    expect(
      zoom.closest('.lightbox-scroll'),
      'the zoomed picture pans inside its own box'
    ).to.exist;

    zoom.click();
    await el.updateComplete;
    expect(zoom.getAttribute('aria-pressed')).to.equal('true');
    expect(zoom.getAttribute('aria-label')).to.equal(
      'Fit the screenshot to the window'
    );
    const image = zoom.querySelector<HTMLImageElement>('.lightbox-image')!;
    expect(getComputedStyle(image).maxWidth).to.equal('none');
    expect(
      el.shadowRoot!.querySelector('.lightbox-hint')?.textContent
    ).to.contain('again to fit');

    // Opening another screenshot starts fitted again.
    zoom.click();
    zoom.click();
    await el.updateComplete;
    link.click();
    await el.updateComplete;
    expect(
      el
        .shadowRoot!.querySelector('.lightbox-zoom')
        ?.getAttribute('aria-pressed')
    ).to.equal('false');
  });

  it('opens carousel stills at full size and keeps video thumbnails playable', async () => {
    fetchStub = stubFetch({
      hero: { title: 'Hero' },
      features_layout: 'carousel',
      features: [
        { title: 'Still', text: 'Screenshot', placeholderImg: feature },
        {
          title: 'Video',
          text: 'Video',
          placeholderImg: original,
          videoUrl: 'https://www.youtube.com/watch?v=Y_geb2Or8zM',
        },
      ],
    });
    const el = await fixture<LandingView>(html`<landing-view></landing-view>`);
    await tick();
    await el.updateComplete;
    const links = el.shadowRoot!.querySelectorAll<HTMLAnchorElement>(
      'sl-carousel-item:not([data-clone]) .image-placeholder'
    );
    const stillLink = Array.from(links).find(
      (link) => link.getAttribute('href') === feature
    )!;
    const videoLink = Array.from(links).find((link) =>
      link.getAttribute('href')!.startsWith('https://www.youtube.com/')
    )!;
    expect(stillLink).to.exist;
    stillLink.click();
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('.lightbox-image')?.getAttribute('src')
    ).to.equal(feature);
    let videoClickIntercepted = true;
    videoLink.addEventListener(
      'click',
      (event) => {
        videoClickIntercepted = event.defaultPrevented;
        event.preventDefault();
      },
      { once: true }
    );
    videoLink.dispatchEvent(
      new MouseEvent('click', { metaKey: true, cancelable: true })
    );
    expect(videoClickIntercepted).to.be.false;
    videoLink.click();
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('.video-wrapper iframe')?.getAttribute('src')
    ).to.contain('Y_geb2Or8zM');
  });

  it('keeps custom brand images usable without guessed derivatives', async () => {
    fetchStub = stubFetch({
      hero: { title: 'Hero', image: '/custom.png' },
      features: [],
    });
    const el = await fixture<LandingView>(html`<landing-view></landing-view>`);
    await tick();
    await el.updateComplete;
    const image = el.shadowRoot!.querySelector('.hero-visual img')!;
    expect(image.getAttribute('src')).to.equal('/custom.png');
    expect(image.hasAttribute('srcset')).to.be.false;
    expect(image.hasAttribute('sizes')).to.be.false;
  });
});

describe('LandingView copy knobs', () => {
  let fetchStub: sinon.SinonStub;

  const BASE = {
    hero: {
      title: 'Hero',
      lead: 'Lead',
      cta_secondary: 'Book a Demo',
      cta_secondary_url: '/request-demo',
      install_tabs: [
        {
          label: 'Install the CLI',
          command: 'curl -fsSL https://example.com/cli | sh',
          caption: 'Finds the agents on this machine.',
        },
        {
          label: 'Windows',
          command: 'irm https://example.com/cli.ps1 | iex',
          caption: 'In PowerShell.',
        },
      ],
    },
    extended_description: 'Extended description.',
    features: [{ title: 'Feature One', text: 'Does things.' }],
    faqs: [{ q: 'Question?', a: 'Answer.' }],
  };

  const KNOBS = {
    ...BASE,
    hero: {
      ...BASE.hero,
      eyebrow: 'The open-source AI agent control plane',
      demo_link: {
        before: 'or',
        text: 'watch Preloop in 100 seconds',
        url: 'https://www.youtube.com/watch?v=AK2OMIHdjow',
      },
      install_tabs: [
        {
          ...BASE.hero.install_tabs[0],
          caption_link: {
            text: 'What does this script do?',
            url: 'https://docs.example.com/install/',
          },
        },
        { ...BASE.hero.install_tabs[1], prompt: 'PS>' },
      ],
    },
    marquee_label: 'works with',
    proof_strip: {
      text: 'We run Preloop on Preloop.',
      link_text: 'See recent pull requests',
      link_url: 'https://github.com/preloop/preloop/pulls',
    },
    diagram_carousel: false,
    final_cta: {
      title: 'Final title',
      primary_label: 'Start free',
      secondary_label: 'Book a Demo',
    },
    features: [
      {
        title: 'Feature One',
        text: 'Does things.',
        bullets: ['First bullet', 'Second bullet'],
        link: { text: 'Watch the loop', url: 'https://example.com/loop' },
      },
    ],
  };

  async function render(content: unknown): Promise<LandingView> {
    fetchStub = stubFetch(content);
    const el = (await fixture(
      html`<landing-view></landing-view>`
    )) as LandingView;
    await tick();
    await el.updateComplete;
    return el;
  }

  beforeEach(() => {
    (window as any).BRAND_CONFIG = BRAND_CONFIG;
  });

  afterEach(() => {
    fetchStub.restore();
    delete (window as any).BRAND_CONFIG;
  });

  it("renders exactly today's strings when no knob is set", async () => {
    const el = await render(BASE);
    const root = el.shadowRoot!;
    expect(root.querySelector('.hero-eyebrow')).to.not.exist;
    expect(root.querySelector('.hero-demo-link')).to.not.exist;
    expect(root.querySelector('.hero-install-caption-link')).to.not.exist;
    expect(root.querySelector('.hero-install-prompt')?.textContent).to.equal(
      '$'
    );
    const labels = Array.from(
      root.querySelectorAll('.agent-marquee-label')
    ).map((n) => n.textContent?.trim());
    expect(labels).to.deep.equal(['secure any agent']);
    expect(root.querySelector('.proof-strip')).to.not.exist;
    expect(root.querySelector('.feature-bullets')).to.not.exist;
    expect(root.querySelector('.feature-link')).to.not.exist;
    expect(root.querySelector('#svg-carousel')).to.exist;
    const finalCta = root.querySelector('.final-cta') as HTMLElement;
    expect(finalCta.querySelector('h2')?.textContent).to.equal(
      'Move fast. Stay safe. Stay on budget.'
    );
    const buttons = Array.from(finalCta.querySelectorAll('sl-button')).map(
      (b) => b.textContent?.trim()
    );
    expect(buttons).to.deep.equal(['Get Started for Free', 'Request a Demo']);
  });

  it('clears copy feedback when the active install tab is selected again', async () => {
    const el = await render(KNOBS);
    const root = el.shadowRoot!;
    const copy = root.querySelector<HTMLButtonElement>('.hero-install-copy')!;
    const write = sinon.stub(navigator.clipboard, 'writeText').resolves();
    try {
      copy.click();
      await tick(0);
      expect(copy.textContent?.trim()).to.equal('Copied');
      root
        .querySelector<HTMLButtonElement>('.hero-install-tab.active')!
        .click();
      await el.updateComplete;
      expect(copy.textContent?.trim()).to.equal('Copy');
    } finally {
      write.restore();
    }
  });

  it('renders every knob when it is set', async () => {
    const el = await render(KNOBS);
    const root = el.shadowRoot!;

    const eyebrow = root.querySelector('.hero-eyebrow') as HTMLElement;
    expect(eyebrow.textContent).to.equal(
      'The open-source AI agent control plane'
    );
    // Above the H1, in the copy column.
    const title = root.querySelector('h1')!;
    expect(eyebrow.closest('.hero-column')?.contains(title)).to.be.true;
    expect(
      eyebrow.compareDocumentPosition(title) & Node.DOCUMENT_POSITION_FOLLOWING
    ).to.equal(Node.DOCUMENT_POSITION_FOLLOWING);

    const demo = root.querySelector('.hero-demo-link') as HTMLElement;
    expect(demo.closest('.hero-secondary-cta')).to.exist;
    expect(demo.textContent?.replace(/\s+/g, ' ').trim()).to.equal(
      'or watch Preloop in 100 seconds'
    );
    const demoAnchor = demo.querySelector('a') as HTMLAnchorElement;
    expect(demoAnchor.href).to.equal(
      'https://www.youtube.com/watch?v=AK2OMIHdjow'
    );
    expect(demoAnchor.target).to.equal('_blank');
    expect(demoAnchor.rel).to.contain('noopener');

    const captionLink = root.querySelector(
      '.hero-install-caption-link'
    ) as HTMLAnchorElement;
    expect(captionLink.textContent).to.equal('What does this script do?');
    expect(captionLink.closest('.hero-install-caption')).to.exist;

    // The second tab draws its own prompt and has no caption link.
    (root.querySelectorAll('.hero-install-tab')[1] as HTMLElement).click();
    await el.updateComplete;
    expect(root.querySelector('.hero-install-prompt')?.textContent).to.equal(
      'PS>'
    );
    expect(root.querySelector('.hero-install-caption-link')).to.not.exist;

    const labels = Array.from(
      root.querySelectorAll('.agent-marquee-label')
    ).map((n) => n.textContent?.trim());
    expect(labels).to.deep.equal(['works with']);

    const proof = root.querySelector('.proof-strip') as HTMLElement;
    expect(proof.textContent).to.contain('We run Preloop on Preloop.');
    expect(
      (proof.querySelector('a') as HTMLAnchorElement).textContent
    ).to.equal('See recent pull requests');

    const bullets = Array.from(
      root.querySelectorAll('.feature-bullets li')
    ).map((li) => li.textContent);
    expect(bullets).to.deep.equal(['First bullet', 'Second bullet']);
    const featureLink = root.querySelector(
      '.feature-link'
    ) as HTMLAnchorElement;
    expect(featureLink.textContent).to.equal('Watch the loop');
    expect(featureLink.href).to.equal('https://example.com/loop');

    expect(root.querySelector('#svg-carousel')).to.not.exist;

    const finalCta = root.querySelector('.final-cta') as HTMLElement;
    expect(finalCta.querySelector('h2')?.textContent).to.equal('Final title');
    const buttons = Array.from(finalCta.querySelectorAll('sl-button')).map(
      (b) => b.textContent?.trim()
    );
    expect(buttons).to.deep.equal(['Start free', 'Book a Demo']);
  });

  it('ignores half-filled link knobs', async () => {
    const el = await render({
      ...BASE,
      hero: { ...BASE.hero, demo_link: { text: 'No URL' } },
      proof_strip: { text: '' },
      features: [
        { title: 'F', text: 'T', bullets: ['', '  '], link: { url: '/x' } },
      ],
    });
    const root = el.shadowRoot!;
    expect(root.querySelector('.hero-demo-link')).to.not.exist;
    expect(root.querySelector('.proof-strip')).to.not.exist;
    expect(root.querySelector('.feature-bullets')).to.not.exist;
    expect(root.querySelector('.feature-link')).to.not.exist;
  });

  it('shows a caption link on a tab that has no caption text', async () => {
    const el = await render({
      ...BASE,
      hero: {
        ...BASE.hero,
        install_tabs: [
          {
            label: 'Install the CLI',
            command: 'curl -fsSL https://example.com/cli | sh',
            caption_link: { text: 'What does this script do?', url: '/docs' },
          },
        ],
      },
    });
    const link = el.shadowRoot!.querySelector(
      '.hero-install-caption .hero-install-caption-link'
    );
    expect(link?.textContent?.trim()).to.equal('What does this script do?');
  });

  it('reads every knob from the prerendered slots and keeps the text in the light DOM', async () => {
    fetchStub = stubFetch({});
    const el = (await fixture(html`
      <landing-view>
        <p slot="hero-eyebrow">The open-source AI agent control plane</p>
        <h1 slot="hero-title">Hero</h1>
        <p slot="hero-lead">Lead</p>
        <span slot="cta-secondary">Book a Demo</span>
        <span slot="cta-secondary-url">/request-demo</span>
        <script type="application/json" slot="cta-install-tabs">
          [
            {
              "label": "Install the CLI",
              "command": "curl x | sh",
              "caption": "Finds agents.",
              "caption_link": {
                "text": "What does this script do?",
                "url": "https://docs.example.com/"
              }
            },
            { "label": "Windows", "command": "irm x | iex", "prompt": "PS>" }
          ]
        </script>
        <p
          slot="hero-demo-link"
          data-before="or"
          data-text="watch Preloop in 100 seconds"
          data-url="https://www.youtube.com/watch?v=AK2OMIHdjow"
        >
          or <a href="https://www.youtube.com/watch?v=AK2OMIHdjow">watch</a>
        </p>
        <span slot="marquee-label">works with</span>
        <p
          slot="proof-strip"
          data-text="We run Preloop on Preloop."
          data-link-text="See recent pull requests"
          data-link-url="https://github.com/preloop/preloop/pulls"
        >
          We run Preloop on Preloop.
        </p>
        <span slot="diagram-carousel" data-enabled="false"></span>
        <p slot="extended-description">Extended.</p>
        <div
          slot="final-cta"
          data-title="Final title"
          data-primary="Start free"
          data-secondary="Book a Demo"
        ></div>
        <div
          slot="feature-0"
          data-title="Feature One"
          data-text="Does things."
          data-bullets='["First bullet","Second bullet"]'
          data-link-text="Watch the loop"
          data-link-url="https://example.com/loop"
        >
          <ul>
            <li>First bullet</li>
            <li>Second bullet</li>
          </ul>
        </div>
      </landing-view>
    `)) as LandingView;
    await tick();
    await el.updateComplete;
    const root = el.shadowRoot!;

    expect(root.querySelector('.hero-eyebrow')?.textContent).to.equal(
      'The open-source AI agent control plane'
    );
    expect(root.querySelector('.hero-demo-link a')?.textContent).to.equal(
      'watch Preloop in 100 seconds'
    );
    expect(root.querySelector('.hero-install-caption-link')).to.exist;
    expect(
      root.querySelector('.agent-marquee-label')?.textContent?.trim()
    ).to.equal('works with');
    expect(root.querySelector('.proof-strip a')?.textContent).to.equal(
      'See recent pull requests'
    );
    expect(root.querySelectorAll('.feature-bullets li').length).to.equal(2);
    expect(root.querySelector('.feature-link')?.textContent).to.equal(
      'Watch the loop'
    );
    expect(root.querySelector('#svg-carousel')).to.not.exist;
    expect(root.querySelector('.final-cta h2')?.textContent).to.equal(
      'Final title'
    );

    // The crawlable copies stay in the light DOM, hidden from view.
    for (const slot of [
      'hero-eyebrow',
      'hero-demo-link',
      'marquee-label',
      'proof-strip',
      'final-cta',
      'feature-0',
    ]) {
      const node = el.querySelector(`[slot="${slot}"]`) as HTMLElement;
      expect(node, slot).to.exist;
      expect(node.style.display, slot).to.equal('none');
    }
  });

  it('plays a single video (no playlist) from the hero knob', async () => {
    const el = await render({
      ...BASE,
      hero: {
        ...BASE.hero,
        image: '/img.png',
        image_alt: 'Product screenshot',
        video_playlist_url: 'https://www.youtube.com/watch?v=AK2OMIHdjow',
      },
    });
    (
      el.shadowRoot?.querySelector('.hero-video-play') as HTMLButtonElement
    ).click();
    await el.updateComplete;
    const frame = el.shadowRoot?.querySelector(
      'iframe.hero-video-frame'
    ) as HTMLIFrameElement;
    expect(frame.src).to.equal(
      'https://www.youtube-nocookie.com/embed/AK2OMIHdjow?autoplay=1'
    );
  });
});
