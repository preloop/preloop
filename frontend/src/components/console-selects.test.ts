import { expect, fixture, html } from '@open-wc/testing';
import { adoptStyles, type CSSResultOrNative } from 'lit';
import './approval-intent-setting';
import './mcp-connection-setup';
import './onboard-agents';
import './review-setup';
import './rule-caller';
import './tool-set-binding';
import './tool-sets-panel';
import './write-rule';

/**
 * Setup, rules and onboarding use plain selects. Each draws the console's
 * arrow, so none falls back to the look of the browser.
 */
describe('selects of setup, rules and onboarding', () => {
  for (const tag of [
    'approval-intent-setting',
    'mcp-connection-setup',
    'onboard-agents',
    'review-setup',
    'rule-caller',
    'tool-set-binding',
    'tool-sets-panel',
    'write-rule',
  ])
    it(`${tag} draws the console's select`, async () => {
      const styles = (
        customElements.get(tag) as unknown as {
          elementStyles: CSSResultOrNative[];
        }
      ).elementStyles;
      const host = await fixture<HTMLElement>(html`<div></div>`);
      const root = host.attachShadow({ mode: 'open' });
      root.innerHTML =
        '<form><header><select><option>One</option></select></header></form>';
      adoptStyles(root, styles);
      const look = getComputedStyle(root.querySelector('select')!);
      expect(look.appearance).to.equal('none');
      expect(look.backgroundImage).to.contain('svg');
      expect(look.backgroundRepeat).to.equal('no-repeat');
    });
});
