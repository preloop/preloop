import { InstallCopy } from '../../components/install-copy';
import { cliInstallCommand } from '../../utils/cli-install';
import { LitElement, html, css, unsafeCSS, type TemplateResult } from 'lit';
import { ifDefined } from 'lit/directives/if-defined.js';
import { landingImageSources } from '../../brand-landing-assets';
import { unsafeHTML } from 'lit/directives/unsafe-html.js';
import { getBrandConfig, type BrandFAQ } from '../../brand-config';
import { customElement, state, query } from 'lit/decorators.js';
import landingStyles from '../../styles/landing.css?inline';
import { reducedMotionStyles } from '../../styles/reduced-motion';
import './../../components/news-capsule';
import './../../components/ide-setup-tabs';
import './../../components/app-footer';
import { trackGoal } from '../../services/web-analytics';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/carousel/carousel.js';
// The screenshot lightbox. Without this import <sl-dialog> stays an unknown
// element inside the shadow root (the autoloader only watches the document),
// and the enlarged picture is appended under the footer instead of opening.
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/carousel-item/carousel-item.js';
import type SlCarousel from '@shoelace-style/shoelace/dist/components/carousel/carousel.js';
import type SlCarouselItem from '@shoelace-style/shoelace/dist/components/carousel-item/carousel-item.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';

interface FeatureSlide {
  title: string;
  text: string;
  videoUrl: string;
  placeholderImg: string;
  /** Optional short bullet list under the body text (brand knob). */
  bullets?: string[];
  /** Optional text link under the body text (brand knob). */
  link?: LandingLink | null;
}

/** A text link set from a brand knob. */
export interface LandingLink {
  text: string;
  url: string;
}

/** One tab of the hero install widget. */
interface HeroInstallTab {
  label: string;
  command: string;
  caption?: string;
  /** Shell prompt drawn before the command. Defaults to `$`. */
  prompt?: string;
  /** Optional link appended to the caption. */
  caption_link?: LandingLink | null;
}

/** Defaults for strings that used to be hardcoded in the landing page. */
export const LANDING_DEFAULTS = {
  marqueeLabel: 'secure any agent',
  finalCtaTitle: 'Move fast. Stay safe. Stay on budget.',
  finalCtaPrimary: 'Get Started for Free',
  finalCtaSecondary: 'Request a Demo',
  installPrompt: '$',
} as const;

/**
 * Normalise a `{text, url}` brand knob. Anything without both a text and a
 * URL is treated as absent, so a half-filled key renders nothing.
 */
export function toLandingLink(value: unknown): LandingLink | null {
  if (!value || typeof value !== 'object') return null;
  const v = value as { text?: unknown; url?: unknown };
  const text = typeof v.text === 'string' ? v.text.trim() : '';
  const url = typeof v.url === 'string' ? v.url.trim() : '';
  return text && url ? { text, url } : null;
}

/** Keep only non-empty strings from a brand list knob. */
function toStringList(value: unknown): string[] {
  return Array.isArray(value)
    ? value
        .filter((item) => typeof item === 'string')
        .map((item: string) => item.trim())
        .filter(Boolean)
    : [];
}

/** Normalise the hero `install_tabs` knob (from JSON or the SSR slot). */
function toInstallTabs(value: unknown): HeroInstallTab[] {
  if (!Array.isArray(value)) return [];
  return value
    .filter((tab) => Boolean(tab && tab.label && tab.command))
    .map((tab) => ({
      label: String(tab.label),
      command: String(tab.command),
      caption: typeof tab.caption === 'string' ? tab.caption : undefined,
      prompt:
        typeof tab.prompt === 'string' && tab.prompt.trim()
          ? tab.prompt.trim()
          : undefined,
      caption_link: toLandingLink(tab.caption_link),
    }));
}

/** Questions that share a topic, in the order the brand file lists them. */
export interface FaqGroup {
  title: string;
  faqs: BrandFAQ[];
}

/**
 * Group questions by their `group` knob, in order of first use.
 *
 * Questions without a topic go under "More". Returns an empty list when there
 * are fewer than two topics, and the FAQ then renders as one flat list.
 */
export function groupFaqs(faqs: BrandFAQ[]): FaqGroup[] {
  const groups = new Map<string, BrandFAQ[]>();
  for (const faq of faqs) {
    const title = faq.group?.trim() || 'More';
    groups.set(title, [...(groups.get(title) ?? []), faq]);
  }
  if (groups.size < 2) return [];
  return [...groups].map(([title, items]) => ({ title, faqs: items }));
}

/** Whether a link points off-site (opens in a new tab). */
function isExternal(url: string): boolean {
  return /^https?:\/\//.test(url);
}

/** Parsed target of the hero `video_playlist_url` brand knob. */
export interface HeroVideoTarget {
  videoId: string | null;
  listId: string | null;
}

/**
 * Parse the `hero.video_playlist_url` brand knob into a video/playlist pair.
 *
 * Accepted forms:
 * - `https://www.youtube.com/watch?v=ID&list=LIST` -> video + list
 * - `https://www.youtube.com/watch?v=ID` -> video only
 * - `https://www.youtube.com/playlist?list=LIST` -> list only
 * - `https://youtu.be/ID?list=LIST` -> video (+ optional list)
 * - `https://www.youtube.com/embed/ID?list=LIST` (and youtube-nocookie.com)
 *
 * Returns `null` for anything unparseable or non-YouTube, in which case the
 * hero behaves exactly as if the knob were absent.
 */
export function parseHeroVideoUrl(url: string): HeroVideoTarget | null {
  const trimmed = (url || '').trim();
  if (!trimmed) return null;

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }

  const host = parsed.hostname.toLowerCase();
  let videoId: string | null = null;
  let listId: string | null = parsed.searchParams.get('list');

  if (host === 'youtu.be' || host.endsWith('.youtu.be')) {
    videoId = parsed.pathname.split('/').filter(Boolean)[0] || null;
  } else if (
    host === 'youtube.com' ||
    host.endsWith('.youtube.com') ||
    host === 'youtube-nocookie.com' ||
    host.endsWith('.youtube-nocookie.com')
  ) {
    videoId = parsed.searchParams.get('v');
    if (!videoId && parsed.pathname.startsWith('/embed/')) {
      const segment = parsed.pathname.slice('/embed/'.length).split('/')[0];
      // `/embed/videoseries?list=...` is YouTube's list-only embed form.
      videoId = segment && segment !== 'videoseries' ? segment : null;
    }
  } else {
    return null;
  }

  // Defensive: only allow the characters YouTube ids actually use, so the
  // knob can never smuggle path/query syntax into the iframe URL.
  const idPattern = /^[A-Za-z0-9_-]+$/;
  if (videoId && !idPattern.test(videoId)) videoId = null;
  if (listId && !idPattern.test(listId)) listId = null;

  if (!videoId && !listId) return null;
  return { videoId, listId };
}

/**
 * Build the privacy-enhanced (youtube-nocookie.com) embed URL for a parsed
 * hero video target. `autoplay=1` is safe here: the iframe is only created
 * after an explicit user click on the play button.
 */
export function buildHeroVideoEmbedUrl(
  target: HeroVideoTarget | null
): string | null {
  if (!target) return null;
  const { videoId, listId } = target;
  if (videoId && listId) {
    return `https://www.youtube-nocookie.com/embed/${videoId}?list=${listId}&autoplay=1`;
  }
  if (videoId) {
    return `https://www.youtube-nocookie.com/embed/${videoId}?autoplay=1`;
  }
  if (listId) {
    return `https://www.youtube-nocookie.com/embed/videoseries?list=${listId}&autoplay=1`;
  }
  return null;
}

@customElement('landing-view')
export class LandingView extends LitElement {
  @query('.feature-carousel') private _carousel!: SlCarousel;
  @state() private _showVideo: boolean[] = [false, false, false];
  @state() private _activeSlideIndex = 0;
  /**
   * Bumped when a slide is shown so its SVG animation starts over. It goes in
   * the URL fragment, which the HTTP cache ignores: the SVG is fetched once
   * and replayed from cache, where a `?t=` timestamp re-downloaded it on
   * every slide change (landing-10).
   */
  @state() private _svgPlays: number[] = [0, 0, 0];
  @state() private _featureSlides: FeatureSlide[] = [];
  @state() private _faqs: BrandFAQ[] = [];
  @state() private _activeFaqGroup = 0;
  @state() private _legalDisclaimer = '';
  @state() private _heroTitle = '';
  @state() private _heroLead = '';
  @state() private _ctaPrimary = '';
  @state() private _ctaPrimaryUrl = '';
  @state() private _ctaSecondary = '';
  @state() private _ctaSecondaryUrl = '';
  @state() private _heroInstall = '';
  @state() private _heroInstallCaption = '';
  private readonly installCopy = new InstallCopy(this);
  @state() private _heroInstallTabs: HeroInstallTab[] = [];
  @state() private _heroEyebrow = '';
  @state() private _heroDemoLink: (LandingLink & { before: string }) | null =
    null;
  @state() private _marqueeLabel: string = LANDING_DEFAULTS.marqueeLabel;
  @state() private _proofStrip: {
    text: string;
    link: LandingLink | null;
  } | null = null;
  @state() private _diagramCarousel = true;
  @state() private _finalCta: {
    title: string;
    primary: string;
    secondary: string;
  } = {
    title: LANDING_DEFAULTS.finalCtaTitle,
    primary: LANDING_DEFAULTS.finalCtaPrimary,
    secondary: LANDING_DEFAULTS.finalCtaSecondary,
  };
  @state() private _heroInstallActiveTab = 0;
  @state() private _heroTrustTags: string[] = [];
  @state() private _heroImage = '';
  @state() private _heroImageAlt = '';
  @state() private _heroVideoUrl = '';
  @state() private _heroVideoActive = false;
  @state() private _getStartedTitle = '';
  @state() private _getStartedLinkText = '';
  @state() private _getStartedLinkUrl = '';
  @state() private _getStartedFeatures: Array<{
    icon: string;
    title: string;
    text: string;
  }> = [];
  @state() private _mcpSetupTitle = '';
  @state() private _cliSetup: Array<{ step: string; command: string }> = [];
  @state() private _extendedDescription = '';
  @state() private _featuresLayout: 'carousel' | 'grid' = 'grid';
  @state() private _productHunt: {
    enabled: boolean;
    post_id: string;
    theme: string;
  } | null = null;
  @state() private _featuredVideo: {
    enabled: boolean;
    title: string;
    youtube_url: string;
    youtube_embed: string;
  } | null = null;

  @state() private _lightboxImage: string | null = null;
  /** What the enlarged screenshot shows; names the dialog. */
  @state() private _lightboxTitle = '';
  /** The enlarged screenshot is shown at reading size and can be panned. */
  @state() private _lightboxZoomed = false;
  private _animTimer?: number;

  static styles = [
    reducedMotionStyles,
    css`
      ${unsafeCSS(landingStyles)}

      @keyframes marquee {
        0% {
          transform: translateX(0);
        }
        100% {
          transform: translateX(calc(-50% - 2rem));
        }
      }

      .agent-marquee-row {
        display: flex;
        align-items: center;
        gap: 2.5rem;
        max-width: 1200px;
        margin: 0 auto;
        padding: 0 1rem;
      }

      .agent-marquee-label {
        flex: 0 0 auto;
        font-size: 0.75rem;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.14em;
        color: rgb(161, 161, 170);
      }

      @media (max-width: 768px) {
        .agent-marquee-row {
          flex-direction: column;
          gap: 1rem;
          padding: 0;
        }
      }

      .agent-marquee-container {
        flex: 1;
        min-width: 0;
        overflow: hidden;
        white-space: nowrap;
        position: relative;
        width: 100%;
      }

      .agent-marquee-content {
        display: inline-flex;
        gap: 4rem;
        align-items: center;
        opacity: 0.8;
        width: max-content;
        animation: marquee 30s linear infinite;
      }

      .agent-marquee-track {
        display: inline-flex;
        gap: 4rem;
        align-items: center;
      }

      .agent-marquee-content:hover {
        animation-play-state: paused;
      }

      .agent-marquee-item {
        display: flex;
        align-items: center;
        gap: 0.75rem;
        font-weight: 500;
        font-size: 1.1rem;
        color: rgb(161, 161, 170);
      }

      .feature-stacked-block {
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        gap: 3rem;
        padding: 3rem 0;
        width: 100%;
        margin: 0 auto;
      }

      @media (min-width: 1100px) {
        .feature-stacked-block {
          flex-direction: row;
          gap: 6rem;
        }
        .feature-stacked-block.reverse {
          flex-direction: row-reverse;
        }
      }

      .feature-stacked-text {
        flex: 1;
        width: 100%;
        max-width: 500px;
        min-width: 300px;
      }

      .feature-stacked-image-wrapper {
        position: relative;
        display: block;
        flex: 1.5;
        width: 100%;
        flex-shrink: 0;
        cursor: zoom-in;
        border-radius: 12px;
        transition: transform 0.2s ease-out;
      }

      .feature-stacked-image-wrapper:hover {
        transform: scale(1.02);
      }

      .feature-stacked-image-wrapper:focus-visible {
        outline: 2px solid #30c9e8;
        outline-offset: 4px;
      }

      /* Says the screenshot opens larger. A console page drawn 660 px wide
         (358 px on a phone) cannot be read, and nothing showed that the
         full-size picture was one click away. Shown on hover and keyboard
         focus; always shown where there is no hover. */
      .feature-enlarge-hint {
        position: absolute;
        right: 12px;
        bottom: 12px;
        display: inline-flex;
        align-items: center;
        gap: 0.4rem;
        padding: 0.35rem 0.6rem;
        border-radius: 4px;
        background: rgb(22, 27, 36);
        border: 1px solid rgba(230, 237, 243, 0.18);
        color: #e6edf3;
        font-size: 0.8125rem;
        font-weight: 500;
        line-height: 1;
        opacity: 0;
        transition: opacity 0.15s ease-out;
        pointer-events: none;
      }

      .feature-stacked-image-wrapper:hover .feature-enlarge-hint,
      .feature-stacked-image-wrapper:focus-visible .feature-enlarge-hint {
        opacity: 1;
      }

      @media (hover: none) {
        .feature-stacked-image-wrapper:hover {
          transform: none;
        }
        .feature-enlarge-hint {
          opacity: 1;
        }
      }

      .feature-stacked-image {
        width: 100%;
        height: auto;
        box-shadow: 0 30px 60px rgba(0, 0, 0, 0.5);
        border-radius: 12px;
        border: 1px solid rgba(255, 255, 255, 0.1);
      }

      .svg-slideshow-container {
        position: relative;
        width: 100%;
        max-width: 1000px;
        aspect-ratio: 16/9;
        margin: 0 auto;
        overflow: hidden;
        border-radius: 24px;
        background-color: rgb(33, 38, 50);
      }

      .svg-slide {
        position: absolute;
        top: 0;
        left: 0;
        width: 100%;
        height: 100%;
        transition: opacity 0.8s ease-in-out;
      }

      /* The page behind is nearly hidden, so the hint under the picture is
         not read against the headline it happens to cover. */
      .lightbox-dialog {
        --sl-overlay-background-color: rgba(10, 12, 18, 0.94);
      }

      .lightbox-dialog::part(panel) {
        max-width: 90vw;
        max-height: 90vh;
        width: auto;
        background: transparent;
        box-shadow: none;
      }

      /* The dialog's name is also its visible title, above the picture. */
      .lightbox-dialog::part(title) {
        font-size: 1rem;
        font-weight: 500;
        color: #e6edf3;
      }

      .lightbox-dialog::part(body) {
        display: flex;
        flex-direction: column;
        align-items: center;
        gap: 0.75rem;
      }

      /* The picture scrolls inside this box once it is zoomed, so a phone
         can pan across a console page at a size where its text is legible. */
      .lightbox-scroll {
        max-width: 100%;
        max-height: 80vh;
        overflow: auto;
        border-radius: 12px;
        box-shadow: 0 0 50px rgba(0, 0, 0, 0.8);
        -webkit-overflow-scrolling: touch;
      }

      .lightbox-zoom {
        appearance: none;
        display: block;
        margin: 0;
        padding: 0;
        border: 0;
        background: none;
        cursor: zoom-in;
      }

      .lightbox-zoom[aria-pressed='true'] {
        cursor: zoom-out;
      }

      .lightbox-zoom:focus-visible {
        outline: 2px solid #30c9e8;
        outline-offset: -2px;
      }

      .lightbox-image {
        display: block;
        max-width: 100%;
        max-height: 80vh;
      }

      .lightbox-zoom[aria-pressed='true'] .lightbox-image {
        width: 160vw;
        max-width: none;
        max-height: none;
      }

      .lightbox-hint {
        margin: 0;
        text-align: center;
        font-size: 0.875rem;
        color: rgb(200, 205, 212);
      }

      @media (max-width: 768px) {
        .lightbox-dialog::part(panel) {
          max-width: 100vw;
        }
        .lightbox-dialog::part(body) {
          padding: 0.75rem;
        }
        .lightbox-zoom[aria-pressed='true'] .lightbox-image {
          width: 260vw;
        }
      }

      /* Hero video (click-to-load YouTube embed over the product screenshot).
         The poster keeps its own aspect ratio (the bundled shot is 3200x1900,
         taller than 16:9), so the console header and the canvas legend are
         not cropped. The poster stays in the flow while the video plays and
         the iframe covers it, so swapping never shifts layout; a 16:9 video
         is letterboxed by the player inside the slightly taller box. */
      .hero-visual--video {
        position: relative;
        overflow: hidden;
        border-radius: 14px;
      }

      .hero-visual--video img {
        width: 100%;
        height: auto;
        border-radius: 14px;
      }

      .hero-visual--video.is-playing {
        cursor: default;
      }

      .hero-visual--video.is-playing:hover {
        transform: none;
      }

      /* Deliberately NOT the product's sky primary: the button floats over a
         real console screenshot, and a sky fill reads as part of the depicted
         UI (it sat right above the gateway node in the shot). Dark translucent
         chrome reads as a video affordance instead. */
      .hero-video-play {
        position: absolute;
        top: 50%;
        left: 50%;
        transform: translate(-50%, -50%);
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 4.5rem;
        height: 3.25rem;
        padding: 0;
        background: rgba(15, 18, 26, 0.72);
        backdrop-filter: blur(4px);
        -webkit-backdrop-filter: blur(4px);
        color: #ffffff;
        border: 1px solid rgba(255, 255, 255, 0.28);
        border-radius: 4px;
        cursor: pointer;
        box-shadow: 0 12px 32px rgba(0, 0, 0, 0.45);
        transition: background-color 150ms ease-out;
      }

      .hero-video-play:hover {
        background: rgba(15, 18, 26, 0.88);
      }

      .hero-video-play:focus-visible {
        outline: 3px solid #30c9e8;
        outline-offset: 2px;
      }

      .hero-video-frame {
        position: absolute;
        inset: 0;
        width: 100%;
        height: 100%;
        border: 0;
        border-radius: 14px;
        background: #000;
        animation: hero-video-fade 200ms ease-out;
      }

      .hero-video-close {
        position: absolute;
        top: 0.5rem;
        right: 0.5rem;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 2rem;
        height: 2rem;
        padding: 0;
        background: rgba(13, 17, 23, 0.72);
        color: #e6edf3;
        border: 1px solid rgba(230, 237, 243, 0.25);
        border-radius: 4px;
        font-size: 1.1rem;
        line-height: 1;
        cursor: pointer;
      }

      .hero-video-close:hover {
        background: rgba(13, 17, 23, 0.9);
      }

      .hero-video-close:focus-visible {
        outline: 3px solid #30c9e8;
        outline-offset: 2px;
      }

      /* In the stacked (column-flex) hero the base .hero-visual rule's
         flex-basis of 0 becomes a zero HEIGHT basis, which would collapse
         the aspect-ratio box. Size the video variant from its width instead
         so the product poster/video always shows on mobile (D18). */
      @media (max-width: 1150px) {
        .hero-visual--video {
          flex: none;
          width: 100%;
        }
      }

      @keyframes hero-video-fade {
        from {
          opacity: 0;
        }
        to {
          opacity: 1;
        }
      }

      @media (prefers-reduced-motion: reduce) {
        .hero-video-frame {
          animation: none;
        }
        .hero-video-play {
          transition: none;
        }
      }
    `,
  ];

  async firstUpdated() {
    await this._loadContent();
  }

  connectedCallback() {
    super.connectedCallback();
    this._animTimer = window.setInterval(() => {
      const carousel = this.shadowRoot?.querySelector('#svg-carousel') as any;
      if (carousel && typeof carousel.next === 'function') {
        carousel.next();
      }
    }, 20000);
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    if (this._animTimer) {
      window.clearInterval(this._animTimer);
      this._animTimer = undefined;
    }
  }

  private _handleSignup(e: Event) {
    e.preventDefault();
    // Signup is card-free (T2 paywall move): every signup door leads to
    // /register. Pricing keeps checkout as the deliberate upgrade path.
    trackGoal('Signup Click', { location: 'landing' });
    window.location.href = '/register';
  }

  private _handleSecondaryCta() {
    // href navigation proceeds normally; this only records the goal.
    trackGoal('Demo Click', { location: 'landing' });
  }

  private async _loadContent() {
    try {
      // First try to load from slotted content (SSR)
      const children = Array.from(this.children);
      const hasSlottedContent = children.some((el) =>
        el.getAttribute('slot')?.startsWith('hero-')
      );

      if (hasSlottedContent) {
        // Load from slotted content (SSR case - first page load)
        this._loadSlottedContent(children);
      } else {
        // Load from JSON file (client-side navigation case)
        await this._loadFromJSON();
      }
    } catch (error) {
      console.error('[landing-view] Failed to load content:', error);
      // Fallback: try loading from JSON
      await this._loadFromJSON();
    }
  }

  private _loadSlottedContent(children: Element[]) {
    // Read hero content from light DOM slots
    const heroTitle = children.find(
      (el) => el.getAttribute('slot') === 'hero-title'
    ) as HTMLElement | undefined;
    const heroLead = children.find(
      (el) => el.getAttribute('slot') === 'hero-lead'
    ) as HTMLElement | undefined;
    const ctaPrimary = children.find(
      (el) => el.getAttribute('slot') === 'cta-primary'
    ) as HTMLElement | undefined;
    const ctaPrimaryUrl = children.find(
      (el) => el.getAttribute('slot') === 'cta-primary-url'
    ) as HTMLElement | undefined;
    const ctaSecondary = children.find(
      (el) => el.getAttribute('slot') === 'cta-secondary'
    ) as HTMLElement | undefined;
    const ctaSecondaryUrl = children.find(
      (el) => el.getAttribute('slot') === 'cta-secondary-url'
    ) as HTMLElement | undefined;

    if (heroTitle) this._heroTitle = heroTitle.innerHTML || '';
    if (heroLead) this._heroLead = heroLead.textContent || '';
    if (ctaPrimary) this._ctaPrimary = ctaPrimary.textContent || '';
    if (ctaPrimaryUrl)
      this._ctaPrimaryUrl = (ctaPrimaryUrl.textContent || '').trim();
    if (ctaSecondary) this._ctaSecondary = ctaSecondary.textContent || '';
    if (ctaSecondaryUrl)
      this._ctaSecondaryUrl = ctaSecondaryUrl.textContent || '';

    const ctaInstall = children.find(
      (el) => el.getAttribute('slot') === 'cta-install'
    ) as HTMLElement | undefined;
    if (ctaInstall) this._heroInstall = (ctaInstall.textContent || '').trim();

    const ctaInstallCaption = children.find(
      (el) => el.getAttribute('slot') === 'cta-install-caption'
    ) as HTMLElement | undefined;
    if (ctaInstallCaption)
      this._heroInstallCaption = (ctaInstallCaption.textContent || '').trim();

    const ctaInstallTabs = children.find(
      (el) => el.getAttribute('slot') === 'cta-install-tabs'
    ) as HTMLElement | undefined;
    if (ctaInstallTabs) {
      try {
        this._heroInstallTabs = toInstallTabs(
          JSON.parse(ctaInstallTabs.textContent || '[]')
        );
        if (this._heroInstallTabs.length > 0) {
          this._heroInstallActiveTab = 0;
          this._heroInstall = this._heroInstallTabs[0].command.trim();
          if (this._heroInstallTabs[0].caption) {
            this._heroInstallCaption = this._heroInstallTabs[0].caption.trim();
          }
        }
      } catch {
        // Malformed slot JSON - keep the single-command widget.
        this._heroInstallTabs = [];
      }
    }

    const ctaInstallTags = children.find(
      (el) => el.getAttribute('slot') === 'cta-install-tags'
    ) as HTMLElement | undefined;
    if (ctaInstallTags) {
      this._heroTrustTags = (ctaInstallTags.textContent || '')
        .split('|')
        .map((t) => t.trim())
        .filter(Boolean);
    }

    const heroImage = children.find(
      (el) => el.getAttribute('slot') === 'hero-image'
    ) as HTMLElement | undefined;
    if (heroImage) {
      this._heroImage = heroImage.getAttribute('data-src') || '';
      this._heroImageAlt = heroImage.getAttribute('data-alt') || '';
    }

    const heroVideo = children.find(
      (el) => el.getAttribute('slot') === 'hero-video'
    ) as HTMLElement | undefined;
    if (heroVideo) {
      this._heroVideoUrl = (heroVideo.getAttribute('data-url') || '').trim();
    }

    const bySlot = (name: string) =>
      children.find((el) => el.getAttribute('slot') === name) as
        HTMLElement | undefined;

    const heroEyebrow = bySlot('hero-eyebrow');
    if (heroEyebrow) this._heroEyebrow = (heroEyebrow.textContent || '').trim();

    const heroDemoLink = bySlot('hero-demo-link');
    if (heroDemoLink) {
      const link = toLandingLink({
        text: heroDemoLink.getAttribute('data-text'),
        url: heroDemoLink.getAttribute('data-url'),
      });
      this._heroDemoLink = link
        ? {
            ...link,
            before: (heroDemoLink.getAttribute('data-before') || '').trim(),
          }
        : null;
    }

    const marqueeLabel = bySlot('marquee-label');
    if (marqueeLabel?.textContent?.trim()) {
      this._marqueeLabel = marqueeLabel.textContent.trim();
    }

    const proofStrip = bySlot('proof-strip');
    if (proofStrip?.getAttribute('data-text')?.trim()) {
      this._proofStrip = {
        text: (proofStrip.getAttribute('data-text') || '').trim(),
        link: toLandingLink({
          text: proofStrip.getAttribute('data-link-text'),
          url: proofStrip.getAttribute('data-link-url'),
        }),
      };
    }

    if (bySlot('diagram-carousel')?.getAttribute('data-enabled') === 'false') {
      this._diagramCarousel = false;
    }

    const finalCta = bySlot('final-cta');
    if (finalCta) {
      this._finalCta = {
        title:
          finalCta.getAttribute('data-title')?.trim() ||
          LANDING_DEFAULTS.finalCtaTitle,
        primary:
          finalCta.getAttribute('data-primary')?.trim() ||
          LANDING_DEFAULTS.finalCtaPrimary,
        secondary:
          finalCta.getAttribute('data-secondary')?.trim() ||
          LANDING_DEFAULTS.finalCtaSecondary,
      };
    }

    // Read extended description from light DOM slot
    const extendedDescription = children.find(
      (el) => el.getAttribute('slot') === 'extended-description'
    ) as HTMLElement | undefined;
    if (extendedDescription)
      this._extendedDescription = extendedDescription.textContent || '';

    // Read features layout from light DOM slot
    const featuresLayout = children.find(
      (el) => el.getAttribute('slot') === 'features-layout'
    ) as HTMLElement | undefined;
    if (featuresLayout) {
      const layout = featuresLayout.textContent?.trim() as 'carousel' | 'grid';
      if (layout === 'carousel' || layout === 'grid') {
        this._featuresLayout = layout;
      }
    }

    // Read feature slides from light DOM slots
    const features: FeatureSlide[] = [];

    for (let i = 0; i < 10; i++) {
      const featureWrapper = children.find(
        (el) => el.getAttribute('slot') === `feature-${i}`
      ) as HTMLElement | undefined;

      if (featureWrapper) {
        const title = featureWrapper.getAttribute('data-title') || '';
        const text = featureWrapper.getAttribute('data-text') || '';
        const videoUrl = featureWrapper.getAttribute('data-video') || '';
        const placeholderImg = featureWrapper.getAttribute('data-img') || '';
        let bullets: string[] = [];
        try {
          bullets = toStringList(
            JSON.parse(featureWrapper.getAttribute('data-bullets') || '[]')
          );
        } catch {
          bullets = [];
        }
        const link = toLandingLink({
          text: featureWrapper.getAttribute('data-link-text'),
          url: featureWrapper.getAttribute('data-link-url'),
        });

        if (title && text) {
          features.push({
            title,
            text,
            videoUrl,
            placeholderImg,
            bullets,
            link,
          });
        }
      } else {
        break;
      }
    }

    if (features.length > 0) {
      this._featureSlides = features;
      this._showVideo = new Array(features.length).fill(false);
    }

    // Read FAQs from light DOM slots
    const faqs: BrandFAQ[] = [];
    for (let i = 0; i < 40; i++) {
      const faqWrapper = children.find(
        (el) => el.getAttribute('slot') === `faq-${i}`
      ) as HTMLElement | undefined;

      if (faqWrapper) {
        const q = faqWrapper.getAttribute('data-q') || '';
        const a = faqWrapper.getAttribute('data-a') || '';

        if (q && a) {
          const group = faqWrapper.getAttribute('data-group')?.trim();
          faqs.push(group ? { q, a, group } : { q, a });
        }
      } else {
        break;
      }
    }

    if (faqs.length > 0) {
      this._faqs = faqs;
    }

    const legalDisclaimerSlot = children.find(
      (el) => el.getAttribute('slot') === 'legal-disclaimer'
    );
    if (legalDisclaimerSlot?.textContent?.trim()) {
      this._legalDisclaimer = legalDisclaimerSlot.textContent.trim();
    }

    // Read get-started content from light DOM slots
    const getStartedTitle = children.find(
      (el) => el.getAttribute('slot') === 'get-started-title'
    ) as HTMLElement | undefined;
    const getStartedLinkText = children.find(
      (el) => el.getAttribute('slot') === 'get-started-link-text'
    ) as HTMLElement | undefined;
    const getStartedLinkUrl = children.find(
      (el) => el.getAttribute('slot') === 'get-started-link-url'
    ) as HTMLElement | undefined;

    if (getStartedTitle)
      this._getStartedTitle = getStartedTitle.textContent || '';
    if (getStartedLinkText)
      this._getStartedLinkText = getStartedLinkText.textContent || '';
    if (getStartedLinkUrl)
      this._getStartedLinkUrl = getStartedLinkUrl.textContent || '';

    // Read get-started features from light DOM slots
    const getStartedFeatures: Array<{
      icon: string;
      title: string;
      text: string;
    }> = [];
    for (let i = 0; i < 10; i++) {
      const featureWrapper = children.find(
        (el) => el.getAttribute('slot') === `get-started-feature-${i}`
      ) as HTMLElement | undefined;

      if (featureWrapper) {
        const icon = featureWrapper.getAttribute('data-icon') || '';
        const title = featureWrapper.getAttribute('data-title') || '';
        const text = featureWrapper.getAttribute('data-text') || '';

        if (icon && title && text) {
          getStartedFeatures.push({ icon, title, text });
        }
      } else {
        break;
      }
    }

    if (getStartedFeatures.length > 0) {
      this._getStartedFeatures = getStartedFeatures;
    }

    // Read MCP setup title
    const mcpSetupTitle = children.find(
      (el) => el.getAttribute('slot') === 'mcp-setup-title'
    ) as HTMLElement | undefined;
    if (mcpSetupTitle) this._mcpSetupTitle = mcpSetupTitle.textContent || '';

    // Read Product Hunt configuration from slot
    const productHuntSlot = children.find(
      (el) => el.getAttribute('slot') === 'product-hunt'
    ) as HTMLElement | undefined;
    if (productHuntSlot) {
      const enabled = productHuntSlot.getAttribute('data-enabled') === 'true';
      const postId = productHuntSlot.getAttribute('data-post-id') || '';
      const theme = productHuntSlot.getAttribute('data-theme') || 'light';
      this._productHunt = { enabled, post_id: postId, theme };
    }

    // Read Featured Video configuration from slot
    const featuredVideoSlot = children.find(
      (el) => el.getAttribute('slot') === 'featured-video'
    ) as HTMLElement | undefined;
    if (featuredVideoSlot) {
      const enabled = featuredVideoSlot.getAttribute('data-enabled') === 'true';
      const title = featuredVideoSlot.getAttribute('data-title') || '';
      const youtubeUrl =
        featuredVideoSlot.getAttribute('data-youtube-url') || '';
      const youtubeEmbed =
        featuredVideoSlot.getAttribute('data-youtube-embed') || '';
      this._featuredVideo = {
        enabled,
        title,
        youtube_url: youtubeUrl,
        youtube_embed: youtubeEmbed,
      };
    }

    // Read CLI setup configuration from slots
    const cliSetup: Array<{ step: string; command: string }> = [];
    for (let i = 0; i < 10; i++) {
      const stepWrapper = children.find(
        (el) => el.getAttribute('slot') === `cli-setup-${i}`
      ) as HTMLElement | undefined;

      if (stepWrapper) {
        const step = stepWrapper.getAttribute('data-step') || '';
        const command = stepWrapper.getAttribute('data-command') || '';

        if (step && command) {
          cliSetup.push({ step, command });
        }
      } else {
        break;
      }
    }

    if (cliSetup.length > 0) {
      this._cliSetup = cliSetup;
    }

    // Hide slotted elements (they stay in light DOM for SEO but are hidden)
    children.forEach((el) => {
      const slot = el.getAttribute('slot');
      if (
        slot &&
        (slot.startsWith('hero-') ||
          slot.startsWith('cta-') ||
          slot === 'extended-description' ||
          slot === 'features-layout' ||
          slot.startsWith('feature-') ||
          slot.startsWith('faq-') ||
          slot.startsWith('get-started-') ||
          slot === 'mcp-setup-title' ||
          slot === 'product-hunt' ||
          slot === 'featured-video' ||
          slot === 'marquee-label' ||
          slot === 'proof-strip' ||
          slot === 'diagram-carousel' ||
          slot === 'final-cta' ||
          slot.startsWith('cli-setup-'))
      ) {
        (el as HTMLElement).style.display = 'none';
      }
    });
  }

  private async _loadFromJSON() {
    const response = await fetch('/landing-content.json');
    if (!response.ok) {
      throw new Error(`Failed to load landing content: ${response.statusText}`);
    }

    const content = await response.json();

    // Load hero content with safe defaults
    const hero = content.hero || {};
    this._heroTitle = hero.title || '';
    this._heroLead = hero.lead || '';
    this._ctaPrimary = hero.cta_primary || '';
    this._ctaPrimaryUrl = (hero.cta_primary_url || '').trim();
    this._ctaSecondary = hero.cta_secondary || '';
    this._ctaSecondaryUrl = hero.cta_secondary_url || '';
    this._heroInstallTabs = toInstallTabs(hero.install_tabs);
    this._heroEyebrow = (hero.eyebrow || '').trim();
    const demoLink = toLandingLink(hero.demo_link);
    this._heroDemoLink = demoLink
      ? { ...demoLink, before: (hero.demo_link.before || '').trim() }
      : null;
    this._marqueeLabel =
      (content.marquee_label || '').trim() || LANDING_DEFAULTS.marqueeLabel;
    const proof = content.proof_strip;
    this._proofStrip =
      proof && typeof proof.text === 'string' && proof.text.trim()
        ? {
            text: proof.text.trim(),
            link: toLandingLink({ text: proof.link_text, url: proof.link_url }),
          }
        : null;
    this._diagramCarousel = content.diagram_carousel !== false;
    const finalCta = content.final_cta || {};
    this._finalCta = {
      title: (finalCta.title || '').trim() || LANDING_DEFAULTS.finalCtaTitle,
      primary:
        (finalCta.primary_label || '').trim() ||
        LANDING_DEFAULTS.finalCtaPrimary,
      secondary:
        (finalCta.secondary_label || '').trim() ||
        LANDING_DEFAULTS.finalCtaSecondary,
    };
    if (this._heroInstallTabs.length > 0) {
      this._heroInstallActiveTab = 0;
      this._heroInstall = this._heroInstallTabs[0].command.trim();
      this._heroInstallCaption = (
        this._heroInstallTabs[0].caption ||
        hero.install_caption ||
        ''
      ).trim();
    } else {
      this._heroInstall = (hero.install_command || '').trim();
      this._heroInstallCaption = (hero.install_caption || '').trim();
    }
    this._heroTrustTags = Array.isArray(hero.trust_tags)
      ? hero.trust_tags.filter(Boolean)
      : [];
    this._heroImage = hero.image || '';
    this._heroImageAlt = hero.image_alt || '';
    this._heroVideoUrl = (hero.video_playlist_url || '').trim();
    this._extendedDescription = content.extended_description || '';
    this._featuresLayout = content.features_layout || 'grid';

    // Load Product Hunt configuration
    if (content.product_hunt?.enabled) {
      this._productHunt = content.product_hunt;
    }

    // Load featured video configuration
    if (content.featured_video?.enabled) {
      this._featuredVideo = content.featured_video;
    }

    // Load features with safe defaults
    const features = content.features || [];
    this._featureSlides = features.map((f: any) => ({
      title: f.title || '',
      text: f.text || '',
      videoUrl: f.videoUrl || '',
      placeholderImg: f.placeholderImg || '',
      bullets: toStringList(f.bullets),
      link: toLandingLink(f.link),
    }));
    this._showVideo = new Array(this._featureSlides.length).fill(false);

    // Load FAQs with safe defaults
    this._faqs = content.faqs || [];
    this._legalDisclaimer = content.legal_disclaimer || '';

    // Load get-started content with safe defaults
    const getStarted = content.get_started || {};
    this._getStartedTitle = getStarted.title || '';
    this._getStartedLinkText = getStarted.link_text || '';
    this._getStartedLinkUrl = getStarted.link_url || '';
    this._getStartedFeatures = getStarted.features || [];
    this._mcpSetupTitle = getStarted.mcp_setup_title || '';
    this._cliSetup = getStarted.cli_setup || [];
  }

  private _playVideo(index: number) {
    const newShowVideo = [...this._showVideo];
    if (this._featureSlides[index].videoUrl) {
      newShowVideo[index] = true;
    }
    this._showVideo = newShowVideo;
  }

  private _handleSlideChange(
    e: CustomEvent<{ index: number; slide: SlCarouselItem }>
  ) {
    this._activeSlideIndex = e.detail.index;
  }

  private _handleSvgSlideChange(
    e: CustomEvent<{ index: number; slide: SlCarouselItem }>
  ) {
    const index = e.detail.index;
    const plays = [...this._svgPlays];
    plays[index] = (plays[index] || 0) + 1;
    this._svgPlays = plays;

    // Restart the 20s cycle so the freshly loaded SVG plays perfectly to completion
    if (this._animTimer) {
      window.clearInterval(this._animTimer);
    }
    this._animTimer = window.setInterval(() => {
      const carousel = this.shadowRoot?.querySelector('#svg-carousel') as any;
      if (carousel && typeof carousel.next === 'function') {
        carousel.next();
      }
    }, 20000);
  }

  private _getYouTubeEmbedUrl(url: string): string {
    // Convert YouTube URLs to embed format
    // Handles: youtube.com/watch?v=ID, youtu.be/ID, youtube.com/embed/ID
    const idPattern = /^[\w-]{6,20}$/;
    try {
      const urlObj = new URL(url);
      const host = urlObj.hostname.toLowerCase();
      let videoId = '';

      if (host === 'youtu.be' || host.endsWith('.youtu.be')) {
        videoId = urlObj.pathname.split('/').filter(Boolean)[0] || '';
      } else if (host === 'youtube.com' || host.endsWith('.youtube.com')) {
        if (urlObj.pathname.includes('/embed/')) {
          const segment = urlObj.pathname.slice('/embed/'.length).split('/')[0];
          if (segment && idPattern.test(segment)) {
            return `https://www.youtube-nocookie.com/embed/${encodeURIComponent(segment)}`;
          }
          return url;
        }
        videoId = urlObj.searchParams.get('v') || '';
      } else {
        return url;
      }

      if (videoId && idPattern.test(videoId)) {
        return `https://www.youtube-nocookie.com/embed/${encodeURIComponent(videoId)}`;
      }
    } catch (e) {
      console.error('Failed to parse YouTube URL:', url, e);
    }

    return url;
  }

  /**
   * Embed URL for the hero video knob, or null when the knob is absent or
   * unparseable (in which case the hero renders exactly as before).
   */
  private get _heroVideoEmbedUrl(): string | null {
    return buildHeroVideoEmbedUrl(parseHeroVideoUrl(this._heroVideoUrl));
  }

  private _playHeroVideo() {
    if (this._heroVideoActive || !this._heroVideoEmbedUrl) return;
    this._heroVideoActive = true;
    trackGoal('Hero Video Play', { location: 'landing' });
  }

  private _closeHeroVideo(e: Event) {
    // The poster container also plays on click; don't immediately reopen.
    e.stopPropagation();
    this._heroVideoActive = false;
  }

  /** Index an arrow, Home or End key moves to, or null for other keys. */
  private _tabIndexForKey(
    event: KeyboardEvent,
    current: number,
    count: number
  ): number | null {
    const next: Record<string, number> = {
      ArrowDown: (current + 1) % count,
      ArrowRight: (current + 1) % count,
      ArrowUp: (current - 1 + count) % count,
      ArrowLeft: (current - 1 + count) % count,
      Home: 0,
      End: count - 1,
    };
    if (!(event.key in next)) return null;
    event.preventDefault();
    return next[event.key];
  }

  private async _handleHeroInstallTabKeydown(
    event: KeyboardEvent
  ): Promise<void> {
    const next = this._tabIndexForKey(
      event,
      this._heroInstallActiveTab,
      this._heroInstallTabs.length
    );
    if (next === null) return;
    this._selectHeroInstallTab(next);
    await this.updateComplete;
    this.shadowRoot
      ?.querySelector<HTMLElement>(`#hero-install-tab-${next}`)
      ?.focus();
  }

  private _selectHeroInstallTab(index: number) {
    const tab = this._heroInstallTabs[index];
    if (!tab) return;
    this._heroInstallActiveTab = index;
    this._heroInstall = tab.command.trim();
    this._heroInstallCaption = (tab.caption || '').trim();
    this.installCopy.reset();
  }

  private _selectFaqGroup(index: number, topic: string): void {
    if (index === this._activeFaqGroup) return;
    this._activeFaqGroup = index;
    trackGoal('FAQ Topic', { topic });
  }

  /** Arrow keys, Home and End move between FAQ topics (WAI-ARIA tabs). */
  private async _handleFaqTabKeydown(
    event: KeyboardEvent,
    groups: FaqGroup[]
  ): Promise<void> {
    const next = this._tabIndexForKey(
      event,
      this._activeFaqGroup,
      groups.length
    );
    if (next === null) return;
    this._selectFaqGroup(next, groups[next].title);
    await this.updateComplete;
    this.shadowRoot?.querySelector<HTMLElement>(`#faq-tab-${next}`)?.focus();
  }

  private _renderFaqItems(faqs: BrandFAQ[]): TemplateResult[] {
    return faqs.map(
      (faq) => html`
        <details class="faq-item">
          <summary class="faq-question" @click=${this._handleFaqClick}>
            <span>${faq.q}</span>
            <sl-icon name="chevron-down"></sl-icon>
          </summary>
          <div class="faq-answer">
            <div class="faq-answer-content">${unsafeHTML(faq.a)}</div>
          </div>
        </details>
      `
    );
  }

  /** One list, or topic tabs beside the open topic's questions. */
  private _renderFaqs(): TemplateResult {
    const groups = groupFaqs(this._faqs);
    if (!groups.length) {
      return html`<div class="faq-list">
        ${this._renderFaqItems(this._faqs)}
      </div>`;
    }
    const active = Math.min(this._activeFaqGroup, groups.length - 1);
    return html`<div class="faq-groups">
      <div class="faq-tabs" role="tablist" aria-label="Question topics">
        ${groups.map(
          (group, index) =>
            html`<button
              type="button"
              role="tab"
              class="faq-tab"
              id="faq-tab-${index}"
              aria-controls="faq-panel-${index}"
              aria-selected=${index === active ? 'true' : 'false'}
              tabindex=${index === active ? 0 : -1}
              @click=${() => this._selectFaqGroup(index, group.title)}
              @keydown=${(event: KeyboardEvent) =>
                this._handleFaqTabKeydown(event, groups)}
            >
              ${group.title}
            </button>`
        )}
      </div>
      ${groups.map(
        (group, index) =>
          html`<div
            class="faq-list"
            role="tabpanel"
            id="faq-panel-${index}"
            aria-labelledby="faq-tab-${index}"
            ?hidden=${index !== active}
          >
            ${this._renderFaqItems(group.faqs)}
          </div>`
      )}
    </div>`;
  }

  private _handleFaqClick(e: Event) {
    e.preventDefault();
    const summary = e.currentTarget as HTMLElement;
    const details = summary.parentElement as HTMLDetailsElement;
    const answer = summary.nextElementSibling as HTMLElement | null;

    if (!answer) return;

    // `open` stays set until the closing animation ends, so a second click
    // during it has to reopen the answer instead of closing it again.
    if (details.open && !('closing' in details.dataset)) {
      details.dataset.closing = '';
      answer.style.height = `${answer.scrollHeight}px`;
      requestAnimationFrame(() => {
        if ('closing' in details.dataset) answer.style.height = '0px';
      });
      answer.addEventListener(
        'transitionend',
        () => {
          if (!('closing' in details.dataset)) return;
          delete details.dataset.closing;
          details.removeAttribute('open');
        },
        { once: true }
      );
    } else {
      delete details.dataset.closing;
      details.setAttribute('open', '');
      answer.style.height = `${answer.scrollHeight}px`;
      answer.addEventListener(
        'transitionend',
        () => {
          if (details.open && !('closing' in details.dataset)) {
            answer.style.height = 'auto';
          }
        },
        { once: true }
      );
    }
  }

  private _openScreenshot(
    event: MouseEvent,
    original: string,
    title = ''
  ): void {
    if (
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    )
      return;
    event.preventDefault();
    this._lightboxZoomed = false;
    this._lightboxTitle = title;
    this._lightboxImage = original;
  }

  private _renderScreenshot(
    original: string,
    alt: string,
    sizes: string,
    className = '',
    lazy = false
  ): TemplateResult {
    const image = landingImageSources(original);
    return html`<img
      src=${image.src}
      srcset=${ifDefined(image.srcset)}
      sizes=${ifDefined(image.srcset ? sizes : undefined)}
      width=${ifDefined(image.width)}
      height=${ifDefined(image.height)}
      alt=${alt}
      class=${className}
      loading=${lazy ? 'lazy' : 'eager'}
      decoding="async"
    />`;
  }

  /** The "What does this script do?" link of the active install tab. */
  private _renderCaptionLink(): TemplateResult | string {
    const link =
      this._heroInstallTabs[this._heroInstallActiveTab]?.caption_link;
    if (!link) return '';
    return html`<a
      class="hero-install-caption-link"
      href=${link.url}
      target=${ifDefined(isExternal(link.url) ? '_blank' : undefined)}
      rel=${ifDefined(isExternal(link.url) ? 'noopener noreferrer' : undefined)}
      >${link.text}</a
    >`;
  }

  /** Optional bullets and text link under a feature block's body. */
  private _renderFeatureExtras(slide: FeatureSlide): TemplateResult {
    return html`${
      slide.bullets && slide.bullets.length
        ? html`<ul class="feature-bullets">
            ${slide.bullets.map((bullet) => html`<li>${bullet}</li>`)}
          </ul>`
        : ''
    }${
      slide.link
        ? html`<a
            class="feature-link"
            href=${slide.link.url}
            target=${ifDefined(isExternal(slide.link.url) ? '_blank' : undefined)}
            rel=${ifDefined(
              isExternal(slide.link.url) ? 'noopener noreferrer' : undefined
            )}
            >${slide.link.text}</a
          >`
        : ''
    }`;
  }

  private _renderHeroVisual() {
    return this._heroVideoEmbedUrl
      ? html`<div
          class="hero-visual hero-visual--video ${
            this._heroVideoActive ? 'is-playing' : ''
          }"
          @click=${this._playHeroVideo}
        >
          ${this._renderScreenshot(
            this._heroImage,
            this._heroImageAlt,
            '(max-width: 1150px) calc(100vw - 32px), (max-width: 1232px) calc(100vw - 600px), 632px'
          )}
          ${
            this._heroVideoActive
              ? html`
                  <iframe
                    class="hero-video-frame"
                    src=${this._heroVideoEmbedUrl}
                    title="${getBrandConfig().name || 'Preloop'} product tour video"
                    allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share"
                    referrerpolicy="strict-origin-when-cross-origin"
                    allowfullscreen
                  ></iframe>
                  <button
                    type="button"
                    class="hero-video-close"
                    aria-label="Close the video and show the product screenshot"
                    @click=${this._closeHeroVideo}
                  >
                    &times;
                  </button>
                `
              : html`
                  <button
                    type="button"
                    class="hero-video-play"
                    aria-label="Play the Preloop product tour video"
                  >
                    <svg
                      xmlns="http://www.w3.org/2000/svg"
                      width="22"
                      height="22"
                      fill="currentColor"
                      viewBox="0 0 16 16"
                      aria-hidden="true"
                    >
                      <path
                        d="M4.5 2.7a.7.7 0 0 1 1.05-.61l8.1 4.68a.7.7 0 0 1 0 1.21l-8.1 4.68a.7.7 0 0 1-1.05-.6V2.7z"
                      />
                    </svg>
                  </button>
                `
          }
        </div>`
      : html`<a
          class="hero-visual"
          href=${this._heroImage}
          title="Click to enlarge"
          @click=${(event: MouseEvent) => this._openScreenshot(event, this._heroImage)}
        >
          ${this._renderScreenshot(
            this._heroImage,
            this._heroImageAlt,
            '(max-width: 1150px) calc(100vw - 32px), (max-width: 1232px) calc(100vw - 600px), 632px'
          )}
        </a>`;
  }

  private _renderUseCases() {
    const cases = getBrandConfig().use_cases?.filter(
      ({ href }) => href !== '/use-cases'
    );
    if (!cases?.length) return '';
    return html`
      <section class="use-cases section-container" aria-label="Use cases">
        <div class="case-heading">
          <h2>What would you let an agent do?</h2>
          <a href="/use-cases">All use cases →</a>
        </div>
        <div class="case-grid">
          ${cases.map(
            ({ label, title, href, preview }) => html`
              <a href=${href}>
                <span>${label} <span aria-hidden="true">↗</span></span>
                ${title}
                ${
                  preview
                    ? html`<img
                        src=${preview}
                        alt=""
                        width="640"
                        height="360"
                        loading="lazy"
                        decoding="async"
                      />`
                    : ''
                }
              </a>
            `
          )}
        </div>
      </section>
    `;
  }

  private _renderHeroDemo() {
    if (!this._heroInstall || !this._ctaSecondary) return '';
    return html`<div class="section-container hero-secondary-cta">
      <span class="hero-secondary-text">Want a guided tour first?</span>
      <sl-button
        variant="default"
        size="large"
        href=${this._ctaSecondaryUrl}
        target=${this._ctaSecondaryUrl.startsWith('http') ? '_blank' : '_self'}
        @click=${this._handleSecondaryCta}
        data-track="cta_demo_hero"
        >${this._ctaSecondary}</sl-button
      >
      ${
        this._heroDemoLink
          ? html`<span class="hero-demo-link"
              >${
                this._heroDemoLink.before
                  ? html`${this._heroDemoLink.before} `
                  : ''
              }<a
                href=${this._heroDemoLink.url}
                target=${ifDefined(
                  isExternal(this._heroDemoLink.url) ? '_blank' : undefined
                )}
                rel=${ifDefined(
                  isExternal(this._heroDemoLink.url)
                    ? 'noopener noreferrer'
                    : undefined
                )}
                @click=${() =>
                  trackGoal('Hero Video Link', {
                    location: 'landing',
                  })}
                >${this._heroDemoLink.text}</a
              ></span
            >`
          : ''
      }
    </div>`;
  }

  render() {
    return html`
      <app-header></app-header>
      <main>
        <section class="hero main-section">
          <!-- <news-capsule></news-capsule> -->
          <div
            class="section-container hero-inner ${
              this._heroImage ? 'has-visual' : ''
            }"
          >
            <div class="hero-column">
              ${
                this._productHunt?.enabled
                  ? html`
                      <div class="product-hunt-badge">
                        <a
                          href="https://www.producthunt.com/products/preloop?embed=true&amp;utm_source=badge-featured&amp;utm_medium=badge&amp;utm_campaign=badge-preloop"
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          <img
                            alt="Preloop - The MCP Governance Layer | Product Hunt"
                            width="250"
                            height="54"
                            src="https://api.producthunt.com/widgets/embed-image/v1/featured.svg?post_id=${
                              this._productHunt.post_id
                            }&amp;theme=${this._productHunt.theme}"
                          />
                        </a>
                      </div>
                    `
                  : ''
              }
              ${
                this._heroEyebrow
                  ? html`<p class="hero-eyebrow">${this._heroEyebrow}</p>`
                  : ''
              }
              <div class="hero-content">
                <h1 class="fw-bold">${unsafeHTML(this._heroTitle)}</h1>
                <p class="lead">${this._heroLead}</p>

                ${
                  !this._heroInstall
                    ? html`<div class="hero-buttons">
                        ${
                          this._ctaPrimaryUrl
                            ? html`<sl-button
                                variant="primary"
                                size="large"
                                href=${this._ctaPrimaryUrl}
                                target=${
                                  this._ctaPrimaryUrl.startsWith('http')
                                    ? '_blank'
                                    : '_self'
                                }
                                data-track="cta_get_started_hero"
                                >${this._ctaPrimary}</sl-button
                              >`
                            : html`<sl-button
                                variant="primary"
                                size="large"
                                @click=${this._handleSignup}
                                data-track="cta_get_started_hero"
                                >${this._ctaPrimary}</sl-button
                              >`
                        }
                        ${
                          this._ctaSecondary
                            ? html`<sl-button
                                variant="text"
                                size="large"
                                href=${this._ctaSecondaryUrl}
                                target=${
                                  this._ctaSecondaryUrl.startsWith('http')
                                    ? '_blank'
                                    : '_self'
                                }
                                @click=${this._handleSecondaryCta}
                                data-track="cta_demo_hero"
                                >${this._ctaSecondary}</sl-button
                              >`
                            : ''
                        }
                      </div>`
                    : ''
                }
                ${
                  this._heroInstall
                    ? html`
                        <div
                          class="hero-install"
                          role="group"
                          aria-label="Install Preloop"
                        >
                          ${
                            this._heroInstallTabs.length > 1
                              ? html`<div
                                  class="hero-install-tabs"
                                  role="tablist"
                                  aria-label="Choose what to install"
                                >
                                  ${this._heroInstallTabs.map(
                                    (tab, index) => html`
                                      <button
                                        type="button"
                                        class="hero-install-tab ${
                                          index === this._heroInstallActiveTab
                                            ? 'active'
                                            : ''
                                        }"
                                        role="tab"
                                        id="hero-install-tab-${index}"
                                        aria-controls="hero-install-panel"
                                        aria-selected="${
                                          index === this._heroInstallActiveTab
                                        }"
                                        tabindex=${
                                          index === this._heroInstallActiveTab
                                            ? 0
                                            : -1
                                        }
                                        @keydown=${
                                          this._handleHeroInstallTabKeydown
                                        }
                                        @click=${() =>
                                          this._selectHeroInstallTab(index)}
                                      >
                                        ${tab.label}
                                      </button>
                                    `
                                  )}
                                </div>`
                              : html`<span class="hero-install-label"
                                  >Install the CLI</span
                                >`
                          }
                          <div
                            class="hero-install-row"
                            id="hero-install-panel"
                            role=${ifDefined(
                              this._heroInstallTabs.length > 1
                                ? 'tabpanel'
                                : undefined
                            )}
                            aria-labelledby=${ifDefined(
                              this._heroInstallTabs.length > 1
                                ? `hero-install-tab-${this._heroInstallActiveTab}`
                                : undefined
                            )}
                          >
                            <span class="hero-install-prompt" aria-hidden="true"
                              >${
                                this._heroInstallTabs[
                                  this._heroInstallActiveTab
                                ]?.prompt || LANDING_DEFAULTS.installPrompt
                              }</span
                            >
                            <code class="hero-install-cmd"
                              >${this._heroInstall}</code
                            >
                            ${this.installCopy.render(
                              this._heroInstall,
                              this._heroInstallTabs[this._heroInstallActiveTab]
                                ?.label ?? 'default'
                            )}
                          </div>
                          ${
                            this._heroInstallCaption ||
                            this._heroInstallTabs[this._heroInstallActiveTab]
                              ?.caption_link
                              ? html`<p class="hero-install-caption">
                                  ${this._heroInstallCaption}
                                  ${this._renderCaptionLink()}
                                </p>`
                              : ''
                          }
                        </div>
                      `
                    : ''
                }
                ${
                  this._heroTrustTags.length
                    ? html`<ul class="hero-trust-tags">
                        ${this._heroTrustTags.map(
                          (tag) => html`<li class="hero-trust-tag">${tag}</li>`
                        )}
                      </ul>`
                    : ''
                }
              </div>
            </div>
            ${
              this._heroImage
                ? html`<div class="hero-media-column">
                    ${this._renderHeroVisual()} ${this._renderHeroDemo()}
                  </div>`
                : ''
            }
          </div>
          ${!this._heroImage ? this._renderHeroDemo() : ''}
        </section>

        <section
          class="supported-agents-section"
          style="padding-top: 2rem; padding-bottom: 2rem;"
        >
          <div class="agent-marquee-row">
            <div class="agent-marquee-label">${this._marqueeLabel}</div>
            <div class="test-marquee agent-marquee-container">
              <div class="agent-marquee-content">
                <!-- Track 1 -->
                <div class="agent-marquee-track">
                  <div class="agent-marquee-item">
                    <img
                      src="/images/logos/openclaw.svg"
                      alt="OpenClaw"
                      style="height: 24px;"
                    />
                    OpenClaw
                  </div>
                  <div class="agent-marquee-item">
                    <img
                      src="/images/logos/opencode.svg"
                      alt="OpenCode"
                      style="height: 24px;"
                    />
                    OpenCode
                  </div>
                  <div class="agent-marquee-item">
                    <img
                      src="/images/logos/claude.svg"
                      alt="Claude Code"
                      style="height: 24px;"
                    />
                    Claude Code
                  </div>
                  <div class="agent-marquee-item">
                    <img
                      src="/images/logos/codex.svg"
                      alt="Codex CLI"
                      style="height: 24px; filter: invert(1);"
                    />
                    Codex CLI
                  </div>
                  <div class="agent-marquee-item">
                    <img
                      src="/images/logos/gemini-cli.svg"
                      alt="Gemini CLI"
                      style="height: 24px;"
                    />
                    Gemini CLI
                  </div>
                  <div class="agent-marquee-item">
                    <img
                      src="/images/logos/hermes.svg"
                      alt="Hermes"
                      style="height: 24px; filter: invert(1);"
                    />
                    Hermes
                  </div>
                  <div class="agent-marquee-item">
                    <img
                      src="/images/logos/cursor.svg"
                      alt="Cursor"
                      style="height: 24px;"
                    />
                    Cursor
                  </div>
                  <div class="agent-marquee-item">
                    <sl-icon name="robot" aria-hidden="true"></sl-icon>
                    Devin
                  </div>
                  <div class="agent-marquee-item">
                    <img
                      src="/images/logos/vscode.svg"
                      alt="VSCode"
                      style="height: 24px;"
                    />
                    VSCode
                  </div>
                </div>

                <!-- Track 2 -->
                <div class="agent-marquee-track" aria-hidden="true">
                  <div class="agent-marquee-item">
                    <img
                      src="/images/logos/openclaw.svg"
                      alt="OpenClaw"
                      style="height: 24px;"
                    />
                    OpenClaw
                  </div>
                  <div class="agent-marquee-item">
                    <img
                      src="/images/logos/opencode.svg"
                      alt="OpenCode"
                      style="height: 24px;"
                    />
                    OpenCode
                  </div>
                  <div class="agent-marquee-item">
                    <img
                      src="/images/logos/claude.svg"
                      alt="Claude Code"
                      style="height: 24px;"
                    />
                    Claude Code
                  </div>
                  <div class="agent-marquee-item">
                    <img
                      src="/images/logos/codex.svg"
                      alt="Codex CLI"
                      style="height: 24px; filter: invert(1);"
                    />
                    Codex CLI
                  </div>
                  <div class="agent-marquee-item">
                    <img
                      src="/images/logos/gemini-cli.svg"
                      alt="Gemini CLI"
                      style="height: 24px;"
                    />
                    Gemini CLI
                  </div>
                  <div class="agent-marquee-item">
                    <img
                      src="/images/logos/hermes.svg"
                      alt="Hermes"
                      style="height: 24px; filter: invert(1);"
                    />
                    Hermes
                  </div>
                  <div class="agent-marquee-item">
                    <img
                      src="/images/logos/cursor.svg"
                      alt="Cursor"
                      style="height: 24px;"
                    />
                    Cursor
                  </div>
                  <div class="agent-marquee-item">
                    <sl-icon name="robot" aria-hidden="true"></sl-icon>
                    Devin
                  </div>
                  <div class="agent-marquee-item">
                    <img
                      src="/images/logos/vscode.svg"
                      alt="VSCode"
                      style="height: 24px;"
                    />
                    VSCode
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>
        ${this._renderUseCases()}
        ${
          this._featuredVideo?.enabled
            ? html`
                <section class="featured-video-section main-section">
                  <div class="section-container text-center">
                    ${
                      this._featuredVideo.title
                        ? html`<h2>${this._featuredVideo.title}</h2>`
                        : ''
                    }
                    <div class="featured-video-wrapper">
                      <iframe
                        width="560"
                        height="315"
                        src="${this._featuredVideo.youtube_embed}"
                        title="YouTube video player"
                        frameborder="0"
                        allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share"
                        referrerpolicy="strict-origin-when-cross-origin"
                        allowfullscreen
                      ></iframe>
                    </div>
                  </div>
                </section>
              `
            : ''
        }
        ${
          this._featureSlides.length > 0 && this._featuresLayout === 'carousel'
            ? html`
                <section class="feature-section main-section" id="features">
                  <div class="section-container text-center">
                    <sl-carousel
                      class="feature-carousel"
                      loop
                      effect="fade"
                      @sl-slide-change=${this._handleSlideChange}
                    >
                      ${this._featureSlides.map(
                        (slide, index) => html`
                          <sl-carousel-item>
                            <div class="feature-grid-2-col">
                              <div class="feature-text-content">
                                <h2>${slide.title}</h2>
                                <p>${slide.text}</p>
                                ${this._renderFeatureExtras(slide)}
                                ${
                                  !this._showVideo[index] && slide.videoUrl
                                    ? html`
                                        <sl-button
                                          variant="primary"
                                          class="watch-video-btn"
                                          @click=${() => this._playVideo(index)}
                                        >
                                          <sl-icon
                                            name="play-circle"
                                            slot="prefix"
                                          ></sl-icon>
                                          Watch Video
                                        </sl-button>
                                      `
                                    : ''
                                }
                                <div class="carousel-navigation">
                                  <sl-button
                                    variant="text"
                                    class="carousel-nav carousel-nav--prev"
                                    @click=${() => this._carousel.previous()}
                                  >
                                    <sl-icon name="chevron-left"></sl-icon>
                                  </sl-button>
                                  <span class="slide-indicator">
                                    ${this._activeSlideIndex + 1} /
                                    ${this._featureSlides.length}
                                  </span>
                                  <sl-button
                                    variant="text"
                                    class="carousel-nav carousel-nav--next"
                                    @click=${() => this._carousel.next()}
                                  >
                                    <sl-icon name="chevron-right"></sl-icon>
                                  </sl-button>
                                </div>
                              </div>

                              <div class="feature-video-content">
                                ${
                                  this._showVideo[index] && slide.videoUrl
                                    ? html`
                                        <div class="video-wrapper">
                                          <iframe
                                            width="560"
                                            height="315"
                                            src=${`${this._getYouTubeEmbedUrl(slide.videoUrl)}?autoplay=1`}
                                            title="YouTube video player"
                                            frameborder="0"
                                            allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share"
                                            allowfullscreen
                                          ></iframe>
                                        </div>
                                      `
                                    : html`
                                        <a
                                          class="image-placeholder"
                                          href=${ifDefined(slide.videoUrl || slide.placeholderImg || undefined)}
                                          @click=${(event: MouseEvent) => {
                                            if (
                                              event.button !== 0 ||
                                              event.metaKey ||
                                              event.ctrlKey ||
                                              event.shiftKey ||
                                              event.altKey
                                            )
                                              return;
                                            if (slide.videoUrl) {
                                              event.preventDefault();
                                              this._playVideo(index);
                                            } else if (slide.placeholderImg) {
                                              this._openScreenshot(
                                                event,
                                                slide.placeholderImg,
                                                slide.title
                                              );
                                            }
                                          }}
                                        >
                                          ${
                                            slide.placeholderImg
                                              ? html`
                                                  ${this._renderScreenshot(
                                                    slide.placeholderImg,
                                                    slide.title,
                                                    '(max-width: 768px) calc(100vw - 32px), (max-width: 1232px) calc(66.67vw - 53px), 768px',
                                                    '',
                                                    true
                                                  )}
                                                  ${
                                                    slide.videoUrl
                                                      ? html`<div
                                                          class="play-button"
                                                        ></div>`
                                                      : ''
                                                  }
                                                `
                                              : ''
                                          }
                                        </a>
                                      `
                                }
                              </div>
                            </div>
                          </sl-carousel-item>
                        `
                      )}
                    </sl-carousel>
                  </div>
                </section>
              `
            : this._featureSlides.length > 0
              ? html`
                  <section
                    class="feature-section main-section"
                    style="padding-top: 2rem;"
                  >
                    <div class="section-container">
                      ${this._featureSlides.map(
                        (slide, index) => html`
                          <div
                            class="feature-stacked-block ${
                              index % 2 !== 0 ? 'reverse' : ''
                            }"
                          >
                            <div class="feature-stacked-text">
                              <h2 class="feature-stacked-title">
                                ${slide.title}
                              </h2>
                              <p
                                style="font-size: 1.15rem; color: rgb(161, 161, 170); line-height: 1.7;"
                              >
                                ${slide.text}
                              </p>
                              ${this._renderFeatureExtras(slide)}
                              ${
                                !this._showVideo[index] && slide.videoUrl
                                  ? html`
                                      <a
                                        href="#"
                                        class="watch-video-link mt-3 d-inline-block"
                                        @click=${(event: Event) => {
                                          // No javascript: URL: the CSP
                                          // blocks it (#2280).
                                          event.preventDefault();
                                          this._playVideo(index);
                                        }}
                                        style="margin-top: 2rem; font-size: 1.1rem; color: var(--sl-color-primary-400); text-decoration: none; font-weight: 500;"
                                      >
                                        <sl-icon
                                          name="play-circle"
                                          style="vertical-align: text-bottom; margin-right: 0.5rem;"
                                        ></sl-icon>
                                        Watch Video
                                      </a>
                                    `
                                  : ''
                              }
                            </div>

                            ${
                              slide.placeholderImg
                                ? html`
                                    <a
                                      class="feature-stacked-image-wrapper"
                                      href=${slide.placeholderImg}
                                      title="Click to enlarge"
                                      aria-label=${`Enlarge the screenshot: ${slide.title}`}
                                      @click=${(event: MouseEvent) => this._openScreenshot(event, slide.placeholderImg, slide.title)}
                                    >
                                      ${this._renderScreenshot(
                                        slide.placeholderImg,
                                        `${slide.title} preview`,
                                        '(max-width: 1099px) calc(100vw - 32px), (max-width: 1232px) calc(60vw - 77px), 662px',
                                        'feature-stacked-image',
                                        true
                                      )}
                                      <span
                                        class="feature-enlarge-hint"
                                        aria-hidden="true"
                                        ><sl-icon
                                          name="arrows-angle-expand"
                                        ></sl-icon
                                        >Enlarge</span
                                      >
                                    </a>
                                  `
                                : html`<div style="flex: 1.5;"></div>`
                            }
                          </div>
                        `
                      )}
                    </div>
                  </section>
                `
              : ''
        }
        ${
          this._proofStrip
            ? html`<section class="proof-strip main-section">
                <div class="section-container">
                  <p class="proof-strip-text">
                    ${this._proofStrip.text}
                    ${
                      this._proofStrip.link
                        ? html`<a
                            class="proof-strip-link"
                            href=${this._proofStrip.link.url}
                            target=${ifDefined(
                              isExternal(this._proofStrip.link.url)
                                ? '_blank'
                                : undefined
                            )}
                            rel=${ifDefined(
                              isExternal(this._proofStrip.link.url)
                                ? 'noopener noreferrer'
                                : undefined
                            )}
                            @click=${() =>
                              trackGoal('Proof Link Click', {
                                location: 'landing',
                              })}
                            >${this._proofStrip.link.text}</a
                          >`
                        : ''
                    }
                  </p>
                </div>
              </section>`
            : ''
        }
        ${
          this._extendedDescription &&
          this._diagramCarousel &&
          getBrandConfig().edition === 'saas'
            ? html`
                <section
                  class="extended-description-section main-section"
                  style="padding-top: 3rem; padding-bottom: 3rem;"
                >
                  <div class="section-container">
                    <sl-carousel
                      id="svg-carousel"
                      pagination
                      @sl-slide-change=${this._handleSvgSlideChange}
                      style="--aspect-ratio: 16/9; margin: 0 auto; border-radius: 24px; background-color: rgb(33, 38, 50); overflow: hidden;"
                    >
                      ${[
                        {
                          src: '/assets/direct.svg',
                          alt: 'Direct AI Integration',
                        },
                        {
                          src: '/assets/mcp-firewall2.svg',
                          alt: 'MCP Firewall Animation',
                        },
                        { src: '/assets/gateway.svg', alt: 'AI Agent Gateway' },
                      ].map(
                        (item, index) => html`
                          <sl-carousel-item>
                            <img
                              src="${item.src}#play-${this._svgPlays[index]}"
                              alt="${item.alt}"
                              style="width: 100%; height: 100%; object-fit: contain;"
                            />
                          </sl-carousel-item>
                        `
                      )}
                    </sl-carousel>
                  </div>
                </section>
              `
            : ''
        }
        ${html`
          <section class="feature-section main-section" id="get-started">
            <div class="section-container">
              <div class="title-container">
                <h2>
                  ${
                    this._getStartedTitle ||
                    'Turbocharge your AI Workflow with MCP'
                  }
                </h2>
                <a
                  class="main-link"
                  href="${this._getStartedLinkUrl || '/whatis-mcp'}"
                  >${this._getStartedLinkText || 'What is MCP?'}</a
                >
              </div>

              ${
                this._getStartedFeatures.length > 0
                  ? html`<div class="feature-grid three-col">
                      ${this._getStartedFeatures.map(
                        (feature) => html`
                          <div class="feature-box">
                            <div class="feature-icon">
                              <sl-icon name="${feature.icon}"></sl-icon>
                            </div>
                            <h3>${feature.title}</h3>
                            <p>${feature.text}</p>
                          </div>
                        `
                      )}
                    </div>`
                  : ``
              }
              ${
                this._cliSetup.length > 0
                  ? html`
                      <div
                        style="max-width: 65rem; margin: 3rem auto 0; text-align: left;"
                      >
                        <ide-setup-tabs
                          .configs=${[
                            {
                              ide: 'cli',
                              ide_name: 'Preloop CLI',
                              logo_path: '/assets/preloop-badge.svg',
                              logo_width: '32',
                              prerequisites: [],
                              title: this._mcpSetupTitle,
                              setup_instructions: '',
                              code: '',
                              steps: this._cliSetup.map((step) => ({
                                label: step.step,
                                // Off preloop.ai the installer needs this
                                // instance's URL (D23). cli.ps1 is left alone.
                                command:
                                  /preloop\.ai\/install\/cli(?![\w.])/.test(
                                    step.command
                                  )
                                    ? cliInstallCommand()
                                    : step.command,
                              })),
                            },
                          ]}
                          defaultTab="cli"
                          helpText="The CLI backs up each agent config before it changes it."
                        ></ide-setup-tabs>
                      </div>
                    `
                  : ''
              }
            </div>
          </section>
        `}
        ${
          this._faqs.length > 0
            ? html`
                <section class="faq-section main-section">
                  <div class="section-container">
                    <h2 class="text-center">Frequently Asked Questions</h2>
                    ${this._renderFaqs()}
                  </div>
                </section>
              `
            : ''
        }
        ${
          this._faqs.length > 0 || this._featureSlides.length > 0
            ? html`
                <section class="final-cta main-section special-cta">
                  <div class="section-container">
                    <h2>${this._finalCta.title}</h2>
                    <div class="hero-buttons">
                      <sl-button
                        variant="primary"
                        size="large"
                        @click=${this._handleSignup}
                        data-track="cta_get_started_footer"
                        >${this._finalCta.primary}</sl-button
                      >
                      <sl-button
                        variant="text"
                        size="large"
                        href=${this._ctaSecondaryUrl || '/request-demo'}
                        @click=${this._handleSecondaryCta}
                        data-track="cta_demo_footer"
                        >${this._finalCta.secondary}</sl-button
                      >
                    </div>
                  </div>
                </section>
              `
            : ''
        }
      </main>
      <app-footer .legalDisclaimer=${this._legalDisclaimer}></app-footer>

      <sl-dialog
        class="lightbox-dialog"
        style="--width: 90vw;"
        label=${
          this._lightboxTitle
            ? `Screenshot: ${this._lightboxTitle}`
            : 'Enlarged screenshot'
        }
        ?open=${!!this._lightboxImage}
        @sl-request-close=${(e: Event) => {
          if ((e as CustomEvent).detail.source === 'overlay') {
            this._lightboxImage = null;
          }
        }}
        @sl-hide=${() => (this._lightboxImage = null)}
      >
        ${
          this._lightboxImage
            ? html`<div class="lightbox-scroll">
                  <button
                    type="button"
                    class="lightbox-zoom"
                    aria-pressed=${this._lightboxZoomed ? 'true' : 'false'}
                    aria-label=${
                      this._lightboxZoomed
                        ? 'Fit the screenshot to the window'
                        : 'Zoom the screenshot'
                    }
                    @click=${() => (this._lightboxZoomed = !this._lightboxZoomed)}
                  >
                    <img
                      src="${this._lightboxImage}"
                      class="lightbox-image"
                      alt=${
                        this._lightboxTitle
                          ? `${this._lightboxTitle}, enlarged`
                          : 'Enlarged product screenshot'
                      }
                    />
                  </button>
                </div>
                <p class="lightbox-hint">
                  ${
                    this._lightboxZoomed
                      ? 'Drag to move around. Click or tap again to fit.'
                      : 'Click or tap the picture to zoom in.'
                  }
                </p>`
            : ''
        }
      </sl-dialog>
    `;
  }
}
