import { isNewConsole } from '../../../utils/console-preferences';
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
import { settingsStyles } from './settings-sections';
import { applyTheme, DEFAULT_THEME, Theme } from '../../../theme';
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
    settingsStyles,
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
    try {
      this.selectedTheme =
        (localStorage.getItem('theme') as Theme | null) || DEFAULT_THEME;
    } catch {
      this.notice = 'Storage is blocked. Your preview lasts for this session.';
    }
    this.saved = this.selectedTheme;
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

  private saved: Theme = DEFAULT_THEME;
  @state() private notice = '';
  @state() private saving = false;
  @state() private plan?: boolean;

  disconnectedCallback(): void {
    if (isNewConsole() && this.saved !== this.selectedTheme)
      applyTheme(this.saved);
    super.disconnectedCallback();
  }

  private async save(): Promise<void> {
    if (this.saving) return;
    this.saving = true;
    try {
      if (this.plan !== undefined && this.plan !== this.showNextSteps) {
        const result = await updateGuidePreference({
          next_steps_hidden: !this.plan,
        });
        if (!result) throw Error();
        this.showNextSteps = !result.next_steps_hidden;
        this.plan = undefined;
      }
      this.saved = this.selectedTheme;
      try {
        localStorage.setItem('theme', this.saved);
        window.dispatchEvent(
          new CustomEvent('theme-change', { detail: { theme: this.saved } })
        );
        this.notice = 'Appearance saved.';
      } catch {
        this.notice = 'Storage is blocked. Your theme lasts for this session.';
      }
    } catch {
      this.notice = 'Could not save your plan visibility. Try again.';
    } finally {
      this.saving = false;
    }
  }

  render() {
    if (isNewConsole())
      return html` <view-header
          headerText="Appearance"
          description="Preview the theme on this device."
        >
          <sl-button
            slot="main-column"
            size="small"
            variant="primary"
            class="settings-button"
            ?loading=${this.saving}
            @click=${this.save}
            >Save appearance</sl-button
          >
        </view-header>
        <div class="column-layout dashboard">
          <div class="main-column">
            <section class="settings-panel">
              <h2>Theme</h2>
              ${(['system', 'light', 'dark'] as const).map(
                (theme) =>
                  html` <label class="settings-row">
                    <span
                      ><input
                        type="radio"
                        name="theme"
                        .checked=${this.selectedTheme === theme}
                        ?disabled=${this.saving}
                        @change=${() => {
                          this.notice = '';
                          this.selectedTheme = theme;
                          applyTheme(theme);
                        }}
                      />
                      ${theme[0].toUpperCase() + theme.slice(1)}</span
                    >
                    <span
                      >${this.selectedTheme === theme ? 'Selected' : ''}</span
                    >
                    <small
                      >${{ system: 'Follow your device settings', light: 'Use a light background', dark: 'Use a dark background' }[theme]}</small
                    >
                  </label>`
              )}
            </section>
            ${
              typeof this.showNextSteps === 'boolean'
                ? html`<section class="settings-panel settings-body">
                    <sl-switch
                      .checked=${this.plan ?? this.showNextSteps}
                      ?disabled=${this.saving}
                      @sl-change=${(event: Event) => {
                        this.plan = (event.target as HTMLInputElement).checked;
                        this.notice = '';
                      }}
                      >Show Your plan on Home</sl-switch
                    >
                    <p class="settings-meta">Only you can see your plan.</p>
                  </section>`
                : nothing
            }
            <div role="status">${this.notice}</div>
          </div>
          <aside class="settings-panel settings-body">
            <strong>On this device</strong>
            <p class="settings-meta">
              The console follows your system’s reduced motion setting. Switch
              console versions in your person menu.
            </p>
          </aside>
        </div>`;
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
