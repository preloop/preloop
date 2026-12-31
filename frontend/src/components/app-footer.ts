import { LitElement, html, css, nothing, type TemplateResult } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { getBrandConfig, hasBrandConfig, isSaaS } from '../brand-config';
import { getFeatures } from '../api';
import './logo-component';

interface FooterLink {
  href: string;
  label: string;
}

@customElement('app-footer')
export class AppFooter extends LitElement {
  @state() private _registrationEnabled = true;
  /** Same `legal_disclaimer` knob as landing content. Empty falls back to brand config. */
  @property({ type: String }) legalDisclaimer = '';

  async connectedCallback() {
    super.connectedCallback();
    await this._checkRegistrationEnabled();
  }

  private async _checkRegistrationEnabled() {
    try {
      const features = await getFeatures();
      // Registration is enabled by default, unless explicitly disabled
      this._registrationEnabled = features.features['registration'] !== false;
    } catch (error) {
      // Default to enabled if we can't fetch features
      this._registrationEnabled = true;
    }
  }

  static styles = [
    css`
      :host {
        display: block;
        font-family: var(--marketing-font-sans, 'Inter', sans-serif);
        color: rgb(161, 161, 170);
        padding: 0 0 48px 0;
        flex-shrink: 0;
      }

      p {
        line-height: 1.6;
      }

      .footer-container {
        max-width: 1200px;
        margin: 0 auto;
        padding: 0 16px;
      }

      /* The brand on top, then one labelled column per kind of link.
         Every column is left-aligned on the same baseline: thirteen links
         in one unlabelled, right-aligned list could not be scanned. */
      .footer-main {
        display: flex;
        flex-direction: column;
        align-items: flex-start;
        gap: 32px;
      }

      .footer-groups {
        display: flex;
        flex-wrap: wrap;
        align-items: flex-start;
        gap: 32px 56px;
      }

      .footer-nav {
        text-align: left;
        min-width: 7.5rem;
      }

      .footer-nav ul {
        list-style: none;
        padding: 0;
        margin: 0;
      }

      .footer-nav li {
        margin-bottom: 10px;
      }

      .footer-nav a {
        font-size: 0.9rem;
        color: rgb(161, 161, 170);
        transition: color 0.2s ease;
        text-decoration: none;
        cursor: pointer;
      }

      .footer-nav-heading {
        margin: 0 0 14px;
        font-size: 0.75rem;
        font-weight: 600;
        letter-spacing: 0.08em;
        text-transform: uppercase;
        color: rgb(212, 212, 216);
      }

      .footer-compare ul {
        columns: 2;
        column-gap: 40px;
      }

      .footer-compare li {
        break-inside: avoid;
      }

      .footer-nav a:hover {
        color: rgb(178, 178, 182);
      }

      .divider {
        margin: 30px 0;
        border-top: 1px solid rgba(255, 255, 255, 0.1);
      }

      .footer-bottom {
        display: flex;
        justify-content: space-between;
        align-items: center;
        margin-top: 30px;
      }

      .copyright-text {
        font-size: 0.85rem;
      }

      .legal-disclaimer {
        margin: 0 0 16px;
        font-size: 13px;
        line-height: 1.5;
        color: rgb(161, 161, 170);
        text-align: left;
      }

      .legal-disclaimer + .footer-bottom {
        margin-top: 16px;
      }

      .copyright-text a {
        color: inherit;
        text-decoration: none;
      }

      .copyright-text a:hover {
        text-decoration: underline;
      }

      .social-links {
        display: flex;
        gap: 16px;
      }

      @media (max-width: 768px) {
        .footer-groups {
          display: grid;
          grid-template-columns: repeat(2, minmax(0, 1fr));
          gap: 32px 24px;
          width: 100%;
        }

        .footer-compare {
          grid-column: 1 / -1;
        }

        .footer-compare ul {
          column-gap: 24px;
        }
      }
    `,
  ];

  private _disclaimerText(): string {
    const fromProp = (this.legalDisclaimer || '').trim();
    if (fromProp) {
      return fromProp;
    }
    if (!hasBrandConfig()) {
      return '';
    }
    return (getBrandConfig().legal_disclaimer || '').trim();
  }

  /** One labelled column of links. A group with no links is not drawn. */
  private _renderGroup(
    heading: string,
    links: FooterLink[],
    extraClass = ''
  ): TemplateResult | typeof nothing {
    if (links.length === 0) return nothing;
    return html`<nav class="footer-nav ${extraClass}" aria-label=${heading}>
      <p class="footer-nav-heading">${heading}</p>
      <ul>
        ${links.map(
          (link) => html`<li><a href=${link.href}>${link.label}</a></li>`
        )}
      </ul>
    </nav>`;
  }

  render() {
    const config = getBrandConfig();
    const company = config.company;
    const social = config.social;
    const hasCompanyInfo = company?.legal_name || company?.address;
    // Injected by the brand plugin from build-time markdown discovery. A brand
    // without the markdown file gets no link, because nginx would serve the
    // homepage for that route with a 200 and the SPA fetch would then 404.
    const regulationPages = config.regulation_pages ?? [];
    // Same build-time discovery for the /vs/<slug> comparison pages.
    const comparePages = isSaaS() ? (config.vs_pages ?? []) : [];
    const hasAboutPage = (config.static_markdown_pages ?? []).some(
      (page) => page.path === '/about'
    );
    const saas = isSaaS();
    const productLinks: FooterLink[] = [
      { href: 'https://docs.preloop.ai', label: 'Docs' },
      ...(saas ? [{ href: '/pricing', label: 'Pricing' }] : []),
      { href: '/whatis-mcp', label: 'What is MCP?' },
    ];
    const companyLinks: FooterLink[] = [
      ...(saas && hasAboutPage ? [{ href: '/about', label: 'About' }] : []),
      ...(saas ? [{ href: '/blog', label: 'Blog' }] : []),
      { href: '/privacy', label: 'Privacy Policy' },
      { href: '/terms', label: 'Terms of Service' },
    ];
    const accountLinks: FooterLink[] = [
      ...(this._registrationEnabled
        ? [
            {
              href: '/register',
              label: config.header_signup_label || 'Register',
            },
          ]
        : []),
      { href: '/login', label: 'Sign in' },
    ];
    const regulationLinks: FooterLink[] = saas ? regulationPages : [];

    return html`
      <div class="footer-container">
        <div class="divider"></div>
        <div class="footer-main">
          <div>
            <logo-component override-theme="dark"></logo-component>
            ${
              hasCompanyInfo
                ? html`
                    <p style="margin-top: 1rem;">
                      ${
                        company.legal_name
                          ? html`${company.legal_name}<br />`
                          : ''
                      }
                      ${company.address ? html`${company.address}<br />` : ''}
                      ${company.city ? html`${company.city}` : ''}
                    </p>
                  `
                : ''
            }
          </div>
          <div class="footer-groups">
            ${this._renderGroup('Product', productLinks)}
            ${this._renderGroup('Use cases', saas ? (config.use_cases ?? []) : [])}
            ${this._renderGroup('Company', companyLinks)}
            ${this._renderGroup('Account', accountLinks)}
            ${this._renderGroup('Regulations', regulationLinks)}
            ${this._renderGroup('Compare', comparePages, 'footer-compare')}
          </div>
        </div>
        <div class="divider"></div>
        ${
          this._disclaimerText()
            ? html`<p class="legal-disclaimer">${this._disclaimerText()}</p>`
            : ''
        }
        <div class="footer-bottom">
          ${
            hasCompanyInfo
              ? html`
                  <span class="copyright-text">
                    &copy; ${new Date().getFullYear()}
                    ${
                      company.legal_name
                        ? html`<a href="/">${company.legal_name}</a>`
                        : config.name
                    }.
                    All rights reserved.
                  </span>
                `
              : html`
                  <span class="copyright-text">
                    &copy; ${new Date().getFullYear()} ${config.name}
                  </span>
                `
          }
          <div class="social-links">
            <sl-icon-button
              name="github"
              label="GitHub"
              href="https://github.com/preloop/preloop"
              target="_blank"
            ></sl-icon-button>
            ${
              social?.linkedin
                ? html`
                    <sl-icon-button
                      name="linkedin"
                      label="LinkedIn"
                      href="${social.linkedin}"
                      target="_blank"
                    ></sl-icon-button>
                  `
                : ''
            }
            ${
              social?.instagram
                ? html`
                    <sl-icon-button
                      name="instagram"
                      label="Instagram"
                      href="${social.instagram}"
                      target="_blank"
                    ></sl-icon-button>
                  `
                : ''
            }
            ${
              social?.twitter
                ? html`
                    <sl-icon-button
                      name="twitter-x"
                      label="Twitter/X"
                      href="https://twitter.com/${social.twitter.replace(
                        '@',
                        ''
                      )}"
                      target="_blank"
                    ></sl-icon-button>
                  `
                : ''
            }
          </div>
        </div>
      </div>
    `;
  }
}
