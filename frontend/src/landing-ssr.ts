import type {
  BrandConfig,
  BrandFeature,
  BrandInstallTab,
} from './brand-config';

/**
 * Light-DOM prerender for the optional landing knobs.
 *
 * The brand plugin prerenders the landing page for crawlers as named slots
 * that `<landing-view>` reads on first load. This module renders the slots
 * for the optional knobs (install-tab captions and links, the hero video
 * link, feature bullets and links, the marquee label, the proof strip, the
 * final CTA and the signup label) so every visible string is also in the
 * served HTML. A knob that is absent renders nothing, so a brand that sets
 * none of them gets exactly the markup it got before.
 */

function escapeHtml(value: string | number | null | undefined): string {
  if (value === null || value === undefined) return '';
  return String(value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

const escapeAttr = escapeHtml;

function link(text?: string, url?: string, className = ''): string {
  if (!text || !url) return '';
  const cls = className ? ` class="${className}"` : '';
  return `<a${cls} href="${escapeAttr(url)}">${escapeHtml(text)}</a>`;
}

/** Bullets and the optional link, rendered inside a feature slot. */
export function renderFeatureExtras(feature: BrandFeature): string {
  const bullets = (feature.bullets || []).filter(Boolean);
  const list = bullets.length
    ? `<ul class="feature-bullets">${bullets
        .map((b) => `<li>${escapeHtml(b)}</li>`)
        .join('')}</ul>`
    : '';
  return `${list}${link(feature.link_text, feature.link_url, 'feature-link')}`;
}

function installTabText(tab: BrandInstallTab): string {
  return `<li><span>${escapeHtml(tab.label)}</span> <code>${escapeHtml(
    tab.command
  )}</code>${tab.caption ? ` <span>${escapeHtml(tab.caption)}</span>` : ''}${
    tab.link_text && tab.link_url ? ` ${link(tab.link_text, tab.link_url)}` : ''
  }</li>`;
}

/** Slots for the optional landing knobs; empty string when none is set. */
export function generateLandingKnobSlots(config: BrandConfig): string {
  const landing = config.landing || ({} as BrandConfig['landing']);
  const hero = landing.hero || ({} as BrandConfig['landing']['hero']);
  const out: string[] = [];

  const tabs = (hero.install_tabs || []).filter(
    (tab) => tab && tab.label && tab.command
  );
  if (tabs.length) {
    out.push(
      `<ul slot="cta-install-tabs-text">${tabs.map(installTabText).join('')}</ul>`
    );
  }
  if (hero.video_link_text && hero.video_link_url) {
    out.push(
      `<a slot="hero-video-link" href="${escapeAttr(
        hero.video_link_url
      )}">${escapeHtml(hero.video_link_text)}</a>`
    );
  }
  if (landing.marquee_label) {
    out.push(
      `<span slot="marquee-label">${escapeHtml(landing.marquee_label)}</span>`
    );
  }
  if (landing.signup_label) {
    out.push(
      `<span slot="signup-label">${escapeHtml(landing.signup_label)}</span>`
    );
  }
  if (landing.diagram_carousel === false) {
    out.push('<span slot="diagram-carousel">false</span>');
  }
  if (landing.proof?.text) {
    const p = landing.proof;
    out.push(
      `<p slot="proof" data-text="${escapeAttr(p.text)}" data-link-text="${escapeAttr(
        p.link_text || ''
      )}" data-link-url="${escapeAttr(p.link_url || '')}">${escapeHtml(
        p.text
      )}${p.link_text && p.link_url ? ` ${link(p.link_text, p.link_url)}` : ''}</p>`
    );
  }
  const finalCta = landing.final_cta;
  if (finalCta && (finalCta.title || finalCta.primary || finalCta.secondary)) {
    out.push(
      `<div slot="final-cta" data-title="${escapeAttr(
        finalCta.title || ''
      )}" data-primary="${escapeAttr(
        finalCta.primary || ''
      )}" data-secondary="${escapeAttr(finalCta.secondary || '')}">${
        finalCta.title ? `<h2>${escapeHtml(finalCta.title)}</h2>` : ''
      }</div>`
    );
  }
  return out.join('\n    ');
}
