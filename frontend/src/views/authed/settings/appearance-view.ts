import { ConsoleStatus } from '../../../controllers/console-status';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/radio-group/radio-group.js';
import '@shoelace-style/shoelace/dist/components/radio-button/radio-button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import { getGuidePreference, updateGuidePreference } from '../../../guide-api';
import consoleStyles from '../../../styles/console-styles.css?inline';
import { DEFAULT_THEME, Theme } from '../../../theme';
import '../../../components/view-header';

@customElement('appearance-view')
export class AppearanceView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state()
  private selectedTheme: Theme = DEFAULT_THEME;
  /**
   * Whether Next steps shows on the Overview: null while the guide read is
   * out, 'unavailable' when this server has no guide endpoint.
   */
  @state()
  private showNextSteps: boolean | null | 'unavailable' = null;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      sl-card {
        width: 100%;
      }
      h1 {
        font-size: var(--sl-font-size-x-large);
        font-weight: var(--sl-font-weight-bold);
        margin-bottom: var(--sl-spacing-large);
      }
      .description {
        margin-bottom: var(--sl-spacing-large);
        color: var(--sl-color-neutral-600);
      }
      .switch-note {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        margin: var(--sl-spacing-2x-small) 0 0;
      }
      sl-radio-group::part(label) {
        font-size: var(--sl-font-size-medium);
        font-weight: var(--sl-font-weight-semibold);
        margin-bottom: var(--sl-spacing-medium);
      }
    `,
  ];

  connectedCallback() {
    super.connectedCallback();
    const storedTheme = localStorage.getItem('theme') as Theme | null;
    this.selectedTheme = storedTheme || DEFAULT_THEME;
    void this.loadGuide();
  }

  private async loadGuide(): Promise<void> {
    try {
      const guide = await getGuidePreference();
      this.showNextSteps = guide ? !guide.next_steps_hidden : 'unavailable';
    } catch {
      this.showNextSteps = 'unavailable';
    }
  }

  private async handleNextStepsChange(event: Event): Promise<void> {
    const checked = (event.target as HTMLInputElement).checked;
    const before = this.showNextSteps;
    this.showNextSteps = checked;
    try {
      const saved = await updateGuidePreference({
        next_steps_hidden: !checked,
      });
      this.showNextSteps = saved ? !saved.next_steps_hidden : 'unavailable';
    } catch {
      this.showNextSteps = before;
    }
  }

  private handleThemeChange(event: CustomEvent) {
    const target = event.target as any;
    const newTheme = target.value as Theme;
    this.selectedTheme = newTheme;
    localStorage.setItem('theme', newTheme);
    window.dispatchEvent(
      new CustomEvent('theme-change', { detail: { theme: newTheme } })
    );
  }

  render() {
    return html`
      <view-header
        headerText="Appearance"
        description="Customize the look and feel of the Preloop console."
        width="narrow"
      ></view-header>
      <div class="column-layout narrow">
        <div class="main-column">
          <sl-card>
            <sl-radio-group
              label="Theme preference"
              value=${this.selectedTheme}
              @sl-change=${this.handleThemeChange}
            >
              <sl-radio-button value="light">
                <sl-icon slot="prefix" name="sun"></sl-icon>
                Light
              </sl-radio-button>
              <sl-radio-button value="dark">
                <sl-icon slot="prefix" name="moon"></sl-icon>
                Dark
              </sl-radio-button>
              <sl-radio-button value="system">
                <sl-icon slot="prefix" name="display"></sl-icon>
                System
              </sl-radio-button>
            </sl-radio-group>
          </sl-card>
          <sl-card>
            <sl-switch
              class="next-steps-switch"
              ?checked=${this.showNextSteps === true}
              ?disabled=${
                this.showNextSteps === null ||
                this.showNextSteps === 'unavailable'
              }
              @sl-change=${this.handleNextStepsChange}
              >Show Next steps on the Overview</sl-switch
            >
            ${
              this.showNextSteps === 'unavailable'
                ? html`<p class="switch-note">Not available on this server</p>`
                : nothing
            }
          </sl-card>
        </div>
        <div class="side-column"></div>
      </div>
    `;
  }
}
