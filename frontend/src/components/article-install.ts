import { LitElement, css, html, unsafeCSS, type TemplateResult } from 'lit';
import { customElement } from 'lit/decorators.js';
import { trackGoal } from '../services/web-analytics';
import landingStyles from '../styles/landing.css?inline';
import { InstallCopy } from './install-copy';

/** Enhance an article's existing command and links on direct and SPA visits. */
@customElement('article-install')
export class ArticleInstall extends LitElement {
  private readonly installCopy = new InstallCopy(this);

  static styles = [
    unsafeCSS(landingStyles),
    css`
      :host {
        display: grid;
        gap: 0.75rem;
        padding: 1.125rem;
        border: 1px solid #33455b;
        border-radius: 12px;
        background: #192330;
      }
      .hero-install-row {
        justify-content: space-between;
        font-size: 0.875rem;
      }
      ::slotted(code) {
        min-width: 0;
        overflow-wrap: anywhere;
      }
      .links {
        display: flex;
        flex-wrap: wrap;
        gap: 0.375rem 1.5rem;
        font-size: 1rem;
      }
      @media (max-width: 480px) {
        :host {
          padding: 0.875rem;
        }
        .hero-install-copy {
          min-height: 44px;
          min-width: 44px;
          justify-content: center;
        }
      }
    `,
  ];

  render(): TemplateResult {
    const command = this.querySelector('[slot="command"]')?.textContent?.trim();
    return html`
      <slot></slot>
      <div class="hero-install-row">
        <slot name="command" @slotchange=${() => this.requestUpdate()}></slot>
        ${command ? this.installCopy.render(command, 'article') : ''}
      </div>
      <div class="links">
        <slot
          name="video"
          @click=${() => trackGoal('Hero Video Link', { location: 'article' })}
        ></slot>
        <slot
          name="demo"
          @click=${() => trackGoal('Demo Click', { location: 'article' })}
        ></slot>
      </div>
    `;
  }
}
