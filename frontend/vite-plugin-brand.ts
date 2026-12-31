import { applyPricingCatalog } from './src/pricing-catalog';
import { generatePricingSlottedContent } from './src/pricing-ssr';
import { Plugin } from 'vite';
import * as yaml from 'js-yaml';
import * as fs from 'fs';
import * as path from 'path';
import type {
  BrandConfig,
  BrandFeature,
  BrandFinalCta,
  BrandHero,
  BrandLink,
  BrandProofStrip,
} from './src/brand-config';
import {
  collectLandingPublicAssetPaths,
  socialImageProblems,
} from './src/brand-landing-assets';
import {
  get_canonical_url,
  get_meta_for_route,
  get_regulation_nav_links,
  get_vs_nav_links,
  get_regulation_slugs,
  get_route_from_filename,
  get_static_routes_with_options,
  get_structured_data_for_route,
  VS_PAGE_META,
} from './src/brand-seo';
import {
  BLOG_BASE_PATH,
  BLOG_SLUG_PATTERN,
  estimate_reading_minutes,
  generate_blog_feed_xml,
  generate_blog_llms_section,
  get_blog_slug_from_route,
  get_published_posts,
  is_blog_enabled,
  render_blog_index_html,
  render_blog_post_html,
  strip_leading_markdown_title,
  type BlogPost,
  type BlogHeroVideo,
} from './src/blog-seo';
import { ARTICLE_STYLES } from './src/article-styles';
import {
  allowStaticMarkdownSlug,
  isStaticMarkdownSlug,
  markdownRelFromSrc,
  staticMarkdownPageForSlug,
} from './src/static-markdown-pages';

/**
 * Enumerate competitor comparison slugs that have both a markdown file on
 * disk AND a `VS_PAGE_META` registration. Kept as a plugin-scope helper so
 * `generateBundle`, `closeBundle`, sitemap, and llms.txt all see the exact
 * same set of slugs.
 */
function discover_vs_slugs(
  contentBasePath: string,
  brandKey: string
): string[] {
  const vsDir = path.resolve(contentBasePath, brandKey, 'vs');
  if (!fs.existsSync(vsDir)) {
    return [];
  }
  return fs
    .readdirSync(vsDir)
    .filter((name) => name.endsWith('.md'))
    .map((name) => name.replace(/\.md$/, ''))
    .filter((slug) => Boolean(VS_PAGE_META[slug]))
    .sort();
}

/**
 * Named-instrument regulation pages that have both a markdown file and a
 * `REGULATION_PAGE_META` registration. Same discovery rule as `/vs/` slugs
 * so sitemap, llms.txt, footer links, and pre-render stay in lockstep.
 */
function discover_regulation_slugs(
  contentBasePath: string,
  brandKey: string
): string[] {
  return get_regulation_slugs()
    .filter((slug) =>
      fs.existsSync(path.resolve(contentBasePath, brandKey, `${slug}.md`))
    )
    .sort();
}

/**
 * Top-level and resources markdown that should become SPA routes.
 * EE overrides OSS by shipping extra files in its content tree; the
 * SPA never hardcodes those slugs.
 */
export function discover_static_markdown_pages(
  contentBasePath: string,
  brandKey: string,
  edition: string | undefined
): Array<{ path: string; src: string }> {
  const brandDir = path.resolve(contentBasePath, brandKey);
  const pages: Array<{ path: string; src: string }> = [];
  if (!fs.existsSync(brandDir)) {
    return pages;
  }

  const isSaas = edition === 'saas' || !edition;

  for (const filename of fs.readdirSync(brandDir)) {
    if (!filename.endsWith('.md')) {
      continue;
    }
    const slug = filename.replace(/\.md$/, '');
    if (
      !isStaticMarkdownSlug(slug) ||
      !allowStaticMarkdownSlug(slug, edition)
    ) {
      continue;
    }
    pages.push(staticMarkdownPageForSlug(slug));
  }

  if (isSaas) {
    for (const prefix of ['resources', 'use-cases']) {
      const resourcesDir = path.join(brandDir, prefix);
      if (fs.existsSync(resourcesDir)) {
        for (const filename of fs.readdirSync(resourcesDir)) {
          if (!filename.endsWith('.md')) {
            continue;
          }
          const slug = filename.replace(/\.md$/, '');
          if (!isStaticMarkdownSlug(slug)) {
            continue;
          }
          pages.push(staticMarkdownPageForSlug(slug, prefix));
        }
      }
    }
  }

  return pages.sort((a, b) => a.path.localeCompare(b.path));
}

/**
 * Split a markdown file into its YAML frontmatter block and its body.
 *
 * Frontmatter is the leading `---` fenced block. Anything else is treated as
 * a body-only file with no metadata, which the caller then rejects.
 */
export function split_frontmatter(source: string): {
  frontmatter: string;
  body: string;
} {
  const normalised = source.replace(/^﻿/, '');
  const match = /^---\r?\n([\s\S]*?)\r?\n---\r?\n?([\s\S]*)$/.exec(normalised);
  if (!match) {
    return { frontmatter: '', body: normalised };
  }
  return { frontmatter: match[1], body: match[2] };
}

/**
 * Read every blog post from `content/<brand>/blog/*.md`.
 *
 * A post is included only if it has a valid slug (from the filename), a
 * title, a description, an ISO date, and `draft` is not true. Anything that
 * fails those checks is skipped with a build warning rather than shipping a
 * half-formed page — a blog post with no description is a post with no
 * snippet in search results and no summary in llms.txt.
 */
export async function discover_blog_posts(
  contentBasePath: string,
  brandKey: string
): Promise<BlogPost[]> {
  const blogDir = path.resolve(contentBasePath, brandKey, 'blog');
  if (!fs.existsSync(blogDir)) {
    return [];
  }

  const { marked } = await import('marked');
  const posts: BlogPost[] = [];

  const files = fs
    .readdirSync(blogDir)
    .filter((name) => name.endsWith('.md'))
    .sort();

  for (const filename of files) {
    const slug = filename.replace(/\.md$/, '');
    if (!BLOG_SLUG_PATTERN.test(slug)) {
      console.warn(
        `[blog] Skipping "${filename}": slug must match ${BLOG_SLUG_PATTERN}`
      );
      continue;
    }

    const source = fs.readFileSync(path.resolve(blogDir, filename), 'utf-8');
    const { frontmatter, body } = split_frontmatter(source);
    if (!frontmatter) {
      console.warn(`[blog] Skipping "${filename}": no YAML frontmatter block`);
      continue;
    }

    let meta: Record<string, any>;
    try {
      meta = (yaml.load(frontmatter) as Record<string, any>) || {};
    } catch (error) {
      console.warn(`[blog] Skipping "${filename}": invalid frontmatter YAML`);
      continue;
    }

    if (meta.draft === true) {
      continue;
    }

    const missing = ['title', 'description', 'date'].filter(
      (field) => !meta[field]
    );
    if (missing.length > 0) {
      console.warn(
        `[blog] Skipping "${filename}": missing frontmatter ${missing.join(', ')}`
      );
      continue;
    }

    // `date` may be parsed by js-yaml into a Date; normalise to YYYY-MM-DD.
    const date =
      meta.date instanceof Date
        ? meta.date.toISOString().slice(0, 10)
        : String(meta.date).slice(0, 10);
    const updated =
      meta.updated instanceof Date
        ? meta.updated.toISOString().slice(0, 10)
        : meta.updated
          ? String(meta.updated).slice(0, 10)
          : undefined;

    if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) {
      console.warn(
        `[blog] Skipping "${filename}": date "${date}" is not YYYY-MM-DD`
      );
      continue;
    }

    const title = String(meta.title);
    const og_image = meta.og_image ? String(meta.og_image) : undefined;
    if (!og_image) {
      console.warn(
        meta.hero_video !== undefined
          ? `[blog] "${filename}" hero_video has no og_image; its poster and reduced-motion fallback will use the brand default when available`
          : `[blog] "${filename}" has no og_image; the post will ship without a hero`
      );
    }
    const hero_video = parse_hero_video(meta.hero_video, filename);
    const markdown_body = strip_leading_markdown_title(body, title);

    posts.push({
      slug,
      title,
      description: String(meta.description),
      date,
      updated,
      author: meta.author ? String(meta.author) : undefined,
      author_url: meta.author_url ? String(meta.author_url) : undefined,
      tags: Array.isArray(meta.tags) ? meta.tags.map(String) : [],
      og_image,
      hero_video,
      related: Array.isArray(meta.related) ? meta.related.map(String) : [],
      reading_minutes: estimate_reading_minutes(markdown_body),
      body_html: await marked.parse(markdown_body),
    });
  }

  return get_published_posts(posts);
}

/** Warn and fall back to the image hero when video metadata is malformed. */
function parse_hero_video(
  value: unknown,
  filename: string
): BlogHeroVideo | undefined {
  if (value === undefined) {
    return undefined;
  }
  const warn = (reason: string): undefined => {
    console.warn(`[blog] "${filename}" ignoring hero_video: ${reason}`);
    return undefined;
  };
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return warn('must be an object');
  }
  const video = value as Record<string, unknown>;
  for (const field of ['mp4', 'webm', 'alt', 'caption']) {
    if (
      video[field] !== undefined &&
      (typeof video[field] !== 'string' || !video[field].trim())
    ) {
      return warn(`${field} must be a non-empty string`);
    }
  }
  const mp4 = video.mp4 as string | undefined;
  const webm = video.webm as string | undefined;
  if (!mp4 && !webm) {
    return warn('at least one source (mp4 or webm) is required');
  }
  if (!video.alt) {
    return warn('alt is required');
  }
  const text = {
    alt: video.alt as string,
    caption: video.caption as string | undefined,
  };
  return mp4 ? { ...text, mp4, webm } : { ...text, webm: webm! };
}

/**
 * Options for the brand plugin
 */
export interface BrandPluginOptions {
  /** Path to brands.yaml file (default: ./brands.yaml relative to this plugin) */
  configPath?: string;
  /** Path to content directory (default: ./content relative to this plugin) */
  contentPath?: string;
  /** Output directory name (default: 'dist') */
  outDir?: string;
}

function missingPublicAssetPaths(
  assetPaths: string[],
  publicDir: string
): string[] {
  return assetPaths.filter((assetPath) => {
    const file = path.join(publicDir, assetPath.replace(/^\//, ''));
    return !fs.existsSync(file);
  });
}

/** Publish only a local, provider-compatible PNG at the fixed client logo URL. */
function readClientLogo(publicDir: string, asset: string): Buffer {
  const root = fs.realpathSync(publicDir);
  const file = fs.realpathSync(path.join(root, asset));
  if (!file.startsWith(root + path.sep) || fs.statSync(file).size >= 100_000) {
    throw new Error('branding.mcp_client_logo must be under 100 KB in public/');
  }
  const png = fs.readFileSync(file);
  if (
    png.length < 33 ||
    png.subarray(0, 8).toString('hex') !== '89504e470d0a1a0a' ||
    png.toString('ascii', 12, 16) !== 'IHDR' ||
    png.readUInt32BE(16) < 256 ||
    png.readUInt32BE(16) !== png.readUInt32BE(20)
  ) {
    throw new Error(
      'branding.mcp_client_logo must be a square PNG of at least 256 px'
    );
  }
  return png;
}

/**
 * Vite plugin to inject brand-specific content and configuration
 *
 * This plugin:
 * 1. Loads brand configuration from brands.yaml
 * 2. Injects brand config as window.BRAND_CONFIG
 * 3. Transforms index.html with route-specific slotted content for SEO
 * 4. Updates meta tags with brand-specific values per route
 *
 * @param brandKey - The brand key to use from brands.yaml (e.g., 'preloop')
 * @param options - Optional configuration for custom paths
 */
export function brandPlugin(
  brandKey: string,
  options: BrandPluginOptions = {}
): Plugin {
  let brandConfig: BrandConfig;
  let clientLogo: Buffer | undefined;
  const clientLogoPath = 'images/mcp-client.png';

  // Blog posts are read once per build and shared by `generateBundle`,
  // `closeBundle`, and `transformIndexHtml` so the sitemap, llms.txt, feed,
  // and rendered pages can never disagree about which posts exist.
  let blogPostsPromise: Promise<BlogPost[]> | null = null;
  const loadBlogPosts = (): Promise<BlogPost[]> => {
    if (!blogPostsPromise) {
      blogPostsPromise = is_blog_enabled(brandConfig)
        ? discover_blog_posts(contentBasePath, brandKey)
        : Promise.resolve([]);
    }
    return blogPostsPromise;
  };

  // Discovered once per build for the same reason as `blogPostsPromise`: the
  // sitemap, llms.txt, pre-rendered pages, and the footer links injected into
  // window.BRAND_CONFIG must agree on which regulation pages shipped.
  let regulationSlugsCache: string[] | null = null;
  const loadRegulationSlugs = (): string[] => {
    if (!regulationSlugsCache) {
      regulationSlugsCache = discover_regulation_slugs(
        contentBasePath,
        brandKey
      );
    }
    return regulationSlugsCache;
  };

  let staticMarkdownPagesCache: Array<{ path: string; src: string }> | null =
    null;
  const loadStaticMarkdownPages = (): Array<{ path: string; src: string }> => {
    if (!staticMarkdownPagesCache) {
      staticMarkdownPagesCache = discover_static_markdown_pages(
        contentBasePath,
        brandKey,
        (brandConfig as { edition?: string } | undefined)?.edition
      );
    }
    return staticMarkdownPagesCache;
  };

  // Resolve paths - use options or defaults
  const configPath =
    options.configPath || path.resolve(__dirname, 'brands.yaml');
  const contentBasePath =
    options.contentPath || path.resolve(__dirname, 'content');
  const outDirPath = options.outDir || path.resolve(__dirname, 'dist');

  return {
    name: 'vite-plugin-brand',

    configResolved(config) {
      // Load brand configuration at build time
      if (!fs.existsSync(configPath)) {
        throw new Error(`brands.yaml not found at ${configPath}`);
      }

      const brandsYaml = fs.readFileSync(configPath, 'utf-8');
      const brands = yaml.load(brandsYaml) as any;

      if (!brands || !brands.brands) {
        throw new Error(
          'Invalid brands.yaml structure: brands.brands not found'
        );
      }

      brandConfig = brands.brands[brandKey];

      if (!brandConfig) {
        throw new Error(
          `Brand "${brandKey}" not found in brands.yaml. Available brands: ${Object.keys(brands.brands).join(', ')}`
        );
      }

      if (brandConfig.use_cases) {
        const paths = new Set(
          loadStaticMarkdownPages().map(({ path }) => path)
        );
        brandConfig.use_cases = paths.has('/use-cases')
          ? brandConfig.use_cases.filter(({ href }) => paths.has(href))
          : [];
      }

      const pricing = brandConfig.landing?.pricing;
      if (pricing?.catalog_path) {
        const catalogPath = path.resolve(
          path.dirname(configPath),
          pricing.catalog_path
        );
        const catalog = yaml.load(fs.readFileSync(catalogPath, 'utf-8'));
        brandConfig.landing.pricing = applyPricingCatalog(
          pricing,
          catalog as Parameters<typeof applyPricingCatalog>[1]
        );
      }

      // Apply defaults for missing optional fields
      brandConfig.company = brandConfig.company || {};
      brandConfig.social = brandConfig.social || {};
      brandConfig.landing = brandConfig.landing || ({} as any);
      brandConfig.landing.meta = brandConfig.landing.meta || ({} as any);
      brandConfig.landing.hero = brandConfig.landing.hero || ({} as any);
      brandConfig.landing.features = brandConfig.landing.features || [];
      brandConfig.landing.faqs = brandConfig.landing.faqs || [];
      brandConfig.landing.get_started =
        brandConfig.landing.get_started || ({} as any);
      brandConfig.landing.get_started.features =
        brandConfig.landing.get_started.features || [];
      brandConfig.landing.get_started.cli_setup =
        brandConfig.landing.get_started.cli_setup || [];
      brandConfig.landing.pricing = brandConfig.landing.pricing || ({} as any);
      brandConfig.landing.pricing!.plans =
        brandConfig.landing.pricing!.plans || [];
      brandConfig.landing.pricing!.faqs =
        brandConfig.landing.pricing!.faqs || [];

      const socialProblems = socialImageProblems(brandConfig);
      if (socialProblems.length) {
        throw new Error(socialProblems.join(' '));
      }

      const publicDir = config.publicDir;
      if (publicDir) {
        clientLogo = readClientLogo(
          publicDir,
          brandConfig.branding?.mcp_client_logo || '/images/favicon.png'
        );
        const missing = missingPublicAssetPaths(
          collectLandingPublicAssetPaths(brandConfig),
          publicDir
        );
        if (missing.length) {
          throw new Error(
            'Landing brand images are missing from public/: ' +
              missing.join(', ') +
              '. Copy the screenshot into frontend/public (see docs/guide/assets/screenshots/quickstart/) so the live site does not 404.'
          );
        }
      }

      console.log(
        `\n🎨 Building for brand: ${brandConfig.name} (${brandConfig.domain})\n`
      );
    },

    configureServer(server) {
      server.middlewares.use('/' + clientLogoPath, (_req, res, next) => {
        if (!clientLogo) return next();
        res.setHeader('Content-Type', 'image/png');
        res.end(clientLogo);
      });
    },

    async generateBundle(options, bundle) {
      if (clientLogo) {
        this.emitFile({
          type: 'asset',
          fileName: clientLogoPath,
          source: clientLogo,
        });
      }
      // Generate landing content JSON file with safe defaults
      const landingContent = {
        hero: brandConfig.landing.hero || {},
        extended_description:
          brandConfig.landing.meta?.extended_description || '',
        features_layout: brandConfig.landing.features_layout || 'grid',
        features: brandConfig.landing.features || [],
        faqs: brandConfig.landing.faqs || [],
        legal_disclaimer:
          (brandConfig.landing as { legal_disclaimer?: string })
            .legal_disclaimer || '',
        get_started: brandConfig.landing.get_started || {},
        marquee_label: brandConfig.landing.marquee_label || '',
        proof_strip: brandConfig.landing.proof_strip || null,
        diagram_carousel: brandConfig.landing.diagram_carousel !== false,
        final_cta: brandConfig.landing.final_cta || {},
        product_hunt: (brandConfig.landing as any).product_hunt || null,
        featured_video: (brandConfig.landing as any).featured_video || null,
        pricing: brandConfig.landing.pricing || null,
      };
      const regulationSlugs = loadRegulationSlugs();
      // Competitor comparison pages (/vs/<slug>) are SaaS-only.
      const vsSlugsForRouting =
        (brandConfig as any).edition === 'saas' || !(brandConfig as any).edition
          ? discover_vs_slugs(contentBasePath, brandKey)
          : [];

      // Blog posts (SaaS-only; empty array on self-hosted builds).
      const blogPosts = await loadBlogPosts();

      // Add JSON file to bundle
      this.emitFile({
        type: 'asset',
        fileName: 'landing-content.json',
        source: JSON.stringify(landingContent, null, 2),
      });

      this.emitFile({
        type: 'asset',
        fileName: 'sitemap.xml',
        source: generateSitemapXml(
          brandConfig,
          regulationSlugs,
          vsSlugsForRouting,
          blogPosts,
          loadStaticMarkdownPages().map((page) => page.path)
        ),
      });

      this.emitFile({
        type: 'asset',
        fileName: 'robots.txt',
        source: generateRobotsTxt(brandConfig),
      });

      this.emitFile({
        type: 'asset',
        fileName: 'llms.txt',
        source: generateLlmsTxt(
          brandConfig,
          regulationSlugs,
          vsSlugsForRouting,
          blogPosts,
          loadStaticMarkdownPages().map((page) => page.path)
        ),
      });

      // Blog: RSS feed plus pre-rendered article fragments that <static-view>
      // fetches during client-side navigation. Fragments are `.html` rather
      // than `.md` because the dateline, tags, and related-links block are
      // rendered from frontmatter, not from the markdown body.
      if (blogPosts.length > 0) {
        this.emitFile({
          type: 'asset',
          fileName: 'blog/feed.xml',
          source: generate_blog_feed_xml(brandConfig, blogPosts),
        });

        this.emitFile({
          type: 'asset',
          fileName: 'content/blog/index.html',
          source: render_blog_index_html(
            brandConfig,
            blogPosts,
            ARTICLE_STYLES
          ),
        });

        for (const post of blogPosts) {
          this.emitFile({
            type: 'asset',
            fileName: `content/blog/${post.slug}.html`,
            source: render_blog_post_html(post, brandConfig, ARTICLE_STYLES),
          });
        }
      }

      // Generate static HTML fragments for dynamic loading
      const privacyHTML = await loadMarkdownContent(
        contentBasePath,
        brandKey,
        'privacy'
      );

      this.emitFile({
        type: 'asset',
        fileName: 'content/privacy.html',
        source: privacyHTML,
      });

      // Only generate pricing content for SaaS editions with pricing enabled
      const edition = (brandConfig as any).edition || 'saas';
      if (
        edition === 'saas' &&
        brandConfig.landing.pricing?.enabled !== false
      ) {
        const pricingHTML = generatePricingSlottedContent(brandConfig);
        this.emitFile({
          type: 'asset',
          fileName: 'content/pricing.html',
          source: pricingHTML,
        });
      }

      // Copy brand-specific markdown files to dist/content/ for dynamic loading.
      // Discovery, not an allowlist: EE extra files appear here automatically.
      const contentFiles = [
        ...new Set([
          'privacy.md',
          'terms.md',
          'whatis-mcp.md',
          ...loadStaticMarkdownPages().map(
            (page) => `${markdownRelFromSrc(page.src)}.md`
          ),
        ]),
      ];

      for (const file of contentFiles) {
        const contentFilePath = path.resolve(
          contentBasePath,
          `${brandKey}/${file}`
        );
        if (fs.existsSync(contentFilePath)) {
          const markdown = fs.readFileSync(contentFilePath, 'utf-8');
          this.emitFile({
            type: 'asset',
            fileName: `content/${file}`,
            source: markdown,
          });
        }
      }

      // Mirror competitor comparison markdown files into dist/content/vs/ so
      // the SPA router can fetch them for client-side navigation to /vs/<slug>.
      for (const slug of vsSlugsForRouting) {
        const vsMdPath = path.resolve(
          contentBasePath,
          `${brandKey}/vs/${slug}.md`
        );
        if (fs.existsSync(vsMdPath)) {
          const markdown = fs.readFileSync(vsMdPath, 'utf-8');
          this.emitFile({
            type: 'asset',
            fileName: `content/vs/${slug}.md`,
            source: markdown,
          });
        }
      }
    },

    async closeBundle() {
      // After all files are written, generate full HTML pages for static content
      // Read the generated index.html as a template
      // Use the configured output directory
      const indexHtmlPath = path.resolve(outDirPath, 'index.html');

      if (!fs.existsSync(indexHtmlPath)) {
        console.warn(
          `index.html not found at ${indexHtmlPath}, cannot generate standalone HTML pages`
        );
        return;
      }

      const indexHtml = fs.readFileSync(indexHtmlPath, 'utf-8');

      // Generate static markdown content HTML
      // Use brandKey for content folder lookup
      const privacyHTML = await loadMarkdownContent(
        contentBasePath,
        brandKey,
        'privacy'
      );
      const termsHTML = await loadMarkdownContent(
        contentBasePath,
        brandKey,
        'terms'
      );
      const whatisMcpHTML = await loadMarkdownContent(
        contentBasePath,
        brandKey,
        'whatis-mcp'
      );
      const edition = (brandConfig as { edition?: string }).edition || 'saas';

      // Generate privacy.html with proper meta tags and content
      const privacyPage = generateFullHtmlPage(
        indexHtml,
        '/privacy',
        brandConfig,
        privacyHTML
      );
      fs.writeFileSync(path.resolve(outDirPath, 'privacy.html'), privacyPage);

      // Generate terms.html
      const termsPage = generateFullHtmlPage(
        indexHtml,
        '/terms',
        brandConfig,
        termsHTML
      );
      fs.writeFileSync(path.resolve(outDirPath, 'terms.html'), termsPage);

      // Generate whatis-mcp.html
      const whatisMcpPage = generateFullHtmlPage(
        indexHtml,
        '/whatis-mcp',
        brandConfig,
        whatisMcpHTML
      );
      fs.writeFileSync(
        path.resolve(outDirPath, 'whatis-mcp.html'),
        whatisMcpPage
      );

      const generatedPages = ['privacy.html', 'terms.html', 'whatis-mcp.html'];
      const coreMarkdownRoutes = new Set(['/privacy', '/terms', '/whatis-mcp']);

      for (const page of loadStaticMarkdownPages()) {
        const rel = markdownRelFromSrc(page.src);
        const mdPath = path.resolve(contentBasePath, brandKey, `${rel}.md`);
        if (!fs.existsSync(mdPath)) {
          continue;
        }
        if (!coreMarkdownRoutes.has(page.path)) {
          const pageHTML = await loadMarkdownContent(
            contentBasePath,
            brandKey,
            rel
          );
          if (pageHTML) {
            const fullPage = generateFullHtmlPage(
              indexHtml,
              page.path,
              brandConfig,
              pageHTML
            );
            const destHtml = path.resolve(
              outDirPath,
              `${page.path.replace(/^\//, '')}.html`
            );
            fs.mkdirSync(path.dirname(destHtml), { recursive: true });
            fs.writeFileSync(destHtml, fullPage);
            generatedPages.push(`${page.path.replace(/^\//, '')}.html`);
          }
        }
        const contentDest = path.resolve(outDirPath, 'content', `${rel}.md`);
        fs.mkdirSync(path.dirname(contentDest), { recursive: true });
        fs.copyFileSync(mdPath, contentDest);
      }

      if (
        edition === 'saas' &&
        brandConfig.landing.pricing?.enabled !== false
      ) {
        // Generate pricing.html with slotted SEO content that <public-pricing-view>
        // projects into the interactive UI on hydration.
        const pricingHTML = generatePricingSlottedContent(brandConfig);
        const pricingPage = generateFullHtmlPage(
          indexHtml,
          '/pricing',
          brandConfig,
          pricingHTML
        );
        fs.writeFileSync(path.resolve(outDirPath, 'pricing.html'), pricingPage);
        generatedPages.push('pricing.html');

        // Generate competitor comparison landing pages at /vs/<slug>. Sources
        // are markdown files under content/<brand>/vs/ that have a matching
        // VS_PAGE_META registration. Each slug becomes a standalone crawlable
        // dist/vs/<slug>.html plus a dist/content/vs/<slug>.md for SPA nav.
        const vsSlugs = discover_vs_slugs(contentBasePath, brandKey);
        if (vsSlugs.length > 0) {
          const vsOutDir = path.resolve(outDirPath, 'vs');
          const contentVsDir = path.resolve(outDirPath, 'content', 'vs');
          if (!fs.existsSync(vsOutDir)) {
            fs.mkdirSync(vsOutDir, { recursive: true });
          }
          if (!fs.existsSync(contentVsDir)) {
            fs.mkdirSync(contentVsDir, { recursive: true });
          }

          for (const slug of vsSlugs) {
            const vsMdPath = path.resolve(
              contentBasePath,
              brandKey,
              `vs/${slug}.md`
            );
            if (!fs.existsSync(vsMdPath)) {
              continue;
            }

            const vsHTML = await loadMarkdownContent(
              contentBasePath,
              brandKey,
              `vs/${slug}`
            );
            const vsPage = generateFullHtmlPage(
              indexHtml,
              `/vs/${slug}`,
              brandConfig,
              vsHTML
            );
            fs.writeFileSync(path.resolve(vsOutDir, `${slug}.html`), vsPage);
            generatedPages.push(`vs/${slug}.html`);

            fs.copyFileSync(vsMdPath, path.resolve(contentVsDir, `${slug}.md`));
          }
        }

        // Blog: a crawlable standalone page per post plus the index. Same
        // prerender-first shape as /vs/ and /resources/ — the SPA reuses the
        // SSR'd markup on first load and fetches the fragment thereafter.
        const blogPosts = await loadBlogPosts();
        if (blogPosts.length > 0) {
          const blogOutDir = path.resolve(outDirPath, 'blog');
          if (!fs.existsSync(blogOutDir)) {
            fs.mkdirSync(blogOutDir, { recursive: true });
          }

          const blogIndexPage = generateFullHtmlPage(
            indexHtml,
            BLOG_BASE_PATH,
            brandConfig,
            render_blog_index_html(brandConfig, blogPosts, ARTICLE_STYLES),
            blogPosts
          );
          fs.writeFileSync(
            path.resolve(blogOutDir, 'index.html'),
            blogIndexPage
          );
          generatedPages.push('blog/index.html');

          for (const post of blogPosts) {
            const postPage = generateFullHtmlPage(
              indexHtml,
              `${BLOG_BASE_PATH}/${post.slug}`,
              brandConfig,
              render_blog_post_html(post, brandConfig, ARTICLE_STYLES),
              blogPosts
            );
            fs.writeFileSync(
              path.resolve(blogOutDir, `${post.slug}.html`),
              postPage
            );
            generatedPages.push(`blog/${post.slug}.html`);
          }
        }
      }

      console.log(
        `✓ Generated standalone HTML pages: ${generatedPages.join(', ')}`
      );
    },

    async transformIndexHtml(html, ctx) {
      // Determine which route we're rendering based on the filename
      const filename = ctx.filename || '';
      const route = get_route_from_filename(filename);
      const blogPosts = await loadBlogPosts();

      // Get route-specific metadata
      const meta = get_meta_for_route(route, brandConfig, blogPosts);
      const canonicalUrl = get_canonical_url(route, brandConfig);

      // Replace <title>
      html = html.replace(
        /<title>.*?<\/title>/,
        `<title>${meta.title}</title>`
      );

      // Replace meta description. index.html wraps the `content` attribute
      // onto a second line (formatter-driven), so the regex must tolerate
      // whitespace — including newlines — between attributes and inside the
      // attribute value itself.
      html = html.replace(
        /<meta\s+name="description"\s+content="[\s\S]*?">/,
        `<meta name="description" content="${meta.description}">`
      );

      // Replace meta keywords
      html = html.replace(
        /<meta\s+name="keywords"\s+content="[\s\S]*?">/,
        `<meta name="keywords" content="${meta.keywords}">`
      );

      // Replace Open Graph title
      html = html.replace(
        /<meta\s+property="og:title"\s+content="[\s\S]*?">/,
        `<meta property="og:title" content="${meta.og_title}">`
      );

      // Replace Open Graph description
      html = html.replace(
        /<meta\s+property="og:description"\s+content="[\s\S]*?">/,
        `<meta property="og:description" content="${meta.og_description}">`
      );

      // Replace Open Graph image
      html = html.replace(
        /<meta\s+property="og:image"\s+content="[\s\S]*?">/,
        `<meta property="og:image" content="${meta.og_image}">`
      );

      // Replace Open Graph URL
      html = html.replace(
        /<meta\s+property="og:url"\s+content="[\s\S]*?">/,
        `<meta property="og:url" content="${canonicalUrl}">`
      );

      html = upsertHeadTag(
        html,
        /<link\s+rel="canonical"\s+href="[\s\S]*?">/,
        `<link rel="canonical" href="${canonicalUrl}">`
      );

      html = upsertHeadTag(
        html,
        /<meta\s+name="robots"\s+content="[\s\S]*?">/,
        '<meta name="robots" content="index, follow">'
      );

      // Replace Twitter card title
      html = html.replace(
        /<meta\s+name="twitter:title"\s+content="[\s\S]*?">/,
        `<meta name="twitter:title" content="${meta.title}">`
      );

      // Replace Twitter card description
      html = html.replace(
        /<meta\s+name="twitter:description"\s+content="[\s\S]*?">/,
        `<meta name="twitter:description" content="${meta.description}">`
      );

      // Replace Twitter card image
      html = html.replace(
        /<meta\s+name="twitter:image"\s+content="[\s\S]*?">/,
        `<meta name="twitter:image" content="${meta.og_image}">`
      );

      // Replace Twitter site handle
      html = html.replace(
        /<meta\s+name="twitter:site"\s+content="[\s\S]*?">/,
        `<meta name="twitter:site" content="${brandConfig.social.twitter}">`
      );

      // Replace Twitter creator handle
      html = html.replace(
        /<meta\s+name="twitter:creator"\s+content="[\s\S]*?">/,
        `<meta name="twitter:creator" content="${brandConfig.social.twitter}">`
      );

      html = upsertStructuredDataTag(html, route, brandConfig, blogPosts);
      html = upsertFeedLink(html, route, brandConfig, blogPosts);

      // Replace favicon
      html = html.replace(
        /\/images\/favicon\.png/g,
        brandConfig.branding.favicon
      );

      // Inject minimal runtime brand configuration (no content duplication)
      // Only includes styling/branding metadata, not SEO content
      const runtimeConfig = {
        docs_url: brandConfig.docs_url,
        support_url: brandConfig.support_url,
        report_issue_url: brandConfig.report_issue_url,
        changelog_url: brandConfig.changelog_url,
        blog_release_slugs: blogPosts
          .filter(
            (post) => !post.draft && /^preloop-\d+-\d+-\d+$/.test(post.slug)
          )
          .map((post) => post.slug),
        name: brandConfig.name,
        domain: brandConfig.domain,
        edition: (brandConfig as any).edition || 'saas', // Default to 'saas' for backwards compatibility
        branding: brandConfig.branding,
        social: brandConfig.social,
        company: brandConfig.company,
        // Only the regulation pages that shipped, so the footer cannot link a
        // route nginx would silently serve as the homepage. SaaS-only, same
        // gate as the /vs/ comparison pages.
        regulation_pages:
          (brandConfig as any).edition === 'saas' ||
          !(brandConfig as any).edition
            ? get_regulation_nav_links(loadRegulationSlugs())
            : [],
        // Footer "Compare" block: only the /vs/ pages that shipped, same
        // discovery rule and SaaS-only gate as the pre-rendered pages.
        vs_pages:
          (brandConfig as any).edition === 'saas' ||
          !(brandConfig as any).edition
            ? get_vs_nav_links(discover_vs_slugs(contentBasePath, brandKey))
            : [],
        use_cases: brandConfig.use_cases,
        static_markdown_pages: loadStaticMarkdownPages(),
        legal_disclaimer:
          (brandConfig.landing as { legal_disclaimer?: string })
            .legal_disclaimer || '',
        header_signup_label: brandConfig.landing.header_signup_label || '',
      };

      // A JSON data block plus a static loader, not an inline script: the
      // Content-Security-Policy allows no inline script (#2280). The loader
      // is a classic script, so window.BRAND_CONFIG is set before any module
      // runs, as before. `<` is escaped so the JSON cannot close the block.
      const brandScript = `
  <script id="preloop-brand-config" type="application/json">${JSON.stringify(
    runtimeConfig,
    null,
    2
  ).replace(/</g, '\\u003c')}</script>
  <script src="/brand-config.js" vite-ignore></script>`;

      html = html.replace('</head>', `${brandScript}\n</head>`);

      // Inject route-specific content for SSR
      const slottedContent = await generateSlottedContentForRoute(
        route,
        brandConfig,
        brandKey,
        contentBasePath,
        blogPosts
      );
      if (slottedContent) {
        if (route === '/') {
          // Landing page: inject landing-view with slots
          html = html.replace(
            '<lit-app></lit-app>',
            `<lit-app data-ssr-route="/"><landing-view>${slottedContent}</landing-view></lit-app>`
          );
        } else if (route === '/pricing') {
          // Pricing page: interactive component with slotted SEO fallback
          html = html.replace(
            '<lit-app></lit-app>',
            `<lit-app data-ssr-route="${route}"><public-pricing-view>${slottedContent}</public-pricing-view></lit-app>`
          );
        } else {
          html = html.replace(
            '<lit-app></lit-app>',
            `<lit-app data-ssr-route="${route}"><static-view-wrapper>${slottedContent}</static-view-wrapper></lit-app>`
          );
        }
      }

      return html;
    },
  };
}

/**
 * Generate route-specific slotted HTML content for SEO
 * Content uses named slots that web components can consume
 */
export async function generateSlottedContentForRoute(
  route: string,
  config: BrandConfig,
  brandKey: string,
  contentBasePath: string,
  blogPosts: BlogPost[] = []
): Promise<string> {
  // Login-first editions must not flash prerendered marketing before routing.
  if (
    config.edition === 'selfhosted' &&
    (route === '/' || route === '/pricing')
  ) {
    return '';
  }

  // Safe accessors with defaults
  const hero = config.landing?.hero || {};
  const meta = config.landing?.meta || {};
  const features = config.landing?.features || [];
  const faqs = config.landing?.faqs || [];
  const getStarted = config.landing?.get_started || {};
  const getStartedFeatures = getStarted.features || [];
  const cliSetup = getStarted.cli_setup || [];

  switch (route) {
    case '/':
      // Landing page - generate slotted content for landing-view component
      return `
    <!-- SEO Content - Slotted for web components to consume -->
    <!-- Landing-view component will read and display this content -->

    <!-- Hero content slots -->
    <h1 slot="hero-title">${escapeHtmlAllowingGradientSpan(hero.title || '')}</h1>
    <p slot="hero-lead">${escapeHtml(hero.lead || '')}</p>
    <span slot="cta-primary">${escapeHtml(hero.cta_primary || '')}</span>
    ${hero.cta_primary_url ? `<span slot="cta-primary-url">${escapeAttr(hero.cta_primary_url)}</span>` : ''}
    <span slot="cta-secondary">${escapeHtml(hero.cta_secondary || '')}</span>
    <span slot="cta-secondary-url">${escapeAttr(hero.cta_secondary_url || '')}</span>
    ${(hero as any).install_command ? `<code slot="cta-install">${escapeHtml((hero as any).install_command)}</code>` : ''}
    ${(hero as any).install_caption ? `<span slot="cta-install-caption">${escapeHtml((hero as any).install_caption)}</span>` : ''}
    ${Array.isArray((hero as any).install_tabs) && (hero as any).install_tabs.length ? `<script type="application/json" slot="cta-install-tabs">${JSON.stringify((hero as any).install_tabs).replace(/</g, '\\u003c')}</script>` : ''}
    ${(hero.trust_tags || []).length ? `<span slot="cta-install-tags">${escapeHtml((hero.trust_tags || []).join('|'))}</span>` : ''}
    ${hero.image ? `<div slot="hero-image" data-src="${escapeAttr(hero.image)}" data-alt="${escapeAttr(hero.image_alt || '')}"></div>` : ''}
    ${hero.image && (hero as any).video_playlist_url ? `<div slot="hero-video" data-url="${escapeAttr((hero as any).video_playlist_url)}"></div>` : ''}
    ${hero.eyebrow ? `<p slot="hero-eyebrow">${escapeHtml(hero.eyebrow)}</p>` : ''}
    ${renderInstallHelpSlot(hero.install_tabs)}
    ${renderDemoLinkSlot(hero.demo_link)}
    ${config.landing?.marquee_label ? `<span slot="marquee-label">${escapeHtml(config.landing.marquee_label)}</span>` : ''}
    ${renderProofStripSlot(config.landing?.proof_strip)}
    ${config.landing?.diagram_carousel === false ? '<span slot="diagram-carousel" data-enabled="false"></span>' : ''}
    ${renderFinalCtaSlot(config.landing?.final_cta)}

    <!-- Extended description slot (only if exists) -->
    ${meta.extended_description ? `<p slot="extended-description">${escapeHtml(meta.extended_description)}</p>` : ''}

    <!-- Features layout slot -->
    <span slot="features-layout">${config.landing?.features_layout || 'grid'}</span>

    <!-- Feature slots -->
    ${features
      .map(
        (feature, idx) => `
    <div slot="feature-${idx}" data-title="${escapeAttr(feature.title || '')}" data-text="${escapeAttr(feature.text || '')}" data-video="${escapeAttr(feature.videoUrl || '')}" data-img="${escapeAttr(feature.placeholderImg || '')}"${renderFeatureExtraAttrs(feature)}>
      <h3>${escapeHtml(feature.title || '')}</h3>
      <p>${escapeHtml(feature.text || '')}</p>${renderFeatureExtraHtml(feature)}
    </div>`
      )
      .join('\n')}

    <!-- FAQ slots -->
    ${faqs
      .map(
        (faq, idx) => `
    <div slot="faq-${idx}" data-q="${escapeAttr(faq.q || '')}" data-a="${escapeAttr(faq.a || '')}"${faq.group ? ` data-group="${escapeAttr(faq.group)}"` : ''}>
      <h3>${escapeHtml(faq.q || '')}</h3>
      <p>${escapeHtml(faq.a || '')}</p>
    </div>`
      )
      .join('\n')}

    ${
      (config.landing as { legal_disclaimer?: string }).legal_disclaimer
        ? `<p slot="legal-disclaimer">${escapeHtml(
            (config.landing as { legal_disclaimer?: string })
              .legal_disclaimer || ''
          )}</p>`
        : ''
    }

    ${(config.use_cases ?? [])
      .map(
        ({ href, label, title }) =>
          `<a slot="use-cases" href="${escapeAttr(href)}">${escapeHtml(label)} — ${escapeHtml(title)}</a>`
      )
      .join('\n')}

    <!-- Get Started section slots -->
    <span slot="get-started-title">${getStarted.title || ''}</span>
    <span slot="get-started-link-text">${getStarted.link_text || ''}</span>
    <span slot="get-started-link-url">${getStarted.link_url || ''}</span>

    <!-- Get Started feature slots -->
    ${getStartedFeatures
      .map(
        (feature, idx) => `
    <div slot="get-started-feature-${idx}" data-icon="${feature.icon || ''}" data-title="${feature.title || ''}" data-text="${feature.text || ''}">
      <h3>${feature.title || ''}</h3>
      <p>${feature.text || ''}</p>
    </div>`
      )
      .join('\n')}

    <!-- MCP Setup slots -->
    <span slot="mcp-setup-title">${getStarted.mcp_setup_title || ''}</span>

    <!-- CLI Setup slots -->
    ${cliSetup
      .map(
        (step, idx) => `
    <div slot="cli-setup-${idx}"
         data-step="${step.step || ''}"
         data-command="${step.command || ''}">
    </div>`
      )
      .join('\n')}

    <!-- Product Hunt slot -->
    ${(() => {
      const productHunt = (config.landing as any).product_hunt;
      if (productHunt?.enabled) {
        return `
    <div slot="product-hunt"
         data-enabled="true"
         data-post-id="${productHunt.post_id || ''}"
         data-theme="${productHunt.theme || 'light'}">
      <a href="https://www.producthunt.com/products/preloop?embed=true&amp;utm_source=badge-featured&amp;utm_medium=badge&amp;utm_campaign=badge-preloop" target="_blank" rel="noopener noreferrer">
        <img alt="Preloop - The MCP Governance Layer | Product Hunt" width="250" height="54" src="https://api.producthunt.com/widgets/embed-image/v1/featured.svg?post_id=${productHunt.post_id}&amp;theme=${productHunt.theme}" />
      </a>
    </div>`;
      }
      return '';
    })()}

    <!-- Featured Video slot -->
    ${(() => {
      const featuredVideo = (config.landing as any).featured_video;
      if (featuredVideo?.enabled) {
        return `
    <div slot="featured-video"
         data-enabled="true"
         data-title="${featuredVideo.title || ''}"
         data-youtube-url="${featuredVideo.youtube_url || ''}"
         data-youtube-embed="${featuredVideo.youtube_embed || ''}">
      ${featuredVideo.title ? `<h2>${featuredVideo.title}</h2>` : ''}
      <iframe width="560" height="315" src="${featuredVideo.youtube_embed}" title="YouTube video player" frameborder="0" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share" referrerpolicy="strict-origin-when-cross-origin" allowfullscreen></iframe>
    </div>`;
      }
      return '';
    })()}
  `;

    case '/pricing':
      // Pricing page - emit slotted light-DOM content that
      // <public-pricing-view> can project for SEO and no-JS users.
      return generatePricingSlottedContent(config);

    case BLOG_BASE_PATH:
      return blogPosts.length > 0
        ? render_blog_index_html(config, blogPosts, ARTICLE_STYLES)
        : '';

    default: {
      // Blog posts at /blog/<slug>.
      const blog_slug = get_blog_slug_from_route(route);
      if (blog_slug) {
        const post = blogPosts.find(
          (candidate) => candidate.slug === blog_slug
        );
        if (post) {
          return render_blog_post_html(post, config, ARTICLE_STYLES);
        }
        return '';
      }

      // Competitor comparison landing pages at /vs/<slug>. Load the matching
      // markdown fragment so the pre-rendered HTML ships with real content.
      if (route.startsWith('/vs/')) {
        const slug = route.slice('/vs/'.length);
        if (slug && !slug.includes('/') && VS_PAGE_META[slug]) {
          const vsMdPath = path.resolve(
            contentBasePath,
            brandKey,
            `vs/${slug}.md`
          );
          if (fs.existsSync(vsMdPath)) {
            return await loadMarkdownContent(
              contentBasePath,
              brandKey,
              `vs/${slug}`
            );
          }
        }
      }

      // Any discovered markdown page (terms, about, dora, resources/..., ...).
      const rel = route.replace(/^\//, '');
      if (
        rel &&
        !rel.includes('..') &&
        /^[a-z0-9][a-z0-9-]*(?:\/[a-z0-9][a-z0-9-]*)*$/.test(rel)
      ) {
        const mdPath = path.resolve(contentBasePath, brandKey, `${rel}.md`);
        if (fs.existsSync(mdPath)) {
          return await loadMarkdownContent(contentBasePath, brandKey, rel);
        }
      }
      return '';
    }
  }
}

/** A `{text, url}` knob, or null unless both are non-empty strings. */
function brandLink(value: unknown): BrandLink | null {
  if (!value || typeof value !== 'object') return null;
  const v = value as { text?: unknown; url?: unknown };
  const text = typeof v.text === 'string' ? v.text.trim() : '';
  const url = typeof v.url === 'string' ? v.url.trim() : '';
  return text && url ? { text, url } : null;
}

/** A crawlable anchor for a brand link. */
function anchorHtml(link: BrandLink): string {
  return `<a href="${escapeAttr(link.url)}">${escapeHtml(link.text)}</a>`;
}

/** Bullets and link of a feature block as data attributes for the view. */
function renderFeatureExtraAttrs(feature: BrandFeature): string {
  const bullets = (feature.bullets || []).filter(
    (b) => typeof b === 'string' && b.trim()
  );
  const link = brandLink(feature.link);
  return (
    (bullets.length
      ? ` data-bullets="${escapeAttr(JSON.stringify(bullets))}"`
      : '') +
    (link
      ? ` data-link-text="${escapeAttr(link.text)}" data-link-url="${escapeAttr(link.url)}"`
      : '')
  );
}

/** Bullets and link of a feature block as crawlable markup. */
function renderFeatureExtraHtml(feature: BrandFeature): string {
  const bullets = (feature.bullets || []).filter(
    (b) => typeof b === 'string' && b.trim()
  );
  const link = brandLink(feature.link);
  return (
    (bullets.length
      ? `\n      <ul>${bullets.map((b) => `<li>${escapeHtml(b)}</li>`).join('')}</ul>`
      : '') + (link ? `\n      <p>${anchorHtml(link)}</p>` : '')
  );
}

/**
 * Install-tab captions and their links as crawlable text. The tabs
 * themselves travel as JSON in `cta-install-tabs`, which crawlers skip.
 */
function renderInstallHelpSlot(tabs: BrandHero['install_tabs']): string {
  if (!Array.isArray(tabs)) return '';
  const items = tabs
    .filter((tab) => tab && tab.label && tab.command)
    .map((tab) => {
      const link = brandLink(tab.caption_link);
      if (!tab.caption && !link) return '';
      return `<li>${escapeHtml(tab.label)}: ${escapeHtml(tab.caption || '')}${
        link ? ` ${anchorHtml(link)}` : ''
      }</li>`;
    })
    .filter(Boolean);
  return items.length
    ? `<ul slot="cta-install-help">${items.join('')}</ul>`
    : '';
}

/** The optional link after Book a Demo. */
function renderDemoLinkSlot(value: BrandHero['demo_link']): string {
  const link = brandLink(value);
  if (!link) return '';
  const before = (value?.before || '').trim();
  return `<p slot="hero-demo-link" data-before="${escapeAttr(before)}" data-text="${escapeAttr(link.text)}" data-url="${escapeAttr(link.url)}">${
    before ? `${escapeHtml(before)} ` : ''
  }${anchorHtml(link)}</p>`;
}

/** The optional proof strip under the features. */
function renderProofStripSlot(value: BrandProofStrip | undefined): string {
  const text = typeof value?.text === 'string' ? value.text.trim() : '';
  if (!text) return '';
  const link = brandLink({ text: value?.link_text, url: value?.link_url });
  return `<p slot="proof-strip" data-text="${escapeAttr(text)}"${
    link
      ? ` data-link-text="${escapeAttr(link.text)}" data-link-url="${escapeAttr(link.url)}"`
      : ''
  }>${escapeHtml(text)}${link ? ` ${anchorHtml(link)}` : ''}</p>`;
}

/** The final CTA band, only when the brand overrides any of its strings. */
function renderFinalCtaSlot(value: BrandFinalCta | undefined): string {
  if (!value) return '';
  const title = (value.title || '').trim();
  const primary = (value.primary_label || '').trim();
  const secondary = (value.secondary_label || '').trim();
  if (!title && !primary && !secondary) return '';
  return `<div slot="final-cta" data-title="${escapeAttr(title)}" data-primary="${escapeAttr(primary)}" data-secondary="${escapeAttr(secondary)}">${
    title ? `<h2>${escapeHtml(title)}</h2>` : ''
  }</div>`;
}

/**
 * Generate a full standalone HTML page for a route
 * Takes the base index.html and replaces meta tags and content for the route
 */
function generateFullHtmlPage(
  indexHtml: string,
  route: string,
  config: BrandConfig,
  content: string,
  blogPosts: BlogPost[] = []
): string {
  const meta = get_meta_for_route(route, config, blogPosts);
  const canonicalUrl = get_canonical_url(route, config);
  let html = indexHtml;

  // Replace <title>
  html = html.replace(/<title>.*?<\/title>/, `<title>${meta.title}</title>`);

  // Replace meta description. The regex tolerates newlines and arbitrary
  // whitespace between attributes because index.html sometimes wraps the
  // `content` attribute onto its own line.
  html = html.replace(
    /<meta\s+name="description"\s+content="[\s\S]*?">/,
    `<meta name="description" content="${meta.description}">`
  );

  // Replace meta keywords
  html = html.replace(
    /<meta\s+name="keywords"\s+content="[\s\S]*?">/,
    `<meta name="keywords" content="${meta.keywords}">`
  );

  // Replace Open Graph title
  html = html.replace(
    /<meta\s+property="og:title"\s+content="[\s\S]*?">/,
    `<meta property="og:title" content="${meta.og_title}">`
  );

  // Replace Open Graph description
  html = html.replace(
    /<meta\s+property="og:description"\s+content="[\s\S]*?">/,
    `<meta property="og:description" content="${meta.og_description}">`
  );

  // Replace Open Graph image
  html = html.replace(
    /<meta\s+property="og:image"\s+content="[\s\S]*?">/,
    `<meta property="og:image" content="${meta.og_image}">`
  );

  // Replace Open Graph URL
  html = html.replace(
    /<meta\s+property="og:url"\s+content="[\s\S]*?">/,
    `<meta property="og:url" content="${canonicalUrl}">`
  );

  html = upsertHeadTag(
    html,
    /<link\s+rel="canonical"\s+href="[\s\S]*?">/,
    `<link rel="canonical" href="${canonicalUrl}">`
  );

  html = upsertHeadTag(
    html,
    /<meta\s+name="robots"\s+content="[\s\S]*?">/,
    '<meta name="robots" content="index, follow">'
  );

  // Replace Twitter card title
  html = html.replace(
    /<meta\s+name="twitter:title"\s+content="[\s\S]*?">/,
    `<meta name="twitter:title" content="${meta.title}">`
  );

  // Replace Twitter card description
  html = html.replace(
    /<meta\s+name="twitter:description"\s+content="[\s\S]*?">/,
    `<meta name="twitter:description" content="${meta.description}">`
  );

  // Replace Twitter card image
  html = html.replace(
    /<meta\s+name="twitter:image"\s+content="[\s\S]*?">/,
    `<meta name="twitter:image" content="${meta.og_image}">`
  );

  html = upsertStructuredDataTag(html, route, config, blogPosts);
  html = upsertFeedLink(html, route, config, blogPosts);

  // Replace <lit-app> with content-wrapped version. The pricing route is
  // special-cased: instead of the read-only static-view-wrapper, we wrap the
  // slotted SEO content in <public-pricing-view> so the interactive pricing
  // component can hydrate on top of it without losing the crawlable fallback.
  const wrapperTag =
    route === '/pricing' ? 'public-pricing-view' : 'static-view-wrapper';
  html = html.replace(
    /<lit-app[^>]*>[\s\S]*?<\/lit-app>/,
    `<lit-app data-ssr-route="${route}"><${wrapperTag}>${content}</${wrapperTag}></lit-app>`
  );

  return html;
}

function upsertHeadTag(html: string, pattern: RegExp, tag: string): string {
  if (pattern.test(html)) {
    return html.replace(pattern, tag);
  }

  return html.replace('</head>', `  ${tag}\n</head>`);
}

/**
 * Advertise the RSS feed from blog pages so readers and crawlers can discover
 * it without visiting the index. Only emitted on `/blog` and `/blog/<slug>` —
 * a feed link on the pricing page would be noise.
 */
function upsertFeedLink(
  html: string,
  route: string,
  config: BrandConfig,
  blogPosts: BlogPost[]
): string {
  const isBlogRoute =
    route === BLOG_BASE_PATH || get_blog_slug_from_route(route) !== null;
  if (!isBlogRoute || blogPosts.length === 0) {
    return html;
  }
  const tag = `<link rel="alternate" type="application/rss+xml" title="${config.name} Blog" href="https://${config.domain}${BLOG_BASE_PATH}/feed.xml">`;
  return upsertHeadTag(
    html,
    /<link\s+rel="alternate"\s+type="application\/rss\+xml"[\s\S]*?>/,
    tag
  );
}

function upsertStructuredDataTag(
  html: string,
  route: string,
  config: BrandConfig,
  blogPosts: BlogPost[] = []
): string {
  const structuredData = JSON.stringify(
    get_structured_data_for_route(route, config, blogPosts)
  )
    .replaceAll('<', '\\u003c')
    .replaceAll('</script', '<\\/script');

  return upsertHeadTag(
    html,
    /<script id="preloop-structured-data" type="application\/ld\+json">[\s\S]*?<\/script>/,
    `<script id="preloop-structured-data" type="application/ld+json">${structuredData}</script>`
  );
}

function generateSitemapXml(
  config: BrandConfig,
  regulationSlugs: string[] = [],
  vsSlugs: string[] = [],
  blogPosts: BlogPost[] = [],
  markdownPaths: string[] = []
): string {
  const routes = get_static_routes_with_options(
    config,
    regulationSlugs,
    vsSlugs,
    blogPosts,
    markdownPaths
  );
  const urls = routes
    .map((route) => {
      // Blog posts carry a real <lastmod> from their frontmatter. Dated
      // entries are only worth emitting where the date is genuine, so the
      // rest of the site deliberately stays lastmod-free.
      const blogSlug = get_blog_slug_from_route(route);
      const post = blogSlug
        ? blogPosts.find((candidate) => candidate.slug === blogSlug)
        : undefined;
      const lastmod = post
        ? `\n    <lastmod>${post.updated || post.date}</lastmod>`
        : '';
      return `  <url>\n    <loc>https://${config.domain}${route}</loc>${lastmod}\n  </url>`;
    })
    .join('\n');

  return `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${urls}\n</urlset>\n`;
}

function generateRobotsTxt(config: BrandConfig): string {
  return `User-agent: *\nAllow: /\n\nSitemap: https://${config.domain}/sitemap.xml\n`;
}

/**
 * Resolve a hero CTA URL for plain-text output (llms.txt). Absolute URLs pass
 * through; relative paths and anchors are prefixed with the brand domain; an
 * empty value falls back to the supplied default path.
 */
function resolveCtaUrl(
  ctaUrl: string | undefined,
  domain: string,
  fallbackPath: string
): string {
  if (!ctaUrl) return `https://${domain}${fallbackPath}`;
  if (ctaUrl.startsWith('http')) return ctaUrl;
  // Anchors and bare paths are rooted at the domain (e.g. "#get-started" ->
  // "https://domain/#get-started").
  const path = ctaUrl.startsWith('/') ? ctaUrl : `/${ctaUrl}`;
  return `https://${domain}${path}`;
}

function generateLlmsTxt(
  config: BrandConfig,
  regulationSlugs: string[] = [],
  vsSlugs: string[] = [],
  blogPosts: BlogPost[] = [],
  markdownPaths: string[] = []
): string {
  const meta = config.landing?.meta || {};
  const hero = config.landing?.hero || {};
  const routes = get_static_routes_with_options(
    config,
    regulationSlugs,
    vsSlugs,
    blogPosts,
    markdownPaths
  );

  return [
    `# ${config.name}`,
    '',
    meta.description || '',
    '',
    'Primary pages:',
    ...routes.map((route) => `- https://${config.domain}${route}`),
    '',
    // Posts are listed a second time with title, date, and summary. A bare
    // URL tells an answer engine nothing about what a post argues.
    ...generate_blog_llms_section(config, blogPosts),
    'Primary calls to action:',
    `- ${hero.cta_primary || 'Sign up'} -> ${resolveCtaUrl(
      (hero as any).cta_primary_url,
      config.domain,
      '/register'
    )}`,
    `- ${hero.cta_secondary || 'Request demo'} -> ${(hero as any).cta_secondary_url || `https://${config.domain}/request-demo`}`,
    '',
  ].join('\n');
}

/**
 * Load and convert markdown file to HTML using marked
 */
async function loadMarkdownContent(
  contentBasePath: string,
  brandName: string,
  filename: string
): Promise<string> {
  const contentPath = path.resolve(
    contentBasePath,
    `${brandName}/${filename}.md`
  );

  if (!fs.existsSync(contentPath)) {
    console.warn(`Warning: Markdown file not found at ${contentPath}`);
    return `<article class="container py-5"><h1>Content Not Found</h1><p>The requested content could not be loaded.</p></article>`;
  }

  const markdown = fs.readFileSync(contentPath, 'utf-8');

  // Dynamically import marked (ESM module)
  const { marked } = await import('marked');
  const html = await marked.parse(markdown);

  // These styles are required because the article is slotted into
  // <static-view-wrapper>, which means it lives in the light DOM —
  // ::slotted() can't style descendants. Keep these in lockstep with the
  // .text-section styles in views/public/static-view.ts.
  const styledArticle = `<article class="container py-5">
    <style>${ARTICLE_STYLES}</style>
    ${html}
  </article>`;

  return styledArticle;
}

// generatePrivacyContent removed - use loadMarkdownContent(brandKey, 'privacy') directly

function escapeHtml(value: string | number | null | undefined): string {
  if (value === null || value === undefined) return '';
  return String(value)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function escapeAttr(value: string | number | null | undefined): string {
  return escapeHtml(value);
}

/**
 * Escape a hero title while preserving its one sanctioned piece of markup:
 * the brand-highlight span, written in brands.yaml exactly as
 * `<span class="gradient-product">…</span>`. Everything else is escaped, so
 * a config carrying any other tag renders it as text rather than HTML.
 * landing-view renders the result with unsafeHTML on both the SSR-slot and
 * landing-content.json paths, so the emitted markup must match what the
 * component expects.
 */
function escapeHtmlAllowingGradientSpan(
  value: string | number | null | undefined
): string {
  return escapeHtml(value)
    .replaceAll(
      '&lt;span class=&quot;gradient-product&quot;&gt;',
      '<span class="gradient-product">'
    )
    .replaceAll('&lt;/span&gt;', '</span>');
}
