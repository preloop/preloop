/**
 * Brand configuration interfaces
 *
 * These interfaces define the structure of brand-specific configuration
 * loaded from brands.yaml at build time.
 */

export interface BrandCompany {
  legal_name: string;
  address: string;
  city: string;
}

export interface BrandBranding {
  logo_light: string;
  logo_dark: string;
  favicon: string;
  primary_color: string;
  gradient_product: string;
  gradient_ai: string;
}

export interface BrandSocial {
  twitter: string;
  linkedin: string;
  instagram: string;
}

export interface BrandMeta {
  title: string;
  description: string;
  extended_description?: string;
  keywords: string;
  og_image: string;
  og_title?: string;
  og_description?: string;
}

export interface BrandHero {
  title: string;
  lead: string;
  cta_primary: string;
  cta_primary_url?: string; // Optional - if set, primary CTA links here instead of signup
  cta_secondary: string;
  cta_secondary_url: string;
  // Optional one-line install command rendered as a click-to-copy box below
  // the hero CTAs (e.g. "curl -fsSL https://preloop.ai/install/cli | sh").
  install_command?: string;
  // Optional caption shown under the install command box.
  install_caption?: string;
  // Optional tabs for the hero install widget. With two or more entries the
  // widget renders a tab per option and swaps the command/caption on click
  // (e.g. "Install the CLI" vs "Install the full stack"). The first entry is
  // the default. Takes precedence over install_command/install_caption.
  install_tabs?: BrandInstallTab[];
  // Optional short credibility tags shown under the hero CTAs.
  trust_tags?: string[];
  // Optional text link appended to the "Want a guided tour first?" row after
  // the secondary CTA, e.g. a short product video. Both keys must be set;
  // absent (the default) leaves the row as it is today.
  video_link_text?: string;
  video_link_url?: string;
  // Optional static product shot filling the right half of the hero.
  image?: string;
  image_alt?: string;
  // Optional YouTube URL: a single video (watch?v=ID, youtu.be/ID), a video
  // inside a playlist (watch?v=ID&list=LIST) or a bare playlist
  // (playlist?list=LIST). When set together with `image`, the hero screenshot gets a
  // play-button overlay; clicking swaps the image in place for a
  // youtube-nocookie.com embed. Click-to-load: no YouTube network activity
  // happens until the visitor clicks. Absent/empty (the default) leaves the
  // hero exactly as it is today — self-hosted instances should not set this.
  video_playlist_url?: string;
}

/** One tab of the hero install widget. */
export interface BrandInstallTab {
  label: string;
  command: string;
  caption?: string;
  // Prompt glyph drawn before the command. Defaults to "$"; a PowerShell
  // tab can set "PS>".
  prompt?: string;
  // Optional link printed after the caption (for example "What does this
  // script do?" pointing at the docs). Both keys must be set.
  link_text?: string;
  link_url?: string;
}

export interface BrandFeature {
  title: string;
  text: string;
  videoUrl: string;
  placeholderImg: string;
  // Optional short bullet list under the text (light DOM and prerender).
  bullets?: string[];
  // Optional text link under the text, e.g. a video on YouTube. Both keys
  // must be set.
  link_text?: string;
  link_url?: string;
}

/** Optional text-only proof strip under the feature blocks. */
export interface BrandProof {
  text: string;
  link_text?: string;
  link_url?: string;
}

/** Final call-to-action band. Every key defaults to today's string. */
export interface BrandFinalCta {
  title?: string;
  primary?: string;
  secondary?: string;
}

/** Defaults for the strings the landing page hardcoded before they became knobs. */
export const LANDING_DEFAULTS = {
  marquee_label: 'secure any agent',
  final_cta_title: 'Move fast. Stay safe. Stay on budget.',
  final_cta_primary: 'Get Started for Free',
  final_cta_secondary: 'Request a Demo',
  signup_label: 'Sign Up',
} as const;

export interface BrandFAQ {
  q: string;
  a: string;
}

export interface BrandGetStartedFeature {
  icon: string;
  title: string;
  text: string;
}

export interface BrandMCPConfig {
  ide: string;
  ide_name: string;
  logo_path: string;
  logo_width: string;
  prerequisites: string[];
  setup_instructions: string;
  code: string;
}

export interface BrandGetStarted {
  title: string;
  link_text: string;
  link_url: string;
  features: BrandGetStartedFeature[];
  mcp_setup_title: string;
  mcp_configs: BrandMCPConfig[];
}

export interface PricingPlan {
  id: string;
  name: string;
  /**
   * A small line printed directly under the plan name. Used where the name
   * alone is ambiguous because the same name exists on both tabs (the
   * self-hosted Business licence versus the cloud Business subscription).
   * Only a plan that sets it gets one; every other card is unchanged.
   */
  subtitle?: string;
  price_monthly: number | null;
  price_annually: number | null;
  price_label?: string;
  /**
   * Secondary price line shown under the headline number, e.g. the annual
   * equivalent of a monthly price. Free-form so a plan can say "billed
   * annually" or "2 months free" without the card inventing arithmetic.
   */
  price_note?: string;
  /** Same as `price_note` but shown when the annual interval is selected. */
  price_note_annual?: string;
  badge?: string;
  highlight?: boolean;
  cta_text?: string;
  cta_url?: string;
  description?: string;
  /**
   * The single line printed on the card. The approved card shape is one
   * number plus one line: quotas, retention, and the feature split live in
   * the comparison table below the fold, never on the card.
   */
  tagline?: string;
  /**
   * Which pricing tab the plan belongs to. `cloud` plans are the hosted
   * subscriptions shown with the billing period toggle and the comparison
   * table; `dedicated` plans are quoted (self-managed or dedicated) and
   * belong on the Self-hosted tab. An explicit value is
   * honoured so EE brands.yaml can route a plan without a catalog change.
   * When unset, a configured `catalog_path` tags the plan from the billing
   * catalog; otherwise the tab defaults to `cloud`.
   */
  deployment?: 'cloud' | 'dedicated';
  features: string[];
}

export interface PricingFAQ {
  q: string;
  a: string;
}

/**
 * One row of the below-the-fold comparison table. `values` is keyed by plan
 * id; a missing key renders as an empty cell rather than a false claim.
 * Values are either free text ("Up to 5", "5B tokens") or the booleans
 * `true`/`false` which render as an included/excluded mark.
 */
export interface PricingComparisonRow {
  label: string;
  values: Record<string, string | boolean>;
}

export interface PricingComparisonGroup {
  title: string;
  rows: PricingComparisonRow[];
}

export interface PricingComparison {
  title?: string;
  note?: string;
  /** Optional link rendered right after `note` (for example the data commitment details). */
  note_link?: { label: string; url: string };
  groups: PricingComparisonGroup[];
}

/**
 * The Self-hosted tab: self-managed and quoted editions.
 *
 * These are not subscriptions in `plans.yaml`, so there is no catalog to
 * generate them from and the brand states them directly. The shape is
 * deliberately the same as the Cloud tab (cards plus one comparison table) so
 * both tabs render through exactly the same code and cannot drift into two
 * different layouts. Only the columns differ.
 *
 * No billing period applies here: an open-source edition is free and a quoted
 * edition is agreed per year, so these plans carry a `price_label` rather
 * than a monthly/annual pair.
 *
 * Replaces the old `deployment_options` list. That key is no longer read
 * (unknown keys are ignored), so a leftover block renders nothing. Author
 * this block in brands.yaml; the EE Preloop brand already ships it.
 */
export interface PricingDedicated {
  /** Tab and section label. Defaults to "Self-hosted". */
  label?: string;
  /** The one-line lead printed under the tab bar while this tab is open. */
  lead?: string;
  plans: PricingPlan[];
  comparison?: PricingComparison;
}

export interface PricingConfig {
  /** Optional catalog path relative to brands.yaml; required for EE cloud pricing. */
  catalog_path?: string;
  enabled?: boolean;
  title?: string;
  lead?: string;
  /** Tab and section label for the hosted ladder. Defaults to "Cloud". */
  cloud_label?: string;
  /**
   * The one-line lead printed under the tab bar while the Cloud tab is open.
   * The page `lead` sits under the H1 and covers both tabs; this one belongs
   * to the Cloud tab alone, exactly as `dedicated.lead` belongs to the other.
   * Ignored on a cloud-only page: there is no tab bar, so the H1 lead is it.
   */
  cloud_lead?: string;
  billing_toggle?: boolean;
  plans: PricingPlan[];
  comparison?: PricingComparison;
  /**
   * Self-hosted tab (cards plus one comparison table). Replaces
   * `deployment_options`. Omit only for a cloud-only brand; a leftover
   * `deployment_options` key is ignored and will not render.
   */
  dedicated?: PricingDedicated;
  faqs?: PricingFAQ[];
}

export interface BrandLanding {
  meta: BrandMeta;
  features_layout: 'carousel' | 'grid';
  hero: BrandHero;
  features: BrandFeature[];
  faqs: BrandFAQ[];
  legal_disclaimer?: string;
  get_started: BrandGetStarted;
  pricing?: PricingConfig;
  // Label at the start of the agent marquee. Defaults to "secure any agent".
  marquee_label?: string;
  // Header and final-CTA signup label. Defaults to "Sign Up" in the header
  // and "Get Started for Free" in the final CTA; set once to use one label.
  signup_label?: string;
  final_cta?: BrandFinalCta;
  proof?: BrandProof;
  // The animated diagram carousel under the features (SaaS only). Defaults
  // to true; set false to drop it.
  diagram_carousel?: boolean;
}

/**
 * Edition type - determines UI behavior, NOT feature set
 *
 * - 'saas': Full marketing landing page, pricing page, signup CTAs
 * - 'selfhosted': Minimal UI, redirects to login, no public pricing
 *
 * Enterprise organizational features (RBAC, teams, etc.) are controlled by backend
 * plugins and the /api/v1/features endpoint, not by edition.
 *
 * Enterprise self-hosted deployments use edition: 'selfhosted'
 * with the enterprise Docker image for full plugin support.
 */
export type BrandEdition = 'saas' | 'selfhosted';

/** A named-instrument regulation page that shipped for this brand. */
export interface RegulationNavLink {
  href: string;
  label: string;
}

// Runtime config - minimal metadata injected into window.BRAND_CONFIG
export interface BrandRuntimeConfig {
  docs_url?: string;
  support_url?: string;
  report_issue_url?: string;
  /** Optional {version} placeholder expands to the server release as X-Y-Z. */
  changelog_url?: string;
  /** Published release posts, injected by the SaaS build for missing-post fallback. */
  blog_release_slugs?: string[];
  name: string;
  domain: string;
  edition: BrandEdition; // 'saas' = full marketing site, 'selfhosted' = minimal login-focused
  company: BrandCompany;
  branding: BrandBranding;
  social: BrandSocial;
  /**
   * Regulation pages discovered at build time (markdown file present plus a
   * REGULATION_PAGE_META entry). Absent on older builds, so treat it as
   * optional and render nothing when it is missing.
   */
  regulation_pages?: RegulationNavLink[];
  /**
   * Competitor comparison pages (`/vs/<slug>`) discovered at build time
   * (markdown file present plus a VS_PAGE_META entry). Rendered as the
   * footer "Compare" block. Optional for the same reason as above.
   */
  vs_pages?: RegulationNavLink[];
  /**
   * Public markdown pages discovered at build time from
   * `content/<brand>/*.md` and `content/<brand>/resources/*.md`. EE adds
   * routes by dropping files; OSS never lists pages it does not ship.
   */
  static_markdown_pages?: Array<{ path: string; src: string }>;
  /**
   * Optional legal disclaimer from the landing content knob. The shared
   * footer renders it above the copyright row when this is set.
   */
  legal_disclaimer?: string;
  /** Header signup button label from `landing.signup_label`; "Sign Up" when unset. */
  signup_label?: string;
}

// Full config - used at build time only (includes landing content)
export interface BrandConfig extends BrandRuntimeConfig {
  landing: BrandLanding;
}

export interface BrandsConfig {
  brands: {
    [key: string]: BrandConfig;
  };
}

/**
 * Get the current brand configuration
 *
 * This function retrieves the brand config that was injected into
 * window.BRAND_CONFIG by the Vite plugin at build time.
 *
 * @returns The current brand configuration
 * @throws Error if BRAND_CONFIG is not defined
 */
export function getBrandConfig(): BrandRuntimeConfig {
  if (typeof window === 'undefined') {
    throw new Error('getBrandConfig() can only be called in the browser');
  }

  const config = (window as any).BRAND_CONFIG as BrandRuntimeConfig | undefined;

  if (!config) {
    throw new Error(
      'BRAND_CONFIG not found on window. Make sure the Vite brand plugin is configured correctly.'
    );
  }

  return config;
}

/**
 * Check if BRAND_CONFIG is available
 *
 * Useful for defensive programming when the config might not be loaded yet.
 *
 * @returns true if BRAND_CONFIG is available
 */
export function hasBrandConfig(): boolean {
  return typeof window !== 'undefined' && !!(window as any).BRAND_CONFIG;
}

/**
 * Check if the current brand is self-hosted edition
 * Self-hosted editions have minimal landing pages and no pricing
 */
export function isSelfHosted(): boolean {
  try {
    return getBrandConfig().edition === 'selfhosted';
  } catch {
    return false;
  }
}

/**
 * Check if the current brand is SaaS edition
 * SaaS editions have full marketing landing pages and pricing
 */
export function isSaaS(): boolean {
  try {
    return getBrandConfig().edition === 'saas';
  } catch {
    return true; // Default to SaaS behavior
  }
}
