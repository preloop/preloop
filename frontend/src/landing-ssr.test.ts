import { expect } from '@open-wc/testing';
import type { BrandConfig } from './brand-config';
import { generateLandingKnobSlots, renderFeatureExtras } from './landing-ssr';

/**
 * Crawler contract for the optional landing knobs: every visible string a
 * knob adds is in the served light DOM, and a brand that sets no knob gets
 * no extra markup.
 */
function parse(markup: string): HTMLElement {
  const host = document.createElement('div');
  host.innerHTML = markup;
  return host;
}

const FULL = {
  landing: {
    hero: {
      title: 'Hero',
      lead: 'Lead',
      install_tabs: [
        {
          label: 'Install the CLI',
          command: 'curl -fsSL https://preloop.ai/install/cli | sh',
          caption: 'Finds the agents on this machine.',
          link_text: 'What does this script do?',
          link_url: 'https://docs.example.com/cli/#install',
        },
        {
          label: 'Windows',
          command: 'irm https://preloop.ai/install/cli.ps1 | iex',
          prompt: 'PS>',
        },
      ],
      video_link_text: 'watch Preloop in 100 seconds',
      video_link_url: 'https://www.youtube.com/watch?v=AK2OMIHdjow',
    },
    marquee_label: 'works with',
    signup_label: 'Start free',
    final_cta: { title: 'Move fast.', secondary: 'Book a Demo' },
    proof: {
      text: 'We run Preloop on Preloop.',
      link_text: 'See recent pull requests',
      link_url: 'https://example.com/pulls?q=is%3Apr',
    },
    diagram_carousel: false,
  },
} as unknown as BrandConfig;

describe('Landing knob prerender (light DOM)', () => {
  it('renders nothing for a brand that sets no knob', () => {
    expect(
      generateLandingKnobSlots({
        landing: { hero: { title: 'H', lead: 'L' } },
      } as unknown as BrandConfig)
    ).to.equal('');
    expect(
      renderFeatureExtras({
        title: 't',
        text: 'x',
        videoUrl: '',
        placeholderImg: '',
      })
    ).to.equal('');
  });

  it('carries every new string and link a crawler should read', () => {
    const host = parse(generateLandingKnobSlots(FULL));
    const visible = host.textContent || '';
    for (const s of [
      'Install the CLI',
      'irm https://preloop.ai/install/cli.ps1 | iex',
      'Finds the agents on this machine.',
      'What does this script do?',
      'watch Preloop in 100 seconds',
      'works with',
      'Start free',
      'Move fast.',
      'We run Preloop on Preloop.',
      'See recent pull requests',
    ]) {
      expect(visible, s).to.contain(s);
    }
    const hrefs = Array.from(host.querySelectorAll('a')).map((a) =>
      a.getAttribute('href')
    );
    expect(hrefs).to.include.members([
      'https://docs.example.com/cli/#install',
      'https://www.youtube.com/watch?v=AK2OMIHdjow',
      'https://example.com/pulls?q=is%3Apr',
    ]);
    expect(host.querySelector('[slot="diagram-carousel"]')?.textContent).to.equal(
      'false'
    );
  });

  it('renders feature bullets and the feature link as real elements', () => {
    const host = parse(
      renderFeatureExtras({
        title: 't',
        text: 'x',
        videoUrl: '',
        placeholderImg: '',
        bullets: ['One <b>', 'Two'],
        link_text: 'Watch the loop',
        link_url: 'https://www.youtube.com/watch?v=SsoNWnH__ZQ',
      })
    );
    const items = Array.from(host.querySelectorAll('.feature-bullets li')).map(
      (li) => li.textContent
    );
    expect(items).to.deep.equal(['One <b>', 'Two']);
    const a = host.querySelector('a.feature-link');
    expect(a?.textContent).to.equal('Watch the loop');
    expect(a?.getAttribute('href')).to.equal(
      'https://www.youtube.com/watch?v=SsoNWnH__ZQ'
    );
  });
});
