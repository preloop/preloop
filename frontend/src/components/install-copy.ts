import { html, type ReactiveControllerHost, type TemplateResult } from 'lit';
import { trackGoal } from '../services/web-analytics';

/** Shared by the landing hero and opt-in article markup. */
export class InstallCopy {
  private copied = false;
  private timer?: number;

  constructor(private readonly host: ReactiveControllerHost) {
    host.addController(this);
  }

  hostDisconnected(): void {
    this.reset();
  }

  reset(): void {
    window.clearTimeout(this.timer);
    if (!this.copied) return;
    this.copied = false;
    this.host.requestUpdate();
  }

  private async copy(command: string, variant: string): Promise<void> {
    if (!command) return;
    try {
      await navigator.clipboard.writeText(command);
    } catch {
      const field = document.createElement('textarea');
      field.value = command;
      field.readOnly = true;
      field.style.position = 'fixed';
      field.style.left = '-9999px';
      document.body.appendChild(field);
      try {
        field.select();
        if (!document.execCommand('copy')) return;
      } catch {
        return;
      } finally {
        field.remove();
      }
    }
    trackGoal('Install Copy', { variant });
    window.clearTimeout(this.timer);
    this.copied = true;
    this.host.requestUpdate();
    this.timer = window.setTimeout(() => this.reset(), 2000);
  }

  render(command: string, variant: string): TemplateResult {
    const copied = this.copied;
    return html`<button
      type="button"
      class="hero-install-copy"
      @click=${() => this.copy(command, variant)}
      aria-label=${copied ? 'Copied' : 'Copy install command to clipboard'}
      title="${copied ? 'Copied!' : 'Copy to clipboard'}"
    >
      ${
        copied
          ? html`
              <svg
                xmlns="http://www.w3.org/2000/svg"
                width="16"
                height="16"
                fill="currentColor"
                viewBox="0 0 16 16"
                aria-hidden="true"
              >
                <path
                  d="M10.97 4.97a.75.75 0 0 1 1.07 1.05l-3.99 4.99a.75.75 0 0 1-1.08.02L4.324 8.384a.75.75 0 1 1 1.06-1.06l2.094 2.093 3.473-4.425a.267.267 0 0 1 .02-.022z"
                />
              </svg>
              <span>Copied</span>
            `
          : html`
              <svg
                xmlns="http://www.w3.org/2000/svg"
                width="16"
                height="16"
                fill="currentColor"
                viewBox="0 0 16 16"
                aria-hidden="true"
              >
                <path
                  d="M4 1.5H3a2 2 0 0 0-2 2V14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V3.5a2 2 0 0 0-2-2h-1v1h1a1 1 0 0 1 1 1V14a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V3.5a1 1 0 0 1 1-1h1v-1z"
                />
                <path
                  d="M9.5 1a.5.5 0 0 1 .5.5v1a.5.5 0 0 1-.5.5h-3a.5.5 0 0 1-.5-.5v-1a.5.5 0 0 1 .5-.5h3zm-3-1A1.5 1.5 0 0 0 5 1.5v1A1.5 1.5 0 0 0 6.5 4h3A1.5 1.5 0 0 0 11 2.5v-1A1.5 1.5 0 0 0 9.5 0h-3z"
                />
              </svg>
              <span>Copy</span>
            `
      }
    </button>`;
  }
}
