/** A step can offer help only inside a New console with the panel mounted. */
import type SlDialog from '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import { html, nothing, type TemplateResult } from 'lit';
import { currentConsoleSession } from '../console-session';
import { askPreloopAgent } from './agent-ask';

export function agentSetupHelp(
  text: string,
  label = 'Ask the Preloop agent'
): TemplateResult | typeof nothing {
  const session = currentConsoleSession();
  if (!session?.enabled || !session.agentOffered) return nothing;
  return html`<sl-button
    variant="text"
    size="small"
    data-testid="agent-setup-help"
    @click=${(event: MouseEvent) => {
      if (
        session.cache !== currentConsoleSession()?.cache ||
        !currentConsoleSession()?.agentOffered
      )
        return;
      const dialog = event
        .composedPath()
        .find(
          (node): node is SlDialog =>
            node instanceof HTMLElement && node.localName === 'sl-dialog'
        );
      askPreloopAgent({
        text,
        fresh: true,
        trigger: event.currentTarget as HTMLElement,
        dialog,
      });
    }}
    ><sl-icon slot="prefix" name="chat-dots" aria-hidden="true"></sl-icon
    >${label}</sl-button
  >`;
}
